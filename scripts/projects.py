#!/usr/bin/env python3
"""Status table of the agent-pack projects in one or more folders: pack version, sync drift, memory notes
and always-on context, one line per project. Each project's own sync_agents.py --check and check_memory.py run in
it (with -B, so no project file is written; the sync check opens a lock file in the system temp directory), so an
older project is judged by its own pack version."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from bootstrap import pack_version
from doctor import context_tokens, release
from sync_agents import ROOT

MARKER = 'config/agent-pack.version'
COLUMNS = ('project', 'pack', 'sync', 'memory', 'context')


def is_project(path: Path) -> bool:
    return (path / MARKER).is_file() and (path / 'scripts/sync_agents.py').is_file()


def default_dirs(cwd: Path) -> list[Path]:
    """The current folder, or its parent when the current folder is itself a project (its siblings)."""
    return [cwd.parent if is_project(cwd) else cwd]


def find_projects(dirs: list[Path]) -> list[Path]:
    found = {child.resolve() for folder in dirs for child in folder.iterdir() if child.is_dir() and is_project(child)}
    return sorted(found, key=lambda path: (path.name, str(path)))


def run(root: Path, script: str, *args: str, timeout: int = 120) -> tuple[int | None, str]:
    """(exit code, stderr) of the project's own script; -B and PYTHONDONTWRITEBYTECODE keep __pycache__ out."""
    env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}
    try:
        result = subprocess.run([sys.executable, '-B', f'scripts/{script}', *args], cwd=root, env=env, text=True,
                                capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, str(error)
    return result.returncode, result.stderr


def row(root: Path, pack: str | None) -> dict[str, Any]:
    try:
        installed = json.loads((root / 'config/agent-pack.lock.json').read_text()).get('pack_version')
    except (OSError, ValueError):
        installed = None
    installed = installed or pack_version(root) or '?'
    wanted, have = release(pack), release(installed)
    newer = wanted and have and have < wanted
    code, _ = run(root, 'sync_agents.py', '--check')
    states: dict[int | None, str] = {0: 'ok', 1: 'DRIFT'}
    sync = states.get(code, 'ERROR')
    code, err = run(root, 'check_memory.py')
    lines = [line for line in err.splitlines() if line.strip()]
    warnings = sum(line.startswith('warning: ') for line in lines)
    errors = len(lines) - warnings if code else 0
    memory = (f'{errors} error' + ('s' if errors > 1 else '') if errors else 'ERROR' if code else
              f'{warnings} warn' if warnings else 'ok')
    claude, agents, size, limit = context_tokens(root)
    share = max(claude, agents) * 100 / size
    return {'project': root.name, 'path': str(root), 'pack': f'{installed} -> {pack}' if newer else installed,
            'sync': sync, 'memory': memory, 'context': f'{share:.1f} %' + (' WARN' if share > limit else ''),
            'problem': sync != 'ok' or bool(code)}


def collect(dirs: list[Path], pack: str | None = None) -> list[dict[str, Any]]:
    pack = pack or pack_version(ROOT)
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(lambda root: row(root, pack), find_projects(dirs)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dir', action='append', type=Path, metavar='DIR',
                        help='folder whose subfolders are projects (repeatable; default: the current folder, or its '
                             'parent inside a project)')
    parser.add_argument('--json', action='store_true', help='print {"version": 1, "projects": [rows]} for scripts')
    args = parser.parse_args(argv)
    dirs = [path.resolve() for path in args.dir] if args.dir else default_dirs(Path.cwd().resolve())
    missing = [str(path) for path in dirs if not path.is_dir()]
    if missing:
        print(f"projects: not a folder: {', '.join(missing)}", file=sys.stderr)
        return 2
    rows = collect(dirs)
    if args.json:
        print(json.dumps({'version': 1, 'projects': rows}, indent=2))
    elif not rows:
        print(f"no agent-pack projects in {', '.join(map(str, dirs))}")
    else:
        widths = [max(len(column), *(len(r[column]) for r in rows)) for column in COLUMNS]
        for values in [COLUMNS, *([r[c] for c in COLUMNS] for r in rows)]:
            print('  '.join(value.ljust(width) for value, width in zip(values, widths, strict=True)).rstrip())
    return int(any(r['problem'] for r in rows))


if __name__ == '__main__':
    raise SystemExit(main())
