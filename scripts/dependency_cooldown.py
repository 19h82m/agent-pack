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
import stat
import sys
import tomllib
from pathlib import Path

from redact import redact
from sync_backups import atomic_bytes


def _xdg_config(home: Path) -> Path:
    return Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config')


def _pnpm_config(home: Path) -> Path:
    """pnpm's order: PNPM_CONFIG_HOME, then XDG_CONFIG_HOME/pnpm, then the platform default.

    The defaults (macOS ~/Library/Preferences/pnpm, elsewhere ~/.config/pnpm) are from pnpm's documented
    config locations as remembered; pnpm.io/configuring was not fetched.
    """
    if os.environ.get('PNPM_CONFIG_HOME'):
        return Path(os.environ['PNPM_CONFIG_HOME']) / 'config.yaml'
    if os.environ.get('XDG_CONFIG_HOME'):
        return Path(os.environ['XDG_CONFIG_HOME']) / 'pnpm/config.yaml'
    if sys.platform == 'darwin':
        return home / 'Library/Preferences/pnpm/config.yaml'
    return home / '.config/pnpm/config.yaml'


def _append(text: str, line: str) -> str:
    if text and not text.endswith('\n'):
        text += '\n'
    return text + line + '\n'


_NPM_KEY = re.compile(r"^\s*[\"']?min-release-age[\"']?\s*=", re.M)
_PNPM_KEY = re.compile(r"^[\"']?minimumReleaseAge[\"']?[ \t]*:", re.M)
_YAML_KEY = re.compile(r"^(?:[\w.\-]+|\"[^\"\\]*\"|'[^']*')[ \t]*:(?:\s|$)")


# Each editor returns (new text, None), (None, None) when the user's own key is set, or (None, reason) when the
# file's shape is not one it can edit safely.
def _npm(text: str, days: int) -> tuple[str | None, str | None]:
    if _NPM_KEY.search(text):
        return None, None
    return _append(text, f'min-release-age={days}'), None


def _pnpm(text: str, days: int) -> tuple[str | None, str | None]:
    if _PNPM_KEY.search(text):
        return None, None
    seen_key = False
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        if line[0] in ' \t':
            if not seen_key:
                return None, 'the top level is indented'
        elif _YAML_KEY.match(line):
            seen_key = True
        elif not (line.rstrip() == '---' and not seen_key):
            return None, 'it is not a plain block mapping'
    return _append(text, f'minimumReleaseAge: {days * 1440}'), None


def _uv(text: str, days: int) -> tuple[str | None, str | None]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None, 'it is not valid TOML'
    if 'exclude-newer' in data:
        return None, None
    value = f'{days} days'
    line = f'exclude-newer = "{value}"'
    lines = text.splitlines(keepends=True)
    at = next((i for i, item in enumerate(lines) if item.lstrip().startswith('[')), len(lines))
    new = _append(text, line) if at == len(lines) else ''.join([*lines[:at], line + '\n\n', *lines[at:]])
    try:
        ok = tomllib.loads(new) == {**data, 'exclude-newer': value}
    except tomllib.TOMLDecodeError:
        ok = False
    return (new, None) if ok else (None, 'the key cannot be placed safely')


def plan(home: Path, days: int) -> list[tuple[str, Path, str, str | None, str | None]]:
    """(manager, file, old text, new text, reason): new is None when nothing is written; a reason means the
    file's shape is not safe to edit and the user adds the line by hand."""
    specs = [
        ('npm', home / '.npmrc', _npm),
        ('pnpm', _pnpm_config(home), _pnpm),
        ('uv', _xdg_config(home) / 'uv/uv.toml', _uv),
    ]
    out: list[tuple[str, Path, str, str | None, str | None]] = []
    for name, path, edit in specs:
        if path.exists() and not path.is_file():
            out.append((name, path, '', None, 'it is not a regular file'))
            continue
        raw = path.read_bytes() if path.is_file() else b''
        if b'\r\n' in raw and raw.count(b'\n') != raw.count(b'\r\n'):
            out.append((name, path, '', None, 'it mixes LF and CRLF line endings'))
            continue
        try:
            old = raw.decode('utf-8').replace('\r\n', '\n')
        except UnicodeDecodeError:
            out.append((name, path, '', None, 'it is not UTF-8'))
            continue
        new, reason = edit(old, days)
        out.append((name, path, old, new, reason))
    return out


def _shown(text: str) -> str:
    """The diff goes to a terminal or a log: mask registry credentials in its context lines."""
    return redact(re.sub(r'''(?i)(_auth\w*["']?\s*[=:]\s*)\S.*''', r'\1[REDACTED]', text))  # the rest of the line: escapes cannot leak


def _write(path: Path, new: str) -> None:
    target = path.resolve()  # write through a symlink to its target, not over the link
    exists = target.is_file()
    crlf = exists and b'\r\n' in target.read_bytes()
    mode = stat.S_IMODE(target.stat().st_mode) if exists else None
    atomic_bytes(target, (new.replace('\n', '\r\n') if crlf else new).encode('utf-8'), mode)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='agent-pack cooldown', description=__doc__.split('\n\n')[0],
                                     allow_abbrev=False)
    parser.add_argument('--days', type=int, default=7, help='skip versions younger than this (default: 7)')
    parser.add_argument('--apply', action='store_true', help='write the files (default: only show the diff)')
    opts = parser.parse_args(argv)
    if opts.days < 1:
        parser.error('--days must be at least 1')
    home = Path(os.environ.get('HOME') or Path.home())
    lines = {'npm': f'min-release-age={opts.days}', 'pnpm': f'minimumReleaseAge: {opts.days * 1440}',
             'uv': f'exclude-newer = "{opts.days} days"'}
    changes = 0
    for name, path, old, new, reason in plan(home, opts.days):
        if reason:
            print(f'{name}: left {path} untouched ({reason}); add this line by hand: {lines[name]}')
            continue
        if new is None:
            print(f'{name}: kept your own setting in {path}')
            continue
        changes += 1
        diff = difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                    f'{path} (current)', f'{path} (new)')
        sys.stdout.write(_shown(''.join(diff)))
        if opts.apply:
            _write(path, new)
            print(f'{name}: wrote {path}')
    if changes and not opts.apply:
        print('Nothing written; run again with --apply to write these files.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
