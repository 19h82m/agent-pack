#!/usr/bin/env python3
"""Queue bookkeeping and config validation for /ap-parallel --queue. Standard library only."""
from __future__ import annotations
import argparse
import contextlib
import fcntl
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DONE_STATES = ('done', 'held', 'skipped', 'closed')
ACTIVE_STATES = ('running', 'fixup')
VALID_AUTOSTART = ('off', 'clear', 'clear-and-held')
VALID_PUSH = ('hold', 'backup', 'pr')


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec='seconds')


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
    if 'autostart' in config and config['autostart'] not in VALID_AUTOSTART:
        errors.append(f"'autostart' must be one of {', '.join(VALID_AUTOSTART)}")
    if 'push' in config and config['push'] not in VALID_PUSH:
        errors.append(f"'push' must be one of {', '.join(VALID_PUSH)}")
    return errors


@contextlib.contextmanager
def locked_queue(path: Path):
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


def init_queue(path: Path, tasks: list[dict], max_lines: int = 6) -> dict:
    normalized = []
    for raw in tasks:
        normalized.append({
            'id': str(raw['id']),
            'line': str(raw.get('line', '')),
            'title': str(raw.get('title', '')),
            'status': str(raw.get('status', 'queued')),
            'held': bool(raw.get('held', False)),
            'needs': [str(d) for d in raw.get('needs', [])],
            'writes': [str(w) for w in raw.get('writes', [])],
            'waits_for': raw.get('waits_for'),
            'reviews': [],
            'note': str(raw.get('note', '')),
        })
    data = {'version': 1, 'created': now_iso(), 'updated': now_iso(), 'max_lines': max_lines, 'tasks': normalized}
    with locked_queue(path):
        write_queue(path, data)
    return data


def next_runnable(data: dict, max_lines: int | None = None) -> list[dict]:
    """Return queued tasks whose dependencies are met, waits_for is clear, write-sets do not overlap active tasks,
    within max_lines free slots."""
    limit = max_lines if max_lines is not None else int(data.get('max_lines', 6))
    tasks = data.get('tasks', [])
    by_id = {t['id']: t for t in tasks}
    active = [t for t in tasks if t['status'] in ACTIVE_STATES]
    active_lines = {t['line'] for t in active if t.get('line')}
    active_writes = {w for t in active for w in t.get('writes', [])}
    free_slots = max(0, limit - len(active))
    if free_slots == 0:
        return []
    runnable = []
    for task in tasks:
        if task['status'] != 'queued':
            continue
        if task.get('waits_for'):
            continue
        if any(by_id.get(dep, {}).get('status') not in DONE_STATES for dep in task.get('needs', [])):
            continue
        if task.get('line') and task['line'] in active_lines:
            continue
        if active_writes & set(task.get('writes', [])):
            continue
        runnable.append(task)
        if task.get('line'):
            active_lines.add(task['line'])
        active_writes.update(task.get('writes', []))
        if len(runnable) >= free_slots:
            break
    return runnable


def _find(data: dict, task_id: str) -> dict:
    for task in data.get('tasks', []):
        if task['id'] == task_id:
            return task
    raise ValueError(f'unknown task id: {task_id}')


def claim_task(path: Path, task_id: str, line: str | None = None) -> dict:
    with locked_queue(path):
        data = read_queue(path)
        task = _find(data, task_id)
        if task['status'] not in ('queued', 'fixup'):
            raise ValueError(f"task {task_id} cannot be claimed from status '{task['status']}'")
        task['status'] = 'running'
        if line:
            task['line'] = line
        write_queue(path, data)
        return task


def record_review(path: Path, task_id: str, blocking: int = 0, fix_before_deploy: int = 0, low: int = 0, note: str = '') -> dict:
    with locked_queue(path):
        data = read_queue(path)
        task = _find(data, task_id)
        task.setdefault('reviews', []).append({
            'at': now_iso(), 'blocking': blocking, 'fix_before_deploy': fix_before_deploy, 'low': low, 'note': note,
        })
        if blocking > 0 or fix_before_deploy > 0:
            task['status'] = 'fixup'
        else:
            task['status'] = 'held' if task.get('held') else 'done'
        if note:
            task['note'] = note
        write_queue(path, data)
        return task


def release_task(path: Path, task_id: str, status: str, note: str = '') -> dict:
    with locked_queue(path):
        data = read_queue(path)
        task = _find(data, task_id)
        task['status'] = status
        if note:
            task['note'] = note
        write_queue(path, data)
        return task


def format_summary(data: dict) -> str:
    tasks = data.get('tasks', [])
    counts: dict[str, int] = {}
    for task in tasks:
        counts[task['status']] = counts.get(task['status'], 0) + 1
    parts = [f'{k}={v}' for k, v in sorted(counts.items())]
    lines = [f"Queue ({len(tasks)} tasks): " + (', '.join(parts) if parts else 'empty')]
    for task in tasks:
        if task['status'] in ('needs_decision', 'blocked', 'failed', 'fixup'):
            lines.append(f"  - {task['id']} [{task['status']}] {task.get('title', '')} {task.get('note', '')}".rstrip())
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = top.add_subparsers(dest='command', required=True)

    p_init = sub.add_parser('init', help='initialize a queue JSON file from a tasks JSON file')
    p_init.add_argument('--file', type=Path, required=True)
    p_init.add_argument('--tasks', type=Path, required=True)
    p_init.add_argument('--max-lines', type=int, default=6)

    p_next = sub.add_parser('next-runnable', help='list runnable queued task IDs')
    p_next.add_argument('--file', type=Path, required=True)
    p_next.add_argument('--max-lines', type=int)

    p_claim = sub.add_parser('claim', help='claim a queued/fixup task as running')
    p_claim.add_argument('--file', type=Path, required=True)
    p_claim.add_argument('task')
    p_claim.add_argument('--line')

    p_rev = sub.add_parser('record-review', help='record review findings and route to fixup or done/held')
    p_rev.add_argument('--file', type=Path, required=True)
    p_rev.add_argument('task')
    p_rev.add_argument('--blocking', type=int, default=0)
    p_rev.add_argument('--fix-before-deploy', type=int, default=0)
    p_rev.add_argument('--low', type=int, default=0)
    p_rev.add_argument('--note', default='')

    p_rel = sub.add_parser('release', help='set a task status and free its slot')
    p_rel.add_argument('--file', type=Path, required=True)
    p_rel.add_argument('task')
    p_rel.add_argument('--status', required=True)
    p_rel.add_argument('--note', default='')

    p_sum = sub.add_parser('summary', help='print queue status summary')
    p_sum.add_argument('--file', type=Path, required=True)

    p_val = sub.add_parser('validate-config', help='validate config/parallel.json against templates/parallel.json')
    p_val.add_argument('--root', type=Path, default=ROOT)

    args = top.parse_args(argv)
    try:
        if args.command == 'init':
            raw = json.loads(args.tasks.read_text(encoding='utf-8'))
            init_queue(args.file, raw, args.max_lines)
            print(f'initialized {len(raw)} task(s) in {args.file}')
        elif args.command == 'next-runnable':
            for task in next_runnable(read_queue(args.file), args.max_lines):
                print(task['id'])
        elif args.command == 'claim':
            task = claim_task(args.file, args.task, args.line)
            print(f"claimed {task['id']} ({task['status']})")
        elif args.command == 'record-review':
            task = record_review(args.file, args.task, args.blocking, args.fix_before_deploy, args.low, args.note)
            print(f"reviewed {task['id']} -> {task['status']}")
        elif args.command == 'release':
            task = release_task(args.file, args.task, args.status, args.note)
            print(f"released {task['id']} -> {task['status']}")
        elif args.command == 'summary':
            print(format_summary(read_queue(args.file)))
        elif args.command == 'validate-config':
            cfg_path = args.root.resolve() / 'config/parallel.json'
            if not cfg_path.is_file():
                return 0
            errs = parallel_errors(json.loads(cfg_path.read_text(encoding='utf-8')))
            for err in errs:
                print(err)
            return 1 if errs else 0
    except (ValueError, OSError) as error:
        print(f'queue_state: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
