#!/usr/bin/env python3
"""Claude Code hook: ring the terminal bell and play a sound when the agent waits for the user.

The pack's .claude/settings.json calls it on Stop (the turn is over), on Notification for a
permission prompt or an MCP elicitation, and on PreToolUse for AskUserQuestion and ExitPlanMode
(a question or a plan waits for an answer). It writes BEL to the terminal of the Claude Code
process that runs the hook; the terminal decides what BEL does. In Ghostty bell-features chooses:
title puts 🔔 in front of the tab title until the tab is focused again, attention asks the desktop
for the window's attention (COSMIC then switches to it). In the background it plays a freedesktop
sound with paplay or pw-play: complete.oga when the turn is over, message-new-instant.oga when an
answer is needed.

Only an interactive session is notified: when Claude Code's output is not a terminal (claude -p
started by scripts) nothing happens. Linux only (it reads /proc); elsewhere it does nothing.
AGENT_PACK_NOTIFY=0 turns it off; AGENT_PACK_NOTIFY_SOUND=0 keeps the bell without the sound.
The hook never blocks: it prints nothing and exits 0.

Usage:
  python3 scripts/notify.py --hook   # stdin: the hook's JSON input
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SOUNDS = Path('/usr/share/sounds/freedesktop/stereo')
SOUND = {'done': 'complete.oga', 'waiting': 'message-new-instant.oga'}
PLAYERS = ('paplay', 'pw-play')


def output(pid: int) -> str | None:
    """Where the process writes its standard output, such as /dev/pts/3 or pipe:[123]; None if unknown."""
    try:
        return os.readlink(f'/proc/{pid}/fd/1')
    except OSError:
        return None


def parent(pid: int) -> int | None:
    try:
        return int(Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def terminal(pid: int | None = None) -> str | None:
    """The terminal of the Claude Code process running this hook, or None when it has none.

    Claude Code captures the hook's output in a pipe; a shell between them shares that pipe. The
    first ancestor that writes elsewhere is Claude Code itself."""
    pid = os.getpid() if pid is None else pid
    ours = output(pid)
    if ours is None:
        return None
    for _ in range(8):
        pid = parent(pid)
        if not pid:
            return None
        theirs = output(pid)
        if theirs != ours:
            return theirs if theirs and theirs.startswith(('/dev/pts/', '/dev/tty')) else None
    return None


def ring(device: str) -> None:
    fd = os.open(device, os.O_WRONLY | os.O_NOCTTY)
    try:
        os.write(fd, b'\a')
    finally:
        os.close(fd)


def play(kind: str) -> None:
    sound = SOUNDS / SOUND[kind]
    player = next(filter(None, map(shutil.which, PLAYERS)), None)
    if player and sound.is_file():
        subprocess.Popen([player, str(sound)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)


def notify(event: dict[str, Any]) -> bool:
    """Ring and play for one hook event; False when there is no interactive terminal."""
    if os.environ.get('AGENT_PACK_NOTIFY') == '0':
        return False
    device = terminal()
    if device is None:
        return False
    ring(device)
    if os.environ.get('AGENT_PACK_NOTIFY_SOUND') != '0':
        play('done' if event.get('hook_event_name') == 'Stop' else 'waiting')
    return True


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv != ['--hook']:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        event = json.load(sys.stdin)
        notify(event if isinstance(event, dict) else {})
    except Exception:  # a notification must never stop the agent
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
