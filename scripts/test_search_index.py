"""The local search index against a fixture project: Git commits, handoffs and notes, Claude Code and Codex sessions and
a fake `gh` that serves issues, PRs, comments and reviews and logs its calls."""
import contextlib
import fcntl
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import search_index
from search_index import field_values, file_key, fts_query, json_values

SCRIPT = Path(__file__).with_name("search_index.py")
SESSIONS = Path(__file__).with_name("sessions.py")
SECRET = "ghp_" + "b" * 36
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, re, sys
from pathlib import Path
data = Path(os.environ["FAKE_GH_DATA"])
with (data / "calls.log").open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
if (data / "fail").exists():
    sys.exit("error connecting to api.github.com")
args = sys.argv[2:]
if sys.argv[1] == "issue":  # a write of sessions.py decide: fail_issue_<verb> holds the error, else it changes the node
    fail = data / f"fail_issue_{args[0]}"
    if fail.exists():
        sys.exit(fail.read_text())
    clock = data / "clock"
    tick = int(clock.read_text()) + 1 if clock.exists() else 1
    clock.write_text(str(tick))
    nodes = json.loads((data / "gql_issues.json").read_text())
    for node in nodes:
        if node["number"] == int(args[1]):
            node["updatedAt"] = f"2026-12-15T10:{tick:02d}:00Z"
            if args[0] == "edit":
                node["labels"]["nodes"].append({"name": args[3]})
            elif args[0] == "close":
                node.update(state="CLOSED", stateReason="COMPLETED")
    (data / "gql_issues.json").write_text(json.dumps(nodes))
    sys.exit()
if args[0] == "graphql":
    query = next((a for a in args if a.startswith("query=")), "")
    value = lambda name: next((a.split("=", 1)[1] for a in args if a.startswith(name + "=")), "")
    cost = int((data / "cost").read_text()) if (data / "cost").exists() else 1
    rate = {"cost": cost, "remaining": 4990}
    nodes = json.loads((data / "gql_issues.json").read_text()) if (data / "gql_issues.json").exists() else []

    def page(rows, start, size, key):
        more = start + size < len(rows)
        return {"pageInfo": {"hasNextPage": more, "endCursor": str(start + size) if more else None},
                "nodes": rows[start:start + size]}

    if "projectV2(number" in query:
        if (data / "no_project_scope").exists():
            kind = "FORBIDDEN" if (data / "no_project_scope").read_text() == "forbidden" else "INSUFFICIENT_SCOPES"
            print(json.dumps({"data": None, "errors": [{"type": kind, "message": "read:project"}]}))
            sys.exit(1)
        file = data / f"project_{value('login').lower()}_{value('number')}.json"
        items = json.loads(file.read_text()) if file.exists() else []
        project = {"items": page(items, int(value("cursor") or 0), 2, "items")} if file.exists() else None
        print(json.dumps({"data": {"rateLimit": rate, "repository": {"nameWithOwner": "Example/Demo"},
                                   "repositoryOwner": {"projectV2": project}}}))
    elif "states: OPEN" in query:
        if (data / "fail_open").exists():
            sys.exit("gh: boom on the open issues")
        if (data / "open.json").exists():
            numbers = json.loads((data / "open.json").read_text())
        else:
            numbers = [n["number"] for n in nodes if n["state"] == "OPEN"]
        rows = [{"number": n} for n in numbers]
        print(json.dumps({"data": {"rateLimit": rate, "repository": {"issues": page(rows, int(value("cursor") or 0), 2, "")}}}))
    elif "issues(first" in query:
        # gql_issues.json is a flat node list served two per page, filtered by since, cursor = offset.
        if (data / "fail_cursor").exists() and value("cursor") == (data / "fail_cursor").read_text():
            sys.exit("gh: boom on a later page")
        found = [n for n in nodes if n["updatedAt"] >= value("since")]
        print(json.dumps({"data": {"rateLimit": rate, "repository": {"issues": page(found, int(value("cursor") or 0), 2, "")}}}))
    elif "issue(number" in query:
        if (data / "fail_refresh").exists():
            sys.exit((data / "fail_refresh").read_text())
        node = next((n for n in nodes if n["number"] == int(value("number"))), None)
        print(json.dumps({"data": {"rateLimit": rate, "repository": {"issue": node}}}))
    else:
        print((data / "reviews.json").read_text())
    sys.exit()
endpoint = next(a for a in args if a.startswith("repos/"))
name = endpoint.split("?")[0].removeprefix("repos/{owner}/{repo}/").replace("/", "_")
rows = json.loads((data / (name + ".json")).read_text())
since = (re.search(r"[?&]since=([^&]+)", endpoint) or [None, ""])[1]
rows = [r for r in rows if r["updated_at"] >= since]
print(json.dumps(rows[:1]))  # two pages, as --paginate prints them
print(json.dumps(rows[1:]))
'''

FAKE_GLAB = r'''#!/usr/bin/env python3
import json, os, re, sys
from pathlib import Path
data = Path(os.environ["FAKE_GH_DATA"])
with (data / "calls.log").open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
if sys.argv[1] == "issue":  # a write of sessions.py decide: fail_glab_<verb> holds the error
    fail = data / f"fail_glab_{sys.argv[2]}"
    if not fail.exists() and sys.argv[2] == "note":  # a note changes the issue, as on GitLab: updated_at moves on
        issue_file = data / f"gl_issues_{sys.argv[3]}.json"
        if issue_file.exists():
            rows = json.loads(issue_file.read_text())
            issue_file.write_text(json.dumps([{**r, "updated_at": "2026-12-20T00:00:00Z"} for r in rows]))
    sys.exit(fail.read_text() if fail.exists() else None)
endpoint = next(a for a in sys.argv[2:] if a.startswith("projects/"))
name = "gl_" + endpoint.split("?")[0].removeprefix("projects/:id/").replace("/", "_")
rows = json.loads((data / (name + ".json")).read_text())
since = (re.search(r"[?&]updated_after=([^&]+)", endpoint) or [None, ""])[1]
print(json.dumps([r for r in rows if r.get("updated_at", "") >= since]))
'''


def jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def issue(number, title, body, updated, state="open", pull=None):
    row = {"number": number, "title": title, "body": body, "state": state, "user": {"login": "ana"},
           "created_at": "2026-12-01T10:00:00Z", "updated_at": updated,
           "html_url": f"https://github.com/example/demo/issues/{number}"}
    return {**row, "pull_request": pull} if pull is not None else row


def gql_issue(number, title, updated, state="OPEN", labels=(), assignees=(), **extra):
    """One issue node as the GraphQL issue query returns it."""
    node = {"number": number, "title": title, "body": f"Body of {title}", "state": state, "stateReason": None,
            "createdAt": "2026-12-01T10:00:00Z", "updatedAt": updated, "closedAt": None,
            "url": f"https://github.com/example/demo/issues/{number}", "author": {"login": "ana"}, "milestone": None,
            "labels": {"nodes": [{"name": n} for n in labels]}, "assignees": {"nodes": [{"login": n} for n in assignees]},
            "comments": {"totalCount": 0, "nodes": []},
            "closedByPullRequestsReferences": {"nodes": []}, "linkedBranches": {"nodes": []}, "parent": None,
            "subIssues": {"nodes": []}}
    return {**node, **extra}


def board_item(number, status=None, repo="example/demo", **fields):
    """One project item as the project query returns it: its issue or PR and the Status and other field values."""
    values = [{}, {"field": {"name": "Title"}, "text": "t"}]  # {} is a value type the query does not read
    values += [{"field": {"name": "Status"}, "name": status}] if status else []
    values += [{"field": {"name": name}, "text": text} for name, text in fields.items()]
    return {"content": {"number": number, "repository": {"nameWithOwner": repo}},
            "fieldValues": {"nodes": values}}


class SearchIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()   # macOS: /var is a symlink, and a session records the real folder
        self.project, self.cache, self.data = base / "work/demo", base / "cache", base / "gh"
        self.claude, self.codex, bin_dir = base / "claude", base / "codex", base / "bin"
        for folder in (self.project, self.data, bin_dir):
            folder.mkdir(parents=True)
        (bin_dir / "gh").write_text(FAKE_GH)
        (bin_dir / "glab").write_text(FAKE_GLAB)
        for tool in ("gh", "glab"):
            (bin_dir / tool).chmod(0o755)
        self.env = {"CLAUDE_CONFIG_DIR": str(self.claude), "CODEX_HOME": str(self.codex), "HOME": str(base),
                    "XDG_DATA_HOME": str(base / "data"), "XDG_CACHE_HOME": str(self.cache), "TZ": "UTC",
                    "FAKE_GH_DATA": str(self.data), "PATH": f"{bin_dir}:/usr/bin:/bin", "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_COMMITTER_NAME": "A",
                    "GIT_COMMITTER_EMAIL": "a@example.com"}
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", "https://github.com/example/demo.git")
        memory = self.project / "docs/agent-memory"
        (memory / "sessions").mkdir(parents=True)
        (memory / "cache-policy.md").write_text("# Cache policy\n\nStatus: approved\nUpdated: 2026-12-02\n\n"
                                                "Paths: `scripts/cache.py`\n\nThe rotation cache keeps tokens a day.\n")
        self.handoff = memory / "sessions/2026-12-03-rotation.md"
        self.handoff.write_text("# Rotation handoff\n\nDate: 2026-12-03\n\n## Open\n\n- Rotation of the "
                                "refresh cache, see #7 and `scripts/cache.py`.\n")
        (self.project / "scripts").mkdir()
        (self.project / "scripts/cache.py").write_text("x = 1\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "Add the refresh cache (#7)", "-m", f"Used token={SECRET} once.")
        cwd = str(self.project)
        self.transcript = self.claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd) / "aaaa1111.jsonl"
        jsonl(self.transcript, [
            {"type": "ai-title", "aiTitle": "Cache work"},
            {"type": "user", "cwd": cwd, "timestamp": "2026-12-04T10:00:00Z",
             "message": {"role": "user", "content": "Why does the gateway timeout happen?"}},
            {"type": "assistant", "cwd": cwd, "timestamp": "2026-12-04T10:00:05Z", "message": {"content": [
                {"type": "text", "text": f"The gateway timeout comes from the proxy; key {SECRET}"},
                {"type": "tool_use", "name": "Bash", "input": {"command": "cat secret-tool-input"}}]}},
            {"type": "user", "cwd": cwd, "timestamp": "2026-12-04T10:00:06Z", "message": {"role": "user", "content": [
                {"type": "tool_result", "content": "raw tool output never indexed"}]}}])
        jsonl(self.codex / "sessions/2026/12/05/rollout-x.jsonl", [
            {"type": "session_meta", "timestamp": "2026-12-05T09:00:00Z", "payload": {"cwd": cwd, "id": "bbbb2222"}},
            {"type": "response_item", "timestamp": "2026-12-05T09:00:01Z", "payload": {
                "type": "message", "role": "user", "content": [{"type": "input_text", "text": "Plan the billing export"}]}}])
        self.serve("issues", [
            issue(7, "Refresh cache rotation", "Rotate the cache daily.", "2026-12-06T10:00:00Z"),
            issue(8, "Billing export", f"Mentions rotation once; api_key={SECRET}", "2026-12-07T10:00:00Z",
                  state="closed", pull={"merged_at": "2026-12-07T10:00:00Z"})])
        self.serve("issues_comments", [{"id": 51, "issue_url": "https://api.github.com/repos/example/demo/issues/7",
                                        "body": "The gateway timeout again", "user": {"login": "bo"},
                                        "created_at": "2026-12-06T11:00:00Z", "updated_at": "2026-12-06T11:00:00Z",
                                        "html_url": "https://github.com/example/demo/issues/7#issuecomment-51"}])
        self.serve("pulls_comments", [{"id": 61, "pull_request_url": "https://api.github.com/repos/example/demo/pulls/8",
                                       "path": "scripts/cache.py", "body": "Inline nit on the export",
                                       "user": {"login": "cy"}, "created_at": "2026-12-07T11:00:00Z",
                                       "updated_at": "2026-12-07T11:00:00Z", "html_url": "u61"}])
        (self.data / "reviews.json").write_text(json.dumps({"data": {"repository": {"pullRequests": {
            "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [{"number": 8, "updatedAt": "2026-12-07T10:00:00Z",
            "reviews": {"nodes": [{"databaseId": 71, "body": "Approve the export", "state": "APPROVED",
                                   "submittedAt": "2026-12-07T12:00:00Z", "url": "u71", "author": {"login": "di"}},
                                  {"databaseId": 72, "body": "", "state": "COMMENTED", "submittedAt": "x", "url": "",
                                   "author": None}]}}]}}}}))

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.project), *args], check=True, env=self.env, capture_output=True)

    def serve(self, name, rows):
        (self.data / f"{name}.json").write_text(json.dumps(rows))

    def run_tool(self, *args, code=0, root=None):
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(root or self.project), *args],
                                capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout

    def test_the_commit_sync_of_a_partial_clone_fetches_nothing(self):
        self.git("config", "uploadpack.allowFilter", "true")
        clone = self.project.parent / "partial"
        subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=tree:0", f"file://{self.project}", str(clone)],
                       check=True, env=self.env, capture_output=True)
        packs = sorted(clone.glob(".git/objects/pack/*"))
        done = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(clone), "index", "--local"],
                              capture_output=True, text=True, env=self.env)
        self.assertIn("git log failed; commits not synced", done.stderr)
        self.assertEqual(sorted(clone.glob(".git/objects/pack/*")), packs)

    def test_a_clone_without_old_file_contents_indexes_an_edited_rename(self):
        # Rename detection compares contents, which a blob:none clone would have to fetch.
        old, new = self.project / "scripts/cache.py", self.project / "scripts/store.py"
        old.write_text("".join(f"line {n}\n" for n in range(40)))
        self.git("commit", "-qam", "Fill the cache module")
        new.write_text(old.read_text() + "one more\n")
        old.unlink()
        self.git("add", "-A")
        self.git("commit", "-qm", "Rename the cache module")
        self.git("config", "uploadpack.allowFilter", "true")
        clone = self.project.parent / "blobless"
        subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=blob:none", f"file://{self.project}", str(clone)],
                       check=True, env=self.env, capture_output=True)
        packs = sorted(clone.glob(".git/objects/pack/*"))
        done = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(clone), "index", "--local"],
                              capture_output=True, text=True, env=self.env)
        self.assertNotIn("git log failed", done.stderr)
        for path in ("scripts/cache.py", "scripts/store.py"):
            self.assertIn("Rename the cache module", self.run_tool("related", path, root=clone))
        self.assertEqual(sorted(clone.glob(".git/objects/pack/*")), packs)

    def test_a_git_command_that_hangs_ends_at_the_timeout(self):
        slow = Path(self.env["PATH"].partition(":")[0]) / "git"
        slow.write_text("#!/bin/sh\nexec sleep 30\n")
        slow.chmod(0o755)
        err, began = io.StringIO(), time.monotonic()
        with patch.dict(os.environ, self.env), patch.object(search_index, "GIT_TIMEOUT", 0.2), \
                contextlib.redirect_stderr(err):
            self.assertIsNone(search_index.git(self.project, "log"))
        self.assertLess(time.monotonic() - began, 20)
        self.assertIn("git log did not end in 0.2 s", err.getvalue())

    def db(self):
        return next(self.cache.glob("agent-pack/*/index.db"))

    def calls(self):
        return [json.loads(line) for line in (self.data / "calls.log").read_text().splitlines()]

    def lines(self, output):
        return [line for line in output.splitlines() if not line.startswith("#") or line.startswith(("#7 ", "#8 "))]

    def test_one_find_answers_from_every_source_and_the_cache_is_private(self):
        out = self.run_tool("index")
        self.assertIn("# Tracker: github, synced now", out)
        db = self.db()
        self.assertEqual(stat.S_IMODE(db.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(db.parent.stat().st_mode), 0o700)
        with sqlite3.connect(db) as con:
            kinds = dict(con.execute("select kind, count(*) from docs group by kind").fetchall())
        self.assertEqual(kinds, {"issue": 1, "pr": 1, "comment": 1, "review": 2, "note": 1, "handoff": 1,
                                 "commit": 1, "session": 3})  # the empty review body is left out
        found = self.lines(self.run_tool("find", "gateway timeout", "--no-sync"))
        self.assertEqual(len(found), 2, found)  # the comment on #7 and the session, one line each
        self.assertTrue(any(line.startswith("#7 issue open · comment by bo") for line in found), found)
        self.assertTrue(any("claude session aaaa1111" in line and "sessions.py show aaaa1111" in line for line in found))
        rotation = self.run_tool("find", "rotation", "--no-sync")
        for source in ("#7 issue open", "#8 pr merged", "note:cache-policy (approved)", "handoff:2026-12-03-rotation"):
            self.assertIn(source, rotation)
        self.assertIn("commit ", self.run_tool("find", "refresh", "--kind", "commit", "--no-sync"))
        self.assertIn("codex session bbbb2222", self.run_tool("find", "billing", "--kind", "session", "--no-sync"))
        self.assertIn("#8 pr merged · review by di", self.run_tool("find", "approve", "--no-sync"))
        self.assertIn("# 0 threads match", self.run_tool("find", "secret-tool-input OR never", "--no-sync"))
        closed = self.run_tool("find", "rotation", "--state", "merged", "--no-sync")
        self.assertIn("#8 pr merged", closed)
        self.assertNotIn("#7 issue", closed)

    def test_sessions_of_other_clients_an_older_pack_indexed_are_dropped(self):
        self.run_tool("index")
        old = [Path(self.tmp.name).resolve() / "data/opencode/opencode.db",
               Path(self.tmp.name).resolve() / ".gemini/antigravity-cli/history.jsonl"]
        with sqlite3.connect(self.db()) as con:
            for path in old:
                path.parent.mkdir(parents=True)
                path.write_text("still there\n")
                con.execute("insert into files (path, family, sig) values (?, 'session', 'x')", (file_key(path),))
                con.execute("insert into docs (kind, ref, thread, part, title, body, source) values ('session', ?, ?, 0, "
                            "'Old', 'zebra history', ?)", (f"opencode:{path.name}", f"opencode:{path.name}", file_key(path)))
        con.close()
        self.assertIn("# 2 threads match", self.run_tool("find", "zebra", "--no-sync"))
        self.run_tool("index")
        self.assertIn("# 0 threads match", self.run_tool("find", "zebra", "--no-sync"))
        with sqlite3.connect(self.db()) as con:
            left = con.execute("select count(*) from files where path in (?, ?)", [file_key(path) for path in old]).fetchone()
            kept = con.execute("select count(*) from docs where kind = 'session'").fetchone()
        con.close()
        self.assertEqual((left, kept), ((0,), (3,)))

    def test_an_archived_handoff_stays_in_the_index(self):
        self.run_tool("index")
        archive = self.handoff.parent / "archive"
        archive.mkdir()
        self.handoff.rename(archive / self.handoff.name)
        found = self.run_tool("find", "rotation", "--kind", "handoff")
        self.assertEqual(found.count("handoff:2026-12-03-rotation"), 1, found)  # the document moved, not copied
        self.assertIn("docs/agent-memory/sessions/archive/2026-12-03-rotation.md", found)
        self.assertNotIn("docs/agent-memory/sessions/2026-12-03-rotation.md", found)

    def test_title_hits_rank_above_body_hits_and_any_word_is_the_fallback(self):
        self.run_tool("index")
        found = self.lines(self.run_tool("find", "rotation", "--kind", "issue,pr", "--no-sync"))
        self.assertTrue(found[0].startswith("#7 "), found)  # title "Refresh cache rotation" beats a body mention
        self.assertTrue(found[1].startswith("#8 "), found)
        fallback = self.run_tool("find", "billing unicorn", "--kind", "pr", "--no-sync")
        self.assertIn("(any word,", fallback)
        self.assertIn("#8 pr merged", fallback)
        self.assertEqual(fts_query('rotation "refresh cache" of', "AND"), '"rotation"* AND "refresh cache" AND "of"')

    def test_secrets_are_masked_before_they_reach_the_index(self):
        self.run_tool("index")
        db = self.db()
        raw = b"".join(p.read_bytes() for p in db.parent.iterdir())
        self.assertNotIn(SECRET.encode(), raw)
        self.assertNotIn(b"raw tool output never indexed", raw)
        self.assertNotIn(b"secret-tool-input", raw)
        self.assertIn("[REDACTED]", self.run_tool("find", "gateway proxy", "--no-sync"))

    def test_a_token_in_a_file_name_is_masked_in_links_and_sources(self):
        (self.project / f"notes-{SECRET}.txt").write_text("x")
        self.git("add", "-A")
        self.git("commit", "-qm", "Add a badly named file")
        self.run_tool("index", "--local")
        raw = b"".join(p.read_bytes() for p in self.db().parent.iterdir() if p.is_file())
        self.assertNotIn(SECRET.encode(), raw)

    def test_an_unreadable_session_keeps_its_documents_and_is_read_again(self):
        self.run_tool("index", "--local")
        with self.transcript.open("a") as stream:
            stream.write("\n")
        self.transcript.chmod(0)
        try:
            out = self.run_tool("index", "--local")
            self.assertIn("session files 0 read again", out)
            self.assertIn("# Incomplete: 1 unreadable", out)
            self.assertIn("claude session aaaa1111", self.run_tool("find", "gateway", "--kind", "session", "--no-sync"))
            self.assertIn("# Incomplete: 1 unreadable", self.run_tool("index", "--local"))  # not cached as read
        finally:
            self.transcript.chmod(0o600)
        self.assertIn("session files 1 read again", self.run_tool("index", "--local"))

    def test_a_graphql_error_fails_the_tracker_sync_and_keeps_its_watermarks(self):
        (self.data / "reviews.json").write_text(json.dumps({"errors": [{"message": "rate limited"}]}))
        out = self.run_tool("index", code=1)
        self.assertIn("Tracker unreachable (gh api graphql:", out)
        self.assertIn("rate limited", out)
        self.assertIn("# 0 threads match", self.run_tool("find", "rotation", "--kind", "issue", "--no-sync"))
        (self.data / "reviews.json").write_text("null")
        self.assertIn("Tracker unreachable (gh api graphql: no data)", self.run_tool("index", code=1))

    def test_sync_is_incremental_for_every_source(self):
        self.run_tool("index")
        self.assertIn("handoffs and notes 0 read again; commits 0 read again; session files 0 read again",
                      self.run_tool("index"))
        issues = [c for c in self.calls() if any("issues?state=all" in a for a in c)]
        self.assertNotIn("since=", " ".join(issues[0]))
        self.assertIn("&since=2026-12-07T10:00:00Z", " ".join(issues[1]))  # the newest updated_at seen
        with self.transcript.open("a") as stream:
            stream.write(json.dumps({"type": "user", "cwd": str(self.project), "timestamp": "2026-12-08T10:00:00Z",
                                     "message": {"role": "user", "content": "Now the websocket reconnect"}}) + "\n")
        self.handoff.unlink()
        self.git("commit", "-q", "--allow-empty", "-m", "Tune the websocket backoff")
        self.serve("issues", [issue(9, "Websocket drops", "", "2026-12-09T10:00:00Z")])
        out = self.run_tool("index")
        self.assertIn("handoffs and notes 0 read again; commits 1 read again; session files 1 read again", out)
        found = self.run_tool("find", "websocket", "--no-sync")
        self.assertIn("claude session aaaa1111", found)
        self.assertIn("#9 issue open", found)
        self.assertIn("Tune the websocket backoff", found)
        self.assertIn("# 0 threads match", self.run_tool("find", "Rotation handoff", "--kind", "handoff", "--no-sync"))
        self.git("commit", "-q", "--amend", "--allow-empty", "-m", "Rewritten websocket commit")  # no longer an ancestor: all again
        self.assertIn("commits 2 read again", self.run_tool("index", "--local"))
        rewritten = self.run_tool("find", "websocket", "--kind", "commit", "--no-sync")
        self.assertIn("Rewritten websocket commit", rewritten)
        self.assertNotIn("Tune the websocket backoff", rewritten)

    def test_an_unreachable_tracker_answers_from_the_index_and_says_how_old_it_is(self):
        self.tracker({"sync_interval_seconds": 0})
        (self.data / "fail").write_text("")
        out = self.run_tool("find", "rotation", "--kind", "issue")
        self.assertIn("# Tracker unreachable (gh api failed: error connecting to api.github.com); the index has no "
                      "issues or PRs yet.", out)
        (self.data / "fail").unlink()
        self.run_tool("index")
        (self.data / "fail").write_text("")
        out = self.run_tool("find", "rotation", "--kind", "issue")
        self.assertIn("#7 issue open", out)
        self.assertRegex(out, r"# Tracker unreachable \(.*\); issues and PRs come from the index as of \S+ \(\d+ min old\)\.")
        self.run_tool("index", code=1)
        self.assertIn("Not synced (--no-sync)", self.run_tool("find", "rotation", "--no-sync"))

    def test_related_and_dupes(self):
        self.run_tool("index")
        related = self.run_tool("related", "scripts/cache.py", "--no-sync")
        self.assertIn("## Commits (1)", related)
        self.assertIn("## Issues and PRs (2)", related)  # #8 by its inline review comment, #7 named by the commit
        self.assertIn("#7 issue open", related)
        self.assertIn("note:cache-policy (approved)", related)
        self.assertIn("handoff:2026-12-03-rotation", related)
        self.assertIn("## Commits (1)", self.run_tool("related", "scripts/", "--no-sync"))
        dupes = self.run_tool("dupes", "Cache rotation is broken", "--no-sync")
        self.assertTrue(dupes.startswith("#7 issue open"), dupes)
        self.assertNotIn("#8", dupes.split("\n# ")[0])

    def test_dupes_titles_file_and_json(self):
        self.run_tool("index")
        titles = Path(self.tmp.name) / "titles.txt"
        titles.write_text("Cache rotation is broken\n\nZebra unrelated quokka\n")
        data = json.loads(self.run_tool("dupes", "--titles-file", str(titles), "--json", "--no-sync"))
        self.assertEqual([item["title"] for item in data], ["Cache rotation is broken", "Zebra unrelated quokka"])
        self.assertEqual(data[0]["matches"][0]["ref"], "#7")
        self.assertEqual(data[0]["matches"][0]["state"], "open")
        self.assertEqual(data[1]["matches"], [])
        text = self.run_tool("dupes", "--titles-file", str(titles), "--no-sync")
        self.assertIn("## Cache rotation is broken", text)
        self.assertIn("#7 issue open", text)
        self.run_tool("dupes", "--no-sync", code=2)
        self.run_tool("dupes", "--titles-file", str(titles) + ".missing", "--no-sync", code=2)

    def test_worktrees_share_the_main_checkout_index(self):
        tree = Path(self.tmp.name) / "work/demo-tree"
        self.git("worktree", "add", "-q", str(tree))
        self.run_tool("index", "--local", root=tree)
        self.assertEqual(len(list(self.cache.glob("agent-pack/*/index.db"))), 1)
        self.assertIn(re.sub(r"[^A-Za-z0-9]", "-", str(self.project.resolve())) + "-", str(self.db()))
        other = Path(self.tmp.name) / "work-demo"  # the same slug as work/demo without the hash
        other.mkdir()
        self.run_tool("index", "--local", root=other)
        self.assertEqual(len(list(self.cache.glob("agent-pack/*/index.db"))), 2)

    def test_gitlab_issues_merge_requests_and_notes(self):
        self.git("remote", "set-url", "origin", "https://gitlab.com/example/demo.git")
        gl = lambda iid, title, state, updated: {"iid": iid, "title": title, "description": "", "state": state,
                                                 "author": {"username": "ana"}, "created_at": updated,
                                                 "updated_at": updated, "web_url": f"https://gitlab.com/x/{iid}"}
        self.serve("gl_issues", [gl(3, "Queue stalls", "opened", "2026-12-06T10:00:00Z")])
        self.serve("gl_merge_requests", [gl(4, "Fix the queue", "merged", "2026-12-07T10:00:00Z")])
        self.serve("gl_issues_3_notes", [{"id": 1, "body": "Stalls after the deploy", "system": False,
                                          "author": {"username": "bo"}, "created_at": "2026-12-06T11:00:00Z",
                                          "updated_at": "2026-12-06T11:00:00Z"},
                                         {"id": 2, "body": "changed the description", "system": True}])
        self.serve("gl_merge_requests_4_notes", [])
        self.serve("gl_issues", [{**gl(3, "Queue stalls", "opened", "2026-12-06T10:00:00Z"), "labels": ["waiting:ci"],
                                  "assignees": [{"username": "bo"}], "milestone": {"title": "Q1"}}])
        self.assertIn("# Tracker: gitlab, synced now (4 updated items).", self.run_tool("index"))
        clean = self.datasets()  # the issue rows come from the same read as the documents
        self.assertTrue(clean["documents"]["last_success"] and clean["issues"]["last_success"])
        self.assertIsNone(clean["project_fields"]["last_success"])
        issues, children = self.issue_tables()
        self.assertEqual({ref: (r["kind"], r["state"], r["milestone"], r["comments"], r["last_comment_at"])
                          for ref, r in issues.items()},
                         {"#3": ("issue", "open", "Q1", 1, "2026-12-06T11:00:00Z"), "!4": ("pr", "merged", "", 0, "")})
        self.assertEqual((children["issue_label"], children["issue_assignee"], children["issue_field"]),
                         ([("#3", "waiting:ci")], [("#3", "bo")], []))
        self.assertEqual(self.run_tool("tasks", "--no-sync", "--waiting", "ci").splitlines()[0].split(" · ")[0],
                         "#3 issue open")
        found = self.run_tool("find", "queue", "--no-sync")
        self.assertIn("#3 issue open", found)
        self.assertIn("!4 pr merged", found)
        self.assertIn("#3 issue open · comment by bo", self.run_tool("find", "deploy", "--no-sync"))
        self.assertIn("# 0 threads match", self.run_tool("find", "description", "--kind", "comment", "--no-sync"))
        self.serve("gl_issues", [gl(3, "Queue stalls", "opened", "2026-12-08T10:00:00Z")])
        self.serve("gl_issues_3_notes", [])  # the note was deleted
        self.run_tool("index")
        self.assertIn("# 0 threads match", self.run_tool("find", "deploy", "--no-sync"))
        issue_calls = [c for c in self.calls() if any(a.startswith("projects/:id/issues?") for a in c)]
        self.assertIn("&updated_after=2026-12-06T10:00:00Z", issue_calls[1][-1])
        clean = self.datasets()
        (self.data / "gl_issues.json").unlink()  # the next read fails
        self.run_tool("index", code=1)
        for name in ("documents", "issues"):
            found = self.datasets()[name]
            self.assertIn("issues and PRs not synced (", found["last_error"], name)
            self.assertEqual(found["last_success"], clean[name]["last_success"], name)

    def handoff_in(self, root, name, *open_items, unverified=("None.",), date="2026-12-10", archive=False):
        folder = root / "docs/agent-memory/sessions" / ("archive" if archive else "")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{name}.md"
        items = lambda rows: "".join(f"- {row}\n" for row in rows)
        path.write_text(f"# {name}\n\nDate: {date}\n\n## Open\n\n{items(open_items)}\n## Unverified\n\n"
                        f"{items(unverified)}")
        return path

    def sessions_tool(self, *args, root=None):
        result = subprocess.run([sys.executable, "-B", str(SESSIONS), "--root", str(root or self.project), *args],
                                capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def handoff_lines(self, query):
        return [line for line in self.run_tool("find", query, "--kind", "handoff").splitlines()
                if line.startswith("handoff:")]

    def test_handoffs_of_other_worktrees_appear_once_and_the_newest_wins(self):
        (self.project / ".gitignore").write_text("docs/agent-memory/sessions/2026-12-1*\n")
        tree, gone = self.project / ".claude/worktrees/side", self.project.parent / "gone"
        self.git("worktree", "add", "-q", "-b", "feat/side", str(tree))
        self.git("worktree", "add", "-q", "-b", "feat/gone", str(gone))
        self.handoff_in(tree, "2026-12-10-zebra", "Feed the zebra.")  # ignored by Git, read on disk
        self.handoff_in(gone, "2026-12-11-okapi", "Brush the okapi.")
        self.git("worktree", "add", "-q", "--detach", str(self.project.parent / "lost"))
        shutil.rmtree(self.project.parent / "lost")  # prunable
        self.assertEqual(len(self.handoff_lines("zebra")), 1)
        self.assertIn("handoff:2026-12-10-zebra (branch feat/side)", self.handoff_lines("zebra")[0])
        self.assertIn(".claude/worktrees/side/docs/agent-memory/sessions/2026-12-10-zebra.md",
                      self.handoff_lines("zebra")[0])
        out = self.sessions_tool("handoffs")
        self.assertIn("2026-12-10-zebra.md · 2026-12-10 · ? @ ? · found in branch feat/side", out)
        self.assertIn("2026-12-11-okapi.md", out)
        self.assertIn("handoff:2026-12-10-zebra", self.sessions_tool("--memory", "search", "zebra"))
        # The committed handoff of setUp is the same in every checkout: once, with no branch.
        self.assertEqual(out.count("## 2026-12-03-rotation.md"), 1, out)
        self.assertNotIn("(branch", self.handoff_lines("refresh")[0])
        # A later text in a worktree wins over the committed one; an older one on disk loses.
        changed = self.handoff_in(tree, "2026-12-03-rotation", "Rotate the walrus.", date="2026-12-03")
        # Also when it was written in the second of the commit, whose time has no fraction.
        committed = int(subprocess.run(["git", "-C", str(self.project), "log", "-1", "--format=%ct"],
                                       capture_output=True, text=True, check=True).stdout)
        os.utime(changed, ns=(committed * 10**9 + 4 * 10**8,) * 2)
        self.assertIn("(branch feat/side)", self.handoff_lines("walrus")[0])
        self.assertEqual(self.handoff_lines("refresh"), [])
        self.assertEqual(self.sessions_tool("handoffs").count("## 2026-12-03-rotation.md"), 1)
        os.utime(changed, (1_000_000_000, 1_000_000_000))
        self.assertEqual(self.handoff_lines("walrus"), [])
        self.assertNotIn("(branch", self.handoff_lines("refresh")[0])
        # From inside the worktree the same list, with the branch of the main checkout's copies.
        self.handoff_in(self.project, "2026-12-12-ibis", "Count the ibis.", date="2026-12-12")
        self.assertIn("2026-12-12-ibis.md · 2026-12-12 · ? @ ? · found in branch main",
                      self.sessions_tool("handoffs", root=tree))
        shutil.rmtree(gone)
        self.assertEqual(self.handoff_lines("okapi"), [])
        self.git("worktree", "remove", "--force", str(tree))
        self.assertEqual(self.handoff_lines("zebra"), [])

    def test_handoffs_of_pushed_unmerged_branches_are_read_without_a_checkout(self):
        def pushed(branch, name, item):
            self.git("switch", "-qc", branch, "main")
            path = self.handoff_in(self.project, name, item)
            self.git("add", str(path))
            self.git("commit", "-qm", f"Add {name}")
            self.git("update-ref", f"refs/remotes/origin/{branch}", "HEAD")
            self.git("switch", "-q", "main")
            self.git("branch", "-qD", branch)

        pushed("feat/open", "2026-12-10-tapir", "Weigh the tapir.")
        pushed("feat/merged", "2026-12-10-lemur", "Count the lemur.")
        self.git("merge", "-q", "--no-ff", "-m", "Merge", "refs/remotes/origin/feat/merged")
        found = self.handoff_lines("tapir")
        self.assertEqual(len(found), 1, found)
        self.assertIn("handoff:2026-12-10-tapir (branch feat/open)", found[0])
        self.assertIn("origin/feat/open:docs/agent-memory/sessions/2026-12-10-tapir.md", found[0])
        self.assertNotIn("(branch", self.handoff_lines("lemur")[0])
        self.assertIn("found in branch feat/open", self.sessions_tool("handoffs"))
        self.assertFalse((self.handoff.parent / "2026-12-10-tapir.md").exists())
        # A copy that the checkout archived is the same handoff: listed once, from the archive.
        archived = self.handoff_in(self.project, "2026-12-10-tapir", "Weigh the tapir.", archive=True)
        self.assertIn("sessions/archive/2026-12-10-tapir.md", self.handoff_lines("tapir")[0])
        self.assertNotIn("tapir", self.sessions_tool("handoffs"))
        archived.unlink()
        self.git("update-ref", "-d", "refs/remotes/origin/feat/open")
        self.assertEqual(self.handoff_lines("tapir"), [])

    def commit_handoff(self, name, *open_items):
        path = self.handoff_in(self.project, name, *open_items)
        self.git("add", str(path))
        self.git("commit", "-qm", f"Write {name}")

    def push(self, branch, ref=None):
        """The commit of the local branch becomes refs/remotes/origin/<ref>; the checkout goes back to main."""
        self.git("update-ref", f"refs/remotes/origin/{ref or branch}", branch)
        self.git("switch", "-q", "main")

    def object_name(self, rev, root=None):
        return subprocess.run(["git", "-C", str(root or self.project), "rev-parse", rev], check=True, env=self.env,
                              capture_output=True, text=True).stdout.strip()

    def find_handoffs(self, query, root=None):
        """(stdout, stderr) of a find among the handoffs."""
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(root or self.project), "find", query,
                                 "--kind", "handoff"], capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout, result.stderr

    def test_a_shared_handoff_deleted_on_one_pushed_branch_is_read_from_the_other(self):
        self.git("switch", "-qc", "shared", "main")
        self.commit_handoff("2026-12-10-tapir", "Weigh the tapir.")
        self.git("switch", "-qc", "deletes")
        self.git("rm", "-q", "docs/agent-memory/sessions/2026-12-10-tapir.md")
        self.git("commit", "-qm", "Drop it")
        self.git("switch", "-qc", "keeps", "shared")
        (self.project / "scripts/cache.py").write_text("x = 2\n")
        self.git("commit", "-qam", "Change code only")
        self.git("switch", "-q", "main")
        for deleter, keeper in (("feat/a", "feat/b"), ("feat/b", "feat/a")):  # git log names one ref per commit
            self.push("deletes", deleter)
            self.push("keeps", keeper)
            found = self.handoff_lines("tapir")
            self.assertEqual(len(found), 1, (keeper, found))
            self.assertIn(f"(branch {keeper})", found[0])

    def test_the_resolution_of_a_merge_on_a_pushed_branch_is_read(self):
        self.commit_handoff("2026-12-10-tapir", "Weigh the tapir.")
        self.git("switch", "-qc", "side")
        self.commit_handoff("2026-12-10-tapir", "Wash the tapir.")
        self.git("switch", "-q", "main")
        self.commit_handoff("2026-12-10-tapir", "Feed the tapir.")
        self.git("switch", "-q", "side")
        self.git("merge", "-q", "--no-commit", "-s", "ours", "main")
        self.env["GIT_COMMITTER_DATE"] = "2035-01-01T00:00:00Z"  # newer than the copy on main
        self.commit_handoff("2026-12-10-tapir", "Wash and feed the capybara.")
        self.push("side")
        found = self.handoff_lines("capybara")
        self.assertEqual(len(found), 1, found)
        self.assertIn("(branch side)", found[0])

    def test_a_broken_remote_ref_is_named_once_and_the_other_branches_are_read(self):
        self.git("switch", "-qc", "side")
        self.commit_handoff("2026-12-10-tapir", "Weigh the tapir.")
        self.push("side")
        folder = self.project / ".git/refs/remotes/origin"
        for name, text in (("lost", "1" * 40), ("torn", "garbage")):  # no such commit; no object name at all
            with self.subTest(name):
                (folder / name).write_text(text + "\n")
                out, err = self.find_handoffs("tapir")
                self.assertIn("handoff:2026-12-10-tapir (branch side)", out)
                self.assertIn("# Incomplete: 1 unreadable", out)
                self.assertEqual(err.count(f"refs/remotes/origin/{name}"), 1, err)
                (folder / name).unlink()

    def test_a_failed_scan_of_pushed_branches_keeps_their_handoffs_until_a_complete_one(self):
        self.git("switch", "-qc", "side")
        self.commit_handoff("2026-12-10-tapir", "Weigh the tapir.")
        self.push("side")
        fake = self.project.parents[1] / "bin/git"
        fake.write_text('#!/bin/sh\necho "${GIT_NO_LAZY_FETCH:-0} $*" >> "$FAKE_GH_DATA/git.log"\n'
                        'case "$*" in *for-each-ref*refs/remotes*)\n'
                        '  [ -f "$FAKE_GH_DATA/fail" ] && exit 1;; esac\nexec /usr/bin/git "$@"\n')
        fake.chmod(0o755)
        self.assertEqual(len(self.handoff_lines("tapir")), 1)
        calls = (self.data / "git.log").read_text().splitlines()
        for command in ("for-each-ref", "cat-file", "rev-list", "log"):
            scan = [c for c in calls if f"core.quotepath=off {command} " in c and ("sessions" in c or command != "log")]
            self.assertTrue(scan and all(c.startswith("1 ") for c in scan), (command, scan))
        (self.data / "fail").touch()
        self.assertEqual(len(self.handoff_lines("tapir")), 1)
        (self.data / "fail").unlink()
        self.git("update-ref", "-d", "refs/remotes/origin/side")
        self.assertEqual(self.handoff_lines("tapir"), [])

    def test_a_missing_blob_of_one_pushed_branch_keeps_its_handoff_and_reads_the_others(self):
        for branch, name in (("one", "2026-12-10-tapir"), ("two", "2026-12-10-lemur")):
            self.git("switch", "-qc", branch, "main")
            self.commit_handoff(name, f"Weigh the {name[11:]}.")
            self.push(branch)
        self.assertEqual(len(self.handoff_lines("tapir")), 1)
        blob = self.object_name("one:docs/agent-memory/sessions/2026-12-10-tapir.md")
        (self.project / ".git/objects" / blob[:2] / blob[2:]).unlink()
        self.git("switch", "-q", "two")
        self.commit_handoff("2026-12-10-lemur", "Count the okapi.")
        self.push("two")
        self.assertEqual(len(self.handoff_lines("okapi")), 1)
        self.assertEqual(len(self.handoff_lines("tapir")), 1)

    def test_a_partial_clone_is_not_made_to_fetch_the_handoffs_it_lacks(self):
        for branch, name in (("one", "2026-12-10-tapir"), ("two", "2026-12-10-lemur")):
            self.git("switch", "-qc", branch, "main")
            self.commit_handoff(name, f"Weigh the {name[11:]}.")
            self.git("switch", "-q", "main")
        self.git("config", "uploadpack.allowFilter", "true")
        clone = self.project.parent / "clone"
        self.git("clone", "-q", "--no-checkout", "--filter=blob:none", self.project.as_uri(), str(clone))
        absent = self.object_name("origin/one:docs/agent-memory/sessions/2026-12-10-tapir.md", clone)
        self.object_name("origin/two:docs/agent-memory/sessions/2026-12-10-lemur.md", clone)
        subprocess.run(["git", "-C", str(clone), "cat-file", "blob", "origin/two:docs/agent-memory/sessions/"
                        "2026-12-10-lemur.md"], check=True, env=self.env, capture_output=True)  # fetched by hand
        out, _ = self.find_handoffs("weigh", clone)
        self.assertIn("handoff:2026-12-10-lemur (branch two)", out)
        self.assertNotIn("tapir", out)
        self.assertIn("# Incomplete: 1 unreadable", out)
        missing = subprocess.run(["git", "-C", str(clone), "rev-list", "--objects", "--missing=print", "origin/one"],
                                 check=True, env=self.env, capture_output=True, text=True).stdout
        self.assertIn(f"?{absent}", missing.split())

    def test_find_open_counts_the_documents_not_the_threads(self):
        self.serve("issues", [issue(7, "Heron feeder", "", "2026-12-06T10:00:00Z")])
        self.serve("issues_comments", [{"id": n, "issue_url": "https://api.github.com/repos/example/demo/issues/7",
                                        "body": "The heron again", "user": {"login": "bo"},
                                        "created_at": "2026-12-06T11:00:00Z", "updated_at": "2026-12-06T11:00:00Z",
                                        "html_url": f"c{n}"} for n in (52, 53)])
        out = self.run_tool("find", "heron", "--open")
        self.assertIn("# 1 threads match (all words, 3 documents)", out)

    def test_find_adds_any_word_hits_when_few_threads_hold_every_word(self):
        words = "nightly export silently drops the last invoice"
        self.serve("issues", [issue(21, "Nightly export drops the last invoice", "It happens at night.",
                                    "2026-12-06T10:00:00Z")])
        self.serve("issues_comments", [])
        self.serve("pulls_comments", [])
        for n in range(3):  # long sessions that hold every word
            jsonl(self.transcript.with_name(f"long{n}.jsonl"), [
                {"type": "user", "cwd": str(self.project), "timestamp": "2026-12-04T10:00:00Z",
                 "message": {"role": "user", "content": f"{words} " + "filler " * 300}}])
        out = self.run_tool("find", words)
        found = [line for line in out.splitlines() if not line.startswith("# ")]
        self.assertEqual(len([line for line in found if line.startswith("#21 issue open")]), 1, out)
        self.assertTrue(next(line for line in found if line.startswith("#21 ")).count("· any word"), out)
        self.assertNotIn("any word", found[0])  # those with every word stay first
        self.assertIn("(all words: 3, any word: ", out)
        threads = [line.split(" · ")[0] for line in found]
        self.assertEqual(len(threads), len(set(threads)), out)
        for n in range(3, 5):  # five with every word: nothing is added
            jsonl(self.transcript.with_name(f"long{n}.jsonl"), [
                {"type": "user", "cwd": str(self.project), "timestamp": "2026-12-04T10:00:00Z",
                 "message": {"role": "user", "content": words}}])
        out = self.run_tool("find", words)
        self.assertIn("# 5 threads match (all words, ", out)
        self.assertNotIn("any word", out)
        self.assertNotIn("#21", out)

    def test_find_open_lists_open_issues_prs_and_open_handoff_items(self):
        self.serve("issues", [
            issue(7, "Heron feeder", "", "2026-12-06T10:00:00Z"),
            issue(8, "Heron fence", "", "2026-12-06T10:00:00Z", state="closed"),
            issue(9, "Heron pond PR", "", "2026-12-06T10:00:00Z", pull={"merged_at": None}),
            issue(10, "Heron nest", "", "2026-12-06T10:00:00Z", state="closed",
                  pull={"merged_at": "2026-12-06T10:00:00Z"})])
        self.handoff_in(self.project, "2026-12-10-open", "Heron bath, see #7.")
        self.handoff_in(self.project, "2026-12-11-closed", "Heron roof, see #8 and #10.", unverified=("None.",))
        self.handoff_in(self.project, "2026-12-12-mixed", "Heron roof, see #8.", unverified=("Heron diet is unchecked.",))
        self.handoff_in(self.project, "2026-12-13-none", "None.")
        self.handoff_in(self.project, "2026-12-14-done", "Heron hat, see #7.", archive=True)
        (self.handoff.parent / "2026-12-13-none.md").write_text(
            "# heron\n\nDate: 2026-12-13\n\n## Done\n\n- heron done\n\n## Open\n\nNone.\n")
        out = self.run_tool("find", "heron", "--open", "--limit", "20")
        found = sorted(line.split(" · ")[0] for line in out.splitlines() if not line.startswith("# "))
        self.assertEqual(found, ["#7 issue open", "#9 pr open", "handoff:2026-12-10-open", "handoff:2026-12-12-mixed"], out)
        self.assertNotIn("roof", out)  # the item whose issue is closed is not part of what matched
        out = self.run_tool("find", "heron", "--open", "--kind", "handoff,commit")
        self.assertNotIn("#7 issue", out)
        self.assertIn("handoff:2026-12-10-open", out)
        out = self.run_tool("find", "heron", "--open", "--kind", "issue")
        self.assertIn("#7 issue open", out)
        self.assertNotIn("handoff:", out)
        self.run_tool("find", "heron", "--open", "--state", "open", code=2)
        self.run_tool("find", "heron", "--open", "--kind", "commit", code=2)

    def test_find_open_on_gitlab_tells_issues_and_merge_requests_apart(self):
        self.git("remote", "set-url", "origin", "https://gitlab.com/example/demo.git")
        gl = lambda iid, title, state: {"iid": iid, "title": title, "description": "", "state": state,
                                        "author": {"username": "ana"}, "created_at": "2026-12-06T10:00:00Z",
                                        "updated_at": "2026-12-06T10:00:00Z", "web_url": f"https://gitlab.com/x/{iid}"}
        self.serve("gl_issues", [gl(3, "Heron feeder", "opened"), gl(4, "Heron fence", "closed")])
        self.serve("gl_merge_requests", [gl(3, "Heron pond", "merged"), gl(4, "Heron nest", "opened")])
        for name in ("issues_3", "issues_4", "merge_requests_3", "merge_requests_4"):
            self.serve(f"gl_{name}_notes", [])
        self.handoff_in(self.project, "2026-12-10-kept", "Heron bath, see #3.")
        self.handoff_in(self.project, "2026-12-11-merged", "Heron roof, see !3.")
        self.handoff_in(self.project, "2026-12-12-closed", "Heron diet, see #4.")
        self.handoff_in(self.project, "2026-12-13-open-mr", "Heron hat, see !4.")
        out = self.run_tool("find", "heron", "--open", "--limit", "20")
        found = sorted(line.split(" · ")[0] for line in out.splitlines() if not line.startswith("# "))
        self.assertEqual(found, ["!4 pr open", "#3 issue open", "handoff:2026-12-10-kept",
                                 "handoff:2026-12-13-open-mr"], out)

    def serve_tasks(self):
        """Issues #7 (open, rich), #9 (open) and #11 (closed) for the issue query; PR #8 keeps the REST path."""
        self.serve("gql_issues", [
            gql_issue(7, "Refresh cache rotation", "2026-12-06T10:00:00Z", labels=["bug", "waiting:user", "env:staging"],
                      assignees=["bo"], milestone={"title": "Q1"},
                      comments={"totalCount": 2, "nodes": [{"createdAt": "2026-12-06T11:00:00Z"}]},
                      closedByPullRequestsReferences={"nodes": [{"number": 8}]},
                      linkedBranches={"nodes": [{"ref": {"name": "fix/cache"}}]}, parent={"number": 3},
                      subIssues={"nodes": [{"number": 10}]}),
            gql_issue(9, "Websocket drops", "2026-12-08T10:00:00Z", labels=["env:prod"],
                      createdAt="2026-12-05T10:00:00Z"),
            gql_issue(11, "Old export bug", "2026-12-09T10:00:00Z", state="CLOSED", labels=["bug"], stateReason="COMPLETED",
                      closedAt="2026-12-09T10:00:00Z")])
        self.serve("issues", [
            issue(7, "Refresh cache rotation", "Rotate the cache daily.", "2026-12-06T10:00:00Z"),
            issue(9, "Websocket drops", "", "2026-12-08T10:00:00Z"),
            {**issue(8, "Billing export", "Fix the export", "2026-12-07T10:00:00Z", state="closed",
                     pull={"merged_at": "2026-12-07T10:00:00Z"}),
             "labels": [{"name": "bug"}], "assignees": [{"login": "cy"}], "comments": 1, "milestone": None}])
        self.board("example", 1, [board_item(7, "Ready"), board_item(7, "Wrong", repo="example/other")])
        self.board("other", 2, [board_item(9, "In progress")])
        self.tracker({"projects": [{"owner": "example", "number": 1}, {"owner": "other", "number": 2}]})

    def board(self, owner, number, items):
        """The items of a project as the project query pages them."""
        (self.data / f"project_{owner}_{number}.json").write_text(json.dumps(items))

    def tracker(self, config):
        (self.project / "config").mkdir(exist_ok=True)
        (self.project / "config/tracker.json").write_text(json.dumps(config))

    def index_stderr(self, *args, code=0):
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "index", *args],
                                capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def issue_tables(self):
        with sqlite3.connect(self.db()) as con:
            con.row_factory = sqlite3.Row
            issues = {r["ref"]: dict(r) for r in con.execute("select * from issue")}
            children = {table: sorted(tuple(r) for r in con.execute(f"select * from {table}"))
                        for table in ("issue_label", "issue_assignee", "issue_field", "issue_link")}
        return issues, children

    def test_a_new_schema_creates_the_issue_tables(self):
        self.run_tool("index", "--local")
        with sqlite3.connect(self.db()) as con:
            self.assertEqual(con.execute("pragma user_version").fetchone()[0], 5)
            con.execute("drop table issue")
            con.execute("pragma user_version = 1")  # an index written by the schema before the issue tables
        self.run_tool("index", "--local")
        with sqlite3.connect(self.db()) as con:
            tables = {r[0] for r in con.execute("select name from sqlite_master where type = 'table'")}
        self.assertLessEqual({"docs", "issue", "issue_label", "issue_assignee", "issue_field", "issue_link", "whats_left_seen"}, tables)

    def test_graphql_pages_fill_the_issue_tables_and_prs_come_from_rest(self):
        self.serve_tasks()
        result = self.index_stderr()
        # two issue pages, one open-issues page and one page of each of the two projects
        self.assertIn("GitHub GraphQL issue tables: 5 calls, 5 points used, 4990 left", result.stderr)
        issues, children = self.issue_tables()
        self.assertEqual(set(issues), {"#7", "#8", "#9", "#11"})
        seven = issues["#7"]
        self.assertEqual((seven["kind"], seven["state"], seven["milestone"], seven["comments"], seven["last_comment_at"]),
                         ("issue", "open", "Q1", 2, "2026-12-06T11:00:00Z"))
        self.assertEqual((issues["#11"]["state"], issues["#11"]["state_reason"], issues["#11"]["closed_at"]),
                         ("closed", "completed", "2026-12-09T10:00:00Z"))
        self.assertEqual((issues["#8"]["kind"], issues["#8"]["state"], issues["#8"]["comments"]), ("pr", "merged", 1))
        self.assertIn(("#7", "env:staging"), children["issue_label"])
        self.assertIn(("#8", "bug"), children["issue_label"])
        self.assertEqual(children["issue_assignee"], [("#7", "bo"), ("#8", "cy")])
        self.assertEqual([f for f in children["issue_field"] if f[0] == "#7" and f[2] == "Status"],
                         [("#7", "example/1", "Status", "Ready")])  # not the item of another repository's #7
        self.assertIn(("#9", "other/2", "Status", "In progress"), children["issue_field"])
        self.assertEqual([r for r in children["issue_link"] if r[0] == "#7"],
                         [("#7", "branch", "fix/cache"), ("#7", "closed_by_pr", "#8"), ("#7", "parent", "#3"),
                          ("#7", "sub_issue", "#10")])

    def test_a_board_status_change_reaches_the_index_without_the_issue_changing(self):
        self.serve_tasks()
        self.run_tool("index")
        self.board("example", 1, [board_item(7, "Done")])  # the issue's updatedAt stays as it was
        self.run_tool("index")
        issues, children = self.issue_tables()
        self.assertEqual([f for f in children["issue_field"] if f[0] == "#7" and f[2] == "Status"],
                         [("#7", "example/1", "Status", "Done")])
        self.assertEqual(issues["#7"]["updated"], "2026-12-06T10:00:00Z")
        self.assertEqual([f[3] for f in children["issue_field"] if f[0] == "#9" and f[2] == "Status"], ["In progress"])

    def test_without_the_project_scope_the_fields_stay_and_a_note_says_so(self):
        self.serve_tasks()
        self.run_tool("index")
        before = self.issue_tables()[1]["issue_field"]
        (self.data / "no_project_scope").write_text("")  # gh's default token has no read:project
        self.board("example", 1, [board_item(7, "Done")])
        nodes = json.loads((self.data / "gql_issues.json").read_text())
        nodes[0]["updatedAt"] = "2026-12-10T10:00:00Z"  # #7 is put again, and keeps its fields
        self.serve("gql_issues", nodes)
        out = self.run_tool("index")
        self.assertIn("project fields not read: the token lacks read:project (gh auth refresh -s read:project)", out)
        self.assertEqual(self.issue_tables()[0]["#7"]["updated"], "2026-12-10T10:00:00Z")
        self.assertEqual(self.issue_tables()[1]["issue_field"], before)
        (self.data / "no_project_scope").write_text("forbidden")
        self.assertIn("project fields not read: access forbidden (", self.run_tool("index"))
        self.tracker({"projects": [{"owner": "example", "number": 1}]})  # a changed list clears even when unread
        self.run_tool("index")
        self.assertEqual(self.issue_tables()[1]["issue_field"], [])
        self.run_tool("index", "--rebuild")
        issues, children = self.issue_tables()
        self.assertEqual((set(issues), children["issue_field"]), ({"#7", "#8", "#9", "#11"}, []))
        self.assertIn(("#7", "env:staging"), children["issue_label"])

    def test_a_changed_projects_list_clears_the_fields_it_no_longer_names(self):
        self.serve_tasks()
        self.run_tool("index")
        self.tracker({"projects": [{"owner": "Example", "number": 1}]})  # the owner's case does not matter to the key
        self.run_tool("index")
        self.assertEqual([f for f in self.issue_tables()[1]["issue_field"] if f[2] == "Status"],
                         [("#7", "example/1", "Status", "Ready")])  # nothing of other/2
        self.tracker({})  # no projects: no fields
        self.run_tool("index")
        self.assertEqual(self.issue_tables()[1]["issue_field"], [])
        self.assertEqual(len(self.issue_tables()[0]), 4)

    def test_a_failed_issue_query_keeps_find_and_the_earlier_pages(self):
        self.serve_tasks()
        (self.data / "fail_cursor").write_text("")  # the first page fails
        out = self.run_tool("index")
        self.assertIn("issue tables not synced (", out)
        self.assertIn("#7 issue open", self.run_tool("find", "rotation", "--kind", "issue", "--no-sync"))
        self.assertEqual(set(self.issue_tables()[0]), {"#8"})  # the PR's REST row only
        (self.data / "fail_cursor").write_text("2")  # the second page fails: the first is kept
        self.run_tool("index")
        issues = self.issue_tables()[0]
        self.assertEqual((issues["#7"]["milestone"], "#11" in issues), ("Q1", False))
        (self.data / "fail_cursor").unlink()
        self.run_tool("index")
        queries = [c for c in self.calls() if any("issues(first" in a for a in c)]
        self.assertIn("since=2026-12-08T10:00:00Z", queries[-1])  # the watermark of the page that was kept
        self.assertIn("#11", self.issue_tables()[0])

    def test_an_issue_that_left_the_tracker_gets_the_state_gone(self):
        self.serve_tasks()
        self.run_tool("index")
        (self.data / "open.json").write_text("[7]")  # #9 was deleted or transferred: no update reaches the query
        self.run_tool("index")
        self.assertEqual(self.issue_tables()[0]["#9"]["state"], "gone")
        self.assertEqual(self.issue_tables()[0]["#11"]["state"], "closed")
        self.assertTrue(self.run_tool("tasks", "--no-sync", "--state", "gone").startswith("#9 issue gone"))
        self.assertIn("#9 issue gone", self.run_tool("find", "websocket", "--no-sync"))  # the document says it too
        self.assertNotIn("#9 ", self.run_tool("tasks", "--no-sync"))

    def test_a_query_inside_sync_interval_seconds_does_not_sync_again(self):
        self.tracker({"sync_interval_seconds": 3600})
        self.run_tool("find", "rotation")
        calls = len(self.calls())
        out = self.run_tool("find", "rotation")
        self.assertEqual(len(self.calls()), calls)
        self.assertRegex(out, r"# Tracker: github, synced \d+ s ago; not again within sync_interval_seconds \(3600\)")
        self.assertIn("#7 issue open", out)
        self.run_tool("index")
        self.assertGreater(len(self.calls()), calls)  # index always syncs
        self.tracker({"sync_interval_seconds": -1})
        self.assertIn("sync_interval_seconds must be a whole number", self.run_tool("index"))

    def test_the_board_read_waits_fields_interval_seconds_and_index_always_reads(self):
        self.serve_tasks()
        projects = [{"owner": "example", "number": 1}, {"owner": "other", "number": 2}]
        self.tracker({"projects": projects, "sync_interval_seconds": 0, "fields_interval_seconds": 3600})

        def board_reads():
            return len([c for c in self.calls() if any("projectV2(number" in a for a in c)])

        self.run_tool("find", "rotation")
        self.assertEqual(board_reads(), 2)  # the first read is due
        self.board("example", 1, [board_item(7, "Done")])
        self.run_tool("find", "rotation")
        self.assertEqual((board_reads(), self.status("#7")), (2, "Ready"))
        self.run_tool("index")
        self.assertEqual((board_reads(), self.status("#7")), (4, "Done"))
        self.board("example", 1, [board_item(7, "Ready")])
        self.tracker({"projects": projects, "sync_interval_seconds": 0, "fields_interval_seconds": 0})
        self.run_tool("find", "rotation")
        self.assertEqual((board_reads(), self.status("#7")), (6, "Ready"))
        self.tracker({"fields_interval_seconds": -1})
        self.assertIn("fields_interval_seconds must be a whole number", self.run_tool("index"))

    def status(self, ref):
        return next(f[3] for f in self.issue_tables()[1]["issue_field"] if f[0] == ref and f[2] == "Status")

    def test_a_project_that_is_not_found_is_named_apart_from_the_issue_sync(self):
        self.serve_tasks()
        self.tracker({"projects": [{"owner": "example", "number": 1}, {"owner": "example", "number": 5}]})
        out = self.run_tool("index")
        self.assertIn("project fields not synced (project example/5 not found)", out)
        self.assertNotIn("issue tables not synced", out)
        self.assertEqual(len(self.issue_tables()[0]), 4)

    def datasets(self):
        return json.loads(self.run_tool("status"))["datasets"]

    def test_status_keeps_the_last_clean_sync_of_a_dataset_that_fails(self):
        nothing = {"last_success": None, "last_error": None, "error_at": None}
        names = ("documents", "issues", "open_issues", "project_fields")
        self.assertEqual(self.datasets(), dict.fromkeys(names, nothing))
        self.assertFalse(list(self.cache.rglob("index.db")))  # status makes no index
        self.serve_tasks()
        projects = [{"owner": "example", "number": 1}, {"owner": "other", "number": 2}]
        self.tracker({"projects": projects, "sync_interval_seconds": 3600, "fields_interval_seconds": 3600})
        self.run_tool("index")
        for name, entry in self.datasets().items():
            self.assertRegex(entry["last_success"] or "", r"^\d{4}-.*Z$", name)
            self.assertIsNone(entry["last_error"], name)
        old = "2026-12-01T00:00:00Z"
        with sqlite3.connect(self.db()) as con:
            con.execute("update sync_state set synced_at = ? where key like 'clean:%'", (old,))
        (self.data / "no_project_scope").write_text("")
        self.run_tool("index")
        after = self.datasets()
        self.assertEqual(after["project_fields"]["last_success"], old)
        self.assertIn("lacks read:project", after["project_fields"]["last_error"])
        self.assertTrue(after["project_fields"]["error_at"])
        self.assertGreater(after["issues"]["last_success"], old)
        # a query inside sync_interval_seconds does not sync, and still says what failed
        out = self.run_tool("tasks")
        self.assertIn("not again within sync_interval_seconds", out)
        self.assertIn("lacks read:project", out)
        # the failed board is read again on the next sync, not only after fields_interval_seconds
        self.run_tool("index")
        (self.data / "no_project_scope").unlink()
        self.tracker({"projects": projects, "sync_interval_seconds": 0, "fields_interval_seconds": 3600})
        self.run_tool("tasks")
        self.assertGreater(self.datasets()["project_fields"]["last_success"], old)
        self.assertIsNone(self.datasets()["project_fields"]["last_error"])
        self.tracker({"projects": projects[:1], "sync_interval_seconds": 3600})
        self.assertIsNone(self.datasets()["project_fields"]["last_success"])  # read for another projects list

    def test_status_names_the_configured_boards(self):
        self.serve_tasks()
        self.tracker({})
        self.run_tool("index")
        found = json.loads(self.run_tool("status"))
        self.assertEqual((found["projects"], found["settings_root"]), ([], str(self.project.resolve())))
        self.assertTrue(found["datasets"]["project_fields"]["last_success"])  # clean, but of no board: projects says so
        self.tracker({"projects": [{"owner": "other", "number": 2}, {"owner": "example", "number": 1}]})
        self.assertEqual(json.loads(self.run_tool("status"))["projects"], ["example/1", "other/2"])

    def test_status_in_a_worktree_warns_when_the_main_checkout_configures_other_boards(self):
        tree = Path(self.tmp.name) / "work/demo-tree"
        self.git("worktree", "add", "-q", str(tree))
        (tree / "config").mkdir(exist_ok=True)

        def status(own):
            (tree / "config/tracker.json").write_text(own)
            result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(tree), "status"],
                                    capture_output=True, text=True, env=self.env)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout), result.stderr

        board = {"owner": "example", "number": 1}
        found, warning = status(json.dumps({"projects": [board]}))
        self.assertEqual((found["projects"], found["settings_root"]), ([], str(self.project.resolve())))
        self.assertIn("configures other boards (example/1)", warning)
        self.assertIn("(none)", warning)
        self.tracker({"projects": [board]})
        self.assertEqual(status(json.dumps({"projects": [{**board, "owner": "Example"}]}))[1], "")
        self.serve_tasks()
        self.tracker({"projects": [board]})
        self.run_tool("index")
        found, warning = status(json.dumps({"projects": []}))  # the freshness follows the main checkout's boards too
        self.assertTrue(found["datasets"]["project_fields"]["last_success"])
        self.assertIn("configures other boards (none)", warning)
        found, warning = status("{")  # the worktree's own file is not the one in use
        self.assertEqual((found["projects"], warning), (["example/1"], ""))

    def test_a_failed_board_read_is_retried_although_its_last_clean_one_is_recent(self):
        self.serve_tasks()
        self.tracker({"projects": [{"owner": "example", "number": 1}], "sync_interval_seconds": 0,
                      "fields_interval_seconds": 3600})
        self.run_tool("index")
        (self.data / "no_project_scope").write_text("")
        self.run_tool("index")  # fails right after a clean read
        (self.data / "no_project_scope").unlink()
        self.board("example", 1, [board_item(7, "Done")])
        self.run_tool("tasks")
        self.assertEqual((self.status("#7"), self.datasets()["project_fields"]["last_error"]), ("Done", None))

    def test_a_failed_open_issue_check_leaves_the_board_read_and_is_retried(self):
        self.serve_tasks()
        self.tracker({"projects": [{"owner": "example", "number": 1}], "sync_interval_seconds": 0,
                      "fields_interval_seconds": 3600})
        self.run_tool("index")
        (self.data / "fail_open").write_text("")
        self.board("example", 1, [board_item(7, "Done")])
        self.run_tool("index")  # fails right after a clean check
        found = self.datasets()
        self.assertIn("open issues not synced (", found["open_issues"]["last_error"])
        self.assertEqual((self.status("#7"), found["project_fields"]["last_error"]), ("Done", None))
        (self.data / "fail_open").unlink()
        self.serve("open", [])
        self.run_tool("tasks")
        self.assertIsNone(self.datasets()["open_issues"]["last_error"])
        self.assertEqual(json.loads(self.run_tool("tasks", "--no-sync", "--state", "open", "--format", "json")), [])

    def test_a_failed_issue_query_is_an_error_of_the_issues_only(self):
        self.serve_tasks()
        (self.data / "fail_cursor").write_text("")
        self.run_tool("index")
        found = self.datasets()
        self.assertIsNone(found["issues"]["last_success"])
        self.assertIn("issue tables not synced (", found["issues"]["last_error"])
        self.assertTrue(found["documents"]["last_success"])
        self.assertEqual(found["project_fields"], {"last_success": None, "last_error": None, "error_at": None})

    def test_status_answers_while_another_process_holds_the_index_lock(self):
        self.run_tool("index", "--local")
        with self.db().with_name("index.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "status"],
                                    capture_output=True, text=True, env=self.env, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_board_membership_covers_items_without_a_field_value(self):
        self.serve_tasks()
        bare = board_item(11, "Done")
        bare["fieldValues"] = {"nodes": []}
        self.board("example", 1, [board_item(7, "Ready"), bare])
        self.run_tool("index")
        found = json.loads(self.run_tool("tasks", "--no-sync", "--state", "all", "--format", "json", "--meta", "--limit", "2"))
        self.assertEqual((found["total"], found["shown"], len(found["tasks"])), (3, 2, 2))
        self.assertEqual(found["datasets"], self.datasets())
        rows = json.loads(self.run_tool("tasks", "--no-sync", "--state", "all", "--format", "json"))
        self.assertEqual({r["ref"]: r["projects"] for r in rows}, {"#7": ["example/1"], "#9": ["other/2"], "#11": ["example/1"]})
        self.assertEqual([r["fields"] for r in rows if r["ref"] == "#11"], [[]])
        self.board("example", 1, [board_item(7, "Ready")])  # taken off the board
        self.run_tool("index")
        rows = json.loads(self.run_tool("tasks", "--no-sync", "--state", "closed", "--format", "json"))
        self.assertEqual(rows[0]["projects"], [])

    def test_secrets_in_an_issue_label_and_field_are_masked(self):
        node = gql_issue(7, "Leak", "2026-12-06T10:00:00Z", labels=[SECRET])
        node["body"] = f"api_key={SECRET}"
        self.serve("gql_issues", [node])
        self.board("example", 1, [board_item(7, SECRET)])
        self.tracker({"projects": [{"owner": "example", "number": 1}]})
        self.run_tool("index")
        raw = b"".join(p.read_bytes() for p in self.db().parent.glob("index.db*"))
        self.assertNotIn(SECRET.encode(), raw)
        self.assertEqual(len(self.issue_tables()[1]["issue_label"]), 1)
        self.assertEqual([f[2] for f in self.issue_tables()[1]["issue_field"]], ["Status", "Title"])

    def test_text_filters_fold_case_in_any_script_and_strip_field_arguments(self):
        self.serve("gql_issues", [gql_issue(7, "Спешно", "2026-12-06T10:00:00Z", labels=["ВАЖНО"], assignees=["Ана"],
                                            milestone={"title": "Юни"})])
        self.board("example", 1, [board_item(7, "Готово")])
        self.tracker({"projects": [{"owner": "example", "number": 1}]})
        self.run_tool("index")
        for args in (["--label", "важно"], ["--assignee", "ана"], ["--milestone", "юни"], ["--status", "ГОТОВО"],
                     ["--field", " status = Готово "]):
            self.assertTrue(self.run_tool("tasks", "--no-sync", *args).startswith("#7 "), args)
        self.run_tool("tasks", "--state", "bogus", code=2)

    def test_field_values_reads_every_field_value_type(self):
        values = [{"field": {"name": "Due"}, "date": "2026-12-31"}, {"field": {"name": "Points"}, "number": 3.0},
                  {"field": {"name": "Ratio"}, "number": 0.5}, {"field": {"name": "Sprint"}, "title": "Sprint 4"},
                  {"field": {"name": "Note"}, "text": "x"}, {"name": "no field"}]
        self.assertEqual(field_values({"fieldValues": {"nodes": values}}),
                         [("Due", "2026-12-31"), ("Points", "3"), ("Ratio", "0.5"), ("Sprint", "Sprint 4"), ("Note", "x")])
        self.assertEqual(field_values({}), [])

    def test_an_updated_issue_replaces_its_child_rows(self):
        self.serve_tasks()
        self.run_tool("index")
        self.serve("gql_issues", [gql_issue(7, "Refresh cache rotation", "2026-12-10T10:00:00Z", labels=["docs"],
                                            state="CLOSED", closedAt="2026-12-10T10:00:00Z")])
        self.board("example", 1, [board_item(7, "Done")])
        self.run_tool("index")
        issues, children = self.issue_tables()
        self.assertEqual(issues["#7"]["state"], "closed")
        self.assertEqual([r for r in children["issue_label"] if r[0] == "#7"], [("#7", "docs")])
        self.assertEqual([r for r in children["issue_assignee"] if r[0] == "#7"], [])
        self.assertEqual([r for r in children["issue_link"] if r[0] == "#7"], [])
        self.assertEqual([r for r in children["issue_field"] if r[0] == "#7" and r[2] == "Status"],
                         [("#7", "example/1", "Status", "Done")])
        self.assertIn(("#9", "env:prod"), children["issue_label"])  # not in the second page: kept
        queries = [c for c in self.calls() if any("issues(first" in a for a in c)]
        self.assertFalse([a for a in queries[0] if a.startswith("since=")])
        self.assertIn("since=2026-12-09T10:00:00Z", queries[-1])  # the newest updatedAt of the first sync

    def test_tasks_filters_answer_from_the_index(self):
        self.serve_tasks()
        self.run_tool("index")
        calls = len(self.calls())

        def refs(*args):
            out = self.run_tool("tasks", "--no-sync", *args)
            return [line.split(" ")[0] for line in out.splitlines() if not line.startswith("# ")]

        self.assertEqual(refs(), ["#9", "#7"])  # open issues, newest updated first
        first = self.run_tool("tasks", "--no-sync").splitlines()[0]
        self.assertEqual(first, "#9 issue open · In progress · env:prod · 2026-12-08 · Websocket drops")
        self.assertEqual(refs("--state", "all"), ["#11", "#9", "#7"])
        self.assertEqual(refs("--state", "closed"), ["#11"])
        self.assertEqual(refs("--kind", "pr", "--state", "merged"), ["#8"])
        self.assertEqual(refs("--kind", "all", "--state", "all", "--label", "bug"), ["#11", "#8", "#7"])
        self.assertEqual(refs("--status", "ready"), ["#7"])
        self.assertEqual(refs("--field", "Status=In progress"), ["#9"])
        self.assertEqual(refs("--label", "bug", "--label", "env:staging"), ["#7"])
        self.assertEqual(refs("--label", "bug", "--label", "env:prod"), [])
        self.assertEqual(refs("--waiting", "user"), ["#7"])
        self.assertEqual(refs("--env", "prod"), ["#9"])
        self.assertEqual(refs("--assignee", "bo"), ["#7"])
        self.assertEqual(refs("--milestone", "Q1"), ["#7"])
        self.assertEqual(refs("--updated-since", "2026-12-07"), ["#9"])
        self.assertEqual(refs("--created-since", "2026-12-05"), ["#9"])
        self.assertEqual(refs("--state", "all", "--closed-since", "2026-12-09"), ["#11"])
        self.assertEqual(refs("--text", "gateway timeout"), ["#7"])  # a word of its comment
        self.assertEqual(refs("--text", "websocket"), ["#9"])  # its title
        self.assertEqual(refs("--state", "all", "--sort", "number"), ["#11", "#9", "#7"])
        self.assertEqual(refs("--state", "all", "--sort", "created", "--limit", "1"), ["#9"])
        rows = json.loads(self.run_tool("tasks", "--no-sync", "--format", "json", "--waiting", "user"))
        self.assertEqual([(r["ref"], r["labels"], r["assignees"]) for r in rows],
                         [("#7", ["bug", "env:staging", "waiting:user"], ["bo"])])
        self.assertIn({"kind": "closed_by_pr", "target": "#8"}, rows[0]["links"])
        self.assertEqual(len(self.calls()), calls)  # --no-sync: no tracker call
        self.tracker({"waiting_prefix": "blocked-by/", "env_prefix": "on/"})
        self.assertEqual(refs("--waiting", "user"), [])
        self.assertIn("# 0 tasks match", self.run_tool("tasks", "--no-sync", "--env", "prod"))

    def whats_left_data(self, days=(20, 20, 20, 1), extra=()):
        """Open issues #7 (waiting on the user), #9 and #12 (in progress, claimed #12) and #13 (in progress), updated
        days[i] days ago; the board says Status."""
        def when(n):
            return (datetime.now(UTC) - timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.serve("gql_issues", [gql_issue(7, "Wait for the key", when(days[0]), labels=["waiting:user"]),
                                  gql_issue(9, "Websocket drops", when(days[1])),
                                  gql_issue(12, "Claimed work", when(days[2])),
                                  gql_issue(13, "Fresh work", when(days[3])), *extra])
        self.serve("issues", [])
        self.board("example", 1, [board_item(9, "in progress"), board_item(12, "In progress"), board_item(13, "In progress")])
        self.tracker({"projects": [{"owner": "example", "number": 1}], "sync_interval_seconds": 0,
                      "fields_interval_seconds": 0})

    def test_whats_left_blocks_and_since_last_time(self):
        self.git("branch", "fix/claimed")
        self.git("checkout", "-q", "fix/claimed")
        (self.project / "claimed.txt").write_text("x\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "Work on the claim")
        self.git("checkout", "-q", "main")
        self.whats_left_data()  # after the branch work: its commit would carry config/tracker.json away
        guard = self.project / ".git/agent-pack-sessions.json"
        guard.write_text(json.dumps({"folders": {}, "files": {}, "claims": {"12": {
            "branch": "fix/claimed", "folder": str(self.project), "at": time.time()}}}))
        for name, unverified in (("2026-12-03-a.md", "Retry on  staging"), ("2026-12-04-b.md", "retry on STAGING"),
                                 ("2026-12-05-c.md", "Only here")):
            (self.project / "docs/agent-memory/sessions" / name).write_text(
                f"# H\n\nDate: {name[:10]}\n\n## Unverified\n\n- {unverified}\n")
        out = self.run_tool("whats-left")
        self.assertLess(out.index("## Waiting on you (1)"), out.index("## Stale work"))
        self.assertIn("#7 - · waiting:user", out)
        self.assertIn("#9 in progress · 20 days", out)  # no claim, no update for 7 days
        self.assertNotIn("#12 ", out)  # claimed
        self.assertNotIn("#13 ", out)  # updated yesterday
        self.assertIn("2 handoffs (newest 2026-12-04-b.md): Retry on staging", out)
        self.assertNotIn("Only here", out)
        self.assertIn("first run, nothing to compare", out)
        self.assertIn("nothing changed", self.run_tool("whats-left"))
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.whats_left_data(extra=[gql_issue(14, "Brand new", now), gql_issue(15, "Gone quickly", now, state="CLOSED",
                                                                                 closedAt=now)])
        data = {n["number"]: n for n in json.loads((self.data / "gql_issues.json").read_text())}
        data[7] = gql_issue(7, "Wait for the key", now, state="CLOSED", labels=["waiting:user"], closedAt=now)
        data[13] = gql_issue(13, "Fresh work", now, comments={"totalCount": 3, "nodes": []})
        self.serve("gql_issues", list(data.values()))
        self.board("example", 1, [board_item(9, "Done"), board_item(12, "In progress"), board_item(13, "In progress")])
        out = self.run_tool("whats-left")
        self.assertIn("#14 Brand new (open)", out)
        self.assertIn("#15 Gone quickly (closed)", out)
        self.assertRegex(out, r"closed \(\d+\)\n#7 Wait for the key")
        self.assertIn("#9 Websocket drops: in progress -> Done", out)
        self.assertIn("#13 Fresh work: +3", out)
        self.assertNotIn("## Waiting on you", out)  # #7 is closed now
        with sqlite3.connect(self.db()) as con:
            self.assertEqual(con.execute("select state from whats_left_seen where ref = '#7'").fetchone()[0], "closed")

    def test_whats_left_cuts_blocks_without_full_and_validates_stale_days(self):
        self.whats_left_data(extra=[gql_issue(20 + n, f"Waiting {n}", "2026-12-08T10:00:00Z", labels=["waiting:user"])
                                    for n in range(11)])
        out = self.run_tool("whats-left")
        self.assertIn("## Waiting on you (12)", out)
        self.assertIn("… 2 more, --full", out)
        self.assertEqual(len([line for line in out.split("## Stale")[0].splitlines() if re.match(r"#\d", line)]), 10)
        full = self.run_tool("whats-left", "--full")
        self.assertNotIn("more, --full", full)
        self.assertIn("Waiting 0", full)
        self.assertNotIn("Waiting 0", out)
        self.tracker({"stale_days": "7"})
        self.run_tool("whats-left", code=2)

    def test_bad_arguments_are_refused(self):
        self.run_tool("find", "x", "--kind", "wiki", code=2)
        self.run_tool("find", "x", "--since", "12/01", code=2)
        self.run_tool("find", "x", "--limit", "0", code=2)
        self.run_tool("tasks", "--field", "Status", code=2)
        self.run_tool("tasks", "--field", "=x", code=2)
        self.run_tool("tasks", "--field", "=x=y", code=2)
        self.run_tool("tasks", "--updated-since", "12/01", code=2)
        self.run_tool("tasks", "--text", "!!", code=2)
        self.run_tool("tasks", "--kind", "comment", code=2)
        (self.project / "config").mkdir()
        (self.project / "config/tracker.json").write_text(json.dumps({"projects": [{"owner": "x"}]}))
        self.run_tool("tasks", "--no-sync", code=2)
        self.assertIn("Tracker: not read (config/tracker.json: projects", self.run_tool("index"))

    def test_paths_that_mask_alike_keep_their_own_file_key(self):
        self.assertNotEqual(file_key(Path(f"/x/{SECRET}.jsonl")), file_key(Path("/x/ghp_" + "c" * 36 + ".jsonl")))
        self.assertNotIn("ghp_", file_key(Path(f"/x/{SECRET}.jsonl")))

    def test_json_values_reads_back_to_back_pages(self):
        self.assertEqual(list(json_values('[{"a": 1}]\n[]\n[{"a": 2}, {"a": 3}]\n')), [{"a": 1}, {"a": 2}, {"a": 3}])
        self.assertEqual(list(json_values('{"data": 1}')), [{"data": 1}])

    def test_a_failed_issue_sync_or_no_sync_leaves_the_whats_left_snapshot_alone(self):
        self.whats_left_data()
        self.run_tool("whats-left")
        with sqlite3.connect(self.db()) as con:
            before = (con.execute("select * from whats_left_seen order by ref").fetchall(),
                      con.execute("select synced_at from sync_state where key = 'whats_left'").fetchone())
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.whats_left_data(extra=[gql_issue(14, "Brand new", now)])
        (self.data / "fail_cursor").write_text("")  # the issue tables cannot be read
        out = self.run_tool("whats-left")
        self.assertIn("Snapshot not updated", out)
        self.assertNotIn("#14 Brand new", out)
        (self.data / "fail_cursor").unlink()
        self.assertIn("Snapshot not updated", self.run_tool("whats-left", "--no-sync"))
        with sqlite3.connect(self.db()) as con:
            after = (con.execute("select * from whats_left_seen order by ref").fetchall(),
                     con.execute("select synced_at from sync_state where key = 'whats_left'").fetchone())
        self.assertEqual(after, before)
        self.assertIn("#14 Brand new (open)", self.run_tool("whats-left"))  # a good sync still reports it, once

    def test_unread_project_fields_keep_the_status_of_the_whats_left_snapshot(self):
        def seen():
            with sqlite3.connect(self.db()) as con:
                return dict(con.execute("select ref, status from whats_left_seen"))

        self.whats_left_data()
        self.run_tool("whats-left")
        before = seen()
        self.assertTrue(any(before.values()))
        (self.data / "no_project_scope").write_text("")
        # another projects list clears the stored fields, and the read that follows fails
        settings = {"sync_interval_seconds": 0, "fields_interval_seconds": 0}
        self.tracker({**settings, "projects": [{"owner": "example", "number": 1}, {"owner": "other", "number": 2}]})
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.whats_left_data(extra=[gql_issue(14, "Brand new", now)])
        self.tracker({**settings, "projects": [{"owner": "example", "number": 1}, {"owner": "other", "number": 2}]})
        out = self.run_tool("whats-left")
        self.assertIn("#14 Brand new (open)", out)  # the rest of the snapshot still works
        self.assertIn("Status changes not compared", out)
        self.assertNotIn("status changed", out)
        self.assertEqual(seen(), {**before, "#14": None})
        (self.data / "no_project_scope").unlink()
        self.board("other", 2, [board_item(14, "Ready")])
        out = self.run_tool("whats-left")
        self.assertNotIn("status changed", out)  # also not for #14, whose Status was unknown
        self.assertNotIn("Status changes not compared", out)
        self.assertEqual(seen(), {**before, "#14": "Ready"})
        with sqlite3.connect(self.db()) as con:  # a sync interrupted before it read the boards
            con.execute("delete from issue_field")
            con.execute("delete from sync_state where key = 'clean:project_fields'")
        self.assertIn("Status changes not compared", self.run_tool("whats-left", "--no-sync"))

    def test_claims_command_replaces_the_pack_claim_registry(self):
        self.whats_left_data()
        settings = {"projects": [{"owner": "example", "number": 1}], "sync_interval_seconds": 0, "fields_interval_seconds": 0}
        self.tracker({**settings, "claims_command": "echo '[9, 12]'"})
        out = self.run_tool("whats-left")
        self.assertNotIn("#9 ", out)  # claimed through the command
        self.tracker({**settings, "claims_command": 'echo \'[{"number": 9, "alive": false}]\''})
        self.assertIn("#9 in progress · 20 days", self.run_tool("whats-left"))
        self.tracker({**settings, "claims_command": "exit 3"})
        self.assertIn("20 days, claims not read", self.run_tool("whats-left"))
        self.tracker({**settings, "claims_command": 5})
        self.run_tool("whats-left", code=2)

    def test_dupes_titles_file_is_read_as_utf8(self):
        self.run_tool("index")
        titles = Path(self.tmp.name) / "titles.txt"
        titles.write_bytes("Cache rotation \u2014 \u043d\u0435\n".encode())
        self.assertIn("#7 issue open", self.run_tool("dupes", "--titles-file", str(titles), "--no-sync"))
        titles.write_bytes(b"\xff\xfe bad\n")
        self.run_tool("dupes", "--titles-file", str(titles), "--no-sync", code=2)

    # Write-through and outbox of sessions.py decide (#264).

    def sessions(self, *args, code=0):
        result = subprocess.run([sys.executable, "-B", str(SESSIONS), "--root", str(self.project), *args],
                                capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def outbox(self):
        with sqlite3.connect(self.db()) as con:
            con.row_factory = sqlite3.Row
            return [dict(r) for r in con.execute("select * from outbox order by id")]

    def writes(self):
        return [c[:3] for c in self.calls() if c[0] == "issue"]

    def test_decide_writes_through_the_issue_row_and_keeps_its_fields(self):
        self.serve_tasks()
        self.run_tool("index")
        self.sessions("decide", "7", "--action", "label", "--text", "urgent")
        self.sessions("decide", "9", "--action", "close", "--text", "done in abc", "--yes")
        issues, children = self.issue_tables()
        self.assertIn(("#7", "urgent"), children["issue_label"])
        self.assertEqual(issues["#7"]["updated"], "2026-12-15T10:01:00Z")
        self.assertIn(("#7", "example/1", "Status", "Ready"), children["issue_field"])  # the board fields stay
        self.assertIn(("#7", "parent", "#3"), children["issue_link"])
        self.assertEqual((issues["#9"]["state"], issues["#9"]["state_reason"]), ("closed", "completed"))
        self.assertIn("#9 issue closed", self.run_tool("find", "websocket", "--no-sync"))
        self.sessions("decide", "7", "--action", "comment", "--text", "x", "--dry-run")
        self.assertEqual(len(self.writes()), 2)  # a dry run writes nothing, and reads nothing either
        self.assertEqual(self.issue_tables()[0]["#7"]["updated"], "2026-12-15T10:01:00Z")

    def test_a_failed_refresh_still_succeeds_with_a_warning(self):
        self.serve_tasks()
        self.run_tool("index")
        (self.data / "fail_refresh").write_text("gh: boom")
        result = self.sessions("decide", "7", "--action", "label", "--text", "urgent")
        self.assertIn("the index row of #7 was not refreshed", result.stderr)
        self.assertNotIn(("#7", "urgent"), self.issue_tables()[1]["issue_label"])
        self.assertEqual(self.outbox(), [])

    def test_an_unreachable_tracker_queues_the_write_and_another_failure_does_not(self):
        self.serve_tasks()
        self.run_tool("index")
        (self.data / "fail_issue_comment").write_text("error connecting to api.github.com")
        result = self.sessions("decide", "7", "--action", "comment", "--text", "not now", code=3)
        self.assertIn("queued in the outbox: 1 #7 comment", result.stdout)
        row = self.outbox()[0]
        self.assertEqual((row["ref"], row["action"], row["text"], row["status"], row["base_updated"], row["sent_parts"]),
                         ("#7", "comment", "not now", "pending", "2026-12-06T10:00:00Z", 0))
        self.sessions("decide", "99", "--action", "comment", "--text", "x", code=3)
        self.assertEqual(self.outbox()[1]["base_updated"], "")  # not in the index: no change check is possible
        (self.data / "fail_issue_comment").write_text(
            "GraphQL: Could not resolve to an issue or pull request with the number of 98. (repository.issue)")
        self.sessions("decide", "98", "--action", "comment", "--text", "x", code=1)
        (self.data / "fail_issue_comment").write_text("HTTP 403: Resource not accessible by integration")
        self.sessions("decide", "7", "--action", "comment", "--text", "x", code=1)
        self.assertEqual(len(self.outbox()), 2)
        listed = self.sessions("outbox").stdout
        self.assertIn("1 pending #7 comment · queued ", listed)
        self.assertIn("# Outbox: 2 pending, 0 held.", listed)

    def test_a_sync_sends_the_pending_writes_oldest_first_and_deletes_them(self):
        self.serve_tasks()
        self.run_tool("index")
        (self.data / "fail_issue_comment").write_text("dial tcp: lookup api.github.com: no such host")
        (self.data / "fail_issue_edit").write_text("API rate limit exceeded for user")
        self.sessions("decide", "7", "--action", "comment", "--text", "first", code=3)
        self.sessions("decide", "7", "--action", "label", "--text", "urgent", code=3)  # the same issue, the same base
        self.sessions("decide", "9", "--action", "label", "--text", "later", code=3)
        for name in ("fail_issue_comment", "fail_issue_edit"):
            (self.data / name).unlink()
        result = self.index_stderr()
        self.assertEqual(self.writes()[-3:], [["issue", "comment", "7"], ["issue", "edit", "7"], ["issue", "edit", "9"]])
        self.assertIn("outbox: 3 sent, 0 pending, 0 held", result.stdout)
        self.assertEqual(self.outbox(), [])
        labels = self.issue_tables()[1]["issue_label"]
        self.assertLessEqual({("#7", "urgent"), ("#9", "later")}, set(labels))
        self.assertIn("# Outbox: empty.", self.sessions("outbox").stdout)

    def test_a_write_whose_issue_changed_is_held_until_the_users_yes(self):
        self.serve_tasks()
        self.run_tool("index")
        (self.data / "fail_issue_comment").write_text("connection reset by peer")
        self.sessions("decide", "7", "--action", "comment", "--text", "not now", code=3)
        (self.data / "fail_issue_comment").unlink()
        nodes = json.loads((self.data / "gql_issues.json").read_text())
        nodes[0]["updatedAt"] = "2026-12-10T10:00:00Z"  # someone else changed #7 meanwhile
        self.serve("gql_issues", nodes)
        tried = len(self.writes())  # the failed attempt of decide
        result = self.index_stderr()
        self.assertIn("held 1: #7 comment: #7 changed on the tracker since it was queued", result.stderr)
        self.assertIn("the change may be this very write", result.stderr)
        self.assertIn("check the issue before sending it again", result.stderr)
        self.assertEqual(self.writes()[tried:], [])
        self.assertEqual(self.outbox()[0]["status"], "held")
        self.assertIn("1 held #7 comment", self.sessions("outbox").stdout)
        self.sessions("outbox", "send")  # held writes are not sent without --held
        self.assertEqual(self.writes()[tried:], [])
        self.sessions("outbox", "send", "--held", "1", code=2)
        self.sessions("outbox", "send", "--held", "1", "--yes")
        self.assertEqual(self.writes()[tried:], [["issue", "comment", "7"]])
        self.assertEqual(self.outbox(), [])

    def test_an_unreachable_send_stops_and_keeps_the_rest(self):
        self.serve_tasks()
        self.run_tool("index")
        (self.data / "fail_issue_comment").write_text("net/http: TLS handshake timeout")
        self.sessions("decide", "7", "--action", "comment", "--text", "one", code=3)
        (self.data / "fail_issue_edit").write_text("HTTP 502: Bad Gateway")
        self.sessions("decide", "9", "--action", "label", "--text", "two", code=3)
        (self.data / "fail_issue_edit").unlink()
        tried = len(self.writes())
        result = self.index_stderr()  # the sync works, the comment still does not
        self.assertIn("the tracker is still unreachable", result.stderr)
        self.assertEqual(self.writes()[tried:], [["issue", "comment", "7"]])
        self.assertEqual([r["status"] for r in self.outbox()], ["pending", "pending"])
        (self.data / "fail").write_text("")  # now the tracker cannot be read at all
        self.sessions("outbox", "send", code=3)
        (self.data / "fail").unlink()
        (self.data / "fail_issue_comment").unlink()
        self.sessions("outbox", "send")
        self.assertEqual(self.writes()[-2:], [["issue", "comment", "7"], ["issue", "edit", "9"]])
        self.assertEqual(self.outbox(), [])

    def test_the_outbox_survives_a_schema_change_and_a_rebuild(self):
        self.run_tool("index", "--local")
        (self.data / "fail").write_text("")
        self.sessions("decide", "7", "--action", "comment", "--text", "kept", code=3)
        with sqlite3.connect(self.db()) as con:
            con.execute("pragma user_version = 1")
        self.run_tool("index", "--local")
        self.assertEqual([r["text"] for r in self.outbox()], ["kept"])
        self.run_tool("index", "--local", "--rebuild")
        self.assertEqual([(r["id"], r["text"]) for r in self.outbox()], [(1, "kept")])
        self.sessions("outbox", "drop", "1", code=2)
        self.assertEqual(len(self.outbox()), 1)
        self.sessions("outbox", "drop", "1", "--yes")
        self.assertEqual(self.outbox(), [])
        self.sessions("outbox", "drop", "1", "--yes", code=1)

    def gitlab_issue_3(self, serve_issue=True):
        self.git("remote", "set-url", "origin", "https://gitlab.com/example/demo.git")
        row = {"iid": 3, "title": "Queue stalls", "description": "", "state": "opened", "author": {"username": "ana"},
               "created_at": "2026-12-06T10:00:00Z", "updated_at": "2026-12-06T10:00:00Z", "web_url": "u3"}
        self.serve("gl_issues", [row])
        self.serve("gl_merge_requests", [])
        self.serve("gl_issues_3_notes", [])
        self.run_tool("index")
        if serve_issue:  # what `glab api projects/:id/issues/3` answers; the fake glab moves its updated_at on a note
            self.serve("gl_issues_3", [row])
        (self.data / "fail_glab_close").write_text("dial tcp: connect: connection refused")
        self.sessions("decide", "3", "--action", "close", "--text", "done", "--yes", code=3)
        return row

    def test_a_gitlab_close_resends_only_the_part_that_failed(self):
        row = self.gitlab_issue_3()
        self.assertEqual(self.outbox()[0]["sent_parts"], 1)
        # the note that went through moved updated_at: the base is taken after it, so the close is not held for it
        self.assertEqual(self.outbox()[0]["base_updated"], "2026-12-20T00:00:00Z")
        (self.data / "fail_glab_close").unlink()
        self.serve("gl_issues_3", [{**row, "state": "closed", "updated_at": "2026-12-20T00:00:00Z"}])
        self.sessions("outbox", "send")
        self.assertEqual(self.writes(), [["issue", "note", "3"], ["issue", "close", "3"], ["issue", "close", "3"]])
        self.assertEqual(self.outbox(), [])
        self.assertEqual(self.issue_tables()[0]["#3"]["state"], "closed")  # the send refreshed the row

    def test_a_gitlab_close_is_held_when_the_issue_cannot_be_read_after_its_note(self):
        row = self.gitlab_issue_3(serve_issue=False)  # the read after the note fails: the base stays empty
        self.assertEqual((self.outbox()[0]["sent_parts"], self.outbox()[0]["base_updated"]), (1, ""))
        (self.data / "fail_glab_close").unlink()
        self.serve("gl_issues_3", [{**row, "updated_at": "2026-12-20T00:00:00Z"}])
        result = self.sessions("outbox", "send")
        self.assertIn("held 1: #3 close", result.stdout)
        self.assertEqual(self.writes(), [["issue", "note", "3"], ["issue", "close", "3"]])

    def queue_for_an_unindexed_issue(self):
        """A write of #7 queued while the index does not know the issue yet (no base_updated), then the tracker is back."""
        self.serve_tasks()
        self.run_tool("index", "--local")
        (self.data / "fail_issue_comment").write_text("net/http: TLS handshake timeout")
        self.sessions("decide", "7", "--action", "comment", "--text", "maybe applied", code=3)
        (self.data / "fail_issue_comment").unlink()
        self.assertEqual(self.outbox()[0]["base_updated"], "")

    def test_a_write_queued_for_an_unknown_issue_is_held_not_sent_blind(self):
        self.queue_for_an_unindexed_issue()
        tried = len(self.writes())
        result = self.sessions("outbox", "send")
        self.assertIn("held 1: #7 comment: #7 was queued without a known state of the issue", result.stdout)
        self.assertIn("check the issue before sending it again", result.stdout)
        self.assertEqual(self.writes()[tried:], [])
        self.assertEqual(self.outbox()[0]["status"], "held")

    def test_held_rows_show_in_every_send_and_in_the_index_footer(self):
        self.queue_for_an_unindexed_issue()
        self.sessions("outbox", "send")  # holds it
        again = self.sessions("outbox", "send").stdout  # a later run still says so, with the row's note
        self.assertIn("held 1: #7 comment: #7 was queued without a known state", again)
        self.assertIn("outbox: 0 pending, 1 held", self.run_tool("index"))

    def test_only_index_and_outbox_send_send_queued_writes(self):
        self.serve_tasks()
        self.run_tool("index")
        (self.data / "fail_issue_comment").write_text("connection reset by peer")
        self.sessions("decide", "7", "--action", "comment", "--text", "later", code=3)
        (self.data / "fail_issue_comment").unlink()
        self.tracker({"sync_interval_seconds": 0})  # a query syncs the tracker every time: it may read, never write
        tried, before = len(self.writes()), len(self.calls())
        for command in (["find", "rotation"], ["tasks"], ["dupes", "cache rotation"], ["related", "scripts/cache.py"], ["whats-left"]):
            out = self.run_tool(*command)
            self.assertEqual(self.writes()[tried:], [], command)
            self.assertIn("Queued tracker writes, not sent by a query: outbox: 1 pending, 0 held", out, command)
        self.assertGreater(len(self.calls()), before)  # the queries did read from the tracker
        self.assertEqual(len(self.outbox()), 1)
        self.assertIn("outbox: 1 sent", self.run_tool("index"))
        self.assertEqual(self.writes()[tried:], [["issue", "comment", "7"]])

    def test_send_without_a_tracker_exits_0_with_a_note(self):
        bare = Path(self.tmp.name) / "work/bare"
        bare.mkdir()
        result = subprocess.run([sys.executable, "-B", str(SESSIONS), "--root", str(bare), "outbox", "send"],
                                capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("# Outbox: no tracker", result.stdout)

    def test_rebuilding_an_unreadable_index_keeps_the_old_file_aside(self):
        self.run_tool("index", "--local")
        self.db().write_bytes(b"this is not a database" * 100)
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "index", "--local", "--rebuild"],
                                capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        kept = list(self.db().parent.glob("index.db.corrupt-*"))
        self.assertEqual(len(kept), 1)
        self.assertIn(str(kept[0]), result.stderr)
        self.assertEqual(kept[0].stat().st_mode & 0o777, 0o600)
        self.assertIn(b"not a database", kept[0].read_bytes())
        self.assertEqual(self.outbox(), [])  # the new index works

    def test_rebuilding_an_unreadable_index_keeps_its_wal_with_it(self):
        self.run_tool("index", "--local")
        db = self.db()
        db.write_bytes(b"this is not a database" * 100)
        for suffix in ("-wal", "-shm"):
            db.with_name(db.name + suffix).write_bytes(b"committed rows" + suffix.encode())
        self.run_tool("index", "--local", "--rebuild")
        kept = sorted(p.name for p in db.parent.glob("index.db.corrupt-*"))
        self.assertEqual(len(kept), 3, kept)
        stem = kept[0]
        self.assertEqual(kept, [stem, stem + "-shm", stem + "-wal"])
        self.assertIn(b"committed rows-wal", (db.parent / (stem + "-wal")).read_bytes())

    def test_json_queries_report_queued_writes_on_stderr_and_keep_stdout_json(self):
        self.serve_tasks()
        self.run_tool("index")
        (self.data / "fail_issue_comment").write_text("connection reset by peer")
        self.sessions("decide", "7", "--action", "comment", "--text", "later", code=3)
        (self.data / "fail_issue_comment").unlink()
        tried = len(self.writes())
        for command in (["tasks", "--format", "json"], ["dupes", "cache rotation", "--json"]):
            result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), *command],
                                    capture_output=True, text=True, env=self.env)
            self.assertEqual(result.returncode, 0, result.stderr)
            json.loads(result.stdout)
            self.assertIn("outbox: 1 pending, 0 held", result.stderr, command)
        self.assertEqual(self.writes()[tried:], [])

    def test_whats_left_no_save_leaves_the_snapshot_of_the_next_run(self):
        self.whats_left_data()
        self.run_tool("whats-left")
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.whats_left_data(extra=[gql_issue(14, "Brand new", now)])
        out = self.run_tool("whats-left", "--no-save")
        self.assertIn("#14 Brand new (open)", out)
        self.assertIn("Snapshot not updated (--no-save)", out)
        self.assertIn("#14 Brand new (open)", self.run_tool("whats-left"))  # the next run still reports it
        self.assertNotIn("#14 Brand new", self.run_tool("whats-left"))


if __name__ == "__main__":
    unittest.main()
