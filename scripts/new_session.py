#!/usr/bin/env python3
"""Start the next agent session from a handoff's Resume text, then close this one (opt-in).

invocation.new_session in config/agent-pack.json says who starts the next session: manual (the
default: the user, from the Resume text; this script stops with exit 2), propose (the agent asks in
one line and runs this script with --confirmed only after the user's yes) or auto (the agent runs it
once the task is finished). AGENT_PACK_NEW_SESSION holds the command that starts a session; this
script runs it in the current folder with the handoff's Resume text as its last argument, without a
shell, for example AGENT_PACK_NEW_SESSION="ap-launch --" for a launcher that passes the arguments
after `--` to `claude`. Unset, the script stops with exit 2 and nothing happens. --name fills the placeholder {name} in
that command (AGENT_PACK_NEW_SESSION="ap-launch -n {name} --"); without --name the argument that holds it, and an option
before it, are left out. A command without {name} starts the session unnamed and the output says so.

The command must exit 0 only once the new session has started (ap-launch exits 1 when claude
stops at once): exit 0 is the only signal this script trusts. It refuses a handoff whose "Work in
flight" is not "None.", and work that session_work.py still finds running (the client's background
agents and shells, known agent commands under this tmux session's panes): both would end with the old
session. With --keep-old nothing closes, so running work does not stop the start and the output names it; such a
handoff is still refused, since the new session could take that work for its own. After the command exits 0, and when
this session runs in tmux (TMUX and TMUX_PANE set), a detached process kills this tmux session after --close-after
seconds (default 90; by tmux session id, only while that session keeps its name and session_work.py --tmux still finds no running work),
so the agent can still report the new session; only
a Claude Code session is closed, since only its records cover subagents and background shells
(session_work.py); --keep-old leaves it running.

Usage:
  python3 -B scripts/new_session.py [--handoff FILE] [--confirmed] [--close-after SECONDS] [--keep-old] [--name NAME]
                                    [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from redact import redact  # noqa: E402 (after dont_write_bytecode)
from session_work import in_flight_work, tmux_panes  # noqa: E402
from sessions import MEMORY, resume_text  # noqa: E402

ENV = "AGENT_PACK_NEW_SESSION"
CLOSE_AFTER = 90
LAUNCH_TIMEOUT = 180
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")   # nothing that a launcher or tmux could read as more than a name


def session_name(text: str) -> str:
    """--name of the command line."""
    if not NAME.fullmatch(text):
        raise argparse.ArgumentTypeError("a name of letters, digits, '.', '_' and '-' that starts with a letter or digit")
    return text


def launch_command(name: str | None = None) -> tuple[list[str], str | None]:
    """(the command of AGENT_PACK_NEW_SESSION with its {name} filled or left out, why it starts without the name)."""
    command: list[str] = []
    filled = False
    for part in shlex.split(os.environ.get(ENV, "")):
        if "{name}" not in part:
            command.append(part)
        elif name:
            command.append(part.replace("{name}", name))
            filled = True
        elif not part.startswith("-") and command and re.match(r"--?[^-]", command[-1]):
            command.pop()   # the option whose value it was
    return command, None if filled or not name else f"without the name {name}: {ENV} has no {{name}}"


def launch(command: list[str], text: str, folder: Path) -> str | None:
    """Run the launcher in folder with text as its last argument; None once the session started, else what went wrong."""
    try:
        done = subprocess.run([*command, redact(text)], cwd=folder, capture_output=True, text=True, timeout=LAUNCH_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"{command[0]} failed: {error}"
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    return f"{command[0]} exited {done.returncode}" if done.returncode != 0 else None


def session_mode(root: Path) -> str:
    """invocation.new_session of root's config/agent-pack.json: manual (also when missing, unreadable or rejected by
    sync_agents.auto_commands), propose or auto."""
    from sync_agents import auto_commands  # the same check as the sync, which rejects such a config
    try:
        config = json.loads((root / "config/agent-pack.json").read_text(encoding="utf-8"))
        invocation = config.get("invocation", {})
        if not isinstance(invocation, dict):
            return "manual"
        auto_commands(config, {path.stem for path in (root / "config/commands").glob("*.md")})
    except (OSError, ValueError, AttributeError):
        return "manual"
    return invocation.get("new_session", "manual")


def in_flight(path: Path) -> str | None:
    """The handoff's Work in flight text when it is not None., else None."""
    match = re.search(r"^## Work in flight[ \t]*\n(.*?)(?=^## |\Z)", path.read_text(encoding="utf-8"), re.M | re.S)
    body = match.group(1).strip() if match else ""
    return None if body in ("None.", "None") else (body or "missing section")


def tmux_session() -> tuple[str, str] | None:
    """The id ($N, unique while the tmux server runs) and name of the tmux session this process runs in, or None."""
    pane = os.environ.get("TMUX_PANE")
    if not (os.environ.get("TMUX") and pane):
        return None
    try:
        done = subprocess.run(["tmux", "display-message", "-p", "-t", pane, "#{session_id} #S"], capture_output=True,
                              text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    ident, _, name = done.stdout.rstrip("\n").partition(" ")
    return (ident, name) if done.returncode == 0 and ident.startswith("$") else None


def schedule_close(ident: str, name: str, delay: int, check: list[str] | None = None) -> None:
    """Kill the tmux session with id `ident` ($N) after `delay` seconds from a process that outlives this one, only if
    that session still has `name` and `check` (default: session_work.py --tmux ident) still finds no running work:
    the id spares a session that took the old name meanwhile, the name a session that got the same id from a
    restarted tmux server, the check work started after the first check. A renamed old session stays open."""
    target = shlex.quote(ident)
    check = check or [sys.executable, "-B", str(Path(__file__).resolve().with_name("session_work.py")), "--tmux", ident]
    # the check first: the name is compared right before the kill, so a rename during the check still spares it
    script = (f"sleep {int(delay)}; {shlex.join(check)} && [ \"$(tmux display-message -p -t {target} '#S' 2>/dev/null)\""
              f" = {shlex.quote(name)} ] && tmux kill-session -t {target}")
    subprocess.Popen(["sh", "-c", script], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--handoff", help="handoff file name in docs/agent-memory/sessions/ or a path (default: newest)")
    parser.add_argument("--confirmed", action="store_true",
                        help="the user said yes to starting the next session (required when new_session is propose)")
    parser.add_argument("--close-after", type=int, default=CLOSE_AFTER, metavar="SECONDS",
                        help=f"seconds before this tmux session is closed (default {CLOSE_AFTER})")
    parser.add_argument("--keep-old", action="store_true", help="leave this session running")
    parser.add_argument("--name", type=session_name, help=f"name of the new session, for {{name}} in {ENV}")
    parser.add_argument("--dry-run", action="store_true", help="print the command and stop")
    args = parser.parse_args(argv)
    if args.close_after < 0:
        parser.error("--close-after must be 0 or more")
    root = Path.cwd()
    mode = session_mode(root)
    if mode == "manual":
        print("new_session: invocation.new_session is manual in config/agent-pack.json: the user starts the next "
              "session from the Resume text; nothing started", file=sys.stderr)
        return 2
    if mode == "propose" and not args.confirmed:
        print("new_session: invocation.new_session is propose: ask the user first and rerun with --confirmed after "
              "their yes; nothing started", file=sys.stderr)
        return 2
    command, unnamed = launch_command(args.name)
    if not command:
        print(f"new_session: {ENV} is not set; nothing started", file=sys.stderr)
        return 2
    folder = root / MEMORY / "sessions"
    if args.handoff:
        path = Path(args.handoff) if Path(args.handoff).is_file() else folder / args.handoff
        text, detail = resume_text(root, str(path))
    else:
        text, detail = resume_text(root)
        path = folder / detail
    if text is None:
        print(f"new_session: {detail}", file=sys.stderr)
        return 1
    busy = in_flight(path)  # the same file the Resume text came from
    if busy is not None:
        why = ("so nothing started, since the new session could take that work for its own; set its Work in flight to "
               "None., keep that work out of its Resume text and rerun") if args.keep_old else "so this session stays"
        print(f"new_session: {detail} has work in flight, {why}: {busy.splitlines()[0]}", file=sys.stderr)
        return 1
    here = tmux_session()
    running, keep = in_flight_work(os.environ, tmux_panes(here[0]) if here else [])   # outside tmux nothing closes
    if running and not args.keep_old:
        print(f"new_session: work still runs in this session, so nothing started and it stays: {'; '.join(running)}",
              file=sys.stderr)
        return 1
    old = None if args.keep_old or keep else here
    stays = f"this session stays open ({keep}; close it yourself)" if keep and here and not args.keep_old \
        else "this session stays open (close it yourself)"
    if running:   # only with --keep-old
        stays += f"; work still running in it: {'; '.join(running)}"
    if unnamed:
        print(f"new_session: the session starts {unnamed}")
    if args.dry_run:
        print(shlex.join([*command, "<Resume text of " + detail + ">"]))
        print(f"would close tmux session {old[1]} ({old[0]}) after {args.close_after} s unless renamed or work runs then" if old
              else f"would start; {stays}")
        return 0
    if failed := launch(command, text, root):
        print(f"new_session: {failed}; this session stays", file=sys.stderr)
        return 1
    if old:
        schedule_close(old[0], old[1], args.close_after)
        print(f"new_session: started from {detail}; tmux session {old[1]} closes in {args.close_after} s unless renamed or work runs then")
    else:
        print(f"new_session: started from {detail}; {stays}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
