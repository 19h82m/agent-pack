#!/usr/bin/env python3
"""Queue bookkeeping and config validation for /ap-parallel --queue. Standard library only."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Collection, Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import check_levels
import preflight
from check_memory import glob_regex, matches
from run_progress import parallel_setting

ROOT = Path(__file__).resolve().parents[1]
# A dependency is met only when its change is on the integration line: a held task waits for the user's
# cross-check (its branch is never pushed) and a skipped or failed one never made the change. A task of the same
# line also builds on a held or reviewing dependency, whose commit is already on that line's branch.
SATISFIED_STATES = ('done', 'closed')
SAME_LINE_STATES = ('held', 'reviewing')
ACTIVE_STATES = ('running', 'fixup')
# A committed task whose review runs: it frees its line and slot, so the line's next task starts at once, and it
# counts as met for a dependent task on the same line only (that task builds on the commit; another line could
# start from a change that the review sends to fixup or that ends held). Its write set still blocks other lines.
REVIEWING = 'reviewing'
# Status changes release_task may make; record_review and claim_task make their own (running/reviewing ->
# fixup/done/held, queued/fixup -> running). Anything else is a coordinator error and is refused.
TRANSITIONS = {
    'queued': {'blocked', 'external', 'needs_decision', 'skipped', 'failed', 'closed'},
    'running': {'done', 'held', 'fixup', REVIEWING, 'needs_decision', 'blocked', 'failed', 'queued'},
    REVIEWING: {'needs_decision', 'failed'},
    'fixup': {'done', 'held', 'needs_decision', 'blocked', 'failed', 'queued'},
    # -> reviewing only for a task whose review was stopped for a decision (release_task checks it).
    'needs_decision': {'queued', 'running', REVIEWING, 'blocked', 'external', 'skipped', 'failed', 'closed'},
    'blocked': {'queued', 'needs_decision', 'skipped', 'failed', 'closed'},
    'external': {'queued', 'needs_decision', 'skipped', 'failed', 'closed'},
    'failed': {'queued', 'skipped', 'closed'},
    'held': {'done', 'closed'},
    'done': {'closed'},
    'skipped': set(),
    'closed': set(),
}
# A task that keeps failing or keeps coming back from review stops for the user's decision instead of looping: claims
# from queued (a fixup claim is no new start) and review rounds that send it to fixup. 0 turns a limit off; a queue
# made before the limits gets these defaults. Leaving needs_decision for queued or running gives a new budget.
MAX_TASK_STARTS = 3
# A running or reviewing task without a status change for this long probably lost its session (a crash, a reboot):
# summary lists it as stale (stale_hours of config/parallel.json; this when it does not say). Nothing releases it by
# itself, since a live session may just be slow.
STALE_HOURS = 2
STALE_STATES = ('running', REVIEWING)
MAX_FIXUP_ROUNDS = 2
# Optional token budgets (config/parallel.json "budget"; null or 0: off) and the failure signature (a task that fails the
# same way twice in a row stops for the user's decision instead of a third attempt).
BUDGET_KEYS = ('task_tokens', 'run_tokens')
_SIGNATURE_STRIPS = (
    # Only the temp directory is replaced; the file name stays, so two different files do not collide.
    (re.compile(r'(?:/tmp|/var/folders|/private/var|/dev/shm)/(?:\S*/)?'), '<tmp>/'),
    # A generated name (tempfile's tmp + 8 random characters, at least one a digit or _) differs on every run. An
    # all-letter name stays, so tmpmanifest.json and tmpmetadata.json do not collide; a random all-letter name (about
    # 6%) only misses the repeat check, and the task then stops at max_task_starts.
    (re.compile(r'(?<=<tmp>/)tmp(?=[a-z]{0,7}[0-9_])[a-z0-9_]{8}\b'), '<tmp>'),
    (re.compile(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?'), '<time>'),
    (re.compile(r'\d{1,2}:\d{2}:\d{2}(?:\.\d+)?'), '<time>'),
    (re.compile(r'\b0x[0-9a-fA-F]+\b|\b(?:(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{7,}|[0-9a-fA-F]{8,})\b'), '<hex>'),
    (re.compile(r'\d+'), '<n>'),
)
VALID_AUTOSTART = ('off', 'clear', 'clear-and-held')
VALID_PUSH = ('hold', 'backup', 'pr')
# The red-green check of verify (config/parallel.json "red_green"; command null: off).
RED_GREEN_DEFAULTS: dict[str, Any] = {
    'command': None, 'tests': ['**/test_*.py', '**/*_test.py', '**/*.test.*', '**/*.spec.*'],
    'timeout_seconds': 600, 'require_red': False}
# The command did not run: a test_lock that stayed busy (75), or the shell could not start it (126, 127).
NOT_RUN_EXITS = (75, 126, 127)


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec='seconds')


def set_status(task: dict, status: str) -> None:
    """Change a task's status and stamp the time, so summary can tell a task a dead session left behind."""
    task['status'] = status
    task['changed_at'] = now_iso()


def red_green_errors(value: object) -> list[str]:
    """Problems of the red_green object of config/parallel.json; a key left out takes its default."""
    if not isinstance(value, dict):
        return ["'red_green' must be an object"]
    errors = [f"unknown key 'red_green.{key}' in config/parallel.json" for key in value if key not in RED_GREEN_DEFAULTS]
    settings = {**RED_GREEN_DEFAULTS, **value}
    command, tests = settings['command'], settings['tests']
    if command is not None and (not isinstance(command, str) or not command.strip()):
        errors.append("'red_green.command' must be a non-empty string or null")
    elif command is not None and '{tests}' not in command:
        errors.append("'red_green.command' must contain {tests}: without it the changed test files never reach the command")
    if not isinstance(tests, list) or not all(isinstance(glob, str) and glob for glob in tests):
        errors.append("'red_green.tests' must be a list of globs")
    if not preflight.positive(settings['timeout_seconds']):
        errors.append("'red_green.timeout_seconds' must be a positive number")
    if not isinstance(settings['require_red'], bool):
        errors.append("'red_green.require_red' must be a boolean")
    return errors


def parallel_errors(config: dict, template: dict | None = None) -> list[str]:
    """Validate config/parallel.json against templates/parallel.json: unknown/misspelled keys and value types."""
    if not isinstance(config, dict):
        return ['config/parallel.json must be a JSON object']
    if template is None:
        tpl_path = ROOT / 'templates/parallel.json'
        template = json.loads(tpl_path.read_text(encoding='utf-8')) if tpl_path.is_file() else {}
    errors = []
    for key, value in config.items():
        if key not in template:
            errors.append(f"unknown key '{key}' in config/parallel.json")
            continue
        expected = template[key]
        if expected is None:
            if value is not None and not isinstance(value, str):
                errors.append(f"'{key}' must be a string or null")
        elif isinstance(expected, bool):
            if not isinstance(value, bool):
                errors.append(f"'{key}' must be a boolean")
        elif isinstance(expected, int):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                errors.append(f"'{key}' must be a non-negative integer")
        elif isinstance(expected, str):
            if not isinstance(value, str):
                errors.append(f"'{key}' must be a string")
        elif key == 'red_green':
            errors.extend(red_green_errors(value))
        elif key == 'review_tiers':
            errors.extend(check_levels.tier_errors(value))
        elif isinstance(expected, list):
            if not isinstance(value, list):
                errors.append(f"'{key}' must be a list")
        elif isinstance(expected, dict):
            if not isinstance(value, dict):
                errors.append(f"'{key}' must be an object")
            elif key == 'risky':
                for subkey in value:
                    if subkey not in expected:
                        errors.append(f"unknown key 'risky.{subkey}' in config/parallel.json")
            elif key == 'budget':
                for subkey, limit in value.items():
                    if subkey not in expected:
                        errors.append(f"unknown key 'budget.{subkey}' in config/parallel.json")
                    elif limit is not None and (type(limit) is not int or limit < 0):
                        errors.append(f"'budget.{subkey}' must be a non-negative integer or null")
            elif key == 'tier_models':
                for tier, model in value.items():
                    if tier not in expected:
                        errors.append(f"unknown key 'tier_models.{tier}' in config/parallel.json")
                    elif not isinstance(model, str) or not model:
                        errors.append(f"'tier_models.{tier}' must be a model name")
    if 'autostart' in config and config['autostart'] not in VALID_AUTOSTART:
        errors.append(f"'autostart' must be one of {', '.join(VALID_AUTOSTART)}")
    if 'push' in config and config['push'] not in VALID_PUSH:
        errors.append(f"'push' must be one of {', '.join(VALID_PUSH)}")
    return errors


@contextlib.contextmanager
def locked_queue(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f'.{path.name}.lock')
    with open(lock_path, 'a', encoding='utf-8') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def read_queue(path: Path) -> dict:
    if not path.is_file():
        raise ValueError(f'queue file not found: {path}')
    return json.loads(path.read_text(encoding='utf-8'))


def write_queue(path: Path, data: dict) -> None:
    data['updated'] = now_iso()
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    os.replace(tmp, path)


def check_dependency_graph(tasks: list[dict]) -> None:
    """Refuse task lists whose `needs` can never be met: next-runnable would list nothing and say nothing."""
    ids = set()
    for task in tasks:
        if task['id'] in ids:
            raise ValueError(f"duplicate task id {task['id']}")
        ids.add(task['id'])
    needs = {t['id']: t['needs'] for t in tasks}
    for task in tasks:
        for dep in task['needs']:
            if dep == task['id']:
                raise ValueError(f"{dep} needs itself")
            if dep not in ids:
                raise ValueError(f"{task['id']} needs unknown task {dep}")
    done: set[str] = set()
    for start in needs:
        path, stack = [], [(start, iter(needs[start]))]
        on_path = {start}
        path.append(start)
        while stack:
            node, deps = stack[-1]
            dep = next(deps, None)
            if dep is None:
                stack.pop()
                path.pop()
                on_path.discard(node)
                done.add(node)
            elif dep in on_path:
                cycle = path[path.index(dep):] + [dep]
                raise ValueError(f"dependency cycle: {' -> '.join(cycle)}")
            elif dep not in done:
                stack.append((dep, iter(needs[dep])))
                path.append(dep)
                on_path.add(dep)


def init_queue(path: Path, tasks: list[dict], max_lines: int = 6, max_task_starts: int = MAX_TASK_STARTS,
               max_fixup_rounds: int = MAX_FIXUP_ROUNDS, policy: dict | None = None) -> dict:
    if not isinstance(tasks, list):
        raise ValueError('tasks must be a list of objects')
    normalized = []
    for index, raw in enumerate(tasks, 1):
        if not isinstance(raw, dict):
            raise ValueError(f'task {index} must be an object')
        task_id = raw.get('id')
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError(f'task {index}: id must be a non-empty string')
        for field in ('line', 'title', 'note', 'done_when'):
            if not isinstance(raw.get(field, ''), str):
                raise ValueError(f'task {task_id}: {field} must be a string')
        status = raw.get('status', 'queued')
        if not isinstance(status, str) or status not in TRANSITIONS:
            raise ValueError(f'task {task_id}: unknown status {status!r}')
        tier = raw.get('tier')
        if tier is not None and tier not in ('low', 'normal', 'high'):
            raise ValueError(f'task {task_id}: unknown review tier {tier!r}')
        # record_review refuses a task without a tier whatever the reviewers, so it could never finish.
        if tier is None and policy is not None and policy.get('review_each_task', True):
            raise ValueError(f'task {task_id}: a review tier is needed when every task is reviewed')
        held = raw.get('held', False)
        if not isinstance(held, bool):
            raise ValueError(f'task {task_id}: held must be a boolean')
        for field in ('needs', 'writes'):
            values = raw.get(field, [])
            if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
                raise ValueError(f'task {task_id}: {field} must be a list of non-empty strings')
        wait = raw.get('waits_for')
        if wait is not None and (not isinstance(wait, dict) or wait.get('event') != 'merged'
                                 or not isinstance(wait.get('branch'), str) or not wait['branch'].strip()
                                 or ('pr' in wait and (type(wait['pr']) is not int or wait['pr'] <= 0))):
            raise ValueError(f'task {task_id}: waits_for must name a branch and merged event (optional positive PR number)')
        normalized.append({
            'id': task_id,
            'line': raw.get('line', ''),
            'title': raw.get('title', ''),
            'status': status,
            'held': held,
            'tier': tier,
            'needs': raw.get('needs', []),
            'writes': raw.get('writes', []),
            'waits_for': wait,
            'reviews': [],
            'note': raw.get('note', ''),
            # The acceptance criteria settled before the approval, for the brief and for a later session.
            'done_when': raw.get('done_when', ''),
        })
    check_dependency_graph(normalized)
    # A line is one branch: a task after a held one carries its unpushed commit, so it cannot be done on its own.
    for line in {t['line'] for t in normalized if t['line']}:
        if len({t['held'] for t in normalized if t['line'] == line}) > 1:
            raise ValueError(f'line {line} mixes held and not held tasks; a held line holds only held tasks')
    if max_task_starts < 0 or max_fixup_rounds < 0:
        raise ValueError('max_task_starts and max_fixup_rounds are whole numbers from 0 (0: no limit)')
    data = {'version': 1, 'created': now_iso(), 'updated': now_iso(), 'max_lines': max_lines,
            'max_task_starts': max_task_starts, 'max_fixup_rounds': max_fixup_rounds, 'tasks': normalized,
            **({'policy': policy} if policy is not None else {})}
    with locked_queue(path):
        write_queue(path, data)
    return data


def _literal_prefix(pattern: str) -> str:
    """The path segments of a write-set entry before its first wildcard segment."""
    parts = []
    for part in pattern.strip('/').split('/'):
        if any(ch in part for ch in '*?['):
            break
        parts.append(part)
    return '/'.join(parts)


def _under(path: str, folder: str) -> bool:
    return folder == '' or path == folder or path.startswith(folder + '/')


def _glob_reaches(glob: list[str], path: list[str]) -> bool:
    """Whether a glob (its segments) may name the path or something below it."""
    if not path:
        return True
    if not glob:
        return False
    head = glob[0]
    if head == '**':
        return _glob_reaches(glob[1:], path) or _glob_reaches(glob, path[1:])
    if '**' in head:
        return True  # ** inside a segment crosses folders: cannot tell
    return bool(glob_regex(head).fullmatch(path[0])) and _glob_reaches(glob[1:], path[1:])


def writes_overlap(a: str, b: str) -> bool:
    """Whether two write-set entries (paths, folders or globs with * ? **) may name a common file.

    Conservative: when it cannot tell, it says they overlap, so the tasks run one after the other."""
    a, b = a.strip().strip('/'), b.strip().strip('/')
    wild_a, wild_b = any(ch in a for ch in '*?['), any(ch in b for ch in '*?[')
    if not wild_a and not wild_b:
        return _under(a, b) or _under(b, a)          # equal, or one is a folder holding the other
    if not wild_b:
        return _glob_reaches(a.split('/'), b.split('/') if b else [])
    if not wild_a:
        return _glob_reaches(b.split('/'), a.split('/') if a else [])
    pa, pb = _literal_prefix(a), _literal_prefix(b)
    return _under(pa, pb) or _under(pb, pa)


def _writes_conflict(writes: list[str], taken: list[str]) -> bool:
    return any(writes_overlap(w, t) for w in writes for t in taken)


def dependency_met(task: dict, dep: dict) -> bool:
    return dep.get('status') in SATISFIED_STATES or (
        dep.get('status') in SAME_LINE_STATES and bool(task.get('line')) and dep.get('line') == task['line'])


def failure_signature(error: str = '', tests: Iterable[str] = ()) -> str:
    """A stable name for how an attempt failed: the sorted failing test IDs when given, else the first error line with
    numbers, hex IDs, temp paths and timestamps stripped, so two runs of one failure compare equal."""
    ids = sorted({t.strip() for t in tests if t.strip()})
    if ids:
        return 'tests: ' + ', '.join(ids)
    line = next((ln.strip() for ln in error.splitlines() if ln.strip()), '')
    for pattern, mark in _SIGNATURE_STRIPS:
        line = pattern.sub(mark, line)
    return ' '.join(line.split())


def repeated_failure(task: dict) -> str | None:
    """The signature when the task's last two failed attempts have the same one."""
    sigs = [f.get('signature') for f in task.get('failures', [])]
    return sigs[-1] if len(sigs) >= 2 and sigs[-1] and sigs[-1] == sigs[-2] else None


def token_budget(root: Path | None = None) -> dict[str, int]:
    """The token budgets set in config/parallel.json; empty when none is (a missing file, key or null is off)."""
    try:
        found = json.loads(((root or ROOT) / 'config/parallel.json').read_text(encoding='utf-8')).get('budget')
    except (OSError, ValueError, AttributeError):
        return {}
    if not isinstance(found, dict):
        return {}
    return {key: found[key] for key in BUDGET_KEYS if type(found.get(key)) is int and found[key] > 0}


def usage_rows(created: str = '') -> list[dict]:
    """The usage records of agent runs since the queue began (scripts/run_usage.py); empty when none is available."""
    # shortcut: the ledger is shared by the repository and its records carry no queue run id, so the run total counts every
    # agent run since the queue began, also those of a concurrent queue; filter by a run id once records carry one.
    try:
        import run_usage
        return [r for r in run_usage.read_records(ROOT) if str(r.get('at') or '') >= created]
    except Exception:  # noqa: BLE001 - usage is optional; bookkeeping never stops the queue
        return []


def _tokens(rows: Iterable[dict]) -> int:
    """New tokens (fresh input, cache writes, output); cache reads are not counted."""
    return sum(r[k] for r in rows for k in ('fresh', 'write', 'output') if type(r.get(k)) is int and r[k] >= 0)


def _stop_reason(data: dict, task: dict, budget: dict, rows: list[dict]) -> str | None:
    """Why a task must stop for the user's decision before another attempt: the same failure twice, or a token budget."""
    if (sig := repeated_failure(task)) is not None:
        return f'same failure twice: {sig}'
    if not rows:
        return None
    mine = [r for r in rows if re.search(rf"(?<![\w-]){re.escape(task['id'])}(?![\w-])", str(r.get('task') or ''))]
    for key, used in (('task_tokens', _tokens(mine)), ('run_tokens', _tokens(rows))):
        if key in budget and used >= budget[key]:
            return f"{key.split('_')[0]} token budget reached: {used} of {budget[key]} tokens used"
    return None


def _budget_note(budget: dict, rows: list[dict]) -> str | None:
    usable = any(type(r.get(k)) is int and r[k] >= 0 for r in rows for k in ('fresh', 'write', 'output'))
    return 'token budget set but no usage recorded; not enforced' if budget and not usable else None


def _blockers(data: dict, task: dict, limit: int, taken_lines: Collection[str] | None = None,
              taken_writes: Iterable[str] | None = None) -> list[str]:
    """Why a queued or fixup task cannot run now; empty when it can."""
    tasks = data.get('tasks', [])
    by_id = {t['id']: t for t in tasks}
    # Pending fixups of one line wait for each other only once one of them runs; else two would block for good.
    others = [t for t in tasks if t['status'] in ACTIVE_STATES and t['id'] != task['id'] and not (
        task['status'] == 'fixup' and t['status'] == 'fixup' and t.get('line') == task.get('line'))]
    lines = {t['line'] for t in others if t.get('line')} | set(taken_lines or ())
    # A slot is a line: a fixup waiting on a line whose next task runs takes no second slot.
    slots = {t.get('line') or f"#{t['id']}" for t in others} | set(taken_lines or ())
    in_review = [t for t in tasks if t['status'] == REVIEWING and not (task.get('line') and t.get('line') == task['line'])]
    writes = [w for t in others + in_review for w in t.get('writes', [])] + list(taken_writes or ())
    reasons = []
    if task['status'] == 'queued':
        if len(slots) >= limit:
            reasons.append(f'no free slot ({limit} running)')
        if task.get('waits_for'):
            reasons.append('waits for an event')
        unmet = [dep for dep in task.get('needs', []) if not dependency_met(task, by_id.get(dep, {}))]
        if unmet:
            reasons.append('needs ' + ', '.join(f"{dep} ({by_id.get(dep, {}).get('status', 'unknown')})" for dep in unmet))
    if task.get('line') and task['line'] in lines:
        reasons.append(f"line {task['line']} is busy")
    if _writes_conflict(task.get('writes', []), writes):
        reasons.append('its write set overlaps a running task')
    return reasons


def next_runnable(data: dict, max_lines: int | None = None) -> list[dict]:
    """Return queued tasks whose dependencies are done, waits_for is clear, write-sets do not overlap active tasks,
    within max_lines free slots."""
    limit = max_lines if max_lines is not None else int(data.get('max_lines', 6))
    runnable: list[dict] = []
    lines: list[str] = []
    writes: list[str] = []
    for task in data.get('tasks', []):
        if task['status'] != 'queued':
            continue
        if _blockers(data, task, limit, lines, writes):
            continue
        runnable.append(task)
        lines.append(task.get('line') or f"#{task['id']}")
        writes.extend(task.get('writes', []))
    return runnable


def next_actions(data: dict, max_lines: int | None = None) -> dict:
    """Read-only dispatch advice using the same dependency/slot/write checks as claim."""
    limit = max_lines if max_lines is not None else int(data.get('max_lines', 6))
    start_limit = int(data.get('max_task_starts', MAX_TASK_STARTS))
    fixup_limit = int(data.get('max_fixup_rounds', MAX_FIXUP_ROUNDS))
    tasks = data.get('tasks', [])
    policy = data.get('policy') or {}
    entries: list[dict] = []
    lines: list[str] = []
    writes: list[str] = []
    budget = token_budget()
    rows = usage_rows(data.get('created', '')) if budget else []
    # Fixups have priority, but the coordinator still dispatches and atomically claims each chosen task.
    for task in sorted(tasks, key=lambda item: item['status'] != 'fixup'):
        state = task['status']
        starts, fixups = task.get('starts', 0), task.get('fixup_rounds', 0)
        reasons: list[str] = []
        action = 'wait'
        if state in ('queued', 'fixup'):
            reasons = _blockers(data, task, limit, lines, writes)
            if state == 'queued' and start_limit and starts >= start_limit:
                action = 'decision' if not reasons else 'wait'
                reasons.append('task start budget exhausted; user decision needed')
            elif stop := _stop_reason(data, task, budget, rows):
                action = 'decision' if not reasons else 'wait'
                reasons.append(f'{stop}; user decision needed')
            elif not reasons:
                action = 'claim-fixup' if state == 'fixup' else 'claim'
                lines.append(task.get('line') or f"#{task['id']}")
                writes.extend(task.get('writes', []))
        elif state == REVIEWING:
            action = 'review'
        elif state == 'needs_decision':
            action = 'decision'
        elif state == 'held':
            action = 'held-review'
        elif state in ('done', 'closed', 'skipped', 'failed', 'blocked', 'external'):
            action = 'finished' if state in ('done', 'closed', 'skipped') else 'blocked'
        entries.append({'id': task['id'], 'line': task.get('line', ''), 'status': state,
                        'held': bool(task.get('held')), 'action': action, 'blockers': reasons,
                        'approval_required': (policy.get('autostart', 'off') == 'off'
                                              or (task.get('held') and policy.get('autostart') == 'clear')
                                              or (not task.get('line') and not policy.get('fill_slots', False)))
                        if action in ('claim', 'claim-fixup') else None,
                        'starts_remaining': max(0, start_limit - starts) if start_limit else None,
                        'fixup_rounds_remaining': max(0, fixup_limit - fixups) if fixup_limit else None})
    note = _budget_note(budget, rows)
    return {'max_lines': limit, 'tasks': entries, **({'notes': [note]} if note else {})}


def _find(data: dict, task_id: str) -> dict:
    for task in data.get('tasks', []):
        if task['id'] == task_id:
            return task
    raise ValueError(f'unknown task id: {task_id}')


def claim_task(path: Path, task_id: str, line: str | None = None, notes: list[str] | None = None) -> dict:
    with locked_queue(path):
        data = read_queue(path)
        task = _find(data, task_id)
        if task['status'] not in ('queued', 'fixup'):
            raise ValueError(f"task {task_id} cannot be claimed from status '{task['status']}'")
        if line and task.get('line') and line != task['line']:
            raise ValueError(f"task {task_id} is on line {task['line']}, not {line}")
        if line and any(t['line'] == line and t.get('held') != task.get('held') for t in data['tasks']):
            raise ValueError(f"task {task_id} cannot join line {line}: it mixes held and not held tasks")
        if line:
            task['line'] = line
        # The same checks as next-runnable, under the lock: another coordinator may have claimed since.
        reasons = _blockers(data, task, int(data.get('max_lines', 6)))
        if reasons:
            raise ValueError(f"task {task_id} cannot run now: {'; '.join(reasons)}")
        budget = token_budget()
        rows = usage_rows(data.get('created', '')) if budget else []
        if note := _budget_note(budget, rows):
            if notes is not None:
                notes.append(note)
        if stop := _stop_reason(data, task, budget, rows):
            set_status(task, 'needs_decision')
            task['note'] = f'{stop}; go on (raise the budget, then release --status queued, a new budget), skip or close it'
            write_queue(path, data)
            raise ValueError(f'task {task_id} waits for your decision (needs_decision): {stop}')
        if task['status'] == 'queued':
            limit = int(data.get('max_task_starts', MAX_TASK_STARTS))
            if limit and task.get('starts', 0) >= limit:
                set_status(task, 'needs_decision')
                task['note'] = (f"started {task['starts']} times (max_task_starts); go on (release --status queued, "
                                'a new budget), skip or close it')
                write_queue(path, data)
                raise ValueError(f"task {task_id} has started {task['starts']} times (max_task_starts); it waits for "
                                 'your decision (needs_decision)')
            task['starts'] = task.get('starts', 0) + 1
        set_status(task, 'running')
        write_queue(path, data)
        return task


def add_fixup(path: Path, task_id: str, fixes: list[str], title: str = '', writes: list[str] | None = None,
              done_when: str = '') -> dict:
    """Add a fixup task (status fixup) on the line of the tasks it fixes, such as the batched low findings at the
    end of a line. It holds the line until it is claimed and reviewed, and ends held on a held line."""
    with locked_queue(path):
        data = read_queue(path)
        if not task_id.strip():
            raise ValueError('a fixup task needs an ID')
        if any(t['id'] == task_id for t in data.get('tasks', [])):
            raise ValueError(f'task id {task_id} already exists')
        if not fixes:
            raise ValueError('a fixup task needs the tasks it fixes (--for)')
        fixed = [_find(data, ref) for ref in dict.fromkeys(fixes)]
        lines = {t.get('line', '') for t in fixed}
        if len(lines) != 1 or '' in lines:
            raise ValueError(f"the tasks a fixup fixes must share one line, not {', '.join(sorted(lines)) or 'none'}")
        unreviewed = [t['id'] for t in fixed if t['status'] not in (REVIEWING, 'fixup', 'done', 'held')]
        if unreviewed:
            raise ValueError(f"a fixup fixes committed tasks; not yet: {', '.join(unreviewed)}")
        task = {
            'id': task_id,
            'line': lines.pop(),
            'title': title,
            'status': 'fixup',
            'held': any(t.get('held') for t in fixed),
            'tier': max((t.get('tier') or 'normal' for t in fixed), key=('low', 'normal', 'high').index),
            'needs': [],
            'writes': list(writes) if writes else list(dict.fromkeys(w for t in fixed for w in t.get('writes', []))),
            'waits_for': None,
            'reviews': [],
            'note': '',
            'done_when': done_when,
            'fixes': [t['id'] for t in fixed],
        }
        data['tasks'].append(task)
        write_queue(path, data)
        return task


def reviews_needed(policy: dict, tier: str | None) -> int:
    """How many different reviewers a task of tier needs recorded: the queue steps of its tier in review_tiers, as the
    queue's policy snapshot counted them (review_counts); a queue started before that key: two for high, else one."""
    return int((policy.get('review_counts') or {}).get(tier, 2 if tier == 'high' else 1))


def record_review(path: Path, task_id: str, blocking: int = 0, fix_before_deploy: int = 0, low: int = 0, note: str = '',
                  reviewers: list[str] | None = None, single_fallback: bool = False) -> dict:
    for field, count in (('blocking', blocking), ('fix_before_deploy', fix_before_deploy), ('low', low)):
        if type(count) is not int or count < 0:
            raise ValueError(f'{field} must be a non-negative integer')
    # Fewer reviewers than the tier asks for: ap-reviewer stood in and a later review ended as `no review:`.
    if single_fallback and ('ap-reviewer' not in (reviewers or []) or not note.strip()):
        raise ValueError('single fallback needs ap-reviewer among the reviewers and a reason')
    with locked_queue(path):
        data = read_queue(path)
        task = _find(data, task_id)
        if task['status'] not in ('running', REVIEWING):
            raise ValueError(f"task {task_id} has no commit to review (status '{task['status']}', "
                             f"expected 'running' or '{REVIEWING}')")
        policy = data.get('policy')
        if policy is not None and policy.get('review_each_task', True):
            tier = task.get('tier')
            if tier is None or (len(set(reviewers or [])) < reviews_needed(policy, tier) and not single_fallback):
                raise ValueError(f'task {task_id}: required task review evidence is incomplete')
        task.setdefault('reviews', []).append({
            'at': now_iso(), 'blocking': blocking, 'fix_before_deploy': fix_before_deploy, 'low': low, 'note': note,
            **({'reviewers': list(dict.fromkeys(reviewers))} if reviewers is not None else {}),
            **({'single_fallback': True} if single_fallback else {}),
        })
        if blocking > 0 or fix_before_deploy > 0:
            task['fixup_rounds'] = task.get('fixup_rounds', 0) + 1
            set_status(task, 'fixup')
        else:
            set_status(task, 'held' if task.get('held') else 'done')
        if note:
            task['note'] = note
        limit = int(data.get('max_fixup_rounds', MAX_FIXUP_ROUNDS))
        if task['status'] == 'fixup' and limit and task['fixup_rounds'] > limit:
            set_status(task, 'needs_decision')
            task['note'] = (f"review still finds blocking or fix-before-deploy issues after {limit} fixup rounds "
                            f"(max_fixup_rounds ({limit})); go on (release --status queued, a new budget), skip or "
                            'close it' + (f'; {note}' if note else ''))
        write_queue(path, data)
        return task


def resolve_wait(path: Path, task_id: str, outcome: str, reference: str) -> dict:
    """Record a merge/close/timeout event the coordinator verified; never poll or dispatch."""
    if outcome not in ('merged', 'closed', 'timed-out') or not reference.strip():
        raise ValueError('waiting event needs a known outcome and evidence reference')
    with locked_queue(path):
        data = read_queue(path)
        task = _find(data, task_id)
        if task['status'] != 'queued' or not task.get('waits_for'):
            raise ValueError(f'task {task_id} has no queued waiting event')
        task.setdefault('wait_history', []).append({'waits_for': task['waits_for'], 'outcome': outcome,
                                                    'reference': reference})
        if outcome == 'merged':
            task['waits_for'] = None
        else:
            set_status(task, 'needs_decision')
            task['note'] = f'waiting event {outcome}: {reference}'
        write_queue(path, data)
        return task


def release_task(path: Path, task_id: str, status: str, note: str = '', signature: str = '') -> dict:
    with locked_queue(path):
        data = read_queue(path)
        task = _find(data, task_id)
        if status not in TRANSITIONS:
            raise ValueError(f"unknown status '{status}' (one of {', '.join(TRANSITIONS)})")
        if status not in TRANSITIONS.get(task['status'], set()):
            raise ValueError(f"task {task_id} cannot go from '{task['status']}' to '{status}'")
        if status == REVIEWING and task['status'] == 'needs_decision' and not task.get('committed'):
            raise ValueError(f"task {task_id} has no commit under review (it was not '{REVIEWING}')")
        if status == REVIEWING:
            task['committed'] = True
        if task['status'] == 'needs_decision' and status == 'running':
            # It gave up its line and slot while it waited: the checks of a claim from queued apply again.
            reasons = _blockers(data, {**task, 'status': 'queued'}, int(data.get('max_lines', 6)))
            if reasons:
                raise ValueError(f"task {task_id} cannot run now: {'; '.join(reasons)}; release it again when that ends, "
                                 'or release --status queued')
            # The token budget too (the failures start anew below: the user decided to go on).
            budget = token_budget()
            rows = usage_rows(data.get('created', '')) if budget else []
            if stop := _stop_reason(data, {**task, 'failures': []}, budget, rows):
                raise ValueError(f'task {task_id} cannot run now: {stop}; raise the budget, then release it again')
        if task['status'] == 'needs_decision' and status in ('queued', 'running'):
            # The user decided to go on: a new budget of starts and fixup rounds.
            task['starts'] = task['fixup_rounds'] = 0
            task['failures'] = []
        set_status(task, status)
        if note:
            task['note'] = note
        if signature:
            task.setdefault('failures', []).append({'at': now_iso(), 'status': status, 'signature': signature})
        if (status == 'queued' or (status == 'failed' and signature)) and (repeated := repeated_failure(task)):
            set_status(task, 'needs_decision')
            task['note'] = f'same failure twice: {repeated}; go on (release --status queued, a new budget), skip or close it'
        write_queue(path, data)
        return task


def _git(repo: Path, *args: str, ok: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
    result = subprocess.run(['git', '-C', str(repo), '-c', 'core.quotepath=off', *args],
                            capture_output=True, text=True, timeout=60)
    if result.returncode not in ok:
        raise ValueError(f"git {' '.join(args)}: {result.stderr.strip() or 'failed'}")
    return result


def _in_write_set(path: str, writes: list[str]) -> bool:
    for entry in (w.strip().strip('/') for w in writes):
        if any(ch in entry for ch in '*?[') and glob_regex(entry).fullmatch(path) or _under(path, entry):
            return True
    return False


def resolved_commit(repo: Path, ref: str) -> str:
    return _git(repo, 'rev-parse', '--verify', f'{ref}^{{commit}}').stdout.strip()


def changed_files(repo: Path, base: str, head: str) -> list[str]:
    result = _git(repo, 'diff', '--name-only', '--no-renames', '-z', base, head)
    return [path for path in result.stdout.split('\0') if path]


def verify_branch(repo: Path, base: str, branch: str, writes: list[str], one_commit: bool = False,
                  worktree: Path | None = None) -> tuple[list[str], str]:
    """Check a worker's branch instead of trusting its report: the problems, and the OK line when there are none."""
    if _git(repo, 'merge-base', '--is-ancestor', base, branch, ok=(0, 1)).returncode:
        return [f'base {base[:12]} is not an ancestor of {branch}'], ''
    problems = []
    count = int(_git(repo, 'rev-list', '--count', f'{base}..{branch}').stdout)
    if count == 0:
        problems.append(f'{branch}: no commit on the base')
    elif one_commit and count > 1:
        problems.append(f'{branch}: {count} commits on the base, expected one')
    # --no-renames lists a renamed file's old path too: removing it is a change outside the write set as well.
    changed = changed_files(repo, base, branch)
    outside = [path for path in changed if not _in_write_set(path, writes)]
    if outside:
        problems.append('outside the write set: ' + ', '.join(outside))
    if worktree is not None:
        if resolved_commit(worktree, 'HEAD') != resolved_commit(repo, branch):
            problems.append(f'worktree HEAD does not match {branch}')
        dirty = _git(worktree, 'status', '--porcelain', '--untracked-files=all').stdout.splitlines()
        if dirty:
            problems.append('uncommitted changes in the worktree: ' + '; '.join(dirty))
    return problems, f'OK: {branch} has {count} commit(s) on {base[:12]}, {len(changed)} file(s) in the write set'


def _exit_in_worktree(repo: Path, commit: str, command: str, timeout: float,
                      overlay: tuple[str, list[str]] | None = None) -> int | None:
    """Exit code of command in a temporary detached worktree of commit, with the files of overlay (a commit and paths)
    checked out over it; None when it timed out. The worktree is removed on every path."""
    with tempfile.TemporaryDirectory(prefix='red-green-', ignore_cleanup_errors=True) as tmp:
        tree = Path(tmp) / 'tree'
        try:
            _git(repo, 'worktree', 'add', '--detach', str(tree), commit)
            if overlay:
                _git(tree, 'checkout', overlay[0], '--', *(f':(literal){path}' for path in overlay[1]))
            return preflight.run_shell(command, tree, timeout)[0]
        finally:
            _remove_worktree(repo, tree)


def _remove_worktree(repo: Path, tree: Path) -> None:
    # Git refuses a worktree the command damaged (its .git file gone); without the folder it drops the entry.
    for _ in range(2):
        with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
            _git(repo, 'worktree', 'remove', '--force', '--force', str(tree))
            return
        shutil.rmtree(tree, ignore_errors=True)


def _ran(code: int | None) -> bool:
    return code is not None and code >= 0 and code not in NOT_RUN_EXITS


def red_green(repo: Path, base: str, branch: str) -> tuple[dict, str, bool] | None:
    """Run the test files base..branch adds or changes: they must fail on base and pass on branch. Returns the report,
    its line and whether it is a problem; None when off. The settings are those of repo, never of the worker's worktree."""
    path = repo / 'config/parallel.json'
    try:
        config = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    except ValueError as unreadable:
        raise ValueError(f'config/parallel.json: {unreadable}') from None
    value = config.get('red_green') if isinstance(config, dict) else None
    if value is None or (isinstance(value, dict) and value.get('command') is None):
        return None
    if errors := red_green_errors(value):
        raise ValueError('; '.join(errors))
    settings = {**RED_GREEN_DEFAULTS, **value}
    base, head = resolved_commit(repo, base), resolved_commit(repo, branch)
    report: dict[str, Any] = {'status': 'unknown', 'tests': [], 'base_exit': None, 'head_exit': None}
    if _git(repo, 'merge-base', '--is-ancestor', base, head, ok=(0, 1)).returncode:
        return report, 'red-green unknown: the base is not an ancestor of the branch; not a pass', False
    # shortcut: whole files, so a file counts as red when the command fails on it for any reason (also a helper it
    # needs that is no test file and so is missing on the base); run single test functions if that hides empty tests.
    added = _git(repo, 'diff', '--name-only', '--no-renames', '--diff-filter=AMT', '-z', base, head).stdout.split('\0')
    tests = report['tests'] = [name for name in added if name and matches(settings['tests'], name)]
    if not tests:
        report['status'] = 'no_tests'
        return report, 'red-green no_tests: no added or modified file matches red_green.tests', False
    command = settings['command'].replace('{tests}', shlex.join(tests))
    timeout = settings['timeout_seconds']
    error = ''
    try:
        report['head_exit'] = _exit_in_worktree(repo, head, command, timeout)
        report['base_exit'] = _exit_in_worktree(repo, base, command, timeout, (head, tests))
    except (OSError, ValueError, subprocess.SubprocessError) as failure:
        error = str(failure)
    on_base, on_head = report['base_exit'], report['head_exit']
    if _ran(on_head) and on_head != 0:
        status, text = 'not_green', f'the changed tests fail on the head (exit {on_head})'
    elif not (_ran(on_head) and _ran(on_base)):
        why = error or f'timed out or the command did not run (head exit {on_head}, base exit {on_base})'
        status, text = 'unknown', f'not checked, not a pass: {why}'
    elif on_base == 0:
        status, text = 'not_red', 'the changed tests also pass on the base; check what they prove'
    else:
        status, text = 'red_green', f'failed on the base (exit {on_base}), passed on the head'
    report['status'] = status
    problem = status == 'not_green' or (status == 'not_red' and settings['require_red'])
    return report, f'red-green {status}: {text}: {", ".join(tests)}', problem


def _merge_conflicts(repo: Path, left: str, right: str) -> list[str]:
    """Conflicted paths from a dry-run three-way merge of left and right, or [] when clean; never touches the tree."""
    result = _git(repo, 'merge-tree', '--write-tree', '--name-only', '-z', left, right, ok=(0, 1))
    if result.returncode == 0:
        return []
    # Output on conflict with -z: tree OID\0path1\0path2\0\0informational messages.
    paths = []
    for entry in result.stdout.split('\0')[1:]:
        if not entry:
            break
        paths.append(entry)
    return paths or ['(conflict without file list)']


def merge_check(repo: Path, branches: list[str], into: str = 'HEAD') -> tuple[list[str], str]:
    """Dry-run merge of each branch into `into` and of every branch pair against each other, without changing the
    working tree. Returns (problems, ok_line)."""
    problems = []
    for branch in branches:
        conflicts = _merge_conflicts(repo, into, branch)
        if conflicts:
            problems.append(f'merge conflict: {branch} into {into}: ' + ', '.join(conflicts))
    for idx, left in enumerate(branches):
        for right in branches[idx + 1:]:
            conflicts = _merge_conflicts(repo, left, right)
            if conflicts:
                problems.append(f'merge conflict: {left} vs {right}: ' + ', '.join(conflicts))
    return problems, f'OK: {len(branches)} branch(es) merge cleanly into {into} and with each other'


def wave_check(repo: Path, branches: list[str], checks: list[str], timeout: float = 1800) -> tuple[list[str], list[str]]:
    """After a wave's merges: every group branch is in HEAD, the tracked tree is committed (the shared outputs too), and
    the project's checks pass: those of config/ci-checks.json, all of them, then each --check command. Returns the
    report lines and the problems."""
    lines, problems = [], []
    for branch in branches:
        if _git(repo, 'merge-base', '--is-ancestor', branch, 'HEAD', ok=(0, 1)).returncode:
            problems.append(f'{branch} is not merged into HEAD')
    dirty = _git(repo, 'status', '--porcelain', '--untracked-files=no').stdout.splitlines()
    if dirty:
        problems.append('uncommitted changes of tracked files: ' + '; '.join(dirty))
    declared = preflight.load_config(repo).get('checks', [])
    # (name, runner, its argument): a declared check's dict or a --check command string.
    runs: list[tuple[str, Callable[[Path, Any], tuple[bool, str]], Any]] = [
        (item.get('name') or item.get('command', '<unnamed>'), preflight.run_check, item) for item in declared]
    runs += [(cmd, lambda _repo, cmd: _shell_check(cmd, repo, timeout), cmd) for cmd in checks]
    for name, run, what in runs:
        ok, output = run(repo, what)
        lines.append(f'PASS {name}' if ok else f"FAIL {name}\n" + '\n'.join(output.rstrip().splitlines()[-20:]))
        if not ok:
            problems.append(f'check failed: {name}')
    if not runs:
        problems.append('no checks: declare them in config/ci-checks.json or give --check')
    if not problems:
        lines.append(f'OK: {len(branches)} branch(es) in HEAD, {len(runs)} check(s) passed')
    return lines, problems


def _shell_check(cmd: str, repo: Path, timeout: float) -> tuple[bool, str]:
    code, output = preflight.run_shell(cmd, repo, timeout)
    return code == 0, output if code is not None else f'timed out after {timeout:g} s\n{output}'


def format_summary(data: dict, stale_hours: float = STALE_HOURS) -> str:
    tasks = data.get('tasks', [])
    now = datetime.now(UTC)
    counts: dict[str, int] = {}
    for task in tasks:
        counts[task['status']] = counts.get(task['status'], 0) + 1
    parts = [f'{k}={v}' for k, v in sorted(counts.items())]
    lines = [f"Queue ({len(tasks)} tasks): " + (', '.join(parts) if parts else 'empty')]
    by_id = {t['id']: t for t in tasks}
    for task in tasks:
        changed = task.get('changed_at') or data.get('updated')    # a queue made before changed_at
        if stale_hours > 0 and task['status'] in STALE_STATES and changed:
            hours = (now - datetime.fromisoformat(changed)).total_seconds() / 3600
            if hours >= stale_hours:
                age = f'{hours:.0f} h' if hours >= 1 else f'{hours * 60:.0f} min'
                lines.append(f"  - {task['id']} [stale] {task['status']} with no change for {age}: if its "
                             'session is gone, check its worktree, ask the user, then release it')
        if task['status'] in ('needs_decision', 'blocked', 'failed', 'fixup'):
            lines.append(f"  - {task['id']} [{task['status']}] {task.get('title', '')} {task.get('note', '')}".rstrip())
        elif task['status'] == 'queued':
            # A dependency that ended without its change on the line (held, skipped, failed, ...) stalls the task.
            stuck = [d for d in task.get('needs', []) if not dependency_met(task, by_id.get(d, {})) and
                     by_id.get(d, {}).get('status') in
                     (set(TRANSITIONS) - set(SATISFIED_STATES) - {'queued', 'running', 'fixup', REVIEWING}) | {None}]
            if stuck:
                lines.append(f"  - {task['id']} [waits] {task.get('title', '')} needs "
                             + ', '.join(f"{d} ({by_id.get(d, {}).get('status', 'unknown')})" for d in stuck))
    return '\n'.join(lines)


def brief_facts(data: dict, task_id: str, repo: Path) -> dict:
    """Read-only factual brief fields, with candidate scoped rules for existing or named write paths."""
    from review_package import check_plain, rule_regex
    from sync_agents import RULES, load_rules

    task = _find(data, task_id)
    writes = task.get('writes', [])
    existing = _git(repo, 'ls-files', '-z').stdout.split('\0')
    paths = {path for path in existing if path and _in_write_set(path, writes)}
    paths.update(path for path in writes if not any(char in path for char in '*?['))
    check_plain(repo, RULES)
    rules = [rel for rel, kind, globs, _, _ in load_rules(repo) if kind == 'scoped'
             and any(rule_regex(glob).fullmatch(path) for glob in globs for path in paths)]
    return {'task': {key: task.get(key) for key in ('id', 'title', 'done_when', 'note', 'line', 'held', 'tier',
                                                    'needs', 'writes')},
            'worktree': str(repo.resolve()), 'branch': _git(repo, 'rev-parse', '--abbrev-ref', 'HEAD').stdout.strip(),
            'head': resolved_commit(repo, 'HEAD'), 'candidate_scoped_rules': rules}


def main(argv: list[str] | None = None) -> int:
    import review_coverage
    from queue_workflow import (
        classify,
        done_commands,
        publication,
        publication_policy,
        queue_report,
        record_question,
        record_verification,
        task_verification,
        update_check_evidence,
    )

    top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = top.add_subparsers(dest='command', required=True)

    p_init = sub.add_parser('init', help='initialize a queue JSON file from a tasks JSON file')
    p_init.add_argument('--file', type=Path, required=True)
    p_init.add_argument('--tasks', type=Path, required=True)
    p_init.add_argument('--max-lines', type=int, default=6)
    p_init.add_argument('--max-task-starts', type=int, default=MAX_TASK_STARTS, help='0: no limit')
    p_init.add_argument('--max-fixup-rounds', type=int, default=MAX_FIXUP_ROUNDS, help='0: no limit')
    p_init.add_argument('--policy-root', type=Path, help='snapshot approved project publication and check policy')
    p_init.add_argument('--pr-base', help='override the approved queue target base when snapshotting policy')

    p_class = sub.add_parser('classify', help='read-only: which tasks of a tasks JSON file match the risky policy')
    p_class.add_argument('--tasks', type=Path, required=True)
    p_class.add_argument('--policy-root', type=Path, default=Path('.'), help='the project (default: the current folder)')

    p_next = sub.add_parser('next-runnable', help='list runnable queued task IDs')
    p_next.add_argument('--file', type=Path, required=True)
    p_next.add_argument('--max-lines', type=int)

    p_actions = sub.add_parser('next-actions', help='JSON dispatch advice and blockers, without changing the queue')
    p_actions.add_argument('--file', type=Path, required=True)
    p_actions.add_argument('--max-lines', type=int)

    p_brief = sub.add_parser('brief-facts', help='read-only task brief facts and candidate scoped rules')
    p_brief.add_argument('--file', type=Path, required=True)
    p_brief.add_argument('--repo', type=Path, default=Path.cwd())
    p_brief.add_argument('task')

    p_claim = sub.add_parser('claim', help='claim a queued/fixup task as running')
    p_claim.add_argument('--file', type=Path, required=True)
    p_claim.add_argument('task')
    p_claim.add_argument('--line')

    p_add = sub.add_parser('add', help='add a fixup task on the line of the tasks it fixes')
    p_add.add_argument('--file', type=Path, required=True)
    p_add.add_argument('task')
    p_add.add_argument('--for', dest='fixes', required=True, help='comma-separated IDs of the tasks it fixes')
    p_add.add_argument('--title', default='')
    p_add.add_argument('--write', action='append', dest='writes',
                       help='a write-set entry (repeatable); default: the write sets of the fixed tasks')
    p_add.add_argument('--done-when', default='', help="the fixup's acceptance criteria")

    p_rev = sub.add_parser('record-review', help='record review findings and route to fixup or done/held')
    p_rev.add_argument('--file', type=Path, required=True)
    p_rev.add_argument('task')
    p_rev.add_argument('--blocking', type=int, default=0)
    p_rev.add_argument('--fix-before-deploy', type=int, default=0)
    p_rev.add_argument('--low', type=int, default=0)
    p_rev.add_argument('--note', default='')
    p_rev.add_argument('--reviewer', action='append', dest='reviewers', help='each reviewer whose findings were routed')
    p_rev.add_argument('--single-fallback', action='store_true', help='fewer reviewers than the tier asks for, ap-reviewer among them (a `no review:` result); explain in --note')

    p_wait = sub.add_parser('resolve-wait', help='record the independently verified outcome of a waiting event')
    p_wait.add_argument('--file', type=Path, required=True)
    p_wait.add_argument('--task', required=True)
    p_wait.add_argument('--outcome', choices=('merged', 'closed', 'timed-out'), required=True)
    p_wait.add_argument('--reference', required=True)

    p_rel = sub.add_parser('release', help='set a task status and free its slot')
    p_rel.add_argument('--file', type=Path, required=True)
    p_rel.add_argument('task')
    p_rel.add_argument('--status', required=True)
    p_rel.add_argument('--note', default='')
    p_rel.add_argument('--error', default='', help='the failed attempt\'s error text; its first line becomes the failure signature')
    p_rel.add_argument('--failing-test', action='append', default=[], dest='failing_tests',
                       help='a failing test ID (repeatable); the sorted IDs are the signature when given')

    p_report = sub.add_parser('report', help='structured queue end report')
    p_report.add_argument('--file', type=Path, required=True)
    p_report.add_argument('--progress', type=Path)
    p_public = sub.add_parser('publication', help='read-only local publication eligibility')
    p_public.add_argument('--file', type=Path, required=True)
    p_public.add_argument('--repo', type=Path, default=Path('.'))
    p_public.add_argument('--line', required=True)
    p_public.add_argument('--branch', required=True)
    p_public.add_argument('--base', required=True)
    p_public.add_argument('--worktree', type=Path, required=True)
    p_public.add_argument('--review-file', type=Path, required=True)
    p_evidence = sub.add_parser('record-check', help='attach a verified worker or precheck result to a task commit')
    p_evidence.add_argument('--file', type=Path, required=True)
    p_evidence.add_argument('--task', required=True)
    p_evidence.add_argument('--head', required=True)
    p_evidence.add_argument('--reference', required=True)
    p_evidence.add_argument('--precheck', type=int)
    p_evidence.add_argument('--result', choices=('GO', 'BLOCKED'))
    p_question = sub.add_parser('question', help='record or answer one task question')
    p_question.add_argument('--file', type=Path, required=True)
    p_question.add_argument('--task', required=True)
    p_question.add_argument('--question', required=True)
    p_question.add_argument('--answer')

    p_sum = sub.add_parser('summary', help='print queue status summary')
    p_sum.add_argument('--file', type=Path, required=True)
    p_sum.add_argument('--stale-hours', type=float,
                       help='list running or reviewing tasks unchanged this long (default: stale_hours; 0: off)')

    p_ver = sub.add_parser('verify', help="check a worker's branch: base, commits, write set, clean worktree")
    p_ver.add_argument('--repo', type=Path, default=Path('.'), help='the repository (default: the current folder)')
    p_ver.add_argument('--base', required=True, help='the commit the work started from')
    p_ver.add_argument('--branch', required=True, help="the worker's branch or commit")
    p_ver.add_argument('--write', action='append', dest='writes', help='a write-set entry (repeatable)')
    p_ver.add_argument('--file', type=Path, help='the queue file, with --task')
    p_ver.add_argument('--task', help="take the write set from this queue task")
    p_ver.add_argument('--one-commit', action='store_true', help='exactly one commit (a queue task)')
    p_ver.add_argument('--worktree', type=Path, help="the worker's worktree, which must have no uncommitted changes")
    p_ver.add_argument('--json', action='store_true', help='structured verification with immutable commit IDs')
    p_ver.add_argument('--record', action='store_true', help='record successful verification for --task in --file')
    p_ver.add_argument('--replace', help='formerly verified task SHA replaced by a rebase; requires --record')
    p_ver.add_argument('--task-text', default='', help='task plan text for matching precheck keywords')

    p_merge = sub.add_parser('merge-check', help='dry-run git merge-tree of branch(es) into a target and with each other')
    p_merge.add_argument('--repo', type=Path, default=Path('.'), help='the repository (default: the current folder)')
    p_merge.add_argument('--into', default='HEAD', help='target ref to merge into (default: HEAD)')
    p_merge.add_argument('--branch', action='append', dest='branches', required=True,
                         help='a branch or commit to test (repeatable)')

    p_wave = sub.add_parser('wave-check', help="after a wave's merges: branches in HEAD, a clean tree, the checks pass")
    p_wave.add_argument('--repo', type=Path, default=Path('.'), help='the repository (default: the current folder)')
    p_wave.add_argument('--branch', action='append', dest='branches', required=True,
                        help="a merged group's branch (repeatable)")
    p_wave.add_argument('--check', action='append', dest='checks', default=[],
                        help='a check command run after those of config/ci-checks.json (repeatable)')
    p_wave.add_argument('--timeout', type=float, default=1800, help='seconds for each --check command (default 1800)')

    p_val = sub.add_parser('validate-config', help='validate config/parallel.json against templates/parallel.json')
    p_val.add_argument('--root', type=Path, default=ROOT)

    args = top.parse_args(argv)
    try:
        if args.command == 'init':
            if args.pr_base and not args.policy_root:
                raise ValueError('--pr-base requires --policy-root')
            raw = json.loads(args.tasks.read_text(encoding='utf-8'))
            init_queue(args.file, raw, args.max_lines, args.max_task_starts, args.max_fixup_rounds,
                       publication_policy(args.policy_root, args.pr_base) if args.policy_root else None)
            print(f'initialized {len(raw)} task(s) in {args.file}')
        elif args.command == 'classify':
            print(json.dumps(classify(json.loads(args.tasks.read_text(encoding='utf-8')), args.policy_root), indent=2))
        elif args.command == 'next-runnable':
            for task in next_runnable(read_queue(args.file), args.max_lines):
                print(task['id'])
        elif args.command == 'next-actions':
            print(json.dumps(next_actions(read_queue(args.file), args.max_lines), indent=2))
        elif args.command == 'brief-facts':
            print(json.dumps(brief_facts(read_queue(args.file), args.task, args.repo), indent=2))
        elif args.command == 'claim':
            notes: list[str] = []
            task = claim_task(args.file, args.task, args.line, notes)
            for line in notes:
                print(line)
            print(f"claimed {task['id']} ({task['status']})")
            if task.get('done_when'):
                print(f"done when: {task['done_when']}")
        elif args.command == 'add':
            fixes = [ref.strip() for ref in args.fixes.split(',') if ref.strip()]
            task = add_fixup(args.file, args.task, fixes, args.title, args.writes, args.done_when)
            print(f"added {task['id']} ({task['status']}) on line {task['line']}")
        elif args.command == 'record-review':
            task = record_review(args.file, args.task, args.blocking, args.fix_before_deploy, args.low, args.note,
                                 args.reviewers, args.single_fallback)
            print(f"reviewed {task['id']} -> {task['status']}")
        elif args.command == 'resolve-wait':
            print(json.dumps(resolve_wait(args.file, args.task, args.outcome, args.reference), indent=2))
        elif args.command == 'release':
            task = release_task(args.file, args.task, args.status, args.note,
                                failure_signature(args.error, args.failing_tests))
            print(f"released {task['id']} -> {task['status']}")
        elif args.command == 'report':
            progress = json.loads(args.progress.read_text()) if args.progress else None
            print(json.dumps(queue_report(read_queue(args.file), progress), indent=2))
        elif args.command == 'publication':
            result = publication(read_queue(args.file), args.repo, args.line, args.branch, args.base,
                                 args.worktree, review_coverage.read_evidence(args.review_file))
            print(json.dumps(result, indent=2))
            return 0 if result['eligible'] else 1
        elif args.command == 'record-check':
            if (args.precheck is None) != (args.result is None):
                raise ValueError('--precheck and --result must be given together')
            update_check_evidence(args.file, args.task, args.head, args.reference, args.precheck, args.result)
        elif args.command == 'question':
            record_question(args.file, args.task, args.question, args.answer)
        elif args.command == 'summary':
            hours = parallel_setting('stale_hours', STALE_HOURS) if args.stale_hours is None else args.stale_hours
            print(format_summary(read_queue(args.file), hours))
        elif args.command == 'verify':
            writes = list(args.writes or [])
            task = None
            policy = None
            if args.task:
                if not args.file:
                    raise ValueError('--task needs --file')
                state = read_queue(args.file)
                task = _find(state, args.task)
                policy = state.get('policy')
                writes += task.get('writes', [])
            if not writes:
                raise ValueError('no write set: give --write or --file with --task')
            if args.replace and not args.record:
                raise ValueError('--replace requires --record')
            if args.record and (task is None or args.writes):
                raise ValueError('--record needs --file and --task without an extra write set')
            if args.json or args.record:
                result = task_verification(args.repo, args.base, args.branch, writes, args.worktree,
                                           args.one_commit, task, args.task_text, policy)
                if check := red_green(args.repo, result['base'], result['head']):
                    result['red_green'], line, problem = check
                    if problem:
                        result['problems'].append(line)
                        result['ok'] = False
                if args.record and result['ok'] and task is not None:
                    record_verification(args.file, args.task, result, task, args.replace)
                    result = {**result, 'next': done_commands(args.file, task, result, policy)}
                print(json.dumps(result, indent=2))
                return 0 if result['ok'] else 1
            problems, ok_line = verify_branch(args.repo, args.base, args.branch, writes, args.one_commit,
                                              args.worktree)
            notes = []
            if check := red_green(args.repo, args.base, args.branch):
                _, line, problem = check
                (problems if problem else notes).append(line)
            print('\n'.join([*(problems or [ok_line]), *notes]))
            return 1 if problems else 0
        elif args.command == 'merge-check':
            problems, ok_line = merge_check(args.repo, args.branches, args.into)
            print('\n'.join(problems) if problems else ok_line)
            return 1 if problems else 0
        elif args.command == 'wave-check':
            lines, problems = wave_check(args.repo.resolve(), args.branches, args.checks, args.timeout)
            print('\n'.join([*lines, *problems]))
            return 1 if problems else 0
        elif args.command == 'validate-config':
            cfg_path = args.root.resolve() / 'config/parallel.json'
            if not cfg_path.is_file():
                return 0
            errs = parallel_errors(json.loads(cfg_path.read_text(encoding='utf-8')))
            for err in errs:
                print(err)
            return 1 if errs else 0
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f'queue_state: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
