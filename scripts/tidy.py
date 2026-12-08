#!/usr/bin/env python3
"""Tidy a project's Git checkouts: fetch, then show and, on the user's choice, remove merged worktrees, delete merged
local branches and fast-forward the main branch. Remote branches are only listed. Standard library only.

Without a terminal and without --yes it only shows the plan. Merged means reachable from the remote main branch
(origin/HEAD, else origin/main) through a merge: a branch or worktree whose tip is on the main branch's first-parent
line has no commits of its own and may be new work, so it stays, as does a locked worktree (Claude Code locks the
worktrees of its running sessions). A squash- or rebase-merged branch is not detected and stays."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from worktrees import default_base, git, inspect_worktrees, parse_worktrees


def out(cwd: Path, *args: str) -> str:
    done = git(cwd, *args)
    return done.stdout.strip() if done.returncode == 0 else ''


def is_merged(root: Path, ref: str, base: str) -> bool:
    return git(root, 'merge-base', '--is-ancestor', ref, base).returncode == 0


def holders(root: Path) -> dict[str, str]:
    """Branch name -> path of the worktree it is checked out in."""
    return {str(e['branch']).removeprefix('refs/heads/'): str(Path(e['worktree']).resolve())
            for e in parse_worktrees(root) if e.get('branch')}


def main_state(root: Path, base: str) -> dict:
    local = base.split('/', 1)[1] if '/' in base else base
    state = {'branch': local, 'path': None, 'behind': 0, 'action': None, 'reason': ''}
    if local == base or not out(root, 'rev-parse', '--verify', f'refs/heads/{local}'):
        state['reason'] = f'no local branch {local} tracking {base}'
        return state
    state['behind'] = int(out(root, 'rev-list', '--count', f'{local}..{base}') or 0)
    ahead = int(out(root, 'rev-list', '--count', f'{base}..{local}') or 0)
    state['path'] = holders(root).get(local)
    if ahead:
        state['reason'] = f'{local} has {ahead} commit(s) not in {base}'
    elif not state['behind']:
        state['reason'] = 'up to date'
    elif state['path'] and out(Path(state['path']), 'status', '--porcelain', '--untracked-files=no'):
        state['reason'] = f"uncommitted changes in {state['path']}"
    else:
        state['action'] = 'ff'
    return state


def make_plan(root: Path, fetch: bool = True) -> dict:
    root = Path(out(root, 'rev-parse', '--show-toplevel') or root).resolve()
    fetch_error = ''
    if fetch and out(root, 'remote'):
        done = git(root, 'fetch', '--prune', '--quiet', 'origin')
        fetch_error = done.stderr.strip() if done.returncode else ''
    base = default_base(root)
    local = base.split('/', 1)[-1]
    line = set(out(root, 'rev-list', '--first-parent', base).split())  # tips here have no commits of their own

    def merged_refs(prefix: str) -> list[str]:
        refs = out(root, 'for-each-ref', '--format=%(objectname) %(refname:short)', prefix).splitlines()
        return [name for sha, name in (r.split(' ', 1) for r in refs)
                if sha not in line and is_merged(root, sha, base)]

    held = holders(root)
    branches = [{'name': name, 'worktree': held.get(name)} for name in merged_refs('refs/heads') if name != local]
    remote = [name for name in merged_refs('refs/remotes/origin') if name not in (base, 'origin', 'origin/HEAD')]
    entries = {str(Path(e['worktree']).resolve()): e for e in parse_worktrees(root)}
    worktrees, kept = [], []
    for w in inspect_worktrees(root):
        entry = entries.get(w['path'], {})
        if not w['removable']:
            continue
        if entry.get('locked') or (w['kind'] != 'prunable' and entry.get('HEAD') in line):
            kept.append(w['path'])
        else:
            worktrees.append(w)
    return {'root': root, 'base': base, 'fetch_error': fetch_error, 'worktrees': worktrees, 'kept': kept,
            'branches': branches, 'main': main_state(root, base), 'remote': remote}


def show(plan: dict) -> None:
    if plan['fetch_error']:
        print(f"WARN fetch failed, the plan uses the last fetched state: {plan['fetch_error']}")
    print(f"Merged into {plan['base']}:")
    print('1. Worktrees to remove (clean, merged, pushed):' if plan['worktrees'] else '1. Worktrees to remove: none')
    for i, w in enumerate(plan['worktrees'], 1):
        print(f"   {i}) {w['path']} [{w['branch']}]")
    if plan['kept']:
        print(f"   kept (locked, or no commits of their own): {', '.join(plan['kept'])}")
    print('2. Local branches to delete (git branch -d):' if plan['branches'] else '2. Local branches to delete: none')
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


def choose(ask, prompt: str, count: int) -> list[int]:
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


def apply(plan: dict, picks: dict) -> int:
    root, failed = plan['root'], 0
    for i in picks['worktrees']:
        w = plan['worktrees'][i]
        done = git(root, 'worktree', 'prune') if w['kind'] == 'prunable' else git(root, 'worktree', 'remove', w['path'])
        print(f"removed worktree {w['path']}" if done.returncode == 0 else f"FAILED {w['path']}: {done.stderr.strip()}")
        failed += done.returncode != 0
    m = plan['main']
    if picks['main']:
        if m['path']:
            done = git(Path(m['path']), 'merge', '--ff-only', '--quiet', plan['base'])
        else:
            done = git(root, 'update-ref', f"refs/heads/{m['branch']}", plan['base'], m['branch'])
        print(f"fast-forwarded {m['branch']} to {plan['base']}" if done.returncode == 0
              else f"FAILED fast-forward of {m['branch']}: {done.stderr.strip()}")
        failed += done.returncode != 0
    held = holders(root)  # a worktree removed above frees its branch
    for i in picks['branches']:
        name = plan['branches'][i]['name']
        if name in held:
            print(f'kept {name}: checked out in {held[name]}; remove that worktree first')
            continue
        done = git(root, 'branch', '-d', name)
        print(f'deleted branch {name}' if done.returncode == 0 else f'FAILED {name}: {done.stderr.strip()}')
        failed += done.returncode != 0
    return 1 if failed else 0


def main(argv: list[str] | None = None, ask=None) -> int:
    parser = argparse.ArgumentParser(prog='agent-pack tidy', description=__doc__.splitlines()[0])
    parser.add_argument('--root', type=Path, default=Path.cwd(), help='project or worktree (default: the current folder)')
    parser.add_argument('--yes', action='store_true', help='apply everything shown, without asking')
    parser.add_argument('--dry-run', action='store_true', help='only show the plan')
    parser.add_argument('--no-fetch', action='store_true', help='use the last fetched state of origin')
    args = parser.parse_args(argv)
    plan = make_plan(args.root, fetch=not args.no_fetch)
    show(plan)
    groups = {'worktrees': len(plan['worktrees']), 'branches': len(plan['branches']),
              'main': int(plan['main']['action'] == 'ff')}
    if not any(groups.values()):
        print('Nothing to tidy.')
        return 0
    if args.dry_run:
        return 0
    if args.yes:
        picks = {key: list(range(n)) for key, n in groups.items()}
    else:
        if ask is None and sys.stdin.isatty():
            ask = input
        if ask is None:
            print('No terminal: nothing changed. Run it in a terminal to choose, or pass --yes.')
            return 0
        picks = {key: [] for key in groups}
        prompts = {'worktrees': 'Remove worktrees?', 'branches': 'Delete local branches?'}
        for key in ('worktrees', 'branches'):
            if groups[key]:
                picks[key] = choose(ask, prompts[key], groups[key])
        if groups['main']:
            reply = ask(f"Fast-forward {plan['main']['branch']}? [y/N]: ").strip().lower()
            picks['main'] = [0] if reply in ('y', 'yes') else []
    if not any(picks.values()):
        print('Nothing changed.')
        return 0
    return apply(plan, picks)


if __name__ == '__main__':
    raise SystemExit(main())
