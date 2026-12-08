#!/usr/bin/env python3
"""Changelog guard for this repository: a branch that changes pack code (scripts/, ci/, config/, .agents/, plugins/,
templates/, .github/workflows/, pyproject.toml) also changes docs/agent-pack-changelog.md, or one of its commits says
why not with a trailer line "Changelog: none (reason)". Compares BASE...HEAD; an unknown base is an error, not a pass.
Exit 1 with the changed code files. Not a pack file: bootstrap does not copy ci/ into projects. Standard library only."""
import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = 'docs/agent-pack-changelog.md'
CODE = ('scripts/', 'ci/', 'config/', '.agents/', 'plugins/', 'templates/', '.github/workflows/', 'pyproject.toml')
# "Changelog: none" needs a reason after it, so the waiver is a decision, not a habit.
WAIVER = re.compile(r'^Changelog: none\s*\S', re.M)


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True, text=True).stdout


def problems(root, base, head='HEAD'):
    files = git(root, 'diff', '--name-only', f'{base}...{head}').split()
    code = [f for f in files if f.startswith(CODE)]
    if not code or CHANGELOG in files or WAIVER.search(git(root, 'log', '--format=%B', f'{base}..{head}')):
        return []
    shown = ', '.join(code[:5]) + (f' and {len(code) - 5} more' if len(code) > 5 else '')
    return [f'{CHANGELOG} is unchanged although pack code changed ({shown}): add an entry, or a commit trailer '
            f'"Changelog: none (reason)"']


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--base', default='origin/main', help='the branch the change goes into (default origin/main)')
    args = parser.parse_args(argv)
    try:
        found = problems(ROOT, args.base)
    except subprocess.CalledProcessError as error:
        print(f'changelog check: cannot compare with {args.base}: {error.stderr.strip()}')
        return 1
    for problem in found:
        print(problem)
    print('changelog check: ' + ('failed' if found else 'ok'))
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
