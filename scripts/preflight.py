#!/usr/bin/env python3
"""Run a project's declared CI checks (config/ci-checks.json) from the current worktree and report PASS/FAIL per check.
Standard library only."""
from __future__ import annotations
import argparse
import fnmatch
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_REL = 'config/ci-checks.json'
TEMPLATE_REL = 'templates/ci-checks.json'


def load_config(root: Path = ROOT) -> dict:
    """Load config/ci-checks.json with defaults from templates/ci-checks.json."""
    defaults = {'pr_base': None, 'workflow': None, 'checks': []}
    for rel in (TEMPLATE_REL, CONFIG_REL):
        path = root / rel
        if path.is_file():
            data = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(data, dict):
                raise ValueError(f'{rel}: must be a JSON object')
            defaults.update(data)
    if not isinstance(defaults.get('checks'), list):
        raise ValueError(f'{CONFIG_REL}: checks must be a list')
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


def run_check(root: Path, check: dict) -> tuple[bool, str]:
    """Run optional install commands then the check command in root."""
    for step_cmd in check.get('install') or []:
        done = subprocess.run(step_cmd, shell=True, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if done.returncode != 0:
            return False, f'install failed ({done.returncode}): {step_cmd}\n{done.stdout}'
    cmd = check.get('command', '')
    if not cmd:
        return False, 'missing command'
    done = subprocess.run(cmd, shell=True, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return done.returncode == 0, done.stdout


def run_preflight(root: Path = ROOT, changed: list[str] | None = None) -> int:
    cfg = load_config(root)
    checks = cfg.get('checks', [])
    if not checks:
        print('preflight: no checks declared in config/ci-checks.json')
        return 0
    failed = 0
    for item in checks:
        name = item.get('name') or item.get('command', '<unnamed>')
        if not matches_paths(item.get('paths'), changed):
            print(f'SKIP {name}')
            continue
        ok, output = run_check(root, item)
        if ok:
            print(f'PASS {name}')
        else:
            failed += 1
            tail = '\n'.join(output.rstrip().splitlines()[-20:])
            print(f'FAIL {name}\n{tail}')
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


def check_pr(root: Path = ROOT, pr: str | None = None) -> tuple[int, list[str]]:
    """Verify a PR's base branch against resolved_pr_base() and confirm every started check is green."""
    ref = [pr] if pr else []
    view = subprocess.run(['gh', 'pr', 'view', *ref, '--json', 'number,baseRefName,headRefName,url'],
                          cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if view.returncode != 0:
        return 1, [f'pr-guard: gh pr view failed: {view.stdout.strip()}']
    info = json.loads(view.stdout)
    number = info.get('number', '?')
    actual_base = info.get('baseRefName', '')
    expected_base = resolved_pr_base(root)
    lines = []
    problems = False
    if expected_base and actual_base != expected_base:
        problems = True
        lines.append(f'WRONG BASE: PR #{number} targets {actual_base!r}, expected {expected_base!r} — do not merge')
    checks = subprocess.run(['gh', 'pr', 'checks', *ref, '--json', 'name,bucket,state'],
                            cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if checks.returncode not in (0, 8):  # gh pr checks exits 8 while checks are pending
        problems = True
        lines.append(f'CHECKS ERROR: gh pr checks failed ({checks.returncode}): {checks.stdout.strip()} — do not merge')
    else:
        rows = json.loads(checks.stdout or '[]')
        not_green = [f"{r.get('name', '?')} ({r.get('bucket') or r.get('state') or 'unknown'})"
                     for r in rows if (r.get('bucket') or '').lower() not in ('pass', 'skipping')]
        if not_green:
            problems = True
            lines.append('CHECKS NOT GREEN: ' + ', '.join(not_green) + ' — do not merge')
    if not problems:
        lines.append(f'OK: PR #{number} base={actual_base} checks=green')
    return (1 if problems else 0), lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--root', type=Path, default=ROOT, help='project root (default: this repository)')
    parser.add_argument('--path', action='append', dest='paths', help='limit checks to those matching these changed paths')
    parser.add_argument('--pr-base', action='store_true', help='print the resolved PR base branch and exit')
    parser.add_argument('--check-pr', nargs='?', const='', metavar='PR',
                        help='check PR baseRefName and gh pr checks (current branch PR when omitted)')
    args = parser.parse_args(argv)
    try:
        root = args.root.resolve()
        if args.pr_base:
            base = resolved_pr_base(root)
            if base:
                print(base)
            return 0
        if args.check_pr is not None:
            code, lines = check_pr(root, args.check_pr or None)
            for line in lines:
                print(line)
            return code
        return run_preflight(root, changed=args.paths)
    except (ValueError, OSError) as error:
        print(f'preflight: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
