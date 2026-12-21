#!/usr/bin/env python3
"""Local search index over this project's issues and PRs (with comments and reviews), handoffs, memory notes, commit
messages and Claude Code, Codex, OpenCode and Antigravity sessions: one ranked call instead of a search per source.

The index is a derived cache (SQLite FTS5 under ~/.cache/agent-pack/<project>/index.db, mode 600), never a source of
truth: delete it or run `index --rebuild` at any time. Every indexed text is masked by scripts/redact.py first."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import functools
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sessions
from bootstrap_claude_memory import project_slug
from redact import redact

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = 1  # a different user_version drops and rebuilds the cache
KINDS = ("issue", "pr", "comment", "review", "handoff", "note", "commit", "session")
TRACKER_KINDS = ("issue", "pr", "comment", "review")
LOCAL_KINDS = ("handoff", "note", "commit", "session")
# A reference to an issue (#12) or a GitLab merge request (!12), and a backticked path such as `scripts/sessions.py`.
ISSUE_REF = re.compile(r"(?<![\w/&#!])([#!])(\d+)\b")
PATH_REF = re.compile(r"`((?:[\w.-]+/)+[\w.-]+|[\w-]+\.[A-Za-z]{1,5})`")
SCHEMA_SQL = """
create table docs (id integer primary key, kind text not null, ref text not null, part integer not null default 0,
    thread text not null, title text not null default '', body text not null default '', state text not null default '',
    author text not null default '', created text not null default '', updated text not null default '',
    url text not null default '', source text not null default '', unique (kind, ref, part));
create index docs_source on docs (source);
create index docs_thread on docs (thread);
create virtual table docs_fts using fts5 (title, body, content='docs', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2');
create trigger docs_ai after insert on docs begin
    insert into docs_fts (rowid, title, body) values (new.id, new.title, new.body); end;
create trigger docs_ad after delete on docs begin
    insert into docs_fts (docs_fts, rowid, title, body) values ('delete', old.id, old.title, old.body);
    delete from links where src = old.id; end;
create trigger docs_au after update on docs begin
    insert into docs_fts (docs_fts, rowid, title, body) values ('delete', old.id, old.title, old.body);
    insert into docs_fts (rowid, title, body) values (new.id, new.title, new.body); end;
create table links (src integer not null, target text not null);
create index links_src on links (src);
create index links_target on links (target);
create table sync_state (key text primary key, value text not null, synced_at text not null);
create table files (path text primary key, family text not null, sig text not null);
"""
Doc = dict[str, Any]


def main_root(root: Path) -> Path:
    """The main checkout of a Git worktree, so all worktrees of a project share one index (their sessions run below
    it); the root itself outside Git."""
    common = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True)
    path = Path(common.stdout.strip())
    return path.parent if common.returncode == 0 and path.name == ".git" else root


def index_path(root: Path) -> Path:
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    # The slug is lossy (/a/b-c and /a/b/c give the same one); a hash of the path keeps projects apart.
    real = str(root.resolve())
    return cache / "agent-pack" / f"{project_slug(Path(real))}-{hashlib.sha256(real.encode()).hexdigest()[:8]}" / "index.db"


@contextlib.contextmanager
def locked(root: Path) -> Iterator[None]:
    """One process at a time per index: creation, rebuild and sync must not interleave (worktrees share it)."""
    path = index_path(root).with_name("index.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def connect(root: Path, rebuild: bool = False) -> sqlite3.Connection:
    """The project's index, created (or rebuilt on a schema change) on first use; the folder 700 and files 600."""
    path = index_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    if rebuild:
        for leftover in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
            leftover.unlink(missing_ok=True)
    con = sqlite3.connect(path, timeout=60)
    path.chmod(0o600)
    con.row_factory = sqlite3.Row
    con.execute("pragma journal_mode=wal")
    if con.execute("pragma user_version").fetchone()[0] != SCHEMA:
        with con:
            for (kind, name) in con.execute("select type, name from sqlite_master where type in ('table', 'trigger')"
                                            " and name not like 'sqlite_%' and name not like 'docs_fts_%'").fetchall():
                con.execute(f"drop {kind} if exists {name}")
            con.executescript(SCHEMA_SQL)
            con.execute(f"pragma user_version = {SCHEMA}")
    return con


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def state_get(con: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = con.execute("select value, synced_at from sync_state where key = ?", (key,)).fetchone()
    return row


def state_value(con: sqlite3.Connection, key: str) -> str:
    row = state_get(con, key)
    return str(row["value"]) if row else ""


def state_set(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute("insert into sync_state values (?, ?, ?) on conflict (key) do update set value = excluded.value,"
                " synced_at = excluded.synced_at", (key, value, now()))


def links_of(doc: Doc) -> set[str]:
    text = f"{doc.get('title', '')}\n{doc.get('body', '')}"
    found = {f"{mark}{number}" for mark, number in ISSUE_REF.findall(text)}
    found |= {"file:" + path.removeprefix("./") for path in PATH_REF.findall(text)}
    found |= {"file:" + path for path in doc.get("files", [])}
    found.discard(doc["thread"])
    return {redact(target) for target in found}


def put(con: sqlite3.Connection, doc: Doc) -> None:
    """Insert or replace one document, masked, with the issues and files it names."""
    row = {"part": 0, "title": "", "body": "", "state": "", "author": "", "created": "", "updated": "", "url": "",
           "source": "", **{k: v for k, v in doc.items() if k != "files"}}
    row.setdefault("thread", row["ref"])
    for key in ("ref", "thread", "title", "body", "state", "author", "created", "updated", "url", "source"):
        row[key] = redact(str(row[key] or ""))
    doc_id = con.execute(
        "insert into docs (kind, ref, part, thread, title, body, state, author, created, updated, url, source)"
        " values (:kind, :ref, :part, :thread, :title, :body, :state, :author, :created, :updated, :url, :source)"
        " on conflict (kind, ref, part) do update set thread = excluded.thread, title = excluded.title,"
        " body = excluded.body, state = excluded.state, author = excluded.author, created = excluded.created,"
        " updated = excluded.updated, url = excluded.url, source = excluded.source returning id", row).fetchone()[0]
    con.execute("delete from links where src = ?", (doc_id,))
    links = links_of({**row, "files": doc.get("files", [])})
    con.executemany("insert into links values (?, ?)", [(doc_id, target) for target in links])


# Tracker ---------------------------------------------------------------------------------------------------------


def json_values(text: str) -> Iterator[Any]:
    """Each item of the JSON values in text: --paginate prints one array (or object) per page, back to back."""
    decoder, position = json.JSONDecoder(), 0
    while (position := len(text) - len(text[position:].lstrip())) < len(text):
        value, position = decoder.raw_decode(text, position)
        yield from value if isinstance(value, list) else [value]


def api(root: Path, tool: str, args: list[str], timeout: int) -> list[Any]:
    cmd = [tool, "api", *args]
    try:
        done = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"{tool}: {error}") from None
    if done.returncode:
        last = (done.stderr or done.stdout).strip().splitlines()[-1:] or [f"exit {done.returncode}"]
        raise RuntimeError(f"{tool} api failed: {last[0]}")
    try:
        return list(json_values(done.stdout))
    except ValueError:
        raise RuntimeError(f"{tool} api: output is not JSON") from None


def since_arg(con: sqlite3.Connection, key: str, name: str) -> str:
    value = state_value(con, key)
    return f"&{name}={value}" if value else ""


def newest(rows: Iterable[dict[str, Any]], field: str, before: str) -> str:
    return max([before, *(str(r.get(field) or "") for r in rows)])


def number_of(url: object) -> str:
    return "#" + str(url).rstrip("/").rsplit("/", 1)[-1]


REVIEWS_QUERY = """query($owner: String!, $repo: String!, $cursor: String) { repository(owner: $owner, name: $repo) {
  pullRequests(first: 50, after: $cursor, orderBy: {field: UPDATED_AT, direction: DESC}) {
    pageInfo { hasNextPage endCursor }
    nodes { number updatedAt reviews(first: 100) { nodes { databaseId body state submittedAt url author { login } } } }
  } } }"""


def sync_github(con: sqlite3.Connection, root: Path, timeout: int) -> int:
    """Issues and PRs, their comments, inline review comments and review bodies updated since the last sync."""
    base, count = "repos/{owner}/{repo}/", 0
    order = "per_page=100&sort=updated&direction=asc"
    key = "github:issues"
    rows = api(root, "gh", ["--paginate", f"{base}issues?state=all&{order}{since_arg(con, key, 'since')}"], timeout)
    for r in rows:
        pull = r.get("pull_request")
        state = "merged" if isinstance(pull, dict) and pull.get("merged_at") else r.get("state")
        put(con, {"kind": "pr" if pull else "issue", "ref": f"#{r['number']}", "title": r.get("title"),
                  "body": r.get("body"), "state": state, "author": (r.get("user") or {}).get("login"),
                  "created": r.get("created_at"), "updated": r.get("updated_at"), "url": r.get("html_url")})
    count += len(rows)
    updates = {key: newest(rows, "updated_at", state_value(con, key))}
    for key, endpoint, kind, mark, parent in (
            ("github:comments", "issues/comments", "comment", "c", "issue_url"),
            ("github:review_comments", "pulls/comments", "review", "rc", "pull_request_url")):
        rows = api(root, "gh", ["--paginate", f"{base}{endpoint}?{order}{since_arg(con, key, 'since')}"], timeout)
        for r in rows:
            thread = number_of(r.get(parent))
            body = r.get("body") or ""
            if r.get("path"):
                body = f"`{r['path']}`: {body}"
            put(con, {"kind": kind, "ref": f"{thread}:{mark}{r.get('id')}", "thread": thread, "body": body,
                      "author": (r.get("user") or {}).get("login"), "created": r.get("created_at"),
                      "updated": r.get("updated_at"), "url": r.get("html_url")})
        count += len(rows)
        updates[key] = newest(rows, "updated_at", state_value(con, key))
    key, cursor = "github:reviews", ""
    since = state_value(con, key)
    seen = since
    # shortcut: reviews(first: 100) per PR, not paginated; upgrade trigger: a PR with more than 100 reviews.
    while True:
        args = ["graphql", "-F", "owner={owner}", "-F", "repo={repo}", "-f", f"query={REVIEWS_QUERY}"]
        page = api(root, "gh", args + (["-f", f"cursor={cursor}"] if cursor else []), timeout)
        first = page[0] if page and isinstance(page[0], dict) else {}
        if first.get("errors") or not isinstance(first.get("data"), dict):
            raise RuntimeError(f"gh api graphql: {str(first.get('errors') or 'no data')[:200]}")
        pulls = ((page[0]["data"].get("repository") or {}).get("pullRequests") or {})
        nodes = pulls.get("nodes") or []
        for pr in nodes:
            if since and str(pr.get("updatedAt") or "") < since:
                break
            seen = max(seen, str(pr.get("updatedAt") or ""))
            for review in (pr.get("reviews") or {}).get("nodes") or []:
                thread = f"#{pr.get('number')}"
                if not (review.get("body") or "").strip():  # a body cleared since the last sync
                    con.execute("delete from docs where kind = 'review' and ref = ?",
                                (f"{thread}:r{review.get('databaseId')}",))
                else:
                    put(con, {"kind": "review", "ref": f"{thread}:r{review.get('databaseId')}", "thread": thread,
                              "body": review.get("body"), "state": "", "author": (review.get("author") or {}).get("login"),
                              "created": review.get("submittedAt"), "updated": review.get("submittedAt"),
                              "url": review.get("url")})
                    count += 1
        else:
            if (pulls.get("pageInfo") or {}).get("hasNextPage"):
                cursor = pulls["pageInfo"]["endCursor"]
                continue
        break
    updates[key] = seen
    for key, value in updates.items():
        if value:
            state_set(con, key, value)
    return count


def sync_gitlab(con: sqlite3.Connection, root: Path, timeout: int) -> int:
    """Issues (#N) and merge requests (!N) updated since the last sync, with their non-system notes."""
    # shortcut: notes are fetched per updated issue or MR (one call each); upgrade trigger: a first sync that takes
    # minutes on a large GitLab project.
    count = 0
    for key, endpoint, kind, mark in (("gitlab:issues", "issues", "issue", "#"),
                                      ("gitlab:merge_requests", "merge_requests", "pr", "!")):
        query = f"projects/:id/{endpoint}?scope=all&per_page=100&order_by=updated_at&sort=asc"
        rows = api(root, "glab", ["--paginate", query + since_arg(con, key, "updated_after")], timeout)
        for r in rows:
            thread = f"{mark}{r.get('iid')}"
            state = {"opened": "open"}.get(str(r.get("state")), r.get("state"))
            put(con, {"kind": kind, "ref": thread, "title": r.get("title"), "body": r.get("description"),
                      "state": state, "author": (r.get("author") or {}).get("username"), "created": r.get("created_at"),
                      "updated": r.get("updated_at"), "url": r.get("web_url")})
            notes = api(root, "glab", ["--paginate", f"projects/:id/{endpoint}/{r.get('iid')}/notes?per_page=100"], timeout)
            con.execute("delete from docs where kind = 'comment' and thread = ?", (thread,))  # deleted notes go too
            for n in notes:
                if not n.get("system"):
                    put(con, {"kind": "comment", "ref": f"{thread}:c{n.get('id')}", "thread": thread,
                              "body": n.get("body"), "author": (n.get("author") or {}).get("username"),
                              "created": n.get("created_at"), "updated": n.get("updated_at")})
            count += 1 + len(notes)
        value = newest(rows, "updated_at", state_value(con, key))
        if value:
            state_set(con, key, value)
    return count


def sync_tracker(con: sqlite3.Connection, root: Path, timeout: int) -> str:
    """Sync the tracker and describe it for the # footer; a failure keeps the index and says how old it is."""
    try:
        kind, why = sessions.tracker_kind(root)
    except ValueError as error:
        return f"Tracker: not read ({error})."
    if kind == "none":
        return f"Tracker: none ({why})."
    try:
        with con:
            count = (sync_github if kind == "github" else sync_gitlab)(con, root, timeout)
            state_set(con, "tracker", kind)
    except RuntimeError as error:
        return f"Tracker unreachable ({error}); {tracker_age(con)}"
    return f"Tracker: {kind}, synced now ({count} updated items)."


def tracker_age(con: sqlite3.Connection) -> str:
    row = state_get(con, "tracker")
    if not row:
        return "the index has no issues or PRs yet."
    try:
        hours = (datetime.now(UTC) - datetime.fromisoformat(row["synced_at"])).total_seconds() / 3600
    except ValueError:
        return "issues and PRs come from an index of unknown age."
    age = f"{hours:.0f} h" if hours >= 1 else f"{hours * 60:.0f} min"
    return f"issues and PRs come from the index as of {row['synced_at']} ({age} old)."


# Local sources -------------------------------------------------------------------------------------------------


def signature(*paths: Path) -> str:
    parts = []
    for path in paths:
        try:
            info = path.stat()
            parts.append(f"{info.st_size}:{info.st_mtime_ns}")
        except OSError:
            parts.append("-")
    return ",".join(parts)


def file_key(path: Path) -> str:
    """A file's identity in the index: a hash, so the stored value holds no path text (a path may hold a token) and
    two paths that mask alike stay apart."""
    return "sha256:" + hashlib.sha256(str(path).encode("utf-8", "surrogateescape")).hexdigest()


class Files:
    """Signatures of the files a family of documents came from, so only changed files are read again and documents of
    files that are gone are dropped."""

    def __init__(self, con: sqlite3.Connection, family: str) -> None:
        self.con, self.family = con, family
        self.seen: set[str] = set()
        self.known = dict(con.execute("select path, sig from files where family = ?", (family,)).fetchall())
        self.changed = 0

    def stale(self, path: Path, sig: str) -> bool:
        self.seen.add(file_key(path))
        return self.known.get(file_key(path)) != sig

    def replace(self, path: Path, sig: str, docs: Callable[[], Iterable[Doc]]) -> None:
        """Replace the documents of path, unless reading it failed: then the old ones and old signature stay, so the
        next sync tries again and still reports it."""
        unreadable = len(sessions.STATUS["unreadable"])
        rows = list(docs())
        if len(sessions.STATUS["unreadable"]) > unreadable:
            return
        key = file_key(path)
        with self.con:
            self.con.execute("delete from docs where source = ?", (key,))
            for doc in rows:
                put(self.con, {**doc, "source": key})
            self.con.execute("insert into files values (?, ?, ?) on conflict (path) do update set sig = excluded.sig,"
                             " family = excluded.family", (key, self.family, sig))
        self.changed += 1

    def drop_unseen(self) -> None:
        with self.con:
            for path in set(self.known) - self.seen:
                self.con.execute("delete from docs where source = ?", (path,))
                self.con.execute("delete from files where path = ?", (path,))


def session_docs(session: sessions.Session | None) -> Iterator[Doc]:
    if session is None:
        return
    ref = f"{session.client}:{session.id}"
    for part, (stamp, role, text) in enumerate(session.messages):
        yield {"kind": "session", "ref": ref, "part": part, "title": session.title, "body": text, "author": role,
               "created": stamp}


def file_docs(reader: Callable[[Path, Path], sessions.Session | None], path: Path, root: Path) -> Iterator[Doc]:
    return session_docs(reader(path, root))


def sync_sessions(con: sqlite3.Connection, root: Path) -> int:
    """Re-read each changed session file of the four clients; unchanged files are skipped by size and mtime."""
    # shortcut: a changed transcript is read again whole, not from its last byte offset; upgrade trigger: a sync of
    # an active session that takes over a second.
    files = Files(con, "session")
    for path in sorted(f for folder in sessions.claude_folders(root) for f in folder.glob("*.jsonl")):
        if files.stale(path, sig := signature(path)):
            files.replace(path, sig, functools.partial(file_docs, sessions.claude_session, path, root))
    for path in sessions.codex_paths():
        if files.stale(path, sig := signature(path)):
            files.replace(path, sig, functools.partial(file_docs, sessions.codex_session, path, root))
    db = sessions.opencode_db()
    if db.is_file() and files.stale(db, sig := signature(db, db.with_name(db.name + "-wal"))):
        files.replace(db, sig, lambda: (doc for s in sessions.opencode_sessions(root) for doc in session_docs(s)))
    home = sessions.antigravity_home()
    history = home / "history.jsonl"
    if history.is_file() and files.stale(history, sig := signature(history, home / "cache/conversation_metadata.json")):
        files.replace(history, sig, lambda: (doc for s in sessions.antigravity_sessions(root) for doc in session_docs(s)))
    files.drop_unseen()
    return files.changed


def memory_docs(document: sessions.Session, root: Path) -> list[Doc]:
    stamp, role = (document.messages or [("", "", "")])[0][:2]
    path = document.path
    return [{"kind": document.client, "ref": document.id, "title": document.title, "created": stamp,
             "body": "\n".join(text for _, _, text in document.messages), "state": role if document.client == "note" else "",
             "url": str(path.relative_to(root)) if path.is_relative_to(root) else str(path)}]


def sync_memory(con: sqlite3.Connection, root: Path) -> int:
    """Notes (note:NAME, state = their Status) and handoffs (handoff:NAME) of docs/agent-memory, one document each."""
    files = Files(con, "memory")
    for document in sessions.memory_documents(root):
        if files.stale(document.path, sig := signature(document.path)):
            files.replace(document.path, sig, functools.partial(memory_docs, document, root))
    files.drop_unseen()
    return files.changed


def git(root: Path, *args: str) -> str | None:
    done = subprocess.run(["git", "-C", str(root), "--no-optional-locks", "-c", "core.quotepath=off", *args],
                          capture_output=True, text=True, errors="replace")
    return done.stdout if done.returncode == 0 else None


def sync_commits(con: sqlite3.Connection, root: Path) -> int:
    """Commit messages and the files they touch, from the last indexed commit to HEAD (all of HEAD's history when the
    last one is no longer its ancestor, after a branch switch or a rewrite)."""
    head = (git(root, "rev-parse", "HEAD") or "").strip()
    if not head:
        return 0
    last = state_value(con, "git:head")
    if last == head:
        return 0
    span = [f"{last}..{head}"] if last and git(root, "merge-base", "--is-ancestor", last, head) is not None else [head]
    log = git(root, "log", "--format=%x1e%H%x1f%an%x1f%aI%x1f%s%x1f%b%x1f", "--name-only", *span)
    if log is None:  # keep the indexed commits and the watermark; the next sync tries again
        print("search_index: git log failed; commits not synced", file=sys.stderr)
        return 0
    with con:
        if len(span) == 1 and span[0] == head:
            con.execute("delete from docs where kind = 'commit'")
        entries = [entry for entry in log.split("\x1e") if entry.strip()]
        for entry in entries:
            sha, author, date, subject, body, names = (entry.split("\x1f") + [""] * 6)[:6]
            put(con, {"kind": "commit", "ref": sha.strip(), "title": subject, "body": body.strip(), "author": author,
                      "created": date, "updated": date, "files": [n for n in names.split("\n") if n.strip()]})
        state_set(con, "git:head", head)
    return len(entries)


def sync_local(con: sqlite3.Connection, root: Path) -> dict[str, int]:
    sessions.STATUS.update({"unreadable": [], "malformed": 0, "searched": {}})
    return {"handoffs and notes": sync_memory(con, root), "commits": sync_commits(con, root),
            "session files": sync_sessions(con, root)}


def incomplete() -> str:
    problems = []
    if sessions.STATUS["unreadable"]:
        problems.append(f"{len(sessions.STATUS['unreadable'])} unreadable files or databases (see stderr)")
    if sessions.STATUS["malformed"]:
        problems.append(f"{sessions.STATUS['malformed']} malformed records skipped")
    return "# Incomplete: " + "; ".join(problems) + "." if problems else ""


# Queries -------------------------------------------------------------------------------------------------------


def fts_query(text: str, joiner: str, column: str = "") -> str:
    """The words and "quoted phrases" of text as an FTS5 query; words of four or more letters also match longer forms."""
    terms = []
    for phrase, word in re.findall(r'"([^"]+)"|(\w+)', text):
        if phrase.strip():
            terms.append('"' + phrase.replace('"', "") + '"')
        elif word:
            terms.append(f'"{word}"*' if len(word) >= 4 else f'"{word}"')
    query = f" {joiner} ".join(terms)
    return f"{column} : ({query})" if column and query else query


def one_line(text: str, width: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[:width - 1] + "…"


def label(con: sqlite3.Connection, row: sqlite3.Row) -> str:
    kind, ref, thread = row["kind"], row["ref"], row["thread"]
    if kind in ("issue", "pr"):
        return f"{ref} {kind} {row['state']}".strip()
    if kind in ("comment", "review"):
        parent = con.execute("select kind, state, title from docs where ref = ? and kind in ('issue', 'pr')",
                             (thread,)).fetchone()
        what = f"{parent['kind']} {parent['state']}".strip() if parent else "thread"
        return f"{thread} {what} · {kind} by {row['author'] or '?'}"
    if kind == "commit":
        return f"commit {ref[:10]}"
    if kind == "session":
        client, _, sid = ref.partition(":")
        return f"{client} session {sid[:12]} · {row['author']}"
    return ref + (f" ({row['state']})" if row["state"] else "")


def title_of(con: sqlite3.Connection, row: sqlite3.Row) -> str:
    if row["title"] or row["kind"] not in ("comment", "review"):
        return str(row["title"])
    parent = con.execute("select title from docs where ref = ? and kind in ('issue', 'pr')", (row["thread"],)).fetchone()
    return str(parent["title"]) if parent else ""


def where_of(row: sqlite3.Row) -> str:
    if row["url"]:
        return str(row["url"])
    if row["kind"] == "session":
        return f"sessions.py show {row['ref'].partition(':')[2]}"
    return ""


def print_row(con: sqlite3.Connection, row: sqlite3.Row, snippet: str) -> None:
    date = (row["updated"] or row["created"] or "")[:10] or "?"
    parts = [label(con, row), date, one_line(title_of(con, row), 70)]
    line = " · ".join(p for p in parts if p)
    if snippet:
        line += " — " + one_line(snippet, 160)
    if where := where_of(row):
        line += " · " + where
    print(line)


def search(con: sqlite3.Connection, query: str, kinds: list[str], state: str | None, since: str | None,
           column: str = "") -> tuple[list[sqlite3.Row], str]:
    """bm25-ranked matches (a title hit weighs five times a body hit): all words first, else any of them."""
    filters, params = [], []
    if kinds:
        filters.append(f"d.kind in ({', '.join('?' * len(kinds))})")
        params += kinds
    if state:
        filters.append("coalesce((select p.state from docs p where p.ref = d.thread and p.kind in ('issue', 'pr')),"
                       " d.state) = ?")
        params.append(state)
    if since:
        filters.append("coalesce(nullif(d.updated, ''), d.created) >= ?")
        params.append(since)
    sql = ("select d.*, bm25(docs_fts, 5.0, 1.0) as rank, snippet(docs_fts, 1, '[', ']', '…', 16) as snip"
           " from docs_fts join docs d on d.id = docs_fts.rowid where docs_fts match ?"
           + "".join(" and " + f for f in filters) + f" order by rank limit {MATCH_LIMIT}")
    for joiner, how in (("AND", "all words"), ("OR", "any word")):
        text = fts_query(query, joiner, column)
        if not text:
            return [], "no words to search for"
        rows = con.execute(sql, [text, *params]).fetchall()
        if rows:
            return rows, how
    return [], "no match"


MATCH_LIMIT = 5000


def best_per_thread(rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    best: dict[tuple[str, str], sqlite3.Row] = {}
    for row in rows:
        family = "tracker" if row["kind"] in TRACKER_KINDS else row["kind"]
        best.setdefault((family, row["thread"]), row)
    return list(best.values())


def footer(con: sqlite3.Connection, root: Path, tracker: str | None) -> None:
    total = con.execute("select count(*) from docs").fetchone()[0]
    print(f"# Index: {index_path(root)} ({total} documents); a derived cache: check a status on the tracker before"
          " acting on it (merge, close).")
    if tracker:
        print("# " + tracker)
    if text := incomplete():
        print(text)


def refresh(con: sqlite3.Connection, root: Path, args: argparse.Namespace, kinds: list[str]) -> str | None:
    """Sync what the query reads first: the tracker (incrementally) and the local sources, unless --no-sync."""
    if args.no_sync:
        return f"Not synced (--no-sync); {tracker_age(con)}"
    wanted = kinds or list(KINDS)
    if any(k in LOCAL_KINDS for k in wanted):
        sync_local(con, root)
    return sync_tracker(con, root, args.timeout) if any(k in TRACKER_KINDS for k in wanted) else None


def cmd_index(con: sqlite3.Connection, root: Path, args: argparse.Namespace) -> int:
    started = time.monotonic()
    counts = sync_local(con, root)
    tracker = None if args.local else sync_tracker(con, root, args.timeout)
    con.execute("pragma optimize")
    size = sum(p.stat().st_size for p in index_path(root).parent.glob("index.db*"))
    print("# Synced: " + "; ".join(f"{name} {n} read again" for name, n in counts.items())
          + f"; {time.monotonic() - started:.1f} s; {size / 1e6:.1f} MB on disk.")
    footer(con, root, tracker)
    return 1 if tracker and tracker.startswith("Tracker unreachable") else 0


def cmd_find(con: sqlite3.Connection, root: Path, args: argparse.Namespace) -> int:
    kinds = [k for k in (args.kind or "").split(",") if k]
    tracker = refresh(con, root, args, kinds)
    rows, how = search(con, args.query, kinds, args.state, args.since)
    threads = best_per_thread(rows)
    for row in threads[:args.limit]:
        print_row(con, row, row["snip"])
    shown = min(len(threads), args.limit)
    many = "the best " if len(rows) >= MATCH_LIMIT else ""
    print(f"# {len(threads)} threads match ({how}, {many}{len(rows)} documents); showing {shown}, best first.")
    footer(con, root, tracker)
    return 0


def cmd_dupes(con: sqlite3.Connection, root: Path, args: argparse.Namespace) -> int:
    tracker = refresh(con, root, args, ["issue", "pr"])
    rows, how = search(con, args.title, ["issue", "pr"], args.state, None, column="title")
    for row in rows[:args.limit]:
        print_row(con, row, "")
    print(f"# {len(rows)} issues and PRs with a similar title ({how}); showing {min(len(rows), args.limit)}, closest first.")
    footer(con, root, tracker)
    return 0


def cmd_related(con: sqlite3.Connection, root: Path, args: argparse.Namespace) -> int:
    path = Path(args.path)
    if path.is_absolute() and path.is_relative_to(root):
        path = path.relative_to(root)
    target = "file:" + str(path).removeprefix("./").rstrip("/")
    tracker = refresh(con, root, args, [])
    rows = con.execute("select distinct d.* from links l join docs d on d.id = l.src where l.target = ? or"
                       " l.target like ? escape '\\' order by coalesce(nullif(d.updated, ''), d.created) desc",
                       (target, target.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%")).fetchall()
    threads = best_per_thread(rows)
    ids = [row["id"] for row in rows if row["kind"] in ("commit", "handoff", "note", "session")]
    refs = {r[0] for chunk in range(0, len(ids), 500) for r in con.execute(
        f"select target from links where src in ({', '.join('?' * len(ids[chunk:chunk + 500]))}) and target glob '[#!]*'",
        ids[chunk:chunk + 500])}
    named = {row["thread"] for row in threads}
    tracker_rows = [r for ref in sorted(refs - named, key=lambda ref: -int(ref[1:]))
                    for r in con.execute("select * from docs where ref = ? and kind in ('issue', 'pr')", (ref,))]
    groups = (("Commits", ("commit",)), ("Issues and PRs", TRACKER_KINDS), ("Notes and handoffs", ("note", "handoff")),
              ("Sessions", ("session",)))
    for name, kinds in groups:
        found = [r for r in threads if r["kind"] in kinds] + (tracker_rows if name == "Issues and PRs" else [])
        if found:
            print(f"## {name} ({len(found)})")
            for row in found[:args.limit]:
                print_row(con, row, "")
    print(f"# {len(threads) + len(tracker_rows)} threads name {target[5:]} or are named by its commits and notes.")
    footer(con, root, tracker)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT, help="project root (default: this repository)")
    parser.add_argument("--timeout", type=int, default=60, metavar="S", help="seconds per tracker call (default 60)")
    commands = parser.add_subparsers(dest="command", required=True)
    index = commands.add_parser("index", help="sync every source into the index (incremental)")
    index.add_argument("--rebuild", action="store_true", help="delete the index and build it again")
    index.add_argument("--local", action="store_true", help="skip the tracker")
    find = commands.add_parser("find", help="bm25-ranked lines with sources, one per issue, PR, session or file")
    find.add_argument("query", help='words (all must match, else any) and "quoted phrases"')
    find.add_argument("--kind", metavar="K[,K]", help="only these kinds: " + ", ".join(KINDS))
    find.add_argument("--state", help="only threads in this state (open, closed, merged; a note's Status)")
    find.add_argument("--since", metavar="YYYY-MM-DD", help="only documents updated on or after this date")
    related = commands.add_parser("related", help="commits, issues, PRs, notes, handoffs and sessions naming a file")
    related.add_argument("path", help="a file or folder, relative to the project root")
    dupes = commands.add_parser("dupes", help="issues and PRs whose title is close to this one")
    dupes.add_argument("title")
    dupes.add_argument("--state", help="only issues and PRs in this state (open, closed, merged)")
    for sub in (find, related, dupes):
        sub.add_argument("--limit", type=int, default=10 if sub is not dupes else 5, metavar="N", help="lines to show")
        sub.add_argument("--no-sync", action="store_true", help="answer from the index without syncing first")
    args = parser.parse_args()
    kinds = [k for k in (getattr(args, "kind", None) or "").split(",") if k]
    if unknown := [k for k in kinds if k not in KINDS]:
        parser.error(f"unknown kind {', '.join(unknown)}; choose from {', '.join(KINDS)}")
    if getattr(args, "since", None) and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.since):
        parser.error("--since must be YYYY-MM-DD")
    if getattr(args, "limit", 1) < 1:
        parser.error("--limit must be 1 or more")
    os.umask(0o077)  # the database, its -wal and -shm files and the folder are the user's only
    root = main_root(args.root.absolute())
    try:
        with locked(root), contextlib.closing(connect(root, getattr(args, "rebuild", False))) as con:
            handler = {"index": cmd_index, "find": cmd_find, "related": cmd_related, "dupes": cmd_dupes}[args.command]
            return handler(con, root, args)
    except sqlite3.OperationalError as error:
        print(f"search_index: {error} (index {index_path(root)}; `index --rebuild` starts over)", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
