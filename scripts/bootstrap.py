#!/usr/bin/env python3
"""Install/migrate this pack, or copy it into a new or existing project directory."""
import argparse
import base64
import fnmatch
import hashlib
import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from session_guard import EDITS
from sync_agents import (
    CONFIGS,
    LINKS,
    LOCK,
    ROOT,
    RULES,
    STATE,
    commands,
    desired,
    digest,
    excluded_skills,
    in_excluded_skill,
    legacy_codex_hook,
    lock_state,
    refuse_legacy_layout,
    removed_auto_commands,
    sync_pack,
    unknown_excluded,
    upgrade_first,
)
from sync_backups import BACKUPS, atomic_bytes, check_parents

PACK_TREES = ('.agents/rules', '.agents/skills', 'config/commands', 'config/subagents', 'scripts', 'templates')
# The pack's own tests and their fixtures stay in the pack: its CI runs them, a project runs doctor.py instead. An
# upgrade deletes the unchanged copies older packs installed; the same goes for docs/agent-pack-changelog.md (in
# LEGACY_FILES), whose pack copy the upgrade preview names instead.
PACK_ONLY = ('scripts/test_*', 'scripts/fixtures/*')
PACK_FILES = ('.claude/settings.json', 'config/agent-pack.json', 'docs/shared-agent-context.md',
              'docs/agent-memory/README.md', 'docs/agent-memory/CONTRACT.md', '.github/workflows/agent-pack.yml',
              'config/agent-pack.version', 'config/cross-check.json',
              'config/parallel.json', 'config/agents.json', 'config/ci-checks.json', 'config/tracker.json',
              'config/usage.json', 'config/check-levels.json', 'config/guard.json', 'config/review-benchmark.json', 'docs/cross-check.md', 'docs/configuration.md', 'docs/review-benchmark.md', '.opencode/plugins/agent-pack-irreversible-guard/index.ts',
              'AGENTS.md', 'CLAUDE.md', '.gitignore', '.pre-commit-config.yaml')
# Copied only when absent; an existing project keeps its own and merges pack changes by hand.
PROJECT_OWNED = ('AGENTS.md', 'CLAUDE.md', '.gitignore', 'config/agent-pack.json', 'docs/agent-memory/README.md',
                 '.claude/settings.json', '.pre-commit-config.yaml', 'config/cross-check.json', 'config/parallel.json',
                 'config/agents.json', 'config/ci-checks.json', 'config/tracker.json', 'config/usage.json',
                 'config/check-levels.json', 'config/guard.json', 'config/review-benchmark.json')
# A project-owned file an upgrade does not add to a project that has the file it is otherwise derived from: such a
# project keeps working as before and copies the template when it wants the new settings.
DERIVED_OWNED = {'config/agents.json': 'config/cross-check.json'}
# Retired pack files that a lock or journal from 0.97 on may still list (0.99 keeps a Cursor hook script while
# .claude/settings.json runs it; packs before 1.0 copied the changelog; the two OpenCode plugins served interactive
# sessions there, which the pack no longer does): an upgrade deletes an unchanged one, and --recover can restore one.
LEGACY_FILES = ('.cursor/hooks/sync_claude_rules.py', '.cursor/hooks/bootstrap_claude_memory.py',
                '.cursor/hooks/test_claude_bridge.py', 'docs/task-workflow.md', 'docs/agent-pack-changelog.md',
                '.opencode/plugins/agent-pack-context/index.ts', '.opencode/plugins/agent-pack-session-guard/index.ts')
JOURNAL = f'{BACKUPS}/upgrade-journal.json'
# What a project's own files must contain for the pack to work, checked by integration_gaps().
# The .env.* probe is a made-up name: projects may track templates such as .env.local or .env.example.
# Claude Code keeps subagent and background-session worktrees with changes under .claude/worktrees/.
IGNORE_PROBES = (('.env', '.env'), ('.env.agent-pack-probe', '.env.*'),
                 ('.claude/worktrees/agent-pack-probe', '.claude/worktrees/'))
# Hooks that rewrite files; pack files must be excluded from them, or upgrade sees local edits.
FORMATTERS = ('ruff', 'ruff-format', 'black', 'isort')
# The command is spelled here, not read from the pack's settings: doctor checks a project against itself.
HOOKS = (('.claude/settings.json', 'PostToolUse', 'scripts/sync_agents.py',
          'python3 "${CLAUDE_PROJECT_DIR}/scripts/sync_agents.py" --hook claude'),
         ('.claude/settings.json', 'SessionStart', 'scripts/bootstrap_claude_memory.py',
          'python3 "${CLAUDE_PROJECT_DIR}/scripts/bootstrap_claude_memory.py" --hook'),
         ('.claude/settings.json', 'PreToolUse', 'scripts/note_context.py',
          'python3 "${CLAUDE_PROJECT_DIR}/scripts/note_context.py" --hook'),
         *(('.claude/settings.json', event, 'scripts/session_guard.py',
            'python3 "${CLAUDE_PROJECT_DIR}/scripts/session_guard.py" --hook')
           for event in ('PreToolUse', 'SessionStart', 'UserPromptSubmit')),
         ('.claude/settings.json', 'PreToolUse', 'scripts/agent_model_guard.py',
          'python3 "${CLAUDE_PROJECT_DIR}/scripts/agent_model_guard.py" --hook'),
         ('.claude/settings.json', 'PreToolUse', 'scripts/irreversible_guard.py',
          'python3 "${CLAUDE_PROJECT_DIR}/scripts/irreversible_guard.py" --hook'),
         ('.claude/settings.json', 'PreSkillShellCommand', 'scripts/skill_shell_guard.py',
          'python3 "${CLAUDE_PROJECT_DIR}/scripts/skill_shell_guard.py" --hook'),
         *(('.claude/settings.json', event, 'scripts/output_redact.py',
            'python3 "${CLAUDE_PROJECT_DIR}/scripts/output_redact.py" --hook')
           for event in ('PostToolUse', 'PreToolUse')),
         ('.claude/settings.json', 'SubagentStop', 'scripts/run_usage.py',
          'python3 "${CLAUDE_PROJECT_DIR}/scripts/run_usage.py" --hook'),
         *(('.claude/settings.json', event, 'scripts/notify.py', 'python3 "${CLAUDE_PROJECT_DIR}/scripts/notify.py" --hook')
           for event in ('PreToolUse', 'Notification', 'Stop')),
         *(('.claude/settings.json', event, 'scripts/context_watch.py',
            'python3 "${CLAUDE_PROJECT_DIR}/scripts/context_watch.py" --hook')
           for event in ('PostToolUse', 'UserPromptSubmit')))
GUARD_TOOLS = (*EDITS, 'Bash')
# The guards whose matcher must give every one of these tools, by hook event and script.
GUARD_HOOK_TOOLS = {('PreToolUse', 'scripts/session_guard.py'): GUARD_TOOLS,
                    ('PreToolUse', 'scripts/irreversible_guard.py'): ('Bash',),
                    ('PreSkillShellCommand', 'scripts/skill_shell_guard.py'): ('Bash', 'PowerShell'),
                    ('PostToolUse', 'scripts/output_redact.py'): ('Bash',),
                    ('PreToolUse', 'scripts/output_redact.py'): EDITS}
LEGACY_HOOKS = ('sync_claude_rules.py', '.cursor/hooks/bootstrap_claude_memory.py')
IGNORED = ('__pycache__', '*.pyc', '.env', '.env.*', '*.local.*')


def own_checkout(source: Path) -> bool:
    """Whether source is the top of a Git work tree. The pack tree of a wheel installed in a project's .venv lies
    inside the project's work tree, whose ignore rules and commits say nothing about the pack."""
    top = subprocess.run(['git', '-C', str(source), 'rev-parse', '--show-toplevel'], capture_output=True, text=True)
    return top.returncode == 0 and Path(top.stdout.rstrip('\n')).resolve() == source.resolve()


def git_ignored(source: Path, paths: list[str]) -> set[str]:
    """The paths Git ignores in source, the pack's own checkout: build output, tool caches and local files left there.
    Tracked files count as not ignored. Anywhere else (the pack tree in a wheel, which setup.py built from this list)
    nothing is."""
    if not paths or not own_checkout(source):
        return set()
    done = subprocess.run(['git', '-C', str(source), 'check-ignore', '--stdin', '-z'], input='\0'.join(paths),
                          capture_output=True, text=True)
    if done.returncode not in (0, 1):  # 1: none ignored
        raise ValueError(f'git check-ignore failed in {source}: {done.stderr.strip()}')
    return set(filter(None, done.stdout.split('\0')))


def pack_paths(source: Path, exclude: Iterable[str] = ()) -> list[str]:
    """Relative paths of every pack file or link, without caches, env, local files, files Git ignores, generated
    command skills or the skills a project leaves out (skills.exclude)."""
    commands = {path.stem for path in (source / 'config/commands').glob('*.md')}
    paths: list[str] = []
    for tree in PACK_TREES:
        for path in sorted((source / tree).rglob('*')):
            rel = path.relative_to(source)
            if any(fnmatch.fnmatch(part, pattern) for part in rel.parts for pattern in IGNORED):
                continue
            if rel.parts[:2] == ('.agents', 'skills') and rel.parts[2] in commands:
                continue  # sync generates these from config/commands
            if any(fnmatch.fnmatch(str(rel), pattern) for pattern in PACK_ONLY) or in_excluded_skill(rel, exclude):
                continue
            if path.is_symlink() or path.is_file():
                paths.append(str(rel))
    ignored = git_ignored(source, paths)
    return [rel for rel in paths if rel not in ignored] + list(PACK_FILES)


def pack_rel(rel: str) -> str:
    """Refuse a rel that is not a pack path or could leave the project."""
    path = Path(rel)
    if path.is_absolute() or '..' in path.parts or str(path) != rel:
        raise ValueError(f'Invalid pack path: {rel}')
    if (rel not in PACK_FILES and rel not in LEGACY_FILES and rel != LOCK
            and not any(rel.startswith(tree + '/') for tree in PACK_TREES)):
        raise ValueError(f'Not a pack path: {rel}')
    return rel


def pack_destination(root: Path, rel: str) -> Path:
    """Target path of a pack-managed rel; refuse anything that could leave the project."""
    return check_parents(root, root / pack_rel(rel))


def pack_content(source: Path, rel: str) -> bytes:
    """What the pack installs at rel: memory starts with an empty index."""
    data = (source / rel).read_bytes()
    if rel == 'docs/agent-memory/README.md':
        data = re.sub(r"^\| \[.*\n", "", data.decode(), flags=re.M).encode()
    return data


def node(root: Path, rel: str) -> tuple[str, Any] | None:
    """rel in the project: ('link', target), ('file', bytes) or None."""
    if Path(rel).is_absolute() or '..' in Path(rel).parts:
        raise ValueError(f'Invalid project path: {rel}')
    path = check_parents(root, root / rel)
    if path.is_symlink():
        return ('link', str(path.readlink()))
    return ('file', path.read_bytes()) if path.is_file() else None


def node_hash(entry: tuple[str, Any] | None) -> str | None:
    if entry is None:
        return None
    return hashlib.sha256((b'link:' + entry[1].encode()) if entry[0] == 'link' else entry[1]).hexdigest()


def same(source: Path, target: Path, rel: str) -> bool:
    s, t = source / rel, node(target, rel)
    if s.is_symlink() or (t and t[0] == 'link'):
        return s.is_symlink() and t is not None and t == ('link', str(s.readlink()))
    return t is not None and t[1] == pack_content(source, rel)


def shadowed(source: Path, target: Path) -> dict[str, str]:
    """Pack rules the project already has under the same name in another folder, mapped to that project rule.

    They are not installed, so an always-on rule such as karpathy-guidelines is not loaded twice."""
    rules = check_parents(target, target / RULES)
    found = {p.relative_to(target).as_posix() for p in rules.rglob('*.md')} if rules.is_dir() else set()
    names: dict[str, list[str]] = {}
    for rel in sorted(found):
        if node(target, rel) is not None:
            names.setdefault(posixpath.basename(rel), []).append(rel)
    result: dict[str, str] = {}
    for rel in pack_paths(source, excluded_skills(target)):
        others = [other for other in names.get(posixpath.basename(rel), []) if other != rel]
        if rel.startswith(RULES + '/') and others:
            result[rel] = others[0]
    # The license notice of a rule (NAME.LICENSE) goes with it.
    for rel in pack_paths(source, excluded_skills(target)):
        if rel.endswith('.LICENSE') and (rule := rel.removesuffix('LICENSE') + 'md') in result:
            result[rel] = result[rule]
    return result


def unmanaged_outputs(source: Path, target: Path, kept: Iterable[str] = ()) -> list[tuple[str, str]]:
    """Conflicts: existing files at the paths of generated MCP and agent files that the project's state does not list;
    their content must be migrated into config/agent-pack.json first, and listed outputs that the project edited.
    Compare their decoded text with sync's desired output and recorded hashes. A legacy .codex/hooks.json, also through a symlink as sync reads it, is listed as legacy-hook
    instead. kept names shipped prompt files that an upgrade leaves as they are."""
    state = node(target, STATE)
    known = json.loads(state[1]) if state and state[0] == 'file' else {}
    if not isinstance(known, dict):
        known = dict.fromkeys(known)  # a list has no hashes: a listed file sync would delete is a conflict
    config = target / 'config/agent-pack.json'
    agents = json.loads((config if config.exists() else source / 'config/agent-pack.json').read_text()).get('agents', {})
    folders = (('.claude/agents', 'md'), ('.codex/agents', 'toml'))
    outputs = [*CONFIGS] + [f'{d}/{name}.{ext}' for name in agents for d, ext in folders]
    # Sync takes over an unlisted file whose content it would write anyway.
    try:
        wanted = desired(target, pack=source, kept=kept)
    except (ValueError, OSError):
        wanted = None  # sync reports the configuration error itself
    # A legacy Claude hook in .codex/hooks.json (Codex's import from Claude) is no conflict: sync --migrate archives it
    # and writes the pack's Codex hook in its place, which the preview lists.
    plan: list[tuple[str, str]] = []
    generated = (path for path in known if path in (wanted or {}) and path != 'AGENTS.md')
    for rel in dict.fromkeys([*outputs, *generated]):
        found = node(target, rel)
        if found is None:
            continue
        path = target / rel
        if rel == '.codex/hooks.json' and legacy_hook(path):
            plan.append(('legacy-hook', rel))
            continue
        if wanted is None or rel not in wanted:
            if rel not in known:
                plan.append(('conflict', rel))
            continue
        try:
            # read_text normalizes CRLF and follows a non-dangling symlink, just as sync does.
            current = path.read_text()
        except (OSError, UnicodeDecodeError):
            plan.append(('conflict', rel))
            continue
        if current != wanted[rel] and (rel not in known or digest(current) != known[rel]):
            plan.append(('conflict', rel))
    # Sync deletes listed outputs it no longer generates (an agent removed from config/agent-pack.json, a command the
    # project deleted), and stops when one was edited.
    for rel, value in known.items() if wanted is not None else ():
        if rel in (wanted or {}) or node(target, rel) is None or not (target / rel).exists() or in_excluded_skill(rel, excluded_skills(target)):
            continue
        try:
            edited = value is None or digest((target / rel).read_text()) != value
        except (OSError, UnicodeDecodeError):
            edited = True
        if edited:
            plan.append(('conflict', rel))
    return plan


def legacy_hook(path: Path) -> bool:
    """A legacy Claude hook at path, read as sync reads it: through a symlink, as strict UTF-8."""
    try:
        return path.is_file() and legacy_codex_hook(path.read_text())
    except (OSError, UnicodeDecodeError):
        return False


def inventory(source: Path, target: Path) -> list[tuple[str, str]]:
    """Classify every pack path as new, same, project-owned, shadowed, conflict or replaced (link migration)."""
    plan: list[tuple[str, str]] = []
    skipped = shadowed(source, target)
    for rel in pack_paths(source, excluded_skills(target)):
        pack_rel(rel)
        if rel in skipped:
            status = 'shadowed'
        elif node(target, rel) is None:
            status = 'new'
        elif same(source, target, rel):
            status = 'same'
        elif rel in PROJECT_OWNED:
            status = 'project-owned'
        else:
            status = 'conflict'
        plan.append((status, rel))
    plan += unmanaged_outputs(source, target)
    # Sync with migrate archives these and puts the link in their place.
    for rel, link in LINKS.items():
        path = check_parents(target, target / rel)
        if (path.exists() or path.is_symlink()) and node(target, rel) != ('link', link):
            plan.append(('replaced', rel))
    return plan


def cross_check_reports(root: Path) -> str:
    """The folder of cross-check runs that config/cross-check.json names, else the default."""
    try:
        found = json.loads((root / 'config/cross-check.json').read_text()).get('reports_dir')
    except (OSError, ValueError, AttributeError):
        found = None
    return (found if isinstance(found, str) and found.strip() else 'reports/cross-check').strip().rstrip('/')


def guard_hook_covers(groups: Any, script: str, tools: Iterable[str]) -> bool:
    """Whether a guard script runs for every one of tools (the session guard: every editing tool and Bash), even with
    separate matcher groups."""
    covered: set[str] = set()
    for group in groups if isinstance(groups, list) else []:
        if not isinstance(group, dict) or not any(script in command and '--hook' in command
                                                  for command in commands(group.get('hooks', []))):
            continue
        matcher = group.get('matcher', '')
        if isinstance(matcher, str):
            if matcher in ('', '*'):
                return True
            try:
                covered.update(tool for tool in tools if re.fullmatch(matcher, tool))
            except re.error:
                continue
    return covered == set(tools)


def integration_gaps(source: Path, root: Path) -> list[str]:
    """What the project's own files still need or still refer to; the pack copy counts when a file is absent."""
    gaps: list[str] = []
    gitignore = check_parents(root, root / '.gitignore')
    if gitignore.is_file():
        inside = subprocess.run(['git', '-C', str(root), 'rev-parse', '--is-inside-work-tree'],
                                capture_output=True, text=True).stdout.strip() == 'true'
        lines = {line.strip() for line in gitignore.read_text().splitlines()}
        for probe, entry in IGNORE_PROBES:
            # Git also honors broader patterns; outside Git only the exact line counts.
            ignored = (subprocess.run(['git', '-C', str(root), 'check-ignore', '-q', '--no-index', probe]).returncode == 0
                       if inside else entry in lines)
            if not ignored:
                gaps.append(f'.gitignore: add {entry}')
        if (root / 'scripts/cross_check.py').is_file() or (source / 'scripts/cross_check.py').is_file():
            # A cross-check run keeps only final-result.md in Git; its round results and logs stay local.
            reports = cross_check_reports(root)
            probe = f'{reports}/run/00-claude-result.md'
            ignored = (subprocess.run(['git', '-C', str(root), 'check-ignore', '-q', '--no-index', probe]).returncode == 0
                       if inside else f'{reports}/*/*' in lines)
            if not ignored:
                gaps.append(f'.gitignore: add {reports}/*/* and !{reports}/*/final-result.md (cross-check keeps only '
                            'final-result.md in Git)')
    from clear_handoff import stop_hook_installed
    from context_watch import auto_clear, missing_clear_hooks, transition
    config_root = root if (root / 'config/agent-pack.json').is_file() else source
    if (root / '.claude/settings.json').is_file() and transition(config_root) == 'clear':
        for event in missing_clear_hooks(root):
            gaps.append(f'.claude/settings.json: add a synchronous {event} hook with matcher clear and command '
                        'python3 "${CLAUDE_PROJECT_DIR}/scripts/clear_handoff.py" --hook')
    if (root / '.claude/settings.json').is_file() and auto_clear(config_root):
        if not stop_hook_installed(root):
            gaps.append('.claude/settings.json: add a synchronous Stop hook with command '
                        'python3 "${CLAUDE_PROJECT_DIR}/scripts/auto_clear.py" --hook (context.transition is auto_clear)')
    for rel, event, script, wanted in HOOKS:
        path = pack_destination(root, rel)
        if not path.is_file():
            continue  # bootstrap installs the pack's copy
        try:
            groups = json.loads(path.read_text()).get('hooks', {}).get(event, [])
        except (ValueError, AttributeError):
            groups = []
        tools = GUARD_HOOK_TOOLS.get((event, script))
        present = (guard_hook_covers(groups, script, tools) if tools else
                   any(script in command and '--hook' in command for command in commands(groups)))
        if not present:
            extra = ' and "async": true' if event == 'SubagentStop' else ''  # it waits for the transcript
            if tools:
                extra = f" and matcher {'|'.join(tools)}"
            gaps.append(f'{rel}: add a {event} hook with command {wanted}{extra}')
    settings = pack_destination(root, '.claude/settings.json')
    try:
        found = commands(json.loads(settings.read_text()).get('hooks', {})) if settings.is_file() else []
    except (ValueError, AttributeError):
        found = []
    for command in sorted({c for c in found if any(script in c for script in LEGACY_HOOKS)}):
        gaps.append(f'.claude/settings.json: remove the Cursor-era hook {command}')
    for rel, other in shadowed(source, root).items():
        if node(root, rel) is not None:
            gaps.append(f'{rel}: duplicates the project rule {other}; delete one of them')
    precommit = pack_destination(root, '.pre-commit-config.yaml')
    text = precommit.read_text() if precommit.is_file() else ''
    if text and 'sync_agents.py' not in text:
        gaps.append('.pre-commit-config.yaml (optional): add the sync-agent-pack and check-agent-memory hooks')
    if 'check_memory.py' in text and 'check_memory.py --staged' not in text:
        gaps.append('.pre-commit-config.yaml: add --staged to the check-agent-memory hook (python3 scripts/check_memory.py '
                    '--staged), so a commit that adds a private key or a known token shape is refused')
    rewriters = [hook for hook in FORMATTERS if re.search(rf'(?m)^\s*-\s*id:\s*{re.escape(hook)}\s*$', text)]
    if rewriters:
        patterns = excludes(text)
        # Checked inside a project (doctor), only the files its lock lists are the pack's.
        lock = pack_destination(root, LOCK)
        paths = (json.loads(lock.read_text()).get('files', {}) if source.resolve() == root.resolve() and lock.is_file()
                 else pack_paths(source))
        # pre-commit matches exclude with re.search against the repository path.
        missing = [rel for rel in sorted(paths) if rel.endswith('.py') and not any(pattern.search(rel) for pattern in patterns)]
        if missing:
            gaps.append(f'.pre-commit-config.yaml: exclude the pack\'s Python files from {", ".join(rewriters)} '
                        f'(not excluded: {", ".join(missing[:6])}{", ..." if len(missing) > 6 else ""}); '
                        'rewritten pack files become upgrade conflicts')
    return gaps


def excludes(text: str) -> list[re.Pattern[str]]:
    """Compiled exclude patterns of a pre-commit config: plain values and | or > blocks; unreadable ones are skipped."""
    patterns: list[re.Pattern[str]] = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r'^(\s*)(?:-\s+)?exclude:\s*(.*?)\s*$', line)
        if not match:
            continue
        value = match.group(2)
        if value[:1] in '|>':
            block = []
            for following in lines[index + 1:]:
                if following.strip() and len(following) - len(following.lstrip()) <= len(match.group(1)):
                    break
                block.append(following.strip())
            value = '\n'.join(block)
        elif value[:1] in '\'"' and value[-1:] == value[:1]:
            value = value[1:-1]
        try:
            patterns.append(re.compile(value))
        except re.error:
            continue
    return patterns


def print_gaps(gaps: list[str]) -> None:
    if gaps:
        print(f'MANUAL MERGE ({len(gaps)}):')
        for gap in gaps:
            print(f'  {gap}')


def print_inventory(plan: list[tuple[str, str]]) -> None:
    labels = {'new': 'NEW (copied)', 'same': 'SAME (unchanged)',
              'project-owned': 'PROJECT-OWNED (kept; merge pack changes by hand)',
              'replaced': 'REPLACED (archived in a sync backup, then linked)',
              'add': 'ADD (new in the pack)', 'update': 'UPDATE (changed in the pack)',
              'delete': 'DELETE (removed from the pack)', 'kept': 'KEPT (changed only in the project)',
              'review': 'REVIEW (pack changed a project-owned file; merge by hand)',
              'left-out': 'KEPT (edited copy of a skill left out by skills.exclude; delete it by hand)',
              'shadowed': 'SKIPPED (the project has a rule with this name in another folder)',
              'legacy-hook': "LEGACY HOOK (archived in a sync backup; the pack's Codex hook replaces it)",
              'conflict': 'CONFLICT (resolve before migrating)'}
    for status, label in labels.items():
        paths = [rel for s, rel in plan if s == status]
        if paths and status == 'same':
            print(f'{label}: {len(paths)}')
        elif paths:
            print(f'{label} ({len(paths)}):')
            for rel in paths:
                print(f'  {rel}')


def install(source: Path, target: Path, rel: str) -> None:
    src, dest = source / rel, pack_destination(target, rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink() or dest.exists():
        dest.unlink()
    if src.is_symlink():
        dest.symlink_to(src.readlink())
    else:
        shutil.copy2(src, dest)
        if rel == 'docs/agent-memory/README.md':
            dest.write_bytes(pack_content(source, rel))


def local_hash(path: Path) -> str | None:
    if path.is_symlink():
        return hashlib.sha256(b'link:' + str(path.readlink()).encode()).hexdigest()
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def pack_hash(source: Path, rel: str) -> str | None:
    if (source / rel).is_symlink() or not (source / rel).exists():
        return local_hash(source / rel)
    return hashlib.sha256(pack_content(source, rel)).hexdigest()


def pack_version(source: Path) -> str | None:
    path = source / 'config/agent-pack.version'
    return path.read_text().strip() if path.is_file() else None


def write_lock(source: Path, target: Path, kept: dict[str, str] | None = None,
               owned_base: dict[str, str | None] | None = None, journal: dict[str, Any] | None = None) -> None:
    """Record the pack commit, the hash of every pack file installed unchanged and task_workflow false, which tells
    load_lock (and a pack older than 0.97.0) that this lock is not from before the task workflow's removal.

    When owned_base is given (the project had a lock), a project-owned file whose pack copy changed keeps its old base and is
    recorded in pending_reviews until the project matches the pack copy or accepts it with --accept-review. A file the
    project does not have (derived from another, or deleted) has nothing to merge and records the pack hash.

    The journal learns the hash of the new lock first, so --recover can tell a finished run from one killed before
    this write."""
    files = {rel: pack_hash(source, rel) for rel in pack_paths(source, excluded_skills(target))
             if rel not in PROJECT_OWNED and local_hash(pack_destination(target, rel)) == pack_hash(source, rel)}
    # A file of a skill the project now leaves out, still installed unchanged, keeps its old entry, so that a later
    # --upgrade knows it as the pack's and deletes it.
    excluded = excluded_skills(target)
    lock_path = pack_destination(target, LOCK)
    previous = json.loads(lock_path.read_text()).get('files', {}) if excluded and lock_path.is_file() else {}
    files.update({rel: value for rel, value in previous.items() if rel not in files and in_excluded_skill(rel, excluded)
                  and local_hash(pack_destination(target, rel)) == value})
    files.update(kept or {})
    owned: dict[str, Any] = {}
    pending: dict[str, Any] = {}
    for rel in PROJECT_OWNED:
        upstream = pack_hash(source, rel)
        old = None if owned_base is None else owned_base.get(rel)
        local = local_hash(pack_destination(target, rel))
        if old is not None and upstream != old and local is not None and local != upstream:
            owned[rel] = old
            pending[rel] = upstream
        else:
            owned[rel] = upstream
    commit = (subprocess.run(['git', '-C', str(source), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
              if own_checkout(source) else '')
    lock: dict[str, Any] = {'version': 1, 'source': str(source), 'pack_version': pack_version(source),
            'commit': commit or None,
            'task_workflow': False, 'files': dict(sorted(files.items())),
            'project_owned': owned}
    if pending:
        lock['pending_reviews'] = dict(sorted(pending.items()))
    data = (json.dumps(lock, indent=2) + '\n').encode()
    if journal is not None:
        journal['files'][LOCK]['expected_after_sha256'] = hashlib.sha256(data).hexdigest()
        write_journal(target, journal)
    atomic_bytes(lock_path, data, lock_path.stat().st_mode & 0o7777 if lock_path.is_file() else 0o644)


def load_lock(target: Path) -> dict[str, Any]:
    """Read the lock and refuse entries that are not pack paths inside the project."""
    path = pack_destination(target, LOCK)
    if not path.is_file():
        raise ValueError(f"No {LOCK}; install with --target first")
    try:
        lock = json.loads(path.read_text())
    except ValueError:
        raise ValueError(upgrade_first(target, f"{LOCK} is not valid JSON")) from None
    if not isinstance(lock, dict) or lock.get('version', 1) != 1:
        raise ValueError(f"{LOCK}: unsupported format or version")
    if not isinstance(lock.get('pack_version'), (str, type(None))):
        raise ValueError(f"{LOCK}: pack_version must be a string")
    if not isinstance(lock.get('task_workflow', True), bool):
        raise ValueError(f"{LOCK}: task_workflow must be true or false")
    state = lock_state(target)
    assert state is not None   # the lock file exists
    if not state[0]:
        raise ValueError(upgrade_first(target, f"{LOCK} is from a pack older than 0.97.0 (pack_version "
                                               f"{lock.get('pack_version') or 'absent'}, task_workflow "
                                               f"{json.dumps(lock['task_workflow']) if 'task_workflow' in lock else 'absent'})"))
    files, owned, pending = lock.get('files'), lock.get('project_owned', {}), lock.get('pending_reviews', {})
    if not isinstance(files, dict) or not isinstance(owned, dict) or not isinstance(pending, dict):
        raise ValueError(f"{LOCK}: files, project_owned and pending_reviews must map pack paths to hashes")
    if (set(owned) | set(pending)) - set(PROJECT_OWNED):
        raise ValueError(f"{LOCK}: files, project_owned and pending_reviews must map pack paths to hashes")
    for rel, value in [*files.items(), *owned.items(), *pending.items()]:
        try:
            pack_rel(rel)
        except ValueError as error:
            raise ValueError(f"{LOCK}: {error}") from None
        if not (isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value)) or (rel in files and rel in PROJECT_OWNED):
            raise ValueError(f"{LOCK}: invalid entry {rel}")
    return lock


def upgrade_plan(source: Path, target: Path) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """Three-way compare: lock hash (base), the project's file (local) and the newer pack (upstream)."""
    lock = load_lock(target)
    base = lock['files']
    left_out = excluded_skills(target)
    wanted = set(pack_paths(source, left_out))
    skipped = shadowed(source, target)
    # Old locks also list skills generated from config/commands; sync owns those.
    state = node(target, STATE)
    generated = set(json.loads(state[1])) if state and state[0] == 'file' else set()
    settings = node(target, '.claude/settings.json')
    plan: list[tuple[str, str]] = []
    for rel in sorted({p for p in wanted if p not in PROJECT_OWNED} | set(base) - generated):
        local, old = node_hash(node(target, rel)), base.get(rel)
        upstream = pack_hash(source, rel) if rel in wanted else None
        if rel in skipped and old is None:
            status = 'shadowed'
        elif local == upstream:
            status = 'same'
        elif old is None:
            status = 'add' if local is None else 'conflict'
        elif local == old and upstream is None and rel in LEGACY_FILES and settings and rel.encode() in settings[1]:
            status = 'kept'  # a project hook still runs it; MANUAL MERGE says to remove the hook first
        elif local == old:
            status = 'delete' if upstream is None else 'update'
        elif upstream == old:
            status = 'kept'
        else:
            status = 'conflict'
        if status == 'conflict' and rel not in wanted and in_excluded_skill(rel, left_out):
            status = 'left-out'  # an edited copy of a skill the project leaves out stays, as its own
        plan.append((status, rel))
    # A skill with one edited file stays whole.
    kept_skills = {Path(rel).parts[2].removesuffix('.md') for status, rel in plan if status == 'left-out'}
    plan = [('left-out' if status == 'delete' and in_excluded_skill(rel, kept_skills) else status, rel)
            for status, rel in plan]
    for rel, old in lock.get('project_owned', {}).items():
        upstream, local = pack_hash(source, rel), node_hash(node(target, rel))
        if upstream != old and local is not None and local != upstream:  # an absent file has nothing to merge
            plan.append(('review', rel))
    # A project-owned file new in the pack is copied when absent; one the lock knows was the project's to delete.
    for rel in PROJECT_OWNED:
        if (rel not in lock.get('project_owned', {}) and (source / rel).exists() and node(target, rel) is None
                and not (rel in DERIVED_OWNED and node(target, DERIVED_OWNED[rel]) is not None)):
            plan.append(('add', rel))
    plan += unmanaged_outputs(source, target, kept={rel for status, rel in plan if status == 'kept'})
    return plan, base


def snapshot(paths: Iterable[Path]) -> dict[Path, tuple[Any, ...] | None]:
    """Contents of each path (or None when absent), so a failed apply can be undone."""
    saved: dict[Path, tuple[Any, ...] | None] = {}
    for path in paths:
        if path.is_symlink():
            saved[path] = ('link', path.readlink())
        elif path.is_file():
            saved[path] = ('file', path.read_bytes(), path.stat().st_mode & 0o7777)
        else:
            saved[path] = None
    return saved


def restore(saved: dict[Path, tuple[Any, ...] | None]) -> None:
    for path, entry in saved.items():
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir() and entry is not None:
            path.rmdir()  # an empty directory a rolled-back sync left where a link was
        if entry is None:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        if entry[0] == 'link':
            path.symlink_to(entry[1])
        else:
            path.write_bytes(entry[1])
            os.chmod(path, entry[2])


def accept_reviews(root: Path, paths: Iterable[str], source: Path | None = None) -> int:
    """Record what was reviewed for each accepted project-owned file and clear its pending review: the hash in
    pending_reviews, not that of a newer pack running now, whose change stays to be reviewed. Without a pending review
    only the running pack (source) can say it."""
    lock = load_lock(root)
    pending = dict(lock.get('pending_reviews', {}))
    owned = dict(lock.get('project_owned', {}))
    accepted: list[str] = []
    for raw in paths:
        rel = pack_rel(raw)
        if rel not in PROJECT_OWNED:
            raise ValueError(f"{rel} is not a project-owned file")
        if rel in pending:
            new_hash = pending.pop(rel)
        elif source is not None:
            new_hash = pack_hash(source, rel)
        else:
            raise ValueError(f"{rel} has no pending review in {LOCK}")
        owned[rel] = new_hash
        accepted.append(rel)
    lock['project_owned'] = owned
    if pending:
        lock['pending_reviews'] = dict(sorted(pending.items()))
    else:
        lock.pop('pending_reviews', None)
    pack_destination(root, LOCK).write_text(json.dumps(lock, indent=2) + '\n')
    print("Accepted review: " + ", ".join(accepted))
    return 0


def journal_path(root: Path) -> Path:
    return check_parents(root, root / JOURNAL)


def write_journal(root: Path, data: dict[str, Any]) -> None:
    """Write the upgrade journal atomically under .agents/sync-backups/ (git-ignored), for the owner only: it holds the
    content of the files the upgrade replaces."""
    path = journal_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    ignore = path.parent / '.gitignore'
    if not ignore.exists():
        ignore.write_text('*\n')
    atomic_bytes(path, (json.dumps(data, indent=2) + '\n').encode(), 0o600)


class JournaledRuns:
    """The sync backup IDs of one bootstrap run. append() records each in the journal before sync writes anything,
    so --recover rolls back a sync that was killed between its first write and its end."""

    def __init__(self, root: Path, journal: dict[str, Any] | None, runs: list[str]) -> None:
        self.root, self.journal, self.runs = root, journal, runs

    def append(self, run_id: str) -> None:
        self.runs.append(run_id)
        if self.journal is not None:
            self.journal['sync_runs'] = list(self.runs)
            write_journal(self.root, self.journal)


def build_journal(source: Path, root: Path, plan: list[tuple[str, str]], mode: str) -> dict[str, Any]:
    """Capture pre-change file snapshots and expected post-change hashes before any write. A fresh install has
    none: killed in or after its first sync, it is finished by the same command run again (earlier, the README may miss)."""
    entries: dict[str, Any] = {}
    targets = [(rel, status) for status, rel in plan if status in ('new', 'add', 'update', 'delete')]
    targets.append((LOCK, 'lock'))
    for rel, status in targets:
        dest = pack_destination(root, rel)
        if dest.is_symlink():
            raw = str(dest.readlink()).encode('utf-8')
            before = {'existed': True, 'kind': 'link', 'mode': 0, 'before_sha256': local_hash(dest),
                      'content_b64': base64.b64encode(raw).decode('ascii')}
        elif dest.is_file():
            raw = dest.read_bytes()
            before = {'existed': True, 'kind': 'file', 'mode': dest.stat().st_mode & 0o7777,
                      'before_sha256': local_hash(dest), 'content_b64': base64.b64encode(raw).decode('ascii')}
        else:
            before = {'existed': False, 'kind': None, 'mode': 0, 'before_sha256': None, 'content_b64': None}
        if status == 'delete':
            expected = None
        elif status in ('new', 'add', 'update'):
            expected = pack_hash(source, rel)
        else:
            expected = None  # write_lock fills it in right before it writes the lock
        before['expected_after_sha256'] = expected
        entries[rel] = before
    return {'version': 1, 'mode': mode, 'started_at': datetime.now(UTC).isoformat(),
            'stage': 'copying', 'sync_runs': [], 'files': entries}


def inspect_journal(root: Path) -> dict[str, Any] | None:
    """Classify each journaled path as already-clean, restorable, or kept-local-edit. finished: the new lock, which is
    written last, is in place, so only the removal of the journal is missing."""
    path = journal_path(root)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    restorable, kept_edits, clean = [], [], []
    for rel, entry in sorted(data.get('files', {}).items()):
        dest = pack_destination(root, rel)
        current = local_hash(dest)
        if current == entry.get('before_sha256'):
            clean.append(rel)
        elif current == entry.get('expected_after_sha256'):
            restorable.append(rel)
        else:
            kept_edits.append(rel)
    lock_hash = data.get('files', {}).get(LOCK, {}).get('expected_after_sha256')
    finished = lock_hash is not None and local_hash(pack_destination(root, LOCK)) == lock_hash
    return {'stage': data.get('stage', 'unknown'), 'started_at': data.get('started_at', ''), 'finished': finished,
            'sync_runs': list(data.get('sync_runs', [])), 'restorable': restorable,
            'kept_edits': kept_edits, 'clean': clean, 'raw': data}


def recover_command(root: Path) -> str:
    """The commands that recover: only `upgrade` of the agent-pack command has --recover, also after an init."""
    path = shlex.quote(str(root))
    return f"`agent-pack upgrade --recover {path}` or `python3 scripts/bootstrap.py --target {path} --recover`"


def recover_journal(root: Path, preview: bool = False) -> int:
    """Report or safely restore an interrupted bootstrap/upgrade journal without overwriting local edits."""
    report = inspect_journal(root)
    if report is None:
        print("No interrupted upgrade journal found.")
        return 0
    if report['finished']:
        print("The interrupted run had finished; only its journal is left"
              + (f"; {recover_command(root)} removes it." if preview else " and is removed now."))
        if not preview:
            journal_path(root).unlink(missing_ok=True)
        return int(preview)
    print(f"Interrupted upgrade journal (stage: {report['stage']}):")
    if report['sync_runs']:
        print("  Sync runs to roll back: " + ", ".join(report['sync_runs']))
    if report['restorable']:
        print("  Restorable safely: " + ", ".join(report['restorable']))
    raw_lock = report['raw'].get('files', {}).get(LOCK)
    if (report['stage'] == 'writing-lock' and raw_lock and raw_lock.get('expected_after_sha256') is None
            and LOCK not in report['clean']):  # changed or deleted
        raise ValueError(f"the journal of an older pack does not say whether the run finished, but {LOCK} changed since "
                         f"it began: delete {JOURNAL} to keep the installed files, or restore the lock from Git and run "
                         "--recover again to undo the run")
    if report['kept_edits']:
        print("  Kept (local edits after interruption): " + ", ".join(report['kept_edits']))
    if preview:
        return 1
    problems: list[str] = []
    for run in reversed(report['sync_runs']):
        try:
            sync_pack(root, rollback=run)
        except Exception as error:
            problems.append(f"sync backup {run} not rolled back ({error})")
    # Sync also writes into files the pack copied (AGENTS.md): only now do they show whether someone else edited them.
    report = inspect_journal(root) or report
    files = report['raw'].get('files', {})
    for rel in report['restorable']:
        entry = files[rel]
        dest = pack_destination(root, rel)
        if dest.is_symlink() or dest.is_file():
            dest.unlink()
        if entry['existed']:
            dest.parent.mkdir(parents=True, exist_ok=True)
            raw = base64.b64decode(entry['content_b64'])
            if entry['kind'] == 'link':
                dest.symlink_to(raw.decode('utf-8'))
            else:
                dest.write_bytes(raw)
                os.chmod(dest, entry['mode'])
    if problems:
        raise ValueError("; ".join(problems))
    journal_path(root).unlink(missing_ok=True)
    print(f"Recovered {len(report['restorable'])} file(s); kept {len(report['kept_edits'])} local edit(s).")
    return 0


def bootstrap(target: str | Path | None = None, preview: bool = False, upgrade: bool = False,
              accept_review: Iterable[str] | None = None, recover: bool = False) -> int:
    if recover:
        if upgrade or accept_review:
            raise ValueError("--recover runs alone (or with --preview); upgrade or accept a review after it")
        root = ROOT if target is None else Path(target).resolve()
        return recover_journal(root, preview=preview)
    accepted = list(accept_review or [])
    if accepted and preview and not upgrade:
        raise ValueError("--accept-review cannot be combined with --preview")
    if accepted and not upgrade:
        root = ROOT if target is None else Path(target).resolve()
        refuse_legacy_layout(root)
        if inspect_journal(root) is not None:
            raise ValueError(f"Interrupted upgrade journal found at {JOURNAL}; first run {recover_command(root)}")
        return accept_reviews(root, accepted, source=None if target is None else ROOT)
    if target is None:
        if preview or upgrade:
            raise ValueError("--preview and --upgrade need --target")
        refuse_legacy_layout(ROOT)
        if pack_destination(ROOT, LOCK).is_file():
            load_lock(ROOT)
        sync_pack(ROOT, migrate=True)
        if sync_pack(ROOT, check=True):
            raise ValueError("Pack remains out of sync")
        print(f"Agent pack ready: {ROOT}")
        return 0
    root = Path(target).resolve()
    if inspect_journal(root) is not None:
        if preview:
            return recover_journal(root, preview=True)
        raise ValueError(f"Interrupted upgrade journal found at {JOURNAL}; to restore safe files "
                         f"first run {recover_command(root)}")
    if root.is_dir():
        refuse_legacy_layout(root)
    # Every mode refuses a lock that only pack 0.99 can migrate, before planning or writing.
    old_lock = load_lock(root) if upgrade or (root.is_dir() and pack_destination(root, LOCK).is_file()) else None
    # Catch configuration errors before anything is written (the generator also needs AGENTS.md); shipped prompt
    # files the pack is about to copy are read from the pack.
    if pack_destination(root, 'config/agent-pack.json').is_file() and pack_destination(root, 'AGENTS.md').is_file():
        desired(root, pack=ROOT)
    for name in unknown_excluded(root, ROOT):
        print(f"warning: skills.exclude names {name}, which neither the pack nor the project has", file=sys.stderr)
    fresh = not upgrade and (not root.exists() or not any(root.iterdir()))
    plan, base = upgrade_plan(ROOT, root) if upgrade else (inventory(ROOT, root), {})
    for name in removed_auto_commands(root, ROOT):
        # A command file that stays (the project's own, or an edited copy) is still a command the name starts.
        rel = f'config/commands/{name}.md'
        if ('delete', rel) in plan or not pack_destination(root, rel).is_file():
            print(f"note: invocation.auto_commands names {name}, which the pack removed; delete the name from "
                  "config/agent-pack.json", file=sys.stderr)
    # An edited shipped prompt that the upgrade keeps is the project's copy; check that one too.
    if upgrade and pack_destination(root, 'config/agent-pack.json').is_file() and pack_destination(root, 'AGENTS.md').is_file():
        desired(root, pack=ROOT, kept={rel for status, rel in plan if status == 'kept'})
    accepted_set = set()
    # A pending review of an older pack accepts that pack's copy; a change since then stays to be reviewed.
    reviewed = {rel: value for rel, value in (old_lock or {}).get('pending_reviews', {}).items()
                if value != pack_hash(ROOT, rel)}
    for raw in accepted:
        rel = pack_rel(raw)
        if rel not in PROJECT_OWNED:
            raise ValueError(f"{rel} is not a project-owned file")
        accepted_set.add(rel)
    if accepted_set:
        plan = [(status, rel) for status, rel in plan if not (status == 'review' and rel in accepted_set)]
        plan += [('review', rel) for rel in sorted(accepted_set & set(reviewed))
                 if node(root, rel) is not None and node_hash(node(root, rel)) != pack_hash(ROOT, rel)]
    if preview:
        if upgrade:
            assert old_lock is not None   # --upgrade loaded the lock above
            print(f"Pack version: {old_lock.get('pack_version') or 'unknown'} -> {pack_version(ROOT) or 'unknown'}")
            print(f"Changes: {ROOT / 'docs/agent-pack-changelog.md'}")
        print_inventory(plan)
        print_gaps(integration_gaps(ROOT, root))
        return int(any(status == 'conflict' for status, _ in plan))
    conflicts = [rel for status, rel in plan if status == 'conflict']
    if conflicts:
        raise ValueError("Resolve conflicts first (see --preview): " + ", ".join(conflicts))
    changed = [rel for status, rel in plan if status in ('new', 'add', 'update', 'delete')]
    runs: list[str] = []
    saved: dict[Path, tuple[Any, ...] | None] = {}
    journal = None
    try:
        saved = snapshot([pack_destination(root, rel) for rel in changed + [LOCK]]
                         + ([check_parents(root, root / "README.md")] if fresh else []))
        if not fresh:
            journal = build_journal(ROOT, root, plan, 'upgrade' if upgrade else 'install')
            write_journal(root, journal)
        # Copy only pack paths; never whole client/config/docs directories.
        kept = {}
        for status, rel in plan:
            if status in ('new', 'add', 'update'):
                install(ROOT, root, rel)
            elif status == 'delete':
                path = pack_destination(root, rel)
                path.unlink()
                # Drop the folders the deletion emptied (scripts/fixtures/...); restore() recreates them on rollback.
                while path.parent != root and not any(path.parent.iterdir()):
                    path = path.parent
                    path.rmdir()
            elif status == 'kept':
                kept[rel] = base[rel]
        # A new project gets its own README; an existing one keeps its own.
        if fresh:
            shutil.copy2(ROOT / "templates/README.md", root / "README.md")
        if journal is not None:
            journal['stage'] = 'syncing'
            write_journal(root, journal)
        sync_pack(root, migrate=True, backups=JournaledRuns(root, journal, runs))
        if journal is not None:
            journal['stage'] = 'writing-lock'
            write_journal(root, journal)
        if sync_pack(root, check=True):
            raise ValueError("Pack remains out of sync")
        # The lock is written last, so it never describes a half-applied install.
        owned_base = None
        if old_lock is not None:
            owned_base = {rel: reviewed.get(rel) if rel in accepted_set else value
                          for rel, value in old_lock.get('project_owned', {}).items()}
        write_lock(ROOT, root, kept, owned_base, journal)
        journal_path(root).unlink(missing_ok=True)
    except Exception as error:
        # Undo the sync runs first: their rollback checks the generated files they wrote.
        problems = []
        for run in reversed(runs):
            try:
                sync_pack(root, rollback=run)
            except Exception as rollback_error:
                problems.append(f"sync backup {run} not rolled back ({rollback_error}); run sync_agents.py --rollback {run}")
        try:
            restore(saved)
        except Exception as restore_error:
            problems.append(f"pack files not fully restored ({restore_error}); use git status to finish by hand")
        if not problems:
            journal_path(root).unlink(missing_ok=True)
        detail = f"restored {len(saved)} pack paths and the lock" + (f", rolled back sync {', '.join(runs)}" if runs else "")
        raise ValueError("; ".join([str(error), detail, *problems])) from error
    owned = [rel for status, rel in plan if status in ('project-owned', 'review')]
    if owned:
        print("Kept project files; merge pack changes by hand: " + ", ".join(owned))
    print_gaps(integration_gaps(ROOT, root))
    print(f"Agent pack ready: {root}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path)
    parser.add_argument("--preview", action="store_true", help="list what --target would copy, keep or conflict with; write nothing")
    parser.add_argument("--upgrade", action="store_true", help="update a --target installed from an older pack, using its lock file")
    parser.add_argument("--accept-review", action="append", metavar="PATH", default=[],
                        help="record the current pack hash for a reviewed project-owned file and clear its pending review")
    parser.add_argument("--recover", action="store_true",
                        help="restore safe files from an interrupted upgrade journal without overwriting local edits")
    args = parser.parse_args()
    try:
        raise SystemExit(bootstrap(args.target, args.preview, args.upgrade, args.accept_review, args.recover))
    except (ValueError, OSError) as error:
        parser.exit(1, f"bootstrap: {error}\n")
