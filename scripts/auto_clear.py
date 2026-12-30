#!/usr/bin/env python3
"""Claude Code Stop hook for context.transition auto_clear: clear the conversation and continue by itself in tmux.

Claude Code has no hook output that clears the context or submits a prompt (hooks reference, checked 2026-12-22), so
the pack types into the terminal. Once clear_handoff.py --arm has armed a fresh handoff marker, the Stop hook (end of
the turn) checks the guards and starts a detached sender. The sender types /clear, waits (with a deadline) until the
SessionStart clear hook of clear_handoff.py has claimed the marker, then types Continue. Each refused guard prints one
line (systemMessage; tmux display-message from the sender) and leaves the manual workflow: run /clear, then send Continue.

Residual risk: the sender has no exclusive ownership of the terminal. A key the user types after the last look at the
screen and before Enter (a fraction of a second) can still mix into the line. Nothing is erased (no C-u): when the
prompt differs from the typed text after the text and the foreground guard, or the guard refuses, no further key is
sent, the text stays in the prompt and a tmux message says so.

Guards: AGENT_PACK_AUTO_CLEAR is not 0; inside tmux (TMUX and TMUX_PANE); the pane runs this Claude Code process in the
foreground; the turn has ended and the prompt line is empty before anything is typed; the marker is fresh
(clear_handoff.TTL, 30 minutes, checked again with a 60 s margin before /clear) and not yet cleared; no message came
after the arming (the transcript, checked again right before Enter of /clear); no work in flight.
Other clients keep the manual workflow.

Usage:
  python3 scripts/auto_clear.py --hook     # Stop hook, stdin: the hook's JSON input; always prints one JSON object
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
from clear_handoff import TTL, active_work, loaded_path, location  # noqa: E402
from context_watch import auto_clear  # noqa: E402
from session_guard import repository  # noqa: E402
from session_work import ancestors, parent_map  # noqa: E402

CONTINUE = 'Continue'
MOVED_ON = ('the conversation went on after the handoff was armed; bring the handoff up to date and arm it again, '
            'a /clear now would drop the later messages')
IDLE_WAIT = 20.0    # seconds the sender waits for the turn to end and the prompt to be empty
CLAIM_WAIT = 60.0   # seconds the sender waits for the SessionStart clear hook to claim the marker
START_DELAY = 1.0   # seconds between the Stop hook and the first look at the pane
POLL = 0.3
KEY_GAP = 0.3       # seconds between looks at the pane while the typed text appears in the prompt
TTL_MARGIN = 60.0   # the marker must still be fresh this long after the checks, so it is fresh when /clear is submitted
TYPE_LOOKS = 6      # looks (KEY_GAP apart) before the typed text counts as missing from the prompt
ACK_GRACE = 5.0     # seconds the marker may be gone before the ack file must exist
LOCK_STALE = 300.0  # a sender lock older than this is left over from a killed sender
# The prompt glyph, at most one separator space (tmux keeps a no-break space), then the input: any other character,
# including | or │, is the user's. A boxed prompt (│ > │) is not recognised, so it is refused as not found.
PROMPT = re.compile(r'^\s*[>❯›][ \u00a0]?(.*)$')
RULE = '─'
BUSY = 'esc to interrupt'
SCREEN_LINES = 12   # the prompt and its footer are in the last lines of the pane

Sleep = Callable[[float], None]
Clock = Callable[[], float]


def tmux(*args: str) -> str:
    """Output of a tmux command; raises OSError (no tmux), subprocess.SubprocessError or ValueError (tmux failed)."""
    done = subprocess.run(['tmux', *args], capture_output=True, text=True, timeout=5)
    if done.returncode != 0:
        raise ValueError(f'tmux {args[0]} failed: {done.stderr.strip() or done.returncode}')
    return done.stdout


def command_name(pid: int) -> str:
    return subprocess.run(['ps', '-o', 'comm=', '-p', str(pid)], capture_output=True, text=True,
                          timeout=5).stdout.strip().rsplit('/', 1)[-1]


def environment_refusal(env: Mapping[str, str]) -> str | None:
    if env.get('AGENT_PACK_AUTO_CLEAR') == '0':
        return 'AGENT_PACK_AUTO_CLEAR=0'
    if not env.get('TMUX') or not env.get('TMUX_PANE'):
        return 'not inside tmux'
    return None


def marker_refusal(marker: Path, session: str, now: float) -> str | None:
    """Why the armed marker of this session cannot be used (None when it is fresh and not cleared yet)."""
    try:
        data = json.loads(marker.read_text())
        armed, cleared, owner = float(data['armed_at']), bool(data['cleared']), data['session']
    except (OSError, ValueError, KeyError, TypeError):
        return 'no armed handoff marker'
    if owner != session or cleared:
        return 'the handoff marker belongs to another conversation or is already used'
    if not 0 <= now - armed <= TTL:
        return f'the handoff marker is older than {TTL // 60} minutes'
    return None


def later_prompt(entry: Any, armed: float) -> bool:
    """Whether a transcript entry is a message that started a turn after the arming. Tool results belong to the turn
    itself, meta entries without an origin are texts of the client, and a task notification is the end of work the
    armed handoff waited for."""
    if not isinstance(entry, dict) or entry.get('type') != 'user' or entry.get('isSidechain'):
        return False
    message, origin = entry.get('message'), entry.get('origin')
    content = message.get('content') if isinstance(message, dict) else None
    if isinstance(content, list) and content and all(isinstance(part, dict) and part.get('type') == 'tool_result' for part in content):
        return False
    if (entry.get('isMeta') and not origin) or (isinstance(origin, dict) and origin.get('kind') == 'task-notification'):
        return False
    return datetime.fromisoformat(entry['timestamp']).timestamp() > armed


def conversation_refusal(transcript: Path, marker: Path) -> str | None:
    """Why /clear would drop something the armed handoff does not have (None when no message came after the arming)."""
    try:
        armed = float(json.loads(marker.read_text())['armed_at'])
    except (OSError, ValueError, KeyError, TypeError):
        return 'no armed handoff marker'
    try:
        with transcript.open('rb') as lines:
            for line in lines:
                if b'"user"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue  # a line still being written
                if later_prompt(entry, armed):
                    return MOVED_ON
    except (OSError, ValueError, KeyError, TypeError) as error:
        return f'the transcript cannot be read ({type(error).__name__})'
    return None


def advice(reason: str, fallback: str, transcript: Path, marker: Path) -> str:
    """The message for a refusal: what the user does by hand, except where that would drop later messages, whichever
    guard refused first."""
    if MOVED_ON not in reason and conversation_refusal(transcript, marker) == MOVED_ON:
        reason = f'{reason}; {MOVED_ON}'
    return f'auto_clear: {reason}' if MOVED_ON in reason else f'auto_clear: {reason}; {fallback}'


def screen_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()][-SCREEN_LINES:]


def prompt_text(text: str) -> str | None:
    """The input after the prompt glyph of a captured pane ('' when empty), None when no prompt line is on the screen
    or the current one cannot be told from an earlier one. A line under a rule wins over unruled ones. Of several ruled
    lines the indented ones are items of a slash menu below the prompt and are dropped; of the rest only a line with a
    rule below it too counts, and only when no ruled line follows it (a later one may be a multi-line input, which has
    no rule below its first line); anything else is None. With no ruled line the last one is used."""
    lines = screen_lines(text)
    found = [(index, match) for index, line in enumerate(lines) if (match := PROMPT.match(line))]
    ruled = [(index, match) for index, match in found if index and lines[index - 1].lstrip().startswith(RULE)]
    if len(ruled) > 1:
        ruled = [(index, match) for index, match in ruled if not lines[index][:1].isspace()]
        if len(ruled) > 1:
            closed = [(index, match) for index, match in ruled
                      if index + 1 < len(lines) and lines[index + 1].lstrip().startswith(RULE)]
            ruled = closed if closed == ruled[-1:] else []
        return ruled[0][1][1] if ruled else None
    chosen = ruled[0] if ruled else (found[-1] if found else None)
    return chosen[1][1] if chosen else None


def screen_refusal(text: str) -> str | None:
    """Why the captured pane is not at an empty, idle Claude Code prompt (None when it is)."""
    if any(BUSY in line.lower() for line in screen_lines(text)):
        return 'the turn is still running'
    typed = prompt_text(text)
    if typed is None:
        return 'the prompt line was not found'
    return 'the prompt line is not empty' if typed else None


def process_groups(pid: int) -> tuple[str, str]:
    """(process group, foreground process group of its terminal) of pid, as ps prints them."""
    fields = subprocess.run(['ps', '-o', 'pgid=,tpgid=', '-p', str(pid)], capture_output=True, text=True,
                            timeout=5).stdout.split()
    return (fields[0], fields[1]) if len(fields) == 2 else ('', '')


def pane_refusal(pane: str, pid: int, screen: bool = True) -> str | None:
    """Why the pane is not an idle, empty Claude Code prompt of process pid (screen=False: only who runs in it; the
    Stop hook fires before the screen settles, so the sender looks at the screen)."""
    try:
        pane_pid = int(tmux('display-message', '-p', '-t', pane, '#{pane_pid}').strip())
        foreground = tmux('display-message', '-p', '-t', pane, '#{pane_current_command}').strip()
        parents = parent_map()
        if parents is None:
            return 'the process list is unavailable here'
        if pane_pid not in ancestors(parents, pid):
            return 'this Claude Code process does not run in the pane'
        name = command_name(pid)
        if not name or foreground.rsplit('/', 1)[-1][:15] != name[:15]:  # ps cuts the name at 15 characters
            return f'the pane runs {foreground or "another program"}, not Claude Code, in the foreground'
        group, foreground_group = process_groups(pid)
        if not group or group != foreground_group:
            return 'Claude Code is not the foreground process group of its terminal'
        return screen_refusal(tmux('capture-pane', '-p', '-t', pane)) if screen else None
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return f'tmux is not usable ({error})'


def type_line(pane: str, text: str, sleep: Sleep = time.sleep, guard: Callable[[], str | None] = lambda: None) -> str | None:
    """Type text, run guard() once, then press Enter at once when the prompt shows text (trailing spaces ignored).
    Otherwise send no further key (nothing is erased: no C-u, no Enter), leave the text in the prompt and say why."""
    tmux('send-keys', '-t', pane, '-l', text)
    if reason := guard():  # the slow checks come first: nothing but the look at the screen sits between it and Enter
        return f'{reason}; the typed text was left in the prompt'
    shown: str | None = None
    for _ in range(TYPE_LOOKS):
        sleep(KEY_GAP)
        shown = prompt_text(tmux('capture-pane', '-p', '-t', pane))
        if shown is not None and shown.rstrip(' \u00a0') == text:
            tmux('send-keys', '-t', pane, 'Enter')
            return None
    return f'the prompt shows {shown!r} instead of {text!r}; the typed text was left in the prompt'


def tell(pane: str, message: str) -> None:
    """Show the message as it is: display-message expands #(command), #{format} and the % of strftime, and the message
    may quote text from the pane."""
    try:
        tmux('display-message', '-t', pane, message.replace('#', '##').replace('%', '%%'))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


def wait_for(check: Callable[[], str | None], limit: float, sleep: Sleep, clock: Clock) -> str | None:
    """None once check() has no refusal, else the last refusal when limit seconds have passed."""
    end = clock() + limit
    while True:
        reason = check()
        if reason is None or clock() >= end:
            return reason
        sleep(POLL)


def send(pane: str, pid: int, marker: Path, session: str, transcript: Path, sleep: Sleep = time.sleep,
         clock: Clock = time.monotonic, wall: Clock = time.time) -> int:
    """Type /clear, wait for the marker to be claimed, type Continue. Every wait ends at a deadline; a failure is
    shown in the pane and leaves the manual workflow."""
    fallback = 'run /clear, then send Continue yourself'

    def guard() -> str | None:  # the last look at who owns the terminal, right before Enter
        return pane_refusal(pane, pid, screen=False)

    def clear_guard() -> str | None:
        return conversation_refusal(transcript, marker) or guard()

    sleep(START_DELAY)
    reason = (wait_for(lambda: pane_refusal(pane, pid) or marker_refusal(marker, session, wall()), IDLE_WAIT, sleep, clock)
              or conversation_refusal(transcript, marker))
    if reason:
        tell(pane, advice(reason, fallback, transcript, marker))
        return 1
    try:
        # the detached sender is not below Claude Code, so the scan leaves out the ancestors of the Claude Code pid
        if busy := active_work(pid, session, own_pid=pid):
            tell(pane, advice(f'work in flight or unknown: {busy}', fallback, transcript, marker))
            return 1
        if reason := marker_refusal(marker, session, wall() + TTL_MARGIN):  # still fresh when /clear is submitted
            tell(pane, advice(reason, fallback, transcript, marker))
            return 1
        loaded = loaded_path(marker)
        loaded.unlink(missing_ok=True)
        if reason := type_line(pane, '/clear', sleep, clear_guard):
            tell(pane, advice(reason, fallback, transcript, marker))
            return 1
        fallback = 'send Continue yourself'  # another /clear would drop the handoff just loaded
        end, gone = clock() + CLAIM_WAIT, None
        while not loaded.exists():  # the SessionStart clear hook writes it after it has returned the handoff
            gone = (gone if gone is not None else clock()) if not marker.exists() else None
            if clock() >= end or (gone is not None and clock() - gone >= ACK_GRACE):
                tell(pane, 'auto_clear: /clear was typed but the handoff was not loaded '
                           f'({"the marker vanished" if gone is not None else f"no ack in {CLAIM_WAIT:.0f} s"}); '
                           'send Continue yourself')
                return 1
            sleep(POLL)
        sleep(START_DELAY)
        reason = wait_for(lambda: pane_refusal(pane, pid), IDLE_WAIT, sleep, clock)
        if reason:
            tell(pane, f'auto_clear: {reason}; send Continue yourself')
            return 1
        if reason := type_line(pane, CONTINUE, sleep, guard):
            tell(pane, f'auto_clear: {reason}; send Continue yourself')
            return 1
        loaded.unlink(missing_ok=True)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        tell(pane, advice(str(error), fallback, transcript, marker))
        return 1
    return 0


def acquire(marker: Path, now: float) -> Path | None:
    """The sender lock next to the marker, or None when a sender already runs (Stop fires again at every turn end)."""
    lock = marker.with_name(marker.name + '.sending')
    try:
        if now - lock.stat().st_mtime > LOCK_STALE:
            lock.unlink(missing_ok=True)
    except OSError:
        pass
    try:
        os.close(os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        return None
    return lock


def spawn(pane: str, pid: int, marker: Path, session: str, lock: Path, transcript: Path) -> None:
    subprocess.Popen([sys.executable, '-B', str(Path(__file__).resolve()), '--send', '--pane', pane, '--pid', str(pid),
                      '--marker', str(marker), '--session', session, '--lock', str(lock),
                      '--transcript', str(transcript)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)


def hook(event: object, env: Mapping[str, str] | None = None, now: float | None = None,
         start: Callable[[str, int, Path, str, Path, Path], None] = spawn) -> dict[str, Any]:
    """The Stop hook's output: {} when there is nothing to do, else a systemMessage with the outcome."""
    env = os.environ if env is None else env
    now = time.time() if now is None else now
    if not isinstance(event, dict) or event.get('hook_event_name') != 'Stop':
        return {}
    session, cwd = event.get('session_id'), event.get('cwd')
    if not isinstance(session, str) or not session or not isinstance(cwd, str) or not cwd:
        return {}
    found = repository(Path(cwd))
    if not found or not auto_clear(found[0].resolve()):
        return {}
    try:
        root, marker, pid = location(Path(cwd))
    except ValueError:
        return {}
    if not marker.is_file():
        return {}  # nothing armed: the normal case at almost every turn end
    transcript = Path(str(event.get('transcript_path') or ''))
    reason = (environment_refusal(env) or marker_refusal(marker, session, now)
              or conversation_refusal(transcript, marker)
              or (f'work in flight: {busy}' if (busy := active_work(pid, session)) else None)
              or pane_refusal(env['TMUX_PANE'], pid, screen=False))
    if reason:
        return {'systemMessage': advice(reason, 'run /clear, then send Continue', transcript, marker)}
    lock = acquire(marker, now)
    if lock is None:
        return {}
    start(env['TMUX_PANE'], pid, marker, session, lock, transcript)
    return {'systemMessage': f'auto_clear: clearing this conversation in tmux pane {env["TMUX_PANE"]} '
                             'and sending Continue'}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--hook', action='store_true')
    mode.add_argument('--send', action='store_true', help='internal: the detached sender')
    for name in ('pane', 'pid', 'marker', 'session', 'lock', 'transcript'):
        parser.add_argument(f'--{name}')
    args = parser.parse_args()
    if args.hook:
        try:
            output = hook(json.load(sys.stdin))
        except Exception:  # a hook must never block the agent
            output = {}
        print(json.dumps(output))
        return 0
    if not all((args.pane, args.pid, args.marker, args.session, args.lock, args.transcript)):
        parser.error('--send requires --pane, --pid, --marker, --session, --lock and --transcript')
    try:
        return send(args.pane, int(args.pid), Path(args.marker), args.session, Path(args.transcript))
    finally:
        Path(args.lock).unlink(missing_ok=True)


if __name__ == '__main__':
    raise SystemExit(main())
