"""The local search index against a fixture project: Git commits, handoffs and notes, Claude Code and Codex sessions and
a fake `gh` that serves issues, PRs, comments and reviews and logs its calls."""
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from search_index import file_key, fts_query, issue_node, json_values

SCRIPT = Path(__file__).with_name("search_index.py")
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
if args[0] == "graphql":
    if not any("issues(first" in a for a in args):
        print((data / "reviews.json").read_text())
        sys.exit()
    if (data / "no_project_scope").exists() and any("projectItems" in a for a in args):
        sys.exit("gh: Your token has not been granted the required scopes to execute this query. The 'projectItems'"
                 " field requires one of the following scopes: ['read:project']")
    # The issue query: gql_issues.json is a flat node list served two per page, filtered by since, cursor = offset.
    value = lambda name: next((a.split("=", 1)[1] for a in args if a.startswith(name + "=")), "")
    path = data / "gql_issues.json"
    found = [n for n in (json.loads(path.read_text()) if path.exists() else []) if n["updatedAt"] >= value("since")]
    if not any("projectItems" in a for a in args):
        found = [{k: v for k, v in n.items() if k != "projectItems"} for n in found]
    start = int(value("cursor") or 0)
    more = start + 2 < len(found)
    print(json.dumps({"data": {"rateLimit": {"cost": 1, "remaining": 4990 - start}, "repository": {"issues": {
        "pageInfo": {"hasNextPage": more, "endCursor": str(start + 2) if more else None},
        "nodes": found[start:start + 2]}}}}))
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


def gql_issue(number, title, updated, state="OPEN", labels=(), assignees=(), status=None, project=("example", 1),
              **extra):
    """One issue node as the GraphQL issue query returns it."""
    values = [{}, {"field": {"name": "Title"}, "text": title}]  # {} is a value type the query does not read
    if status:
        values.append({"field": {"name": "Status"}, "name": status})
    node = {"number": number, "title": title, "body": f"Body of {title}", "state": state, "stateReason": None,
            "createdAt": "2026-12-01T10:00:00Z", "updatedAt": updated, "closedAt": None,
            "url": f"https://github.com/example/demo/issues/{number}", "author": {"login": "ana"}, "milestone": None,
            "labels": {"nodes": [{"name": n} for n in labels]}, "assignees": {"nodes": [{"login": n} for n in assignees]},
            "comments": {"totalCount": 0, "nodes": []},
            "projectItems": {"nodes": [{"project": {"number": project[1], "owner": {"login": project[0]}},
                                        "fieldValues": {"nodes": values}}]},
            "closedByPullRequestsReferences": {"nodes": []}, "linkedBranches": {"nodes": []}, "parent": None,
            "subIssues": {"nodes": []}}
    return {**node, **extra}


class SearchIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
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

    def serve_tasks(self):
        """Issues #7 (open, rich), #9 (open) and #11 (closed) for the issue query; PR #8 keeps the REST path."""
        self.serve("gql_issues", [
            gql_issue(7, "Refresh cache rotation", "2026-12-06T10:00:00Z", labels=["bug", "waiting:user", "env:staging"],
                      assignees=["bo"], status="Ready", milestone={"title": "Q1"},
                      comments={"totalCount": 2, "nodes": [{"createdAt": "2026-12-06T11:00:00Z"}]},
                      closedByPullRequestsReferences={"nodes": [{"number": 8}]},
                      linkedBranches={"nodes": [{"ref": {"name": "fix/cache"}}]}, parent={"number": 3},
                      subIssues={"nodes": [{"number": 10}]}),
            gql_issue(9, "Websocket drops", "2026-12-08T10:00:00Z", labels=["env:prod"], status="In progress",
                      project=("other", 2), createdAt="2026-12-05T10:00:00Z"),
            gql_issue(11, "Old export bug", "2026-12-09T10:00:00Z", state="CLOSED", labels=["bug"], stateReason="COMPLETED",
                      closedAt="2026-12-09T10:00:00Z")])
        self.serve("issues", [
            issue(7, "Refresh cache rotation", "Rotate the cache daily.", "2026-12-06T10:00:00Z"),
            issue(9, "Websocket drops", "", "2026-12-08T10:00:00Z"),
            {**issue(8, "Billing export", "Fix the export", "2026-12-07T10:00:00Z", state="closed",
                     pull={"merged_at": "2026-12-07T10:00:00Z"}),
             "labels": [{"name": "bug"}], "assignees": [{"login": "cy"}], "comments": 1, "milestone": None}])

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
            self.assertEqual(con.execute("pragma user_version").fetchone()[0], 2)
            con.execute("drop table issue")
            con.execute("pragma user_version = 1")  # an index written by the schema before the issue tables
        self.run_tool("index", "--local")
        with sqlite3.connect(self.db()) as con:
            tables = {r[0] for r in con.execute("select name from sqlite_master where type = 'table'")}
        self.assertLessEqual({"docs", "issue", "issue_label", "issue_assignee", "issue_field", "issue_link"}, tables)

    def test_graphql_pages_fill_the_issue_tables_and_prs_come_from_rest(self):
        self.serve_tasks()
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "index"],
                                capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("GitHub GraphQL issues: 2 pages, 2 points used, 4988 left", result.stderr)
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
        self.assertIn(("#7", "example/1", "Status", "Ready"), children["issue_field"])
        self.assertIn(("#9", "other/2", "Status", "In progress"), children["issue_field"])
        self.assertEqual([r for r in children["issue_link"] if r[0] == "#7"],
                         [("#7", "branch", "fix/cache"), ("#7", "closed_by_pr", "#8"), ("#7", "parent", "#3"),
                          ("#7", "sub_issue", "#10")])
        (self.project / "config").mkdir()
        (self.project / "config/tracker.json").write_text(json.dumps({"projects": [{"owner": "Example", "number": 1}]}))
        self.run_tool("index", "--rebuild")
        fields = self.issue_tables()[1]["issue_field"]
        self.assertIn(("#7", "example/1", "Status", "Ready"), fields)
        self.assertFalse([f for f in fields if f[0] == "#9"], fields)  # other/2 is not a named project
        (self.data / "no_project_scope").write_text("")  # gh's default token: no read:project
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "index", "--rebuild"],
                                capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("project fields not read: the token lacks read:project", result.stderr)
        issues, children = self.issue_tables()
        self.assertEqual((set(issues), children["issue_field"]), ({"#7", "#8", "#9", "#11"}, []))
        self.assertIn(("#7", "env:staging"), children["issue_label"])

    def test_issue_node_reads_every_field_value_type(self):
        values = [{"field": {"name": "Due"}, "date": "2026-12-31"}, {"field": {"name": "Points"}, "number": 3.0},
                  {"field": {"name": "Ratio"}, "number": 0.5}, {"field": {"name": "Sprint"}, "title": "Sprint 4"},
                  {"field": {"name": "Note"}, "text": "x"}, {"name": "no field"}]
        node = gql_issue(1, "T", "2026-12-01T10:00:00Z")
        node["projectItems"]["nodes"][0]["fieldValues"]["nodes"] = values
        self.assertEqual(issue_node(node, [])[1]["issue_field"],
                         [("example/1", "Due", "2026-12-31"), ("example/1", "Points", "3"), ("example/1", "Ratio", "0.5"),
                          ("example/1", "Sprint", "Sprint 4"), ("example/1", "Note", "x")])
        self.assertEqual(issue_node(node, [{"owner": "other", "number": 1}])[1]["issue_field"], [])

    def test_an_updated_issue_replaces_its_child_rows(self):
        self.serve_tasks()
        self.run_tool("index")
        self.serve("gql_issues", [gql_issue(7, "Refresh cache rotation", "2026-12-10T10:00:00Z", labels=["docs"],
                                            status="Done", state="CLOSED", closedAt="2026-12-10T10:00:00Z")])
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
        (self.project / "config").mkdir()
        (self.project / "config/tracker.json").write_text(json.dumps({"waiting_prefix": "blocked-by/", "env_prefix": "on/"}))
        self.assertEqual(refs("--waiting", "user"), [])
        self.assertIn("# 0 tasks match", self.run_tool("tasks", "--no-sync", "--env", "prod"))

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


if __name__ == "__main__":
    unittest.main()
