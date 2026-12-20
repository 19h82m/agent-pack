#!/usr/bin/env python3
"""Record adjudicated review evidence and report exact uncovered commits without contacting a reviewer or GitHub."""
from __future__ import annotations

import argparse
import fcntl
import json
import re
import subprocess
import sys
from pathlib import Path

import check_levels
import preflight
from check_memory import glob_regex
from sync_backups import atomic_bytes

KINDS = ('review', 'cross-check', 'fixup-exemption', 'level-zero')


def git(repo: Path, *args: str, ok: tuple[int, ...] = (0,)) -> str:
    result = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, timeout=60)
    if result.returncode not in ok:
        raise ValueError(f'git {" ".join(args)}: {result.stderr.strip() or "failed"}')
    return result.stdout


def commit(repo: Path, ref: str) -> str:
    return git(repo, 'rev-parse', '--verify', '--end-of-options', f'{ref}^{{commit}}').strip()


def ancestor(repo: Path, old: str, new: str) -> bool:
    return subprocess.run(['git', '-C', str(repo), 'merge-base', '--is-ancestor', old, new],
                          capture_output=True, timeout=60).returncode == 0


def scope(repo: Path, base_branch: str, head_ref: str) -> dict:
    base, head = commit(repo, f'origin/{base_branch}'), commit(repo, head_ref)
    merge_base = git(repo, 'merge-base', base, head).strip()
    commits = git(repo, 'rev-list', '--reverse', head, '--not', base).splitlines()
    return {'base_branch': base_branch, 'base': base, 'merge_base': merge_base, 'head': head, 'commits': commits}


def requirement(repo: Path, current: dict) -> str:
    """The base branch owns review_before_merge, using the preflight policy."""
    return preflight.review_range(repo, current['base'], current['head'])['policy']


def read_evidence(path: Path) -> list[dict]:
    if not path.exists():
        return []
    data = json.loads(path.read_text())
    if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
        raise ValueError('review evidence must be a list of objects')
    return data


def level_zero(row: dict, levels: dict) -> bool:
    configured = levels.get(str(row.get('level')), {})
    return row.get('kind') == 'level-zero' or configured.get('check') == 'none'


def coverage(repo: Path, current: dict, evidence: list[dict]) -> dict:
    """Count accepted records only when the reviewed head and merge base still apply, including mixed ranges."""
    needed = requirement(repo, current)
    levels = check_levels.load_levels(repo)['levels']
    required = set(current['commits'])
    covered: set[str] = set()
    rejected = []
    for index, row in enumerate(evidence):
        valid = (row.get('base_branch') == current['base_branch'] and row.get('accepted') is True
                 and row.get('kind') in KINDS
                 and not (needed == 'needed' and level_zero(row, levels))
                 and isinstance(row.get('reference'), str) and bool(row['reference'])
                 and isinstance(row.get('reviewers'), list) and bool(row['reviewers'])
                 and all(isinstance(name, str) and name.strip() for name in row['reviewers'])
                 and all(isinstance(row.get(key), str) and re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', row[key])
                         for key in ('head', 'base', 'merge_base'))
                 and isinstance(row.get('commits'), list) and all(isinstance(c, str) for c in row['commits'])
                 and ancestor(repo, row['head'], current['head'])
                 and ancestor(repo, row['merge_base'], current['merge_base']))
        if not valid:
            rejected.append(index)
            continue
        try:
            own = set(git(repo, 'rev-list', row['head'], '--not', row['base']).splitlines())
            recorded_base = git(repo, 'merge-base', row['head'], row['base']).strip()
        except ValueError:
            rejected.append(index)
            continue
        if recorded_base != row['merge_base'] or not set(row['commits']) <= own:
            rejected.append(index)
            continue
        covered.update(required.intersection(row['commits']))
    return {**current, 'policy': needed, 'covered': [c for c in current['commits'] if c in covered],
            'uncovered': [c for c in current['commits'] if c not in covered] if needed == 'needed' else [],
            'rejected_records': rejected, 'ready': needed != 'needed' or required <= covered}


def record(repo: Path, path: Path, current: dict, kind: str, reference: str, reviewer: str | list[str],
           accepted: bool, start: str | None = None, selected: list[str] | None = None,
           level: int | None = None) -> dict:
    reviewers = [reviewer] if isinstance(reviewer, str) else reviewer
    if not reference.strip() or not reviewers or not all(isinstance(name, str) and name.strip() for name in reviewers):
        raise ValueError('reviewer and reference are required')
    reviewers = list(dict.fromkeys(reviewers))
    if kind not in KINDS or (start and selected):
        raise ValueError('invalid evidence kind or range')
    if level is not None:
        configured = check_levels.load_levels(repo)['levels'][str(level)]
        expected = configured['check']
        if kind in ('review', 'cross-check', 'level-zero') and expected != ('none' if kind == 'level-zero' else kind):
            raise ValueError('evidence kind does not match the configured check level')
        if accepted and kind == 'review' and len(reviewers) < len(configured['steps']):
            raise ValueError('accepted review evidence needs distinct reviewers for every configured step')
    if kind == 'level-zero':
        if level is None:
            raise ValueError('level-zero evidence requires the configured check level')
        if requirement(repo, current) == 'needed':
            raise ValueError('level-zero evidence cannot satisfy a required review')
    if start:
        first = commit(repo, start)
        if not ancestor(repo, first, current['head']):
            raise ValueError('reviewed range start is not an ancestor of head')
        checked = set(git(repo, 'rev-list', current['head'], '--not', first).splitlines())
    elif selected:
        checked = {commit(repo, ref) for ref in selected}
        if not checked <= set(current['commits']):
            raise ValueError('selected review commits must belong to the branch range')
    else:
        checked = set(current['commits'])
    row = {**current, 'commits': [c for c in current['commits'] if c in checked], 'kind': kind,
           'reference': reference, 'reviewers': reviewers, 'accepted': accepted, 'level': level}
    if not row['commits']:
        raise ValueError('no branch commits in the reviewed range')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        records = read_evidence(path)
        if kind == 'fixup-exemption':
            if not start:
                raise ValueError('a tested fixup exemption requires --from the earlier reviewed head')
            earlier = scope(repo, current['base_branch'], start)
            levels = check_levels.load_levels(repo)['levels']
            if not earlier['commits'] or set(earlier['commits']) != set(coverage(repo, earlier, [item for item in records if not level_zero(item, levels)])['covered']):
                raise ValueError('a fixup exemption needs an already covered earlier branch range')
        if row not in records:
            records.append(row)
            atomic_bytes(path, (json.dumps(records, indent=2) + '\n').encode(), 0o600)
    return row


def risk_patterns(repo: Path) -> dict:
    path, template = repo / 'config/parallel.json', repo / 'templates/parallel.json'
    defaults = json.loads(template.read_text()) if template.is_file() else {}
    config = json.loads(path.read_text()) if path.is_file() else {}
    if not isinstance(defaults, dict) or not isinstance(config, dict):
        raise ValueError('parallel configuration must be an object')
    default_risk, own_risk = defaults.get('risky', {}), config.get('risky', {})
    if not isinstance(default_risk, dict) or not isinstance(own_risk, dict):
        raise ValueError('risky configuration must be an object')
    return {**default_risk, **own_risk}


def risk_matches(risky: dict, changed: list[str], text: str) -> tuple[list[str], list[str]]:
    patterns, keywords = risky.get('paths', []), risky.get('keywords', [])
    if any(not isinstance(values, list) or not all(isinstance(value, str) and value for value in values)
           for values in (patterns, keywords)):
        raise ValueError('risky paths and keywords must be lists of strings')
    paths = [p for p in changed if any(glob_regex(pattern).fullmatch(p) for pattern in patterns)]
    words = [word for word in keywords if re.search(r'(?<!\w)' + re.escape(word) + r'(?!\w)', text, re.I)]
    return paths, words


def suggest(repo: Path, current: dict, text: str = '') -> dict:
    """A deterministic risk floor from changed paths and project-configured risky patterns, for human/AI judgment."""
    changed = [p for p in git(repo, 'diff', '--no-renames', '--name-only', '-z', current['merge_base'], current['head']).split('\0') if p]
    paths, words = risk_matches(risk_patterns(repo), changed, text)
    if paths or words:
        level, reasons = 3, ['configured risky paths or keywords match']
    elif changed and all(preflight.is_documentation(p) for p in changed):
        level, reasons = (1 if requirement(repo, current) == 'needed' else 0), ['documentation only']
    else:
        level, reasons = 2, ['ordinary code or a change needing semantic classification']
    return {'suggested_level': level, 'check': check_levels.load_levels(repo)['levels'][str(level)],
            'reasons': reasons, 'risky_paths': paths, 'risky_keywords': words, 'files': changed,
            'head': current['head'], 'merge_base': current['merge_base']}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('record', 'report', 'suggest'):
        one = sub.add_parser(name)
        one.add_argument('--repo', type=Path, default=Path('.'))
        one.add_argument('--base', required=True, help='target branch (local origin/<branch> must be fetched)')
        one.add_argument('--head', default='HEAD')
        if name != 'suggest':
            one.add_argument('--file', type=Path, required=True)
        else:
            one.add_argument('--text', default='')
        if name == 'record':
            one.add_argument('--kind', choices=KINDS, required=True)
            one.add_argument('--reference', required=True)
            one.add_argument('--reviewer', action='append', required=True, help='one name per accepted reviewer step')
            one.add_argument('--accepted', action='store_true', help='coordinator adjudicated required findings')
            one.add_argument('--from', dest='start')
            one.add_argument('--commit', action='append')
            one.add_argument('--level', type=int, choices=range(6))
    args = parser.parse_args(argv)
    try:
        current = scope(args.repo, args.base, args.head)
        if args.command == 'record':
            result = record(args.repo, args.file, current, args.kind, args.reference, args.reviewer,
                            args.accepted, args.start, args.commit, args.level)
        elif args.command == 'report':
            result = coverage(args.repo, current, read_evidence(args.file))
        else:
            result = suggest(args.repo, current, args.text)
        print(json.dumps(result, indent=2))
        return 1 if args.command == 'report' and not result['ready'] else 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'review_coverage: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
