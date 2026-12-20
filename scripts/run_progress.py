#!/usr/bin/env python3
"""Progress of an /ap-parallel or /ap-one-by-one run for the Fleet panel (fleet-board plugin).

The commands call it on every status change; it keeps one JSON file per run in ~/.claude-fleet/runs/ (FLEET_HOME moves
it), next to the cross-check runs that cross_check.py copies there. The panel tells the two apart by "kind": a progress
run has one of KINDS, a cross-check run has none. Each write is atomic (a temporary file, then a rename) under a lock
file per run, so two calls at once never lose an update and the panel never reads half a file.

Each run may also keep a folder runs/<run>/ (path creates it): the queue file, briefs, patches, review reports and the
end page of /ap-parallel --queue, so a reboot loses nothing. The panel reads only the JSON files there and skips
folders. clean removes the folder of a run finished more than --days days ago (default keep_days_done of
the run's project config/parallel.json, 7) and of an unfinished run idle more than --stale-days days (default keep_days_stale, 30), with the
run's JSON and lock file; never a run whose lock is held or that changed in the last day.

It is optional: a command works the same without it. It never stops the caller: a problem of its own (no such run, a
broken file, a folder it cannot write) is one line on stderr and exit 0; only wrong arguments exit 2.

Usage:
  run_progress.py start --kind parallel|parallel-queue|one-by-one --project P --title T --total N [--session S] [--run ID]
      prints the run id; the other subcommands take it with --run
  run_progress.py line --run ID NAME [--title T]
  run_progress.py task --run ID TASK --status STATUS [--line L] [--title T] [--note N]
  run_progress.py review --run ID TASK running|done [--findings N]
  run_progress.py current --run ID TASK [--title T]
  run_progress.py finish --run ID [--status done|stopped] [--keep-days N]
      also prints the run folder and when clean removes it
  run_progress.py path --run ID
      prints the run's folder, creating it
  run_progress.py save --run ID --name FILE --from SRC
      copies a plan, queue or brief into the durable run folder (outside /tmp) and prints its path
  run_progress.py show --run ID
      prints the run's timeline (every start, status change, review and finish with its time, kept in "events") and
      says when a running run has not changed for two hours, which usually means it was interrupted
  run_progress.py clean [--days N] [--stale-days M]
      removes old run folders (see above) and prints one line per removed run
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta
from pathlib import Path

from sync_backups import private_dirs

ROOT = Path(__file__).resolve().parents[1]
KINDS = ('parallel', 'parallel-queue', 'one-by-one')
# queued: not started; running (fixup: a review's fix being made); done; held: done on a held branch, waits for the
# person's cross-check; needs_decision, blocked, external: waits for a person; failed; and the outcomes of
# /ap-one-by-one: later (queued for after the walk-through), skipped, closed (already closed).
STATUSES = ('queued', 'running', 'fixup', 'done', 'held', 'needs_decision', 'blocked', 'external', 'failed',
            'skipped', 'later', 'closed')
TEXT = 200
KEEP_DAYS_DONE = 7  # when config/parallel.json does not say (keep_days_done, keep_days_stale)
KEEP_DAYS_STALE = 30
IDLE_HOURS = 2  # show calls a running run without a change for this long probably interrupted
DAY = 86400
SAFE = re.compile(r'[^\w.-]+')


def parallel_setting(key: str, default: int, root: Path | None = None) -> int:
    """A whole number from 0 of config/parallel.json; the default when the file or key is missing, and with a line on
    stderr when the file or value is invalid (bookkeeping never stops the caller)."""
    path = (root or ROOT) / 'config/parallel.json'
    try:
        found = json.loads(path.read_text(encoding='utf-8'))
        value = found.get(key, default) if isinstance(found, dict) else None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f'{key} must be a non-negative integer')
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as error:
        print(f'config/parallel.json: {error}; using {key} {default}', file=sys.stderr)
        return default
    return value


def repo_common_dir(cwd: Path | None = None) -> str | None:
    """Canonical Git common directory for CWD (identical across main checkout and linked worktrees), or None."""
    try:
        res = subprocess.run(
            ['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
            cwd=cwd or Path.cwd(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
    except OSError:
        return None
    text = res.stdout.strip()
    return str(Path(text).resolve()) if res.returncode == 0 and text else None


def archive_run(runs: Path, data: dict) -> None:
    """Append a finished parallel run record to runs-archive.jsonl before sweep deletes its JSON.
    Raises OSError on write failure so sweep skips deletion rather than losing history."""
    if data.get('kind') not in ('parallel', 'parallel-queue') or data.get('status') not in ('done', 'stopped'):
        return
    archive = runs.parent / 'runs-archive.jsonl'
    with open(archive, 'a', encoding='utf-8') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            handle.write(json.dumps(data, ensure_ascii=False) + '\n')
            handle.flush()
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def archived_ids(runs: Path) -> set[str]:
    """Run IDs already recorded in runs-archive.jsonl, so start --run ID allocates a suffix instead of reusing."""
    archive = runs.parent / 'runs-archive.jsonl'
    if not archive.is_file():
        return set()
    ids: set[str] = set()
    try:
        for line in archive.read_text(encoding='utf-8').splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and isinstance(rec.get('run'), str) and rec['run']:
                ids.add(rec['run'])
    except OSError:
        return set()
    return ids


def fleet_runs() -> Path:
    return Path(os.environ.get('FLEET_HOME') or Path.home() / '.claude-fleet') / 'runs'


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def clean(value: str | None) -> str:
    """One line of at most TEXT characters; an unexpanded ${...} placeholder (a client that does not substitute it)
    counts as empty."""
    text = ' '.join(str(value or '').split())
    if text.startswith('${') and text.endswith('}'):
        return ''
    return text[:TEXT]


def run_id(raw: str) -> str:
    return SAFE.sub('-', raw).strip('-.')[:120]


def path_of(run: str) -> Path:
    return fleet_runs() / f'{run_id(run)}.json'


def folder_of(run: str) -> Path:
    return fleet_runs() / run_id(run)


@contextlib.contextmanager
def locked(run: str) -> Iterator[None]:
    runs = private_dirs(fleet_runs())
    with open(runs / f'.{run_id(run)}.lock', 'a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def write(path: Path, data: dict) -> None:
    data['updated'] = now()
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.stem}.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(data, handle, ensure_ascii=False)
            handle.write('\n')
        os.chmod(temp, 0o644)
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def load(path: Path) -> dict:
    """The run's file, with every list and field the subcommands use in place; raises LookupError when it is missing
    or not a progress run."""
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        raise LookupError(f'no run file {path}; start the run first') from None
    except ValueError as error:
        raise LookupError(f'{path} is not JSON ({error})') from None
    if not isinstance(data, dict) or data.get('kind') not in KINDS:
        raise LookupError(f'{path} is not a progress run')
    for key in ('tasks', 'lines', 'reviews', 'events'):
        if not isinstance(data.get(key), list):
            data[key] = []
    data['tasks'] = [one for one in data['tasks'] if isinstance(one, dict) and one.get('id')]
    data['lines'] = [one for one in data['lines'] if isinstance(one, dict) and one.get('name')]
    data['reviews'] = [one for one in data['reviews'] if isinstance(one, dict) and one.get('task')]
    data['events'] = [one for one in data['events'] if isinstance(one, dict) and one.get('event')]
    return data


def task_of(data: dict, task: str) -> dict:
    for one in data['tasks']:
        if one['id'] == task:
            return one
    one = {'id': task, 'line': '', 'title': '', 'status': 'queued', 'since': now()}
    data['tasks'].append(one)
    return one


def record(data: dict, event: str, **fields: object) -> None:
    """Append a timed event to the run's timeline; fields that are None or empty are left out."""
    data['events'].append({'at': now(), 'event': event,
                                          **{key: value for key, value in fields.items() if value not in (None, '')}})


def set_status(data: dict, one: dict, status: str, note: str | None = None,
               for_tasks: list[str] | None = None) -> None:
    if one.get('status') != status:
        one['status'] = status
        one['since'] = now()
        record(data, 'task', task=one['id'], status=status, note=note, for_tasks=for_tasks or None)


def line_of(data: dict, name: str) -> dict:
    for one in data['lines']:
        if one['name'] == name:
            return one
    one = {'name': name, 'title': ''}
    data['lines'].append(one)
    return one


def start(args: argparse.Namespace) -> str:
    project_root = Path.cwd().resolve()
    project = clean(args.project) or project_root.name
    retention = {key: parallel_setting(key, default, project_root) for key, default in
                 (('keep_days_done', KEEP_DAYS_DONE), ('keep_days_stale', KEEP_DAYS_STALE))}
    base = run_id(args.run or f"{project}-{args.kind}-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
    used_archived = archived_ids(fleet_runs())
    number = 1
    while True:
        # Two runs started in the same second (or with one --run, including archived runs) must not share an ID.
        run = base if number == 1 else run_id(f'{base[:116]}-{number}')
        path = path_of(run)
        with locked(run):
            if not path.exists() and run not in used_archived:
                stamp = now()
                write(path, {'kind': args.kind, 'run': run, 'project': project,
                             'project_root': str(project_root), 'repo_common_dir': repo_common_dir(), 'retention': retention,
                             'session': clean(args.session),
                             'title': clean(args.title), 'status': 'running', 'total': max(0, args.total),
                             'current': None, 'created': stamp, 'finished': None, 'tasks': [], 'lines': [],
                             'reviews': [], 'events': [{'at': stamp, 'event': 'start'}]})
                return run
        number += 1


def change(args: argparse.Namespace) -> None:
    path = path_of(args.run)
    if not path.is_file():
        raise LookupError(f'no run file {path}; start the run first')
    with locked(args.run):
        data = load(path)
        if args.command == 'line':
            one = line_of(data, clean(args.name))
            if args.title is not None:
                one['title'] = clean(args.title)
        elif args.command == 'task':
            one = task_of(data, clean(args.task))
            targets = [clean(part) for raw in (args.for_tasks or []) for part in raw.split(',') if clean(part)]
            if targets:
                one['for_tasks'] = targets
            set_status(data, one, args.status, clean(args.note) if args.note is not None else None,
                       for_tasks=targets or None)
            if args.line is not None:
                one['line'] = clean(args.line)
                if one['line']:
                    line_of(data, one['line'])
            if args.title is not None:
                one['title'] = clean(args.title)
            if args.note is not None:
                one['note'] = clean(args.note)
        elif args.command == 'current':
            task = clean(args.task)
            one = task_of(data, task)
            if one['status'] == 'queued':
                set_status(data, one, 'running')
            if args.title is not None:
                one['title'] = clean(args.title)
            data['current'] = task
        elif args.command == 'review':
            task = clean(args.task)
            last = next((one for one in reversed(data['reviews']) if one['task'] == task), None)
            if args.state == 'running' or last is None or last.get('status') != 'running':
                last = {'task': task, 'status': args.state, 'findings': 0, 'since': now()}
                data['reviews'].append(last)
            last['status'] = args.state
            if args.findings is not None:
                last['findings'] = max(0, args.findings)
            record(data, 'review', task=task, status=args.state,
                   findings=last['findings'] if args.state == 'done' and args.findings is not None else None)
        elif args.command == 'finish':
            data['status'] = args.status
            data['finished'] = now()
            data['current'] = None
            record(data, 'finish', status=args.status)
        write(path, data)
    if args.command == 'finish':
        folder = folder_of(args.run)
        days = (run_retention(data, 'keep_days_done', KEEP_DAYS_DONE) if args.keep_days is None
                else max(0, args.keep_days))
        when = (datetime.now() + timedelta(days=days)).strftime('%Y-%m-%d')
        if folder.is_dir():
            print(f'run folder {folder}; clean removes it after {when} ({days} days after the finish)')
        else:
            print(f'no run folder {folder}')


def show(args: argparse.Namespace) -> list[str]:
    """The run's timeline, oldest first, and a hint when a running run has not changed for IDLE_HOURS."""
    data = load(path_of(args.run))
    lines = [' · '.join(part for part in (data['run'], data['kind'], data.get('status', ''), data.get('project', ''),
                                          data.get('title', '')) if part)]
    events = data['events']
    if not events:
        lines.append('no events (the run was written before the timeline); the tasks as they are now:')
        events = [{'at': one.get('since') or '?', 'event': 'task', 'task': one['id'], 'status': one.get('status')}
                  for one in data['tasks']]
    for one in events:
        text = ' '.join(str(one[key]) for key in ('event', 'task', 'status') if one.get(key))
        if one.get('findings') is not None:
            text += f" ({one['findings']} findings)"
        if one.get('note'):
            text += f": {one['note']}"
        lines.append(f"{one.get('at') or '?'} {text}")
    updated = parse_time(data.get('updated'))
    if data.get('status') == 'running' and updated is not None and time.time() - updated > IDLE_HOURS * 3600:
        lines.append(f"no change since {data['updated']}: the run was probably interrupted; if so, mark it with "
                     f"run_progress.py finish --run {data['run']} --status stopped")
    return lines


def folder(args: argparse.Namespace) -> str:
    path = private_dirs(folder_of(args.run))
    return str(path)


def parse_time(value: object) -> float | None:
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return None


def last_change(paths: Iterable[Path]) -> float:
    """The newest modification time of the given files and of everything inside the given folders."""
    newest = 0.0
    for path in paths:
        with contextlib.suppress(OSError):
            newest = max(newest, path.lstat().st_mtime)
            if path.is_dir() and not path.is_symlink():
                for inner in path.rglob('*'):
                    with contextlib.suppress(OSError):
                        newest = max(newest, inner.lstat().st_mtime)
    return newest


@contextlib.contextmanager
def try_lock(run: str) -> Iterator[bool]:
    """The run's lock without waiting: yields False when another call holds it (the run is being written)."""
    with open(fleet_runs() / f'.{run}.lock', 'a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def run_retention(data: object, key: str, default: int) -> int:
    """Use the owning checkout's settings, retaining its starting policy if that checkout is removed."""
    if not isinstance(data, dict):
        return default
    root = data.get('project_root')
    if isinstance(root, str) and Path(root).is_absolute() and Path(root).is_dir():
        return parallel_setting(key, default, Path(root))
    retained = data.get('retention')
    value = retained.get(key) if isinstance(retained, dict) else None
    if type(value) is int and value >= 0:
        return value  # the run's worktree may have been removed since it started
    common = data.get('repo_common_dir')
    if isinstance(common, str) and Path(common).is_absolute() and Path(common).name == '.git' and Path(common).is_dir():
        return parallel_setting(key, default, Path(common).parent)
    return default


def expired(entry: Path, json_path: Path, now_ts: float, days: int | None, stale_days: int | None) -> tuple[object, str] | None:
    """The run's data (None when unreadable) and why sweep may remove it, or None when it must stay."""
    try:
        data = json.loads(json_path.read_text())
    except (OSError, ValueError):
        data = None
    if json_path.is_file() and not (isinstance(data, dict) and data.get('kind') in KINDS):
        return None  # a cross-check run or a file this script did not write: not ours to remove
    done_age = max(0, run_retention(data, 'keep_days_done', KEEP_DAYS_DONE) if days is None else days) * DAY
    stale_age = max(1, run_retention(data, 'keep_days_stale', KEEP_DAYS_STALE) if stale_days is None else stale_days) * DAY
    changed = last_change([entry, json_path])
    finished = parse_time(data.get('finished')) if data and data.get('status') in ('done', 'stopped') else None
    if finished is not None:
        if now_ts - max(finished, changed) < max(done_age, DAY):
            return None
        return data, f'finished {datetime.fromtimestamp(finished).strftime("%Y-%m-%d")}'
    if now_ts - changed < stale_age:
        return None
    return data, f'unfinished, idle since {datetime.fromtimestamp(changed).strftime("%Y-%m-%d")}'


def sweep(days: int | None = None, stale_days: int | None = None) -> list[str]:
    """Remove the folders of old runs (see the module docstring); returns one line per removed run."""
    runs = fleet_runs()
    if not runs.is_dir():
        return []
    now_ts = time.time()
    removed = []
    for entry in sorted(runs.iterdir()):
        if not entry.is_dir() or entry.is_symlink() or entry.name.startswith('.'):
            continue
        run = entry.name
        json_path = runs / f'{run}.json'
        if expired(entry, json_path, now_ts, days, stale_days) is None:
            continue
        with try_lock(run) as free:
            if not free:
                continue
            # Read again under the lock: the run may have been resumed since.
            found = expired(entry, json_path, now_ts, days, stale_days)
            if found is None:
                continue
            data, why = found
            if isinstance(data, dict):
                try:
                    archive_run(runs, data)
                except OSError as err:
                    removed.append(f'skipped {entry} (archive failed: {err})')
                    continue
            shutil.rmtree(entry)
            for leftover in (json_path, runs / f'.{run}.lock'):
                with contextlib.suppress(FileNotFoundError):
                    leftover.unlink()
        removed.append(f'removed {entry} ({why})')
    return removed


def save_artifact(args: argparse.Namespace) -> Path:
    """Copy a plan, queue or brief file into the durable run folder and return its destination path."""
    dest_dir = Path(folder(args))
    safe_name = Path(args.name).name
    if not safe_name or safe_name in ('.', '..'):
        raise ValueError(f'invalid artifact name: {args.name}')
    src = Path(args.source).resolve()
    dest = dest_dir / safe_name
    shutil.copy2(src, dest)
    return dest


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = top.add_subparsers(dest='command', required=True)
    one = sub.add_parser('start', help='start a run; prints its id')
    one.add_argument('--kind', required=True, choices=KINDS)
    one.add_argument('--project', default='')
    one.add_argument('--session', default='')
    one.add_argument('--title', default='')
    one.add_argument('--total', type=int, default=0)
    one.add_argument('--run', default='', help='the run id (default: PROJECT-KIND-YYYYMMDD-HHMMSS; a taken id gets -2, -3 …)')
    one = sub.add_parser('clean', help='remove the folders of old runs')
    one.add_argument('--days', type=int, help='finished runs older than this (default: keep_days_done)')
    one.add_argument('--stale-days', type=int,
                     help='unfinished runs idle longer than this (default: keep_days_stale; at least 1)')
    for name in ('line', 'task', 'review', 'current', 'finish', 'path', 'save', 'show'):
        one = sub.add_parser(name)
        one.add_argument('--run', required=True)
        if name == 'save':
            one.add_argument('--name', required=True, help='file name inside the run folder')
            one.add_argument('--from', dest='source', required=True, help='source file to copy into the durable folder')
        elif name == 'line':
            one.add_argument('name')
            one.add_argument('--title')
        elif name == 'task':
            one.add_argument('task')
            one.add_argument('--status', required=True, choices=STATUSES)
            one.add_argument('--line')
            one.add_argument('--title')
            one.add_argument('--note')
            one.add_argument('--for', dest='for_tasks', nargs='+',
                             help='original task IDs covered by a fixup task')
        elif name == 'review':
            one.add_argument('task')
            one.add_argument('state', choices=('running', 'done'))
            one.add_argument('--findings', type=int)
        elif name == 'current':
            one.add_argument('task')
            one.add_argument('--title')
        elif name == 'finish':
            one.add_argument('--status', default='done', choices=('done', 'stopped'))
            one.add_argument('--keep-days', type=int, help='default: keep_days_done')
    return top


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == 'start':
            print(start(args))
        elif args.command == 'path':
            print(folder(args))
        elif args.command == 'save':
            print(save_artifact(args))
        elif args.command == 'show':
            print('\n'.join(show(args)))
        elif args.command == 'clean':
            for line in sweep(args.days, args.stale_days):
                print(line)
        else:
            change(args)
    except (LookupError, OSError, OverflowError) as error:  # OverflowError: kept days past the last date
        print(f'run_progress: {error}', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
