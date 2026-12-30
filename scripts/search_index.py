#!/usr/bin/env python3
"""Local search index over this project's issues and PRs (with comments and reviews), handoffs, memory notes, commit
messages and Claude Code, Codex, OpenCode and Antigravity sessions: one ranked call instead of a search per source.
Issues and PRs also fill issue tables (labels, assignees, project fields, links) that `tasks` filters.

The index is a derived cache (SQLite FTS5 under ~/.cache/agent-pack/<project>/index.db, mode 600), never a source of
truth: delete it or run `index --rebuild` at any time. Every indexed text is masked by scripts/redact.py first.

One table is not derived: `outbox` holds the tracker writes of `sessions.py decide` made while the tracker was
unreachable (#264), unmasked since they are sent as written. It survives a schema change and `index --rebuild` (of an index that cannot be
read the old file is kept aside as index.db.corrupt-<time>), but not deleting the index. Only `index` and
`sessions.py outbox send` send the pending rows, oldest first, never a query (find, tasks, whats-left ...), which only
says how many are queued; a row whose issue changed since it was queued, or whose issue was unknown then, is held for
the user (`sessions.py outbox`)."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import functools
import hashlib
import itertools
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sessions
from bootstrap_claude_memory import project_slug
from redact import redact

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = 5  # a different user_version drops and rebuilds the cache
KINDS = ("issue", "pr", "comment", "review", "handoff", "note", "commit", "session")
TRACKER_KINDS = ("issue", "pr", "comment", "review")
LOCAL_KINDS = ("handoff", "note", "commit", "session")
GIT_TIMEOUT = 120  # seconds for one git command; the first sync reads the whole history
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
create table issue (ref text primary key, number integer not null, kind text not null, title text not null default '',
    body text not null default '', state text not null default '', state_reason text not null default '',
    author text not null default '', milestone text not null default '', created text not null default '',
    updated text not null default '', closed_at text not null default '', comments integer not null default 0,
    last_comment_at text not null default '', url text not null default '');
create table issue_label (ref text not null, label text not null);
create table issue_assignee (ref text not null, login text not null);
create table issue_field (ref text not null, project text not null, field text not null, value text not null);
create table issue_project (ref text not null, project text not null);
create table issue_link (ref text not null, kind text not null, target text not null);
create index issue_label_ref on issue_label (ref);
create index issue_assignee_ref on issue_assignee (ref);
create index issue_field_ref on issue_field (ref);
create index issue_project_ref on issue_project (ref);
create index issue_link_ref on issue_link (ref);
create table whats_left_seen (ref text primary key, state text not null, status text,
    comments integer not null default 0);
"""
# The issue tables are keyed by ref (#N, or !N for a GitLab merge request, as docs.thread): GitLab numbers issues and
# merge requests apart. issue_link kinds: closed_by_pr, branch, parent, sub_issue.
ISSUE_CHILDREN = {"issue_label": ("label",), "issue_assignee": ("login",), "issue_link": ("kind", "target")}
# issue_field and issue_project (the boards an item is on, also without a field value) are not here:
# sync_project_fields owns them, so re-putting an issue never wipes them.
ISSUE_COLUMNS = ("ref", "number", "kind", "title", "body", "state", "state_reason", "author", "milestone", "created",
                 "updated", "closed_at", "comments", "last_comment_at", "url")
# Not part of SCHEMA_SQL: kept across a schema change and a rebuild. sent_parts: the calls of the action already sent (a
# GitLab close is a note, then the close); base_updated: the issue's updated in the index when queued ('' unknown).
OUTBOX_SQL = """create table if not exists outbox (id integer primary key autoincrement, ref text not null,
    action text not null, text text not null default '', label text not null default '', queued_at text not null,
    base_updated text not null default '', status text not null default 'pending', sent_parts integer not null default 0,
    note text not null default '')"""
OUTBOX_COLUMNS = ("id", "ref", "action", "text", "label", "queued_at", "base_updated", "status", "sent_parts", "note")
# What the tracker sync reads, each with its own last clean sync and last error (see freshness).
DATASETS = ("documents", "issues", "open_issues", "project_fields")
Doc = dict[str, Any]
Children = dict[str, list[tuple[Any, ...]]]  # child table name: its rows without ref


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
    kept: list[tuple[Any, ...]] = []
    if rebuild:
        # Copy the file and its -wal/-shm under one unique name before reading: committed outbox rows may be only in the
        # WAL, and opening a damaged database can delete it. The copies go when the outbox was read.
        aside = path.with_name(f"{path.name}.corrupt-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%f')}-{os.getpid()}")
        copies = []
        for suffix in ("", "-wal", "-shm"):
            source = path.with_name(path.name + suffix)
            if source.exists():
                copies.append(aside.with_name(aside.name + suffix))
                shutil.copy2(source, copies[-1])
                copies[-1].chmod(0o600)
        try:
            kept = saved_outbox(path)
            for copy in copies:
                copy.unlink()
        except sqlite3.Error as error:  # keep what cannot be read: the user may recover its queued writes by hand
            print(f"search_index: the outbox of the old index could not be read ({error}); the old index file is kept as"
                  f" {aside}", file=sys.stderr)
        for leftover in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
            leftover.unlink(missing_ok=True)
    con = sqlite3.connect(path, timeout=60)
    path.chmod(0o600)
    con.row_factory = sqlite3.Row
    con.create_function("fold", 1, fold, deterministic=True)
    con.execute("pragma journal_mode=wal")
    if con.execute("pragma user_version").fetchone()[0] != SCHEMA:
        with con:
            for (kind, name) in con.execute("select type, name from sqlite_master where type in ('table', 'trigger')"
                                            " and name not like 'sqlite_%' and name not like 'docs_fts_%'"
                                            " and name != 'outbox'").fetchall():
                con.execute(f"drop {kind} if exists {name}")
            con.executescript(SCHEMA_SQL)
            con.execute(f"pragma user_version = {SCHEMA}")
    with con:
        con.execute(OUTBOX_SQL)
        con.executemany(f"insert into outbox ({', '.join(OUTBOX_COLUMNS)}) values ({', '.join('?' * len(OUTBOX_COLUMNS))})",
                        kept)
    return con


def saved_outbox(path: Path) -> list[tuple[Any, ...]]:
    """The outbox rows of the index at path, read before a rebuild deletes it ([] without one); sqlite3.Error when the
    file cannot be read."""
    if not path.exists():
        return []
    with contextlib.closing(sqlite3.connect(path, timeout=60)) as old:
        if not old.execute("select 1 from sqlite_master where name = 'outbox'").fetchone():
            return []
        return old.execute(f"select {', '.join(OUTBOX_COLUMNS)} from outbox order by id").fetchall()


@contextlib.contextmanager
def open_index(root: Path) -> Iterator[tuple[sqlite3.Connection, Path]]:
    """The index of root's main checkout under its lock, for another script (sessions.py): (connection, main root)."""
    mask = os.umask(0o077)
    try:
        main = main_root(root.absolute())
        with locked(main), contextlib.closing(connect(main)) as con:
            yield con, main
    finally:
        os.umask(mask)


def fold(value: str | None) -> str | None:
    """Text without case for any script (SQLite's nocase folds only ASCII)."""
    return value.casefold() if isinstance(value, str) else value


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def state_get(con: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = con.execute("select value, synced_at from sync_state where key = ?", (key,)).fetchone()
    return row


def state_value(con: sqlite3.Connection, key: str) -> str:
    row = state_get(con, key)
    return str(row["value"]) if row else ""


def state_set(con: sqlite3.Connection, key: str, value: str, at: str = "") -> None:
    con.execute("insert into sync_state values (?, ?, ?) on conflict (key) do update set value = excluded.value,"
                " synced_at = excluded.synced_at", (key, value, at or now()))


def record_sync(con: sqlite3.Connection, datasets: tuple[str, ...], started: str, error: str = "") -> None:
    """The result of one sync for the datasets it reads, in one transaction (an open one is committed with it): a clean
    one moves their time to when it started (a change made while it ran may be missing) and clears the error; a failed
    one keeps that time and stores the error."""
    with con:
        for dataset in datasets:
            if error:
                state_set(con, f"error:{dataset}", redact(error))
            else:
                state_set(con, f"clean:{dataset}", "", started)
                con.execute("delete from sync_state where key = ?", (f"error:{dataset}",))


def field_mode(projects: list[dict[str, Any]]) -> str:
    """Names the configured projects, whatever their order or the owner's case."""
    return hashlib.sha256(json.dumps(sorted((p["owner"].casefold(), p["number"]) for p in projects)).encode()).hexdigest()


def freshness(con: sqlite3.Connection, projects: list[dict[str, Any]]) -> dict[str, dict[str, str | None]]:
    """Per dataset last_success (when its last clean sync started), last_error and error_at; null when there is none.
    Project fields read for another projects list count as never read."""
    found = {}
    for name in DATASETS:
        clean, error = state_get(con, f"clean:{name}"), state_get(con, f"error:{name}")
        if name == "project_fields" and state_value(con, "github:field_mode") != field_mode(projects):
            clean = None
        found[name] = {"last_success": clean["synced_at"] if clean else None,
                       "last_error": error["value"] if error else None, "error_at": error["synced_at"] if error else None}
    return found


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


def put_issue(con: sqlite3.Connection, row: dict[str, Any], children: Children) -> None:
    """Insert or replace one issue or PR row, masked, and replace all its labels, assignees, fields and links."""
    clean = {key: (row.get(key) or 0) if key in ("number", "comments") else redact(str(row.get(key) or ""))
             for key in ISSUE_COLUMNS}
    con.execute(f"insert or replace into issue ({', '.join(ISSUE_COLUMNS)}) values"
                f" ({', '.join(':' + key for key in ISSUE_COLUMNS)})", clean)
    for table, columns in ISSUE_CHILDREN.items():
        con.execute(f"delete from {table} where ref = ?", (clean["ref"],))
        values = {tuple(redact(str(v)) for v in value) for value in children.get(table, ())}
        con.executemany(f"insert into {table} (ref, {', '.join(columns)}) values (?{', ?' * len(columns)})",
                        [(clean["ref"], *value) for value in sorted(values)])


def tracker_settings(root: Path) -> dict[str, Any]:
    """The optional keys of config/tracker.json this index reads: projects (owner and number of each GitHub project
    whose fields are read; none: no project fields), waiting_prefix, env_prefix, sync_interval_seconds (queries
    sync the tracker at most this often), fields_interval_seconds (the same for the project fields) and stale_days (whats-left:
    days without an update after which work in progress without a claim is stale) and claims_command (whats-left: a command that
    prints the live claims as JSON, instead of the pack's registry). ValueError when invalid."""
    config = sessions.tracker_config(root)
    settings = {"projects": config.get("projects") or [], "waiting_prefix": config.get("waiting_prefix", "waiting:"),
                "env_prefix": config.get("env_prefix", "env:"),
                "sync_interval_seconds": config.get("sync_interval_seconds", 60),
                "fields_interval_seconds": config.get("fields_interval_seconds", 600),
                "stale_days": config.get("stale_days", 7), "claims_command": config.get("claims_command", "")}
    projects = settings["projects"]
    if not isinstance(projects, list) or not all(
            isinstance(p, dict) and isinstance(p.get("owner"), str) and type(p.get("number")) is int for p in projects):
        raise ValueError(f"{sessions.TRACKER}: projects must be a list of {{\"owner\": NAME, \"number\": N}}")
    for key in ("waiting_prefix", "env_prefix"):
        if not isinstance(settings[key], str) or not settings[key]:
            raise ValueError(f"{sessions.TRACKER}: {key} must be a non-empty string")
    if not isinstance(settings["claims_command"], str):
        raise ValueError(f"{sessions.TRACKER}: claims_command must be a string")
    for key in ("sync_interval_seconds", "fields_interval_seconds", "stale_days"):
        if type(settings[key]) is not int or settings[key] < 0:
            raise ValueError(f"{sessions.TRACKER}: {key} must be a whole number of 0 or more")
    return settings


# Tracker ---------------------------------------------------------------------------------------------------------


def json_values(text: str) -> Iterator[Any]:
    """Each item of the JSON values in text: --paginate prints one array (or object) per page, back to back."""
    decoder, position = json.JSONDecoder(), 0
    while (position := len(text) - len(text[position:].lstrip())) < len(text):
        value, position = decoder.raw_decode(text, position)
        yield from value if isinstance(value, list) else [value]


class Unreachable(RuntimeError):
    """The tracker could not be reached: the tool did not run or time out, or said network or rate limit."""


def failed(message: str, output: str) -> RuntimeError:
    """Unreachable when the tool's output says the tracker could not be reached, else RuntimeError."""
    return (Unreachable if sessions.UNREACHABLE.search(output) else RuntimeError)(message)


def api(root: Path, tool: str, args: list[str], timeout: int) -> list[Any]:
    cmd = [tool, "api", *args]
    try:
        done = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Unreachable(f"{tool}: {error}") from None
    if done.returncode:
        last = (done.stderr or done.stdout).strip().splitlines()[-1:] or [f"exit {done.returncode}"]
        raise failed(f"{tool} api failed: {last[0]}", done.stderr or done.stdout)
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


FIELD_VALUES = """fieldValues(first: 20) { nodes {
  ... on ProjectV2ItemFieldSingleSelectValue { name FIELD } ... on ProjectV2ItemFieldTextValue { text FIELD }
  ... on ProjectV2ItemFieldNumberValue { number FIELD } ... on ProjectV2ItemFieldDateValue { date FIELD }
  ... on ProjectV2ItemFieldIterationValue { title FIELD } } }""".replace("FIELD", "field { ... on ProjectV2FieldCommon { name } }")
# shortcut: per issue the first 20 labels and sub-issues, 10 assignees and closing PRs and 5 branches, per project
# item 20 field values; upgrade trigger: an issue or item with more.
ISSUE_NODE = """number title body state stateReason createdAt updatedAt closedAt url author { login } milestone { title }
      labels(first: 20) { nodes { name } } assignees(first: 10) { nodes { login } }
      comments(last: 1) { totalCount nodes { createdAt } }
      closedByPullRequestsReferences(first: 10, includeClosedPrs: true) { nodes { number } }
      linkedBranches(first: 5) { nodes { ref { name } } } parent { number } subIssues(first: 20) { nodes { number } }"""
ISSUES_QUERY = """query($owner: String!, $repo: String!, $cursor: String, $since: DateTime) { rateLimit { cost remaining }
  repository(owner: $owner, name: $repo) {
  issues(first: 50, after: $cursor, orderBy: {field: UPDATED_AT, direction: ASC}, filterBy: {since: $since}) {
    pageInfo { hasNextPage endCursor }
    nodes { ISSUE_NODE }
  } } }""".replace("ISSUE_NODE", ISSUE_NODE)
# One issue with the same fields, for the write-through of sessions.py decide (#264).
ISSUE_QUERY = """query($owner: String!, $repo: String!, $number: Int!) { rateLimit { cost remaining }
  repository(owner: $owner, name: $repo) { issue(number: $number) { ISSUE_NODE } } }""".replace("ISSUE_NODE", ISSUE_NODE)
OPEN_QUERY = """query($owner: String!, $repo: String!, $cursor: String) { rateLimit { cost remaining }
  repository(owner: $owner, name: $repo) { issues(states: OPEN, first: 100, after: $cursor) {
    pageInfo { hasNextPage endCursor } nodes { number } } } }"""
PROJECT_QUERY = """query($owner: String!, $repo: String!, $login: String!, $number: Int!, $cursor: String) {
  rateLimit { cost remaining } repository(owner: $owner, name: $repo) { nameWithOwner }
  repositoryOwner(login: $login) { ... on User { projectV2(number: $number) { ...P } }
    ... on Organization { projectV2(number: $number) { ...P } } } }
fragment P on ProjectV2 { items(first: 100, after: $cursor) { pageInfo { hasNextPage endCursor } nodes {
  content { ... on Issue { number repository { nameWithOwner } } ... on PullRequest { number repository { nameWithOwner } } }
  FIELD_VALUES } } }""".replace("FIELD_VALUES", FIELD_VALUES)
SCOPE_ERRORS = ("INSUFFICIENT_SCOPES", "FORBIDDEN")


class ScopeError(RuntimeError):
    """Every error of a GraphQL answer is a missing token scope or a forbidden object."""


def graphql(root: Path, args: list[str], timeout: int, usage: dict[str, Any]) -> dict[str, Any]:
    """The data of one `gh api graphql` call, its rateLimit added to usage. gh exits 1 on a GraphQL error but still
    prints the answer, so the errors are read from it: ScopeError when all are missing scopes or forbidden objects,
    else RuntimeError."""
    try:
        done = subprocess.run(["gh", "api", "graphql", *args], cwd=root, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Unreachable(f"gh: {error}") from None
    try:
        page = json.loads(done.stdout) if done.stdout.strip() else None
    except ValueError:
        page = None
    errors = page.get("errors") if isinstance(page, dict) else None
    if errors:
        if all(isinstance(e, dict) and e.get("type") in SCOPE_ERRORS for e in errors):
            raise ScopeError(f"gh api graphql: {str(errors)[:200]}")
        raise failed(f"gh api graphql: {str(errors)[:200]}", str(errors))
    if done.returncode or not isinstance(page, dict) or not isinstance(page.get("data"), dict):
        last = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["no data"]
        raise failed(f"gh api graphql: {last[0][:200]}", done.stderr or done.stdout)
    rate = page["data"].get("rateLimit") or {}
    usage.update(calls=usage["calls"] + 1, cost=usage["cost"] + int(rate.get("cost") or 0),
                 left=rate.get("remaining", usage["left"]))
    data: dict[str, Any] = page["data"]
    return data


def nodes(value: Any) -> list[dict[str, Any]]:
    """The nodes of a GraphQL connection, [] for null."""
    return [n for n in ((value or {}).get("nodes") or []) if isinstance(n, dict)]


def field_values(item: dict[str, Any]) -> list[tuple[str, str]]:
    """(field, value) of a project item's single select, text, number, date and iteration values."""
    found = []
    for value in nodes(item.get("fieldValues")):
        name = (value.get("field") or {}).get("name")
        text = next((value[k] for k in ("name", "text", "number", "date", "title") if value.get(k) is not None), None)
        if name and text is not None:
            found.append((name, str(int(text) if isinstance(text, float) and text.is_integer() else text)))
    return found


def issue_node(node: dict[str, Any]) -> tuple[dict[str, Any], Children]:
    """One issue of the GraphQL page as an issue row and its child rows (project fields come from sync_project_fields)."""
    ref = f"#{node['number']}"
    last = nodes(node.get("comments"))
    row = {"ref": ref, "number": node["number"], "kind": "issue", "title": node.get("title"), "body": node.get("body"),
           "state": str(node.get("state") or "").lower(), "state_reason": str(node.get("stateReason") or "").lower(),
           "author": (node.get("author") or {}).get("login"), "milestone": (node.get("milestone") or {}).get("title"),
           "created": node.get("createdAt"), "updated": node.get("updatedAt"), "closed_at": node.get("closedAt"),
           "comments": (node.get("comments") or {}).get("totalCount"),
           "last_comment_at": last[-1].get("createdAt") if last else "", "url": node.get("url")}
    links = [("closed_by_pr", f"#{n['number']}") for n in nodes(node.get("closedByPullRequestsReferences"))]
    links += [("branch", str((n.get("ref") or {}).get("name"))) for n in nodes(node.get("linkedBranches")) if n.get("ref")]
    links += [("parent", f"#{node['parent']['number']}")] if node.get("parent") else []
    links += [("sub_issue", f"#{n['number']}") for n in nodes(node.get("subIssues"))]
    return row, {"issue_label": [(n["name"],) for n in nodes(node.get("labels"))],
                 "issue_assignee": [(n["login"],) for n in nodes(node.get("assignees"))], "issue_link": links}


REPO_ARGS = ["-F", "owner={owner}", "-F", "repo={repo}"]


def sync_github_issues(con: sqlite3.Connection, root: Path, timeout: int, usage: dict[str, Any]) -> None:
    """The issue rows, labels, assignees and links of issues updated since the last sync, from one GraphQL query by
    update time, oldest first; each page is committed with its watermark, so a failure keeps the pages before it."""
    since, cursor = state_value(con, "github:issue_tables"), ""
    while True:
        args = [*REPO_ARGS, "-f", f"query={ISSUES_QUERY}"]
        args += (["-f", f"since={since}"] if since else []) + (["-f", f"cursor={cursor}"] if cursor else [])
        found = (graphql(root, args, timeout, usage).get("repository") or {}).get("issues") or {}
        with con:
            seen = state_value(con, "github:issue_tables")
            for node in nodes(found):
                put_issue(con, *issue_node(node))
                seen = max(seen, str(node.get("updatedAt") or ""))
            if seen:
                state_set(con, "github:issue_tables", seen)
        if not (found.get("pageInfo") or {}).get("hasNextPage"):
            return
        cursor = found["pageInfo"]["endCursor"]


def mark_gone(con: sqlite3.Connection, root: Path, timeout: int, usage: dict[str, Any]) -> None:
    """Open issues of the index that the tracker no longer lists as open (deleted, transferred, converted to a
    discussion: no update reaches the incremental query) get state gone, in the issue row and its document.
    An issue closed during this sync may read as gone for one round; the next sync corrects it."""
    numbers: set[int] = set()
    cursor = ""
    while True:
        args = [*REPO_ARGS, "-f", f"query={OPEN_QUERY}"] + (["-f", f"cursor={cursor}"] if cursor else [])
        found = (graphql(root, args, timeout, usage).get("repository") or {}).get("issues") or {}
        numbers |= {n["number"] for n in nodes(found)}
        if not (found.get("pageInfo") or {}).get("hasNextPage"):
            break
        cursor = found["pageInfo"]["endCursor"]
    with con:
        local = [r[0] for r in con.execute("select number from issue where kind = 'issue' and state = 'open'")]
        gone = [(n,) for n in local if n not in numbers]
        con.executemany("update issue set state = 'gone' where kind = 'issue' and number = ?", gone)
        con.executemany("update docs set state = 'gone' where kind = 'issue' and ref = '#' || ?", gone)


def project_fields(root: Path, timeout: int, project: dict[str, Any], usage: dict[str, Any]
                   ) -> tuple[set[str], list[tuple[str, str, str]]]:
    """(refs, (ref, field, value) rows) of every item of one project that is an issue or PR of this repository; an item
    without a field value is only in refs."""
    refs: set[str] = set()
    found: list[tuple[str, str, str]] = []
    cursor = ""
    while True:
        args = [*REPO_ARGS, "-f", f"login={project['owner']}", "-F", f"number={project['number']}",
                "-f", f"query={PROJECT_QUERY}"] + (["-f", f"cursor={cursor}"] if cursor else [])
        data = graphql(root, args, timeout, usage)
        repo = str((data.get("repository") or {}).get("nameWithOwner") or "").casefold()
        items = ((data.get("repositoryOwner") or {}).get("projectV2") or {}).get("items")
        if items is None:
            raise RuntimeError(f"project {project['owner']}/{project['number']} not found")
        for item in nodes(items):
            content = item.get("content") or {}
            if content.get("number") and str((content.get("repository") or {}).get("nameWithOwner")).casefold() == repo:
                refs.add(f"#{content['number']}")
                found += [(f"#{content['number']}", name, value) for name, value in field_values(item)]
        if not (items.get("pageInfo") or {}).get("hasNextPage"):
            return refs, found
        cursor = items["pageInfo"]["endCursor"]


def sync_project_fields(con: sqlite3.Connection, root: Path, timeout: int, projects: list[dict[str, Any]],
                        usage: dict[str, Any]) -> str:
    """issue_field and issue_project from every item of the configured projects, read whole (a board change does not update the issue).
    Without projects there are no fields. A changed projects list (the field mode) clears them first, also when the
    read then fails; a token without read:project leaves the other fields as they are. Returns a note, or ''."""
    # shortcut: every project is read whole each fields_interval_seconds (about 1 point per 100 items); upgrade
    # trigger: a board of over 5000 items (50 points a read), or a rate limit left under 1000.
    mode = field_mode(projects)
    if state_value(con, "github:field_mode") != mode:
        with con:
            con.execute("delete from issue_field")
            con.execute("delete from issue_project")
            con.execute("delete from sync_state where key = 'clean:project_fields'")
            state_set(con, "github:field_mode", mode)
    try:
        read = {f"{p['owner'].casefold()}/{p['number']}": project_fields(root, timeout, p, usage) for p in projects}
    except ScopeError as error:
        if "INSUFFICIENT_SCOPES" in str(error):
            return "project fields not read: the token lacks read:project (gh auth refresh -s read:project)"
        return f"project fields not read: access forbidden ({error})"
    except RuntimeError as error:
        return f"project fields not synced ({error})"
    with con:
        for key, (refs, rows) in read.items():
            con.execute("delete from issue_project where project = ?", (key,))
            con.executemany("insert into issue_project values (?, ?)", [(ref, key) for ref in sorted(refs)])
            con.execute("delete from issue_field where project = ?", (key,))
            con.executemany("insert into issue_field values (?, ?, ?, ?)",
                            sorted({(ref, key, redact(name), redact(value)) for ref, name, value in rows}))
    return ""


def sync_issue_tables(con: sqlite3.Connection, root: Path, timeout: int, settings: dict[str, Any], force: bool) -> str:
    """The GitHub issue tables, apart from the docs sync: a failure here leaves find and dupes their fresh documents.
    The issues are read each time; the open-issue check and the project fields only fields_interval_seconds after their
    last clean sync (always with force; the project fields also when the projects list changed), so a failed one is read
    again on the next sync. Prints the GraphQL calls and points on stderr; returns a note for the footer, or ''."""
    usage: dict[str, Any] = {"calls": 0, "cost": 0, "left": "?"}
    notes = []

    def due(dataset: str) -> bool:
        age = seconds_since(con, f"clean:{dataset}")
        failed = state_get(con, f"error:{dataset}") is not None
        return force or failed or age is None or age >= settings["fields_interval_seconds"]

    try:
        started = now()
        try:
            sync_github_issues(con, root, timeout, usage)
        except RuntimeError as error:
            notes.append(f"issue tables not synced ({error})")
        record_sync(con, ("issues",), started, "".join(notes))
        if notes:
            return notes[0]
        if due("open_issues"):
            started, note = now(), ""
            try:
                mark_gone(con, root, timeout, usage)
            except RuntimeError as error:
                note = f"open issues not synced ({error})"
            record_sync(con, ("open_issues",), started, note)
            notes.append(note)
        if due("project_fields") or state_value(con, "github:field_mode") != field_mode(settings["projects"]):
            started = now()
            note = sync_project_fields(con, root, timeout, settings["projects"], usage)
            record_sync(con, ("project_fields",), started, note)
            notes.append(note)
        return "; ".join(n for n in notes if n)
    finally:
        print(f"search_index: GitHub GraphQL issue tables: {usage['calls']} calls, {usage['cost']} points used,"
              f" {usage['left']} left", file=sys.stderr)


def rest_issue(r: dict[str, Any], kind: str, ref: str, state: object) -> tuple[dict[str, Any], Children]:
    """A PR or merge request as an issue row from the REST fields its sync already reads; GitHub PRs get their project
    fields from sync_project_fields, GitLab items none."""
    user = r.get("user") or r.get("author") or {}
    row = {"ref": ref, "number": r.get("number") or r.get("iid"), "kind": kind, "title": r.get("title"),
           "body": r.get("body") if "body" in r else r.get("description"), "state": state,
           "state_reason": r.get("state_reason"), "author": user.get("login") or user.get("username"),
           "milestone": (r.get("milestone") or {}).get("title"), "created": r.get("created_at"),
           "updated": r.get("updated_at"), "closed_at": r.get("closed_at"),
           "comments": r.get("comments") if "comments" in r else r.get("user_notes_count"),
           "url": r.get("html_url") or r.get("web_url")}
    labels = [(lab["name"] if isinstance(lab, dict) else str(lab),) for lab in r.get("labels") or []]
    assignees = [(a.get("login") or a.get("username"),) for a in r.get("assignees") or [] if isinstance(a, dict)]
    return row, {"issue_label": labels, "issue_assignee": [a for a in assignees if a[0]]}


def sync_github(con: sqlite3.Connection, root: Path, timeout: int) -> int:
    """Issues and PRs, their comments, inline review comments and review bodies updated since the last sync, and the
    issue rows of the PRs from the same REST rows (issues: sync_issue_tables)."""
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
        if pull:
            put_issue(con, *rest_issue(r, "pr", f"#{r['number']}", state))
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
    """Issues (#N) and merge requests (!N) updated since the last sync, with their non-system notes, and their issue
    rows, labels and assignees from the same REST fields (GitLab has no project fields here)."""
    # shortcut: notes are fetched per updated issue or MR (one call each); upgrade trigger: a first sync that takes
    # minutes on a large GitLab project.
    count = 0
    for key, endpoint, kind, mark in (("gitlab:issues", "issues", "issue", "#"),
                                      ("gitlab:merge_requests", "merge_requests", "pr", "!")):
        query = f"projects/:id/{endpoint}?scope=all&per_page=100&order_by=updated_at&sort=asc"
        rows = api(root, "glab", ["--paginate", query + since_arg(con, key, "updated_after")], timeout)
        for r in rows:
            count += put_gitlab_item(con, root, timeout, r, endpoint, kind, mark)
        value = newest(rows, "updated_at", state_value(con, key))
        if value:
            state_set(con, key, value)
    return count


def put_gitlab_item(con: sqlite3.Connection, root: Path, timeout: int, r: dict[str, Any], endpoint: str, kind: str,
                    mark: str) -> int:
    """One GitLab issue or merge request with its non-system notes into docs and the issue tables; the items read."""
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
    row, children = rest_issue(r, kind, thread, state)
    said = [str(n.get("created_at") or "") for n in notes if not n.get("system")]
    row.update(comments=len(said), last_comment_at=max(said, default=""))
    put_issue(con, row, children)
    return 1 + len(notes)


# Write-through and outbox (#264) -------------------------------------------------------------------------------


def refresh_issue(con: sqlite3.Connection, root: Path, kind: str, number: int, timeout: int) -> None:
    """Read one issue again from the tracker into its document and issue row (labels, assignees, links; the project
    fields stay as they are). Raises Unreachable, or RuntimeError when it cannot be read."""
    if kind == "github":
        usage: dict[str, Any] = {"calls": 0, "cost": 0, "left": "?"}
        args = [*REPO_ARGS, "-F", f"number={number}", "-f", f"query={ISSUE_QUERY}"]
        node = (graphql(root, args, timeout, usage).get("repository") or {}).get("issue")
        if not isinstance(node, dict):
            raise RuntimeError(f"#{number} not found")
        row, children = issue_node(node)
        with con:
            put(con, {"kind": "issue", "ref": row["ref"], "title": row["title"], "body": row["body"], "state": row["state"],
                      "author": row["author"], "created": row["created"], "updated": row["updated"], "url": row["url"]})
            put_issue(con, row, children)
    elif kind == "gitlab":
        found = api(root, "glab", [f"projects/:id/issues/{number}"], timeout)
        if not found or not isinstance(found[0], dict):
            raise RuntimeError(f"#{number} not found")
        with con:
            put_gitlab_item(con, root, timeout, found[0], "issues", "issue", "#")


def write_through(root: Path, number: int) -> str:
    """After a successful tracker write: refresh issue number in root's index under its lock; '' or why it failed."""
    try:
        kind = sessions.tracker_kind(root)[0]
        with open_index(root) as (con, main):
            refresh_issue(con, main, kind, number, 60)
    except (RuntimeError, ValueError, OSError, sqlite3.Error) as error:
        return str(error)
    return ""


def queue_write(root: Path, ref: str, action: str, text: str, label: str, sent_parts: int) -> int:
    """Store a tracker write that could not be sent; its outbox id. base_updated is the issue's updated in the index;
    after calls that went through (sent_parts: a GitLab close is a note, then the close) it is the issue read again, as
    the note itself changed it, or '' (held) when it cannot be read."""
    with open_index(root) as (con, main):
        if sent_parts:
            base = rebase(con, main, sessions.tracker_kind(root)[0], int(ref.lstrip("#")), 20)
        else:
            base = issue_updated(con, ref)
        with con:
            cursor = con.execute("insert into outbox (ref, action, text, label, queued_at, base_updated, sent_parts)"
                                 " values (?, ?, ?, ?, ?, ?, ?)", (ref, action, text, label, now(), base, sent_parts))
        return int(cursor.lastrowid or 0)


def rebase(con: sqlite3.Connection, root: Path, kind: str, number: int, timeout: int) -> str:
    """The issue's updated after reading it again (a write of ours changed it), or '' when it cannot be read."""
    try:
        refresh_issue(con, root, kind, number, timeout)
    except (RuntimeError, ValueError, OSError, sqlite3.Error):
        return ""
    return issue_updated(con, f"#{number}")


def issue_updated(con: sqlite3.Connection, ref: str) -> str:
    row = con.execute("select updated from issue where ref = ?", (ref,)).fetchone()
    return str(row[0]) if row else ""


def send_outbox(con: sqlite3.Connection, root: Path, kind: str, timeout: int, fresh: bool,
                held_id: int | None = None) -> tuple[int, list[str]]:
    """Send the pending outbox rows oldest first (or the held row held_id, the user's yes), through the calls of
    sessions.decide_commands. fresh: the index was just synced; else each issue is read again first. A row whose issue
    changed since it was queued (updated differs from base_updated) is held, not sent; a call the tracker refuses holds
    it too. Unreachable again: stop, the rest stays. A sent row is deleted and its issue read again.
    Returns (0 ok, 1 an error, 3 unreachable; the lines to print)."""
    where = "id = ? and status = 'held'" if held_id is not None else "status = 'pending'"
    ids = [r[0] for r in con.execute(f"select id from outbox where {where} order by id",
                                     () if held_id is None else (held_id,))]
    if held_id is not None and not ids:
        return 1, [f"outbox: no held write {held_id}"]
    code, lines = 0, list[str]()
    for outbox_id in ids:
        row = con.execute("select * from outbox where id = ?", (outbox_id,)).fetchone()  # a send before may rebase it
        ref, number = row["ref"], int(row["ref"].lstrip("#"))
        if not fresh:
            try:
                refresh_issue(con, root, kind, number, timeout)
            except Unreachable as error:
                return 3, [*lines, f"outbox: the tracker is still unreachable ({error}); {row['id']} and later stay"]
            except RuntimeError as error:
                lines.append(f"outbox {row['id']}: {ref} not read ({error}); kept")
                code = 1
                continue
        current = issue_updated(con, ref)
        if held_id is None and (not row["base_updated"] or current != row["base_updated"]):
            if row["base_updated"]:
                note = (f"{ref} changed on the tracker since it was queued (updated {row['base_updated']}, now"
                        f" {current or 'not in the index'}); the change may be this very write (a call that timed out can"
                        " still land), so check the issue before sending it again")
            else:
                note = (f"{ref} was queued without a known state of the issue, and a call that timed out can still land;"
                        " check the issue before sending it again")
            note += f"; send it with sessions.py outbox send --held {row['id']} --yes"
            with con:
                con.execute("update outbox set status = 'held', note = ? where id = ?", (note, row["id"]))
            lines.append(f"held {row['id']}: {ref} {row['action']}: {note}")
            continue
        calls = sessions.decide_commands(kind, number, row["action"], row["text"], row["label"])
        for part in range(row["sent_parts"], len(calls)):
            status, why = sessions.tracker_call(root, calls[part])
            if status == "ok":
                continue
            base = rebase(con, root, kind, number, timeout) if part > row["sent_parts"] else row["base_updated"]
            with con:  # the calls that went through changed the issue themselves
                con.execute("update outbox set sent_parts = ?, base_updated = ?, note = ?, status = ? where id = ?",
                            (part, base, why, "pending" if status == "unreachable" and held_id is None else "held",
                             row["id"]))
            if status == "unreachable":
                return 3, [*lines, f"outbox: the tracker is still unreachable ({why}); {row['id']} and later stay"]
            lines.append(f"held {row['id']}: {ref} {row['action']}: {why}; drop it or send it with --held {row['id']} --yes")
            code = 1
            break
        else:
            with con:
                con.execute("delete from outbox where id = ?", (row["id"],))
            lines.append(f"sent {row['id']}: {ref} {row['action']}")
            try:
                refresh_issue(con, root, kind, number, timeout)
            except RuntimeError as error:
                lines.append(f"outbox: the index row of {ref} was not refreshed ({error}); the next sync fixes it")
                continue
            if current and (new := issue_updated(con, ref)) != current:
                with con:  # the later writes of this issue saw it before this, our own, change
                    con.execute("update outbox set base_updated = ? where ref = ? and status = 'pending'"
                                " and base_updated = ?", (new, ref, current))
    return code, lines


def held_lines(con: sqlite3.Connection, skip: Collection[int] = ()) -> list[str]:
    """One line per held outbox row (a write waiting for the user), except the ids in skip."""
    return [f"held {r['id']}: {r['ref']} {r['action']}: {r['note']}" for r in
            con.execute("select * from outbox where status = 'held' order by id") if r["id"] not in skip]


def outbox_summary(con: sqlite3.Connection) -> str:
    """'outbox: N pending, M held' for the footer, or '' when nothing is queued."""
    left, held = (con.execute(f"select count(*) from outbox where status = '{s}'").fetchone()[0] for s in ("pending", "held"))
    return f"outbox: {left} pending, {held} held (sessions.py outbox)" if left or held else ""


def queued_note(con: sqlite3.Connection, tracker: str | None) -> str:
    """The outbox summary for a diagnostic line of a JSON query (stdout stays JSON), or '' when none or already in tracker."""
    queued = outbox_summary(con)
    return f" Queued tracker writes, not sent by a query: {queued}." if queued and "outbox:" not in (tracker or "") else ""


def flush_outbox(con: sqlite3.Connection, root: Path, kind: str, timeout: int) -> str:
    """After a successful sync of `index`: send the pending outbox rows; their lines on stderr, a note for the footer, or ''."""
    before = con.execute("select count(*) from outbox where status = 'pending'").fetchone()[0]
    if not before:
        return outbox_summary(con)
    total = con.execute("select count(*) from outbox").fetchone()[0]
    _, lines = send_outbox(con, root, kind, timeout, fresh=True)
    for line in lines:
        print(f"search_index: {line}", file=sys.stderr)
    left, held = (con.execute(f"select count(*) from outbox where status = '{s}'").fetchone()[0] for s in ("pending", "held"))
    return (f"outbox: {total - con.execute('select count(*) from outbox').fetchone()[0]} sent, {left} pending,"
            f" {held} held (sessions.py outbox)")


def sync_tracker(con: sqlite3.Connection, root: Path, timeout: int, wait: bool = False, send: bool = False) -> str:
    """Sync the tracker and describe it for the # footer; a failure keeps the index and says how old it is. With wait,
    a sync less than sync_interval_seconds after the last one is skipped. Only with send (`index`) are the queued
    writes sent; a query only says how many are queued."""
    try:
        kind, why = sessions.tracker_kind(root)
        settings = tracker_settings(root)
    except ValueError as error:
        return f"Tracker: not read ({error})."
    if kind == "none":
        return f"Tracker: none ({why})."
    age = seconds_since(con, "tracker")
    if wait and age is not None and age < settings["sync_interval_seconds"]:
        errors = [e["last_error"] for e in freshness(con, settings["projects"]).values() if e["last_error"]]
        return (f"Tracker: {kind}, synced {age:.0f} s ago; not again within sync_interval_seconds"
                f" ({settings['sync_interval_seconds']})" + "".join(f"; {e}" for e in errors) + ".")
    # GitLab's issue rows come from the same read; GitHub's from sync_issue_tables.
    datasets = ("documents",) if kind == "github" else ("documents", "issues")
    started = now()
    try:
        with con:
            count = sync_github(con, root, timeout) if kind == "github" else sync_gitlab(con, root, timeout)
            state_set(con, "tracker", kind)
            record_sync(con, datasets, started)  # last: it commits the rows and their freshness together
    except RuntimeError as error:
        record_sync(con, datasets, started, f"issues and PRs not synced ({error})")
        return f"Tracker unreachable ({error}); {tracker_age(con)}"
    note = sync_issue_tables(con, root, timeout, settings, not wait) if kind == "github" else ""
    # The issue rows are what the outbox compares with; without them fresh, it waits for the next sync.
    sent = "" if not send or note.startswith("issue tables not synced") else flush_outbox(con, root, kind, timeout)
    return (f"Tracker: {kind}, synced now ({count} updated items)" + (f"; {note}" if note else "")
            + (f"; {sent}" if sent else "") + ".")


def seconds_since(con: sqlite3.Connection, key: str) -> float | None:
    row = state_get(con, key)
    try:
        return (datetime.now(UTC) - datetime.fromisoformat(row["synced_at"])).total_seconds() if row else None
    except ValueError:
        return None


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

    def drop_unseen(self, keep: str = "") -> None:
        """Drop the documents of files not seen, except those whose signature starts with keep, when it is given."""
        with self.con:
            for path in set(self.known) - self.seen:
                if keep and self.known[path].startswith(keep):
                    continue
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
             "author": document.where,
             "url": str(path.relative_to(root)) if path.is_relative_to(root) else str(path)}]


def sync_memory(con: sqlite3.Connection, root: Path) -> int:
    """Notes (note:NAME, state = their Status) and handoffs (handoff:NAME, author = the worktree or branch it was found
    in) of docs/agent-memory, one document each; a handoff whose worktree and branch are gone is dropped, but none
    read from a pushed branch while the scan of those is incomplete."""
    files = Files(con, "memory")
    for document in sessions.memory_documents(root):
        # A handoff is keyed by its name, which stays when its newest copy moves to another place.
        key = Path(document.id) if document.client == "handoff" else document.path
        content = "\n".join([str(document.path), document.where, *(text for _, _, text in document.messages)])
        sig = hashlib.sha256(content.encode("utf-8", "surrogateescape")).hexdigest()
        if document.client == "handoff" and not document.path.is_absolute():
            sig = "branch:" + sig  # its path is a Git "ref:path"
        if files.stale(key, sig):
            files.replace(key, sig, functools.partial(memory_docs, document, root))
    files.drop_unseen(keep="branch:" if sessions.BRANCHES in sessions.STATUS["unreadable"] else "")
    return files.changed


def git(root: Path, *args: str) -> str | None:
    """The output of a git command that reads this repository, or None when it failed or took over GIT_TIMEOUT seconds.
    It never goes to the network: a partial clone would fetch missing objects (git log --name-only needs the trees, rename detection the file contents), so
    no transport is allowed, which older Git obeys too, unlike GIT_NO_LAZY_FETCH."""
    try:
        done = subprocess.run(["git", "-C", str(root), "--no-optional-locks", "-c", "core.quotepath=off", *args],
                              env={**os.environ, "GIT_ALLOW_PROTOCOL": "none"}, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace", timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        print(f"search_index: git {args[0]} did not end in {GIT_TIMEOUT} s", file=sys.stderr)
        return None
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
    log = git(root, "log", "--format=%x1e%H%x1f%an%x1f%aI%x1f%s%x1f%b%x1f", "--name-only", "--no-renames", *span)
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
    if kind == "handoff" and row["author"]:
        return f"{ref} ({row['author']})"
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


def print_row(con: sqlite3.Connection, row: sqlite3.Row, snippet: str, mark: str = "") -> None:
    date = (row["updated"] or row["created"] or "")[:10] or "?"
    parts = [label(con, row), date, one_line(title_of(con, row), 70), mark]
    line = " · ".join(p for p in parts if p)
    if snippet:
        line += " — " + one_line(snippet, 160)
    if where := where_of(row):
        line += " · " + where
    print(line)


def search(con: sqlite3.Connection, query: str, kinds: list[str], state: str | None, since: str | None,
           column: str = "", joiners: tuple[str, ...] = ("AND", "OR")) -> tuple[list[sqlite3.Row], str]:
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
    for joiner in joiners:
        how = "all words" if joiner == "AND" else "any word"
        text = fts_query(query, joiner, column)
        if not text:
            return [], "no words to search for"
        rows = con.execute(sql, [text, *params]).fetchall()
        if rows:
            return rows, how
    return [], "no match"


MATCH_LIMIT = 5000
FILL = 5  # find: with fewer threads than this that hold all words, those with any of them follow


def thread_key(row: sqlite3.Row) -> tuple[str, str]:
    return "tracker" if row["kind"] in TRACKER_KINDS else row["kind"], row["thread"]


def best_per_thread(rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    best: dict[tuple[str, str], sqlite3.Row] = {}
    for row in rows:
        best.setdefault(thread_key(row), row)
    return list(best.values())


def open_handoffs(con: sqlite3.Connection, query: str, joiner: str, since: str | None) -> list[sqlite3.Row]:
    """Handoffs outside sessions/archive/ whose Open or Unverified items match, ranked; an item is left out when every
    issue or merge request it names is closed or merged. Read from the indexed text into a temporary table."""
    closed = {r[0] for r in con.execute("select ref from docs where kind in ('issue', 'pr') and state in"
                                        " ('closed', 'merged')")}
    rows = []
    for row in con.execute("select id, body, coalesce(nullif(updated, ''), created) as day from docs where"
                           " kind = 'handoff' and url not like '%/sessions/archive/%'"):
        if since and row["day"] < since:
            continue
        sections = sessions.sections_of(row["body"])
        items = []
        for item in sections.get("Open", []) + sections.get("Unverified", []):
            refs = {f"{mark}{number}" for mark, number in ISSUE_REF.findall(item)}
            if not refs or refs - closed:
                items.append(item)
        if items:
            rows.append((row["id"], "\n".join(items)))
    con.execute("create virtual table if not exists temp.open_items using fts5 (body,"
                " tokenize='unicode61 remove_diacritics 2')")
    con.execute("delete from temp.open_items")
    con.executemany("insert into temp.open_items (rowid, body) values (?, ?)", rows)
    text = fts_query(query, joiner)
    return con.execute("select d.*, bm25(open_items) as rank, snippet(open_items, 0, '[', ']', '…', 16) as snip"
                       " from temp.open_items join docs d on d.id = open_items.rowid where open_items match ?"
                       " order by rank", (text,)).fetchall() if text else []


def find_matches(con: sqlite3.Connection, args: argparse.Namespace, kinds: list[str],
                 joiner: str) -> tuple[list[sqlite3.Row], int]:
    """The documents that hold all (AND) or any (OR) of the words and how many they are; with --open, those of open
    issues and PRs (the best one per thread, the number counts every one) and the open items of handoffs, in turn."""
    if not args.open:
        rows = search(con, args.query, kinds, args.state, args.since, joiners=(joiner,))[0]
        return rows, len(rows)
    wanted = kinds or [*TRACKER_KINDS, "handoff"]
    tracked = [k for k in wanted if k in TRACKER_KINDS]
    issues = search(con, args.query, tracked, "open", args.since, joiners=(joiner,))[0] if tracked else []
    handoffs = open_handoffs(con, args.query, joiner, args.since) if "handoff" in wanted else []
    rows = [row for pair in itertools.zip_longest(best_per_thread(issues), handoffs) for row in pair if row]
    return rows, len(issues) + len(handoffs)


def footer(con: sqlite3.Connection, root: Path, tracker: str | None) -> None:
    total = con.execute("select count(*) from docs").fetchone()[0]
    print(f"# Index: {index_path(root)} ({total} documents); a derived cache: check a status on the tracker before"
          " acting on it (merge, close).")
    if tracker:
        print("# " + tracker)
    if (queued := outbox_summary(con)) and "outbox:" not in (tracker or ""):
        print(f"# Queued tracker writes, not sent by a query: {queued}; `index` or `sessions.py outbox send` sends them.")
    if text := incomplete():
        print(text)


def refresh(con: sqlite3.Connection, root: Path, args: argparse.Namespace, kinds: list[str]) -> str | None:
    """Sync what the query reads first: the tracker (incrementally) and the local sources, unless --no-sync."""
    if args.no_sync:
        return f"Not synced (--no-sync); {tracker_age(con)}"
    wanted = kinds or list(KINDS)
    if any(k in LOCAL_KINDS for k in wanted):
        sync_local(con, root)
    return sync_tracker(con, root, args.timeout, wait=True) if any(k in TRACKER_KINDS for k in wanted) else None


def cmd_index(con: sqlite3.Connection, root: Path, args: argparse.Namespace) -> int:
    started = time.monotonic()
    counts = sync_local(con, root)
    tracker = None if args.local else sync_tracker(con, root, args.timeout, send=True)
    con.execute("pragma optimize")
    size = sum(p.stat().st_size for p in index_path(root).parent.glob("index.db*"))
    print("# Synced: " + "; ".join(f"{name} {n} read again" for name, n in counts.items())
          + f"; {time.monotonic() - started:.1f} s; {size / 1e6:.1f} MB on disk.")
    footer(con, root, tracker)
    return 1 if tracker and tracker.startswith("Tracker unreachable") else 0


def cmd_find(con: sqlite3.Connection, root: Path, args: argparse.Namespace) -> int:
    kinds = [k for k in (args.kind or "").split(",") if k]
    # --open reads the states of the tracker and the handoffs, whatever --kind names.
    tracker = refresh(con, root, args, [] if args.open else kinds)
    rows, documents = find_matches(con, args, kinds, "AND")
    threads = best_per_thread(rows)
    every = len(threads)
    if every < FILL:
        any_rows, documents = find_matches(con, args, kinds, "OR")
        seen = {thread_key(row) for row in threads}
        threads += [row for row in best_per_thread(any_rows) if thread_key(row) not in seen]
    for n, row in enumerate(threads[:args.limit]):
        print_row(con, row, row["snip"], "any word" if n >= every else "")
    shown = min(len(threads), args.limit)
    many = "the best " if documents >= MATCH_LIMIT else ""
    if not fts_query(args.query, "AND"):
        how = "no words to search for"
    elif not threads:
        how = "no match"
    elif not every:
        how = "any word"
    else:
        how = "all words" + (f": {every}, any word: {len(threads) - every} more" if len(threads) > every else "")
    print(f"# {len(threads)} threads match ({how}, {many}{documents} documents); showing {shown}, best first.")
    footer(con, root, tracker)
    return 0


def cmd_dupes(con: sqlite3.Connection, root: Path, args: argparse.Namespace) -> int:
    titles = [args.title] if args.title else []
    if args.titles_file:
        try:
            lines = (sys.stdin.read() if args.titles_file == "-" else Path(args.titles_file).read_text(encoding="utf-8")).splitlines()
        except (OSError, UnicodeDecodeError) as error:
            print(f"search_index: {error}", file=sys.stderr)
            return 2
        titles += [line.strip() for line in lines if line.strip()]
    if not titles:
        print("search_index: dupes needs a TITLE or --titles-file FILE with one title per line", file=sys.stderr)
        return 2
    tracker = refresh(con, root, args, ["issue", "pr"])
    found = [(title, *search(con, title, ["issue", "pr"], args.state, None, column="title")) for title in titles]
    if args.json:
        print(json.dumps([{"title": title, "matches": [
            {"ref": row["ref"], "kind": row["kind"], "state": row["state"], "updated": (row["updated"] or "")[:10],
             "title": row["title"], "url": row["url"] or ""} for row in rows[:args.limit]]}
            for title, rows, _ in found], indent=1, ensure_ascii=False))
        print(f"# {len(titles)} titles checked; showing at most {args.limit} each. {tracker or ''}{queued_note(con, tracker)}",
              file=sys.stderr)
        return 0
    for title, rows, how in found:
        if len(titles) > 1:
            print(f"## {one_line(title, 70)}")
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


def task_rows(con: sqlite3.Connection, args: argparse.Namespace, settings: dict[str, Any]) -> list[dict[str, Any]]:
    """The issue rows that pass every filter of `tasks`, sorted, each with its labels, assignees, fields and links."""
    where: list[str] = []
    params: list[str] = []

    def child(table: str, condition: str, *values: str) -> None:
        where.append(f"exists (select 1 from {table} c where c.ref = i.ref and {condition})")
        params.extend(values)

    for column, value in (("state", args.state), ("kind", args.kind)):
        if value != "all":
            where.append(f"i.{column} = ?")
            params.append(value)
    pairs = [("Status", args.status)] if args.status else []
    pairs += [(name.strip(), value.strip()) for name, _, value in (pair.partition("=") for pair in args.field)]
    for name, value in pairs:
        child("issue_field", "fold(c.field) = ? and fold(c.value) = ?", name.casefold(), value.casefold())
    labels = [*args.label, *(settings["waiting_prefix"] + w for w in args.waiting),
              *(settings["env_prefix"] + e for e in args.env)]
    for name in labels:
        child("issue_label", "fold(c.label) = ?", name.casefold())
    if args.assignee:
        child("issue_assignee", "fold(c.login) = ?", args.assignee.casefold())
    if args.milestone:
        where.append("fold(i.milestone) = ?")
        params.append(args.milestone.casefold())
    for column, value in (("updated", args.updated_since), ("created", args.created_since),
                          ("closed_at", args.closed_since)):
        if value:
            where.append(f"i.{column} >= ?")
            params.append(value)
    if args.text:
        where.append("i.ref in (select d.thread from docs_fts join docs d on d.id = docs_fts.rowid"
                     " where docs_fts match ?)")
        params.append(fts_query(args.text, "AND"))
    order = {"updated": "i.updated desc", "created": "i.created desc", "number": "i.number desc"}[args.sort]
    rows = con.execute("select i.* from issue i" + "".join((" where ", " and ")[n > 0] + w for n, w in enumerate(where))
                       + f" order by {order}, i.number desc", params).fetchall()
    found = []
    for row in rows:
        item = dict(row)
        ref = (row["ref"],)
        item["labels"] = [r[0] for r in con.execute("select label from issue_label where ref = ? order by label", ref)]
        item["assignees"] = [r[0] for r in con.execute("select login from issue_assignee where ref = ? order by login", ref)]
        item["fields"] = [dict(r) for r in con.execute(
            "select project, field, value from issue_field where ref = ? order by project, field", ref)]
        item["projects"] = [r[0] for r in con.execute(
            "select project from issue_project where ref = ? order by project", ref)]
        item["links"] = [dict(r) for r in con.execute(
            "select kind, target from issue_link where ref = ? order by kind, target", ref)]
        found.append(item)
    return found


def cmd_tasks(con: sqlite3.Connection, root: Path, args: argparse.Namespace) -> int:
    try:
        settings = tracker_settings(root)
    except ValueError as error:
        print(f"search_index: {error}", file=sys.stderr)
        return 2
    tracker = refresh(con, root, args, ["issue", "pr"])
    rows = task_rows(con, args, settings)
    if args.format == "json":
        shown: Any = rows[:args.limit]
        if args.meta:
            shown = {"total": len(rows), "shown": len(shown), "datasets": freshness(con, settings["projects"]), "tasks": shown}
        print(json.dumps(shown, indent=1, ensure_ascii=False))
        print(f"# {len(rows)} tasks match; showing {min(len(rows), args.limit)}. {tracker or ''}{queued_note(con, tracker)}",
              file=sys.stderr)
        return 0
    for row in rows[:args.limit]:
        status = ", ".join(f["value"] for f in row["fields"] if f["field"].casefold() == "status") or "-"
        print(" · ".join([f"{row['ref']} {row['kind']} {row['state']}", status, ", ".join(row["labels"]) or "-",
                          row["updated"][:10] or "?", one_line(row["title"], 70)]))
    print(f"# {len(rows)} tasks match; showing {min(len(rows), args.limit)}, by {args.sort} (newest first).")
    footer(con, root, tracker)
    return 0


def board_names(projects: list[dict[str, Any]]) -> list[str]:
    return sorted(f"{p['owner']}/{p['number']}" for p in projects)


def cmd_status(root: Path, worktree: Path) -> int:
    """Print the configured boards, the folder whose settings name them (the main checkout, root) and the freshness of
    each dataset as JSON; a worktree that configures other boards is named on stderr. Reads the index as it is: no sync, no index lock (a claims_command
    that whats-left runs under the lock may call it) and no new index; without one every value is null."""
    try:
        projects = tracker_settings(root)["projects"]
    except ValueError as error:
        print(f"search_index: {error}", file=sys.stderr)
        return 2
    with contextlib.suppress(ValueError):  # an invalid file in the worktree is not the one in use
        own = tracker_settings(worktree)["projects"]
        if field_mode(own) != field_mode(projects):
            print(f"search_index: {worktree} configures other boards ({', '.join(board_names(own)) or 'none'}); the "
                  f"index is shared and reads those of {root} ({', '.join(board_names(projects)) or 'none'})", file=sys.stderr)
    datasets: dict[str, dict[str, str | None]] = {
        name: {"last_success": None, "last_error": None, "error_at": None} for name in DATASETS}
    path = index_path(root)
    if path.exists():
        with contextlib.closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=60)) as con:
            con.row_factory = sqlite3.Row
            con.execute("begin")  # one snapshot: a sync or a schema rebuild may commit between two reads
            if con.execute("pragma user_version").fetchone()[0] == SCHEMA:
                datasets = freshness(con, projects)
    print(json.dumps({"index": str(path), "settings_root": str(root), "projects": board_names(projects),
                      "datasets": datasets}, indent=1, ensure_ascii=False))
    return 0


CAP = 10  # lines per block of whats-left without --full


def block(title: str, lines: list[str], full: bool) -> None:
    """One block of whats-left: its title with the count, then its lines, cut to CAP unless full; none: not printed."""
    if not lines:
        return
    print(f"## {title} ({len(lines)})")
    for line in lines if full else lines[:CAP]:
        print(line)
    if not full and len(lines) > CAP:
        print(f"… {len(lines) - CAP} more, --full")


def task_args(**filters: Any) -> argparse.Namespace:
    """The arguments task_rows reads, all unset except the filters given."""
    return argparse.Namespace(**{"state": "open", "kind": "issue", "status": None, "field": [], "label": [], "waiting": [],
                                 "env": [], "assignee": None, "milestone": None, "updated_since": None,
                                 "created_since": None, "closed_since": None, "text": None, "sort": "updated", **filters})


def status_of(row: dict[str, Any]) -> str:
    return ", ".join(f["value"] for f in row["fields"] if f["field"].casefold() == "status")


def task_line(row: dict[str, Any], extra: str = "") -> str:
    return " · ".join(filter(None, [f"{row['ref']} {status_of(row) or '-'}", extra, ", ".join(row["labels"]) or "-",
                                    row["updated"][:10] or "?", one_line(row["title"], 70)]))


def days_since(stamp: str) -> int | None:
    try:
        return (datetime.now(UTC) - datetime.fromisoformat(stamp.replace("Z", "+00:00"))).days
    except ValueError:
        return None


def live_claims(root: Path, command: str = "") -> dict[str, Any] | None:
    """The issue claims that have not ended (by number), or None when they cannot be read: from `claims_command` of
    config/tracker.json when set (its stdout is JSON: a list of issue numbers, or objects with number and alive), else from
    the pack's claim registry."""
    if command:
        try:
            done = subprocess.run(command, shell=True, cwd=root, capture_output=True, text=True, timeout=60)
            data = json.loads(done.stdout) if done.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired, ValueError):
            return None
        if not isinstance(data, list):
            return None
        claims: dict[str, Any] = {}
        for item in data:
            number = item.get("number") if isinstance(item, dict) else item
            if type(number) is int and not (isinstance(item, dict) and item.get("alive") is False):
                claims[str(number)] = item
        return claims
    try:
        from session_guard import active_claims  # here: only whats-left needs it
        return active_claims(root)
    except (ImportError, OSError, ValueError, RuntimeError):
        return None


def stale_work(con: sqlite3.Connection, root: Path, settings: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(in progress without a live claim and not updated for stale_days, Unverified items carried by two or more
    handoffs), each as lines."""
    claims = live_claims(root, settings["claims_command"])
    quiet = []
    for row in sorted(task_rows(con, task_args(status="In progress"), settings), key=lambda r: r["updated"]):
        age = days_since(row["updated"])
        if age is None or age < settings["stale_days"] or (claims is not None and str(row["number"]) in claims):
            continue
        quiet.append(task_line(row, f"{age} days" + ("" if claims is not None else ", claims not read")))
    carried: dict[str, list[Any]] = {}
    for handoff in sessions.handoffs(root, everywhere=True):
        for item in handoff["sections"].get("Unverified", []):
            seen = carried.setdefault(" ".join(item.split()).casefold(), [item, []])
            if handoff["file"] not in seen[1]:
                seen[1].append(handoff["file"])
    repeated = sorted((v for v in carried.values() if len(v[1]) >= 2), key=lambda v: -len(v[1]))
    return quiet, [f"- {len(files)} handoffs (newest {files[-1]}): {one_line(redact(text), 160)}" for text, files in repeated]


def since_last(con: sqlite3.Connection, fields_read: bool = True) -> tuple[str | None, dict[str, list[str]]]:
    """(time of the previous run or None, what changed since: new, closed, status, commented), each a list of lines.
    Without fields_read, or for an issue whose Status was never read (null), the Status is not compared."""
    row = state_get(con, "whats_left")
    old = {r["ref"]: r for r in con.execute("select * from whats_left_seen")}
    changes: dict[str, list[str]] = {"New": [], "Closed": [], "Status changed": [], "New comments": []}
    if not row:
        return None, changes
    for item in task_rows(con, task_args(state="all", sort="number"), {"waiting_prefix": "", "env_prefix": ""}):
        before, status = old.get(item["ref"]), status_of(item)
        title = f"{item['ref']} {one_line(item['title'], 70)}"
        if not before:
            changes["New"].append(f"{title} ({item['state']})")
            continue
        if before["state"] == "open" and item["state"] == "closed":
            changes["Closed"].append(title)
        if fields_read and before["status"] is not None and before["status"] != status:
            changes["Status changed"].append(f"{title}: {before['status'] or '-'} -> {status or '-'}")
        if item["comments"] > before["comments"]:
            changes["New comments"].append(f"{title}: +{item['comments'] - before['comments']}")
    return row["synced_at"], changes


def save_seen(con: sqlite3.Connection, fields_read: bool = True) -> bool:
    """Replace the snapshot that the next whats-left compares with: each issue's state, Status and comment count. False,
    and the old snapshot stays, when the index holds no issue (a sync that read none must not move the "since" time).
    Without fields_read each issue keeps the Status of the old snapshot, null when it has none."""
    rows = task_rows(con, task_args(state="all"), {"waiting_prefix": "", "env_prefix": ""})
    if not rows:
        return False
    old = {r["ref"]: r["status"] for r in con.execute("select ref, status from whats_left_seen")}
    with con:
        con.execute("delete from whats_left_seen")
        con.executemany("insert into whats_left_seen (ref, state, status, comments) values (?, ?, ?, ?)",
                        [(r["ref"], r["state"], status_of(r) if fields_read else old.get(r["ref"]), r["comments"])
                         for r in rows])
        state_set(con, "whats_left", "run")
    return True


def cmd_whats_left(con: sqlite3.Connection, root: Path, args: argparse.Namespace) -> int:
    """The tracker blocks of /ap-whats-left: waiting on the user, stale work and what changed since its previous run."""
    try:
        settings = tracker_settings(root)
    except ValueError as error:
        print(f"search_index: {error}", file=sys.stderr)
        return 2
    tracker = refresh(con, root, args, ["issue", "pr"])
    block("Waiting on you", [task_line(r) for r in task_rows(con, task_args(waiting=["user"]), settings)], args.full)
    quiet, carried = stale_work(con, root, settings)
    block(f"Stale work: in progress, no live claim, no update for {settings['stale_days']} days or more", quiet, args.full)
    block("Stale work: Unverified in two or more handoffs", carried, args.full)
    fresh = freshness(con, settings["projects"])
    failed = {name for name, entry in fresh.items() if entry["last_error"]}
    # No clean read and no error: a sync was interrupted after it cleared the fields of another projects list.
    fields_read = "project_fields" not in failed and bool(fresh["project_fields"]["last_success"] or not settings["projects"])
    previous, changes = since_last(con, fields_read)
    if previous is None:
        print("## Since last time\nfirst run, nothing to compare")
    else:
        found = [(name, lines) for name, lines in changes.items() if lines]
        if not found:
            print(f"## Since last time ({previous})\nnothing changed")
        for name, lines in found:
            block(f"Since last time ({previous}): {name.lower()}", lines, args.full)
    unread = (args.no_sync or tracker is None or tracker.startswith(("Tracker unreachable", "Tracker: not read", "Not synced"))
              or failed - {"project_fields"})
    if args.no_save:
        print("# Snapshot not updated (--no-save): the next whats-left compares with the one before this.")
    elif unread or not save_seen(con, fields_read):
        print("# Snapshot not updated: the tracker was not read or synced, or holds no issue.")
    if not fields_read:
        print("# Status changes not compared: the project fields were not read; they show after the next clean read.")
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
    find.add_argument("query", help=f'words and "quoted phrases"; all must match, and with fewer than {FILL} such'
                                    " threads those with any of them follow")
    find.add_argument("--open", action="store_true",
                      help="only open issues and PRs and handoffs whose Open or Unverified items match (an item whose"
                           " issues are all closed is left out); --kind narrows it, not with --state")
    find.add_argument("--kind", metavar="K[,K]", help="only these kinds: " + ", ".join(KINDS))
    find.add_argument("--state", help="only threads in this state (open, closed, merged; a note's Status)")
    find.add_argument("--since", metavar="YYYY-MM-DD", help="only documents updated on or after this date")
    related = commands.add_parser("related", help="commits, issues, PRs, notes, handoffs and sessions naming a file")
    related.add_argument("path", help="a file or folder, relative to the project root")
    dupes = commands.add_parser("dupes", help="issues and PRs whose title is close to this one")
    dupes.add_argument("title", nargs="?", help="a title; or use --titles-file")
    dupes.add_argument("--titles-file", metavar="FILE", help="check each line of FILE (- is stdin) as a title, in one sync")
    dupes.add_argument("--json", action="store_true", help="print JSON: per title its matches (ref, kind, state, updated, title, url)")
    dupes.add_argument("--state", help="only issues and PRs in this state (open, closed, merged)")
    tasks = commands.add_parser("tasks", help="issues and PRs filtered by state, project fields, labels and dates")
    tasks.add_argument("--state", default="open", choices=("open", "closed", "merged", "gone", "all"),
                       help="open (default), closed, merged, gone (no longer on the tracker) or all")
    tasks.add_argument("--kind", default="issue", choices=("issue", "pr", "all"), help="issue (default), pr or all")
    tasks.add_argument("--status", help="project field Status, e.g. 'In progress'")
    tasks.add_argument("--field", action="append", default=[], metavar="NAME=VALUE", help="a project field (repeatable)")
    tasks.add_argument("--label", action="append", default=[], help="a label (repeatable, all must match)")
    tasks.add_argument("--waiting", action="append", default=[], metavar="WHO", help="label waiting_prefix + WHO")
    tasks.add_argument("--env", action="append", default=[], metavar="NAME", help="label env_prefix + NAME")
    tasks.add_argument("--assignee", metavar="LOGIN")
    tasks.add_argument("--milestone", metavar="TITLE")
    for name in ("updated", "created", "closed"):
        tasks.add_argument(f"--{name}-since", metavar="YYYY-MM-DD", help=f"only those {name} on or after this date")
    tasks.add_argument("--text", help="words that the issue, its comments or reviews contain (all must match)")
    tasks.add_argument("--sort", default="updated", choices=("updated", "created", "number"))
    tasks.add_argument("--format", default="table", choices=("table", "json"))
    tasks.add_argument("--meta", action="store_true",
                       help="with --format json: an object with total, shown, datasets (as `status`) and tasks")
    commands.add_parser("status", help="JSON: the configured boards, per dataset the last clean sync and the last error; no sync, no lock")
    left = commands.add_parser("whats-left", help="waiting on you, stale work and what changed since the previous run")
    left.add_argument("--full", action="store_true", help=f"every line (default: {CAP} per block)")
    left.add_argument("--no-sync", action="store_true", help="answer from the index without syncing first")
    left.add_argument("--no-save", action="store_true", help="do not replace the snapshot the next run compares with")
    for sub in (find, related, dupes, tasks):
        sub.add_argument("--limit", type=int, default={dupes: 5, tasks: 50}.get(sub, 10), metavar="N",
                         help="lines to show")
        sub.add_argument("--no-sync", action="store_true", help="answer from the index without syncing first")
    args = parser.parse_args()
    kinds = [k for k in (args.kind or "").split(",") if k] if args.command == "find" else []
    if unknown := [k for k in kinds if k not in KINDS]:
        parser.error(f"unknown kind {', '.join(unknown)}; choose from {', '.join(KINDS)}")
    if getattr(args, "open", False):
        if args.state:
            parser.error("--open cannot be combined with --state")
        if kinds and not set(kinds) & {*TRACKER_KINDS, "handoff"}:
            parser.error("--open reads only " + ", ".join((*TRACKER_KINDS, "handoff")))
        if kinds:
            args.kind = ",".join(k for k in kinds if k in (*TRACKER_KINDS, "handoff"))
            kinds = args.kind.split(",")
    for name in ("since", "updated_since", "created_since", "closed_since"):
        if getattr(args, name, None) and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", getattr(args, name)):
            parser.error(f"--{name.replace('_', '-')} must be YYYY-MM-DD")
    if args.command == "tasks":
        if bad := [pair for pair in args.field if not all(part.strip() for part in pair.partition("=")[::2])]:
            parser.error(f"--field must be NAME=VALUE, not {bad[0]!r}")
        if args.meta and args.format != "json":
            parser.error("--meta needs --format json")
        if args.text is not None and not fts_query(args.text, "AND"):
            parser.error("--text has no words to search for")
    if getattr(args, "limit", 1) < 1:
        parser.error("--limit must be 1 or more")
    os.umask(0o077)  # the database, its -wal and -shm files and the folder are the user's only
    root = main_root(args.root.absolute())
    try:
        if args.command == "status":
            return cmd_status(root, args.root.absolute())
        with locked(root), contextlib.closing(connect(root, getattr(args, "rebuild", False))) as con:
            handler = {"index": cmd_index, "find": cmd_find, "related": cmd_related, "dupes": cmd_dupes,
                       "tasks": cmd_tasks, "whats-left": cmd_whats_left}[args.command]
            return handler(con, root, args)
    except sqlite3.OperationalError as error:
        print(f"search_index: {error} (index {index_path(root)}; `index --rebuild` starts over)", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
