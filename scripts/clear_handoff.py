#!/usr/bin/env python3
"""Arm a saved handoff for one Claude Code /clear in the same process and worktree."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
from context_watch import missing_clear_hooks, transition  # noqa: E402
from new_session import in_flight  # noqa: E402
from redact import redact  # noqa: E402
from session_guard import claude_above, repository, started  # noqa: E402
from session_work import in_flight_work  # noqa: E402
from sessions import MEMORY, resume_text  # noqa: E402
from sync_backups import atomic_bytes  # noqa: E402

TTL = 1800
MAX_CONTEXT_CHARS = 8000


def location(cwd: Path) -> tuple[Path, Path, int]:
    found = repository(cwd)
    pid = claude_above()
    stamp = started(pid) if pid else None
    if not found or not pid or not stamp:
        raise ValueError('run in a Git worktree from the Claude Code process')
    root = found[0].resolve()
    directory = Path(tempfile.gettempdir()) / f'agent-pack-clear-{os.getuid()}'
    directory.mkdir(mode=0o700, exist_ok=True)
    mode = directory.lstat()
    if not stat.S_ISDIR(mode.st_mode) or mode.st_uid != os.getuid() or mode.st_mode & 0o077:
        raise ValueError('clear handoff state directory is not private')
    key = hashlib.sha256(f'{root}\0{pid}\0{stamp}'.encode()).hexdigest()
    return root, directory / f'{key}.json', pid


def handoff(root: Path, name: str) -> Path:
    folder = root / MEMORY / 'sessions'
    path = root / name
    if path.parent.resolve() != folder or folder.resolve() != folder or path.is_symlink() or not path.is_file():
        raise ValueError('select a regular handoff file in this worktree’s docs/agent-memory/sessions')
    return path.resolve()


def fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def active_work(pid: int, session: str) -> str | None:
    env = {name: os.environ[name] for name in ('CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_TMPDIR') if name in os.environ}
    env['CLAUDE_CODE_SESSION_ID'] = session
    running, uncertain = in_flight_work(env, [pid])
    # The scanner cannot enumerate macOS background shells. The handoff command also checks /tasks.
    return '; '.join(running) or (None if uncertain == 'processes cannot be listed here (no /proc)' else uncertain)


def arm(cwd: Path, name: str) -> str:
    root, marker, pid = location(cwd)
    if transition(root) != 'clear':
        raise ValueError('context.transition is not clear')
    session = os.environ.get('CLAUDE_CODE_SESSION_ID')
    if not session:
        raise ValueError('Claude Code session ID is unavailable')
    marker.unlink(missing_ok=True)
    if missing := missing_clear_hooks(root):
        raise ValueError('install the synchronous Claude Code clear hooks: ' + ', '.join(missing))
    path = handoff(root, name)
    if in_flight(path) is not None:
        raise ValueError('handoff has work in flight or an incomplete Work in flight section')
    text, detail = resume_text(root, str(path))
    if text is None:
        raise ValueError(detail)
    if reason := active_work(pid, session):
        raise ValueError('confirm work has stopped before /clear: ' + reason)
    data = {'session': session, 'path': str(path.relative_to(root)), 'digest': fingerprint(path),
            'armed_at': time.time(), 'cleared': False}
    atomic_bytes(marker, json.dumps(data).encode(), 0o600)
    return f'Handoff armed for /clear: {data["path"]}. Run /clear, then send Continue.'


def hook(event: object) -> dict:
    if not isinstance(event, dict):
        return {}
    kind = event.get('hook_event_name')
    if (kind, event.get('reason') if kind == 'SessionEnd' else event.get('source')) not in (
            ('SessionEnd', 'clear'), ('SessionStart', 'clear')):
        return {}
    session, cwd = event.get('session_id'), event.get('cwd')
    if not isinstance(session, str) or not session or not isinstance(cwd, str) or not cwd:
        return {}
    root, marker, pid = location(Path(cwd))
    if transition(root) != 'clear':
        return {}
    if kind == 'SessionEnd':
        if marker.is_file():
            data = json.loads(marker.read_text())
            if (data['session'] == session and not data['cleared']
                    and 0 <= time.time() - data['armed_at'] <= TTL and not active_work(pid, session)):
                atomic_bytes(marker, json.dumps({**data, 'cleared': True}).encode(), 0o600)
            else:
                marker.unlink(missing_ok=True)
        return {}
    # Claim the marker once, even if the same SessionStart event is delivered twice.
    with tempfile.TemporaryDirectory(dir=marker.parent) as claimed:
        path = Path(claimed) / 'handoff.json'
        try:
            marker.replace(path)
        except FileNotFoundError:
            return {}
        data = json.loads(path.read_text())
    if not data['cleared'] or data['session'] == session or not 0 <= time.time() - data['armed_at'] <= TTL:
        return {}
    path = handoff(root, data['path'])
    if fingerprint(path) != data['digest'] or in_flight(path) is not None:
        return {}
    text, _ = resume_text(root, str(path))
    if text is None:
        return {}
    relative = path.relative_to(root)
    context = f'Handoff saved by the preceding conversation in this worktree ({relative}). Resume only when the user asks to continue.\n\n'
    summary = redact(text)
    context += summary if len(context) + len(summary) <= MAX_CONTEXT_CHARS else f'Read the Resume section of {relative} on demand.'
    return {'systemMessage': f'Loaded handoff from {relative}',
            'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': context}}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--arm', metavar='HANDOFF')
    mode.add_argument('--hook', action='store_true')
    args = parser.parse_args()
    try:
        if args.hook:
            print(json.dumps(hook(json.load(sys.stdin))))
        else:
            print(arm(Path.cwd(), args.arm))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        if args.hook:
            print('{}')
        else:
            print(f'clear_handoff: {error}', file=sys.stderr)
            return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
