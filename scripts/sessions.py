#!/usr/bin/env python3
"""List, show and search this project's native Claude Code, Codex, OpenCode and Antigravity sessions (Antigravity: the
user's prompts only), and with --memory its memory notes and handoffs. Read-only; prints to stdout, except `decide`, which writes one
/ap-one-by-one decision onto a tracker issue (or queues it in the search index's outbox), and `outbox send|drop`."""
from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, TextIO, TypedDict, cast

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
    where: str = ""  # a handoff of another worktree or of a pushed branch: which one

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


@dataclass
class HandoffFile:
    name: str
    path: Path  # the file, or <remote branch>:<path> for one read from a pushed branch
    text: str
    archived: bool  # it lies in sessions/archive/
    where: str = ""  # "" in the checkout at root, else "branch NAME" or "detached worktree NAME"


HANDOFFS = f"{MEMORY}/sessions"


def blob_name(data: bytes, like: str) -> str:
    """The object name Git gives a file with these bytes, in the hash of the object name `like`."""
    return hashlib.new("sha256" if len(like) == 64 else "sha1", b"blob %d\0" % len(data) + data).hexdigest()


def checkout_handoffs(base: Path, where: str) -> dict[str, tuple[HandoffFile, bytes]]:
    """The handoffs on disk below the project folder base, committed or not, by file name; a name in both folders (a
    move that found its target taken) is read in sessions/ only."""
    found: dict[str, tuple[HandoffFile, bytes]] = {}
    for folder, archived in ((base / HANDOFFS, False), (base / HANDOFFS / "archive", True)):
        try:
            paths = sorted(folder.glob("*.md"))
        except OSError:
            continue
        for path in paths:
            if path.name in found:
                continue
            try:
                data = path.read_bytes()
                text = data.decode("utf-8").replace("\r\n", "\n")
            except FileNotFoundError:
                if path.is_symlink():
                    STATUS["unreadable"].append(str(path))
                    print(f"sessions: skipped {path}: broken link", file=sys.stderr)
                continue  # else the worktree or the file went away since the listing
            except (OSError, UnicodeError) as error:
                STATUS["unreadable"].append(str(path))
                print(f"sessions: skipped {path}: {error}", file=sys.stderr)
                continue
            found[path.name] = HandoffFile(path.name, path, text, archived, where), data
    return found


# STATUS["unreadable"] entry of an incomplete scan of pushed branches: the search index then keeps what it had.
BRANCHES = "pushed branches"
_reported: set[str] = set()  # one process may scan twice; each problem is named once


def _branches_incomplete(problem: str) -> None:
    if BRANCHES not in STATUS["unreadable"]:
        STATUS["unreadable"].append(BRANCHES)
    if problem not in _reported:
        _reported.add(problem)
        print(f"sessions: handoffs of pushed branches not read: {problem}", file=sys.stderr)


def _git_batch(root: Path, names: Iterable[str]) -> dict[str, bytes]:
    """The content of each named Git object, one call for all; a missing one is left out and makes the scan
    incomplete."""
    wanted = list(dict.fromkeys(names))
    if not wanted:
        return {}
    raw, err = _git_bytes(root, "cat-file", "--batch", data="".join(f"{n}\n" for n in wanted).encode(), lazy=False)
    if raw is None:
        _branches_incomplete(err)
        return {}
    found: dict[str, bytes] = {}
    at = 0
    for name in wanted:
        end = raw.index(b"\n", at)
        head = raw[at:end].split()
        at = end + 1
        if len(head) == 3:
            found[name] = raw[at:at + int(head[2])]
            at += int(head[2]) + 1
        else:
            _branches_incomplete(f"missing object {name}")
    return found


def _tree_entries(data: bytes, width: int) -> dict[str, tuple[bool, str]]:
    """name: (is a folder, object name) of a Git tree object whose object names are width bytes long."""
    return {name.decode("utf-8", errors="replace"): (mode == b"40000", sha.hex())
            for mode, name, sha in re.findall(rb"(\d+) ([^\0]*)\0(.{%d})" % width, data, re.DOTALL)}


def _git_trees(root: Path, names: Iterable[str], width: int) -> dict[str, dict[str, tuple[bool, str]]]:
    return {name: _tree_entries(data, width) for name, data in _git_batch(root, names).items()}


def branch_handoffs(root: Path, prefix: str | None) -> list[tuple[HandoffFile, int]]:
    """(handoff, time of its commit) for each handoff that a pushed branch not merged into the base added or changed
    and still has, read through Git without a checkout and without fetching: a constant number of Git calls however
    many branches there are. The trees of the branch tips say what a branch has, its history only when it was written.
    prefix is the project folder in the repository, None when Git did not say."""
    if not any((folder / ".git").exists() for folder in (root, *root.parents)):
        return []
    listed, err = _git_bytes(root, "for-each-ref", "--format=%(symref)%09%(objectname)%09%(refname)", "refs/remotes",
                             lazy=False, warnings=True)
    if listed is None or prefix is None:
        _branches_incomplete(err or "git rev-parse failed")
        return []
    for ref in re.findall(r"refs/remotes/[^\s:'\"]+", err):  # a ref file Git cannot read is only warned about
        _branches_incomplete(f"broken ref {ref}")
    refs: list[tuple[str, str]] = []  # (ref, object name), in the order of the ref names
    for line in listed.decode("utf-8", errors="replace").splitlines():
        symref, sha, ref = line.split("\t", 2)
        if not symref and short_branch(ref):  # R/HEAD repeats another branch and has no name of its own
            refs.append((ref, sha))
    if not refs:
        return []
    base = resolve_base(root, None, lazy=False)[1]
    if not base:
        _branches_incomplete("no base branch")
        return []
    checked, err = _git_bytes(root, "cat-file", "--batch-check",
                              data="".join(f"{sha}^{{commit}}\n" for _, sha in refs).encode(), lazy=False)
    if checked is None:
        _branches_incomplete(err)
        return []
    tips: dict[str, str] = {}  # commit: the first ref at it
    for (ref, _), line in zip(refs, checked.decode("utf-8", errors="replace").splitlines(), strict=True):
        head = line.split()
        if len(head) == 3:
            tips.setdefault(head[0], ref)
        else:
            _branches_incomplete(f"broken ref {ref}")
    if not tips:
        return []
    revs = "".join(f"{sha}\n" for sha in tips) + f"^{base}\n"
    ahead, err = _git_bytes(root, "rev-list", "--stdin", data=revs.encode(), lazy=False)
    if ahead is None:
        _branches_incomplete(err)
        return []
    tips = {sha: tips[sha] for sha in sorted(set(tips) & set(ahead.decode().split()), key=tips.__getitem__)}
    if not tips:
        return []
    log, err = _git_bytes(root, "log", "--stdin", "--raw", "--no-abbrev", "--no-renames", "--full-history",
                          "--diff-merges=combined", "--format=%x01%ct", "--", HANDOFFS,
                          data=("".join(f"{sha}\n" for sha in tips) + f"^{base}\n").encode(), lazy=False)
    if log is None:
        _branches_incomplete(err)
        return []
    written: dict[tuple[str, str], int] = {}  # (path, blob) that an unmerged commit added or changed: its newest time
    stamp_ = 0
    for line in log.decode("utf-8", errors="replace").splitlines():
        if line.startswith("\x01"):
            stamp_ = int(line[1:])
        elif line.startswith(":"):
            meta, _, path = line.partition("\t")
            parents = len(meta) - len(meta.lstrip(":"))  # a merge line has the modes and blobs of every parent
            key = (path.removeprefix(prefix), meta.split()[2 * parents + 1])
            written[key] = max(stamp_, written.get(key, 0))
    if not written:
        return []
    width = len(next(iter(tips))) // 2
    at_tip = {sha: f"{sha}^{{tree}}" for sha in tips}
    for part in f"{prefix}{HANDOFFS}".split("/"):
        trees = _git_trees(root, at_tip.values(), width)
        at_tip = {sha: entry[1] for sha, name in at_tip.items() if (entry := trees.get(name, {}).get(part)) and entry[0]}
    folders = _git_trees(root, at_tip.values(), width)
    archives = {sha: entry[1] for sha, name in at_tip.items()
                if (entry := folders.get(name, {}).get("archive")) and entry[0]}
    archived = _git_trees(root, archives.values(), width)
    carried: list[tuple[str, str, str]] = []  # (ref, path, blob)
    for subfolder, at, read in ((HANDOFFS, at_tip, folders), (f"{HANDOFFS}/archive", archives, archived)):
        for sha, name in at.items():
            for file, (is_folder, blob) in read.get(name, {}).items():
                relative = f"{subfolder}/{file}"
                if not is_folder and file.endswith(".md") and (relative, blob) in written:
                    carried.append((tips[sha], relative, blob))
    if not carried:
        return []
    # A partial clone's cat-file dies on a blob it would have to fetch: ask first which ones are not here.
    listing, err = _git_bytes(root, "rev-list", "--objects", "--missing=print", "--stdin",
                              data="".join(f"{name}\n" for name in sorted(set(at_tip.values()))).encode(), lazy=False)
    if listing is None:
        _branches_incomplete(err)
        return []
    absent = {line[1:] for line in listing.decode("utf-8", errors="replace").splitlines() if line.startswith("?")}
    for blob in sorted(absent & {blob for _, _, blob in carried}):
        _branches_incomplete(f"missing object {blob}")
    blobs = _git_batch(root, (blob for _, _, blob in carried if blob not in absent))
    found: list[tuple[HandoffFile, int]] = []
    for ref, relative, blob in sorted(carried):
        if blob in blobs:
            folder, _, name = relative.rpartition("/")
            spec = f"{ref.removeprefix('refs/remotes/')}:{prefix}{relative}"
            text = blobs[blob].decode("utf-8", errors="replace").replace("\r\n", "\n")
            found.append((HandoffFile(name, Path(spec), text, folder.endswith("/archive"),
                                      f"branch {short_branch(ref)}"), written[relative, blob]))
    return found


def disk_times(base: Path, found: list[tuple[HandoffFile, bytes]]) -> list[int]:
    """When each of these files of one checkout was written: the time of the last commit that touched it, or for a file
    that differs from HEAD (changed, untracked or ignored) its modification time."""
    tree, _ = _git_out(base, "ls-tree", "-r", "HEAD", "--", HANDOFFS, lazy=False)
    blobs = {path: meta.split()[2] for meta, _, path in (line.partition("\t") for line in (tree or "").splitlines())}
    # --no-renames: rename detection reads file contents, which a partial clone would fetch.
    log, _ = _git_out(base, "log", "--format=%x01%ct", "--name-only", "--no-renames", "--relative", "HEAD", "--",
                      HANDOFFS, lazy=False)
    committed: dict[str, int] = {}
    at = 0
    for line in (log or "").splitlines():
        if line.startswith("\x01"):
            at = int(line[1:])
        elif line:
            committed.setdefault(line, at)
    times = []
    for handoff, data in found:
        relative = handoff.path.relative_to(base).as_posix()
        blob = blobs.get(relative, "")
        if blob and blob_name(data, blob) == blob and relative in committed:
            times.append(committed[relative])
            continue
        try:
            # rounded up: a commit time has no fraction, and an edit in the same second came after the commit
            times.append(-(-handoff.path.stat().st_mtime_ns // 10**9))
        except OSError:
            times.append(0)
    return times


def handoff_files(root: Path) -> list[HandoffFile]:
    """The handoffs of the project, one per file name: those of the checkout at root, of every other live worktree
    (committed or not) and of pushed branches not merged into the base. Copies with the same text count as the first of
    them in that order; of different texts the newest wins."""
    root = root.resolve()
    shown = _git_out(root, "rev-parse", "--show-prefix")[0]
    prefix = (shown or "").strip()
    places: list[tuple[Path, str]] = [(root, "")]
    for tree in _worktrees(root):
        base = Path(tree["path"], prefix).resolve()
        if base != root and base.is_dir():
            where = f"branch {tree['branch']}" if tree["branch"] else f"detached worktree {Path(tree['path']).name}"
            places.append((base, where))
    copies: dict[str, list[tuple[HandoffFile, Path | None, bytes, int]]] = {}
    for base, where in places:
        for name, (handoff, data) in checkout_handoffs(base, where).items():
            copies.setdefault(name, []).append((handoff, base, data, 0))
    for handoff, at in branch_handoffs(root, None if shown is None else prefix):
        copies.setdefault(handoff.name, []).append((handoff, None, b"", at))
    differing = {name for name, found in copies.items() if len({c[0].text for c in found}) > 1}
    times: dict[int, int] = {}
    for base, _ in places:  # Git is asked only about the files whose copies differ
        mine = [(c[0], c[2]) for name in differing for c in copies[name] if c[1] == base]
        if mine:
            times.update({id(h): at for (h, _), at in zip(mine, disk_times(base, mine), strict=True)})
    return [max(copies[name], key=lambda c: times.get(id(c[0]), c[3]))[0] if name in differing else copies[name][0][0]
            for name in sorted(copies)]


def memory_documents(root: Path) -> Iterator[Session]:
    """Memory notes (note:NAME, role = their Status) and handoffs (handoff:NAME, those of sessions/archive/, of other
    worktrees and of pushed branches too, see handoff_files) as sessions of one line per message."""
    folder = root / MEMORY
    documents: list[tuple[str, Path, str, str]] = []  # kind, path, text, where
    for path in sorted(folder.glob("*.md")):
        if path.name in ("README.md", "CONTRACT.md"):
            continue
        try:
            documents.append(("note", path, path.read_text(encoding="utf-8"), ""))
        except (OSError, UnicodeError) as error:
            STATUS["unreadable"].append(str(path))
            print(f"sessions: skipped {path}: {error}", file=sys.stderr)
    documents += [("handoff", h.path, h.text, h.where)
                  for h in sorted(handoff_files(root), key=lambda h: (h.archived, h.name))]
    for kind, path, text, where in documents:
        head = text.split("\n## ", 1)[0]
        found = lambda field, head=head: cast(str, (re.search(rf"^{field}:[ \t]*(\S.*)$", head, re.M) or [None, ""])[1]).strip()
        if kind == "note":
            role, stamp = found("Status") or "note", found("Updated")
        else:
            role, stamp = "handoff", found("Date") or path.name[:10]
        stamp = stamp if re.fullmatch(r"\d{4}-\d{2}-\d{2}", stamp) else ""
        title = next((line[2:] for line in text.splitlines() if line.startswith("# ")), path.stem)
        session = Session(kind, f"{kind}:{path.stem}", path, title, where=where)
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
    continues: str
    title: str
    sections: dict[str, list[str]]
    where: str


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


def sections_of(text: str) -> dict[str, list[str]]:
    """{section name: its items} of a handoff; a section repeated by a later edit adds its items."""
    sections: dict[str, list[str]] = {}
    for name, _, body in (p.partition("\n") for p in re.split(r"^## ", text, flags=re.M)[1:]):
        sections.setdefault(name.strip(), []).extend(section_items(body))
    return sections


def handoffs(root: Path, everywhere: bool = False) -> Iterator[Handoff]:
    """Dated handoffs (sessions/YYYY-MM-DD-*.md) by date, those of one date in the order Git added them (uncommitted
    ones last, then by name), with their header fields and sections: those of the checkout at root, or with everywhere
    those of handoff_files (other worktrees and pushed branches too)."""
    folder = root / MEMORY / "sessions"
    added = added_times(folder) if folder.is_dir() else {}
    found_files: list[tuple[str, str, str]] = []  # name, text, where
    if everywhere:
        found_files = [(h.name, h.text, h.where) for h in handoff_files(root) if not h.archived]
    else:
        for path in folder.glob("*.md"):
            try:
                found_files.append((path.name, path.read_text(encoding="utf-8"), ""))
            except (OSError, UnicodeError) as error:
                print(f"sessions: skipped {path}: {error}", file=sys.stderr)
    for name, text, where in sorted(found_files, key=lambda f: (f[0][:10], added.get(f[0], float("inf")), f[0])):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}-.+\.md", name):
            continue
        head = re.split(r"^## ", text, maxsplit=1, flags=re.M)[0]
        sections = sections_of(text)
        found = lambda field, head=head: cast(str, (re.search(rf"^{field}:[ \t]*(\S.*)$", head, re.M) or [None, ""])[1]).strip()
        branch, _, commit = found("Branch").partition(" @ ")
        title = next((line[2:] for line in head.splitlines() if line.startswith("# ")), Path(name).stem)
        header_date = found("Date")
        yield {"file": name, "date": header_date if re.fullmatch(r"\d{4}-\d{2}-\d{2}", header_date) else name[:10],
               "branch": branch.strip(), "commit": (commit.split() or [""])[0], "continues": found("Continues"),
               "title": title, "sections": sections, "where": where}


def print_handoffs(root: Path, topic: re.Pattern[str] | None, raw: bool) -> None:
    """Each dated handoff (or those whose file name, title or Goal match topic) with its open and done items."""
    every = list(handoffs(root, everywhere=True))
    norm = lambda text: unicodedata.normalize("NFC", text)
    matches = [h for h in every if not topic or any(topic.search(norm(text)) for text in
               (h["file"], h["title"], " ".join(h["sections"].get("Goal", []))))]
    for h in matches:
        found = f" · found in {h['where']}" if h["where"] else ""
        lines = [f"## {h['file']} · {h['date']} · {h['branch'] or '?'} @ {h['commit'][:12] or '?'}{found}",
                 f"Title: {h['title']}"]
        for name in ("Goal", "Work in flight", "For the user", "Open", "Unverified", "Done", "Decisions", "Next step"):
            items = h["sections"].get(name, [])
            if name in ("Goal", "Next step"):
                lines += [f"{name}: {' '.join(items)}"] if items else []
            elif items:
                lines += [f"{name}:"] + [f"- {item}" for item in items]
        text = "\n".join(lines)
        print((text if raw else redact(text)) + "\n")
    print(f"# {len(matches)} of {len(every)} handoffs match {topic.pattern!r}." if topic else f"# {len(every)} handoffs.")


def continued_name(value: str) -> str:
    """The handoff file name a Continues: line names (a path, with or without .md); "" when it names none."""
    name = Path(value.strip().strip("`<>")).name
    return name if not name or name.endswith(".md") else name + ".md"


def carried(old: Handoff, new: Handoff) -> str:
    """"" when each Open and Unverified item of old names an issue or has its text in new, else the first item that does not."""
    flat = lambda text: " ".join(text.split())
    body = flat(" ".join(item for items in new["sections"].values() for item in items))
    for item in old["sections"].get("Open", []) + old["sections"].get("Unverified", []):
        if not mentions(item) and flat(item) not in body:
            return item
    return ""


def archivable(root: Path, today: str) -> tuple[list[tuple[Handoff, str]], list[tuple[Handoff, str]]]:
    """The handoffs of sessions/ that can move to sessions/archive/, each with the reason, and those kept with the reason.
    Never one dated today or later (by file name), and never one of the newest archive_keep_newest of config/tracker.json
    (by date, then listing order; 0: none is kept for that). A later handoff (by date, then listing order) names it in
    Continues: and carries over each of its Open and Unverified items (an issue number, or the item's text), or its date
    is more than archive_after_days days before today (0: no age rule; the reason counts its items that name no issue,
    which leave /ap-whats-left with it), or every item names an issue and all those issues are closed (at least one item;
    unknown or open issue, or no tracker answer: kept). Raises ValueError for an invalid config/tracker.json."""
    config = tracker_config(root)
    after_days, keep = config["archive_after_days"], config["archive_keep_newest"]
    day = date.fromisoformat(today).toordinal()
    # A limit that reaches before year 1 is older than every handoff: no age rule, as with 0.
    before = date.fromordinal(day - after_days).isoformat() if 0 < after_days < day else ""
    everything = list(handoffs(root))
    newest = {h["file"] for h in everything[-keep:]} if keep else set()
    order = {h["file"]: n for n, h in enumerate(everything)}
    key = lambda h: (h["file"][:10], order[h["file"]])
    continuers: dict[str, list[Handoff]] = {}
    for h in everything:
        name = continued_name(h["continues"]) if h["continues"] else ""
        if name in order and key(everything[order[name]]) < key(h):
            continuers.setdefault(name, []).append(h)
    found: list[tuple[Handoff, str]] = []
    kept: dict[str, str] = {}
    pending: list[Handoff] = []
    for h in (h for h in everything if h["file"][:10] < today and h["file"] not in newest):
        later = continuers.get(h["file"], [])
        missing = [(c, carried(h, c)) for c in later]
        ok = next((c for c, gap in missing if not gap), None)
        if ok:
            found.append((h, f"continued by {ok['file']}"))
            continue
        if h["file"][:10] < before:
            bare = sum(not mentions(item) for item in h["sections"].get("Open", []) + h["sections"].get("Unverified", []))
            found.append((h, f"older than {after_days} days"
                             + (f"; {bare} of its Open and Unverified items name no issue" if bare else "")))
            continue
        if missing:
            kept[h["file"]] = f"{missing[0][0]['file']} continues it but does not carry over: {missing[0][1][:60]}"
        pending.append(h)
    items = {id(h): h["sections"].get("Open", []) + h["sections"].get("Unverified", []) for h in pending}
    pending = [h for h in pending if items[id(h)] and all(mentions(i) for i in items[id(h)])]
    if pending:
        since = min(h["file"][:10] for h in pending)
        got = read_tracker(root, since, sys.stderr)
        if not isinstance(got, int):
            closed = {str(i["number"]) for i in got[2]}
            for h in pending:
                if all(mentions(i) <= closed for i in items[id(h)]):
                    found.append((h, "all its Open and Unverified issues are closed"))
    done = {h["file"] for h, _ in found}
    left = [(h, kept[h["file"]]) for h in everything if h["file"] in kept and h["file"] not in done]
    return sorted(found, key=lambda pair: pair[0]["file"]), left


def print_archive(root: Path, apply: bool, today: str, expect: str | None = None) -> int:
    """Dry run, or with apply move (git mv when tracked) each archivable handoff into sessions/archive/. With expect (the
    ID scripts/day.py computes over the dry run's `would move` lines) nothing moves unless the list is exactly that one."""
    folder = root / MEMORY / "sessions"
    try:
        moves, kept = archivable(root, today)
    except ValueError as error:
        print(f"archive: {error}; nothing moved.", file=sys.stderr)
        return 2
    if apply and expect is not None:
        lines = [f"would move {h['file']}: {why}" for h, why in moves if not (folder / "archive" / h["file"]).exists()]
        now = hashlib.sha256("\n".join(sorted(lines)).encode()).hexdigest()[:8]
        if now != expect:
            print(f"archive: the list changed since the one approved (ID {expect}, now {now}); nothing moved.", file=sys.stderr)
            return 2
    for h, why in kept:
        print(f"kept {h['file']}: {why}")
    count = 0
    for h, why in moves:
        source, target = folder / h["file"], folder / "archive" / h["file"]
        if target.exists():
            print(f"kept {h['file']}: archive/{h['file']} exists", file=sys.stderr)
        elif not apply:
            print(f"would move {h['file']}: {why}")
            count += 1
        else:
            target.parent.mkdir(exist_ok=True)
            tracked = subprocess.run(["git", "-C", str(root), "ls-files", "--error-unmatch", "--", str(source)],
                                     capture_output=True).returncode == 0
            moved = tracked and subprocess.run(["git", "-C", str(root), "mv", str(source), str(target)],
                                               capture_output=True).returncode == 0
            if not moved:
                source.rename(target)
            print(f"moved {h['file']}: {why}")
            count += 1
    print(f"# {count} handoff(s) {'moved' if apply else 'to move (dry run; --apply moves them)'}.")
    return 0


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


def _git_bytes(root: Path, *args: str, data: bytes | None = None, lazy: bool = True,
               warnings: bool = False) -> tuple[bytes | None, str]:
    """(output, "") of a Git call, or (None, why it failed). lazy=False: a partial clone must not fetch a missing
    object, the call fails instead. warnings: a successful call returns its stderr too."""
    # An older Git ignores GIT_NO_LAZY_FETCH: with no transport allowed it cannot reach a remote either.
    env = None if lazy else {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}
    try:
        done = subprocess.run(["git", "-C", str(root), "--no-optional-locks", "-c", "core.quotepath=off", *args],
                              capture_output=True, timeout=15, input=data, env=env)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, str(error)
    err = done.stderr.decode("utf-8", errors="replace").strip()
    if done.returncode != 0:
        return None, err or f"git {args[0]} exited {done.returncode}"
    return done.stdout, err if warnings else ""


def _git_out(root: Path, *args: str, lazy: bool = True) -> tuple[str | None, str]:
    raw, err = _git_bytes(root, *args) if lazy else _git_bytes(root, *args, lazy=False)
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


def handoff_facts(root: Path, commits: int = 10, days: int = 2, markdown: bool = True) -> tuple[str | None, str]:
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
    if markdown:
        sections, err = handoff_sections(root, days)
        if err:
            return None, err
        out += ["", *sections]
    return "\n".join(out), ""


HANDOFF_COMMAND = "config/commands/ap-handoff.md"
GENERATED_SECTIONS = ("Branches and PRs", "Working tree", "Checks")
FACT_LINES = ("Date", "Branch", "Working tree")


def handoff_template(command: str) -> str | None:
    """The handoff structure of the /ap-handoff command text (its first ```markdown block): the one copy of it."""
    match = re.search(r"^```markdown\n(.*?)^```", command, re.M | re.S)
    return match.group(1) if match else None


def _sections(text: str) -> list[tuple[str, str]]:
    """(name, body) per `## ` section; the first pair is ("", the text before the first heading)."""
    parts = re.split(r"^## (.+)\n", text, flags=re.M)
    return [("", parts[0]), *((parts[index].strip(), parts[index + 1]) for index in range(1, len(parts), 2))]


def handoff_skeleton(template: str, facts: str) -> str:
    """The handoff file /ap-handoff starts from: the template with the Date, Branch and Working tree lines and the
    generated sections of handoff_facts in place, so no SHA or table row is retyped. Working tree keeps the worktrees
    that are not clean and is left out when there is none (the header line says the state of this one). Every other
    line stays as its <...> text for the session to replace."""
    known = dict(_sections(facts))
    lines = {line.partition(":")[0]: line for line in known[""].splitlines()}
    out = []
    for name, body in _sections(template):
        if not name:
            body = "\n".join(lines.get(key, line) if (key := line.partition(":")[0]) in FACT_LINES else line
                             for line in body.splitlines())
        elif name in GENERATED_SECTIONS:
            body = known.get(name, "").strip()
            if name == "Working tree":
                table = body.splitlines()
                rows = [row for row in table[2:] if not row.endswith("| clean |")]
                if not rows:
                    continue
                body = "\n".join(table[:2] + rows)
        out.append((f"## {name}\n\n" if name else "") + body.strip())
    return "\n\n".join(out) + "\n"


FACT_CI_FAILED = {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}


def _ci_rollup(checks: list[dict[str, Any]]) -> str:
    """passing / failing / pending from a PR's statusCheckRollup (check runs and commit statuses); "-" when it is empty."""
    if not checks:
        return "-"
    pending = False
    for check in checks:
        state = str(check.get("conclusion") or check.get("state") or "").upper()
        if state in FACT_CI_FAILED:
            return "failing"
        if check.get("status", "COMPLETED") != "COMPLETED" or state in ("", "PENDING", "EXPECTED"):
            pending = True
    return "pending" if pending else "passing"


def _pr_table(root: Path, branches: set[str]) -> tuple[dict[str, dict[str, Any]], str]:
    """The newest PR per head branch (an open one wins, a fork's PR is skipped) from one `gh pr list` call, and the CI of
    each open one from `gh pr view`; (map, note): a note, and an empty map,
    when there is no GitHub tracker, no gh or gh failed. Never raises."""
    try:
        kind, _why = tracker_kind(root)
    except ValueError as error:
        return {}, f"PR columns are '-': {error}"
    if kind != "github":
        return {}, f"PR columns are '-': the tracker is {kind}, only GitHub is read"
    if not shutil.which("gh"):
        return {}, "PR columns are '-': gh is not installed"
    try:
        done = subprocess.run(["gh", "pr", "list", "--state", "all", "--limit", "200", "--json",
                               "number,headRefName,baseRefName,state,isCrossRepository"],
                              cwd=root, capture_output=True, text=True, timeout=30)
        rows = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        rows = None
    if not isinstance(rows, list):
        return {}, "PR columns are '-': gh pr list failed"
    found: dict[str, dict[str, Any]] = {}
    for row in sorted((r for r in rows if isinstance(r, dict) and not r.get("isCrossRepository")),
                      key=lambda r: r.get("number", 0)):
        head = row.get("headRefName")
        if head not in branches:
            continue
        old = found.get(head)
        if old and old["state"] == "OPEN" and row.get("state") != "OPEN":
            continue
        found[head] = {"pr": f"#{row.get('number')} ({row.get('baseRefName')}, {str(row.get('state')).lower()})",
                       "state": str(row.get("state")), "number": row.get("number"), "ci": "-"}
    for pr in found.values():  # the CI rollup is read only for the open PRs of the listed branches
        if pr["state"] != "OPEN":
            continue
        try:
            view = subprocess.run(["gh", "pr", "view", str(pr["number"]), "--json", "statusCheckRollup"],
                                  cwd=root, capture_output=True, text=True, timeout=30)
            checks = json.loads(view.stdout).get("statusCheckRollup") if view.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
            checks = None
        pr["ci"] = _ci_rollup(checks or []) if checks is not None else "-"
    return found, ""


def _worktrees(root: Path) -> list[dict[str, str]]:
    out, _err = _git_out(root, "worktree", "list", "--porcelain")
    trees: list[dict[str, str]] = []
    for block in (out or "").split("\n\n"):
        fields = dict((line.split(" ", 1) + [""])[:2] for line in block.splitlines() if line)
        if "worktree" in fields and "bare" not in fields and "prunable" not in fields:
            trees.append({"path": fields["worktree"], "head": fields.get("HEAD", "")[:7],
                          "branch": fields.get("branch", "").removeprefix("refs/heads/")})
    return trees


def _push_state(track: str, upstream: str) -> str:
    if not upstream:
        return "no upstream"
    if track == "[gone]":
        return "upstream gone"
    ahead = re.search(r"ahead (\d+)", track)
    behind = re.search(r"behind (\d+)", track)
    parts = ([f"ahead {ahead.group(1)}"] if ahead else []) + ([f"behind {behind.group(1)}"] if behind else [])
    return ", ".join(parts) or "pushed"


def handoff_sections(root: Path, days: int = 2) -> tuple[list[str], str]:
    """The generated Markdown sections of a handoff: Branches and PRs, Working tree (per worktree) and a Checks
    placeholder. Branches: every worktree's, plus local branches with no upstream or ahead of it whose last commit is at
    most `days` days old. PR columns need a GitHub tracker and gh; without them they say "-" and a note line follows."""
    refs, err = _git_out(root, "for-each-ref", "refs/heads", "--format=%(refname:short)%00%(objectname:short)%00"
                         "%(upstream:short)%00%(upstream:track)%00%(committerdate:unix)")
    if refs is None:
        return [], f"could not read branches: {err}"
    trees = _worktrees(root)
    by_branch = {t["branch"]: t["path"] for t in trees if t["branch"]}
    since = datetime.now().timestamp() - days * 86400
    rows: list[tuple[str, str, str, str]] = []
    for line in refs.splitlines():
        name, sha, upstream, track, stamp = (line.split("\0") + [""] * 5)[:5]
        recent = stamp.isdigit() and int(stamp) >= since
        if name in by_branch or (recent and (not upstream or "ahead" in track)):
            rows.append((name, sha, by_branch.get(name, "-"), _push_state(track, upstream)))
    rows += [("(detached)", t["head"], t["path"], "-") for t in trees if not t["branch"]]
    prs, note = _pr_table(root, {r[0] for r in rows})
    out = ["## Branches and PRs", "", "| Branch @ commit | Worktree | Pushed | PR (base, state) | CI |", "|---|---|---|---|---|"]
    for name, sha, path, pushed in sorted(rows, key=lambda r: (r[2] == "-", r[0])):
        pr = prs.get(name, {"pr": "-", "ci": "-"})
        shown = name.replace("|", "\\|")
        out.append(f"| {shown} @ {sha} | {path} | {pushed} | {pr['pr']} | {pr['ci']} |")
    if note:
        out += ["", f"Note: {note}."]
    out += ["", "## Working tree", "", "| Worktree | State |", "|---|---|"]
    for tree in trees:
        raw, _err = _git_bytes(Path(tree["path"]), "status", "--porcelain=v1", "-z", "--untracked-files=all")
        count = len(_parse_porcelain_z(raw)) if raw is not None else None
        out.append(f"| {tree['path']} | {'unreadable' if count is None else 'clean' if not count else f'{count} changed or untracked files'} |")
    out += ["", "## Checks", "", "- `<command>` — <passed | failed (exit code)>: replace this line with the checks you ran in "
            "this session; tests are not discoverable from Git"]
    return out, ""


TRACKER = "config/tracker.json"
TRACKER_KINDS = ("auto", "github", "gitlab", "none")
TRACKER_CREATE = ("ask", "never")


def tracker_config(root: Path) -> dict[str, Any]:
    """config/tracker.json with its defaults: kind (auto, github, gitlab, none), create (ask: an agent may propose an
    issue and creates it only on the user's yes; never: it does not propose one) and the limits of `archive`:
    archive_after_days (7) and archive_keep_newest (15), whole numbers from 0. Raises ValueError when invalid."""
    path = root / TRACKER
    config: dict[str, Any] = {"kind": "auto", "create": "ask", "archive_after_days": 7, "archive_keep_newest": 15}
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
    for key in ("archive_after_days", "archive_keep_newest"):
        if type(config[key]) is not int or config[key] < 0:
            raise ValueError(f"{TRACKER}: {key} must be a whole number from 0, not {config[key]!r}")
    if "queue_label" in config and not isinstance(config["queue_label"], str):
        raise ValueError(f"{TRACKER}: queue_label must be a string")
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


def tracker_json(root: Path, cmd: list[str], limit: int = 0) -> Any:
    """The JSON a gh or glab command prints. Raises RuntimeError when the tool is missing, fails or prints no JSON, or
    when it printed limit rows or more (limit > 0): the list may then be cut, and one page is all that is read."""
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
    if limit and isinstance(rows, list) and len(rows) >= limit:
        raise RuntimeError(f"list may be truncated (limit {limit})")
    return rows


def tracker_issues(root: Path, kind: str, closed_since: str | None = None) -> list[dict[str, Any]]:
    """Open issues, or those closed on or after closed_since (YYYY-MM-DD), as dicts with number, title, labels, date
    (updated, or closed) and url. Raises RuntimeError when the tool is missing or fails."""
    if kind == "github":
        fields = "number,title,labels,updatedAt,closedAt,url"
        cmd = ["gh", "issue", "list", "--limit", "200", "--json", fields, "--state", "closed" if closed_since else "open"]
        cmd += ["--search", f"closed:>={closed_since}"] if closed_since else []
    else:
        cmd = ["glab", "issue", "list", "--output", "json", "--per-page", "100"] + (["--closed"] if closed_since else [])
    rows = tracker_json(root, cmd, 200 if kind == "github" else 100)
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


def read_tracker(root: Path, closed_since: str | None, out: TextIO | None = None) -> tuple[str, str, list[dict[str, Any]]] | int:
    """(kind, why, issues) of the tracker, or the exit code after a # line on out (stdout) said why nothing was read, so a
    missing source is not mistaken for no issues."""
    out = out or sys.stdout
    try:
        kind, why = tracker_kind(root)
    except ValueError as error:
        print(f"# Incomplete: {error}", file=out)
        return 1
    if kind == "none":
        print(f"# Tracker: none ({why}); issues not read.", file=out)
        return 0
    try:
        return kind, why, tracker_issues(root, kind, closed_since)
    except RuntimeError as error:
        print(f"# Tracker: {kind} ({why}).\n# Incomplete: {error}; issues not read.", file=out)
        return 1


def print_issues(root: Path, closed_since: str | None, raw: bool) -> int:
    """The tracker's open issues (or those closed since a date), one per line, with # lines naming the source."""
    got = read_tracker(root, closed_since)
    if isinstance(got, int):
        return got
    kind, why, issues = got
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


# Decisions of /ap-one-by-one written onto the issue.

DECIDE_ACTIONS = ("comment", "label", "close")


def decide_commands(kind: str, number: int, action: str, text: str, label: str) -> list[list[str]]:
    """The gh or glab calls that write one decision onto issue number: a comment, a label or a close with a comment."""
    n = str(number)
    if kind == "github":
        return {"comment": [["gh", "issue", "comment", n, "--body", text]],
                "label": [["gh", "issue", "edit", n, "--add-label", label]],
                "close": [["gh", "issue", "close", n, "--comment", text]]}[action]
    return {"comment": [["glab", "issue", "note", n, "-m", text]],
            "label": [["glab", "issue", "update", n, "--label", label]],
            "close": [["glab", "issue", "note", n, "-m", text], ["glab", "issue", "close", n]]}[action]


# A gh or glab failure that says the tracker could not be reached (network, rate limit, gateway), not that the call is
# wrong: such a decision goes into the outbox of the search index (#264) instead of failing.
UNREACHABLE = re.compile(r"could not resolve host|no such host|temporary failure in name resolution|error connecting to"
                         r"|connection (?:refused|reset|timed out)|network is unreachable|timed? ?out|tls handshake"
                         r"|rate limit|\bHTTP 50[234]\b|bad gateway|service unavailable|gateway time-?out", re.I)


def tracker_call(root: Path, cmd: list[str]) -> tuple[str, str]:
    """Run one gh or glab write: ("ok", ""), ("unreachable", why) when the tool cannot be run or reach the tracker
    (OSError, timeout, a network or rate-limit message), else ("error", why)."""
    try:
        result = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        return "unreachable", f"{cmd[0]}: {error}"
    if not result.returncode:
        return "ok", ""
    output = (result.stderr or result.stdout).strip() or f"exit {result.returncode}"
    return ("unreachable" if UNREACHABLE.search(output) else "error"), f"{cmd[0]} failed: {output[-200:]}"


def public_findings(root: Path, text: str) -> str:
    """The findings of the project's ci/check_public.py on text ('' when it finds none or the project has no such script)."""
    script = root / "ci/check_public.py"
    if not script.is_file():
        return ""
    with tempfile.TemporaryDirectory() as folder:
        draft = Path(folder) / "decision.md"
        draft.write_text(text, encoding="utf-8")
        try:
            done = subprocess.run([sys.executable, "-B", str(script), str(draft)], cwd=root, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as error:
            return f"the public check did not run: {error}"
    return "" if done.returncode == 0 else (done.stdout + done.stderr).strip()[-400:] or f"exit code {done.returncode}"


def print_decide(root: Path, number: int, action: str, text: str | None, yes: bool, dry_run: bool,
                 text_file: str | None = None, force_public: bool = False) -> int:
    """Write one decision onto an issue: comment (--text is the reason), label (--text is the label; default: queue_label
    of config/tracker.json) or close (--text is the comment; needs --yes, the user's yes). --text-file FILE (- is stdin,
    utf-8) replaces --text, so the reason never passes through a shell argument. Where the project has ci/check_public.py,
    the text must pass it (exit 2) unless --force-public. Prints each call; --dry-run runs none."""
    if text_file:
        if text is not None:
            print("sessions: give --text or --text-file, not both.", file=sys.stderr)
            return 2
        try:
            text = (sys.stdin.read() if text_file == "-" else Path(text_file).read_text(encoding="utf-8")).rstrip("\n")
        except (OSError, UnicodeDecodeError) as error:
            print(f"sessions: {error}", file=sys.stderr)
            return 2
    try:
        kind, why = tracker_kind(root)
        label = text or str(tracker_config(root).get("queue_label") or "")
    except ValueError as error:
        print(f"sessions: {error}", file=sys.stderr)
        return 1
    if kind == "none":
        print(f"sessions: no tracker ({why}); nothing written.", file=sys.stderr)
        return 1
    if action == "close" and not yes:
        print("sessions: close needs --yes, the user's yes for this issue.", file=sys.stderr)
        return 2
    if action == "label" and not label:
        print(f"sessions: label needs --text LABEL or queue_label in {TRACKER}.", file=sys.stderr)
        return 2
    if action != "label" and not text:
        print(f"sessions: {action} needs --text or --text-file (the reason or the trace).", file=sys.stderr)
        return 2
    found = "" if force_public or not text else public_findings(root, text)
    if found:
        print(f"sessions: the text fails ci/check_public.py; nothing written (--force-public after the user's yes):\n{found}",
              file=sys.stderr)
        return 2
    for part, cmd in enumerate(decide_commands(kind, number, action, text or "", label)):
        print(("would run: " if dry_run else "run: ") + shlex.join(cmd))
        if dry_run:
            continue
        status, why = tracker_call(root, cmd)
        if status == "unreachable":
            print(f"sessions: {why}", file=sys.stderr)
            return queue_decision(root, number, action, text or "", label, part)
        if status == "error":
            print(f"sessions: {why}", file=sys.stderr)
            return 1
    if not dry_run:
        refresh_index_row(root, number)
    return 0


def refresh_index_row(root: Path, number: int) -> None:
    """Write-through (#264): read issue number again into the search index; a failure only warns, the next sync fixes it."""
    import search_index  # here: search_index imports this module

    if why := search_index.write_through(root, number):
        print(f"sessions: written; the index row of #{number} was not refreshed ({why}); the next sync fixes it.",
              file=sys.stderr)


def queue_decision(root: Path, number: int, action: str, text: str, label: str, sent_parts: int) -> int:
    """Keep a decision the tracker could not take in the outbox of the search index (exit 3), or exit 1 when it
    cannot be stored. sent_parts: the calls of the action that already went through (a GitLab close is two)."""
    import search_index  # here: search_index imports this module

    try:
        outbox_id = search_index.queue_write(root, f"#{number}", action, text, label, sent_parts)
    except (OSError, sqlite3.Error) as error:
        print(f"sessions: the tracker is unreachable and the outbox could not store the write: {error}", file=sys.stderr)
        return 1
    print(f"queued in the outbox: {outbox_id} #{number} {action} (the tracker is unreachable; `index` or `outbox send` sends it;"
          " sessions.py outbox lists it)")
    return 3


def print_outbox(root: Path, op: str, outbox_id: int | None, held: int | None, yes: bool) -> int:
    """outbox: list the queued tracker writes; send: send the pending ones now (a held one only with --held ID --yes);
    drop ID --yes: remove one. Exit 0 ok or nothing to do, 1 error, 2 refused (no --yes), 3 still unreachable."""
    import search_index  # here: search_index imports this module

    if (op == "drop" or held is not None) and not yes:
        print(f"sessions: {'drop' if op == 'drop' else 'send --held'} needs --yes, the user's yes.", file=sys.stderr)
        return 2
    try:
        kind = tracker_kind(root)[0] if op == "send" else ""
    except ValueError as error:
        print(f"sessions: {error}", file=sys.stderr)
        return 1
    if op == "send" and kind == "none":
        print("# Outbox: no tracker in this project; nothing to send.")
        return 0
    try:
        with search_index.open_index(root) as (con, main):
            if op == "drop":
                if not con.execute("delete from outbox where id = ?", (outbox_id,)).rowcount:
                    print(f"sessions: no outbox write {outbox_id}.", file=sys.stderr)
                    return 1
                con.commit()
                print(f"dropped outbox write {outbox_id}")
                return 0
            if op == "send":
                code, lines = search_index.send_outbox(con, main, kind, 60, fresh=False, held_id=held)
                earlier = search_index.held_lines(con, {int(m.group(1)) for line in lines if (m := re.match(r"held (\d+):", line))})
                for line in [*lines, *earlier] or ["# Outbox: nothing pending to send."]:
                    print(line)
                return code
            rows = con.execute("select * from outbox order by id").fetchall()
    except (OSError, sqlite3.Error) as error:
        print(f"sessions: the outbox could not be read: {error}", file=sys.stderr)
        return 1
    for row in rows:
        what = one_line(row["text"] if row["action"] != "label" else row["label"], 60)
        note = f" · {row['note']}" if row["note"] else ""
        print(f"{row['id']} {row['status']} {row['ref']} {row['action']} · queued {row['queued_at']} · {what}{note}")
    held_rows = sum(1 for row in rows if row["status"] == "held")
    print(f"# Outbox: {len(rows) - held_rows} pending, {held_rows} held." if rows else "# Outbox: empty.")
    return 0


# Issue progress: where the work on each open issue stands, from Git and the tracker.

# #N that is not inside a word, a URL or a path (abc#12, a-#12, a.#12, .../pull/5#12) and not the start of a longer number (#2 vs #25).
MENTION = re.compile(r"(?<![\w/&#.-])#(\d{1,7})(?!\w)")
CLOSING = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+#(\d{1,7})(?!\w)", re.I)
# A line that points at an issue without finishing it ("Refs #12", "See #12", "Part of #12").
REFERENCE_LINE = re.compile(r"^\W*(?:refs?|see(?: also)?|related(?: to)?|relates to|part of|follow-?ups? (?:of|to)|re)\b", re.I)


URL = re.compile(r"\S+://\S+")
MERGE_OF_PR = re.compile(r"\bMerge pull request #\d+ from\b")


def mentions(text: str, references: bool = True) -> set[str]:
    """The issue numbers a commit message or body names, without leading zeros. references=False skips the lines that
    only refer to an issue (Refs, See, Related, Part of), so they do not close it."""
    found: set[str] = set()
    for line in text.splitlines():
        if references or not REFERENCE_LINE.match(line):
            found.update(str(int(number)) for number in MENTION.findall(MERGE_OF_PR.sub("", URL.sub(" ", line))))
    return found


def closing_numbers(body: str, commits: list[str]) -> set[str]:
    """The issues a pull request closes: those its description names with a closing keyword (Closes #N) and those its
    commits name (not on a Refs line)."""
    found = {str(int(number)) for number in CLOSING.findall(body)}
    for message in commits:
        found |= mentions(message, references=False)
    return found


def checks_state(rollup: list[dict[str, Any]] | None) -> str:
    """green, failing, pending or no checks, from a GitHub statusCheckRollup (check runs and commit statuses)."""
    if not rollup:
        return "no checks"
    failing = pending = False
    for row in rollup:
        result = (row.get("conclusion") or row.get("state") or "").upper()
        if (row.get("status") or "COMPLETED").upper() != "COMPLETED" or result in ("", "PENDING", "EXPECTED"):
            pending = True
        elif result in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"):
            failing = True
    return "failing" if failing else "pending" if pending else "green"


def pipeline_state(status: str | None) -> str:
    """The state of checks for a GitLab pipeline status."""
    if not status:
        return "checks unknown"
    if status in ("success", "skipped"):
        return "green"
    return "failing" if status in ("failed", "canceled", "cancelled") else "pending"


def default_branch(root: Path) -> str:
    """The repository's default branch from origin/HEAD, else main."""
    head, _ = _git_out(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return head.split("/", 1)[1] if head and "/" in head else "main"


def resolve_base(root: Path, base: str | None, lazy: bool = True) -> tuple[str, str | None]:
    """(name, ref) of the branch the work is expected to reach: --base, else the project's pr_base, else the default
    branch. A plain name, given or not, is looked up as origin/<name> first, since that is what the pull request sees,
    then as it is; origin/... and refs/... names are used as they are. ref is None when no such branch exists. lazy: see
    _git_bytes."""
    name = base
    if not name:
        try:
            from preflight import resolved_pr_base  # here: only this command needs it

            name = resolved_pr_base(root)
        except (ImportError, OSError, ValueError):
            name = None
        name = name or default_branch(root)
    for ref in ([name] if name.startswith(("origin/", "refs/")) else [f"origin/{name}", name]):
        verify = ("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        if (_git_out(root, *verify) if lazy else _git_out(root, *verify, lazy=False))[0]:
            return name, ref
    return name, None


def short_branch(ref: str) -> str:
    """The branch name of refs/heads/X or refs/remotes/R/X; empty for R/HEAD."""
    name = ref.removeprefix("refs/heads/") if ref.startswith("refs/heads/") else ref.removeprefix("refs/remotes/").partition("/")[2]
    return "" if name == "HEAD" else name


Evidence = tuple[dict[str, set[str]], dict[str, set[str]], dict[str, set[str]]]  # (in base, merged into, working on)


def git_progress(root: Path, base_ref: str, wanted: set[str]) -> Evidence:
    """For the issue numbers in wanted, three maps from an issue to a set. In base: base_ref, when a commit in base
    names the issue. Merged: the branches other than base that a commit naming it came into by a merge (the commit
    is in the branch but not on its first-parent line, or is a merge commit itself). Working: the other branches with
    a commit naming it on their own line, or with its number in their name (session_guard.branch_issues) and commits
    that base lacks. A fast-forward or squash merge is not seen as a merge. Raises RuntimeError when Git fails."""
    from session_guard import branch_issues  # here: only this command needs it

    log, error = _git_out(root, "log", "--branches", "--remotes", "--format=%H%x1f%P%x1f%B%x1e")
    base, error2 = _git_out(root, "rev-list", base_ref)
    if log is None or base is None:
        raise RuntimeError(f"git: {error or error2}")
    in_base_commits = set(base.split())
    in_base: dict[str, set[str]] = {}
    commits: dict[str, tuple[bool, set[str]]] = {}  # sha -> (is a merge commit, wanted issues it names)
    for record in log.split("\x1e"):
        sha, _, rest = record.strip().partition("\x1f")
        parents, _, message = rest.partition("\x1f")
        if not sha or not (named := mentions(message) & wanted):
            continue
        if sha in in_base_commits:
            for number in named:
                in_base.setdefault(number, set()).add(base_ref)
        else:
            commits[sha] = (len(parents.split()) > 1, named)
    merged: dict[str, set[str]] = {}
    working: dict[str, set[str]] = {}
    first_parent: dict[str, set[str]] = {}
    for sha, (is_merge, named) in commits.items():
        refs, error = _git_out(root, "for-each-ref", "--contains", sha, "--format=%(refname)", "refs/heads", "refs/remotes")
        if refs is None:
            raise RuntimeError(f"git: {error}")
        for ref in sorted(refs.split()):
            if not (name := short_branch(ref)):
                continue
            if ref not in first_parent:
                line, error = _git_out(root, "rev-list", "--first-parent", ref, "--not", base_ref)
                if line is None:
                    raise RuntimeError(f"git: {error}")
                first_parent[ref] = set(line.split())
            for number in named:
                (working if sha in first_parent[ref] and not is_merge else merged).setdefault(number, set()).add(name)
    refs, error = _git_out(root, "for-each-ref", "--no-merged", base_ref, "--format=%(refname)", "refs/heads", "refs/remotes")
    if refs is None:
        raise RuntimeError(f"git: {error}")
    for name in sorted({short_branch(ref) for ref in refs.split()} - {""}):
        for number in branch_issues(name):
            if number in wanted:
                working.setdefault(number, set()).add(name)
    return in_base, merged, working


def commit_texts(rows: list[dict[str, Any]] | None) -> list[str]:
    return [f"{row.get('messageHeadline', '')}\n{row.get('messageBody', '')}" for row in rows or []]


def open_pull_requests(root: Path, kind: str) -> list[dict[str, Any]]:
    """Open pull requests (GitLab: merge requests) as dicts with number, base, closes (the issue numbers it closes) and
    checks. GitLab: only the description and the head pipeline are read. Raises RuntimeError when the tool fails."""
    found: list[dict[str, Any]] = []
    if kind == "github":
        # commits per pull request: in gh pr list they make GitHub count 100 x 100 x 100 author nodes, over its limit
        fields = "number,body,baseRefName,statusCheckRollup"
        for row in tracker_json(root, ["gh", "pr", "list", "--state", "open", "--limit", "100", "--json", fields], 100):
            commits = tracker_json(root, ["gh", "pr", "view", str(row.get("number")), "--json", "commits"]).get("commits")
            found.append({"number": row.get("number"), "base": row.get("baseRefName", ""),
                          "checks": checks_state(row.get("statusCheckRollup")),
                          "closes": closing_numbers(row.get("body") or "", commit_texts(commits))})
    else:
        for row in tracker_json(root, ["glab", "mr", "list", "--output", "json", "--per-page", "100"], 100):
            pipeline = row.get("head_pipeline") or row.get("pipeline") or {}
            found.append({"number": row.get("iid"), "base": row.get("target_branch", ""),
                          "checks": pipeline_state(pipeline.get("status")),
                          "closes": closing_numbers(row.get("description") or "", [])})
    return sorted(found, key=lambda pr: pr["number"] or 0)


def pull_request(root: Path, kind: str, number: int) -> dict[str, Any]:
    """One pull request as a dict with number, state (lower case), base, closes (description and commits) and described
    (the issues its description closes with a keyword). Raises RuntimeError."""
    if kind == "github":
        row = tracker_json(root, ["gh", "pr", "view", str(number), "--json", "number,state,baseRefName,body,commits"])
        text, messages = row.get("body") or "", commit_texts(row.get("commits"))
        state, base = row.get("state", ""), row.get("baseRefName", "")
    else:
        row = tracker_json(root, ["glab", "mr", "view", str(number), "--output", "json"])
        log = tracker_json(root, ["glab", "api", f"projects/:id/merge_requests/{number}/commits?per_page=100"], 100)
        text, messages = row.get("description") or "", [f"{c.get('title', '')}\n{c.get('message', '')}" for c in log]
        state, base = row.get("state", ""), row.get("target_branch", "")
    return {"number": number, "state": str(state).lower(), "base": base, "closes": closing_numbers(text, messages),
            "described": closing_numbers(text, [])}


def progress_state(number: str, prs: list[dict[str, Any]], evidence: Evidence, claims: dict[str, dict[str, Any]], base: str) -> str:
    """One state for an open issue; the first that applies: an open PR that closes it, a merge into a branch other than
    base, work on a branch or a claim, a commit in base while the issue is still open, else not started."""
    in_base, merged, working = evidence
    if opened := [pr for pr in prs if number in pr["closes"]]:
        return "; ".join(f"PR #{pr['number']} open ({pr['checks']})" for pr in opened)
    if number in merged:
        return f"merged into {', '.join(sorted(merged[number]))}, not in {base}"
    branches = set(working.get(number, ()))
    if claim := claims.get(number):
        branches.add(claim.get("branch") or "claimed, no branch yet")
    if branches:
        return f"in progress ({', '.join(sorted(branches))})"
    return f"merged into {base}, issue still open" if number in in_base else "not started"


def print_progress(root: Path, closed_since: str | None, base: str | None, raw: bool) -> int:
    """issues --progress: each open issue (with --closed-since: each closed one, as closed) with its state; # lines name
    the tracker, the base and anything that could not be read, so a missing source is not mistaken for no work."""
    got = read_tracker(root, closed_since)
    if isinstance(got, int):
        return got
    kind, why, issues = got
    name, ref = resolve_base(root, base)
    problems: list[str] = []
    states = {str(issue["number"]): "closed" for issue in issues}
    if not closed_since:
        prs: list[dict[str, Any]] = []
        evidence: Evidence = ({}, {}, {})
        claims: dict[str, dict[str, Any]] = {}
        try:
            prs = open_pull_requests(root, kind)
        except RuntimeError as error:
            problems.append(f"open pull requests not read ({error})")
        if ref is None:
            problems.append(f"base branch {name} not found, so commits were not read")
        else:
            try:
                evidence = git_progress(root, ref, set(states))
            except (RuntimeError, ImportError) as error:
                problems.append(f"commits and branches not read ({error})")
        try:
            from session_guard import active_claims  # here: only this command needs it

            claims = active_claims(root)
        except (ImportError, OSError, ValueError):
            problems.append("claims not read")
        states = {number: progress_state(number, prs, evidence, claims, name) for number in states}
    for issue in issues:
        labels = f" [{', '.join(issue['labels'])}]" if issue["labels"] else ""
        line = f"#{issue['number']} {issue['title']}{labels} · {states[str(issue['number'])]} · {issue['url']}"
        print(line if raw else redact(line))
    for problem in problems:
        print(f"# Incomplete: {problem}.")
    what = f"issues closed since {closed_since}" if closed_since else "open issues"
    print(f"# Tracker: {kind} ({why}); {len(issues)} {what}; progress against {name}.")
    return 1 if problems else 0


def print_closes(root: Path, base: str | None, head: str) -> int:
    """issues --closes: a `Closes #N` line, in number order, for each open issue that the commits base..head name (not
    on Refs lines), for a PR description. The # lines go to stderr so that stdout can be pasted as it is."""
    got = read_tracker(root, None, sys.stderr)
    if isinstance(got, int):
        return got
    kind, why, issues = got
    name, ref = resolve_base(root, base)
    if ref is None:
        print(f"# Incomplete: base branch {name} not found; no commits read.", file=sys.stderr)
        return 1
    log, error = _git_out(root, "log", f"{ref}..{head}", "--format=%B%x1e")
    if log is None:
        print(f"# Incomplete: git log {name}..{head}: {error}", file=sys.stderr)
        return 1
    named: set[str] = set()
    for message in log.split("\x1e"):
        named |= mentions(message, references=False)
    wanted = sorted((issue for issue in issues if str(issue["number"]) in named), key=lambda issue: issue["number"])
    for issue in wanted:
        print(f"Closes #{issue['number']}")
    print(f"# Tracker: {kind} ({why}); {len(wanted)} of {len(issues)} open issues are named by {name}..{head}.", file=sys.stderr)
    return 0


def print_check_closed(root: Path, number: int, raw: bool) -> int:
    """issues --check-closed N: after pull request N merged, the issues it names or closes that are still open."""
    got = read_tracker(root, None)
    if isinstance(got, int):
        return got
    kind, why, issues = got
    try:
        pr = pull_request(root, kind, number)
    except RuntimeError as error:
        print(f"# Tracker: {kind} ({why}).\n# Incomplete: pull request #{number} not read ({error}).")
        return 1
    if pr["state"] != "merged":
        print(f"# Tracker: {kind} ({why}); PR #{number} is {pr['state'] or 'in an unknown state'}, not merged: nothing to check yet.")
        return 1
    hint = ""
    if pr["base"] and pr["base"] != default_branch(root):
        hint = f" ({kind} closes issues only for a merge into the default branch, {default_branch(root)})"
    left = sorted((issue for issue in issues if str(issue["number"]) in pr["closes"]), key=lambda issue: issue["number"])
    for issue in left:
        source = ("closes per PR description" if str(issue["number"]) in pr["described"] else
                  "named by commits only; the description does not close it, leave open unless the work is done")
        line = f"#{issue['number']} {issue['title']} · still open after PR #{number} merged into {pr['base']}{hint} · {source} · {issue['url']}"
        print(line if raw else redact(line))
    print(f"# Tracker: {kind} ({why}); PR #{number} merged into {pr['base']}: {len(pr['closes'])} issues named, {len(left)} still open.")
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
    handoffs_parser = commands.add_parser("handoffs", help="the open, unverified, done and decision items of each dated "
                                          "handoff of every worktree and unmerged pushed branch")
    handoffs_parser.add_argument("--topic", metavar="REGEX",
                                 help="only handoffs whose file name, title or Goal match (case-insensitive)")
    issues_parser = commands.add_parser("issues", help="the open issues of the project's GitHub or GitLab tracker")
    issues_parser.add_argument("--closed-since", metavar="YYYY-MM-DD",
                               help="instead, the issues closed on or after this date")
    mode = issues_parser.add_mutually_exclusive_group()
    mode.add_argument("--progress", action="store_true",
                      help="add each issue's state from Git and the tracker (with --closed-since: closed)")
    mode.add_argument("--closes", action="store_true",
                      help="print a Closes #N line for each open issue that the commits BASE..REF name, for a PR description")
    mode.add_argument("--check-closed", type=int, metavar="PR",
                      help="after the merge of PR: the issues it names that are still open")
    issues_parser.add_argument("--base", metavar="BRANCH",
                               help="with --progress or --closes: the branch the work must reach (default: pr_base, else the default branch)")
    issues_parser.add_argument("--ref", metavar="REF", help="with --closes: the end of the range BASE..REF (default HEAD)")
    decide_parser = commands.add_parser("decide", help="write a /ap-one-by-one decision onto an issue: comment, label or close")
    decide_parser.add_argument("number", type=int, help="issue number")
    decide_parser.add_argument("--action", required=True, choices=DECIDE_ACTIONS)
    decide_parser.add_argument("--text", help="comment, close comment or label name")
    decide_parser.add_argument("--text-file", metavar="FILE", help="read the text from FILE (- is stdin, utf-8) instead of --text")
    decide_parser.add_argument("--force-public", action="store_true",
                               help="write the text although ci/check_public.py finds something (the user's yes)")
    decide_parser.add_argument("--yes", action="store_true", help="the user's yes; required to close")
    decide_parser.add_argument("--dry-run", action="store_true", help="print the tracker calls and run none")
    outbox_parser = commands.add_parser("outbox", help="tracker writes queued while the tracker was unreachable: list, send, drop")
    outbox_parser.add_argument("op", nargs="?", default="list", choices=("list", "send", "drop"))
    outbox_parser.add_argument("id", nargs="?", type=int, help="with drop: the outbox id")
    outbox_parser.add_argument("--held", type=int, metavar="ID",
                               help="with send: send this held write (its issue changed since it was queued); needs --yes")
    outbox_parser.add_argument("--yes", action="store_true", help="the user's yes; required for drop and --held")
    resume_parser = commands.add_parser("resume", help="print the Resume text of the newest or a named handoff")
    resume_parser.add_argument("file", nargs="?", help="handoff file name in docs/agent-memory/sessions/ or a path")
    facts_parser = commands.add_parser("handoff-facts", help="print deterministic Git facts and today's handoffs for /ap-handoff")
    facts_parser.add_argument("--commits", type=int, default=10, metavar="N",
                              help="number of recent commits to list (default 10; 0 omits commits)")
    facts_parser.add_argument("--days", type=int, default=2, metavar="N",
                              help="list local branches ahead of their upstream or without one if changed in the last N days (default 2)")
    facts_parser.add_argument("--write", type=Path, metavar="FILE",
                              help=f"also create the handoff FILE: the template of {HANDOFF_COMMAND} with the facts filled in; "
                                   "refuses a file that exists")
    facts_parser.add_argument("--format", choices=("markdown", "plain"), default="markdown",
                              help="markdown (default): the facts plus the ready-to-paste Branches and PRs, Working tree and "
                              "Checks sections; plain: the facts only")
    archive_parser = commands.add_parser("archive", help="move handoffs that a later one continues, that are older than "
                                         "archive_after_days of config/tracker.json, or whose issues are all closed, into "
                                         "sessions/archive/, never the newest archive_keep_newest (dry run unless --apply)")
    archive_parser.add_argument("--apply", action="store_true", help="move the files (git mv when tracked)")
    archive_parser.add_argument("--expect", metavar="ID", help="with --apply: the ID of the dry run's list the user said yes to; "
                                "nothing moves when the list is not exactly that one")
    archive_parser.add_argument("--today", metavar="YYYY-MM-DD", help="treat this date as today (default: local date)")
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
    if args.command == "decide":
        return print_decide(args.root.absolute(), args.number, args.action, args.text, args.yes, args.dry_run,
                            args.text_file, args.force_public)
    if args.command == "outbox":
        if (args.op == "drop") != (args.id is not None) or (args.held is not None and args.op != "send"):
            parser.error("outbox: drop takes an ID, list and send none; --held goes with send")
        return print_outbox(args.root.absolute(), args.op, args.id, args.held, args.yes)
    if args.command == "resume":
        text, detail = resume_text(args.root.absolute(), args.file)
        if text is None:
            print(f"sessions: {detail}", file=sys.stderr)
            return 1
        print(text if args.raw else redact(text))
        return 0
    if args.command == "archive":
        if args.today and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.today):
            parser.error("--today must be YYYY-MM-DD")
        return print_archive(args.root.absolute(), args.apply, args.today or datetime.now().strftime("%Y-%m-%d"), args.expect)
    if args.command == "handoff-facts":
        if args.commits < 0:
            parser.error("--commits must be 0 or more")
        if args.days < 0:
            parser.error("--days must be 0 or more")
        if args.write and args.format != "markdown":
            parser.error("--write needs --format markdown")
        text, detail = handoff_facts(args.root.absolute(), args.commits, args.days, args.format == "markdown")
        if text is None:
            print(f"sessions: {detail}", file=sys.stderr)
            return 1
        # Line by line: redact masks from a key marker to the end of its text, and every fact is one line. Masked as one
        # text, a commit subject that quotes such a marker took the generated sections after it.
        text = text if args.raw else "\n".join(map(redact, text.split("\n")))
        if args.write:
            try:
                template = handoff_template((args.root.absolute() / HANDOFF_COMMAND).read_text(encoding="utf-8"))
                if template is None:
                    raise ValueError("no ```markdown block")
                args.write.parent.mkdir(parents=True, exist_ok=True)
                with args.write.open("x", encoding="utf-8") as stream:   # never over a file: it may be another session's
                    stream.write(handoff_skeleton(template, text))
            except FileExistsError:
                print(f"sessions: {args.write} exists: edit it when this session wrote it, else pick another name (-2)",
                      file=sys.stderr)
                return 1
            except (OSError, ValueError) as error:
                print(f"sessions: no handoff written from {HANDOFF_COMMAND}: {error}", file=sys.stderr)
                return 1
        print(text)
        if args.write:
            print(f"wrote {args.write}: replace its <...> lines")
        return 0
    if args.command == "issues":
        if args.closed_since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.closed_since):
            parser.error("--closed-since must be YYYY-MM-DD")
        if args.closed_since and (args.closes or args.check_closed is not None):
            parser.error("--closed-since goes with --progress or alone")
        if args.base and not (args.progress or args.closes):
            parser.error("--base goes with --progress or --closes")
        if args.ref and not args.closes:
            parser.error("--ref goes with --closes")
        if args.progress:
            return print_progress(args.root.absolute(), args.closed_since, args.base, args.raw)
        if args.closes:
            return print_closes(args.root.absolute(), args.base, args.ref or "HEAD")
        if args.check_closed is not None:
            return print_check_closed(args.root.absolute(), args.check_closed, args.raw)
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
