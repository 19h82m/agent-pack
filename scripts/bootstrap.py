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
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from sync_agents import CONFIGS, LINKS, ROOT, RULES, STATE, START, END, desired, frontmatter_list, legacy_layout, sync_pack
from sync_backups import BACKUPS, check_parents


PACK_TREES = ('.agents/rules', '.agents/skills', 'config/commands', 'config/subagents', 'scripts', 'templates')
# The pack's own tests and their fixtures stay in the pack: its CI runs them, a project runs doctor.py instead. An
# upgrade deletes the unchanged copies older packs installed.
PACK_ONLY = ('scripts/test_*', 'scripts/fixtures/*')
PACK_FILES = ('.claude/settings.json', 'config/agent-pack.json', 'docs/shared-agent-context.md',
              'docs/agent-memory/README.md', 'docs/agent-memory/CONTRACT.md', '.github/workflows/agent-pack.yml',
              'config/agent-pack.version', 'docs/agent-pack-changelog.md', 'config/cross-check.json',
              'config/parallel.json', 'config/agents.json', 'config/ci-checks.json', 'docs/cross-check.md',
              'AGENTS.md', 'CLAUDE.md', '.gitignore', '.pre-commit-config.yaml')
# Copied only when absent; an existing project keeps its own and merges pack changes by hand.
PROJECT_OWNED = ('AGENTS.md', 'CLAUDE.md', '.gitignore', 'config/agent-pack.json', 'docs/agent-memory/README.md',
                 '.claude/settings.json', '.pre-commit-config.yaml', 'config/cross-check.json', 'config/parallel.json',
                 'config/agents.json', 'config/ci-checks.json')
# A project-owned file an upgrade does not add to a project that has the file it is otherwise derived from: such a
# project keeps working as before and copies the template when it wants the new settings.
DERIVED_OWNED = {'config/agents.json': 'config/cross-check.json'}
LOCK = 'config/agent-pack.lock.json'
JOURNAL = f'{BACKUPS}/upgrade-journal.json'
# Pack files of the Cursor era and of the removed task workflow: a lock may still list them, so an upgrade deletes the
# unchanged ones (the workflow's other files lie in PACK_TREES). Its project-owned settings stay the project's.
LEGACY_FILES = ('.cursor/hooks/sync_claude_rules.py', '.cursor/hooks/bootstrap_claude_memory.py',
                '.cursor/hooks/test_claude_bridge.py', 'docs/task-workflow.md')
LEGACY_OWNED = ('.cursor/hooks.json', 'config/task-workflow.json')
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
         *(('.claude/settings.json', event, 'scripts/notify.py', 'python3 "${CLAUDE_PROJECT_DIR}/scripts/notify.py" --hook')
           for event in ('PreToolUse', 'Notification', 'Stop')),
         *(('.claude/settings.json', event, 'scripts/context_watch.py',
            'python3 "${CLAUDE_PROJECT_DIR}/scripts/context_watch.py" --hook')
           for event in ('PostToolUse', 'UserPromptSubmit')))
LEGACY_HOOKS = ('sync_claude_rules.py', '.cursor/hooks/bootstrap_claude_memory.py')
IGNORED = ('__pycache__', '*.pyc', '.env', '.env.*', '*.local.*')


def pack_paths(source):
    """Relative paths of every pack file or link, without caches, env, local files or generated command skills."""
    commands = {path.stem for path in (source / 'config/commands').glob('*.md')}
    paths = []
    for tree in PACK_TREES:
        for path in sorted((source / tree).rglob('*')):
            rel = path.relative_to(source)
            if any(fnmatch.fnmatch(part, pattern) for part in rel.parts for pattern in IGNORED):
                continue
            if rel.parts[:2] == ('.agents', 'skills') and rel.parts[2] in commands:
                continue  # sync generates these from config/commands
            if any(fnmatch.fnmatch(str(rel), pattern) for pattern in PACK_ONLY):
                continue
            if path.is_symlink() or path.is_file():
                paths.append(str(rel))
    return paths + list(PACK_FILES)


def pack_rel(rel):
    """Refuse a rel that is not a pack path or could leave the project."""
    path = Path(rel)
    if path.is_absolute() or '..' in path.parts or str(path) != rel:
        raise ValueError(f'Invalid pack path: {rel}')
    if (rel not in PACK_FILES and rel not in LEGACY_FILES and rel != LOCK
            and not any(rel.startswith(tree + '/') for tree in PACK_TREES)):
        raise ValueError(f'Not a pack path: {rel}')
    return rel


def pack_destination(root, rel):
    """Target path of a pack-managed rel; refuse anything that could leave the project."""
    return check_parents(root, root / pack_rel(rel))


def pack_content(source, rel):
    """What the pack installs at rel: memory starts with an empty index."""
    data = (source / rel).read_bytes()
    if rel == 'docs/agent-memory/README.md':
        data = re.sub(r"^\| \[.*\n", "", data.decode(), flags=re.M).encode()
    return data


def node(root, rel, view=None):
    """rel in the project after the planned migration: ('link', target), ('file', bytes) or None."""
    view = view or {}
    if Path(rel).is_absolute() or '..' in Path(rel).parts:
        raise ValueError(f'Invalid project path: {rel}')
    if rel in view:
        return view[rel]
    # A directory the migration moves into place holds only what the view lists.
    if any(rel.startswith(prefix) for prefix in view if prefix.endswith('/')):
        return None
    path = check_parents(root, root / rel)
    if path.is_symlink():
        return ('link', str(path.readlink()))
    return ('file', path.read_bytes()) if path.is_file() else None


def node_hash(entry):
    if entry is None:
        return None
    return hashlib.sha256((b'link:' + entry[1].encode()) if entry[0] == 'link' else entry[1]).hexdigest()


def same(source, target, rel, view=None):
    s, t = source / rel, node(target, rel, view)
    if s.is_symlink() or (t and t[0] == 'link'):
        return s.is_symlink() and t is not None and t == ('link', str(s.readlink()))
    return t is not None and t[1] == pack_content(source, rel)


def convert_rule(text):
    """A Cursor .mdc rule as an .agents/rules rule: globs become paths, always-on rules keep neither."""
    text = text.replace('\r\n', '\n')
    match = re.match(r'^---\n(.*?)\n---\n', text, re.S)
    if not match:
        return text  # sync reports the missing frontmatter
    lines = match.group(1).splitlines()
    def span(key):
        for start, line in enumerate(lines):
            if line.startswith(key + ':'):
                end = start + 1
                while end < len(lines) and re.match(r'\s*- ', lines[end]):
                    end += 1
                return start, end
        return None
    always = any(re.fullmatch(r'alwaysApply:\s*true\s*', line) for line in lines)
    globs, paths = span('globs'), span('paths')
    for drop in sorted([s for s in (globs if always or paths else None, paths if always else None) if s], reverse=True):
        del lines[drop[0]:drop[1]]
    if not always and (paths or globs):
        start, end = span('paths') or span('globs')
        value = lines[start].split(':', 1)[1].strip()
        # Claude Code reads paths as a list; Cursor also accepts a comma-separated string. Commas inside
        # {a,b} belong to the glob.
        items = [item.strip().strip('"').strip("'") for item in re.split(r',(?![^{]*\})', value.strip('[]')) if item.strip()]
        if value and not items or not value and end == start + 1:
            del lines[start]
        elif value:
            lines[start:start + 1] = ['paths:'] + [f'  - "{item}"' for item in items]
        else:
            lines[start:end] = ['paths:'] + ['  - ' + line.lstrip()[2:] for line in lines[start + 1:end]]
    return '---\n' + '\n'.join(lines) + '\n---\n' + text[match.end():]


def cursor_migration(root):
    """Plan moving a Cursor-era layout into .agents/: (operations, view, moves, conflicts).

    Rules move to .agents/rules as .md (their old .claude/rules copies go), skills move to .agents/skills,
    and pack-generated Cursor files are deleted. view maps each touched path to its planned node."""
    operations, view, moves, conflicts = [], {}, [], []
    def gone(rel):
        operations.append(('delete', rel))
        view[rel] = None
    def exists(rel):
        return node(root, rel) is not None
    rules = check_parents(root, root / '.cursor/rules')
    for path in sorted(rules.rglob('*.mdc')) if rules.is_dir() and not rules.is_symlink() else []:
        sub = path.relative_to(rules).with_suffix('.md').as_posix()
        source, dest, copy = f'.cursor/rules/{sub[:-3]}.mdc', f'{RULES}/{sub}', f'.claude/rules/{sub}'
        if path.is_symlink():
            conflicts.append(f'{source} (a link; replace it with the file it points to first)')
            continue
        text = path.read_text()
        front = re.match(r'^---\r?\n(.*?)\r?\n---', text, re.S)
        globs, paths = (frontmatter_list(front.group(1), key) for key in ('globs', 'paths')) if front else (None, None)
        if globs and paths and globs != paths:
            conflicts.append(f'{source} (globs and paths differ; keep one list)')
            continue
        claude = node(root, copy)
        if exists(dest):
            conflicts.append(f'{dest} (would receive {source})')
            continue
        if claude and claude[0] == 'file' and claude[1] != text.encode():
            conflicts.append(f'{copy} (differs from {source}; merge the two copies first)')
            continue
        data = convert_rule(text).encode()
        operations.append(('write', dest, data))
        view[dest] = ('file', data)
        gone(source)
        if claude:
            gone(copy)
        moves.append(f'{source} -> {dest}')
    skills = check_parents(root, root / '.cursor/skills')
    if skills.is_dir() and not skills.is_symlink():
        link = node(root, '.agents/skills')
        if link not in (None, ('link', '../.cursor/skills')) or check_parents(root, root / '.agents/skills').is_dir() and link is None:
            conflicts.append('.agents/skills (exists beside .cursor/skills; merge them first)')
        else:
            if link:
                gone('.agents/skills')
            operations.append(('rename', '.cursor/skills', '.agents/skills'))
            view.update({'.cursor/skills/': None, '.agents/skills/': None})
            for path in skills.rglob('*'):
                if path.is_symlink() or path.is_file():
                    sub = path.relative_to(skills).as_posix()
                    view['.agents/skills/' + sub] = node(root, '.cursor/skills/' + sub)
            moves.append('.cursor/skills/ -> .agents/skills/')
    if node(root, '.claude/agents') == ('link', '../.cursor/agents'):
        gone('.claude/agents')
        view['.claude/agents/'] = None
        moves.append('.claude/agents link -> generated directory')
    old_state = check_parents(root, root / '.cursor/agent-pack-state.json')
    if old_state.is_file():
        state, old = {}, json.loads(old_state.read_text())
        if not isinstance(old, dict):
            raise ValueError('.cursor/agent-pack-state.json must be an object')
        for rel, value in old.items():
            if rel == '.cursor/mcp.json' or re.fullmatch(r'\.cursor/agents/[a-z][a-z0-9-]*\.md', rel):
                current = node(root, rel)
                if current is not None and node_hash(current) != value:
                    conflicts.append(f'{rel} (generated file edited; move its settings to config/agent-pack.json)')
                elif current is not None:
                    gone(rel)
                    moves.append(f'delete {rel} (generated for Cursor)')
            elif re.fullmatch(r'\.cursor/skills/[a-z0-9-]+/(?:SKILL\.md|agents/openai\.yaml)', rel):
                state['.agents/skills/' + rel[len('.cursor/skills/'):]] = value
            elif rel.startswith('.cursor/'):
                conflicts.append(f'.cursor/agent-pack-state.json (unexpected entry {rel})')
            else:
                state[rel] = value  # sync validates the remaining managed paths
        if exists(STATE):
            conflicts.append(f'{STATE} (exists beside .cursor/agent-pack-state.json)')
        data = (json.dumps(state, indent=2, ensure_ascii=False) + '\n').encode()
        operations.append(('write', STATE, data))
        view[STATE] = ('file', data)
        gone('.cursor/agent-pack-state.json')
        moves.append(f'.cursor/agent-pack-state.json -> {STATE}')
    if exists('.cursor/rules-sync-state.json'):
        gone('.cursor/rules-sync-state.json')
    return operations, view, moves, conflicts


def migrate(root, operations):
    """Apply a cursor_migration plan; return a function that undoes it."""
    saved = snapshot([check_parents(root, root / op[1]) for op in operations if op[0] != 'rename'])
    renamed = []
    def undo():
        for source, dest in reversed(renamed):
            os.rename(root / dest, root / source)
        restore(saved)
    try:
        for op in operations:
            path = check_parents(root, root / op[1])
            if op[0] == 'write':
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(op[2])
            elif op[0] == 'delete':
                path.unlink()
            else:
                dest = check_parents(root, root / op[2])
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.rename(path, dest)
                renamed.append((op[1], op[2]))
        rules = root / '.cursor/rules'
        for directory in [*sorted((p for p in rules.rglob('*') if p.is_dir()), reverse=True), rules] if rules.is_dir() else []:
            if not any(directory.iterdir()):
                directory.rmdir()
    except Exception:
        undo()
        raise
    return undo


def shadowed(source, target, view=None):
    """Pack rules the project already has under the same name in another folder, mapped to that project rule.

    They are not installed, so an always-on rule such as karpathy-guidelines is not loaded twice."""
    view = view or {}
    rules = check_parents(target, target / RULES)
    found = {p.relative_to(target).as_posix() for p in rules.rglob('*.md')} if rules.is_dir() else set()
    found |= {rel for rel in view if rel.startswith(RULES + '/')}
    names = {}
    for rel in sorted(found):
        if node(target, rel, view) is not None:
            names.setdefault(posixpath.basename(rel), []).append(rel)
    result = {}
    for rel in pack_paths(source):
        others = [other for other in names.get(posixpath.basename(rel), []) if other != rel]
        if rel.startswith(RULES + '/') and others:
            result[rel] = others[0]
    return result


def unmanaged_outputs(source, target, view=None):
    """Conflicts: existing files at the paths of generated MCP and agent files that the project's state does not list;
    their content must be migrated into config/agent-pack.json first."""
    state = node(target, STATE, view)
    known = set(json.loads(state[1])) if state and state[0] == 'file' else set()
    config = target / 'config/agent-pack.json'
    agents = json.loads((config if config.exists() else source / 'config/agent-pack.json').read_text()).get('agents', {})
    outputs = [*CONFIGS] + [f'{d}/{name}.{ext}' for name in agents for d, ext in (
        ('.claude/agents', 'md'), ('.opencode/agents', 'md'), ('.codex/agents', 'toml'), ('.agents/agents', 'md'))]
    # Sync takes over an unlisted file whose content it would write anyway.
    try:
        wanted = desired(target)
    except (ValueError, OSError):
        wanted = {}
    return [('conflict', rel) for rel in outputs if rel not in known and (found := node(target, rel, view)) is not None
            and not (rel in wanted and found[0] == 'file' and found[1] == wanted[rel].encode())]


def inventory(source, target, view=None):
    """Classify every pack path as new, same, project-owned, shadowed, conflict or replaced (link migration)."""
    plan = []
    skipped = shadowed(source, target, view)
    for rel in pack_paths(source):
        pack_rel(rel)
        if rel in skipped:
            status = 'shadowed'
        elif node(target, rel, view) is None:
            status = 'new'
        elif same(source, target, rel, view):
            status = 'same'
        elif rel in PROJECT_OWNED:
            status = 'project-owned'
        else:
            status = 'conflict'
        plan.append((status, rel))
    plan += unmanaged_outputs(source, target, view)
    # Sync with migrate archives these and puts the link in their place.
    for rel, link in LINKS.items():
        path = check_parents(target, target / rel)
        if (path.exists() or path.is_symlink()) and node(target, rel, view) != ('link', link):
            plan.append(('replaced', rel))
    return plan


def commands(value):
    """Every command string in a hook configuration."""
    if isinstance(value, dict):
        return [c for k, v in value.items() for c in ([v] if k == 'command' and isinstance(v, str) else commands(v))]
    return [c for item in value for c in commands(item)] if isinstance(value, list) else []


def cross_check_reports(root):
    """The folder of cross-check runs that config/cross-check.json names, else the default."""
    try:
        found = json.loads((root / 'config/cross-check.json').read_text()).get('reports_dir')
    except (OSError, ValueError, AttributeError):
        found = None
    return (found if isinstance(found, str) and found.strip() else 'reports/cross-check').strip().rstrip('/')


def integration_gaps(source, root, view=None):
    """What the project's own files still need or still refer to; the pack copy counts when a file is absent."""
    gaps = []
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
    for rel, event, script, wanted in HOOKS:
        path = pack_destination(root, rel)
        if not path.is_file():
            continue  # bootstrap installs the pack's copy
        try:
            found = commands(json.loads(path.read_text()).get('hooks', {}).get(event, []))
        except (ValueError, AttributeError):
            found = []
        if not any(script in command and '--hook' in command for command in found):
            gaps.append(f'{rel}: add a {event} hook with command {wanted}')
    settings = pack_destination(root, '.claude/settings.json')
    try:
        found = commands(json.loads(settings.read_text()).get('hooks', {})) if settings.is_file() else []
    except (ValueError, AttributeError):
        found = []
    for command in sorted({c for c in found if any(script in c for script in LEGACY_HOOKS)}):
        gaps.append(f'.claude/settings.json: remove the Cursor-era hook {command}')
    for rel in ('CLAUDE.md', 'AGENTS.md'):
        path = pack_destination(root, rel)
        text = path.read_text() if path.is_file() else ''
        if START in text and END in text:
            text = text[:text.index(START)] + text[text.index(END):]
        if '.cursor/' in text:
            gaps.append(f'{rel}: still refers to .cursor/; rules are in {RULES}/ and skills in .agents/skills/')
    rules = check_parents(root, root / RULES)
    found = {p.relative_to(root).as_posix() for p in rules.rglob('*.md')} if rules.is_dir() else set()
    stale = sorted(rel for rel in found | {r for r in view or {} if r.startswith(RULES + '/')}
                   if not (source / rel).is_file() and (node(root, rel, view) or ('link',))[0] == 'file'
                   and b'.cursor/' in node(root, rel, view)[1])
    if stale:
        gaps.append(f'{RULES}: {len(stale)} project rules still refer to .cursor/ ({", ".join(stale)})')
    for rel, other in shadowed(source, root, view).items():
        if node(root, rel, view) is not None:
            gaps.append(f'{rel}: duplicates the project rule {other}; delete one of them')
    cursor = check_parents(root, root / '.cursor')
    left = sorted(p.relative_to(root).as_posix() for p in cursor.rglob('*') if (p.is_file() or p.is_symlink())
                  and '.cursor/agent-sync-backups/' not in p.relative_to(root).as_posix() + '/'
                  and node(root, p.relative_to(root).as_posix(), view) is not None) if cursor.is_dir() else []
    for rel in left:
        if rel.startswith('.cursor/agents/') and rel.endswith('.md'):
            gaps.append(f'{rel}: Cursor subagent; define shared agents in config/agent-pack.json (model fields are '
                        'not translated) or keep a Claude Code copy in .claude/agents/')
    if left:
        gaps.append(f'.cursor/: the pack no longer reads it; {len(left)} files remain ('
                    + ', '.join(sorted({rel.split('/')[1] for rel in left})) + '); keep what Cursor still needs, delete the rest')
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


def excludes(text):
    """Compiled exclude patterns of a pre-commit config: plain values and | or > blocks; unreadable ones are skipped."""
    patterns, lines = [], text.splitlines()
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


def print_moves(moves):
    if moves:
        print(f'MIGRATE FROM CURSOR ({len(moves)}):')
        for move in moves:
            print(f'  {move}')


def print_gaps(gaps):
    if gaps:
        print(f'MANUAL MERGE ({len(gaps)}):')
        for gap in gaps:
            print(f'  {gap}')


def print_inventory(plan):
    labels = {'new': 'NEW (copied)', 'same': 'SAME (unchanged)',
              'project-owned': 'PROJECT-OWNED (kept; merge pack changes by hand)',
              'replaced': 'REPLACED (archived in a sync backup, then linked)',
              'add': 'ADD (new in the pack)', 'update': 'UPDATE (changed in the pack)',
              'delete': 'DELETE (removed from the pack)', 'kept': 'KEPT (changed only in the project)',
              'review': 'REVIEW (pack changed a project-owned file; merge by hand)',
              'shadowed': 'SKIPPED (the project has a rule with this name in another folder)',
              'conflict': 'CONFLICT (resolve before migrating)'}
    for status, label in labels.items():
        paths = [rel for s, rel in plan if s == status]
        if paths and status == 'same':
            print(f'{label}: {len(paths)}')
        elif paths:
            print(f'{label} ({len(paths)}):')
            for rel in paths:
                print(f'  {rel}')


def install(source, target, rel):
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


def local_hash(path):
    if path.is_symlink():
        return hashlib.sha256(b'link:' + str(path.readlink()).encode()).hexdigest()
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def pack_hash(source, rel):
    if (source / rel).is_symlink() or not (source / rel).exists():
        return local_hash(source / rel)
    return hashlib.sha256(pack_content(source, rel)).hexdigest()


def pack_version(source):
    path = source / 'config/agent-pack.version'
    return path.read_text().strip() if path.is_file() else None


def write_lock(source, target, kept=None, owned_base=None):
    """Record the pack commit, the hash of every pack file installed unchanged and, for an older pack that reads this
    lock, that the removed task workflow is not installed.

    When owned_base is given (an upgrade), a project-owned file whose pack copy changed keeps its old base and is
    recorded in pending_reviews until the project matches the pack copy or accepts it with --accept-review."""
    files = {rel: pack_hash(source, rel) for rel in pack_paths(source)
             if rel not in PROJECT_OWNED and local_hash(pack_destination(target, rel)) == pack_hash(source, rel)}
    files.update(kept or {})
    owned, pending = {}, {}
    for rel in PROJECT_OWNED:
        upstream = pack_hash(source, rel)
        old = None if owned_base is None else owned_base.get(rel)
        if old is not None and upstream != old and local_hash(pack_destination(target, rel)) != upstream:
            owned[rel] = old
            pending[rel] = upstream
        else:
            owned[rel] = upstream
    result = subprocess.run(['git', '-C', str(source), 'rev-parse', 'HEAD'], capture_output=True, text=True)
    lock = {'version': 1, 'source': str(source), 'pack_version': pack_version(source),
            'commit': result.stdout.strip() if result.returncode == 0 else None,
            'task_workflow': False, 'files': dict(sorted(files.items())),
            'project_owned': owned}
    if pending:
        lock['pending_reviews'] = dict(sorted(pending.items()))
    pack_destination(target, LOCK).write_text(json.dumps(lock, indent=2) + '\n')


def legacy_base(target, files):
    """Lock entries of Cursor-era pack paths under their new names.

    An unedited rule's base becomes the hash of its converted text; an edited or deleted one keeps the old
    .mdc hash, which never matches, so the pack cannot overwrite or re-add it without a conflict."""
    result = {}
    for rel, value in files.items():
        legal = '..' not in Path(rel).parts and not Path(rel).is_absolute()
        if legal and rel.startswith('.cursor/skills/'):
            result['.agents/skills/' + rel[len('.cursor/skills/'):]] = value
        elif legal and rel.startswith('.cursor/rules/') and rel.endswith('.mdc'):
            path = check_parents(target, target / rel)
            if path.is_file() and not path.is_symlink() and local_hash(path) == value:
                value = hashlib.sha256(convert_rule(path.read_text()).encode()).hexdigest()
            result[f'{RULES}/{rel[len(".cursor/rules/"):-4]}.md'] = value
        else:
            result[rel] = value
    return result


def load_lock(target):
    """Read the lock and refuse entries that are not pack paths inside the project."""
    path = pack_destination(target, LOCK)
    if not path.is_file():
        raise ValueError(f"No {LOCK}; install with --target first")
    lock = json.loads(path.read_text())
    if not isinstance(lock, dict) or lock.get('version', 1) != 1:
        raise ValueError(f"{LOCK}: unsupported format or version")
    if not isinstance(lock.get('pack_version'), (str, type(None))):
        raise ValueError(f"{LOCK}: pack_version must be a string")
    if not isinstance(lock.setdefault('task_workflow', True), bool):
        raise ValueError(f"{LOCK}: task_workflow must be true or false")
    files, owned, pending = lock.get('files'), lock.get('project_owned', {}), lock.get('pending_reviews', {})
    if not isinstance(files, dict) or not isinstance(owned, dict) or not isinstance(pending, dict):
        raise ValueError(f"{LOCK}: files, project_owned and pending_reviews must map pack paths to hashes")
    files = lock['files'] = legacy_base(target, files)
    owned = lock['project_owned'] = {rel: value for rel, value in owned.items() if rel not in LEGACY_OWNED}
    pending = lock['pending_reviews'] = {rel: value for rel, value in pending.items() if rel not in LEGACY_OWNED}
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


def upgrade_plan(source, target, view=None):
    """Three-way compare: lock hash (base), the project's file (local) and the newer pack (upstream)."""
    lock = load_lock(target)
    base = lock['files']
    wanted = set(pack_paths(source))
    skipped = shadowed(source, target, view)
    # Old locks also list skills generated from config/commands; sync owns those.
    state = node(target, STATE, view)
    generated = set(json.loads(state[1])) if state and state[0] == 'file' else set()
    settings = node(target, '.claude/settings.json', view)
    plan = []
    for rel in sorted({p for p in wanted if p not in PROJECT_OWNED} | set(base) - generated):
        local, old = node_hash(node(target, rel, view)), base.get(rel)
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
        plan.append((status, rel))
    for rel, old in lock.get('project_owned', {}).items():
        upstream = pack_hash(source, rel)
        if upstream != old and node_hash(node(target, rel, view)) != upstream:
            plan.append(('review', rel))
    # A project-owned file new in the pack is copied when absent; one the lock knows was the project's to delete.
    for rel in PROJECT_OWNED:
        if (rel not in lock.get('project_owned', {}) and (source / rel).exists() and node(target, rel, view) is None
                and not (rel in DERIVED_OWNED and node(target, DERIVED_OWNED[rel], view) is not None)):
            plan.append(('add', rel))
    plan += unmanaged_outputs(source, target, view)
    return plan, base


def snapshot(paths):
    """Contents of each path (or None when absent), so a failed apply can be undone."""
    saved = {}
    for path in paths:
        if path.is_symlink():
            saved[path] = ('link', path.readlink())
        elif path.is_file():
            saved[path] = ('file', path.read_bytes(), path.stat().st_mode & 0o7777)
        else:
            saved[path] = None
    return saved


def restore(saved):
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


def accept_reviews(root, paths, source=None):
    """Record the current pack hash for each accepted project-owned file and clear its pending review."""
    lock = load_lock(root)
    pending = dict(lock.get('pending_reviews', {}))
    owned = dict(lock.get('project_owned', {}))
    accepted = []
    for raw in paths:
        rel = pack_rel(raw)
        if rel not in PROJECT_OWNED:
            raise ValueError(f"{rel} is not a project-owned file")
        if source is not None:
            new_hash = pack_hash(source, rel)
            pending.pop(rel, None)
        else:
            if rel not in pending:
                raise ValueError(f"{rel} has no pending review in {LOCK}")
            new_hash = pending.pop(rel)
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


def journal_path(root):
    return check_parents(root, root / JOURNAL)


def write_journal(root, data):
    """Write the upgrade journal atomically under .agents/sync-backups/ (git-ignored)."""
    path = journal_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    ignore = path.parent / '.gitignore'
    if not ignore.exists():
        ignore.write_text('*\n')
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    os.replace(tmp, path)


def build_journal(source, root, plan, fresh, mode):
    """Capture pre-change file snapshots and expected post-change hashes before any write."""
    entries = {}
    targets = [(rel, status) for status, rel in plan if status in ('new', 'add', 'update', 'delete')]
    targets.append((LOCK, 'lock'))
    if fresh:
        targets.append(('README.md', 'readme'))
    for rel, status in targets:
        dest = check_parents(root, root / rel) if rel == 'README.md' else pack_destination(root, rel)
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
        elif status == 'readme':
            expected = local_hash(source / 'templates/README.md')
        else:
            expected = None  # lock hash is written last; any changed lock is not expected before completion
        before['expected_after_sha256'] = expected
        entries[rel] = before
    return {'version': 1, 'mode': mode, 'started_at': datetime.now(UTC).isoformat(),
            'stage': 'copying', 'sync_runs': [], 'files': entries}


def inspect_journal(root):
    """Classify each journaled path as already-clean, restorable, or kept-local-edit."""
    path = journal_path(root)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    restorable, kept_edits, clean = [], [], []
    for rel, entry in sorted(data.get('files', {}).items()):
        dest = check_parents(root, root / rel) if rel == 'README.md' else pack_destination(root, rel)
        current = local_hash(dest)
        if current == entry.get('before_sha256'):
            clean.append(rel)
        elif current == entry.get('expected_after_sha256'):
            restorable.append(rel)
        else:
            kept_edits.append(rel)
    return {'stage': data.get('stage', 'unknown'), 'started_at': data.get('started_at', ''),
            'sync_runs': list(data.get('sync_runs', [])), 'restorable': restorable,
            'kept_edits': kept_edits, 'clean': clean, 'raw': data}


def recover_journal(root, preview=False):
    """Report or safely restore an interrupted bootstrap/upgrade journal without overwriting local edits."""
    report = inspect_journal(root)
    if report is None:
        print("No interrupted upgrade journal found.")
        return 0
    print(f"Interrupted upgrade journal (stage: {report['stage']}):")
    if report['sync_runs']:
        print("  Sync runs to roll back: " + ", ".join(report['sync_runs']))
    if report['restorable']:
        print("  Restorable safely: " + ", ".join(report['restorable']))
    if report['kept_edits']:
        print("  Kept (local edits after interruption): " + ", ".join(report['kept_edits']))
    if preview:
        return 1
    problems = []
    for run in reversed(report['sync_runs']):
        try:
            sync_pack(root, rollback=run)
        except Exception as error:
            problems.append(f"sync backup {run} not rolled back ({error})")
    files = report['raw'].get('files', {})
    for rel in report['restorable']:
        entry = files[rel]
        dest = check_parents(root, root / rel) if rel == 'README.md' else pack_destination(root, rel)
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


def bootstrap(target=None, preview=False, upgrade=False, drop_task_workflow=False, accept_review=None, recover=False):
    """drop_task_workflow: the consent an upgrade needs to delete the removed task workflow from a project that has it."""
    if recover:
        root = ROOT if target is None else Path(target).resolve()
        return recover_journal(root, preview=preview)
    accepted = list(accept_review or [])
    if accepted and preview and not upgrade:
        raise ValueError("--accept-review cannot be combined with --preview")
    if accepted and not upgrade:
        root = ROOT if target is None else Path(target).resolve()
        return accept_reviews(root, accepted, source=None if target is None else ROOT)
    if target is None:
        if preview or upgrade or drop_task_workflow:
            raise ValueError("--preview, --upgrade and --no-task-workflow need --target")
        if legacy_layout(ROOT):
            operations, _, moves, conflicts = cursor_migration(ROOT)
            if conflicts:
                raise ValueError("Resolve conflicts first: " + ", ".join(conflicts))
            undo = migrate(ROOT, operations)
            try:
                sync_pack(ROOT, migrate=True)
            except Exception:
                undo()
                raise
            print_moves(moves)
        sync_pack(ROOT, migrate=True)
        if sync_pack(ROOT, check=True):
            raise ValueError("Pack remains out of sync")
        print(f"Agent pack ready: {ROOT}")
        return 0
    root = Path(target).resolve()
    if inspect_journal(root) is not None:
        if preview:
            return recover_journal(root, preview=True)
        raise ValueError(f"Interrupted upgrade journal found at {JOURNAL}; run with --recover to restore safe files first")
    # An upgrade must not drop the workflow silently from a project that still has it.
    old_lock = load_lock(root) if upgrade else None
    if upgrade and not drop_task_workflow and old_lock['task_workflow']:
        raise ValueError(f"{root} has, or may have (an old lock), the task workflow, which the pack no longer has; pass --no-task-workflow to remove it")
    # Catch configuration errors before anything is written (the generator also needs AGENTS.md).
    if pack_destination(root, 'config/agent-pack.json').is_file() and pack_destination(root, 'AGENTS.md').is_file():
        desired(root)
    fresh = not upgrade and (not root.exists() or not any(root.iterdir()))
    operations, view, moves, moved_conflicts = cursor_migration(root) if root.is_dir() else ([], {}, [], [])
    plan, base = upgrade_plan(ROOT, root, view) if upgrade else (inventory(ROOT, root, view), {})
    accepted_set = set()
    for raw in accepted:
        rel = pack_rel(raw)
        if rel not in PROJECT_OWNED:
            raise ValueError(f"{rel} is not a project-owned file")
        accepted_set.add(rel)
    if accepted_set:
        plan = [(status, rel) for status, rel in plan if not (status == 'review' and rel in accepted_set)]
    plan += [('conflict', rel) for rel in moved_conflicts]
    if preview:
        if upgrade:
            print(f"Pack version: {old_lock.get('pack_version') or 'unknown'} -> {pack_version(ROOT) or 'unknown'}")
        print_moves(moves)
        print_inventory(plan)
        print_gaps(integration_gaps(ROOT, root, view))
        return int(any(status == 'conflict' for status, _ in plan))
    conflicts = [rel for status, rel in plan if status == 'conflict']
    if conflicts:
        raise ValueError("Resolve conflicts first (see --preview): " + ", ".join(conflicts))
    changed = [rel for status, rel in plan if status in ('new', 'add', 'update', 'delete')]
    runs, saved, undo, journal = [], {}, None, None
    try:
        # Move the Cursor-era sources first, so pack paths never resolve through the old links.
        undo = migrate(root, operations) if operations else None
        saved = snapshot([pack_destination(root, rel) for rel in changed + [LOCK]]
                         + ([check_parents(root, root / "README.md")] if fresh else []))
        if not fresh:
            journal = build_journal(ROOT, root, plan, fresh, 'upgrade' if upgrade else 'install')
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
        sync_pack(root, migrate=True, backups=runs)
        if journal is not None:
            journal['stage'] = 'writing-lock'
            journal['sync_runs'] = list(runs)
            write_journal(root, journal)
        if sync_pack(root, check=True):
            raise ValueError("Pack remains out of sync")
        # The lock is written last, so it never describes a half-applied install.
        owned_base = None
        if upgrade:
            owned_base = {rel: value for rel, value in old_lock.get('project_owned', {}).items() if rel not in accepted_set}
        write_lock(ROOT, root, kept, owned_base)
        journal_path(root).unlink(missing_ok=True)
    except Exception as error:
        # Undo the sync runs first: their rollback checks the generated files they wrote.
        problems = []
        for run in reversed(runs):
            try:
                sync_pack(root, rollback=run)
            except Exception as rollback_error:
                problems.append(f"sync backup {run} not rolled back ({rollback_error}); run sync_agents.py --rollback {run}")
        for step, name in ((lambda: restore(saved), 'pack files'), (undo, 'Cursor migration')):
            try:
                step and step()
            except Exception as restore_error:
                problems.append(f"{name} not fully restored ({restore_error}); use git status to finish by hand")
        if not problems:
            journal_path(root).unlink(missing_ok=True)
        detail = (f"restored {len(saved)} pack paths and the lock" + (f", rolled back sync {', '.join(runs)}" if runs else "")
                  + (", undid the Cursor migration" if undo else ""))
        raise ValueError("; ".join([str(error), detail, *problems])) from error
    print_moves(moves)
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
    parser.add_argument("--no-task-workflow", dest="drop_task_workflow", action="store_true",
                        help="with --upgrade: remove the task workflow, which the pack no longer has, from a project that has it")
    parser.add_argument("--accept-review", action="append", metavar="PATH", default=[],
                        help="record the current pack hash for a reviewed project-owned file and clear its pending review")
    parser.add_argument("--recover", action="store_true",
                        help="restore safe files from an interrupted upgrade journal without overwriting local edits")
    args = parser.parse_args()
    try:
        raise SystemExit(bootstrap(args.target, args.preview, args.upgrade, args.drop_task_workflow,
                                   args.accept_review, args.recover))
    except (ValueError, OSError) as error:
        parser.exit(1, f"bootstrap: {error}\n")
