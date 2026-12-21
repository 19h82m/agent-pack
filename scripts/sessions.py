#!/usr/bin/env python3
"""List, show and search this project's native Claude Code, Codex, OpenCode and Antigravity sessions (Antigravity: the
user's prompts only), and with --memory its memory notes and handoffs. Read-only; prints to stdout."""
from __future__ import annotations

import argparse
import contextlib
import functools
import json
import os
import re
import sqlite3
import subprocess
import sys
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict, cast

from bootstrap_claude_memory import claude_projects_dir, project_slug
from redact import redact

ROOT = Path(__file__).resolve().parents[1]
MEMORY = "docs/agent-memory"


class Status(TypedDict):
    unreadable: list[str]
    malformed: int
    searched: dict[str, str]


# What the last load() could not read, so a search can say that its result is incomplete.
STATUS: Status = {"unreadable": [], "malformed": 0, "searched": {}}
# Text that the client injects into user turns rather than the user typing it.
INJECTED = re.compile(
    r'^(?:# AGENTS\.md instructions for |'
    r'<(?:environment_context|INSTRUCTIONS|system-reminder|developer_instructions|'
    r'turn_aborted|local-command-(?:stdout|stderr|caveat)|bash-(?:stdout|stderr)|'
    r'task-notification|teammate-message|external_codex_apps_open_page)(?=[\s>/]))')


@dataclass
class Session:
    client: str
    id: str
    path: Path
    title: str = ""
    messages: list[tuple[str, str, str]] = field(default_factory=list)  # (timestamp, role, text)
    tools: list[tuple[str, str]] = field(default_factory=list)  # (timestamp, tool name)

    @property
    def start(self) -> str:
        times = [m[0] for m in self.messages] + [t[0] for t in self.tools]
        return min(times) if times else ""


def records(path: Path) -> Iterator[dict[str, Any]]:
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    STATUS["malformed"] += 1
                    continue
                if isinstance(record, dict):
                    yield record
    except OSError as error:
        STATUS["unreadable"].append(str(path))
        print(f"sessions: skipped {path}: {error}", file=sys.stderr)


def typed(text: object) -> bool | str:
    return isinstance(text, str) and text.strip() and not INJECTED.match(text.lstrip())


def stamp(record: dict[str, Any]) -> str:
    """A record's timestamp, or "" when it is missing, null or not a string (a null broke sorting and when())."""
    value = record.get("timestamp")
    return value if isinstance(value, str) else ""


def claude_text(text: object) -> str | None:
    """Keep what the user typed or pasted; drop command output, reminders and notifications."""
    if not isinstance(text, str):
        return None
    tag = lambda name: cast(str, (re.search(f"<{name}>(.*?)</{name}>", text, re.S) or [None, ""])[1]).strip()
    if text.lstrip().startswith("<command-name>"):
        return (tag("command-name") + " " + tag("command-args")).strip()
    if text.lstrip().startswith("<bash-input>"):
        return "! " + tag("bash-input")
    text = re.sub(r"</?pasted_content[^>]*>", "", text)
    return text.strip() if typed(text) else None


def claude_question(arguments: object) -> str:
    """The questions of an AskUserQuestion call with their options; message text before it may be stored only as a summary."""
    questions = arguments.get("questions") if isinstance(arguments, dict) else None
    blocks = []
    for question in questions if isinstance(questions, list) else []:
        if not isinstance(question, dict):
            continue
        lines = [str(question.get("question") or "")]
        options = question.get("options")
        for option in options if isinstance(options, list) else []:
            if isinstance(option, dict):
                label, description = str(option.get("label") or ""), option.get("description")
                lines.append(f"- {label}: {description}" if description else f"- {label}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks).strip()


def claude_answer(result: object, content: object) -> str:
    """What the user answered to AskUserQuestion: the recorded answers, else the text of a declined question."""
    answers = result.get("answers") if isinstance(result, dict) else None
    if isinstance(answers, dict) and answers:
        return "\n".join(f"{question} -> {answer}" for question, answer in answers.items())
    if isinstance(content, list):
        content = "\n".join(str(item.get("text") or "") for item in content if isinstance(item, dict))
    return content.split("the user said:\n", 1)[-1].strip() if isinstance(content, str) else ""


@functools.lru_cache
def root_forms(root: Path) -> tuple[str, ...]:
    """The root as given and with symlinks resolved; clients record whichever path they ran in (/var vs /private/var)."""
    return tuple(dict.fromkeys((str(root), str(root.resolve()))))


def in_project(cwd: object, root: Path) -> bool:
    return isinstance(cwd, str) and any(cwd == form or cwd.startswith(form + "/") for form in root_forms(root))


def claude_folders(root: Path) -> list[Path]:
    """Claude Code's history folders of the root and of its worktrees (named with a "-" suffix)."""
    home = claude_projects_dir()
    if not home.is_dir():
        STATUS["searched"]["claude"] = "no history folder"
    return sorted({p for slug in map(project_slug, map(Path, root_forms(root))) for p in home.glob(slug + "*")
                   if p.is_dir() and (p.name == slug or p.name.startswith(slug + "-"))})


def claude_sessions(root: Path) -> Iterator[Session]:
    for path in sorted(f for folder in claude_folders(root) for f in folder.glob("*.jsonl")):
        if session := claude_session(path, root):
            yield session


def claude_session(path: Path, root: Path) -> Session | None:
    """One Claude Code transcript as a session of this project, or None when it has no typed text here."""
    session = Session("claude", path.stem, path)
    matched = False
    asked: set[object] = set()  # ids of AskUserQuestion calls, the only tool whose input and result are kept
    for r in records(path):
        if r.get("type") == "ai-title" and isinstance(r.get("aiTitle"), str):
            session.title = r["aiTitle"]
        if r.get("type") not in ("user", "assistant") or r.get("isMeta") or r.get("isSidechain"):
            continue
        matched = matched or in_project(r.get("cwd"), root)
        time, content = stamp(r), (r.get("message") or {}).get("content")
        items = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text":
                text = claude_text(item.get("text")) if r["type"] == "user" else item.get("text")
                if isinstance(text, str) and text.strip():
                    session.messages.append((time, r["type"], text.strip()))
            elif item.get("type") == "tool_use":
                session.tools.append((time, str(item.get("name"))))
                if item.get("name") == "AskUserQuestion":
                    asked.add(item.get("id"))
                    if text := claude_question(item.get("input")):
                        session.messages.append((time, "assistant", text))
            elif item.get("type") == "tool_result" and item.get("tool_use_id") in asked:
                if text := claude_answer(r.get("toolUseResult"), item.get("content")):
                    session.messages.append((time, "user", text))
    if not matched or not session.messages:
        return None
    prompts = [t for _, role, t in session.messages if role == "user"]
    # Without ai-title: the first typed prompt, not a slash command or shell input; else the first of those.
    session.title = session.title or next((t for t in prompts if not t.startswith(("/", "! "))),
                                          prompts[0] if prompts else "")
    return session


USAGE_KINDS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")


def claude_usage(root: Path, since: str | None = None, until: str | None = None) -> dict[tuple[str, str], list[int]]:
    """Token usage of Claude Code replies in this project, {(who, model): [replies, input, cache read, cache write,
    output]}. who is "main" for the session itself, else the subagent's agentType from its .meta.json ("subagent"
    without one). A reply is written once per content block with the same message id, so each id counts once."""
    seen: set[object] = set()
    totals: dict[tuple[str, str], list[int]] = {}
    for folder in claude_folders(root):
        for path in [*sorted(folder.glob("*.jsonl")), *sorted(folder.glob("*/subagents/*.jsonl"))]:
            who = "main"
            if path.parent.name == "subagents":
                try:
                    who = json.loads(path.with_name(path.stem + ".meta.json").read_text(encoding="utf-8"))["agentType"]
                except (OSError, ValueError, KeyError, TypeError):
                    who = "subagent"
            rows = list(records(path))
            if not any(in_project(r.get("cwd"), root) for r in rows):
                continue
            for r in rows:
                message: Any = r.get("message") if r.get("type") == "assistant" else None
                usage, model = (message or {}).get("usage"), (message or {}).get("model")
                if not isinstance(usage, dict) or not isinstance(model, str) or model.startswith("<"):
                    continue  # <synthetic>: Claude Code's own replies (limits, errors) used no tokens
                try:
                    day = datetime.fromisoformat(cast(str, r.get("timestamp"))).astimezone().date().isoformat()
                except (TypeError, ValueError):
                    continue
                if (since and day < since) or (until and day > until) or message.get("id") in seen:
                    continue
                if message.get("id"):
                    seen.add(message["id"])
                row = totals.setdefault((str(who), model), [0] * (1 + len(USAGE_KINDS)))
                row[0] += 1
                for i, kind in enumerate(USAGE_KINDS, 1):
                    value = usage.get(kind)
                    row[i] += value if isinstance(value, int) else 0
    return totals


def print_stats(totals: dict[tuple[str, str], list[int]], since: str | None, until: str | None) -> None:
    if not totals:
        span = f" from {since or 'the start'} to {until or 'today'}" if since or until else ""
        print(f"no Claude Code replies with usage in this project{span}")
        return
    grand = sum(sum(row[1:]) for row in totals.values())
    print("| who | model | replies | input | cache read | cache write | output | share |")
    print("|---|---|---:|---:|---:|---:|---:|---:|")
    order = sorted(totals.items(), key=lambda item: (item[0][0] != "main", item[0][0], item[0][1]))
    total = [sum(column) for column in zip(*totals.values(), strict=True)]
    for (who, model), row in [*order, (("total", ""), total)]:
        share = 100 * sum(row[1:]) / grand if grand else 0
        print(f"| {who} | {model} | " + " | ".join(f"{n:,}" for n in row) + f" | {share:.1f} % |")


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))


def codex_paths() -> list[Path]:
    home = codex_home()
    if not home.is_dir():
        STATUS["searched"]["codex"] = "no history folder"
    return sorted(p for folder in ("sessions", "archived_sessions") for p in (home / folder).rglob("rollout-*.jsonl"))


def codex_sessions(root: Path, all_threads: bool = False) -> Iterator[Session]:
    for path in codex_paths():
        if session := codex_session(path, root, all_threads):
            yield session


def codex_session(path: Path, root: Path, all_threads: bool = False) -> Session | None:
    """One Codex rollout as a session of this project, or None when it belongs elsewhere or has no typed text."""
    meta: dict[str, Any] = next(records(path), {})
    payload = meta.get("payload") or {}
    if meta.get("type") != "session_meta" or not in_project(payload.get("cwd"), root):
        return None
    # Subagent and review threads repeat the parent's context; show them only on request.
    if payload.get("parent_thread_id") and not all_threads:
        return None
    session = Session("codex", str(payload.get("id") or path.stem), path)
    for r in records(path):
        p, time = r.get("payload") or {}, stamp(r)
        if r.get("type") != "response_item":
            continue
        if p.get("type") == "message" and p.get("role") in ("user", "assistant"):
            for item in p.get("content") or []:
                if isinstance(item, dict) and item.get("type") in ("input_text", "output_text") and typed(item.get("text")):
                    session.messages.append((time, p["role"], item["text"].strip()))
        elif p.get("type") in ("function_call", "custom_tool_call"):
            session.tools.append((time, str(p.get("name"))))
    if not session.messages:
        return None
    session.title = next((t for _, role, t in session.messages if role == "user"), "")
    return session


def opencode_rows(con: sqlite3.Connection) -> Iterator[tuple[Any, ...]]:
    """(session id, title, directory, parent, role, part, created ms); an OpenCode 1.x database is an sqlite3 error."""
    # OpenCode 2 stores one row per message; assistant parts are in data.content.
    for sid, title, directory, parent, kind, data, created in con.execute(
            "select s.id, s.title, s.directory, s.parent_id, m.type, m.data, m.time_created from session_v2 s"
            " join session_message m on m.session_id = s.id order by s.time_created, m.seq"):
        try:
            data = json.loads(data)
            parts = [{"type": "text", "text": data.get("text")}] if kind == "user" else data.get("content") or []
        except (TypeError, ValueError, AttributeError):
            continue
        for part in parts if kind in ("user", "assistant") and isinstance(parts, list) else []:
            yield sid, title, directory, parent, kind, part, created


def opencode_db() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "opencode/opencode.db"


def opencode_sessions(root: Path, all_threads: bool = False) -> Iterator[Session]:
    db = opencode_db()
    if not db.is_file():
        STATUS["searched"]["opencode"] = "no database"
        return
    try:
        # mode=ro: never write to the client's live database.
        # closing(): a sqlite3 connection used in `with` is not closed by it.
        with contextlib.closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
            rows = list(opencode_rows(con))
    except sqlite3.Error as error:
        STATUS["unreadable"].append(str(db))
        print(f"sessions: skipped {db}: {error}", file=sys.stderr)
        return
    found: dict[str, Session] = {}
    for sid, title, directory, parent, role, part, created in rows:
        if not in_project(directory, root) or parent and not all_threads or not isinstance(part, dict):
            continue
        session = found.setdefault(sid, Session("opencode", sid, db, title or ""))
        try:
            time = datetime.fromtimestamp(created / 1000, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        except (TypeError, ValueError, OverflowError):
            continue
        if part.get("type") == "text" and role in ("user", "assistant") and typed(part.get("text")):
            session.messages.append((time, role, part["text"].strip()))
        elif part.get("type") == "tool":
            session.tools.append((time, str(part.get("name"))))
    yield from (s for s in found.values() if s.messages)


AGY_NO_REPLIES = "Agent replies are not available: Antigravity stores them in an undocumented binary format."


def agy_id(stamp: object) -> str | None:
    """agy- and the prompt's millisecond timestamp in base 36: unique per prompt and short enough for list's id column."""
    if not isinstance(stamp, int) or stamp < 0:
        return None
    digits = ""
    while True:
        stamp, rest = divmod(stamp, 36)
        digits = "0123456789abcdefghijklmnopqrstuvwxyz"[rest] + digits
        if not stamp:
            return "agy-" + digits


def antigravity_home() -> Path:
    return Path.home() / ".gemini/antigravity-cli"


def antigravity_sessions(root: Path) -> Iterator[Session]:
    """Antigravity CLI conversations of this project from its plain JSON files: the prompts in history.jsonl and the
    titles in cache/conversation_metadata.json. Replies live in protobuf blobs and are not read. Antigravity writes the
    first prompt of a conversation without a conversationId: it joins the one conversation whose Preview (the prompt,
    sometimes only its first line) begins it; any other prompt without one is a session of its own (agy_id),
    except slash commands. Internal conversations are left out."""
    home = antigravity_home()
    if not home.is_dir():
        STATUS["searched"]["antigravity"] = "no history folder"
        return
    path, meta = home / "history.jsonl", home / "cache/conversation_metadata.json"
    conversations: Any = {}
    if meta.is_file():
        try:
            conversations = json.loads(meta.read_text(encoding="utf-8")).get("conversations") or {}
        except (OSError, ValueError, AttributeError) as error:
            STATUS["unreadable"].append(str(meta))
            print(f"sessions: skipped {meta}: {error}", file=sys.stderr)
    conversations = conversations if isinstance(conversations, dict) else {}
    def preview(info: object) -> str:
        summary: Any = info.get("summary") if isinstance(info, dict) and isinstance(info.get("summary"), dict) else {}
        return " ".join(summary["Preview"].split()) if isinstance(summary.get("Preview"), str) else ""
    previews = {cid: preview(info) for cid, info in conversations.items() if preview(info)}
    found: dict[str, Session] = {}
    for r in records(path) if path.is_file() else []:
        cid = r.get("conversationId")
        if cid is None and typed(r.get("display")) and r.get("type") != "slash_command":
            text = " ".join(r["display"].split())
            matches = [c for c, start in previews.items() if text.startswith(start)]
            cid = matches[0] if len(matches) == 1 else agy_id(r.get("timestamp"))
        info = conversations.get(cid)
        info = info if isinstance(info, dict) else {}
        if not isinstance(cid, str) or not in_project(r.get("workspace"), root) or info.get("is_internal"):
            continue
        try:
            time = datetime.fromtimestamp(cast(float, r.get("timestamp")) / 1000, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        except (TypeError, ValueError, OverflowError):
            continue
        if typed(r.get("display")):
            summary: Any = info.get("summary") if isinstance(info.get("summary"), dict) else {}
            title = summary.get("Title") if isinstance(summary.get("Title"), str) else ""
            session = found.setdefault(cid, Session("antigravity", cid, path, title))
            session.messages.append((time, "user", r["display"].strip()))
    for session in found.values():
        session.messages.sort(key=lambda m: m[0])
        session.title = session.title or session.messages[0][2]
        yield session


def memory_documents(root: Path) -> Iterator[Session]:
    """Memory notes (note:NAME, role = their Status) and handoffs (handoff:NAME) as sessions of one line per message."""
    folder = root / MEMORY
    paths = [("note", p) for p in sorted(folder.glob("*.md")) if p.name not in ("README.md", "CONTRACT.md")]
    paths += [("handoff", p) for p in sorted((folder / "sessions").glob("*.md"))]
    for kind, path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            STATUS["unreadable"].append(str(path))
            print(f"sessions: skipped {path}: {error}", file=sys.stderr)
            continue
        head = text.split("\n## ", 1)[0]
        found = lambda field, head=head: cast(str, (re.search(rf"^{field}:[ \t]*(\S.*)$", head, re.M) or [None, ""])[1]).strip()
        if kind == "note":
            role, stamp = found("Status") or "note", found("Updated")
        else:
            role, stamp = "handoff", found("Date") or path.name[:10]
        stamp = stamp if re.fullmatch(r"\d{4}-\d{2}-\d{2}", stamp) else ""
        title = next((line[2:] for line in text.splitlines() if line.startswith("# ")), path.stem)
        session = Session(kind, f"{kind}:{path.stem}", path, title)
        session.messages = [(stamp, role, line) for line in text.splitlines()]
        yield session


def section_items(body: str) -> list[str]:
    """Items of a handoff section: each top-level bullet or numbered line with its continuation lines and nested
    bullets; None. is none."""
    found: list[str] = []
    table_row = False
    for line in body.splitlines():
        text = line.strip()
        bullet = re.match(r"(?:[-*]|\d+\.)\s+", text)
        if not text:
            continue
        if text.startswith("|"):
            if re.fullmatch(r"\|[\s:|-]+\|?", text):
                if table_row and found:
                    found.pop()  # the header row above the separator
                continue
            cells = [cell.strip() for cell in text.strip("|").split("|")]
            row = " · ".join(cell for cell in cells if cell)
            if row and not row.startswith("<"):
                found.append(row)
                table_row = True
            continue
        table_row = False
        if bullet and found and line[:1].isspace():
            found[-1] += " " + text[bullet.end():]
        elif bullet or not found:
            found.append(text[bullet.end():] if bullet else text)
        else:
            found[-1] += " " + text
    return [] if found == ["None."] else found


class Handoff(TypedDict):
    file: str
    date: str
    branch: str
    commit: str
    title: str
    sections: dict[str, list[str]]


def added_times(folder: Path) -> dict[str, int]:
    """{file name: commit time} of the commit that added each file of folder; {} outside Git or without git."""
    try:
        log = subprocess.run(["git", "-C", str(folder), "log", "--diff-filter=A", "--format=%x00%ct", "--name-only",
                              "--relative", "--", "."], capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return {}
    times: dict[str, int] = {}
    for entry in log.split("\0")[1:]:
        stamp, *names = entry.split("\n")
        for name in filter(None, names):
            times[Path(name).name] = int(stamp)  # git log runs newest first; the last write is the first add
    return times


def handoffs(root: Path) -> Iterator[Handoff]:
    """Dated handoffs (sessions/YYYY-MM-DD-*.md) by date, those of one date in the order Git added them (uncommitted
    ones last, then by name), with their header fields and sections."""
    folder = root / MEMORY / "sessions"
    added = added_times(folder) if folder.is_dir() else {}
    for path in sorted(folder.glob("*.md"), key=lambda p: (p.name[:10], added.get(p.name, float("inf")), p.name)):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}-.+\.md", path.name):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            print(f"sessions: skipped {path}: {error}", file=sys.stderr)
            continue
        head, *parts = re.split(r"^## ", text, flags=re.M)
        sections: dict[str, list[str]] = {}
        for name, _, body in (p.partition("\n") for p in parts):  # a section repeated by a later edit adds its items
            sections.setdefault(name.strip(), []).extend(section_items(body))
        found = lambda field, head=head: cast(str, (re.search(rf"^{field}:[ \t]*(\S.*)$", head, re.M) or [None, ""])[1]).strip()
        branch, _, commit = found("Branch").partition(" @ ")
        title = next((line[2:] for line in head.splitlines() if line.startswith("# ")), path.stem)
        yield {"file": path.name, "date": found("Date") or path.name[:10], "branch": branch.strip(),
               "commit": (commit.split() or [""])[0], "title": title, "sections": sections}


def print_handoffs(root: Path, topic: re.Pattern[str] | None, raw: bool) -> None:
    """Each dated handoff (or those whose file name, title or Goal match topic) with its open and done items."""
    every = list(handoffs(root))
    norm = lambda text: unicodedata.normalize("NFC", text)
    matches = [h for h in every if not topic or any(topic.search(norm(text)) for text in
               (h["file"], h["title"], " ".join(h["sections"].get("Goal", []))))]
    for h in matches:
        lines = [f"## {h['file']} · {h['date']} · {h['branch'] or '?'} @ {h['commit'][:12] or '?'}", f"Title: {h['title']}"]
        for name in ("Goal", "Work in flight", "For the user", "Open", "Unverified", "Done", "Decisions", "Next step"):
            items = h["sections"].get(name, [])
            if name in ("Goal", "Next step"):
                lines += [f"{name}: {' '.join(items)}"] if items else []
            elif items:
                lines += [f"{name}:"] + [f"- {item}" for item in items]
        text = "\n".join(lines)
        print((text if raw else redact(text)) + "\n")
    print(f"# {len(matches)} of {len(every)} handoffs match {topic.pattern!r}." if topic else f"# {len(every)} handoffs.")


def resume_text(root: Path, name: str | None = None) -> tuple[str | None, str]:
    """The Resume section of a handoff: the named one (a file name in sessions/ or a path), else the newest dated one by
    date, then modification time (handoffs are often git-ignored, and `-2` sorts before the unnumbered name)."""
    folder = root / MEMORY / "sessions"
    path: Path | None
    if name:
        path = Path(name) if Path(name).is_file() else folder / name
    else:
        dated = [p for p in folder.glob("*.md") if re.fullmatch(r"\d{4}-\d{2}-\d{2}-.+\.md", p.name)] \
            if folder.is_dir() else []
        path = max(dated, key=lambda p: (p.name[:10], p.stat().st_mtime), default=None)
    if path is None or not path.is_file():
        return None, f"no handoff {name or 'in ' + str(folder)}"
    match = re.search(r"^## Resume[ \t]*\n(.*?)(?=^## |\Z)", path.read_text(encoding="utf-8"), re.M | re.S)
    if not match or not match.group(1).strip():
        return None, f"{path.name} has no Resume section"
    return match.group(1).strip(), path.name


def _git_bytes(root: Path, *args: str) -> tuple[bytes | None, str]:
    try:
        done = subprocess.run(["git", "-C", str(root), "--no-optional-locks", "-c", "core.quotepath=off", *args],
                              capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, str(error)
    if done.returncode != 0:
        err = done.stderr.decode("utf-8", errors="replace").strip()
        return None, err or f"git {args[0]} exited {done.returncode}"
    return done.stdout, ""


def _git_out(root: Path, *args: str) -> tuple[str | None, str]:
    raw, err = _git_bytes(root, *args)
    if raw is None:
        return None, err
    return raw.decode("utf-8", errors="replace").rstrip("\r\n"), ""


def _escape_path(raw: bytes) -> str:
    text = raw.decode("utf-8", errors="surrogateescape")
    parts: list[str] = []
    for ch in text:
        code = ord(ch)
        if ch == "\\":
            parts.append("\\\\")
        elif 0xDC80 <= code <= 0xDCFF:
            parts.append(f"\\x{code - 0xDC00:02x}")
        elif ch == "\n":
            parts.append("\\n")
        elif ch == "\r":
            parts.append("\\r")
        elif ch == "\t":
            parts.append("\\t")
        elif code < 0x20 or code == 0x7F:
            parts.append(f"\\x{code:02x}")
        elif code in (0x2028, 0x2029):
            parts.append(f"\\u{code:04x}")
        else:
            parts.append(ch)
    return "".join(parts)


def _parse_porcelain_z(raw: bytes) -> list[str]:
    """Parse `git status --porcelain=v1 -z` bytes into one formatted status line per entry (handling renames/copies)."""
    if not raw:
        return []
    tokens = raw.split(b"\x00")
    if tokens and tokens[-1] == b"":
        tokens.pop()
    entries: list[str] = []
    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        if len(token) < 4:
            idx += 1
            continue
        xy = token[:2].decode("ascii", errors="replace")
        path = _escape_path(token[3:])
        if (xy[0] in ("R", "C") or xy[1] in ("R", "C")) and idx + 1 < len(tokens):
            orig = _escape_path(tokens[idx + 1])
            entries.append(f"{xy} {orig} -> {path}")
            idx += 2
        else:
            entries.append(f"{xy} {path}")
            idx += 1
    return entries


def handoff_facts(root: Path, commits: int = 10) -> tuple[str | None, str]:
    """Deterministic repository facts for /ap-handoff so exact SHAs, branch, dirty files and recent commits are
    collected from Git instead of re-summarized from memory."""
    head_raw, err = _git_out(root, "rev-parse", "HEAD")
    if head_raw is None:
        return None, f"could not read HEAD: {err}"
    branch_raw, err = _git_out(root, "branch", "--show-current")
    if branch_raw is None:
        return None, f"could not read branch: {err}"
    status_bytes, err = _git_bytes(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if status_bytes is None:
        return None, f"could not read git status: {err}"
    log_lines: list[str] = []
    if commits > 0:
        log_bytes, err = _git_bytes(root, "log", f"-n{commits}", "-z", "--format=%h %s")
        if log_bytes is None:
            return None, f"could not read git log: {err}"
        log_lines = [_escape_path(item) for item in log_bytes.split(b"\x00") if item]
    staged_stat, err = _git_out(root, "diff", "--cached", "--stat")
    if staged_stat is None:
        return None, f"could not read staged diff stat: {err}"
    unstaged_stat, err = _git_out(root, "diff", "--stat")
    if unstaged_stat is None:
        return None, f"could not read unstaged diff stat: {err}"
    branch = branch_raw.strip() or "detached"
    head = head_raw.strip()
    status_lines = _parse_porcelain_z(status_bytes)
    tree = "clean" if not status_lines else f"dirty: {len(status_lines)} changed or untracked files"
    today = datetime.now().strftime("%Y-%m-%d")
    today_handoffs = [h["file"] for h in handoffs(root) if h["date"] == today]
    out = [
        f"Date: {today}",
        f"Branch: {branch} @ {head}",
        f"Working tree: {tree}",
    ]
    if status_lines:
        out += ["", "## Status", *(f"- `{line}`" for line in status_lines)]
    if staged_stat:
        out += ["", "## Staged diff stat", "```", staged_stat, "```"]
    if unstaged_stat:
        out += ["", "## Unstaged diff stat", "```", unstaged_stat, "```"]
    if log_lines:
        out += ["", f"## Recent commits (last {len(log_lines)})", *(f"- {line}" for line in log_lines)]
    if today_handoffs:
        out += ["", "## Today's handoffs", *(f"- `docs/agent-memory/sessions/{name}`" for name in today_handoffs)]
    return "\n".join(out), ""


TRACKER = "config/tracker.json"
TRACKER_KINDS = ("auto", "github", "gitlab", "none")
TRACKER_CREATE = ("ask", "never")


def tracker_config(root: Path) -> dict[str, Any]:
    """config/tracker.json with its defaults: kind (auto, github, gitlab, none) and create (ask: an agent may propose an
    issue and creates it only on the user's yes; never: it does not propose one). Raises ValueError when invalid."""
    path = root / TRACKER
    config: dict[str, Any] = {"kind": "auto", "create": "ask"}
    if not path.is_file():
        return config
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"{TRACKER}: {error}") from None
    if not isinstance(data, dict):
        raise ValueError(f"{TRACKER}: must be a JSON object")
    config.update(data)
    for key, allowed in (("kind", TRACKER_KINDS), ("create", TRACKER_CREATE)):
        if config[key] not in allowed:
            raise ValueError(f"{TRACKER}: {key} must be one of {', '.join(allowed)}, not {config[key]!r}")
    return config


def tracker_kind(root: Path) -> tuple[str, str]:
    """The issue tracker of the project: config/tracker.json "kind", or from the origin remote when it is "auto" or the
    file is absent. Returns (kind, why)."""
    kind = tracker_config(root)["kind"]
    if kind != "auto":
        return kind, TRACKER
    result = subprocess.run(["git", "-C", str(root), "remote", "get-url", "origin"], capture_output=True, text=True)
    url = result.stdout.strip()
    if result.returncode or not url:
        return "none", "no origin remote"
    for name in ("github", "gitlab"):
        if name in url.lower():
            return name, "origin remote"
    return "none", "origin is neither GitHub nor GitLab; set kind in " + TRACKER


def tracker_issues(root: Path, kind: str, closed_since: str | None = None) -> list[dict[str, Any]]:
    """Open issues, or those closed on or after closed_since (YYYY-MM-DD), as dicts with number, title, labels, date
    (updated, or closed) and url. Raises RuntimeError when the tool is missing or fails."""
    if kind == "github":
        fields = "number,title,labels,updatedAt,closedAt,url"
        cmd = ["gh", "issue", "list", "--limit", "200", "--json", fields, "--state", "closed" if closed_since else "open"]
        cmd += ["--search", f"closed:>={closed_since}"] if closed_since else []
    else:
        cmd = ["glab", "issue", "list", "--output", "json", "--per-page", "100"] + (["--closed"] if closed_since else [])
    try:
        result = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"{cmd[0]}: {error}") from None
    if result.returncode:
        raise RuntimeError(f"{cmd[0]} failed: {(result.stderr or result.stdout).strip().splitlines()[-1:] or ['exit ' + str(result.returncode)]}")
    try:
        rows = json.loads(result.stdout or "[]")
    except ValueError:
        raise RuntimeError(f"{cmd[0]}: output is not JSON") from None
    issues: list[dict[str, Any]] = []
    for row in rows:
        item: dict[str, Any]
        if kind == "github":
            labels = [label.get("name", "") for label in row.get("labels") or []]
            item = {"number": row.get("number"), "title": row.get("title", ""), "labels": labels,
                    "date": (row.get("closedAt") if closed_since else row.get("updatedAt")) or "", "url": row.get("url", "")}
        else:
            labels = [label if isinstance(label, str) else label.get("name", "") for label in row.get("labels") or []]
            item = {"number": row.get("iid"), "title": row.get("title", ""), "labels": labels,
                    "date": (row.get("closed_at") if closed_since else row.get("updated_at")) or "",
                    "url": row.get("web_url", "")}
        if closed_since and item["date"][:10] < closed_since:
            continue
        issues.append(item)
    return sorted(issues, key=lambda i: i["number"] or 0)


def print_issues(root: Path, closed_since: str | None, raw: bool) -> int:
    """The tracker's open issues (or those closed since a date), one per line, with # lines naming the source, so a
    missing source is not mistaken for no issues."""
    try:
        kind, why = tracker_kind(root)
    except ValueError as error:
        print(f"# Incomplete: {error}")
        return 1
    if kind == "none":
        print(f"# Tracker: none ({why}); issues not read.")
        return 0
    try:
        issues = tracker_issues(root, kind, closed_since)
    except RuntimeError as error:
        print(f"# Tracker: {kind} ({why}).\n# Incomplete: {error}; issues not read.")
        return 1
    try:
        from session_guard import active_claims  # here: only this command needs it

        claims = {} if closed_since else active_claims(root)
    except (ImportError, OSError, ValueError):
        claims = {}
    for issue in issues:
        labels = f" [{', '.join(issue['labels'])}]" if issue["labels"] else ""
        what = "closed" if closed_since else "updated"
        line = f"#{issue['number']} {issue['title']}{labels} · {what} {issue['date'][:10]} · {issue['url']}"
        if claim := claims.get(str(issue['number'])):
            line += f" · claimed by {claim.get('branch') or 'a session without a branch yet'}"
        print(line if raw else redact(line))
    state = f"issues closed since {closed_since}" if closed_since else "open issues"
    print(f"# Tracker: {kind} ({why}); {len(issues)} {state}.")
    return 0


def load(root: Path, client: str, all_threads: bool, memory: bool = False) -> list[Session]:
    STATUS.update({"unreadable": [], "malformed": 0, "searched": {}})
    found: list[Session] = []
    for name, reader in (("claude", lambda: claude_sessions(root)), ("codex", lambda: codex_sessions(root, all_threads)),
                         ("opencode", lambda: opencode_sessions(root, all_threads)),
                         ("antigravity", lambda: antigravity_sessions(root))):
        if client in ("all", name):
            sessions = list(reader())
            STATUS["searched"].setdefault(name, f"{len(sessions)} sessions")
            found += sessions
    if memory:
        documents = list(memory_documents(root))
        STATUS["searched"]["memory"] = f"{len(documents)} notes and handoffs"
        found += documents
    return sorted(found, key=lambda s: s.start)


def resolve(sessions: list[Session], wanted: str) -> Session | list[Session]:
    """The session with this full id, else the only one it prefixes; otherwise the candidates."""
    exact = [s for s in sessions if s.id == wanted]
    matches = exact or [s for s in sessions if s.id.startswith(wanted)]
    return matches[0] if len(matches) == 1 else matches


def when(stamp: str) -> str:
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", stamp or ""):
        return stamp + "      "  # a document's date has no time; keep the columns aligned
    try:
        return datetime.fromisoformat(stamp).astimezone().strftime("%Y-%m-%d %H:%M")
    except (AttributeError, ValueError):
        return "?"


def one_line(text: str, width: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[:width - 1] + "…"


def show(session: Session, tools: bool) -> None:
    print(f"# {session.client} {session.id}\n\n{session.path}\n")
    if session.client in ("note", "handoff"):
        print("\n".join(text for _, _, text in session.messages))
        return
    if session.client == "antigravity":
        print(AGY_NO_REPLIES + "\n")
    events = [(t, role, text) for t, role, text in session.messages]
    if tools:
        events += [(t, "tool", name) for t, name in session.tools]
    last: str | None = None
    for time, role, text in sorted(events, key=lambda e: e[0]):
        if role != last:
            print(f"## {role} · {when(time)}\n")
            last = role
        print(f"[{text}]\n" if role == "tool" else text + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="project root (default: this repository)")
    parser.add_argument("--client", choices=["all", "claude", "codex", "opencode", "antigravity"], default="all")
    parser.add_argument("--all-threads", action="store_true", help="include Codex and OpenCode subagent and review threads")
    parser.add_argument("--raw", action="store_true", help="do not mask likely secrets (masking is best-effort)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="one line per session")
    show_parser = commands.add_parser("show", help="print a session as Markdown")
    show_parser.add_argument("id", help="session id or unique prefix")
    show_parser.add_argument("--tools", action="store_true", help="include tool call names")
    search_parser = commands.add_parser("search", help="case-insensitive regex over user and assistant text")
    search_parser.add_argument("pattern")
    search_parser.add_argument("--limit", type=int, default=20, metavar="N",
                               help="show the newest N matches (default 20; 0 shows all)")
    handoffs_parser = commands.add_parser("handoffs", help="the open, unverified, done and decision items of each dated handoff")
    handoffs_parser.add_argument("--topic", metavar="REGEX",
                                 help="only handoffs whose file name, title or Goal match (case-insensitive)")
    issues_parser = commands.add_parser("issues", help="the open issues of the project's GitHub or GitLab tracker")
    issues_parser.add_argument("--closed-since", metavar="YYYY-MM-DD",
                               help="instead, the issues closed on or after this date")
    resume_parser = commands.add_parser("resume", help="print the Resume text of the newest or a named handoff")
    resume_parser.add_argument("file", nargs="?", help="handoff file name in docs/agent-memory/sessions/ or a path")
    facts_parser = commands.add_parser("handoff-facts", help="print deterministic Git facts and today's handoffs for /ap-handoff")
    facts_parser.add_argument("--commits", type=int, default=10, metavar="N",
                              help="number of recent commits to list (default 10; 0 omits commits)")
    stats_parser = commands.add_parser("stats", help="Claude Code tokens per model, main session and subagent type")
    stats_parser.add_argument("--since", metavar="YYYY-MM-DD", help="first day to count (local time)")
    stats_parser.add_argument("--until", metavar="YYYY-MM-DD", help="last day to count (local time)")
    parser.add_argument("--memory", action="store_true",
                        help="also list and search docs/agent-memory notes (note:NAME) and handoffs (handoff:NAME)")
    args = parser.parse_args()
    if args.command == "search" and args.limit < 0:
        parser.error("--limit must be 0 or more")
    if args.command == "handoffs":
        try:
            topic = re.compile(unicodedata.normalize("NFC", args.topic), re.I) if args.topic else None
        except re.error as error:
            parser.exit(2, f"sessions: invalid pattern: {error}\n")
        print_handoffs(args.root.absolute(), topic, args.raw)
        return 0
    if args.command == "resume":
        text, detail = resume_text(args.root.absolute(), args.file)
        if text is None:
            print(f"sessions: {detail}", file=sys.stderr)
            return 1
        print(text if args.raw else redact(text))
        return 0
    if args.command == "handoff-facts":
        if args.commits < 0:
            parser.error("--commits must be 0 or more")
        text, detail = handoff_facts(args.root.absolute(), args.commits)
        if text is None:
            print(f"sessions: {detail}", file=sys.stderr)
            return 1
        print(text if args.raw else redact(text))
        return 0
    if args.command == "issues":
        if args.closed_since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.closed_since):
            parser.error("--closed-since must be YYYY-MM-DD")
        return print_issues(args.root.absolute(), args.closed_since, args.raw)
    if args.command == "stats":
        if args.client not in ("all", "claude"):
            parser.error("stats reads Claude Code only")
        for value in (args.since, args.until):
            if value and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                parser.error("--since and --until must be YYYY-MM-DD")
        print_stats(claude_usage(args.root.absolute(), args.since, args.until), args.since, args.until)
        return 0
    memory = args.memory or (args.command == "show" and args.id.startswith(("note:", "handoff:")))
    sessions = load(args.root.absolute(), args.client, args.all_threads, memory)
    if not args.raw:
        for s in sessions:
            s.title = redact(s.title)
            s.messages = [(time, role, redact(text)) for time, role, text in s.messages]
    if args.command == "list":
        for s in sessions:
            users = sum(role == "user" for _, role, _ in s.messages)
            print(f"{when(s.start)}  {s.client:<11}  {s.id[:12]:<12}  {users:>3} turns  {one_line(s.title, 70)}")
    elif args.command == "show":
        found = resolve(sessions, args.id)
        if isinstance(found, list):
            choices = "".join(f"\n  {s.client:<11}  {s.id}  {one_line(s.title, 60)}" for s in found)
            parser.exit(1, f"sessions: {len(found)} sessions match {args.id!r}{choices}\n")
        show(found, args.tools)
    else:
        try:
            # NFC only: the same letter typed or pasted in decomposed form still matches; regex syntax is unchanged.
            pattern = re.compile(unicodedata.normalize("NFC", args.pattern), re.I)
        except re.error as error:
            parser.exit(2, f"sessions: invalid pattern: {error}\n")
        hits: list[Hit] = []
        for s in sessions:
            for time, role, text in s.messages:
                text = unicodedata.normalize("NFC", text)
                match = pattern.search(text)
                if match:
                    start = max(0, match.start() - 60)
                    hits.append((time, s, role, one_line(text[start:match.end() + 60], 120)))
        hits.sort(key=lambda hit: hit[0])
        shown = hits[-args.limit:] if args.limit else hits
        for time, s, role, snippet in shown:
            print(f"{when(time)}  {s.client:<11}  {s.id if ':' in s.id else s.id[:12]:<12}  {role:<9}  {snippet}")
        print(search_summary(hits, shown, args.limit))
    return 0


Hit = tuple[str, Session, str, str]  # (timestamp, session, role, snippet)


def search_summary(hits: list[Hit], shown: list[Hit], limit: int) -> str:
    """Counts, the sources searched and what could not be read, so no match never hides a missing source."""
    sources = len({id(s) for _, s, _, _ in hits})
    lines = [f"# {len(hits)} matches in {sources} sessions or documents; showing {len(shown)}"
             + (f" newest (--limit {limit})" if limit and len(hits) > len(shown) else "") + "."]
    lines.append("# Searched: " + "; ".join(f"{name} {value}" for name, value in STATUS["searched"].items()) + ".")
    problems = []
    if STATUS["unreadable"]:
        problems.append(f"{len(STATUS['unreadable'])} unreadable files or databases (see stderr)")
    if STATUS["malformed"]:
        problems.append(f"{STATUS['malformed']} malformed records skipped")
    if problems:
        lines.append("# Incomplete: " + "; ".join(problems) + ".")
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())
