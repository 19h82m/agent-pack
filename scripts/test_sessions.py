"""Native session reading against fixture Claude Code, Codex, OpenCode and Antigravity homes."""
import contextlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sessions import agy_id, claude_text, redact, section_items, typed

SCRIPT = Path(__file__).with_name("sessions.py")


def results(output):
    """Result lines of a search, without its # summary."""
    return [line for line in output.splitlines() if not line.startswith("# ")]


def jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows) + "not json\n")


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.project = base / "work/my.project"
        self.project.mkdir(parents=True)
        self.claude, self.codex = base / "claude", base / "codex"
        cwd = str(self.project)
        def user(text, **extra):
            return {"type": "user", "cwd": cwd, "timestamp": "2026-10-26T10:00:01Z", "message": {"role": "user", "content": text}, **extra}
        jsonl(self.claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd) / "aaaa1111.jsonl", [
            {"type": "ai-title", "aiTitle": "Fixture title"},
            user("<command-name>/model</command-name>\n<command-message>model</command-message>\n<command-args></command-args>"),
            user("<local-command-stdout>Set model</local-command-stdout>"),
            user("<bash-input>git status</bash-input>"),
            user("<bash-stdout>clean</bash-stdout><bash-stderr></bash-stderr>"),
            user("<pasted_content id=\"x\">CI passed</pasted_content id=\"x\">\nPlease continue"),
            user("Meta text", isMeta=True),
            user("Subagent prompt", isSidechain=True),
            user([{"type": "tool_result", "content": "secret tool output"}]),
            {"type": "assistant", "cwd": cwd, "timestamp": "2026-10-26T10:00:02Z", "message": {"content": [
                {"type": "thinking", "thinking": "hidden"}, {"type": "text", "text": "Fixed the TOKEN check"},
                {"type": "text", "text": "Used api_key=abc123 and ghp_" + "a" * 36},
                {"type": "tool_use", "name": "Bash", "input": {}}]}},
        ])
        meta = lambda **p: {"type": "session_meta", "timestamp": "2026-10-26T09:00:00Z", "payload": {"cwd": cwd, **p}}
        def message(role, kind, text):
            return {"type": "response_item", "timestamp": "2026-10-26T09:00:01Z", "payload": {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}}
        jsonl(self.codex / "sessions/2026/10/26/rollout-a.jsonl", [
            meta(id="bbbb2222"),
            message("developer", "input_text", "Developer instructions"),
            message("user", "input_text", "# AGENTS.md instructions for the project"),
            message("user", "input_text", "<environment_context>cwd</environment_context>"),
            message("user", "input_text", "Analyze the token flow"),
            message("assistant", "output_text", "The flow is fine"),
            {"type": "response_item", "timestamp": "2026-10-26T09:00:02Z", "payload": {"type": "function_call", "name": "shell"}},
        ])
        jsonl(self.codex / "sessions/2026/10/26/rollout-b.jsonl", [meta(id="cccc3333", parent_thread_id="bbbb2222"), message("user", "input_text", "Review token handling")])
        jsonl(self.codex / "archived_sessions/rollout-c.jsonl", [{**meta(id="dddd4444"), "payload": {"cwd": cwd + "-other", "id": "dddd4444"}}, message("user", "input_text", "Other project")])
        self.data = base / "data"
        (self.data / "opencode").mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(self.data / "opencode/opencode.db")) as db, db:
            db.executescript("create table session_v2 (id, title, directory, parent_id, time_created);"
                             "create table session_message (id, session_id, type, seq, time_created, data);")
            db.executemany("insert into session_v2 values (?, ?, ?, ?, ?)", [
                ("ses_eeee5555", "OpenCode title", cwd + "/src", None, 1), ("ses_ffff6666", "Child", cwd, "ses_eeee5555", 2),
                ("ses_gggg7777", "Elsewhere", "/elsewhere", None, 3)])
            stamp = 1792000000000  # 2026-10-14
            db.executemany("insert into session_message values (?, ?, ?, ?, ?, ?)", [
                ("m0", "ses_eeee5555", "system", 1, stamp, '{"text": "system prompt"}'),
                ("m1", "ses_eeee5555", "user", 2, stamp, '{"text": "Explain the token cache"}'),
                ("m2", "ses_eeee5555", "assistant", 3, stamp + 1, json.dumps({"content": [
                    {"type": "reasoning", "text": "private reasoning"},
                    {"type": "tool", "name": "read", "state": {"output": "file body"}},
                    {"type": "text", "text": "It caches per user"}]})),
                ("m3", "ses_ffff6666", "user", 1, stamp, '{"text": "Child token task"}'),
                ("m4", "ses_gggg7777", "user", 1, stamp, '{"text": "Other token work"}')])

    def tearDown(self):
        self.tmp.cleanup()

    def run_tool(self, *args, code=0, root=None):
        env = {"CLAUDE_CONFIG_DIR": str(self.claude), "CODEX_HOME": str(self.codex), "XDG_DATA_HOME": str(self.data),
               "HOME": self.tmp.name, "TZ": "UTC", "PATH": "/usr/bin:/bin"}
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(root or self.project), *args],
                                capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout

    def snapshot(self):
        return {p: p.stat().st_mtime_ns for p in Path(self.tmp.name).rglob("*")}

    def test_root_given_through_a_symlink_or_resolved_finds_the_same_sessions(self):
        # On macOS a temp path reads /var/... but resolves to /private/var/...; the root as given must still match.
        expected = self.run_tool("list").splitlines()
        self.assertEqual(len(expected), 3)
        real = self.project.resolve()
        if real == self.project:  # the recorded cwd is the physical path, so a symlinked root must resolve to it
            link = Path(self.tmp.name) / "link"
            link.symlink_to(real)
            self.assertEqual(self.run_tool("list", root=link).splitlines(), expected)

    def test_null_or_non_string_timestamps_do_not_crash(self):
        # A record may carry "timestamp": null (or a number); before, when() raised TypeError on list and show.
        cwd = str(self.project)
        jsonl(self.claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd) / "nnnn0000.jsonl", [
            {"type": "user", "cwd": cwd, "timestamp": None, "message": {"role": "user", "content": "Null stamp prompt"}},
            {"type": "assistant", "cwd": cwd, "timestamp": 5, "message": {"content": [{"type": "text", "text": "Answer"}]}}])
        jsonl(self.codex / "sessions/2026/10/27/rollout-n.jsonl", [
            {"type": "session_meta", "timestamp": None, "payload": {"cwd": cwd, "id": "nnnn1111"}},
            {"type": "response_item", "timestamp": None,
             "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Codex null stamp"}]}}])
        listed = self.run_tool("list")
        self.assertIn("?  claude       nnnn0000", listed)  # unknown time
        self.assertIn("?  codex        nnnn1111        1 turns  Codex null stamp", listed)
        self.assertIn("Null stamp prompt", self.run_tool("show", "nnnn0000"))
        self.assertIn("Codex null stamp", self.run_tool("show", "nnnn1111"))
        self.assertIn("Null stamp prompt", self.run_tool("search", "Null stamp"))

    def test_a_claude_session_without_ai_title_is_titled_from_its_first_prompt(self):
        # Before, such a session listed with an empty title; a leading slash command or shell input is not a title.
        cwd = str(self.project)
        user = lambda text: {"type": "user", "cwd": cwd, "timestamp": "2026-10-27T10:00:00Z",
                             "message": {"role": "user", "content": text}}
        folder = self.claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd)
        jsonl(folder / "tttt0000.jsonl", [
            user("<command-name>/clear</command-name>\n<command-args></command-args>"),
            user("<bash-input>git status</bash-input>"), user("Fix the queue summary"), user("Second prompt")])
        jsonl(folder / "tttt1111.jsonl", [user("<command-name>/model</command-name>\n<command-args>opus</command-args>")])
        listed = self.run_tool("list")
        self.assertIn("claude       tttt0000        4 turns  Fix the queue summary", listed)
        self.assertIn("claude       tttt1111        1 turns  /model opus", listed)  # nothing typed: the command itself

    def test_list_matches_project_and_skips_subagents(self):
        before = self.snapshot()
        lines = self.run_tool("list").splitlines()
        self.assertEqual(len(lines), 3, lines)
        self.assertIn("opencode     ses_eeee5555    1 turns  OpenCode title", lines[0])
        self.assertIn("codex        bbbb2222        1 turns  Analyze the token flow", lines[1])
        self.assertIn("claude       aaaa1111        3 turns  Fixture title", lines[2])
        threads = self.run_tool("--all-threads", "list")
        self.assertIn("cccc3333", threads)
        self.assertIn("ses_ffff6666", threads)
        self.assertNotIn("ses_gggg7777", threads)
        self.assertEqual(self.snapshot(), before)

    def test_stats_sums_claude_tokens_by_main_session_and_subagent_type(self):
        folder = self.claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(self.project))
        cwd = str(self.project)
        def reply(msg_id, model, day, i, read, write, out, **extra):
            return {"type": "assistant", "cwd": cwd, "timestamp": f"2026-11-{day}T10:00:00Z", **extra,
                    "message": {"id": msg_id, "model": model, "content": [], "usage": {
                        "input_tokens": i, "cache_read_input_tokens": read, "cache_creation_input_tokens": write,
                        "output_tokens": out}}}
        first = reply("msg_1", "claude-opus-5-5", "01", 10, 100, 20, 5)
        jsonl(folder / "s1.jsonl", [first, first, reply("msg_2", "claude-opus-5-5", "03", 1, 1, 1, 1),
                                    reply("msg_s", "<synthetic>", "03", 0, 0, 0, 0)])
        jsonl(folder / "s1/subagents/agent-x.jsonl", [reply("msg_3", "claude-haiku-5-5", "01", 2, 30, 4, 6, isSidechain=True)])
        (folder / "s1/subagents/agent-x.meta.json").write_text('{"agentType": "ap-explorer"}')
        jsonl(folder / "s1/subagents/agent-y.jsonl", [reply("msg_4", "claude-sonnet-5-5", "02", 0, 10, 0, 0, isSidechain=True)])
        jsonl(folder / "s2.jsonl", [{**reply("msg_5", "claude-opus-5-5", "01", 9, 9, 9, 9), "cwd": cwd + "-other"}])
        before = self.snapshot()
        rows = [[cell.strip() for cell in line.strip("|").split("|")]
                for line in self.run_tool("stats").splitlines() if line.startswith("| ") and "---" not in line]
        self.assertEqual(rows[0], ["who", "model", "replies", "input", "cache read", "cache write", "output", "share"])
        self.assertEqual(rows[1:], [
            ["main", "claude-opus-5-5", "2", "11", "101", "21", "6", "72.8 %"],
            ["ap-explorer", "claude-haiku-5-5", "1", "2", "30", "4", "6", "22.0 %"],
            ["subagent", "claude-sonnet-5-5", "1", "0", "10", "0", "0", "5.2 %"],
            ["total", "", "4", "13", "141", "25", "12", "100.0 %"]])
        since = self.run_tool("stats", "--since", "2026-11-02", "--until", "2026-11-02")
        self.assertIn("| subagent | claude-sonnet-5-5 | 1 |", since)
        self.assertNotIn("claude-opus-5-5", since)
        self.assertIn("no Claude Code replies with usage", self.run_tool("stats", "--since", "2027-01-01"))
        self.run_tool("--client", "codex", "stats", code=2)
        self.run_tool("stats", "--since", "11/02", code=2)
        self.assertEqual(self.snapshot(), before)

    def test_show_prints_claude_questions_and_answers(self):
        cwd = str(self.project)
        def row(kind, second, content, **extra):
            return {"type": kind, "cwd": cwd, "timestamp": f"2026-10-26T11:00:0{second}Z", "message": {"content": content}, **extra}
        def ask(call, second, *questions):
            return row("assistant", second, [{"type": "tool_use", "id": call, "name": "AskUserQuestion", "input": {"questions": [
                {"question": q, "header": "H", "options": [{"label": "queue", "description": "after the walk"}, {"label": "skip"}]}
                for q in questions]}}])
        def result(call, second, text, **extra):
            return row("user", second, [{"type": "tool_result", "tool_use_id": call, "content": text}], **extra)
        jsonl(self.claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd) / "hhhh8888.jsonl", [
            row("user", 0, "Start the walk"),
            ask("q1", 1, "Item 4: what now?", "Which variant?"),
            result("q1", 2, "Your questions have been answered: wrapper", toolUseResult={
                "questions": [], "answers": {"Item 4: what now?": "queue", "Which variant?": "my own words, api_key=abc123"}}),
            ask("q2", 3, "Item 5: what now?"),
            result("q2", 4, "The user doesn't want to proceed. To tell you how, the user said:\nwhich decisions are these", toolUseResult="Error: text", is_error=True),
            row("assistant", 5, [{"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "hidden command"}}]),
            result("b1", 6, "hidden output", toolUseResult={"answers": {"hidden question": "hidden answer"}}),
            {"type": "assistant", "cwd": cwd, "timestamp": "2026-10-26T11:00:07Z", "message": {"content": [
                {"type": "tool_use", "id": "q3", "name": "AskUserQuestion", "input": {"questions": "malformed"}}]}},
            result("q3", 8, [{"type": "text", "text": "list content"}], toolUseResult={"answers": "malformed"}),
        ])
        text = self.run_tool("show", "hhhh")
        for kept in ("Item 4: what now?\n- queue: after the walk\n- skip", "Which variant?", "Item 4: what now? -> queue",
                     "Which variant? -> my own words", "which decisions are these", "list content"):
            self.assertIn(kept, text)
        for dropped in ("hidden", "wrapper", "abc123", "want to proceed"):
            self.assertNotIn(dropped, text)
        self.assertLess(text.index("- skip"), text.index("-> queue"))
        self.assertIn("abc123", self.run_tool("--raw", "show", "hhhh"))
        self.assertIn("1 matches", self.run_tool("search", "my own words"))

    def test_show_keeps_typed_text_only(self):
        text = self.run_tool("show", "aaaa", "--tools")
        for kept in ("/model", "! git status", "CI passed\nPlease continue", "Fixed the TOKEN check", "[Bash]"):
            self.assertIn(kept, text)
        for dropped in ("Set model", "clean", "Meta text", "Subagent prompt", "secret tool output", "hidden", "pasted_content"):
            self.assertNotIn(dropped, text)
        codex = self.run_tool("show", "bbbb")
        self.assertIn("Analyze the token flow", codex)
        self.assertNotIn("AGENTS.md", codex)
        self.assertNotIn("Developer instructions", codex)
        opencode = self.run_tool("show", "ses_eeee", "--tools")
        for kept in ("Explain the token cache", "[read]", "It caches per user", "## user · 2026-10-14"):
            self.assertIn(kept, opencode)
        self.assertNotIn("private reasoning", opencode)
        self.assertNotIn("file body", opencode)
        self.assertNotIn("system prompt", opencode)

    def test_output_masks_likely_secrets_unless_raw(self):
        masked = self.run_tool("show", "aaaa")
        self.assertIn("Used api_key=[REDACTED] and [REDACTED]", masked)
        self.assertNotIn("abc123", masked)
        self.assertNotIn("abc123", self.run_tool("search", "api_key"))
        self.assertIn("api_key=abc123 and ghp_" + "a" * 36, self.run_tool("--raw", "show", "aaaa"))

    def test_redact_patterns(self):
        key = "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----"
        jwt = "eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl"  # allow-secret
        for secret in ("sk-ant-" + "x" * 30, "github_pat_" + "x" * 30, "AKIA" + "A" * 16, "xoxb-1234567890-abc", jwt,  # allow-secret
                       "glpat-" + "x" * 20, "hf_" + "x" * 34, "npm_" + "x" * 36, "AIza" + "x" * 35):
            self.assertEqual(redact(f"use {secret} here"), "use [REDACTED] here")
        self.assertEqual(redact(f"key:\n{key}\nend"), "key:\n[REDACTED PRIVATE KEY]\nend")
        self.assertEqual(redact('password: "a b c" Token=xyz'), 'password: [REDACTED] Token=[REDACTED]')
        plain = "Fix the token flow in task-runner; tokens: none; Bearer authentication; basic setup"
        self.assertEqual(redact(plain), plain)

    def test_redact_prefixed_names_headers_and_urls(self):
        for text, masked in (("DB_PASSWORD=hunter2", "DB_PASSWORD=[REDACTED]"),
                             ("export MY_API_KEY=abc123", "export MY_API_KEY=[REDACTED]"),
                             ("AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI", "AWS_SECRET_ACCESS_KEY=[REDACTED]"),
                             ("GITHUB_TOKEN=abc123", "GITHUB_TOKEN=[REDACTED]"),
                             ("client_secret: abc123", "client_secret: [REDACTED]"),
                             ('{"client-secret": "abc123", "id": 1}', '{"client-secret": [REDACTED], "id": 1}'),
                             ("Authorization: Bearer abc.def", "Authorization: Bearer [REDACTED]"),
                             ("Authorization: Basic dXNlcjpwYXNz", "Authorization: Basic [REDACTED]"),
                             ("curl -H 'X: Bearer abcdefghijklmnopqrstu'", "curl -H 'X: Bearer [REDACTED]'"),
                             ("postgres://app:s3cret@db:5432/app", "postgres://app:[REDACTED]@db:5432/app")):  # allow-secret
            with self.subTest(text=text):
                self.assertEqual(redact(text), masked)

    def test_search_and_errors(self):
        hits = results(self.run_tool("search", "token"))
        self.assertEqual([line.split()[2] for line in hits], ["opencode", "codex", "claude"])
        self.assertEqual(len(results(self.run_tool("--client", "claude", "search", "token"))), 1)
        self.run_tool("show", "zzzz", code=1)
        self.run_tool("search", "(", code=2)

    def test_html_xml_and_markdown_are_kept_but_injected_blocks_are_not(self):
        for text in ('<main>Fix this layout</main>', '<xml>Inspect this</xml>',
                     '<environment_contextual>user example</environment_contextual>',
                     '# AGENTS.md instructions are unclear; explain them'):
            with self.subTest(text=text):
                self.assertTrue(typed(text))
                self.assertEqual(claude_text(text), text)
        for text in ('<environment_context>cwd</environment_context>',
                     '  <system-reminder>injected</system-reminder>',
                     '<local-command-stdout>output</local-command-stdout>',
                     '<bash-stderr>error</bash-stderr>',
                     '# AGENTS.md instructions for /project\n<INSTRUCTIONS>rules</INSTRUCTIONS>'):
            with self.subTest(text=text):
                self.assertFalse(typed(text))
                self.assertIsNone(claude_text(text))

    def test_show_preserves_pasted_html_in_each_client(self):
        text = '<main>Fix this layout</main>'
        claude = next((self.claude / 'projects').rglob('aaaa1111.jsonl'))
        codex = self.codex / 'sessions/2026/10/26/rollout-a.jsonl'
        rows = [(claude, {'type': 'user', 'cwd': str(self.project), 'timestamp': '2026-10-26T10:01:00Z',
                         'message': {'content': text}}),
                (codex, {'type': 'response_item', 'timestamp': '2026-10-26T10:01:00Z',
                         'payload': {'type': 'message', 'role': 'user',
                                     'content': [{'type': 'input_text', 'text': text}]}})]
        for path, row in rows:
            with path.open('a') as stream:
                stream.write(json.dumps(row) + '\n')
        with contextlib.closing(sqlite3.connect(self.data / 'opencode/opencode.db')) as db, db:
            db.execute('insert into session_message values (?, ?, ?, ?, ?, ?)',
                       ('html', 'ses_eeee5555', 'user', 4, 1792000000001, json.dumps({'text': text})))
        for sid in ('aaaa', 'bbbb', 'ses_eeee'):
            with self.subTest(session=sid):
                self.assertIn(text, self.run_tool('show', sid))


    def test_opencode_1_database_is_reported_as_unreadable(self):
        with contextlib.closing(sqlite3.connect(self.data / "opencode/opencode.db")) as db, db:
            db.executescript("drop table session_v2; drop table session_message;"
                             "create table session (id, title, directory, parent_id, time_created);")
        self.assertIn("# Incomplete: 1 unreadable files or databases", self.run_tool("search", "token"))

    def test_search_limit_keeps_the_newest_and_the_summary_counts_and_names_sources(self):
        output = self.run_tool("search", "token", "--limit", "2")
        self.assertEqual([line.split()[2] for line in results(output)], ["codex", "claude"])
        self.assertIn("# 3 matches in 3 sessions or documents; showing 2 newest (--limit 2).", output)
        self.assertIn("# Searched: claude 1 sessions; codex 1 sessions; opencode 1 sessions; antigravity no history folder.",
                      output)
        self.assertIn("malformed records skipped", output)
        self.assertEqual(len(results(self.run_tool("search", "token", "--limit", "0"))), 3)
        self.run_tool("search", "token", "--limit", "-1", code=2)

    def test_missing_and_unreadable_sources_are_not_an_empty_result(self):
        (self.data / "opencode/opencode.db").unlink()
        output = self.run_tool("search", "nothing-matches-this")
        self.assertIn("# 0 matches", output)
        self.assertIn("opencode no database", output)
        (self.data / "opencode/opencode.db").write_text("not a database")
        self.assertIn("# Incomplete: 1 unreadable files or databases", self.run_tool("search", "token"))
        absent = str(Path(self.tmp.name) / "absent")
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "search", "x"],
                                capture_output=True, text=True,
                                env={"CLAUDE_CONFIG_DIR": absent, "CODEX_HOME": absent, "XDG_DATA_HOME": absent,
                                     "HOME": absent, "PATH": "/usr/bin:/bin"})
        self.assertIn("claude no history folder; codex no history folder; opencode no database; antigravity no history folder",
                      result.stdout)

    def test_memory_notes_and_handoffs_are_searched_and_shown(self):
        memory = self.project / "docs/agent-memory"
        (memory / "sessions").mkdir(parents=True)
        (memory / "README.md").write_text("# Index\n\nСледваща стъпка в индекса\n")
        (memory / "deploy.md").write_text("# Deploy\n\nStatus: candidate\nUpdated: 2026-10-20\n\n## Open\n\nПровери деплоя.\n")
        (memory / "sessions/2026-11-01-deploy.md").write_text(
            "# Deploy handoff\n\nDate: 2026-11-01\n\n## Next step\n\nСледваща стъпка: пусни тестовете (и\u0306).\n")
        self.assertNotIn("note:", self.run_tool("search", "деплоя"))
        output = self.run_tool("--memory", "search", "СЛЕДВАЩА")
        self.assertEqual(len(results(output)), 1)
        self.assertIn("handoff      handoff:2026-11-01-deploy  handoff", output)
        self.assertIn("memory 2 notes and handoffs", output)
        self.assertIn("note:deploy   candidate  Провери деплоя.", self.run_tool("--memory", "search", "деплоя"))
        self.assertEqual(len(results(self.run_tool("--memory", "search", "\u0439"))), 1)  # NFC: й matches и + breve
        self.assertIn("note:deploy", self.run_tool("--memory", "list"))
        shown = self.run_tool("show", "note:deploy")
        self.assertIn("# Deploy\n\nStatus: candidate\nUpdated: 2026-10-20\n\n## Open", shown)
        self.assertIn("Следваща стъпка", self.run_tool("show", "handoff:2026-11"))

    def test_resume_prints_the_resume_text_of_the_newest_or_named_handoff(self):
        folder = self.project / "docs/agent-memory/sessions"
        folder.mkdir(parents=True)
        def handoff(name, resume, mtime):
            path = folder / name
            path.write_text(f"# T\n\n## Next step\n\nGo.\n\n## Resume\n\n{resume}\n\n## Suggested memory notes\n\nNone.\n")
            os.utime(path, (mtime, mtime))
        handoff("2026-11-02-fix-3.md", "Project x. Read the third.\nThen ask me.", 300)
        handoff("2026-11-02-fix.md", "Project x. Read the first.", 100)  # sorts last by name, but is older
        handoff("2026-11-01-old.md", "Old one.", 900)
        self.assertEqual(self.run_tool("resume"), "Project x. Read the third.\nThen ask me.\n")
        self.assertEqual(self.run_tool("resume", "2026-11-01-old.md"), "Old one.\n")
        self.assertEqual(self.run_tool("resume", str(folder / "2026-11-02-fix.md")), "Project x. Read the first.\n")
        (folder / "2026-11-03-none.md").write_text("# T\n\n## Next step\n\nGo.\n")
        self.run_tool("resume", code=1)

    def test_the_handoff_command_prints_resume_only_in_the_fallback(self):
        # The user pastes it after /clear; an agent that retypes or forgets it loses the next session's start.
        command = (SCRIPT.parent.parent / "config/commands/ap-handoff.md").read_text(encoding="utf-8")
        step = re.search(r"^9\. (.*?)^10\.", command, re.M | re.S).group(1)
        prepared, step = step.split("For a manual handoff", 1)
        self.assertIn("scripts/clear_handoff.py --arm", prepared)
        self.assertIn("skip printing that text", prepared)
        self.assertNotIn("scripts/sessions.py resume", prepared)
        self.assertIn("python3 -B scripts/sessions.py resume", step)
        self.assertIn("nothing after it", step)
        self.assertIn("scripts/tidy.py", step)

    def test_handoffs_lists_items_and_matches_topic_by_name_title_or_goal(self):
        folder = self.project / "docs/agent-memory/sessions"
        folder.mkdir(parents=True)
        (folder / "00.md").write_text("# Not a handoff\n\n## Open\n\n- deploy\n")
        def handoff(name, title, goal, open_items="None.", done="None.", decisions="None."):
            (folder / name).write_text(
                f"# {title}\n\nDate: {name[:10]}\nBranch: main @ {'a' * 40} (0.1.0)\n\n## Goal\n\n{goal}\n\n"
                f"## Done\n\n{done}\n\n## Open\n\n{open_items}\n\n## Unverified\n\nNone.\n\n"
                f"## Decisions\n\n{decisions}\n\n## Next step\n\nRun it.\n")
        handoff("2026-11-03-later.md", "Board", "Fix the board.", done="- Deploy fixed in abc1234.")
        handoff("2026-11-01-deploy.md", "Rollout", "Roll out.",
                "- Deploy check fails\n  on CI.\n- Rotate api_key=abc123")
        handoff("2026-11-02-other.md", "Release", "Release the деплой.",
                decisions="- Dropped: Deploy check fails on CI — user decision")
        output = self.run_tool("handoffs")
        self.assertEqual(re.findall(r"^## (\S+)", output, re.M),
                         ["2026-11-01-deploy.md", "2026-11-02-other.md", "2026-11-03-later.md"])
        self.assertIn("## 2026-11-01-deploy.md · 2026-11-01 · main @ aaaaaaaaaaaa\nTitle: Rollout\nGoal: Roll out.\n"
                      "Open:\n- Deploy check fails on CI.\n- Rotate api_key=[REDACTED]\nNext step: Run it.", output)
        self.assertNotIn("Unverified:", output)
        self.assertIn("Done:\n- Deploy fixed in abc1234.", output)
        self.assertIn("Decisions:\n- Dropped: Deploy check fails on CI — user decision\nNext step: Run it.", output)
        self.assertIn("# 3 handoffs.", output)
        self.assertNotIn("Fixture title", output)  # native histories are not read
        self.assertIn("api_key=abc123", self.run_tool("--raw", "handoffs"))
        by_topic = lambda topic: re.findall(r"^## (\S+)", self.run_tool("handoffs", "--topic", topic), re.M)
        self.assertEqual(by_topic("DEPLOY"), ["2026-11-01-deploy.md"])  # file name; not the Done of later
        self.assertEqual(by_topic("board"), ["2026-11-03-later.md"])  # title
        self.assertEqual(by_topic("roll out"), ["2026-11-01-deploy.md"])  # Goal
        self.assertEqual(by_topic("й"), ["2026-11-02-other.md"])  # NFC: и + breve matches й
        self.assertIn("# 0 of 3 handoffs match 'nothing'.", self.run_tool("handoffs", "--topic", "nothing"))
        self.run_tool("handoffs", "--topic", "(", code=2)

    def test_handoffs_keep_repeated_sections_and_nested_bullets(self):
        folder = self.project / "docs/agent-memory/sessions"
        folder.mkdir(parents=True)
        (folder / "2026-11-01-edited.md").write_text(
            "# Edited\n\nDate: 2026-11-01\n\n## Open\n\n- First open item.\n\n## Done\n\n- Later work.\n\n"
            "## Open\n\n- Proposed, not decided:\n  - roll out less often;\n  * split the pack.\n- Second open item.\n")
        self.assertIn("Open:\n- First open item.\n- Proposed, not decided: roll out less often; split the pack.\n"
                      "- Second open item.\nDone:", self.run_tool("handoffs"))

    def test_handoffs_keep_system_and_data_tags_and_skip_the_data_sections(self):
        folder = self.project / "docs/agent-memory/sessions"
        folder.mkdir(parents=True)
        (folder / "2026-11-02-load.md").write_text(
            "# Load\n\nDate: 2026-11-02\n\n## Done\n\n- [system] A runbook.\n- [data] A load on staging.\n\n"
            "## Data changes\n\n| UTC | Env | Who |\n|---|---|---|\n| 10:00 | staging | agent |\n\n"
            "## Data state\n\n- staging: loaded, checked 10:05.\n\n"
            "## Open\n\n- [system] Fix the loader.\n- [data] Load production.\n\n## Next step\n\nSystem: fix. Data: load.\n")
        output = self.run_tool("handoffs")
        self.assertIn("Open:\n- [system] Fix the loader.\n- [data] Load production.\nDone:\n"
                      "- [system] A runbook.\n- [data] A load on staging.\nNext step: System: fix. Data: load.", output)
        self.assertNotIn("10:00", output)  # the table of the writes is not an item
        self.assertNotIn("checked 10:05", output)

    def test_handoffs_of_one_date_follow_the_order_git_added_them(self):
        folder = self.project / "docs/agent-memory/sessions"
        folder.mkdir(parents=True)
        git = lambda *args: subprocess.run(["git", "-C", str(self.project), *args], check=True, capture_output=True)
        git("init", "-q")
        git("config", "user.email", "test@example.invalid")
        git("config", "user.name", "Test")
        for name, stamp in (("2026-11-01-zeta.md", "2026-11-01T10:00:00"), ("2026-11-01-alpha.md", "2026-11-01T11:00:00"),
                            ("2026-10-31-old.md", "2026-11-01T12:00:00")):
            (folder / name).write_text(f"# {name}\n\nDate: {name[:10]}\n")
            git("add", str(folder / name))
            subprocess.run(["git", "-C", str(self.project), "commit", "-q", "-m", name], check=True, capture_output=True,
                           env={**os.environ, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})
        (folder / "2026-11-01-beta.md").write_text("# Uncommitted\n\nDate: 2026-11-01\n")
        self.assertEqual(re.findall(r"^## (\S+)", self.run_tool("handoffs"), re.M),
                         ["2026-10-31-old.md", "2026-11-01-zeta.md", "2026-11-01-alpha.md", "2026-11-01-beta.md"])

    def test_show_prefers_an_exact_id_and_lists_ambiguous_prefixes(self):
        folder = next((self.claude / "projects").iterdir())
        (folder / "aaaa1111b.jsonl").write_text((folder / "aaaa1111.jsonl").read_text())
        self.assertIn("claude aaaa1111\n", self.run_tool("show", "aaaa1111"))
        env = {"CLAUDE_CONFIG_DIR": str(self.claude), "CODEX_HOME": str(self.codex), "XDG_DATA_HOME": str(self.data),
               "HOME": self.tmp.name, "PATH": "/usr/bin:/bin"}
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "show", "aaaa"],
                                capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("2 sessions match 'aaaa'", result.stderr)
        self.assertIn("aaaa1111b", result.stderr)

    def antigravity(self):
        """Antigravity CLI's JSON files under HOME: prompts in history.jsonl, titles and is_internal in the cache."""
        home, cwd, stamp = Path(self.tmp.name) / ".gemini/antigravity-cli", str(self.project), 1792000000000
        prompt = lambda text, conversation, workspace=cwd, offset=0, **extra: {
            "display": text, "timestamp": stamp + offset, "workspace": workspace, "conversationId": conversation, **extra}
        jsonl(home / "history.jsonl", [
            prompt("Plan the token cache", "agy-1111"),
            prompt("/model", "agy-1111", offset=1000, type="slash_command"),
            prompt("Refine the token flow", "agy-2222", cwd + "/src", offset=2000),
            prompt("Other token work", "agy-3333", cwd + "-other"),
            prompt("Internal token probe", "agy-4444"),
            prompt("Token prompt without a workspace", "agy-5555", None),
            {"display": "/compact token prompt without a conversation", "type": "slash_command", "timestamp": stamp, "workspace": cwd}])
        (home / "cache").mkdir()
        (home / "cache/conversation_metadata.json").write_text(json.dumps({"conversations": {
            "agy-1111": {"summary": {"ID": "agy-1111", "Title": "Agy title"}, "last_modified_time": "x", "is_internal": False},
            "agy-4444": {"summary": None, "last_modified_time": "x", "is_internal": True}}}))
        return home

    def test_antigravity_prompts_of_this_project_are_listed_shown_and_searched(self):
        home = self.antigravity()
        before = self.snapshot()
        lines = self.run_tool("--client", "antigravity", "list").splitlines()
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("antigravity  agy-1111        2 turns  Agy title", lines[0])
        self.assertIn("antigravity  agy-2222        1 turns  Refine the token flow", lines[1])
        everything = self.run_tool("list")
        self.assertEqual(len(everything.splitlines()), 5, everything)
        self.assertIn("agy-1111", everything)
        shown = self.run_tool("show", "agy-1111")
        self.assertIn("# antigravity agy-1111", shown)
        self.assertIn("Plan the token cache\n\n/model", shown)
        self.assertIn("Agent replies are not available", shown)
        self.assertNotIn("## assistant", shown)
        output = self.run_tool("--client", "antigravity", "search", "token")
        self.assertEqual([line.split()[3] for line in results(output)], ["agy-1111", "agy-2222"])
        self.assertIn("# Searched: antigravity 2 sessions.", output)
        self.assertIn("1 malformed records skipped", output)
        self.assertIn("antigravity", [line.split()[2] for line in results(self.run_tool("search", "token"))])
        for absent in ("agy-3333", "agy-4444", "agy-5555", "without a conversation"):
            self.assertNotIn(absent, self.run_tool("--client", "antigravity", "search", "token|agy"))
        self.assertEqual(self.snapshot(), before)
        (home / "cache/conversation_metadata.json").write_text("not json")
        lines = self.run_tool("--client", "antigravity", "list").splitlines()
        self.assertIn("Plan the token cache", lines[0])
        (home / "cache/conversation_metadata.json").unlink()
        self.assertEqual(len(self.run_tool("--client", "antigravity", "list").splitlines()), 3)
        (home / "history.jsonl").unlink()
        self.assertIn("antigravity 0 sessions", self.run_tool("search", "token"))
        self.run_tool("--client", "antigravity", "stats", code=2)

    def test_antigravity_prompts_without_a_conversation_id(self):
        """The first prompt of a conversation has no conversationId: it joins the one conversation whose Preview
        begins it; another such prompt is a session of its own, and a slash command without one is left out."""
        home, cwd, stamp = Path(self.tmp.name) / ".gemini/antigravity-cli", str(self.project), 1792000000000
        bare = lambda text, offset, workspace=cwd, **extra: {
            "display": text, "timestamp": stamp + offset, "workspace": workspace, **extra}
        jsonl(home / "history.jsonl", [
            bare("Start the audit\nof the token code", 0),
            {**bare("Go on with tokens", 5000), "conversationId": "agy-a"},
            bare("Single prompt about tokens", 10000),
            bare("Ambiguous token start", 20000),
            bare("Unknown token prompt", 30000),
            bare("/exit", 40000, type="slash_command"),
            bare("Other project token start", 50000, cwd + "-other"),
            bare("Internal token start", 60000)])
        preview = lambda text, internal=False: {
            "summary": {"Title": "", "Preview": text}, "last_modified_time": "x", "is_internal": internal}
        (home / "cache").mkdir()
        (home / "cache/conversation_metadata.json").write_text(json.dumps({"conversations": {
            "agy-a": preview("Start the audit"), "agy-b": preview("Single prompt about tokens"),
            "agy-c1": preview("Ambiguous token start"), "agy-c2": preview("Ambiguous token start"),
            "agy-f": preview("Other project token start"), "agy-i": preview("Internal token start", True),
            "agy-e": preview("")}}))
        lines = self.run_tool("--client", "antigravity", "list").splitlines()
        self.assertEqual([line.split()[3] for line in lines],
                         ["agy-a", "agy-b", agy_id(stamp + 20000), agy_id(stamp + 30000)], lines)
        self.assertIn("2 turns  Start the audit of the token code", lines[0])
        self.assertIn("1 turns  Single prompt about tokens", lines[1])
        shown = self.run_tool("show", "agy-a")
        self.assertLess(shown.index("Start the audit"), shown.index("Go on with tokens"))
        found = self.run_tool("--client", "antigravity", "search", "token")
        for absent in ("agy-c1", "agy-c2", "agy-f", "agy-i", "agy-e", "Other project", "Internal"):
            self.assertNotIn(absent, found)

    def test_client_column_fits_every_client(self):
        """The id starts at one column in list, search and the ambiguous-show choices, whatever the client."""
        self.antigravity()
        folder = next((self.claude / "projects").iterdir())
        (folder / "agy-0000.jsonl").write_text((folder / "aaaa1111.jsonl").read_text())
        ids = ("aaaa1111", "bbbb2222", "ses_eeee", "agy-0000", "agy-1111", "agy-2222")
        def offsets(lines):
            return {line.index(i) for line in lines for i in ids if i in line}
        listed = self.run_tool("list").splitlines()
        self.assertEqual(len(offsets(listed)), 1, listed)
        found = results(self.run_tool("search", "token|title"))
        self.assertEqual(len(offsets(found)), 1, found)
        env = {"CLAUDE_CONFIG_DIR": str(self.claude), "CODEX_HOME": str(self.codex), "XDG_DATA_HOME": str(self.data),
               "HOME": self.tmp.name, "PATH": "/usr/bin:/bin"}
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "show", "agy-"],
                                capture_output=True, text=True, env=env)
        choices = [line for line in result.stderr.splitlines() if line.startswith("  ")]
        self.assertGreater(len({line.split()[0] for line in choices}), 1, result.stderr)
        self.assertEqual(len(offsets(choices)), 1, result.stderr)


if __name__ == "__main__":
    unittest.main()


class HandoffTableItemsTests(unittest.TestCase):
    """Work in flight / Branches and PRs are tables: each row is one item (ap-handoff 0.95.3)."""

    def test_table_rows_are_items_without_header_or_placeholder(self):
        body = (
            "| What | Branch | State |\n|---|---|---|\n"
            "| G-1 fixes | feat/ratings @ abc | running |\n| DP-3 | feat/dp3 | held |\n"
        )
        self.assertEqual(
            section_items(body),
            ["G-1 fixes · feat/ratings @ abc · running", "DP-3 · feat/dp3 · held"],
        )
        self.assertEqual(section_items("| a | b |\n|---|---|\n| <one row per agent> | |\n"), [])

    def test_checkbox_bullets_stay_items(self):
        self.assertEqual(section_items("- [ ] push X\n- [ ] merge #1\n"), ["[ ] push X", "[ ] merge #1"])


class IssuesTests(unittest.TestCase):
    """sessions.py issues with fake gh and glab on PATH."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.project, self.bin = base / "project", base / "bin"
        self.project.mkdir()
        self.bin.mkdir()
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        self.calls = base / "calls"
        for tool in ("gh", "glab"):
            fake = self.bin / tool
            fake.write_text('#!/bin/sh\necho "$0 $*" >> "$FAKE_CALLS"\n'
                            '[ -n "$FAKE_FAIL" ] && { echo "$FAKE_FAIL" >&2; exit 1; }\ncat "$FAKE_OUT"\n')
            fake.chmod(0o755)
        self.out = base / "out.json"

    def tearDown(self):
        self.tmp.cleanup()

    def remote(self, url):
        subprocess.run(["git", "-C", str(self.project), "remote", "add", "origin", url], check=True)

    def run_issues(self, *args, rows=(), fail="", code=0, before=()):
        self.out.write_text(json.dumps(list(rows)))
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "FAKE_OUT": str(self.out), "FAKE_CALLS": str(self.calls),
               "FAKE_FAIL": fail, "HOME": self.tmp.name}
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), *before, "issues", *args],
                                capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return result.stdout

    def called(self):
        return self.calls.read_text() if self.calls.exists() else ""

    def test_github_open_issues_sorted_with_labels_and_source(self):
        self.remote("git@github.com:me/repo.git")
        out = self.run_issues(rows=[
            {"number": 20, "title": "Backlog", "labels": [{"name": "P3"}], "updatedAt": "2026-12-06T20:59:58Z",
             "url": "https://github.com/me/repo/issues/20"},
            {"number": 19, "title": "Prepare 1.0", "labels": [], "updatedAt": "2026-12-06T01:27:43Z", "url": "u19"}])
        self.assertEqual(results(out), ["#19 Prepare 1.0 · updated 2026-12-06 · u19",
                                        "#20 Backlog [P3] · updated 2026-12-06 · https://github.com/me/repo/issues/20"])
        self.assertIn("# Tracker: github (origin remote); 2 open issues.", out)
        self.assertIn("gh issue list", self.called())
        self.assertIn("--state open", self.called())

    def test_an_open_issue_names_the_branch_that_claimed_it(self):
        self.remote("git@github.com:me/repo.git")
        git = ["git", "-C", str(self.project), "-c", "user.name=T", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "checkout", "-q", "-b", "fix/one"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        subprocess.run([sys.executable, "-B", str(SCRIPT.with_name("session_guard.py")), "claim", "19"], cwd=self.project,
                       check=True, capture_output=True)
        rows = [{"number": number, "title": "T", "labels": [], "updatedAt": "2026-12-06T01:27:43Z", "url": f"u{number}"}
                for number in (19, 20)]
        self.assertEqual(results(self.run_issues(rows=rows)), ["#19 T · updated 2026-12-06 · u19 · claimed by fix/one",
                                                               "#20 T · updated 2026-12-06 · u20"])

    def test_github_closed_since_searches_by_close_date(self):
        self.remote("https://github.com/me/repo")
        out = self.run_issues("--closed-since", "2026-12-06", rows=[
            {"number": 22, "title": "Tests fail", "labels": [], "closedAt": "2026-12-06T03:19:20Z", "url": "u22"}])
        self.assertEqual(results(out), ["#22 Tests fail · closed 2026-12-06 · u22"])
        self.assertIn("--state closed --search closed:>=2026-12-06", self.called())
        self.assertIn("1 issues closed since 2026-12-06.", out)

    def test_gitlab_reads_iid_web_url_and_drops_issues_closed_before_the_date(self):
        self.remote("git@gitlab.com:me/repo.git")
        out = self.run_issues("--closed-since", "2026-12-01", rows=[
            {"iid": 3, "title": "New", "labels": ["bug"], "closed_at": "2026-12-02T10:00:00Z", "web_url": "w3"},
            {"iid": 1, "title": "Old", "labels": [], "closed_at": "2026-11-01T10:00:00Z", "web_url": "w1"}])
        self.assertEqual(results(out), ["#3 New [bug] · closed 2026-12-02 · w3"])
        self.assertIn("glab issue list --output json --per-page 100 --closed", self.called())

    def test_no_remote_or_unknown_host_reads_nothing_and_says_so(self):
        out = self.run_issues()
        self.assertEqual(out.strip(), "# Tracker: none (no origin remote); issues not read.")
        self.remote("https://example.org/me/repo.git")
        self.assertIn("neither GitHub nor GitLab", self.run_issues())
        self.assertEqual(self.called(), "")

    def test_a_failing_tool_is_incomplete_not_an_empty_list(self):
        self.remote("git@github.com:me/repo.git")
        out = self.run_issues(fail="gh: not logged in", code=1)
        self.assertIn("# Incomplete: gh failed: ['gh: not logged in']; issues not read.", out)
        self.assertEqual(results(out), [])

    def test_tracker_json_overrides_the_remote_and_rejects_an_unknown_kind(self):
        self.remote("git@github.com:me/repo.git")
        (self.project / "config").mkdir()
        tracker = self.project / "config/tracker.json"
        tracker.write_text('{"kind": "none"}')
        self.assertIn("# Tracker: none (config/tracker.json)", self.run_issues())
        tracker.write_text('{"kind": "jira"}')
        self.assertIn("# Incomplete: config/tracker.json: kind must be one of", self.run_issues(code=1))
        self.assertEqual(self.called(), "")

    def test_titles_are_masked_unless_raw_and_a_bad_date_is_refused(self):
        self.remote("git@github.com:me/repo.git")
        rows = [{"number": 1, "title": "leaked api_key=abcd1234efgh5678", "labels": [], "updatedAt": "", "url": "u"}]
        self.assertNotIn("abcd1234efgh5678", self.run_issues(rows=rows))
        self.assertIn("abcd1234efgh5678", self.run_issues(rows=rows, before=["--raw"]))
        self.run_issues("--closed-since", "yesterday", code=2)


class HandoffFactsTests(unittest.TestCase):
    """sessions.py handoff-facts prints exact branch, HEAD SHA, status, diff stats, commits and today's handoffs."""

    def test_handoff_facts_collects_exact_git_state_and_todays_handoffs(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-q", "-b", "feat/demo", str(repo)], check=True)
            (repo / "a.py").write_text("x = 1\n")
            (repo / "b.py").write_text("y = 1\n")
            subprocess.run(["git", "-C", str(repo), "add", "a.py", "b.py"], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                            "commit", "-q", "-m", "initial commit api_key=abcd1234efgh5678"], check=True)
            sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                 check=True, capture_output=True, text=True).stdout.strip()
            # Unstaged edit on a.py (first status row starts with leading space ' M a.py'), staged edit on b.py.
            (repo / "a.py").write_text("x = 2\n")
            (repo / "b.py").write_text("y = 2\n")
            subprocess.run(["git", "-C", str(repo), "add", "b.py"], check=True)
            (repo / "extra.txt").write_text("untracked\n")
            from datetime import datetime
            today = datetime.now().strftime("%Y-%m-%d")
            sessions_dir = repo / "docs/agent-memory/sessions"
            sessions_dir.mkdir(parents=True)
            (sessions_dir / f"{today}-demo.md").write_text(f"# Demo\n\nDate: {today}\n\n## Goal\n\nDemo.\n")
            done = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(repo), "handoff-facts", "--commits", "5"],
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn(f"Branch: feat/demo @ {sha}", done.stdout)
            self.assertIn("Working tree: dirty: 4 changed or untracked files", done.stdout)
            self.assertIn("- ` M a.py`", done.stdout)
            self.assertIn("- `M  b.py`", done.stdout)
            self.assertIn("## Staged diff stat", done.stdout)
            self.assertIn("## Unstaged diff stat", done.stdout)
            self.assertNotIn("abcd1234efgh5678", done.stdout)
            self.assertIn(f"docs/agent-memory/sessions/{today}-demo.md", done.stdout)
            # --raw disables redaction; --commits 0 omits the recent commits section.
            raw = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(repo), "--raw",
                                  "handoff-facts", "--commits", "5"], capture_output=True, text=True)
            self.assertEqual(raw.returncode, 0, raw.stderr)
            self.assertIn("abcd1234efgh5678", raw.stdout)
            no_log = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(repo),
                                     "handoff-facts", "--commits", "0"], capture_output=True, text=True)
            self.assertEqual(no_log.returncode, 0, no_log.stderr)
            self.assertNotIn("## Recent commits", no_log.stdout)

    def test_handoff_facts_fails_outside_git_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", tmp, "handoff-facts"],
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 1)
            self.assertNotIn("Working tree: clean", done.stdout)
            self.assertIn("could not read HEAD", done.stderr)

    def test_handoff_facts_parses_porcelain_z_renames_unicode_and_bad_utf8_and_fails_on_any_git_error(self):
        import os
        from unittest.mock import patch

        import sessions
        # Direct parser check for rename (two NUL-separated paths), U+2028, invalid UTF-8 and literal backslash escapes.
        raw = b"R  new.py\x00old.py\x00?? line\xe2\x80\xa8sep.txt\x00?? line\\u2028sep.txt\x00?? bad-\xff.txt\x00?? bad-\\xff.txt\x00"
        parsed = sessions._parse_porcelain_z(raw)
        self.assertEqual(
            parsed,
            [
                "R  old.py -> new.py",
                r"?? line\u2028sep.txt",
                r"?? line\\u2028sep.txt",
                r"?? bad-\xff.txt",
                r"?? bad-\\xff.txt",
            ],
        )
        self.assertEqual(len(set(parsed)), len(parsed))
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
            (repo / "old.py").write_text("v = 1\n")
            subprocess.run(["git", "-C", str(repo), "add", "old.py"], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                            "commit", "-q", "-m", "init\u2028subject"], check=True)
            subprocess.run(["git", "-C", str(repo), "mv", "old.py", "new.py"], check=True)
            (repo / "line\u2028sep.txt").write_text("u\n")
            if sys.platform != "darwin":
                with open(os.path.join(os.fsencode(repo), b"bad-\xff.txt"), "wb") as handle:
                    handle.write(b"x\n")
            text, err = sessions.handoff_facts(repo, commits=1)
            self.assertIsNotNone(text, err)
            self.assertIn("- `R  old.py -> new.py`", text)
            self.assertIn(r"- `?? line\u2028sep.txt`", text)
            self.assertIn("## Recent commits (last 1)", text)
            self.assertIn(r"init\u2028subject", text)
            if sys.platform != "darwin":
                self.assertIn(r"- `?? bad-\xff.txt`", text)
            # Any failing Git query (log, staged diff, unstaged diff) fails handoff_facts cleanly.
            real_bytes = sessions._git_bytes
            for fail_arg, expected in (("log", "git log"), ("--cached", "staged diff stat"), ("diff", "unstaged diff stat")):
                def fake_bytes(r, *args, _fail=fail_arg):
                    if _fail == "diff" and args[:2] == ("diff", "--stat"):
                        return None, "simulated diff failure"
                    if _fail != "diff" and _fail in args:
                        return None, f"simulated {_fail} failure"
                    return real_bytes(r, *args)
                with patch.object(sessions, "_git_bytes", side_effect=fake_bytes):
                    res, why = sessions.handoff_facts(repo, commits=5)
                self.assertIsNone(res)
                self.assertIn(expected, why)

