#!/usr/bin/env python3
"""Run a project's declared CI checks (config/ci-checks.json) from the current worktree and report PASS/FAIL per check.
Standard library only."""
from __future__ import annotations

import argparse
import contextlib
import fnmatch
import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_REL = 'config/ci-checks.json'
TEMPLATE_REL = 'templates/ci-checks.json'
# After a timeout's kill, how long to wait for the rest of the output.
KILL_GRACE = 5
# Each install step and each check command gets this long unless the check or the file's top level sets timeout_seconds.
DEFAULT_TIMEOUT = 900
GH_TIMEOUT = 'pr-guard: gh pr view did not answer within'
STAMP_NAME = 'agent-pack-preflight.json'


def git_dir(root: Path) -> Path | None:
    """Per-worktree Git metadata directory, or None outside a Git worktree."""
    res = git(root, 'rev-parse', '--absolute-git-dir')
    if res.returncode != 0:
        return None
    text = res.stdout.strip()
    return Path(text) if text else None


def _quote_alt_dir(path: str) -> str:
    """Quote a path for GIT_ALTERNATE_OBJECT_DIRECTORIES if it contains the list separator or quotes."""
    if os.pathsep in path or '"' in path or '\\' in path:
        return '"' + path.replace('\\', '\\\\').replace('"', '\\"') + '"'
    return path


def worktree_tree(root: Path) -> tuple[str | None, str | None]:
    """Snapshot the worktree (staged files including force-added ignored ones, tracked edits, deletions and
    untracked non-ignored files) as a Git tree SHA without touching the real index, split-index backing files,
    or the repository's object store. Returns (tree_sha, head_sha) or (None, None) outside Git."""
    obj_res = git(root, 'rev-parse', '--path-format=absolute', '--git-path', 'objects')
    if obj_res.returncode != 0 or not obj_res.stdout.strip():
        return None, None
    repo_objects = obj_res.stdout.strip()
    head_res = git(root, 'rev-parse', 'HEAD')
    head = head_res.stdout.strip() if head_res.returncode == 0 else None
    stage_res = subprocess.run(['git', 'ls-files', '--stage', '-z'], cwd=root,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        tmp_index = tmp_dir / 'index'
        tmp_objects = tmp_dir / 'objects'
        tmp_objects.mkdir()
        quoted_repo_obj = _quote_alt_dir(repo_objects)
        existing_alt = os.environ.get('GIT_ALTERNATE_OBJECT_DIRECTORIES')
        alt = f'{quoted_repo_obj}{os.pathsep}{existing_alt}' if existing_alt else quoted_repo_obj
        env = {
            **os.environ,
            'GIT_INDEX_FILE': str(tmp_index),
            'GIT_OBJECT_DIRECTORY': str(tmp_objects),
            'GIT_ALTERNATE_OBJECT_DIRECTORIES': alt,
        }
        # Populate a standalone non-split index from staged entries (strips assume-unchanged & split-index refs).
        if stage_res.returncode == 0 and stage_res.stdout:
            entries: list[bytes] = []
            seen_paths: set[bytes] = set()
            for raw in stage_res.stdout.split(b'\0'):
                if not raw or b'\t' not in raw:
                    continue
                meta, path = raw.split(b'\t', 1)
                if path in seen_paths:
                    continue
                seen_paths.add(path)
                parts = meta.split(b' ')
                if len(parts) >= 2:
                    entries.append(parts[0] + b' ' + parts[1] + b' 0\t' + path + b'\0')
            if entries:
                seed = subprocess.run(
                    ['git', '-c', 'core.splitIndex=false', 'update-index', '-z', '--index-info'],
                    cwd=root, env=env, input=b''.join(entries),
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                )
                if seed.returncode != 0:
                    return None, None
        elif head:
            read = subprocess.run(['git', '-c', 'core.splitIndex=false', 'read-tree', 'HEAD'], cwd=root, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            if read.returncode != 0:
                return None, None
        add = subprocess.run(['git', '-c', 'core.splitIndex=false', 'add', '-A'], cwd=root, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if add.returncode != 0:
            return None, None
        tree = subprocess.run(['git', '-c', 'core.splitIndex=false', 'write-tree'], cwd=root, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if tree.returncode != 0:
            return None, None
        sha = tree.stdout.strip()
        return (sha or None), head


def write_stamp(root: Path, tree: str | None, head: str | None, results: list[dict], passed: bool | None,
                changed: list[str] | None, ran: int) -> None:
    """Persist the preflight verdict for this worktree inside its Git dir (untracked, atomic)."""
    if not tree:
        return
    gdir = git_dir(root)
    if not gdir or not gdir.is_dir():
        return
    payload = {
        'tree': tree,
        'head': head,
        'passed': passed,
        'ran': ran,
        'paths_filter': list(changed) if changed else None,
        'finished_at': datetime.now(UTC).isoformat(timespec='seconds'),
        'checks': results,
    }
    target = gdir / STAMP_NAME
    fd, tmp_path = tempfile.mkstemp(prefix='.preflight-', suffix='.tmp', dir=gdir)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump(payload, fh, indent=2)
            fh.write('\n')
        os.replace(tmp_path, target)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)


def preflight_status(root: Path = ROOT, require_full: bool = False) -> tuple[int, str]:
    """Compare the last recorded preflight stamp with the current worktree tree SHA.
    Exit codes: 0 fresh PASS, 1 fresh FAIL, 2 stale, all-skipped, partial with --require-full, or not run."""
    gdir = git_dir(root)
    if not gdir:
        return 2, 'preflight: not a git worktree'
    stamp = gdir / STAMP_NAME
    if not stamp.is_file():
        return 2, 'preflight: not run'
    try:
        data = json.loads(stamp.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 2, 'preflight: unreadable status record'
    if not isinstance(data, dict) or not data.get('tree'):
        return 2, 'preflight: unreadable status record'
    current, _ = worktree_tree(root)
    passed = data.get('passed')
    ran = data.get('ran')
    if ran is None and isinstance(data.get('checks'), list):
        ran = sum(1 for c in data['checks'] if isinstance(c, dict) and c.get('status') != 'skip')
    all_skipped = passed is None or ran == 0
    verdict = 'SKIP' if all_skipped else ('PASS' if passed else 'FAIL')
    at = data.get('finished_at') or 'unknown time'
    paths = data.get('paths_filter')
    partial_paths = [str(p) for p in paths] if isinstance(paths, list) and paths else []
    scope = f', partial (--path {", ".join(partial_paths)})' if partial_paths else ''
    recorded = str(data['tree'])
    if current and current == recorded:
        if all_skipped:
            return 2, f'preflight: no checks ran (all skipped on tree {current[:12]}, at {at}{scope})'
        if require_full and partial_paths and passed:
            return 2, f'preflight: partial PASS rejected by --require-full (tree {current[:12]}, at {at}{scope})'
        return (0 if passed else 1), f'preflight: fresh {verdict} (tree {current[:12]}, at {at}{scope})'
    cur = (current or '?')[:12]
    return 2, f'preflight: stale (last {verdict} at {at} on tree {recorded[:12]}, current tree {cur}{scope})'


def positive(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def load_config(root: Path = ROOT) -> dict:
    """Load config/ci-checks.json with defaults from templates/ci-checks.json."""
    defaults: dict = {'pr_base': None, 'workflow': None, 'checks': []}
    for rel in (TEMPLATE_REL, CONFIG_REL):
        path = root / rel
        if path.is_file():
            data = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(data, dict):
                raise ValueError(f'{rel}: must be a JSON object')
            defaults.update(data)
    if not isinstance(defaults.get('checks'), list):
        raise ValueError(f'{CONFIG_REL}: checks must be a list')
    timeout = defaults.setdefault('timeout_seconds', DEFAULT_TIMEOUT)
    if not positive(timeout):
        raise ValueError(f'{CONFIG_REL}: timeout_seconds must be a positive number')
    for check in defaults['checks']:
        if isinstance(check, dict):
            check.setdefault('timeout_seconds', timeout)
    return defaults


def matches_paths(globs: list[str] | None, changed: list[str] | None) -> bool:
    """True when no path filter is active, the check has no paths, or any changed file matches a glob."""
    if changed is None or not globs:
        return True
    for rel in changed:
        for pattern in globs:
            if fnmatch.fnmatch(rel, pattern):
                return True
            if pattern.endswith('/**') and rel.startswith(pattern[:-2]):
                return True
    return False


def workflow_drift(root: Path) -> list[str]:
    """Warn when a declared check command in config/ci-checks.json is missing from the named workflow file."""
    path = root / CONFIG_REL
    if not path.is_file():
        return []
    cfg = load_config(root)
    workflow = cfg.get('workflow')
    if not workflow:
        return []
    wf_path = root / workflow
    if not wf_path.is_file():
        return [f'{CONFIG_REL}: workflow {workflow} does not exist']
    wf_text = wf_path.read_text(encoding='utf-8', errors='replace')
    warnings = []
    for item in cfg.get('checks', []):
        if not isinstance(item, dict):
            continue
        name = item.get('name') or '<unnamed>'
        cmd = (item.get('command') or '').strip()
        if cmd and cmd not in wf_text:
            warnings.append(f'{CONFIG_REL}: check "{name}" command differs from {workflow}: {cmd}')
    return warnings


def run_shell(cmd: str, root: Path, timeout: float) -> tuple[int | None, str]:
    """Run one shell command of config/ci-checks.json in its own process group; None as the code means it timed out.

    The commands are the project's own and run with the user's rights, like its CI: read them before running
    preflight in a repository you do not trust. On a timeout the whole group is killed, so a server or watcher the
    command started cannot keep the pipe open; a child that left the group (setsid, a daemon) is not killed, but its hold
    on the pipe is given up after KILL_GRACE seconds."""
    process = subprocess.Popen(cmd, shell=True, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, errors='replace', start_new_session=True)
    try:
        output, _ = process.communicate(timeout=timeout)
        return process.returncode, output
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        try:
            output, _ = process.communicate(timeout=KILL_GRACE)
        except subprocess.TimeoutExpired as error:
            if process.stdout:
                process.stdout.close()
            # The partial output is bytes here, also with text=True.
            output = error.output or ''
            if isinstance(output, bytes):
                output = output.decode(errors='replace')
        return None, output


def check_timeout(check: dict) -> float:
    value = check.get('timeout_seconds', DEFAULT_TIMEOUT)
    if not positive(value):
        raise ValueError(f'{CONFIG_REL}: timeout_seconds of "{check.get("name", "<unnamed>")}" must be a positive number')
    return value


def run_check(root: Path, check: dict) -> tuple[bool, str]:
    """Run optional install commands then the check command in root, each within the check's timeout."""
    timeout = check_timeout(check)
    for step_cmd in check.get('install') or []:
        code, output = run_shell(step_cmd, root, timeout)
        if code is None:
            return False, f'install timed out after {timeout:g} s: {step_cmd}\n{output}'
        if code != 0:
            return False, f'install failed ({code}): {step_cmd}\n{output}'
    cmd = check.get('command', '')
    if not cmd:
        return False, 'missing command'
    code, output = run_shell(cmd, root, timeout)
    if code is None:
        return False, f'timed out after {timeout:g} s\n{output}'
    return code == 0, output


def run_preflight(root: Path = ROOT, changed: list[str] | None = None) -> int:
    cfg = load_config(root)
    checks = cfg.get('checks', [])
    if not checks:
        print('preflight: no checks declared in config/ci-checks.json')
        return 0
    # Snapshot before running checks so an edit made while checks are running marks the stamp stale.
    tree, head = worktree_tree(root)
    failed = 0
    results: list[dict] = []
    for item in checks:
        name = item.get('name') or item.get('command', '<unnamed>')
        if not matches_paths(item.get('paths'), changed):
            print(f'SKIP {name}')
            results.append({'name': name, 'status': 'skip'})
            continue
        ok, output = run_check(root, item)
        if ok:
            print(f'PASS {name}')
            results.append({'name': name, 'status': 'pass'})
        else:
            failed += 1
            results.append({'name': name, 'status': 'fail'})
            tail = '\n'.join(output.rstrip().splitlines()[-20:])
            print(f'FAIL {name}\n{tail}')
    ran = sum(1 for r in results if r['status'] != 'skip')
    verdict: bool | None = None if ran == 0 else (failed == 0)
    write_stamp(root, tree, head, results, passed=verdict, changed=changed, ran=ran)
    return 1 if failed else 0


def resolved_pr_base(root: Path = ROOT) -> str | None:
    """Single source for a project's expected PR base branch: config/ci-checks.json, then config/parallel.json."""
    cfg = load_config(root)
    if cfg.get('pr_base'):
        return str(cfg['pr_base'])
    parallel = root / 'config/parallel.json'
    if parallel.is_file():
        data = json.loads(parallel.read_text(encoding='utf-8'))
        if isinstance(data, dict) and data.get('pr_base'):
            return str(data['pr_base'])
    return None


def no_runner(row: dict, waits: dict, now: datetime) -> str | None:
    """Why a check named in no_runner_wait_minutes no longer blocks: GitHub cancelled it (most often for want of a
    runner), or it still waits for a runner (queued, not started) that many minutes after it was queued (startedAt);
    None while it still blocks. A job that started (IN_PROGRESS) found a runner and blocks until it ends. The rollup cannot tell a
    job cancelled in the queue from one cancelled after it started (startedAt is set when it is queued), so every
    cancelled one is let go."""
    name = row.get('name') or ''
    wait = next((minutes for prefix, minutes in waits.items() if name.startswith(prefix)), None)
    if wait is None:
        return None
    if (row.get('conclusion') or '').upper() == 'CANCELLED':
        return 'cancelled'
    if (row.get('status') or '').upper() not in ('QUEUED', 'PENDING', 'WAITING', 'REQUESTED'):
        return None
    try:
        queued = datetime.fromisoformat((row.get('startedAt') or '').replace('Z', '+00:00'))
    except ValueError:
        return None
    return f'not done {wait} min after it was queued' if now - queued >= timedelta(minutes=wait) else None


def check_pr(root: Path = ROOT, pr: str | None = None, now: datetime | None = None,
             base_branch: str | None = None) -> tuple[int, list[str]]:
    code, lines, _ = pr_state(root, pr, now, base_branch)
    return code, lines


def pr_state(root: Path = ROOT, pr: str | None = None, now: datetime | None = None,
             base_branch: str | None = None, timeout: float = 60) -> tuple[int, list[str], bool]:
    """check_pr's result and whether waiting can change it (no check yet, or every one not green still running).
    Verify a PR's base branch against base_branch (an /ap-parallel run's base) or resolved_pr_base() and confirm
    every started check is green; a check named in no_runner_wait_minutes of config/ci-checks.json blocks only until
    no_runner() lets it go."""
    ref = [pr] if pr else []
    try:
        view = subprocess.run(['gh', 'pr', 'view', *ref, '--json',
                               'number,baseRefName,headRefName,url,statusCheckRollup,mergeStateStatus'],
                              cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 1, [f'{GH_TIMEOUT} {timeout:g} s'], False
    if view.returncode != 0:
        return 1, [f'pr-guard: gh pr view failed: {view.stdout.strip()}'], False
    info = json.loads(view.stdout)
    number = info.get('number', '?')
    actual_base = info.get('baseRefName', '')
    expected_base = base_branch or resolved_pr_base(root)
    lines = []
    problems = False
    if expected_base and actual_base != expected_base:
        problems = True
        lines.append(f'WRONG BASE: PR #{number} targets {actual_base!r}, expected {expected_base!r} — do not merge')
    if info.get('mergeStateStatus') == 'BEHIND':
        problems = True
        lines.append(f'BEHIND: {actual_base} has newer commits and requires up-to-date branches — rebase PR #{number} '
                     f'onto origin/{actual_base}, then push')
    rows = info.get('statusCheckRollup') or []
    not_green, skipped, passed, running = [], [], 0, 0
    waits = load_config(root).get('no_runner_wait_minutes') or {}
    now = now or datetime.now(UTC)
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get('name') or row.get('context') or '?'
        status = (row.get('status') or row.get('state') or '').upper()
        conclusion = (row.get('conclusion') or '').upper()
        if (status == 'COMPLETED' and conclusion in ('SUCCESS', 'NEUTRAL')) or status == 'SUCCESS':
            passed += 1
            continue
        if (status == 'COMPLETED' and conclusion == 'SKIPPED') or status == 'SKIPPED':
            continue
        if why := no_runner(row, waits, now):
            skipped.append(f'{name} ({why})')
            continue
        not_green.append(f'{name} ({conclusion or status or "PENDING"})')
        running += status not in ('COMPLETED', 'FAILURE', 'ERROR')
    if not_green:
        problems = True
        lines.append('CHECKS NOT GREEN: ' + ', '.join(not_green) + ' — do not merge')
    elif not rows:
        # Right after a push GitHub has registered no check yet; an empty list is not a green one.
        problems = True
        lines.append(f'NO CHECKS YET: PR #{number} has no started check — wait and run --check-pr again')
    elif not passed and not skipped:
        # Only checks GitHub skipped prove nothing about this head; one let go for want of a runner is reported below
        # and does not block (user decision 2026-12-08, kept 2026-12-11).
        problems = True
        lines.append(f'NO CHECK PASSED: every check of PR #{number} was skipped — find out why before merging')
    if skipped:
        lines.append('SKIPPED, no runner: ' + ', '.join(skipped) + ' — say so in the PR')
    if not problems:
        lines.append(f'OK: PR #{number} base={actual_base} checks=green')
    settled = (expected_base and actual_base != expected_base) or info.get('mergeStateStatus') == 'BEHIND'
    waiting = not settled and (not rows or (bool(not_green) and running == len(not_green)))
    return (1 if problems else 0), lines, waiting


def wait_pr(root: Path, pr: str | None, base_branch: str | None, minutes: float, interval: float = 20,
            sleep: Callable[[float], object] = time.sleep,
            clock: Callable[[], float] = time.monotonic) -> tuple[int, list[str]]:
    """check_pr again every interval seconds while waiting can change its result (no check registered yet right after
    a push, or checks still running), for at most minutes: each gh call gets only the time left (at least 1 s); a
    wrong base, BEHIND, a failed check or a gh error ends it at once, except a gh call cut short by the deadline,
    which is the TIMEOUT."""
    deadline = clock() + minutes * 60
    timeout_line = f'TIMEOUT: checks still not done after {minutes:g} min — run --check-pr again later'
    while True:
        timeout = max(1.0, min(60.0, deadline - clock()))
        code, lines, waiting = pr_state(root, pr, base_branch=base_branch, timeout=timeout)
        if not waiting:
            if timeout < 60 and lines[0].startswith(GH_TIMEOUT):
                return 1, [*lines, timeout_line]
            return code, lines
        remaining = deadline - clock()
        if remaining < 1:
            return 1, [*lines, timeout_line]
        sleep(min(interval, remaining))


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(['git', *args], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def merge_conflicts(root: Path, ours: str, theirs: str) -> list[str] | None:
    """Files that a three-way merge of theirs into ours would leave conflicted, without touching the worktree
    (git merge-tree --write-tree, Git 2.38+); None when Git cannot tell."""
    out = git(root, 'merge-tree', '--write-tree', '--name-only', '--no-messages', ours, theirs)
    if out.returncode not in (0, 1):
        return None
    return out.stdout.splitlines()[1:] if out.returncode == 1 else []


def conflict_hint(root: Path, path: str) -> str:
    try:
        from sync_agents import STATE, desired
        generated = set(desired(root)) | {STATE}
    except Exception:  # a project's own sync errors are reported by sync_agents.py itself
        generated = set()
    if path == 'AGENTS.md':
        return f'{path} (generated block: python3 scripts/sync_agents.py after the rebase; the rest by hand)'
    return f'{path} (generated: python3 scripts/sync_agents.py after the rebase)' if path in generated else path


def check_conflicts(root: Path = ROOT) -> tuple[int, list[str]]:
    """Trial-merge HEAD with origin/<pr_base> and with the head of every other open pull request into the same base.
    A conflict with the base fails (rebase now); one with an open pull request warns: whichever merges second
    must rebase, so rebase the other branch as soon as the first one is merged."""
    base = resolved_pr_base(root) or 'main'
    fetch = git(root, 'fetch', '-q', 'origin', base)
    if fetch.returncode != 0:
        return 1, [f'conflicts: git fetch origin {base} failed: {fetch.stdout.strip()}']
    lines, code = [], 0
    found = merge_conflicts(root, 'HEAD', f'origin/{base}')
    if found is None:
        return 1, ['conflicts: git merge-tree --write-tree failed (Git 2.38 or newer needed)']
    if found:
        code = 1
        lines.append(f'CONFLICT with origin/{base}: ' + ', '.join(conflict_hint(root, f) for f in found)
                     + f' — rebase onto origin/{base} before the push')
    branch = git(root, 'branch', '--show-current').stdout.strip()
    listed = subprocess.run(['gh', 'pr', 'list', '--state', 'open', '--base', base,
                             '--json', 'number,headRefName'],
                            cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if listed.returncode != 0:
        lines.append(f'WARN: open pull requests not checked (gh pr list failed: {listed.stdout.strip()})')
        prs = []
    else:
        prs = [pr for pr in json.loads(listed.stdout) if pr.get('headRefName') != branch]
    for pr in prs:
        number = pr['number']
        if git(root, 'fetch', '-q', 'origin', f'pull/{number}/head').returncode != 0:
            lines.append(f'WARN: PR #{number} not checked (fetch failed)')
            continue
        head = git(root, 'rev-parse', 'FETCH_HEAD').stdout.strip()
        found = merge_conflicts(root, 'HEAD', head)
        if found:
            lines.append(f'WARN: overlaps PR #{number} ({pr["headRefName"]}): '
                         + ', '.join(conflict_hint(root, f) for f in found)
                         + ' — whichever merges second rebases right after the first merge')
    if code == 0:
        lines.append(f'OK: no conflict with origin/{base}; {len(prs)} other open pull request(s) checked')
    return code, lines


REVIEW_SETTINGS = ('off', 'code', 'all')
# Paths that count as documentation for review_before_merge "code"; instruction files such as AGENTS.md do not.
DOC_PATHS = ('docs/**', 'llm-wiki/**')
INSTRUCTION_FILES = ('AGENTS.md', 'CLAUDE.md', 'GEMINI.md')


def is_documentation(rel: str) -> bool:
    if '/' not in rel:
        return rel.endswith('.md') and rel not in INSTRUCTION_FILES
    return matches_paths(list(DOC_PATHS), [rel])


def review_range(root: Path, base: str, head: str) -> dict:
    """The review policy and exact range, from a resolved local base, without fetching or opening a PR."""
    listed = git(root, 'ls-tree', '--name-only', base, '--', CONFIG_REL)
    if listed.returncode != 0:
        raise ValueError(f'git ls-tree {base} failed: {listed.stdout.strip()}')
    data = {}
    if listed.stdout.strip():
        shown = git(root, 'show', f'{base}:{CONFIG_REL}')
        if shown.returncode != 0:
            raise ValueError(f'git show {base}:{CONFIG_REL} failed: {shown.stdout.strip()}')
        data = json.loads(shown.stdout)
    if not isinstance(data, dict):
        raise ValueError(f'{CONFIG_REL} on {base}: must be a JSON object')
    setting = data.get('review_before_merge')
    if setting is None:
        return {'policy': 'off', 'message': f'review: off (review_before_merge is not set in {CONFIG_REL} on {base})'}
    if setting not in REVIEW_SETTINGS:
        raise ValueError(f'{CONFIG_REL} on {base}: review_before_merge must be one of {", ".join(REVIEW_SETTINGS)}')
    if setting == 'off':
        return {'policy': 'off', 'message': f'review: off (review_before_merge is off on {base})'}
    found = git(root, 'diff', '--no-renames', '--name-only', '-z', f'{base}...{head}')  # a move keeps its source
    if found.returncode != 0:
        raise ValueError(f'git diff {base}...{head} failed: {found.stdout.strip()}')
    changed = [rel for rel in found.stdout.split('\0') if rel]
    code_files = [rel for rel in changed if not is_documentation(rel)]
    merge_base = git(root, 'merge-base', base, head).stdout.strip()
    return {'policy': 'skipped' if setting == 'code' and not code_files else 'needed',
            'setting': setting, 'changed': changed, 'code_files': code_files, 'merge_base': merge_base}


def review_needed(root: Path = ROOT, pr: str | None = None, base_branch: str | None = None) -> str:
    """Whether a branch needs an external review before its pull request merges, by review_before_merge of the
    project's own config/ci-checks.json as the base branch has it (off, code or all; not set is off). Read from the
    base, so a branch cannot turn off its own review, and the pack template's value does not turn it on in a project
    that never chose it. code skips a branch that changes documentation only. With pr, the pull request's own base
    and head (gh pr view) are compared, not this checkout's HEAD and pr_base; without one (the review before the
    push) HEAD against origin/<base_branch or pr_base>, fetched first; base_branch is the branch the PR will target
    when it is not pr_base (an /ap-parallel run's base). Both print the merge base and head a review brief names."""
    head = 'HEAD'
    if pr is None:
        name = base_branch or resolved_pr_base(root) or 'main'
        base = f'origin/{name}'
        if git(root, 'fetch', '-q', 'origin', f'+refs/heads/{name}:refs/remotes/origin/{name}').returncode != 0:
            raise ValueError(f'git fetch origin {name} failed')
        head = git(root, 'rev-parse', 'HEAD').stdout.strip()
    else:
        viewed = subprocess.run(['gh', 'pr', 'view', pr, '--json', 'baseRefName,headRefOid'], cwd=root,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if viewed.returncode != 0:
            raise ValueError(f'gh pr view {pr} failed: {viewed.stdout.strip()}')
        info = json.loads(viewed.stdout)
        base, head = f'origin/{info["baseRefName"]}', info['headRefOid']
        name = info['baseRefName']
        if git(root, 'fetch', '-q', 'origin', f'+refs/heads/{name}:refs/remotes/origin/{name}').returncode != 0:
            raise ValueError(f'git fetch origin {name} failed')
        if git(root, 'cat-file', '-e', f'{head}^{{commit}}').returncode != 0:
            git(root, 'fetch', '-q', 'origin', f'pull/{pr}/head')
            if git(root, 'cat-file', '-e', f'{head}^{{commit}}').returncode != 0:
                raise ValueError(f'the head {head} of PR #{pr} is not available: fetch it first')
    if git(root, 'rev-parse', '--verify', '--quiet', f'{base}^{{commit}}').returncode != 0:
        raise ValueError(f'{base} not found: fetch it first')
    decision = review_range(root, base, head)
    if decision['policy'] == 'off':
        return decision['message']
    changed, code_files = decision['changed'], decision['code_files']
    merge_base, setting = decision['merge_base'], decision['setting']
    pr_name = '' if pr is None else f' PR #{pr}'
    at = f',{pr_name} merge base {merge_base} head {head}'
    if setting == 'code' and not code_files:
        return f'review: skipped, documentation only ({len(changed)} files{at})'
    line = f'review: needed ({len(changed)} files changed against {base}{at}'
    if setting == 'code':
        line += '; not documentation: ' + ', '.join(code_files[:5]) + (', ...' if len(code_files) > 5 else '')
    return line + ')'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--root', type=Path, default=ROOT, help='project root (default: this repository)')
    parser.add_argument('--path', action='append', dest='paths', help='limit checks to those matching these changed paths')
    parser.add_argument('--status', action='store_true',
                        help='check whether the last preflight result still matches this worktree '
                             '(0 fresh PASS, 1 fresh FAIL, 2 stale, all-skipped or not run)')
    parser.add_argument('--require-full', action='store_true',
                        help='with --status: return exit 2 when the last PASS was a partial --path run')
    parser.add_argument('--pr-base', action='store_true', help='print the resolved PR base branch and exit')
    parser.add_argument('--check-pr', nargs='?', const='', metavar='PR',
                        help='check PR baseRefName and gh pr checks (current branch PR when omitted)')
    parser.add_argument('--wait', nargs='?', type=float, const=30.0, metavar='MINUTES',
                        help='with --check-pr: wait until the checks are registered and done, at most MINUTES '
                             '(default 30); exit 1 on the deadline')
    parser.add_argument('--conflicts', action='store_true',
                        help='trial-merge HEAD with origin/<pr_base> and every other open PR into that base; exit 1 on a base conflict')
    parser.add_argument('--review-needed', nargs='?', const='', metavar='PR',
                        help='say whether a PR (or, without one, this branch) needs an external review before merge')
    parser.add_argument('--base', metavar='BRANCH',
                        help='with --review-needed and no PR: the branch the PR will target; with --check-pr: the base '
                             'the PR must have (default: pr_base; an /ap-parallel run\'s base)')
    args = parser.parse_args(argv)
    base_fits = (args.review_needed == '' and args.check_pr is None) or (args.check_pr is not None
                                                                         and args.review_needed is None)
    if args.base is not None and (not args.base or args.pr_base or not base_fits):
        parser.error('--base needs a branch name and either --review-needed without a PR number or --check-pr')
    if args.require_full and not args.status:
        parser.error('--require-full needs --status')
    if args.wait is not None and (args.check_pr is None or not math.isfinite(args.wait) or args.wait <= 0):
        parser.error('--wait needs --check-pr and a positive number of minutes')
    try:
        root = args.root.resolve()
        if args.status:
            code, line = preflight_status(root, require_full=args.require_full)
            print(line)
            return code
        if args.pr_base:
            base = resolved_pr_base(root)
            if base:
                print(base)
            return 0
        if args.review_needed is not None:
            print(review_needed(root, args.review_needed or None, args.base))
            return 0
        if args.check_pr is not None:
            code, lines = (wait_pr(root, args.check_pr or None, args.base, args.wait) if args.wait is not None
                           else check_pr(root, args.check_pr or None, base_branch=args.base))
            for line in lines:
                print(line)
            return code
        if args.conflicts:
            code, lines = check_conflicts(root)
            for line in lines:
                print(line)
            return code
        return run_preflight(root, changed=args.paths)
    except (ValueError, OSError) as error:
        print(f'preflight: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
