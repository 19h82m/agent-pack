#!/usr/bin/env python3
"""What still runs in this agent session that closing its tmux session would end or orphan: the checks new_session.py
makes before it starts the next session and closes this one.

The client is the innermost one in the environment (a Codex or OpenCode run started from Claude Code inherits
CLAUDE_CODE_SESSION_ID, so their own variables come first):
- Claude Code (CLAUDE_CODE_SESSION_ID): each background task has <tmp>/claude-<uid>/<project>/<session>/tasks/<id>.output.
  A background agent's file is a link to its transcript; it still runs until a <task-notification> for its id with a
  <status> reaches the session's transcript (projects/<project>/<session>.jsonl). A background shell's file is a plain
  file that its shell holds open while it runs; the foreground command running this script is excluded, since only
  this script's ancestors hold it.
- Codex (CODEX_THREAD_ID): a subagent shows in the thread's rollout (sessions/**/rollout-*-<thread>.jsonl) as a
  SubAgentActivity item with agent_thread_id; it still runs while its own rollout's last turn event is task_started
  (not task_complete or turn_aborted). Background terminals leave no running record.
- OpenCode (OPENCODE_SESSION_ID): a subagent is a child session (session_v2.parent_id, at any depth) in opencode.db,
  busy while time_busy is set and later than time_idle. Background shells leave no record.
- Antigravity and other clients: no record to read.
For every client, a known agent command (claude -p, codex exec, opencode run, agy --print, cross_check.py) under one of
the tmux session's panes, other than this script's ancestors, still runs: cross_check.py, reviews and /ap-parallel
start them.

Only Claude Code's records cover both subagents and background shells, so only a Claude Code session can be closed
after a clean check; any other client's session is left open.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path

PROC = Path("/proc")
NOTIFIED = re.compile(r"<task-id>([\w-]+)</task-id>.{0,800}?<status>(\w+)</status>")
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
    if not transcripts or not PROC.is_dir():
        return None
    try:
        text = transcripts[0].read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    finished = {task for task, status in NOTIFIED.findall(text) if status != "running"}
    tasks = [path for folder in folders for path in sorted(folder.glob("*.output"))]
    held = open_files(mine) if any(not path.is_symlink() for path in tasks) else set()
    found = []
    for path in tasks:
        if path.is_symlink():
            if path.stem not in finished:
                found.append(f"Claude Code background agent {path.stem}")
        elif str(path) in held:
            found.append(f"Claude Code background shell {path.stem}")
    return found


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
        children = []
        for event in codex_events(rollouts[0]):
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "SubAgentActivity":
                child = str(item.get("agent_thread_id") or "")
                if child and child not in children:
                    children.append(child)
        found = []
        for child in children:
            files = sorted(home.glob(f"sessions/*/*/*/rollout-*-{child}.jsonl"))
            if not files:
                found.append(f"Codex subagent {child} (rollout not found)")
                continue
            turns = [event["type"] for event in codex_events(files[0]) if event.get("type") in CODEX_TURN_EVENTS]
            if turns[-1:] == ["task_started"]:
                found.append(f"Codex subagent {child}")
    except OSError:
        return None
    return found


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


def in_flight_work(env: Mapping[str, str], panes: list[int]) -> tuple[list[str], str | None]:
    """The work that still runs here, and why this session must stay open even without any (None: it may close).
    panes are the pids of the tmux session's panes (empty outside tmux)."""
    kind = client(env)
    parents = parent_map()
    mine = ancestors(parents, os.getpid()) if parents is not None else set()
    reader = READERS.get(kind)
    own = reader(env, mine) if reader else None
    found = list(own or [])
    if parents is not None:
        found += agent_processes(panes, parents, mine)
    if parents is None:
        keep = "processes cannot be listed here (no /proc)"
    elif kind == "unknown":
        keep = "the client is not Claude Code, Codex or OpenCode, so its subagents cannot be checked"
    elif own is None:
        keep = f"the {kind} session's records were not found"
    elif kind != "claude":
        keep = f"{kind} leaves no record of background shells"
    else:
        keep = None
    return found, keep
