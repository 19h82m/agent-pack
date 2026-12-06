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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--root', type=Path, default=ROOT, help='project root (default: this repository)')
    parser.add_argument('--path', action='append', dest='paths', help='limit checks to those matching these changed paths')
    args = parser.parse_args(argv)
    try:
        return run_preflight(args.root.resolve(), changed=args.paths)
    except (ValueError, OSError) as error:
        print(f'preflight: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
