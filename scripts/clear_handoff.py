#!/usr/bin/env python3
"""Load a saved handoff once after a main conversation changes."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
from check_memory import handoff_length, open_without_issue, tracker_enabled  # noqa: E402
from context_watch import auto_clear, missing_clear_hooks, transition  # noqa: E402
from new_session import in_flight  # noqa: E402
from redact import redact  # noqa: E402
from session_guard import claude_above, repository, started  # noqa: E402
from session_work import in_flight_work  # noqa: E402
from sessions import MEMORY, resume_text  # noqa: E402
from sync_backups import atomic_bytes  # noqa: E402

TTL = 1800
MAX_CONTEXT_CHARS = 8000
NEW_CONVERSATION = {'codex': '/clear', 'antigravity': '/clear', 'opencode': '/new'}
CONTINUATION = re.compile(r'(?i)continue ap-([a-f0-9]{12})')


def location(cwd: Path) -> tuple[Path, Path, int]:
    """(top folder of cwd's checkout, the marker of this Claude Code process, its pid). The marker is named by the
    repository, not the worktree: a handoff armed from the main checkout is found by the hooks of a session that
    works in a linked worktree, and the process with its start time already names one conversation."""
    found = repository(cwd)
    pid = claude_above()
    stamp = started(pid) if pid else None
    if not found or not pid or not stamp:
        raise ValueError('run in a Git worktree from the Claude Code process')
    root = found[0].resolve()
    key = hashlib.sha256(f'{found[1].resolve()}\0{pid}\0{stamp}'.encode()).hexdigest()
    return root, state_directory() / f'{key}.json', pid


def state_directory() -> Path:
    directory = Path(tempfile.gettempdir()) / f'agent-pack-clear-{os.getuid()}'
    directory.mkdir(mode=0o700, exist_ok=True)
    mode = directory.lstat()
    if not stat.S_ISDIR(mode.st_mode) or mode.st_uid != os.getuid() or mode.st_mode & 0o077:
        raise ValueError('clear handoff state directory is not private')
    return directory

def loaded_path(marker: Path) -> Path:
    """The ack the SessionStart clear hook writes after it has returned the handoff context (auto_clear waits for it)."""
    return marker.with_name(marker.name + '.loaded')


def stop_hook_installed(root: Path) -> bool:
    """Whether .claude/settings.json has a synchronous Stop command that runs scripts/auto_clear.py --hook."""
    try:
        groups = json.loads((root / '.claude/settings.json').read_text(encoding='utf-8')).get('hooks', {}).get('Stop', [])
    except (OSError, ValueError, AttributeError):
        return False
    return any(isinstance(group, dict) and isinstance(group.get('hooks'), list)
               and any(isinstance(item, dict) and item.get('type') == 'command' and not item.get('async')
                       and isinstance(item.get('command'), str)
                       and 'scripts/auto_clear.py' in item['command'] and '--hook' in item['command']
                       for item in group['hooks'])
               for group in (groups if isinstance(groups, list) else []))


def handoff(root: Path, name: str) -> Path:
    folder = root / MEMORY / 'sessions'
    path = root / name
    if path.parent.resolve() != folder or folder.resolve() != folder or path.is_symlink() or not path.is_file():
        raise ValueError('select a regular handoff file in docs/agent-memory/sessions of this worktree or of the '
                         'main checkout')
    return path.resolve()


def main_checkout(root: Path) -> Path | None:
    """The main checkout of root's repository (root itself there), None for a bare repository or outside Git."""
    found = repository(root)
    if not found or found[1].name != '.git':
        return None
    main = found[1].resolve().parent
    above = repository(main)
    return main if above and above[0].resolve() == main and above[1].resolve() == found[1].resolve() else None


def held_handoff(root: Path, name: str) -> tuple[Path, Path]:
    """(the checkout that holds it, the handoff): this worktree's, else the main checkout's. A repository that
    ignores its handoffs has them only there, for the sessions of every worktree."""
    try:
        return root, handoff(root, name)
    except ValueError:
        main = main_checkout(root)
        if main is None or main == root:
            raise
        return main, handoff(main, name)


def holder_of(root: Path, stored: Any) -> Path:
    """The checkout a marker names as the handoff's: this one (also when it names none) or another checkout of the
    same repository. The marker is claimed before this is asked, and the next conversation of the process may start
    in another checkout than the one that armed it, so a sibling's handoff is loaded, not dropped."""
    if stored is None or stored == str(root):
        return root
    here, there = repository(root), repository(Path(stored)) if isinstance(stored, str) else None
    if here and there and there[0].resolve() == Path(stored) and there[1].resolve() == here[1].resolve():
        return Path(stored)
    raise ValueError('the marker names a folder that is no checkout of this repository')


def shown(holder: Path, root: Path, path: Path) -> Path:
    """The handoff as the next conversation can open it from root: relative there, the whole path elsewhere."""
    return path.relative_to(holder) if holder == root else path


def fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def active_work(pid: int, session: str, *, own_pid: int | None = None) -> str | None:
    env = {name: os.environ[name] for name in ('CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_TMPDIR') if name in os.environ}
    env['CLAUDE_CODE_SESSION_ID'] = session
    running, uncertain = in_flight_work(env, [pid], own_pid=own_pid)
    # The scanner cannot enumerate macOS background shells. The handoff command also checks /tasks.
    return '; '.join(running) or (None if uncertain == 'processes cannot be listed here (no /proc)' else uncertain)


def form_note(root: Path, path: Path) -> str:
    """Refuse a handoff over check_memory's length limit: the next conversation loads it whole. The returned note, a
    line for the arm message, names the Open items without an issue; they do not refuse it, since with `create: ask`
    the session cannot give one a number without the user's yes."""
    text = path.read_text(encoding='utf-8')
    lines, limit = handoff_length(text)
    if lines > limit:
        raise ValueError(f'handoff has {lines} lines; shorten it to about {limit} (ap-handoff step 6), then arm again')
    found = open_without_issue(text) if tracker_enabled(root) else []
    if not found:
        return ''
    return (f"\nNote: {len(found)} Open item{'s' if len(found) > 1 else ''} name{'' if len(found) > 1 else 's'} no issue "
            f"(line{'s' if len(found) > 1 else ''} {', '.join(map(str, found))}); {'they live' if len(found) > 1 else 'it lives'} only in this handoff.")


def arm(cwd: Path, name: str) -> str:
    root, marker, pid = location(cwd)
    if transition(root) != 'clear':
        raise ValueError('context.transition is not clear')
    session = os.environ.get('CLAUDE_CODE_SESSION_ID')
    if not session:
        raise ValueError('Claude Code session ID is unavailable')
    marker.unlink(missing_ok=True)
    loaded_path(marker).unlink(missing_ok=True)
    if missing := missing_clear_hooks(root):
        raise ValueError('install the synchronous Claude Code clear hooks: ' + ', '.join(missing))
    holder, path = held_handoff(root, name)
    if in_flight(path) is not None:
        raise ValueError('handoff has work in flight or an incomplete Work in flight section')
    text, detail = resume_text(holder, str(path))
    if text is None:
        raise ValueError(detail)
    note = form_note(root, path)
    if reason := active_work(pid, session):
        raise ValueError('confirm work has stopped before /clear: ' + reason)
    data = {'session': session, 'holder': str(holder), 'path': str(path.relative_to(holder)),
            'digest': fingerprint(path), 'armed_at': time.time(), 'cleared': False}
    atomic_bytes(marker, json.dumps(data).encode(), 0o600)
    if auto_clear(root) and stop_hook_installed(root):
        return (f'Handoff armed for /clear: {shown(holder, root, path)}. context.transition is auto_clear: end this '
                'turn and the Stop hook clears and continues in tmux; when it reports a refusal, run /clear, then send '
                'Continue.' + note)
    return f'Handoff armed for /clear: {shown(holder, root, path)}. Run /clear, then send Continue.' + note


def continuation_context(text: str, relative: Path) -> str:
    prefix = f'Handoff from the preceding conversation in this worktree ({relative}).\n\n'
    summary = redact(text)
    return prefix + (summary if len(prefix) + len(summary) <= MAX_CONTEXT_CHARS
                     else f'Read the Resume section of {relative} on demand.')


def arm_continuation(cwd: Path, name: str, client: str, session: str) -> str:
    found = repository(cwd)
    if not found or not session.strip():
        raise ValueError('run in the original worktree with its main conversation ID')
    root = found[0].resolve()
    if os.environ.get('AGENT_PACK_CONTEXT_WATCH') == '0' or transition(root) != 'clear':
        raise ValueError('the clear transition is disabled')
    holder, path = held_handoff(root, name)
    digest = fingerprint(path)
    if in_flight(path) is not None:
        raise ValueError('handoff has work in flight or an incomplete Work in flight section')
    text, detail = resume_text(holder, str(path))
    if text is None:
        raise ValueError(detail)
    note = form_note(root, path)
    if fingerprint(path) != digest:
        raise ValueError('the handoff changed while arming; retry')
    relative = shown(holder, root, path)
    directory = state_directory()
    now = time.time()
    for expired in directory.glob('continue-*.json'):
        try:
            if now - expired.stat().st_mtime > TTL:
                expired.unlink(missing_ok=True)
        except OSError:
            pass
    code = secrets.token_hex(6)
    data = {'root': str(root), 'holder': str(holder), 'session': session, 'client': client,
            'path': str(path.relative_to(holder)), 'digest': digest, 'armed_at': now,
            'context': continuation_context(text, relative)}
    atomic_bytes(directory / f'continue-{code}.json', json.dumps(data).encode(), 0o600)
    return f'Handoff armed for {relative}. Run {NEW_CONVERSATION[client]}, then send Continue AP-{code}.' + note


def claim_continuation(cwd: Any, client: str, session: Any, prompt: Any) -> str | None:
    match = CONTINUATION.fullmatch(prompt.strip()) if isinstance(prompt, str) else None
    if not match or not isinstance(cwd, str) or not cwd or not isinstance(session, str) or not session:
        return None
    if os.environ.get('AGENT_PACK_CONTEXT_WATCH') == '0':
        return None
    marker = state_directory() / f'continue-{match[1].lower()}.json'
    if not marker.is_file():
        return None
    found = repository(Path(cwd))
    if not found:
        return None
    root = found[0].resolve()
    if transition(root) != 'clear':
        return None
    try:
        data = json.loads(marker.read_text())
        if (data['root'] != str(root) or data['client'] != client or data['session'] == session
                or not 0 <= time.time() - data['armed_at'] <= TTL):
            return None
        path = handoff(holder_of(root, data.get('holder')), data['path'])
        if fingerprint(path) != data['digest']:
            return None
        marker.unlink()  # a concurrent claimant can read the marker but only one can remove it
        return data['context']
    except (OSError, ValueError, KeyError, TypeError):
        return None


def hook(event: object) -> dict:
    return hook_with_ack(event)[0]


def hook_with_ack(event: object) -> tuple[dict, Path | None]:
    """The hook's output and, for a SessionStart that loaded the handoff, the ack file to write once it is printed."""
    if not isinstance(event, dict):
        return {}, None
    kind = event.get('hook_event_name')
    if (kind, event.get('reason') if kind == 'SessionEnd' else event.get('source')) not in (
            ('SessionEnd', 'clear'), ('SessionStart', 'clear')):
        return {}, None
    session, cwd = event.get('session_id'), event.get('cwd')
    if not isinstance(session, str) or not session or not isinstance(cwd, str) or not cwd:
        return {}, None
    root, marker, pid = location(Path(cwd))
    if transition(root) != 'clear':
        return {}, None
    if kind == 'SessionEnd':
        if marker.is_file():
            data = json.loads(marker.read_text())
            if (data['session'] == session and not data['cleared']
                    and 0 <= time.time() - data['armed_at'] <= TTL and not active_work(pid, session)):
                atomic_bytes(marker, json.dumps({**data, 'cleared': True}).encode(), 0o600)
            else:
                marker.unlink(missing_ok=True)
        return {}, None
    # Claim the marker once, even if the same SessionStart event is delivered twice.
    with tempfile.TemporaryDirectory(dir=marker.parent) as claimed:
        path = Path(claimed) / 'handoff.json'
        try:
            marker.replace(path)
        except FileNotFoundError:
            return {}, None
        data = json.loads(path.read_text())
    if not data['cleared'] or data['session'] == session or not 0 <= time.time() - data['armed_at'] <= TTL:
        return {}, None
    holder = holder_of(root, data.get('holder'))
    path = handoff(holder, data['path'])
    if fingerprint(path) != data['digest'] or in_flight(path) is not None:
        return {}, None
    text, _ = resume_text(holder, str(path))
    if text is None:
        return {}, None
    relative = shown(holder, root, path)
    context = f'Handoff saved by the preceding conversation in this worktree ({relative}). Resume only when the user asks to continue.\n\n'
    summary = redact(text)
    context += summary if len(context) + len(summary) <= MAX_CONTEXT_CHARS else f'Read the Resume section of {relative} on demand.'
    return ({'systemMessage': f'Loaded handoff from {relative}',
             'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': context}}, loaded_path(marker))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--arm', metavar='HANDOFF')
    mode.add_argument('--hook', action='store_true')
    parser.add_argument('--client', choices=NEW_CONVERSATION)
    parser.add_argument('--session', help='main conversation ID shown by the context reminder')
    args = parser.parse_args()
    if args.client and (not args.arm or not args.session):
        parser.error('--client requires --arm and --session')
    if args.session and not args.client:
        parser.error('--session requires --client')
    try:
        if args.hook:
            output, loaded = hook_with_ack(json.load(sys.stdin))
            print(json.dumps(output), flush=True)
            if loaded:  # only after the context is printed: auto_clear types Continue once it sees this file
                try:
                    atomic_bytes(loaded, b'loaded', 0o600)
                except OSError:
                    pass  # no ack: auto_clear tells the user to send Continue
        else:
            print(arm_continuation(Path.cwd(), args.arm, args.client, args.session) if args.client
                  else arm(Path.cwd(), args.arm))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        if args.hook:
            print('{}')
        else:
            print(f'clear_handoff: {error}', file=sys.stderr)
            return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
