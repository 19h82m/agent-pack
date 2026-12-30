#!/usr/bin/env python3
"""Health report of the agent pack in a project: sync, memory, integration, lock and clients. It leaves project files
unchanged; the sync check opens a lock file in the system temp directory."""
import argparse
import json
import os
import re
from pathlib import Path
from typing import cast

from bootstrap import LOCK, integration_gaps, load_lock, local_hash, pack_version
from check_clients import readiness, too_old
from check_levels import load_levels
from check_memory import candidates, inspect_memory
from clients import CLIENT_NAMES as CLIENTS
from context_watch import window
from irreversible_guard import load as guard_config
from preflight import workflow_drift
from queue_state import parallel_errors
from review_bench import load_config as review_bench_config
from run_usage import load_config as usage_config
from sessions import tracker_config
from skill_shell_guard import PACK_ALLOWED, findings as skill_shell_findings
from sync_agents import (
    ANTIGRAVITY_HOOKS,
    DEFAULT_CONTEXT_WARN_PERCENT,
    ROOT,
    claude_imports_agents,
    context_warn_percent,
    excluded_skills,
    json_text,
    known_skills,
    load_rules,
    sync_pack,
)
from worktrees import inspect_worktrees


def checks(root: Path, timeout: float = 10) -> list[tuple[str, str, str]]:
    """(level, area, detail) for every check; level is OK, WARN or FAIL."""
    results = []
    try:
        drift = sync_pack(root, check=True)
        results.append(('FAIL', 'sync', f"out of sync: {', '.join(drift)}; run python3 scripts/sync_agents.py") if drift else ('OK', 'sync', 'generated files match'))
    except (ValueError, OSError) as error:
        results.append(('FAIL', 'sync', str(error)))
    errors, warnings = inspect_memory(root / 'docs/agent-memory', root=root)
    results += [('FAIL', 'memory', error) for error in errors] + [('WARN', 'memory', warning) for warning in warnings]
    if not errors and not warnings:
        results.append(('OK', 'memory', 'notes valid'))
    if not errors:
        waiting = candidates(root / 'docs/agent-memory')
        if waiting:
            results.append(('OK', 'memory', f'{len(waiting)} candidate notes to confirm or deprecate with a checked '
                                           f'source or your decision: {", ".join(waiting)}'))
    results.append(context_size(root))
    results += mcp_warnings(root)
    gaps = integration_gaps(root, root)
    results += [('WARN', 'integration', gap) for gap in gaps] or [('OK', 'integration', 'hooks, ignores and pre-commit')]
    version = pack_version(root)
    if (root / LOCK).is_file():
        try:
            lock = load_lock(root)
            installed = lock.get('pack_version')
            results.append(('OK', 'lock', f'pack {version}') if installed == version
                           else ('WARN', 'lock', f'lock records pack {installed}, config/agent-pack.version is {version}; '
                                                 + upgrade_hint(root, lock.get('source'))))
            newer = newer_source(root, lock.get('source'), version)
            if newer:
                results.append(('WARN', 'lock', newer))
            for rel, upstream in sorted(lock.get('pending_reviews', {}).items()):
                if local_hash(root / rel) not in (None, upstream):  # an absent file has nothing to merge
                    results.append(('WARN', 'lock', f"pending review: {rel} (merge pack changes, then run "
                                                    f"python3 scripts/bootstrap.py --accept-review {rel})"))
        except (ValueError, OSError) as error:
            results.append(('FAIL', 'lock', str(error)))
    else:
        results.append(('OK', 'lock', f'pack source {version} (no lock)'))
    for client in CLIENTS:
        found = readiness(client, root, timeout)
        login = {True: 'logged in', False: 'not logged in', None: 'login unknown'}[found['logged_in']]
        results.append(('OK', client, f"{found['version']}; {login}") if found['version'] else
                       ('WARN', client, 'not installed or --version failed'))
        if found['version'] and (why := too_old(client, found['version'])):
            results[-1] = ('WARN', client, f"{found['version']}; {login}; {why}")
    hooks = root / '.agents/hooks.json'  # the pack's generated file runs only pack scripts
    try:
        generated = hooks.is_file() and not hooks.is_symlink() and hooks.read_bytes() == json_text(
            ANTIGRAVITY_HOOKS).encode()
    except OSError:  # unreadable: warn, as for any other file there
        generated = False
    if os.path.lexists(hooks) and not generated:
        results.append(('WARN', 'antigravity', '.agents/hooks.json differs from the pack\'s generated file: agy runs its '
                                               'commands, also in a project that is not trusted; keep it only if you '
                                               'know what they do'))
    allowed = codex_allow_rules()
    if allowed:
        results.append(('WARN', 'codex', f"{len(allowed)} rules in ~/.codex/rules allow a command, which then runs outside "
                                         "Codex's sandbox in your own sessions (/ap-cross-check ignores them); delete "
                                         f"those you no longer need: {'; '.join(allowed)}"))
    if (root / 'config/task-workflow.json').is_file():
        results.append(('WARN', 'task workflow', 'config/task-workflow.json is unused, the pack no longer has the task '
                                                 'workflow; delete it'))
    try:
        for warning in workflow_drift(root):
            results.append(('WARN', 'ci-checks', warning))
    except (ValueError, OSError) as error:
        results.append(('WARN', 'ci-checks', f'config/ci-checks.json: {str(error).removeprefix("config/ci-checks.json: ")}'))
    parallel_cfg = root / 'config/parallel.json'
    if parallel_cfg.is_file():
        try:
            for err in parallel_errors(json.loads(parallel_cfg.read_text(encoding='utf-8'))):
                results.append(('WARN', 'parallel', err))
        except (ValueError, OSError) as error:
            results.append(('WARN', 'parallel', f'config/parallel.json: {error}'))
    try:
        tracker_config(root)
    except ValueError as error:
        results.append(('WARN', 'tracker', str(error)))
    try:
        usage_config(root)
    except ValueError as error:
        results.append(('WARN', 'usage', str(error)))
    try:
        review_bench_config(root)
    except ValueError as error:
        results.append(('WARN', 'review benchmark', str(error)))
    try:
        load_levels(root)
    except ValueError as error:
        results.append(('WARN', 'check levels', str(error)))
    try:
        guard_config(root)
    except ValueError as error:
        results.append(('WARN', 'irreversible guard', f'{error}; the guard uses templates/guard.json'))
    results += excluded_skill_lines(root)
    results += skill_shell(root)
    removable = [item['path'] for item in inspect_worktrees(root) if item['removable']]
    if removable:
        results.append(('WARN', 'worktrees', f"{len(removable)} merged clean worktree(s) can be removed "
                                             f"(run python3 -B scripts/worktrees.py --gc --yes): {', '.join(removable)}"))
    return results


def excluded_skill_lines(root: Path) -> list[tuple[str, str, str]]:
    """One line per skill the project leaves out (skills.exclude): OK when it is absent, WARN when a copy is still there
    or when neither the project nor the pack source the lock names (when it is on this machine) has such a skill."""
    try:
        source = json.loads((root / LOCK).read_text()).get('source')
    except (OSError, ValueError, AttributeError):
        source = None
    pack = Path(source) if isinstance(source, str) and Path(source).is_dir() else None
    known = known_skills(root) | known_skills(pack) if pack else None
    lines: list[tuple[str, str, str]] = []
    for name in excluded_skills(root):
        left = any((root / rel).exists() for rel in (f'.agents/skills/{name}', f'config/commands/{name}.md',
                                                     f'config/commands/{name}'))
        if left:
            lines.append(('WARN', 'skills', f'{name} is excluded but a copy is still in the project (edited, kept by '
                                            'sync or bootstrap; delete it by hand when it is no longer needed)'))
        elif known is not None and name not in known:
            lines.append(('WARN', 'skills', f'skills.exclude names {name}, which neither the pack nor the project has '
                                            '(a typo?)'))
        else:
            lines.append(('OK', 'skills', f'{name} is excluded (skills.exclude)'))
    return lines


def skill_shell(root: Path) -> list[tuple[str, str, str]]:
    """(level, 'skill shell', detail) for each load-time shell line and shell pre-approval in the skills and commands:
    FAIL in the pack's own unless PACK_ALLOWED names it, WARN in the project's."""
    found = [('FAIL' if finding.own else 'WARN', 'skill shell', str(finding))
             for finding in skill_shell_findings(root) if not (finding.own and finding.key in PACK_ALLOWED)]
    return found or [('OK', 'skill shell', 'no load-time shell lines or shell pre-approvals in skills and commands')]


def context_tokens(root: Path) -> tuple[int, int, int, float]:
    """(Claude Code tokens, AGENTS.md tokens, window, warn percent): the estimated tokens every session loads before the
    first message, from the project's files (CLAUDE.md, always-on rules, AGENTS.md; not the user's own files or skill
    lists), about four characters per token."""
    def text(rel: str) -> str:
        path = root / rel
        return path.read_text(errors='replace') if path.is_file() else ''
    try:
        limit = context_warn_percent(json.loads(text('config/agent-pack.json') or '{}'))
        always = [rel for rel, kind, *_ in load_rules(root) if kind == 'always']
    except (ValueError, OSError):  # sync reports the broken config or rule
        limit, always = DEFAULT_CONTEXT_WARN_PERCENT, []
    agents = len(text('AGENTS.md')) // 4
    claude = (len(text('CLAUDE.md')) + (len(text('AGENTS.md')) if claude_imports_agents(root)
                                        else sum(len(text(rel)) for rel in always))) // 4
    return claude, agents, window(root), limit


def skill_description_tokens(root: Path) -> tuple[int, int]:
    """(count, estimated tokens) of skill frontmatter metadata in .agents/skills/*/SKILL.md, loaded into every
    session before the first message."""
    folder = root / '.agents/skills'
    if not folder.is_dir():
        return 0, 0
    count, chars = 0, 0
    for skill in sorted(folder.glob('*/SKILL.md')):
        try:
            text = skill.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        match = re.match(r'^---\n(.*?)\n---', text, re.S)
        if match:
            count += 1
            chars += len(match.group(1))
    return count, chars // 4


_NPX_VALUE_FLAGS = {'-c', '--call', '--cache', '--node-options', '--prefix', '--userconfig', '-w', '--workspace'}
_UVX_VALUE_FLAGS = {'-p', '--python', '--with-editable', '--with-requirements', '--index', '--index-url',
                    '--default-index', '--extra-index-url', '--find-links', '--directory', '--project',
                    '--config-file', '--cache-dir'}


def _mcp_packages(launcher: str, args: list[str]) -> list[str]:
    """Every package spec declared to npx/uvx before the launched command's own arguments."""
    explicit: list[str] = []
    positional = ''
    has_primary_flag = False
    value_flags = _NPX_VALUE_FLAGS if launcher == 'npx' else _UVX_VALUE_FLAGS
    pkg_flags = ('-p', '--package') if launcher == 'npx' else ('--from', '--with', '-w')
    primary_flags = ('-p', '--package') if launcher == 'npx' else ('--from',)
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == '--':
            positional = args[idx + 1] if idx + 1 < len(args) else ''
            break
        matched = False
        for flag in pkg_flags:
            if arg == flag and idx + 1 < len(args):
                explicit.append(args[idx + 1])
                has_primary_flag = has_primary_flag or flag in primary_flags
                idx += 2
                matched = True
                break
            if arg.startswith(flag + '='):
                explicit.append(arg.split('=', 1)[1])
                has_primary_flag = has_primary_flag or flag in primary_flags
                idx += 1
                matched = True
                break
        if matched:
            continue
        if launcher == 'uvx' and arg.startswith('-w') and len(arg) > 2:
            explicit.append(arg[2:])
            idx += 1
            continue
        if arg in value_flags:
            idx += 2
            continue
        if any(arg.startswith(flag + '=') for flag in value_flags):
            idx += 1
            continue
        if arg.startswith('-'):
            idx += 1
            continue
        positional = arg
        break
    packages = list(explicit)
    if positional and not has_primary_flag:
        packages.append(positional)
    return [pkg for pkg in packages if pkg]


# An exact pin of a Python package: == or === (uvx also @) and a whole PEP 440 version, so no ==1.2.*.
_PEP440 = (r'(?:\d+!)?\d+(?:\.\d+)*(?:[-_.]?(?:alpha|beta|preview|pre|rc|a|b|c)[-_.]?\d*)?'
           r'(?:-\d+|[-_.]?(?:post|rev|r)[-_.]?\d*)?(?:[-_.]?dev[-_.]?\d*)?(?:\+[a-z0-9]+(?:[-_.][a-z0-9]+)*)?')
_UVX_PIN = re.compile(rf'(?:(?<![<>~!=])={{2,3}}\s*v?|@){_PEP440}$', re.I)


def mcp_warnings(root: Path) -> list[tuple[str, str, str]]:
    """(level, 'mcp', detail) for configured mcpServers in config/agent-pack.json: lists them and warns on unpinned
    or floating npx/uvx package specs."""
    path = root / 'config/agent-pack.json'
    if not path.is_file():
        return []
    try:
        servers = json.loads(path.read_text(encoding='utf-8')).get('mcpServers')
    except (ValueError, OSError):
        return []
    if not isinstance(servers, dict) or not servers:
        return []
    results = [('OK', 'mcp', f"{len(servers)} server(s) configured: {', '.join(sorted(servers))}")]
    for name, cfg in sorted(servers.items()):
        if not isinstance(cfg, dict):
            continue
        launcher = Path(str(cfg.get('command') or '')).name
        if launcher not in ('npx', 'uvx'):
            continue
        raw_args = cfg.get('args')
        if not isinstance(raw_args, list):
            continue
        args = [str(a) for a in raw_args if isinstance(a, str)]
        for pkg in _mcp_packages(launcher, args):
            if launcher == 'npx' and not re.search(r'@\d+\.\d+\.\d+(?:[-+][\w.-]+)?$', pkg):
                results.append(('WARN', 'mcp', f'{name}: unpinned npx package {pkg!r}; pin an exact version (@X.Y.Z)'))
            elif launcher == 'uvx' and not _UVX_PIN.search(pkg):
                results.append(('WARN', 'mcp', f'{name}: unpinned uvx package {pkg!r}; pin an exact version (==X.Y.Z or @X.Y.Z)'))
    return results


def context_size(root: Path) -> tuple[str, str, str]:
    """(level, 'context', detail) for the always-on context, WARN above its share of the window."""
    claude, agents, size, limit = context_tokens(root)
    skills, skill_tokens = skill_description_tokens(root)
    extra = f'; {skills} skill(s) (~{skill_tokens} tokens of metadata)' if skills else ''
    detail = (f'always-on context: Claude Code ~{claude} tokens ({claude * 100 / size:.1f} % of {size}), '
              f'AGENTS.md ~{agents} tokens ({agents * 100 / size:.1f} %) for Codex, OpenCode and Antigravity{extra}')
    if max(claude, agents) * 100 / size <= limit:
        return 'OK', 'context', detail
    return 'WARN', 'context', (f'{detail}; above {limit:g} % of the window (context.always_on_warn_percent in '
                               'config/agent-pack.json, window: window_tokens there or AGENT_PACK_CONTEXT_WINDOW): make rules that not every '
                               'session needs scoped or on-demand, and shorten CLAUDE.md and AGENTS.md')


def upgrade_hint(root: Path, source: str | None) -> str:
    """The command that brings the lock and the project's pack files to one version."""
    if not source:
        return 'run bootstrap.py --upgrade from the pack checkout'
    return f'run python3 {source}/scripts/bootstrap.py --target {root} --upgrade --preview, then without --preview'


def release(version: str | None) -> tuple[int, ...] | None:
    """A pack version as numbers to compare, or None when it is not X.Y.Z."""
    match = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)', version or '')
    return tuple(map(int, match.groups())) if match else None


def newer_source(root: Path, source: str | None, version: str | None) -> str | None:
    """A warning when the pack source the lock names (on this machine) has a newer version than the project, naming
    the releases between them with a Security section in its changelog; None otherwise."""
    have = release(version)
    if not source or not have or not Path(source).is_dir() or Path(source).resolve() == root.resolve():
        return None
    latest = pack_version(Path(source))
    newest = release(latest)
    if not newest or newest <= have:
        return None
    changelog = Path(source) / 'docs/agent-pack-changelog.md'
    security: list[str] = []
    current = None
    for line in (changelog.read_text(errors='replace').splitlines() if changelog.is_file() else []):
        heading = re.match(r'## \[(\d+\.\d+\.\d+)\]', line)
        if heading:
            current = heading.group(1)
        elif line.strip() == '### Security' and current and have < (release(current) or ()) <= newest:
            security.append(current)
    return (f"pack {version}; the source {source} has {latest}"
            + (f" with security fixes ({', '.join(sorted(set(security), key=lambda number: release(number) or ()))})" if security else '')
            + f"; preview the upgrade with python3 {source}/scripts/bootstrap.py --target {root} --upgrade --preview")


def codex_allow_rules() -> list[str]:
    """The commands that the user's Codex execpolicy rules allow, stated or by default (the file Codex writes for each
    "always allow"), shortened for one line."""
    folder = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'rules'
    found: list[str] = []
    for path in sorted(folder.glob('*.rules')) if folder.is_dir() else []:
        for call in path.read_text(errors='replace').split('prefix_rule(')[1:]:
            decision = re.search(r'decision\s*=\s*"(\w+)"', call)
            if decision and decision.group(1) != 'allow':
                continue
            pattern = re.search(r'pattern\s*=\s*(\[.*?\])\s*[,)]', call, re.S)
            try:
                command = ' '.join(json.loads(cast(re.Match[str], pattern).group(1)))
            except (AttributeError, ValueError, TypeError):
                command = call.strip()
            found.append(command if len(command) <= 40 else command[:39] + '…')
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT, help='project root (default: this repository)')
    parser.add_argument('--json', action='store_true', help='print {"version": 1, "root", "results": [{level, area, detail}]} for scripts')
    args = parser.parse_args(argv)
    root = args.root.resolve()
    results = checks(root)
    if args.json:
        print(json.dumps({'version': 1, 'root': str(root), 'results': [{'level': level, 'area': area, 'detail': detail}
                                                         for level, area, detail in results]}, indent=2))
    for level, area, detail in [] if args.json else results:
        print(f'{level:4} {area}: {detail}')
    return int(any(level == 'FAIL' for level, _, _ in results))


if __name__ == '__main__':
    raise SystemExit(main())
