#!/usr/bin/env python3
"""Tidy a project's Git checkouts: fetch, show merged worktrees, merged local branches and whether the main branch can
be fast-forwarded, then do only what the user picks in a terminal. Remote branches are only listed. Standard library.

Nothing is removed without an answer typed in a terminal; without one the plan is only shown. Merged means reachable
from the remote default branch (origin/HEAD, else origin/main) through a merge. Kept: a branch or worktree whose tip
is on that branch's first-parent line (no commits of its own: new work), a locked worktree, a worktree that a process
has as its current folder (any agent, shell or editor; Linux /proc, else lsof), a worktree that a live session holds
(scripts/session_guard.py; free once it changed nothing there for sessions.idle_minutes), and the worktree tidy runs in.
A squash- or rebase-merged branch is not detected and stays. Each action re-checks its item just before it runs."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from worktrees import default_base, git, inspect_worktrees, live_holders, parse_worktrees


def out(cwd: Path, *args: str) -> str:
    done = git(cwd, *args)
    return done.stdout.strip() if done.returncode == 0 else ''


def is_merged(root: Path, ref: str, base: str) -> bool:
    return git(root, 'merge-base', '--is-ancestor', ref, base).returncode == 0


def holders(root: Path) -> dict[str, str]:
    """Branch name -> worktree path that has it checked out, or is rebasing it (then the worktree looks detached)."""
    held = {}
    for entry in parse_worktrees(root):
        path = str(Path(entry['worktree']).resolve())
        if entry.get('branch'):
            held[str(entry['branch']).removeprefix('refs/heads/')] = path
            continue
        for name in ('rebase-merge/head-name', 'rebase-apply/head-name'):
            head = Path(path) / out(Path(path), 'rev-parse', '--git-path', name)
            if head.is_file():
                held[head.read_text().strip().removeprefix('refs/heads/')] = path
    return held


def processes_in() -> tuple[list[tuple[str, str, str]], str]:
    """(pid, command, current folder) of every visible process, and a warning when they cannot be read."""
    found = []
    if Path('/proc/self/cwd').exists():
        for proc in Path('/proc').iterdir():
            if not proc.name.isdigit() or proc.name == str(os.getpid()):
                continue
            try:
                found.append((proc.name, (proc / 'comm').read_text().strip(), os.readlink(proc / 'cwd')))
            except OSError:
                continue  # gone, or another user's process
        return found, ''
    if shutil.which('lsof'):
        done = subprocess.run(['lsof', '-n', '-d', 'cwd', '-Fpcn'], capture_output=True, text=True)
        pid = cmd = ''
        for line in done.stdout.splitlines():
            key, value = line[:1], line[1:]
            if key == 'p':
                pid = value
            elif key == 'c':
                cmd = value
            elif key == 'n' and pid != str(os.getpid()):
                found.append((pid, cmd, value))
        return found, ''
    return [], 'cannot see which processes use a worktree (no /proc, no lsof): check that no agent works there'


def user_of(path: str, procs: list[tuple[str, str, str]]) -> str:
    for pid, cmd, cwd in procs:
        if cwd == path or cwd.startswith(path + os.sep):
            return f'{cmd} (pid {pid})'
    return ''


def admin_dir(root: Path, path: str) -> Path | None:
    """The .git/worktrees/<id> folder of one worktree, so a missing worktree is pruned alone, not with all others."""
    common = Path(out(root, 'rev-parse', '--path-format=absolute', '--git-common-dir')) / 'worktrees'
    for gitdir in common.glob('*/gitdir') if common.is_dir() else ():
        target = gitdir.parent / gitdir.read_text().strip()  # absolute, or relative with worktree.useRelativePaths
        if target.resolve().parent == Path(path):
            return gitdir.parent
    return None


def ignored(path: str) -> list[str]:
    lines = out(Path(path), 'status', '--porcelain', '--ignored').splitlines()
    return [line[3:] for line in lines if line.startswith('!! ')]


def rebasing(path: str, branch: str) -> bool:
    """True when the worktree holds the branch only as a rebase in progress (its HEAD is detached)."""
    return out(Path(path), 'symbolic-ref', '-q', 'HEAD') != f'refs/heads/{branch}'


def main_state(root: Path, base: str, base_sha: str) -> dict:
    local = base.split('/', 1)[1]
    sha = out(root, 'rev-parse', '--verify', '--quiet', f'refs/heads/{local}')
    state = {'branch': local, 'sha': sha, 'behind': 0, 'action': None, 'reason': ''}
    if not sha:
        state['reason'] = f'no local branch {local}'
        return state
    state['behind'] = int(out(root, 'rev-list', '--count', f'{sha}..{base_sha}') or 0)
    ahead = int(out(root, 'rev-list', '--count', f'{base_sha}..{sha}') or 0)
    path = holders(root).get(local)
    if ahead:
        state['reason'] = f'{local} has {ahead} commit(s) not in {base}'
    elif not state['behind']:
        state['reason'] = 'up to date'
    elif path and rebasing(path, local):
        state['reason'] = f'being rebased in {path}'
    elif path and out(Path(path), 'status', '--porcelain', '--untracked-files=no'):
        state['reason'] = f'uncommitted changes in {path}'
    else:
        state['action'] = 'ff'
    return state


def make_plan(start: Path, fetch: bool = True) -> dict:
    here = Path(out(start, 'rev-parse', '--show-toplevel') or start).resolve()
    entries = parse_worktrees(here)
    root = Path(entries[0]['worktree']).resolve() if entries else here  # always the main checkout
    plan: dict[str, Any] = {'root': root, 'here': str(here), 'base': '', 'error': '', 'warnings': [], 'worktrees': [],
                            'kept': [], 'branches': [], 'main': None, 'remote': []}
    if fetch and 'origin' in out(root, 'remote').split():
        done = git(root, 'fetch', '--prune', '--quiet', 'origin')
        if done.returncode:
            plan['warnings'].append(f'fetch failed, using the last fetched state: {done.stderr.strip()}')
    base = default_base(root)
    if not base.startswith('origin/'):
        plan['error'] = (f'no origin default branch (origin/HEAD or origin/main; found {base!r}), so "merged" cannot '
                         'be judged against the remote: nothing to tidy')
        return plan
    base_sha = out(root, 'rev-parse', base)
    plan['base'], plan['base_sha'] = base, base_sha
    line = set(out(root, 'rev-list', '--first-parent', base_sha).split())  # tips here have no commits of their own

    def merged_refs(prefix: str) -> list[tuple[str, str]]:
        refs = out(root, 'for-each-ref', '--format=%(objectname) %(refname:lstrip=2)', prefix).splitlines()
        return [(name, sha) for sha, name in (r.split(' ', 1) for r in refs)
                if sha not in line and is_merged(root, sha, base_sha)]

    held = holders(root)
    plan['branches'] = [{'name': name, 'sha': sha, 'worktree': held.get(name)}
                        for name, sha in merged_refs('refs/heads') if name != base.split('/', 1)[1]]
    plan['remote'] = [name for name, _ in merged_refs('refs/remotes/origin') if name not in ('origin/HEAD', base)]
    by_path = {str(Path(e['worktree']).resolve()): e for e in entries}
    procs, warning = processes_in()
    if warning:
        plan['warnings'].append(warning)
    for w in inspect_worktrees(root):
        # Nothing but the session guard's record keeps it: reported as kept, or the plan shows no worktree and no reason.
        only_held = bool(w.get('held')) and w['clean'] and w['merged'] and w['pushed'] and not w['root_owned']
        if not w['removable'] and not w.get('locked') and not only_held:  # a locked one is reported as kept
            continue
        entry = by_path.get(w['path'], {})
        head = str(entry.get('HEAD', ''))
        user = '' if w['kind'] == 'prunable' else user_of(w['path'], procs)
        reason = ('locked' if entry.get('locked') else
                  'you are in it' if w['path'] == plan['here'] else
                  f'in use by {user}' if user else
                  'no commits of its own' if w['kind'] != 'prunable' and head in line else
                  'folder missing, commits not merged' if w['kind'] == 'prunable' and not entry.get('branch')
                  and not is_merged(root, head, base_sha) else
                  # last: its `free after N min` would promise a worktree that a reason above keeps anyway
                  'the session records cannot be read' if only_held and w['held'] == 'unknown' else
                  f"held by a live session ({w['holder']})" if only_held else '')
        if reason:
            plan['kept'].append((w['path'], reason))
        else:
            plan['worktrees'].append({**w, 'head': head, 'ignored': [] if w['kind'] == 'prunable' else ignored(w['path'])})
    plan['main'] = main_state(root, base, base_sha)
    return plan


def show(plan: dict) -> None:
    for warning in plan['warnings']:
        print(f'WARN {warning}')
    if plan['error']:
        print(plan['error'])
        return
    print(f"Merged into {plan['base']}:")
    print('1. Worktrees to remove (clean, merged, pushed):' if plan['worktrees'] else '1. Worktrees to remove: none')
    for i, w in enumerate(plan['worktrees'], 1):
        note = f"; ignored files go with it: {', '.join(w['ignored'][:3])}{' …' if len(w['ignored']) > 3 else ''}" \
            if w['ignored'] else ''
        print(f"   {i}) {w['path']} [{w['branch']}]{' (folder missing)' if w['kind'] == 'prunable' else ''}{note}")
    for path, reason in plan['kept']:
        print(f'   kept: {path} ({reason})')
    print('2. Local branches to delete:' if plan['branches'] else '2. Local branches to delete: none')
    for i, b in enumerate(plan['branches'], 1):
        print(f"   {i}) {b['name']}" + (f"  (checked out in {b['worktree']})" if b['worktree'] else ''))
    m = plan['main']
    if m['action'] == 'ff':
        print(f"3. Fast-forward {m['branch']} by {m['behind']} commit(s) to {plan['base']}")
    else:
        print(f"3. Fast-forward {m['branch']}: no ({m['reason']})")
    if plan['remote']:
        print(f"Remote branches merged into {plan['base']} (listed only; delete them on the host or with "
              f"`git push origin --delete NAME`): {', '.join(plan['remote'])}")


def choose(ask: Callable[[str], str], prompt: str, count: int) -> list[int]:
    """Indexes the user picked: y = all, n or empty = none, or numbers such as `1 3`."""
    for _ in range(3):
        reply = ask(f'{prompt} [y = all, n = none, or numbers like 1 3]: ').strip().lower()
        if reply in ('y', 'yes', 'a', 'all'):
            return list(range(count))
        if reply in ('', 'n', 'no'):
            return []
        try:
            picked = sorted({int(part) - 1 for part in reply.replace(',', ' ').split()})
        except ValueError:
            picked = [-1]
        if all(0 <= i < count for i in picked):
            return picked
        print(f'  answer y, n or numbers from 1 to {count}')
    return []


def held_now(root: Path, w: dict) -> str:
    """Why the session guard's records keep the worktree now, or '': the plan is as old as the user's answer, and a holder
    that was idle then may have come back (its record is written before its edit)."""
    holders = live_holders(root)
    if holders is None:
        return 'the session records cannot be read'
    holder = holders.get(Path(w['path']))
    if holder and (w['kind'] == 'prunable' or not holder['idle']):   # as inspect_worktrees decides for a clean one
        return f"held by a live session ({holder['text']})"
    return ''


def remove_worktree(plan: dict, w: dict) -> str:
    """Re-check one worktree and remove it; returns '' or why it was kept or failed."""
    root = plan['root']
    if w['kind'] == 'prunable':
        if Path(w['path']).exists():
            return 'its folder is back'
        admin = admin_dir(root, w['path'])
        if admin is None:
            return 'no admin folder found'
        if (admin / 'locked').exists():
            return 'locked'
        if held := held_now(root, w):
            return held
        shutil.rmtree(admin)
        return ''
    path = Path(w['path'])
    if out(path, 'rev-parse', 'HEAD') != w['head']:
        return 'it has new commits'
    if out(path, 'status', '--porcelain'):
        return 'it has changes'
    new = sorted(set(ignored(w['path'])) - set(w['ignored']))
    if new:
        return f"new ignored files: {', '.join(new[:3])}"
    user = user_of(w['path'], processes_in()[0])
    if user:
        return f'in use by {user}'
    if held := held_now(root, w):
        return held
    done = git(root, 'worktree', 'remove', w['path'])
    return f'FAILED: {done.stderr.strip()}' if done.returncode else ''


def fast_forward(plan: dict) -> str:
    root, m, target = plan['root'], plan['main'], plan['base_sha']
    if out(root, 'rev-parse', '--verify', '--quiet', f"refs/heads/{m['branch']}") != m['sha']:
        return f"{m['branch']} moved since the plan"
    path = holders(root).get(m['branch'])
    if path:
        if rebasing(path, m['branch']):
            return f'being rebased in {path}'
        if out(Path(path), 'status', '--porcelain', '--untracked-files=no'):
            return f'uncommitted changes in {path}'
        done = git(Path(path), 'merge', '--ff-only', '--quiet', target)
    else:  # compare-and-swap: fails if the branch moved in between
        done = git(root, 'update-ref', f"refs/heads/{m['branch']}", target, m['sha'])
    return f'FAILED: {done.stderr.strip()}' if done.returncode else ''


def delete_branch(plan: dict, b: dict) -> str:
    root = plan['root']
    held = holders(root)  # a worktree removed above frees its branch
    if b['name'] in held:
        return f"checked out in {held[b['name']]}; remove that worktree first"
    if not is_merged(root, b['sha'], plan['base_sha']):
        return 'not merged'
    # Not `git branch -d`: without its upstream (pruned after a merge) it compares with HEAD, not origin/main.
    done = git(root, 'update-ref', '-d', f"refs/heads/{b['name']}", b['sha'])
    if done.returncode:
        return 'it moved since the plan' if 'expected' in done.stderr or 'but is' in done.stderr \
            else f'FAILED: {done.stderr.strip()}'
    git(root, 'config', '--remove-section', f"branch.{b['name']}")
    return ''


def apply(plan: dict, picks: dict) -> int:
    failed = 0
    steps = ([('worktree', plan['worktrees'][i]['path'], lambda w=plan['worktrees'][i]: remove_worktree(plan, w))
              for i in picks['worktrees']]
             + [('fast-forward', plan['main']['branch'], lambda: fast_forward(plan))] * bool(picks['main'])
             + [('branch', plan['branches'][i]['name'], lambda b=plan['branches'][i]: delete_branch(plan, b))
                for i in picks['branches']])
    for kind, name, step in steps:
        why = step()
        print(f'done: {kind} {name}' if not why else f'kept {kind} {name}: {why}')
        failed += why.startswith('FAILED')
    return 1 if failed else 0


def main(argv: list[str] | None = None, ask: Callable[[str], str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='agent-pack tidy', description=__doc__.splitlines()[0])
    parser.add_argument('--root', type=Path, default=Path.cwd(), help='project or worktree (default: the current folder)')
    parser.add_argument('--no-fetch', action='store_true', help='use the last fetched state of origin')
    args = parser.parse_args(argv)
    plan = make_plan(args.root, fetch=not args.no_fetch)
    show(plan)
    if plan['error']:
        return 1
    groups = {'worktrees': len(plan['worktrees']), 'branches': len(plan['branches']),
              'main': int(plan['main']['action'] == 'ff')}
    if not any(groups.values()):
        print('Nothing to tidy.')
        return 0
    if ask is None and sys.stdin.isatty():
        ask = input
    if ask is None:
        print('No terminal: nothing changed. Run `agent-pack tidy` in a terminal to choose what to do.')
        return 0
    picks: dict[str, list[int]] = {key: [] for key in groups}
    if groups['worktrees']:
        picks['worktrees'] = choose(ask, 'Remove worktrees?', groups['worktrees'])
    if groups['branches']:
        picks['branches'] = choose(ask, 'Delete local branches?', groups['branches'])
    if groups['main']:
        picks['main'] = [0] if ask(f"Fast-forward {plan['main']['branch']}? [y/N]: ").strip().lower() in ('y', 'yes') else []
    if not any(picks.values()):
        print('Nothing changed.')
        return 0
    return apply(plan, picks)


if __name__ == '__main__':
    raise SystemExit(main())
