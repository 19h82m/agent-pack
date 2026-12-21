#!/usr/bin/env python3
"""`agent-pack cooldown`: make npm, pnpm and uv skip versions published in the last N days.

Writes only the user-level files, and only with --apply. A setting the user already has is kept, other lines
are never touched. Docs: npm `min-release-age` (days), pnpm `minimumReleaseAge` (minutes, global config.yaml),
uv `exclude-newer` (a duration such as "7 days").
"""
from __future__ import annotations

import argparse
import difflib
import os
import re
import sys
from pathlib import Path


def _xdg_config(home: Path) -> Path:
    return Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config')


def _pnpm_config(home: Path) -> Path:
    if os.environ.get('PNPM_CONFIG_HOME'):
        return Path(os.environ['PNPM_CONFIG_HOME']) / 'config.yaml'
    if sys.platform == 'darwin':
        return home / 'Library/Preferences/pnpm/config.yaml'
    return _xdg_config(home) / 'pnpm/config.yaml'


def _add_line(text: str, key_re: str, line: str, before_tables: bool = False) -> tuple[str, bool]:
    """Return (new text, True) when added, or (text, False) when the key is already set (comments do not count)."""
    lines = text.splitlines(keepends=True)
    if any(re.match(key_re, item) for item in lines):
        return text, False
    at = len(lines)
    if before_tables:  # a TOML key after a [table] header would belong to that table
        at = next((i for i, item in enumerate(lines) if item.lstrip().startswith('[')), at)
    if at == len(lines) and lines and not lines[-1].endswith('\n'):
        lines[-1] += '\n'
    lines.insert(at, line + '\n')
    if at < len(lines) - 1 and before_tables:
        lines.insert(at + 1, '\n')
    return ''.join(lines), True


def plan(home: Path, days: int) -> list[tuple[str, Path, str, str | None]]:
    """(manager, file, old text, new text or None when the user's own value stays)."""
    specs = [
        ('npm', home / '.npmrc', r'\s*min-release-age\s*=', f'min-release-age={days}', False),
        ('pnpm', _pnpm_config(home), r'minimumReleaseAge\s*:', f'minimumReleaseAge: {days * 1440}', False),
        ('uv', _xdg_config(home) / 'uv/uv.toml', r'\s*exclude-newer\s*=', f'exclude-newer = "{days} days"', True),
    ]
    out = []
    for name, path, key_re, line, tables in specs:
        old = path.read_text(encoding='utf-8') if path.is_file() else ''
        new, added = _add_line(old, key_re, line, tables)
        out.append((name, path, old, new if added else None))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='agent-pack cooldown', description=__doc__.split('\n\n')[0])
    parser.add_argument('--days', type=int, default=7, help='skip versions younger than this (default: 7)')
    parser.add_argument('--apply', action='store_true', help='write the files (default: only show the diff)')
    opts = parser.parse_args(argv)
    if opts.days < 1:
        parser.error('--days must be at least 1')
    home = Path(os.environ.get('HOME') or Path.home())
    changes = 0
    for name, path, old, new in plan(home, opts.days):
        if new is None:
            print(f'{name}: kept your own setting in {path}')
            continue
        changes += 1
        sys.stdout.writelines(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                                   f'{path} (current)', f'{path} (new)'))
        if opts.apply:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(new, encoding='utf-8')
            print(f'{name}: wrote {path}')
    if changes and not opts.apply:
        print('Nothing written; run again with --apply to write these files.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
