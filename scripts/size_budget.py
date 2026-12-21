#!/usr/bin/env python3
"""Optional code-size budget: lines added minus removed between the merge base and HEAD, without tests, docs, lockfiles,
generated files and binaries. Above --max-lines it exits 1, unless a commit in the range carries the trailer
`Size-Budget: <reason>` (exit 0, the reason is printed). Off by default: a project turns it on with a check in
config/ci-checks.json, for example {"name": "size-budget", "command": "python3 -B scripts/size_budget.py --max-lines 400"}.

Usage: size_budget.py --max-lines N [--base BRANCH] [--exclude GLOB ...]"""
from __future__ import annotations

import argparse
import fnmatch
import subprocess
import sys
from pathlib import Path

from preflight import resolved_pr_base
from sync_agents import CONFIGS, LOCK, MANAGED

ROOT = Path(__file__).resolve().parent.parent
# fnmatch globs: `*` also crosses `/`, so `tests/*` is a whole tree and `*.md` is every Markdown file.
DEFAULT_EXCLUDES = (
    'test_*.py', '*/test_*.py', '*_test.*', 'tests/*', '*/tests/*', '*/__tests__/*', '*.spec.*', '*.test.*',
    'docs/*', '*.md',
    '*.lock', '*/package-lock.json', 'package-lock.json', 'pnpm-lock.yaml', '*/pnpm-lock.yaml', 'yarn.lock',
    'poetry.lock', 'Cargo.lock', 'go.sum', LOCK,
    # Generated adapters: sync_agents.py's fixed files and MANAGED paths, plus their generated trees.
    *CONFIGS, '.codex/*', '.claude/agents/*', '.opencode/agents/*', '.agents/agents/*',
)


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(['git', *args], cwd=root, capture_output=True, text=True)


def find_base(root: Path, base: str | None) -> str | None:
    """The base branch: --base, else pr_base (preflight.resolved_pr_base), else the remote default branch, else main.
    origin/<name> is preferred over a local branch of that name."""
    name = base or resolved_pr_base(root)
    if not name:
        head = git(root, 'symbolic-ref', '--short', 'refs/remotes/origin/HEAD')
        name = head.stdout.strip().removeprefix('origin/') if head.returncode == 0 and head.stdout.strip() else 'main'
    for ref in (f'origin/{name}', name):
        if git(root, 'rev-parse', '--verify', '-q', f'{ref}^{{commit}}').returncode == 0:
            return ref
    return None


def excluded(path: str, extra: list[str]) -> bool:
    return bool(MANAGED.fullmatch(path)) or any(fnmatch.fnmatchcase(path, g) for g in (*DEFAULT_EXCLUDES, *extra))


def counted_lines(root: Path, merge_base: str, extra: list[str]) -> int:
    out = git(root, 'diff', '--numstat', '--no-renames', '-z', f'{merge_base}..HEAD').stdout
    total = 0
    for row in filter(None, out.split('\0')):
        added, removed, path = row.split('\t', 2)
        if added == '-' or excluded(path, extra):  # '-': a binary file
            continue
        total += int(added) - int(removed)
    return total


def reasons(root: Path, merge_base: str) -> list[str]:
    out = git(root, 'log', '--format=%(trailers:key=Size-Budget,valueonly)', f'{merge_base}..HEAD').stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Fail when a branch grows the counted source above a budget.')
    parser.add_argument('--max-lines', type=int, required=True, help='most lines added minus removed')
    parser.add_argument('--base', help='base branch (default: pr_base of config/ci-checks.json, else the remote default, else main)')
    parser.add_argument('--exclude', action='append', default=[], metavar='GLOB', help='more paths to leave out (repeatable)')
    parser.add_argument('--root', type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    root = args.root
    base = find_base(root, args.base)
    if base is None:
        print('size-budget: no base branch found; pass --base', file=sys.stderr)
        return 2
    merge_base = git(root, 'merge-base', base, 'HEAD').stdout.strip()
    if not merge_base:
        print(f'size-budget: no merge base of {base} and HEAD', file=sys.stderr)
        return 2
    total = counted_lines(root, merge_base, args.exclude)
    if total <= args.max_lines:
        print(f'size-budget: {total} counted lines, within the budget of {args.max_lines}')
        return 0
    why = reasons(root, merge_base)
    if why:
        print(f'size-budget: {total} counted lines, over the budget of {args.max_lines}; allowed: {"; ".join(why)}')
        return 0
    print(f'size-budget: {total} counted lines (added minus removed since {base}) exceed the budget of {args.max_lines}. '
          'Shrink the change, or add a "Size-Budget: <reason>" trailer to a commit of the branch.', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
