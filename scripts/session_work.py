#!/usr/bin/env python3
"""What still runs in this agent session that closing its tmux session would end or orphan: the checks new_session.py
makes before it starts the next session and closes this one.

The client is the innermost one in the environment (a Codex or OpenCode run started from Claude Code inherits
CLAUDE_CODE_SESSION_ID, so their own variables come first):
- Claude Code (CLAUDE_CODE_SESSION_ID): each background task has <tmp>/claude-<uid>/<project>/<session>/tasks/<id>.output.
  A background agent's file is a link to its transcript; it still runs until a <task-notification> for its id with a
  <status> or its hand-back (a subagent that ended with SubagentHandback: a peer message whose origin carries
  handbackToolUseId and its senderTaskId) reaches the session's transcript; the last of these records per task counts (projects/<project>/<session>.jsonl). A
  background shell's file is a plain
  file that its shell holds open while it runs (read from /proc); the foreground command running this script is
  excluded: its file is the stdout or stderr of one of this script's ancestors, even when a sibling in the same
  command (`new_session.py ... | tail`) holds it too. Only a transcript record whose origin is a task notification or
  a hand-back counts (a user record, or a queued_command attachment when it came during a turn), so text that quotes one does not.
- Codex (CODEX_THREAD_ID): a subagent shows in the thread's rollout (sessions/**/rollout-*-<thread>.jsonl) as a
  SubAgentActivity item with agent_thread_id, and a subagent's own subagents in its rollout; one still runs while
  its rollout's last turn event is task_started or it has none (not task_complete or turn_aborted). Background
  terminals leave no running record.
- OpenCode (OPENCODE_SESSION_ID): a subagent is a child session (session_v2.parent_id, at any depth) in opencode.db,
  busy while time_busy is set and later than time_idle. Background shells leave no record.
- Antigravity and other clients: no record to read.
For every client, a known agent command (claude -p, codex exec, opencode run, agy --print, cross_check.py) under one of
the tmux session's panes, other than this script's ancestors, still runs: cross_check.py, reviews and /ap-parallel
start them.

Only Claude Code's records cover both subagents and background shells, so only a Claude Code session can be closed
after a clean check; any other client's session is left open, and so is one whose panes or processes cannot be listed.
new_session.py checks before it starts the next session and, through this script's command line, again just before
it kills the old tmux session, so work that runs by then is not killed (work started in the instant between that check
and the kill still is):

  python3 -B scripts/session_work.py --tmux SESSION_ID    exit 0: nothing runs and the session may close
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

PROC = Path("/proc")
NOTIFIED = re.compile(r"\A<task-notification>\s*<task-id>([\w-]+)</task-id>.*?<status>(\w+)</status>", re.S)
FINISHED = ("completed", "failed", "killed", "stopped")
CODEX_TURN_EVENTS = ("task_started", "task_complete", "turn_aborted")
OPENCODE_BUSY = """
WITH RECURSIVE tree(id) AS (
    SELECT id FROM session_v2 WHERE parent_id = ?
    UNION SELECT s.id FROM session_v2 s JOIN tree t ON s.parent_id = t.id)
SELECT s.id, coalesce(s.title, '') FROM session_v2 s JOIN tree USING (id)
WHERE s.time_busy IS NOT NULL AND (s.time_idle IS NULL OR s.time_busy > s.time_idle)
ORDER BY s.id"""


def client(env: Mapping[str, str]) -> str:
    """codex, opencode, claude or unknown, the innermost client first."""
    if env.get("CODEX_THREAD_ID"):
        return "codex"
    if env.get("OPENCODE_SESSION_ID"):
        return "opencode"
    if env.get("CLAUDE_CODE_SESSION_ID"):
        return "claude"
    return "unknown"


def parent_map() -> dict[int, int] | None:
    """pid -> parent pid of every process, or None without /proc (macOS)."""
    if not PROC.is_dir():
        return None
    parents = {}
    for entry in PROC.iterdir():
        if entry.name.isdigit():
            try:
                stat = (entry / "stat").read_text()
            except OSError:
                continue
            parents[int(entry.name)] = int(stat.rpartition(")")[2].split()[1])
    return parents


def ancestors(parents: Mapping[int, int], pid: int) -> set[int]:
    """pid and every process above it."""
    seen = set()
    while pid > 0 and pid not in seen:
        seen.add(pid)
        pid = parents.get(pid, 0)
    return seen


def argv_of(pid: int) -> list[str]:
    try:
        return [part for part in (PROC / str(pid) / "cmdline").read_bytes().decode(errors="replace").split("\0") if part]
    except OSError:
        return []


def open_files(skip: set[int]) -> set[str]:
    """Paths that a process other than those in skip holds open."""
    held = set()
    for entry in PROC.iterdir():
        if not entry.name.isdigit() or int(entry.name) in skip:
            continue
        try:
            fds = list((entry / "fd").iterdir())
        except OSError:
            continue
        for fd in fds:
            try:
                held.add(os.readlink(fd))
            except OSError:
                continue
    return held


def own_outputs(mine: set[int]) -> set[str]:
    """The files this script's ancestors write their stdout and stderr to: the task file of the foreground command
    that runs it, which a sibling in the same command (`new_session.py ... | tail`) holds too."""
    found = set()
    for pid in mine:
        for fd in ("1", "2"):
            try:
                found.add(os.readlink(PROC / str(pid) / "fd" / fd))
            except OSError:
                continue
    return found


def agent_command(argv: list[str]) -> str | None:
    """The agent command argv runs, when it is one a session or the pack starts as separate work, else None."""
    for index, arg in enumerate(argv):
        name, rest = os.path.basename(arg), argv[index + 1:]
        if name == "cross_check.py":
            return " ".join(["cross_check.py", *rest[:1]])
        if name == "claude" and ("-p" in rest or "--print" in rest):
            return "claude -p"
        if name == "codex" and rest[:1] == ["exec"]:
            return "codex exec"
        if name == "opencode" and rest[:1] == ["run"]:
            return "opencode run"
        if name == "agy" and any(part.startswith("--print") for part in rest):
            return "agy --print"
    return None


def agent_processes(roots: list[int], parents: Mapping[int, int], mine: set[int]) -> list[str]:
    """Known agent commands among the descendants of roots (the tmux panes), this script's ancestors excluded."""
    children: dict[int, list[int]] = {}
    for pid, parent in parents.items():
        children.setdefault(parent, []).append(pid)
    found, stack = [], list(roots)
    while stack:
        pid = stack.pop()
        stack.extend(children.get(pid, []))
        if pid not in mine and (command := agent_command(argv_of(pid))):
            found.append(f"{command} (pid {pid})")
    return sorted(found)


def claude_work(env: Mapping[str, str], mine: set[int]) -> list[str] | None:
    """Claude Code background agents and shells of this session that still run; None when they cannot be read."""
    session = env["CLAUDE_CODE_SESSION_ID"]
    config = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    transcripts = sorted(config.glob(f"projects/*/{session}.jsonl"))
    tmp = Path(env.get("CLAUDE_CODE_TMPDIR") or "/tmp")
    folders = sorted(tmp.glob(f"claude-{os.getuid()}/*/{session}/tasks"))
    if not transcripts:
        return None
    try:
        finished = notified(transcripts[0])
    except OSError:
        return None
    tasks = [path for folder in folders for path in sorted(folder.glob("*.output"))]
    proc = PROC.is_dir()   # without it (macOS) shells are not checked, and in_flight_work keeps the session
    shells = proc and any(not path.is_symlink() for path in tasks)
    held = open_files(mine) - own_outputs(mine) if shells else set()
    found = []
    for path in tasks:
        if path.is_symlink():
            if path.stem not in finished:
                found.append(f"Claude Code background agent {path.stem}")
        elif str(path) in held:
            found.append(f"Claude Code background shell {path.stem}")
    return found


def notification_time(record: dict) -> datetime | None:
    stamp = record.get("timestamp")
    if isinstance(stamp, str):
        try:
            parsed = datetime.fromisoformat(stamp)
            if parsed.tzinfo is not None:
                return parsed
        except ValueError:
            pass
    return None


def notification_states(transcript: Path) -> dict[str, tuple[str, datetime | None]]:
    """Last notification or hand-back for each task in one ordered transcript."""
    last: dict[str, tuple[str, datetime | None]] = {}
    with transcript.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if "task-notification" not in line and "handbackToolUseId" not in line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            # delivered as its own turn: a user record; delivered during a turn: a queued_command attachment
            if record.get("type") == "user" and isinstance(record.get("message"), dict):
                origin, text, queued = record.get("origin"), record["message"].get("content"), True
            elif record.get("type") == "attachment" and isinstance(record.get("attachment"), dict):
                attachment = record["attachment"]
                origin, text = attachment.get("origin"), attachment.get("prompt")
                queued = attachment.get("type") == "queued_command"
            else:
                continue
            if not isinstance(origin, dict):
                continue
            if origin.get("kind") == "task-notification" and isinstance(text, str) and (match := NOTIFIED.match(text)):
                last[match.group(1)] = (match.group(2), notification_time(record))
            # a subagent's SubagentHandback ends it; its report comes as a peer message, not a task notification.
            # The last record per task counts: a later running notification means the agent was resumed.
            elif queued and origin.get("kind") == "peer" and isinstance(origin.get("handbackToolUseId"), str) \
                    and isinstance(sender := origin.get("senderTaskId"), str) and sender:
                last[sender] = ("completed", notification_time(record))
    return last



def notified(transcript: Path) -> set[str]:
    """Finished tasks from the session and its subagents; the latest notification wins across transcripts."""
    last = notification_states(transcript)
    for child in sorted((transcript.with_suffix("") / "subagents").glob("agent-*.jsonl")):
        for task, current in notification_states(child).items():
            previous = last.get(task)
            if previous is None:
                last[task] = current
                continue
            old_status, old_time = previous
            status, stamp = current
            if old_time is not None and stamp is not None and old_time != stamp:
                if stamp > old_time:
                    last[task] = current
            elif old_status in FINISHED and status not in FINISHED:
                # With no reliable order across files, keep a potentially resumed task active.
                last[task] = current
    return {task for task, (status, _) in last.items() if status in FINISHED}


def codex_events(path: Path) -> list[dict]:
    events = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and isinstance(record.get("payload"), dict):
            events.append(record["payload"])
    return events


def codex_work(env: Mapping[str, str], mine: set[int]) -> list[str] | None:
    """Codex subagents of this thread whose last turn has not ended; None when the thread's rollout is not found."""
    home = Path(env.get("CODEX_HOME") or Path.home() / ".codex")
    rollouts = sorted(home.glob(f"sessions/*/*/*/rollout-*-{env['CODEX_THREAD_ID']}.jsonl"))
    if not rollouts:
        return None
    try:
        events = codex_events(rollouts[0])
    except OSError:
        return None
    found: list[str] = []
    seen = {env["CODEX_THREAD_ID"]}
    queue = codex_children(events, seen)
    while queue:   # a child that cannot be read counts as running, and keeps what was found before it
        child = queue.pop(0)
        files = sorted(home.glob(f"sessions/*/*/*/rollout-*-{child}.jsonl"))
        if not files:
            found.append(f"Codex subagent {child} (rollout not found)")
            continue
        try:
            events = codex_events(files[0])
        except OSError as error:
            found.append(f"Codex subagent {child} (rollout unreadable: {error.strerror or error})")
            continue
        turns = [event["type"] for event in events if event.get("type") in CODEX_TURN_EVENTS]
        if turns[-1:] in (["task_started"], []):
            found.append(f"Codex subagent {child}" + ("" if turns else " (no turn ended yet)"))
        queue += codex_children(events, seen)
    return found


def codex_children(events: list[dict], seen: set[str]) -> list[str]:
    """New subagent thread ids in a rollout's SubAgentActivity items, in order; adds them to seen."""
    children = []
    for event in events:
        item = event.get("item")
        if isinstance(item, dict) and item.get("type") == "SubAgentActivity":
            child = str(item.get("agent_thread_id") or "")
            if child and child not in seen:
                seen.add(child)
                children.append(child)
    return children


def opencode_work(env: Mapping[str, str], mine: set[int]) -> list[str] | None:
    """Busy OpenCode child sessions of this session at any depth; None when opencode.db cannot be read."""
    data = Path(env.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    database = data / "opencode/opencode.db"
    session = env["OPENCODE_SESSION_ID"]
    if not database.is_file():
        return None
    try:
        with sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True) as connection:
            if connection.execute("SELECT 1 FROM session_v2 WHERE id = ?", (session,)).fetchone() is None:
                return None
            rows = connection.execute(OPENCODE_BUSY, (session,)).fetchall()
    except sqlite3.Error:
        return None
    return [f"OpenCode subagent session {ident}" + (f" ({title})" if title else "") for ident, title in rows]


READERS: dict[str, Callable[[Mapping[str, str], set[int]], list[str] | None]] = {
    "claude": claude_work, "codex": codex_work, "opencode": opencode_work}


def tmux_panes(ident: str) -> list[int] | None:
    """The pids of the panes of tmux session `ident` ($N), None when tmux cannot list them."""
    try:
        done = subprocess.run(["tmux", "list-panes", "-s", "-t", ident, "-F", "#{pane_pid}"], capture_output=True,
                              text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    panes = [int(line) for line in done.stdout.split() if line.isdigit()]
    return panes if done.returncode == 0 and panes else None


def in_flight_work(env: Mapping[str, str], panes: list[int] | None, *,
                   own_pid: int | None = None) -> tuple[list[str], str | None]:
    """The work that still runs here, and why this session must stay open even without any (None: it may close).
    panes are the pids of the tmux session's panes (empty outside tmux, None when tmux could not list them).
    The scan leaves out the ancestors of own_pid, by default of this process; a caller that runs outside the
    client's process tree passes the client's pid."""
    kind = client(env)
    parents = parent_map()
    mine = ancestors(parents, os.getpid() if own_pid is None else own_pid) if parents is not None else set()
    reader = READERS.get(kind)
    own = reader(env, mine) if reader else None
    found = list(own or [])
    if parents is not None:
        found += agent_processes(panes or [], parents, mine)
    if panes is None:
        keep = "the tmux session's panes could not be listed"
    elif kind == "unknown":
        keep = "the client is not Claude Code, Codex or OpenCode, so its subagents cannot be checked"
    elif own is None:
        keep = f"the {kind} session's records were not found"
    elif parents is None:
        keep = "processes cannot be listed here (no /proc)"
    elif kind != "claude":
        keep = f"{kind} leaves no record of background shells"
    else:
        keep = None
    return found, keep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Exit 0 when nothing runs in tmux session SESSION_ID and it may close.")
    parser.add_argument("--tmux", required=True, metavar="SESSION_ID", help="the tmux session id ($N)")
    args = parser.parse_args(argv)
    found, keep = in_flight_work(os.environ, tmux_panes(args.tmux))
    if found or keep:
        print(f"session_work: {args.tmux} stays: {'; '.join(found) or keep}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
