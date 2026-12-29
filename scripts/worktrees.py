#!/usr/bin/env python3
"""Inspect and safely garbage-collect merged, clean sibling Git worktrees. Standard library only."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(['git', '-C', str(cwd), *args], capture_output=True, text=True)


def default_base(root: Path) -> str:
    ref = git(root, 'symbolic-ref', '--short', 'refs/remotes/origin/HEAD')
    if ref.returncode == 0 and ref.stdout.strip():
        return ref.stdout.strip()
    for candidate in ('origin/main', 'main', 'origin/master', 'master'):
        if git(root, 'rev-parse', '--verify', candidate).returncode == 0:
            return candidate
    return 'HEAD'


def has_root_owned(path: Path) -> bool:
    """True when running as non-root and the directory contains any uid-0 owned entry."""
    if not hasattr(os, 'getuid') or os.getuid() == 0 or not path.exists():
        return False
    try:
        if path.stat().st_uid == 0:
            return True
        for dirpath, dirnames, filenames in os.walk(path):
            for name in (*dirnames, *filenames):
                try:
                    if os.lstat(os.path.join(dirpath, name)).st_uid == 0:
                        return True
                except OSError:
                    continue
    except OSError:
        return False
    return False


def common_folder(root: Path) -> Path | None:
    done = git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    return Path(done.stdout.strip()) if done.returncode == 0 else None


def live_holders(root: Path, common: Path | None = None) -> dict[Path, dict] | None:
    """The folders that scripts/session_guard.py's records give to a live session, each with `idle` (it changed nothing
    there for sessions.idle_minutes of root's config) and `text` for a report; None when the records cannot be read
    (then nothing is removed). No records file: no holder. common: the common Git folder when the caller knows it, so
    that no Git runs under the records' lock."""
    try:
        import session_guard
        folder = common or common_folder(root)
        if folder is None:
            return None
        if not (folder / session_guard.STATE).exists():
            return {}
        text, data = session_guard.read_state(folder)
        if not text:
            return None
        limit, now, found = session_guard.settings(root)['idle_minutes'], time.time(), {}
        for path, holder in data['folders'].items():
            if session_guard.alive(holder):
                at = float(holder.get('at') or 0)
                found[Path(path).resolve()] = {
                    'idle': now - at > limit * 60 and not holder.get('removing'),   # a removal has no idle time
                    'text': f'{session_guard.named(holder)}, last change {session_guard.ago(at)}; '
                            f'free after {limit} min without a change'}
        return found
    except Exception:  # fail safe: unknown holders
        return None


class Kept(Exception):
    """Why a worktree is not removed now."""


def held_now(root: Path, item: dict, common: Path) -> str:
    """Why the session guard's records keep the worktree now, or '': the list is as old as the user's answer, and a
    holder that was idle then may have come back (its record is written before its edit)."""
    holders = live_holders(root, common)
    if holders is None:
        return 'the session records cannot be read'
    holder = holders.get(Path(item['path']))
    if holder and (item['kind'] == 'prunable' or not holder['idle']):   # as inspect_worktrees decides for a clean one
        return f"held by a live session ({holder['text']})"
    return ''


@contextlib.contextmanager
def removing(root: Path, item: dict) -> Iterator[None]:
    """Around the removal of one worktree; raises Kept when it must stay. Under the lock of the session guard's records
    the holders are read a last time and this process is written as the folder's holder, marked `removing`. A session
    that comes back is then either in the records before the read, or refused by session_guard.hold(). The removal
    itself runs without the lock: a large folder takes longer than a guard hook waits for it."""
    path = item['path']
    try:
        import session_guard
        common = common_folder(root)
        if common is None:
            raise Kept('the session records cannot be found')
        start = session_guard.started(os.getpid())
        if not start:   # the guard would take this holder for an ended one
            raise Kept('the start of this process cannot be read, so the session guard would not see the removal')
        mine = {'pid': os.getpid(), 'start': start, 'session': '', 'at': time.time(), 'branch': item['branch'],
                'removing': True}
        with session_guard.state(common) as data:
            if held := held_now(root, item, common):
                raise Kept(held)   # also leaves records that cannot be read as they are
            previous = data['folders'].get(path)
            data['folders'][path] = mine
    except BlockingIOError:
        raise Kept('the session records are locked by another process; try again') from None
    except (OSError, subprocess.SubprocessError) as error:
        raise Kept(f'the session records cannot be written ({error})') from error
    try:
        yield
    finally:
        with contextlib.suppress(OSError), session_guard.state(common) as data:   # else it ends with this process
            if data['folders'].get(path) == mine:
                del data['folders'][path]
                if previous and Path(path).is_dir():   # Git refused the removal
                    data['folders'][path] = previous


def parse_worktrees(root: Path) -> list[dict]:
    done = git(root, 'worktree', 'list', '--porcelain')
    return worktree_items(done.stdout) if done.returncode == 0 else []


def worktree_items(text: str) -> list[dict]:
    """The entries of `git worktree list --porcelain`, the main checkout first."""
    items: list[dict] = []
    current: dict[str, str | bool] = {}
    for line in text.splitlines():
        if not line.strip():
            if current:
                items.append(current)
                current = {}
            continue
        key, _, value = line.partition(' ')
        current[key] = value or True
    if current:
        items.append(current)
    return items


def inspect_worktrees(root: Path = ROOT) -> list[dict]:
    """Return status dicts for sibling registered worktrees (excluding main) and leftover sibling folders."""
    root = root.resolve()
    entries = parse_worktrees(root)
    if not entries:
        return []
    main_path = Path(entries[0]['worktree']).resolve()
    base = default_base(root)
    holders = live_holders(root)
    results = []
    registered = set()
    for entry in entries:
        wt = Path(entry['worktree']).resolve()
        registered.add(wt)
        if wt == main_path:
            continue
        branch = str(entry.get('branch', '')).removeprefix('refs/heads/') or '(detached)'
        prunable = bool(entry.get('prunable')) or not wt.exists()
        root_owned = False if prunable else has_root_owned(wt)
        gone = False
        if prunable:
            clean, merged, pushed = True, True, True
        else:
            st = git(wt, 'status', '--porcelain')
            clean = st.returncode == 0 and not st.stdout.strip()
            merged = git(wt, 'merge-base', '--is-ancestor', 'HEAD', base).returncode == 0
            up = git(wt, 'rev-list', '--count', '@{u}..HEAD')
            gone = '[gone]' in git(root, 'for-each-ref', '--format=%(upstream:track)', f'refs/heads/{branch}').stdout
            if up.returncode == 0:
                pushed = up.stdout.strip() == '0'
            else:
                pushed = merged
        owner = 'root' if root_owned else 'user'
        holder = None if holders is None else holders.get(wt)
        # As session_guard.hold() gives a folder to the next session: a live holder that changed nothing for
        # idle_minutes loses one without uncommitted changes. One Claude Code process is one holder across /clear, so
        # without this every worktree it ever edited stays held until it exits. A missing folder cannot show that it is
        # clean, so its holder keeps it.
        held: bool | str = ('unknown' if holders is None else
                            holder is not None and not (holder['idle'] and clean and not prunable))
        locked = 'locked' in entry  # `git worktree remove` refuses it; `git worktree lock` says keep it
        removable = (prunable or (clean and merged and pushed)) and not root_owned and not held and not locked
        results.append({
            'path': str(wt), 'kind': 'prunable' if prunable else 'worktree', 'branch': branch,
            'clean': clean, 'merged': merged, 'pushed': pushed, 'owner': owner,
            'root_owned': root_owned, 'removable': removable, 'gone': gone,
            'held': held, 'holder': holder['text'] if holder and held else '', 'locked': locked,
        })
    prefix = f'{main_path.name}-'
    if main_path.parent.is_dir():
        for child in sorted(main_path.parent.iterdir()):
            if not child.is_dir() or child.resolve() in registered or not child.name.startswith(prefix):
                continue
            if not (child / '.git').exists():
                continue
            root_owned = has_root_owned(child)
            results.append({
                'path': str(child.resolve()), 'kind': 'leftover', 'branch': '(unregistered)',
                'clean': False, 'merged': False, 'pushed': False,
                'owner': 'root' if root_owned else 'user', 'root_owned': root_owned, 'removable': False,
                'gone': False, 'held': False,
            })
    return results


def describe(item: dict) -> str:
    """One report line: path, branch and the status fields in parentheses; `upstream-gone`, `locked` and `held` (a live session
    holds it and changed it within sessions.idle_minutes, or left changes; `holders-unknown` when the records cannot
    be read) only when they apply."""
    flags = [
        item['kind'],
        'clean' if item['clean'] else 'dirty',
        'merged' if item['merged'] else 'unmerged',
        'pushed' if item['pushed'] else 'unpushed',
        f"owner={item['owner']}",
    ]
    if item.get('gone'):
        flags.append('upstream-gone')
    if item.get('locked'):
        flags.append('locked')
    held = item.get('held')
    if held == 'unknown':
        flags.append('holders-unknown')
    elif held:
        flags.append('held')
    return f"{item['path']}  [{item['branch']}]  ({', '.join(flags)})"


def list_id(eligible: list[dict]) -> str:
    """The ID of a removable list: what scripts/day.py computes over the dry run's lines (two spaces and the path)."""
    return hashlib.sha256('\n'.join(sorted(f"  {item['path']}" for item in eligible)).encode()).hexdigest()[:8]


def container_delete_hint(path: str) -> str:
    p = Path(path)
    return f"docker run --rm -v '{p.parent}:/work' alpine rm -rf '/work/{p.name}'"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--root', type=Path, default=ROOT, help='repository root (default: this repository)')
    parser.add_argument('--gc', action='store_true', help='remove merged, clean, pushed worktrees (dry-run without --yes)')
    parser.add_argument('--yes', action='store_true', help='actually remove eligible worktrees when used with --gc')
    parser.add_argument('--expect', metavar='ID', help='with --gc --yes: the ID of the dry run list the user said yes to; '
                        'nothing is removed when the list is not exactly that one')
    args = parser.parse_args(argv)
    root = args.root.resolve()
    items = inspect_worktrees(root)
    if not items:
        print('No sibling worktrees found.')
        return 0
    for item in items:
        print(describe(item))
        if item['root_owned']:
            print(f"  root-owned files; delete via container: {container_delete_hint(item['path'])}")
    if args.gc:
        eligible = [item for item in items if item['removable']]
        if not eligible:
            print('gc: no eligible merged, clean worktrees to remove.')
            return 0
        if not args.yes:
            print(f'gc dry-run: {len(eligible)} removable worktree(s); pass --yes to remove:')
            for item in eligible:
                print(f"  {item['path']}")
            return 0
        if args.expect is not None and args.expect != list_id(eligible):
            print(f'gc: the removable list changed since the one approved (ID {args.expect}, now {list_id(eligible)}); '
                  'nothing removed.', file=sys.stderr)
            return 2
        for item in eligible:
            # One registration at a time: `git worktree prune` would also drop the other missing worktrees, held or
            # not approved; `git worktree remove` on a missing path removes only its own registration.
            try:
                with removing(root, item):
                    res = git(root, 'worktree', 'remove', item['path'])
            except Kept as why:
                print(f"kept: {item['path']} ({why})")
                continue
            if res.returncode != 0:
                print(f"failed to remove {item['path']}: {res.stderr.strip()}", file=sys.stderr)
                return 1
            print(f"{'pruned' if item['kind'] == 'prunable' else 'removed'}: {item['path']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
