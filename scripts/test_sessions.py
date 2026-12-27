"""Native session reading against fixture Claude Code, Codex, OpenCode and Antigravity homes."""
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import sessions
from sessions import agy_id, claude_text, redact, section_items, typed

SCRIPT = Path(__file__).with_name("sessions.py")


COMMITS_ONLY = "named by commits only; the description does not close it, leave open unless the work is done"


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

    def test_a_key_without_its_end_marker_is_masked_only_as_far_as_its_lines_reach(self):
        begin, end = "-----BEGIN OPENSSH " + "PRIVATE KEY-----", "-----END OPENSSH " + "PRIVATE KEY-----"
        legacy = "-----BEGIN RSA " + "PRIVATE KEY-----"
        mark = "[REDACTED PRIVATE KEY]"
        long = "b3BlbnNz" * 8
        for text, masked in (
                # A quoted marker: the rest of its line goes with it, the lines after it stay.
                (f"1. The fixture writes `{begin}` as it is.\n2. The second finding.\n",
                 f"1. The fixture writes `{mark}\n2. The second finding.\n"),
                # A key cut short, as `head -3` of a key file prints it; CRLF line ends too.
                (f"$ head -3 id\n{begin}\nb3BlbnNzaC1rZXk\n  AAAA+/8=\n\nThe next paragraph.\n",
                 f"$ head -3 id\n{mark}\n\nThe next paragraph.\n"),
                (f"{begin}\r\nb3BlbnNzaC1rZXk\r\nAAAA\r\nThe next line.\r\n", f"{mark}\nThe next line.\r\n"),
                (f"`{begin}` is quoted.\nKept, twice.\n{begin}\nb3BlbnNzaC1rZXk\nAAAA", f"`{mark}\nKept, twice.\n{mark}"),
                (f"{begin}\nAAAA \t\nBBBB\t\nNext sentence.", f"{mark}\nNext sentence."),
                # Key lines inside a diff, a quote, a JSON list or an indented block.
                (f"-{begin}\n-b3BlbnNzaC1rZXk\n-AAAA+/8=\n a context line\n", f"-{mark}\n a context line\n"),
                (f"+  {begin}\n+  b3BlbnNzaC1rZXk\n+  /AAA+/8=\n+  name: value\n", f"+  {mark}\n+  name: value\n"),
                (f"> {begin}\n> b3BlbnNzaC1rZXk\n> AAAA\n\nThe next paragraph.\n", f"> {mark}\n\nThe next paragraph.\n"),
                (f'  "{begin}",\n  "b3BlbnNzaC1rZXk",\n  "AAAA\\n",\n  and the rest\n', f'  "{mark}\n  and the rest\n'),
                # Several escaped key lines in one string, escaped once or twice; an escaped slash.
                (f'  "{begin}",\n  "b3Bl\\nAAAA\\\\nBBBB\\n",\n  and the rest\n', f'  "{mark}\n  and the rest\n'),
                (f'  "{begin}",\n  "MIIE\\/abc",\n  and the rest\n', f'  "{mark}\n  and the rest\n'),
                (f'  "{begin}",\n  "AAAA \\n",\n  "BBBB" \\n ,\n  and the rest\n', f'  "{mark}\n  and the rest\n'),
                # A long key line is one whatever stands around it: joined strings, line numbers, file names, times.
                (f'key = "{begin}\\n" +\n      "{long}\\n" +\n      "{long}\\n" +\n      more_code(here)\n',
                 f'key = "{mark}\n      more_code(here)\n'),
                (f"     1\t{begin}\n     2\t{long}\n     3\t{long}\n     4\tnot a key line\n",
                 f"     1\t{mark}\n     4\tnot a key line\n"),
                (f"id_rsa:1:{begin}\nid_rsa-2-{long}\n12:00:03 INFO {long} sent\nDone, at last.\n",
                 f"id_rsa:1:{mark}\nDone, at last.\n"),
                # 20 base64 characters in a row make a line with other words a key line, 19 do not.
                (f"{begin}\n1 {'A' * 20}\n2 {'A' * 19}\n", f"{mark}\n2 {'A' * 19}\n"),
                # An encrypted key cut short: its header lines and the blank line after them belong to it.
                (f"{legacy}\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0A1B\n\nMIIEabc\nxyz9\nThe end.\n",
                 f"{mark}\nThe end.\n"),
                (f"key: |\n  {legacy}\n  Proc-Type: 4,ENCRYPTED\n  DEK-Info: AES-128-CBC,0A1B\n\n  MIIEabc\n  xyz9\n"
                 "next: value\n", f"key: |\n  {mark}\nnext: value\n"),
                (f"{legacy}\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0A1B\n  AAAA\nNext sentence.",
                 f"{mark}\nNext sentence."),
                # The header lines and the line without letters after them inside a diff and behind line numbers.
                (f"-{legacy}\n-Proc-Type: 4,ENCRYPTED\n-DEK-Info: AES-128-CBC,0A1B\n-\n-MIIEabc\n-xyz9\n and after\n",
                 f"-{mark}\n and after\n"),
                (f"1\t{legacy}\n2\tProc-Type: 4,ENCRYPTED\n3\tDEK-Info: AES-128-CBC,0A1B\n4\t\n5\t{long}\n6\tthe end of it\n",
                 f"1\t{mark}\n6\tthe end of it\n"),
                # A blank line is part of the key only after those header lines.
                (f"{begin}\n\nSummary\n", f"{mark}\n\nSummary\n"),
                # A key on one line with escaped line ends, cut short.
                ('{"key": "' + begin + '\\nMIIEabc\\nxyz9"}\nthe next line\n', '{"key": "' + mark + '\nthe next line\n'),
                # A quoted marker does not reach the end marker of a later, whole key.
                (f"`{begin}` is quoted.\nThis stays.\n{begin}\nAAAA\n{end}\nafter",
                 f"`{mark}\nThis stays.\n{mark}\nafter")):
            with self.subTest(text=text):
                self.assertEqual(redact(text), masked)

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
        # an archived handoff is still found and shown; a name that is also in sessions/ is read there only
        (memory / "sessions/archive").mkdir()
        (memory / "sessions/archive/2026-10-01-old.md").write_text("# Old handoff\n\nDate: 2026-10-01\n\n## Decisions\n\n- Архивно решение.\n")
        (memory / "sessions/archive/2026-11-01-deploy.md").write_text("# Stale copy\n\nDate: 2026-11-01\n\n- Архивно копие.\n")
        output = self.run_tool("--memory", "search", "архивно")
        self.assertEqual(len(results(output)), 1)
        self.assertIn("handoff:2026-10-01-old", output)
        self.assertIn("memory 3 notes and handoffs", output)
        self.assertIn("Архивно решение", self.run_tool("show", "handoff:2026-10-01"))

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

    def test_the_handoff_command_starts_from_the_written_file_and_arming_checks_its_length(self):
        command = (SCRIPT.parent.parent / "config/commands/ap-handoff.md").read_text(encoding="utf-8")
        first = re.search(r"^1\. (.*?)^2\.", command, re.M | re.S).group(1)
        for phrase in ("handoff-facts --write docs/agent-memory/sessions/YYYY-MM-DD-<topic>.md", "it refuses a file that exists",
                       "replace each `<...>` line", "Never retype a SHA or a table row"):
            self.assertIn(phrase, first)
        self.assertNotIn("Paste those three sections", command)
        prepared = re.search(r"^9\. (.*?)^10\.", command, re.M | re.S).group(1).split("For a manual handoff", 1)[0]
        self.assertIn("refuses a handoff over the length of step 6", prepared)
        self.assertIn("`Note:` line names the Open items without an issue", prepared)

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


class ProgressTests(unittest.TestCase):
    """sessions.py issues --progress, --closes and --check-closed: a temporary Git repository and gh and glab stubs that
    answer by subcommand from files (issue_list.json, pr_list.json, pr_view.json, mr_list.json, ...)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.project, self.bin, self.fake = base / "project", base / "bin", base / "fake"
        for folder in (self.bin, self.fake):
            folder.mkdir()
        self.calls = base / "calls"
        for tool in ("gh", "glab"):
            stub = self.bin / tool
            stub.write_text('#!/bin/sh\necho "$0 $*" >> "$FAKE_CALLS"\ncase "$1" in api) key=api;; *) key="$1_$2";; esac\n'
                            '[ -f "$FAKE_DIR/fail_$key" ] && { cat "$FAKE_DIR/fail_$key" >&2; exit 1; }\n'
                            'cat "$FAKE_DIR/$key.json"\n')
            stub.chmod(0o755)
        self.git("init", "-q", "-b", "main", str(self.project))
        self.commit("Start")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *(["-C", str(self.project)] if args[0] != "init" else []), *args],
                       check=True, capture_output=True)

    def commit(self, message):
        self.git("commit", "-q", "--allow-empty", "-m", message)

    def work(self, branch, message, start="main"):
        """A commit on a new branch, then back on main."""
        self.git("checkout", "-q", "-b", branch, start)
        self.commit(message)
        self.git("checkout", "-q", "main")

    def stub(self, name, rows):
        (self.fake / f"{name}.json").write_text(json.dumps(rows))

    def issues(self, *numbers, titles=None):
        self.stub("issue_list", [{"number": n, "title": (titles or {}).get(n, f"T{n}"), "labels": [], "updatedAt": "2026-12-06T01:00:00Z",
                                  "url": f"u{n}"} for n in numbers])

    def run_issues(self, *args, code=0, stderr=False, extra=None):
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "FAKE_DIR": str(self.fake), "FAKE_CALLS": str(self.calls), "HOME": self.tmp.name}
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "issues", *args],
                                capture_output=True, text=True, env={**env, **(extra or {})})
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return result.stderr if stderr else result.stdout

    def github(self):
        self.git("remote", "add", "origin", "git@github.com:me/repo.git")
        self.stub("pr_list", [])
        self.stub("pr_view", {"commits": []})

    def states(self, *args, **kwargs):
        out = self.run_issues("--progress", *args, **kwargs)
        return {line.split()[0]: line.split(" · ")[1] for line in results(out)}

    def test_every_state_in_one_repository(self):
        self.github()
        self.work("feat/x", "Add x (#30)")                      # in progress through a commit on its own line
        self.work("fix/25-thing", "Thing")                      # #25 by its branch name; #2 is not its prefix
        self.work("g1-t31", "Do the thing (#31)")               # merged into an integration branch
        self.git("checkout", "-q", "-b", "int", "main")
        self.git("merge", "-q", "--no-ff", "-m", "Merge g1-t31", "g1-t31")
        self.git("checkout", "-q", "main")
        self.work("pr-branch", "Pull request work")             # an open PR closes #32
        self.commit("Land the change (#33)")                    # in main, issue still open
        self.work("g13-t252", "Work on #36")                    # the name g13-t252 is no issue number for #252
        self.work("odd", "Mentions abc#35 and https://github.com/me/repo/pull/35 and #350")
        self.stub("pr_list", [{"number": 7, "body": "Closes #32", "baseRefName": "main",
                               "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"},
                                                     {"status": "IN_PROGRESS", "conclusion": ""}]}])
        self.issues(2, 25, 30, 31, 32, 33, 34, 35, 36, 252)
        states = self.states()
        self.assertEqual(states, {
            "#2": "not started", "#25": "in progress (fix/25-thing)", "#30": "in progress (feat/x)",
            "#31": "merged into int, not in main", "#32": "PR #7 open (pending)", "#33": "merged into main, issue still open",
            "#34": "not started", "#35": "not started", "#36": "in progress (g13-t252)", "#252": "not started"})
        out = self.run_issues("--progress")
        self.assertIn("# Tracker: github (origin remote); 10 open issues; progress against main.", out)
        self.assertTrue(out.splitlines()[0].startswith("#2 T2 · not started · u2"))

    def test_a_claim_without_commits_is_in_progress_and_a_pr_state_follows_its_checks(self):
        self.github()
        self.git("checkout", "-q", "-b", "scratch")
        self.commit("x")
        subprocess.run([sys.executable, "-B", str(SCRIPT.with_name("session_guard.py")), "claim", "34"], cwd=self.project,
                       check=True, capture_output=True, env={"PATH": "/usr/bin:/bin", "HOME": self.tmp.name})
        self.git("checkout", "-q", "main")
        self.issues(34, 40, 41, 42)
        checks = {40: [{"status": "COMPLETED", "conclusion": "FAILURE"}], 41: [], 42: [{"state": "SUCCESS"}]}
        self.stub("pr_list", [{"number": 50 + n, "body": f"Fixes #{n}", "baseRefName": "main", "statusCheckRollup": rows}
                              for n, rows in checks.items()])
        self.assertEqual(self.states(), {"#34": "in progress (scratch)", "#40": "PR #90 open (failing)",
                                         "#41": "PR #91 open (no checks)", "#42": "PR #92 open (green)"})

    def test_a_pr_whose_commit_names_the_issue_counts_and_refs_lines_do_not(self):
        self.github()
        self.issues(5, 6)
        self.stub("pr_list", [{"number": 3, "body": "No keyword", "baseRefName": "main", "statusCheckRollup": []}])
        self.stub("pr_view", {"commits": [{"messageHeadline": "Fix it (#5)", "messageBody": "Refs #6"}]})
        self.assertEqual(self.states(), {"#5": "PR #3 open (no checks)", "#6": "not started"})
        # commits in gh pr list exceed GitHub's node limit, so they come from gh pr view, one pull request at a time
        calls = self.calls.read_text().splitlines()
        self.assertIn("pr list --state open --limit 100 --json number,body,baseRefName,statusCheckRollup", "\n".join(calls))
        self.assertTrue(any(line.endswith("pr view 3 --json commits") for line in calls), calls)

    def test_closed_since_marks_issues_closed_without_reading_git(self):
        self.github()
        self.stub("issue_list", [{"number": 9, "title": "Done", "labels": [], "closedAt": "2026-12-20T10:00:00Z", "url": "u9"}])
        out = self.run_issues("--progress", "--closed-since", "2026-12-01")
        self.assertEqual(results(out), ["#9 Done · closed · u9"])
        self.assertNotIn("pr list", self.calls.read_text())

    def test_gitlab_merge_requests_and_pipelines(self):
        self.git("remote", "add", "origin", "git@gitlab.com:me/repo.git")
        self.stub("issue_list", [{"iid": 8, "title": "G", "labels": ["bug"], "updated_at": "2026-12-06T01:00:00Z", "web_url": "w8"},
                                 {"iid": 9, "title": "H", "labels": [], "updated_at": "2026-12-06T01:00:00Z", "web_url": "w9"}])
        self.stub("mr_list", [{"iid": 3, "description": "Closes #8", "target_branch": "main", "head_pipeline": {"status": "running"}}])
        out = self.run_issues("--progress")
        self.assertEqual(results(out), ["#8 G [bug] · PR #3 open (pending) · w8", "#9 H · not started · w9"])

    def test_base_option_changes_where_work_must_arrive(self):
        self.github()
        self.git("branch", "int")
        self.git("checkout", "-q", "int")
        self.commit("Work (#4)")
        self.git("checkout", "-q", "main")
        self.issues(4)
        self.assertEqual(self.states("--base", "int"), {"#4": "merged into int, issue still open"})
        self.assertEqual(self.states(), {"#4": "in progress (int)"})

    def test_pr_base_from_config_and_a_missing_base_are_reported(self):
        self.github()
        self.issues(4)
        (self.project / "config").mkdir()
        (self.project / "config/parallel.json").write_text('{"pr_base": "release"}')
        out = self.run_issues("--progress", code=1)
        self.assertIn("# Incomplete: base branch release not found", out)
        self.assertIn("progress against release.", out)
        self.assertEqual(results(out), ["#4 T4 · not started · u4"])

    def test_failing_pr_list_is_incomplete_not_no_pr(self):
        self.github()
        self.issues(4)
        (self.fake / "fail_pr_list").write_text("gh: no access")
        out = self.run_issues("--progress", code=1)
        self.assertIn("# Incomplete: open pull requests not read (gh failed: ['gh: no access'])", out)

    def test_no_tracker_is_said_for_every_mode(self):
        for args in (("--progress",), ("--check-closed", "3")):
            self.assertEqual(self.run_issues(*args).strip(), "# Tracker: none (no origin remote); issues not read.")
        self.assertEqual(self.run_issues("--closes", stderr=True).strip(), "# Tracker: none (no origin remote); issues not read.")
        self.assertEqual(self.run_issues("--closes"), "")

    def test_a_failing_tracker_is_incomplete(self):
        self.github()
        (self.fake / "fail_issue_list").write_text("gh: not logged in")
        for args in (("--progress",), ("--check-closed", "3")):
            self.assertIn("# Incomplete: gh failed", self.run_issues(*args, code=1))
        self.assertIn("# Incomplete: gh failed", self.run_issues("--closes", code=1, stderr=True))

    def test_closes_lists_each_named_open_issue_once_sorted(self):
        self.github()
        self.git("checkout", "-q", "-b", "topic")
        self.commit("Add a (#12)\n\nCloses #4\n\nRefs #7\nSee also #8")
        self.commit("More (#12) and #2\n\nIssue: #25\nSeen at abc#9 and https://github.com/me/repo/pull/10 and #3x")
        self.git("checkout", "-q", "main")
        self.commit("Later (#13)")
        self.issues(2, 3, 4, 7, 8, 9, 10, 11, 12, 13, 25)
        self.assertEqual(self.run_issues("--closes", "--base", "main", "--ref", "topic").split("\n"),
                         ["Closes #2", "Closes #4", "Closes #12", "Closes #25", ""])
        self.git("checkout", "-q", "topic")
        self.assertEqual(self.run_issues("--closes").split(), ["Closes", "#2", "Closes", "#4", "Closes", "#12", "Closes", "#25"])
        err = self.run_issues("--closes", stderr=True)
        self.assertEqual(err.strip(), "# Tracker: github (origin remote); 4 of 11 open issues are named by main..HEAD.")

    def test_closes_ignores_issues_not_open_and_reports_a_missing_base_or_ref(self):
        self.github()
        self.git("checkout", "-q", "-b", "topic")
        self.commit("Merge pull request #3 from me/x (#99)")
        self.issues(5)
        self.assertEqual(self.run_issues("--closes"), "")
        self.assertIn("base branch nope not found", self.run_issues("--closes", "--base", "nope", code=1, stderr=True))
        self.assertIn("# Incomplete: git log main..nope", self.run_issues("--closes", "--ref", "nope", code=1, stderr=True))

    def pr_view(self, state, base, body, commits=()):
        self.stub("pr_view", {"number": 7, "state": state, "baseRefName": base, "body": body,
                              "commits": [{"messageHeadline": h, "messageBody": b} for h, b in commits]})

    def test_check_closed_lists_issues_that_should_have_closed(self):
        self.github()
        self.issues(40, 42, 43)
        self.pr_view("MERGED", "int", "Closes #40\nCloses #41", [("Do (#42)", "Refs #43")])
        out = self.run_issues("--check-closed", "7")
        self.assertEqual(results(out), [
            "#40 T40 · still open after PR #7 merged into int (github closes issues only for a merge into the default branch, main)"
            " · closes per PR description · u40",
            "#42 T42 · still open after PR #7 merged into int (github closes issues only for a merge into the default branch, main)"
            f" · {COMMITS_ONLY} · u42"])
        self.assertIn("PR #7 merged into int: 3 issues named, 2 still open.", out)
        self.pr_view("MERGED", "main", "Closes #41")
        out = self.run_issues("--check-closed", "7")
        self.assertEqual(results(out), [])
        self.assertIn("1 issues named, 0 still open.", out)

    def test_check_closed_waits_for_the_merge_and_reports_a_failing_tool(self):
        self.github()
        self.issues(40)
        self.pr_view("OPEN", "main", "Closes #40")
        self.assertIn("PR #7 is open, not merged", self.run_issues("--check-closed", "7", code=1))
        (self.fake / "fail_pr_view").write_text("no such pull request")
        self.assertIn("# Incomplete: pull request #7 not read", self.run_issues("--check-closed", "7", code=1))

    def test_check_closed_on_gitlab_reads_the_description_and_commits(self):
        self.git("remote", "add", "origin", "git@gitlab.com:me/repo.git")
        self.stub("issue_list", [{"iid": 3, "title": "G", "labels": [], "updated_at": "", "web_url": "w3"},
                                 {"iid": 4, "title": "H", "labels": [], "updated_at": "", "web_url": "w4"}])
        self.stub("mr_view", {"state": "merged", "target_branch": "main", "description": "Closes #3"})
        self.stub("api", [{"title": "Part (#4)", "message": "Part (#4)\n"}])
        out = self.run_issues("--check-closed", "7")
        self.assertEqual(results(out), ["#3 G · still open after PR #7 merged into main · closes per PR description · w3",
                                        f"#4 H · still open after PR #7 merged into main · {COMMITS_ONLY} · w4"])

    def test_a_failed_for_each_ref_makes_progress_incomplete_not_not_started(self):
        import sessions

        self.github()
        self.issues(30)
        self.work("feat/x", "Add x (#30)")
        real = sessions._git_out
        for wanted in ("--contains", "--no-merged"):   # the two queries of git_progress
            def only(root, *args, wanted=wanted):
                return (None, "boom") if args[:2] == ("for-each-ref", wanted) else real(root, *args)

            out = io.StringIO()
            with (mock.patch.object(sessions, "_git_out", only), mock.patch.dict(os.environ, {"PATH": f"{self.bin}:/usr/bin:/bin", "FAKE_DIR": str(self.fake),
                                                                                  "FAKE_CALLS": str(self.calls)}),
                  contextlib.redirect_stdout(out)):
                code = sessions.print_progress(self.project, None, None, False)
            self.assertEqual(code, 1, wanted)
            self.assertIn("# Incomplete: commits and branches not read (git: boom)", out.getvalue())

    def test_a_dash_or_dot_before_the_hash_is_no_mention(self):
        from sessions import mentions

        self.assertEqual(mentions("docs/topic-#42 a.#42 x-#43"), set())
        self.assertEqual(mentions("(#42), -- #43"), {"42", "43"})
        self.assertEqual(mentions("Docs at https://example.com/docs/?q=#42 and (https://x.org/a#44) cover #45"), {"45"})
        self.github()
        self.git("checkout", "-q", "-b", "topic")
        self.commit("Link docs\n\nDocs at https://example.com/docs/?q=#42 and docs/topic-#42 and a.#42")
        self.issues(42)
        self.assertEqual(self.run_issues("--closes", "--base", "main", "--ref", "topic"), "")

    def test_a_merge_of_a_pull_request_names_no_issue(self):
        from sessions import mentions

        self.assertEqual(mentions("Merge pull request #3 from fork/x (#5)"), {"5"})
        self.github()
        self.git("checkout", "-q", "-b", "topic")
        self.commit("Merge pull request #3 from fork/x")
        self.issues(3)
        self.assertEqual(self.run_issues("--closes", "--ref", "topic"), "")

    def test_a_remote_only_branch_is_judged_by_its_own_line(self):
        self.github()
        self.work("feat/x", "Add x (#30)")
        self.git("update-ref", "refs/remotes/origin/feat/x", "feat/x")
        self.git("branch", "-D", "feat/x")
        self.issues(30)
        self.assertEqual(self.states(), {"#30": "in progress (feat/x)"})

    def test_origin_wins_over_a_local_base_that_is_behind_it(self):
        self.github()
        self.commit("Land (#8)")
        self.git("update-ref", "refs/remotes/origin/main", "main")
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.issues(8)
        self.assertEqual(self.states("--base", "main"), {"#8": "merged into main, issue still open"})
        self.assertEqual(self.states(), {"#8": "merged into main, issue still open"})
        self.assertEqual(self.states("--base", "refs/heads/main"), {"#8": "in progress (main)"})

    def test_a_list_read_at_its_page_limit_is_incomplete(self):
        self.github()
        self.issues(*range(1, 201))
        out = self.run_issues(code=1)
        self.assertIn("# Incomplete: list may be truncated (limit 200); issues not read.", out)
        self.assertIn("# Incomplete: list may be truncated (limit 200)", self.run_issues("--check-closed", "7", code=1))
        self.issues(1, 2)
        self.stub("pr_list", [{"number": n, "body": "", "baseRefName": "main", "statusCheckRollup": []} for n in range(100)])
        out = self.run_issues("--progress", code=1)
        self.assertIn("# Incomplete: open pull requests not read (list may be truncated (limit 100))", out)
        self.stub("pr_list", [])
        self.issues(*range(1, 200))
        self.assertEqual(len(results(self.run_issues())), 199)

    def test_option_combinations_are_refused(self):
        for args in (("--closes", "--progress"), ("--base", "main"), ("--ref", "HEAD", "--progress"),
                     ("--closes", "--closed-since", "2026-12-01")):
            self.run_issues(*args, code=2)

    def test_plain_issues_output_is_unchanged_by_the_new_options(self):
        self.github()
        self.issues(1)
        self.assertEqual(results(self.run_issues()), ["#1 T1 · updated 2026-12-06 · u1"])

    def test_mentions_ignore_words_urls_and_longer_numbers(self):
        from sessions import closing_numbers, mentions

        self.assertEqual(mentions("(#2), #25. abc#3 /pull/4#5 #06 #7x"), {"2", "25", "6"})
        self.assertEqual(mentions("Refs #1\nPart of #2\nsee #3\nCloses #4", references=False), {"4"})
        self.assertEqual(closing_numbers("fixes #5, Resolved: #6; closes #70", ["x (#8)"]), {"5", "6", "70", "8"})



FAKE_GH = """#!/bin/sh
case "$*" in
"pr view 7"*) echo '{"statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}, {"status": "COMPLETED", "conclusion": "FAILURE"}]}';;
"pr view 8"*) echo '{"statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}, {"status": "IN_PROGRESS", "conclusion": ""}]}';;
"pr view"*) exit 1;;
*) cat <<'JSON'
[{"number": 3, "headRefName": "feat/old", "baseRefName": "main", "state": "MERGED", "isCrossRepository": false},
 {"number": 7, "headRefName": "feat/ahead", "baseRefName": "main", "state": "OPEN", "isCrossRepository": false},
 {"number": 8, "headRefName": "feat/wt", "baseRefName": "main", "state": "OPEN", "isCrossRepository": false}]
JSON
;;
esac
"""


class HandoffSectionsTests(unittest.TestCase):
    """handoff-facts also prints the Branches and PRs, Working tree and Checks sections for /ap-handoff."""

    def git(self, repo, *args):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                       check=True, capture_output=True)

    def make_repo(self, tmp):
        base = Path(tmp).resolve()   # macOS: /var is a symlink, and Git prints the real folder
        origin, repo, wt = base / "origin.git", base / "repo", base / "wt"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        (repo / "config").mkdir()
        (repo / "config/tracker.json").write_text('{"kind": "github"}\n')
        (repo / "a.txt").write_text("1\n")
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-q", "-m", "initial")
        self.git(repo, "remote", "add", "origin", str(origin))
        self.git(repo, "push", "-q", "-u", "origin", "main")
        self.git(repo, "worktree", "add", "-q", "-b", "feat/wt", str(wt))
        self.git(wt, "push", "-q", "-u", "origin", "feat/wt")
        (wt / "dirty.txt").write_text("x\n")
        self.git(repo, "checkout", "-q", "-b", "feat/ahead")
        self.git(repo, "push", "-q", "-u", "origin", "feat/ahead")
        (repo / "a.txt").write_text("2\n")
        self.git(repo, "commit", "-q", "-am", "ahead")
        self.git(repo, "branch", "feat/local-only")
        return repo, wt

    def run_facts(self, repo, path, *extra):
        env = {**os.environ, "PATH": path}
        return subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(repo), "handoff-facts", *extra],
                              capture_output=True, text=True, env=env)

    def test_branch_rows_push_state_pr_and_ci_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, wt = self.make_repo(tmp)
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            (bin_dir / "gh").write_text(FAKE_GH)
            (bin_dir / "gh").chmod(0o755)
            done = self.run_facts(repo, f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
            self.assertEqual(done.returncode, 0, done.stderr)
            out = done.stdout
            self.assertRegex(out, rf"\| feat/ahead @ [0-9a-f]+ \| {re.escape(str(repo))} \| ahead 1 \| #7 \(main, open\) \| failing \|")
            self.assertRegex(out, rf"\| feat/wt @ [0-9a-f]+ \| {re.escape(str(wt))} \| pushed \| #8 \(main, open\) \| pending \|")
            self.assertRegex(out, r"\| feat/local-only @ [0-9a-f]+ \| - \| no upstream \| - \| - \|")
            self.assertIn("## Working tree", out)
            self.assertNotIn("Note:", out)
            self.assertIn(f"| {wt} | 1 changed or untracked files |", out)
            self.assertIn(f"| {repo} | clean |", out)
            self.assertIn("## Checks", out)
            # --days 0 drops the branches that are neither in a worktree nor recent; worktree branches stay.
            old = self.run_facts(repo, f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "--days", "0")
            self.assertNotIn("feat/local-only", old.stdout)
            self.assertIn("feat/ahead @", old.stdout)
            # --format plain keeps the old output without the new sections.
            plain = self.run_facts(repo, f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "--format", "plain")
            self.assertNotIn("## Branches and PRs", plain.stdout)
            self.assertIn("Branch: feat/ahead @", plain.stdout)

    def test_missing_gh_leaves_dashes_and_a_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, _wt = self.make_repo(tmp)
            only_git = Path(tmp) / "only-git"
            only_git.mkdir()
            (only_git / "git").symlink_to(shutil.which("git"))
            done = self.run_facts(repo, str(only_git))
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertRegex(done.stdout, r"\| feat/ahead @ [0-9a-f]+ \|.* \| ahead 1 \| - \| - \|")
            self.assertIn("Note: PR columns are '-': gh is not installed.", done.stdout)

class HandoffSkeletonTests(unittest.TestCase):
    """handoff-facts --write creates the handoff from the template of the command text with the facts filled in (#311)."""

    git, make_repo, run_facts = HandoffSectionsTests.git, HandoffSectionsTests.make_repo, HandoffSectionsTests.run_facts

    COMMAND = Path(__file__).resolve().parents[1] / "config/commands/ap-handoff.md"
    FACTS = "\n".join([
        "Date: 2026-12-27", "Branch: feat/x @ " + "a" * 40, "Working tree: clean", "",
        "## Recent commits (last 1)", "- abc1234 subject", "",
        "## Branches and PRs", "", "| Branch @ commit | Worktree | Pushed | PR (base, state) | CI |", "|---|---|---|---|---|",
        "| feat/x @ aaaaaaa | /repo | ahead 1 | - | - |", "", "Note: PR columns are '-': gh is not installed.", "",
        "## Working tree", "", "| Worktree | State |", "|---|---|", "| /repo | clean |", "| /wt | 2 changed or untracked files |", "",
        "## Checks", "", "- `<command>` — <passed | failed (exit code)>: replace this line"])

    def headings(self, text):
        return [line for line in text.splitlines() if line.startswith("## ")]

    def test_the_skeleton_is_the_template_with_the_facts_in_place(self):
        template = sessions.handoff_template(self.COMMAND.read_text(encoding="utf-8"))
        text = sessions.handoff_skeleton(template, self.FACTS)
        self.assertEqual(self.headings(text), self.headings(template))
        lines = text.splitlines()
        self.assertEqual(lines[:6], ["# <Topic>", "", "Date: 2026-12-27",
                                     "Client: <Claude Code | Codex | OpenCode | Antigravity>, <model if known>",
                                     "Branch: feat/x @ " + "a" * 40, "Working tree: clean"])

        def body(name):
            return text.split(f"## {name}\n\n", 1)[1].split("\n\n## ", 1)[0]
        self.assertEqual(body("Branches and PRs"), self.FACTS.split("## Branches and PRs\n\n")[1].split("\n\n## Working")[0])
        # Only the worktrees that are not clean: the header line says the state of this one.
        self.assertEqual(body("Working tree"), "| Worktree | State |\n|---|---|\n| /wt | 2 changed or untracked files |")
        self.assertEqual(body("Checks"), "- `<command>` — <passed | failed (exit code)>: replace this line")
        self.assertEqual(body("Goal"), "<what the user wanted, 1-3 lines>")          # the narrative stays the session's
        self.assertNotIn("Recent commits", text)
        self.assertTrue(text.endswith("\n") and not text.endswith("\n\n"))
        # Every worktree clean: no section.
        clean = sessions.handoff_skeleton(template, self.FACTS.replace("| /wt | 2 changed or untracked files |\n", ""))
        self.assertEqual(self.headings(clean), [h for h in self.headings(template) if h != "## Working tree"])

    def test_a_key_marker_in_a_commit_subject_masks_its_line_and_keeps_the_sections(self):
        # redact masks from such a marker to the end of its text, and Recent commits stands before the generated
        # sections: masked as one text, the facts lost them and --write wrote them empty (review of #311).
        with tempfile.TemporaryDirectory() as tmp:
            repo, wt = self.make_repo(tmp)
            (repo / "config/commands").mkdir()
            shutil.copy(self.COMMAND, repo / "config/commands/ap-handoff.md")
            self.git(repo, "commit", "-q", "--allow-empty", "-m", "mask -----BEGIN " + "PRIVATE KEY----- lines")
            only_git = Path(tmp) / "only-git"
            only_git.mkdir()
            (only_git / "git").symlink_to(shutil.which("git"))
            target = repo / "docs/agent-memory/sessions/2026-12-27-topic.md"
            done = self.run_facts(repo, str(only_git), "--write", str(target))
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertRegex(done.stdout, r"(?m)^- [0-9a-f]+ mask \[REDACTED PRIVATE KEY\]$")
            self.assertNotIn("BEGIN", done.stdout)
            self.assertIn("\n## Checks\n", done.stdout)
            text = target.read_text(encoding="utf-8")
            template = sessions.handoff_template(self.COMMAND.read_text(encoding="utf-8"))
            self.assertEqual(self.headings(text), self.headings(template))
            self.assertRegex(text, r"\| feat/ahead @ [0-9a-f]+ \|.* \| ahead 2 \| - \| - \|")
            self.assertIn(f"| {wt} | 1 changed or untracked files |", text)
            self.assertIn("## Checks\n\n- `<command>`", text)

    def test_write_creates_the_file_once_and_names_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, wt = self.make_repo(tmp)
            (repo / "config/commands").mkdir()
            shutil.copy(self.COMMAND, repo / "config/commands/ap-handoff.md")
            only_git = Path(tmp) / "only-git"
            only_git.mkdir()
            (only_git / "git").symlink_to(shutil.which("git"))
            target = repo / "docs/agent-memory/sessions/2026-12-27-topic.md"
            done = self.run_facts(repo, str(only_git), "--write", str(target))
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("## Branches and PRs", done.stdout)                         # the facts are printed as before
            self.assertEqual(done.stdout.splitlines()[-1], f"wrote {target}: replace its <...> lines")
            text = target.read_text(encoding="utf-8")
            head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
            self.assertIn(f"\nBranch: feat/ahead @ {head}\n", text)
            self.assertIn("\nWorking tree: dirty: 1 changed or untracked files\n", text)
            self.assertRegex(text, r"\| feat/ahead @ [0-9a-f]+ \|.* \| ahead 1 \| - \| - \|")
            self.assertIn(f"| {wt} | 1 changed or untracked files |", text)
            self.assertNotIn("| clean |", text)
            # Never over a file that exists: it may be another session's.
            target.write_text("mine\n")
            again = self.run_facts(repo, str(only_git), "--write", str(target))
            self.assertEqual((again.returncode, again.stdout), (1, ""))
            self.assertIn("exists", again.stderr)
            self.assertEqual(target.read_text(), "mine\n")
            plain = self.run_facts(repo, str(only_git), "--format", "plain", "--write", str(target.with_name("other.md")))
            self.assertEqual(plain.returncode, 2)
            (repo / "config/commands/ap-handoff.md").unlink()
            missing = self.run_facts(repo, str(only_git), "--write", str(target.with_name("other.md")))
            self.assertEqual(missing.returncode, 1)
            self.assertIn("config/commands/ap-handoff.md", missing.stderr)
            self.assertFalse(target.with_name("other.md").exists())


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



class ArchiveTests(unittest.TestCase):
    """sessions.py archive with a fake gh on PATH (no network)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.project, self.bin = base / "project", base / "bin"
        self.bin.mkdir()
        self.project.mkdir()
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        subprocess.run(["git", "-C", str(self.project), "remote", "add", "origin", "git@github.com:me/repo.git"], check=True)
        gh = self.bin / "gh"
        gh.write_text('#!/bin/sh\necho "$@" >> "$FAKE_OUT.args"\ncat "$FAKE_OUT"\n')
        gh.chmod(0o755)
        self.out = base / "out.json"
        self.folder = self.project / "docs/agent-memory/sessions"
        self.folder.mkdir(parents=True)
        self.limits(0, 0)  # the tests of the two older rules run without the age rule and the newest-N guard

    def tearDown(self):
        self.tmp.cleanup()

    def limits(self, after_days=None, keep_newest=None):
        config = {key: value for key, value in (("archive_after_days", after_days), ("archive_keep_newest", keep_newest))
                  if value is not None}
        (self.project / "config").mkdir(exist_ok=True)
        (self.project / "config/tracker.json").write_text(json.dumps(config))

    def handoff(self, name, open_items="None.", unverified="None.", continues=""):
        extra = f"Continues: {continues}\n" if continues else ""
        (self.folder / name).write_text(
            f"# T\n\nDate: {name[:10]}\n{extra}\n## Open\n\n{open_items}\n\n## Unverified\n\n{unverified}\n\n## Resume\n\nGo.\n")

    def run_archive(self, *args, closed=()):
        self.out.write_text(json.dumps([{"number": n, "title": "T", "labels": [], "updatedAt": "2026-12-20T00:00:00Z",
                                         "closedAt": "2026-12-20T00:00:00Z", "url": f"u{n}"} for n in closed]))
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "FAKE_OUT": str(self.out), "HOME": self.tmp.name}
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "archive",
                                 "--today", "2026-12-22", *args], capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_continued_and_all_closed_handoffs_move_but_open_unknown_and_todays_stay(self):
        self.handoff("2026-12-18-first.md", "- Task -> #1")
        self.handoff("2026-12-19-second.md", continues="2026-12-18-first")
        self.handoff("2026-12-20-closed.md", "- A -> #5\n- B, see #6", "- C -> #5")
        self.handoff("2026-12-20-mixed.md", "- A -> #5\n- B -> #9")
        self.handoff("2026-12-20-bare.md", "- A -> #5\n- no issue here")
        self.handoff("2026-12-20-carry.md", "- A -> #5\n- carried text")
        self.handoff("2026-12-20-empty.md")
        self.handoff("2026-12-22-today.md", "- A -> #5\n- carried text", continues="2026-12-20-bare.md")
        self.handoff("2026-12-21-carrier.md", "- A -> #5\n- carried text", continues="2026-12-20-carry.md")
        self.handoff("2026-12-22-today-closed.md", "- A -> #5")
        dry = self.run_archive(closed=(5, 6))
        self.assertEqual(re.findall(r"^would move (\S+):", dry, re.M),
                         ["2026-12-18-first.md", "2026-12-20-carry.md", "2026-12-20-closed.md"])
        self.assertIn("continued by 2026-12-19-second.md", dry)
        self.assertIn("kept 2026-12-20-bare.md: 2026-12-22-today.md continues it but does not carry over: no issue here", dry)
        args = Path(f"{self.out}.args").read_text()
        self.assertIn("--state closed", args)
        self.assertIn("closed:>=2026-12-20", args)
        self.assertIn("# 3 handoff(s) to move (dry run", dry)
        self.assertEqual(len(list(self.folder.glob("*.md"))), 10)  # nothing moved
        applied = self.run_archive("--apply", closed=(5, 6))
        self.assertIn("# 3 handoff(s) moved.", applied)
        self.assertEqual(sorted(p.name for p in (self.folder / "archive").glob("*.md")),
                         ["2026-12-18-first.md", "2026-12-20-carry.md", "2026-12-20-closed.md"])
        self.assertTrue((self.folder / "2026-12-20-bare.md").exists())
        self.assertTrue((self.folder / "2026-12-22-today-closed.md").exists())
        self.assertTrue((self.folder / "2026-12-20-mixed.md").exists())
        # the handoffs listing no longer reads the archived ones
        self.assertNotIn("2026-12-18-first.md", subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "handoffs"], capture_output=True, text=True).stdout)

    def test_a_handoff_older_than_the_limit_moves_and_one_at_the_limit_stays(self):
        self.limits(7, 0)
        self.handoff("2026-12-14-old.md", "- A -> #5\n- no issue here", "- nobody checked")  # 8 days before 2026-12-22
        self.handoff("2026-12-14-clean.md", "- A -> #5")
        self.handoff("2026-12-15-limit.md", "- no issue here")  # 7 days: not older than 7
        dry = self.run_archive()
        self.assertEqual(re.findall(r"^would move (.+)$", dry, re.M),
                         ["2026-12-14-clean.md: older than 7 days",
                          "2026-12-14-old.md: older than 7 days; 2 of its Open and Unverified items name no issue"])
        self.assertFalse(Path(f"{self.out}.args").exists())  # the age rule asks the tracker nothing
        self.assertIn("# 2 handoff(s) moved.", self.run_archive("--apply"))
        self.assertEqual([p.name for p in self.folder.glob("*.md")], ["2026-12-15-limit.md"])

    def test_the_newest_handoffs_stay_under_every_rule(self):
        self.limits(7, 2)
        self.handoff("2026-12-01-a.md")
        self.handoff("2026-12-02-b.md", continues="2026-12-01-a.md")
        self.handoff("2026-12-03-c.md", "- A -> #5")  # old, all its issues closed, continued: one of the newest two
        self.handoff("2026-12-04-d.md", "- A -> #5", continues="2026-12-03-c.md")
        dry = self.run_archive(closed=(5,))
        self.assertEqual(re.findall(r"^would move (.+)$", dry, re.M),
                         ["2026-12-01-a.md: continued by 2026-12-02-b.md", "2026-12-02-b.md: older than 7 days"])

    def test_the_defaults_are_seven_days_and_the_newest_fifteen_and_zero_turns_the_age_rule_off(self):
        (self.project / "config/tracker.json").unlink()
        for day in range(1, 17):
            self.handoff(f"2026-11-{day:02d}-x.md")
        self.assertEqual(re.findall(r"^would move (.+)$", self.run_archive(), re.M), ["2026-11-01-x.md: older than 7 days"])
        self.limits(0)
        self.assertIn("# 0 handoff(s) to move", self.run_archive())
        self.limits(None, 0)
        self.assertIn("# 16 handoff(s) to move", self.run_archive())
        for day in (14, 15, 16):  # 8, 7 and 6 days before 2026-12-22, with the default age
            self.handoff(f"2026-12-{day}-y.md")
        self.assertEqual(re.findall(r"^would move (2026-12\S+)", self.run_archive(), re.M), ["2026-12-14-y.md:"])

    def test_an_age_limit_no_date_can_reach_leaves_the_other_rules_at_work(self):
        self.handoff("2026-12-18-first.md")
        self.handoff("2026-12-19-second.md", continues="2026-12-18-first.md")
        self.handoff("2026-12-20-closed.md", "- A -> #5")
        for days in (10 ** 9, 10 ** 6, 739_000):  # past timedelta's range, and before year 1 from 2026-12-22
            self.limits(days, 0)
            with self.subTest(days=days):
                self.assertEqual(re.findall(r"^would move (.+)$", self.run_archive(closed=(5,)), re.M),
                                 ["2026-12-18-first.md: continued by 2026-12-19-second.md",
                                  "2026-12-20-closed.md: all its Open and Unverified issues are closed"])

    def test_an_invalid_limit_is_refused_with_the_name_of_its_key(self):
        self.handoff("2026-11-01-x.md")
        for key, value in (("archive_after_days", -1), ("archive_after_days", "7"), ("archive_keep_newest", True),
                           ("archive_keep_newest", 1.5)):
            (self.project / "config/tracker.json").write_text(json.dumps({key: value}))
            result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "archive", "--today",
                                     "2026-12-22", "--apply"], capture_output=True, text=True)
            with self.subTest(key=key, value=value):
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(f"config/tracker.json: {key} must be a whole number from 0, not {value!r}", result.stderr)
                self.assertTrue((self.folder / "2026-11-01-x.md").exists())

    def test_apply_with_expect_moves_nothing_when_the_list_changed(self):
        self.handoff("2026-12-18-first.md", "- Task -> #1")
        self.handoff("2026-12-19-second.md", continues="2026-12-18-first")
        dry = self.run_archive()
        listed = [line for line in dry.splitlines() if line.startswith("would move ")]
        key = hashlib.sha256("\n".join(sorted(listed)).encode()).hexdigest()[:8]
        self.handoff("2026-12-20-late.md", "- A -> #5")  # eligible after the user saw the list
        self.handoff("2026-12-21-later.md", continues="2026-12-20-late")
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "FAKE_OUT": str(self.out), "HOME": self.tmp.name}
        self.out.write_text("[]")

        def apply(expect):
            return subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "archive", "--today",
                                   "2026-12-22", "--apply", "--expect", expect], capture_output=True, text=True, env=env)
        changed = apply(key)
        self.assertEqual(changed.returncode, 2, changed.stdout + changed.stderr)
        self.assertIn("the list changed", changed.stderr)
        self.assertEqual(len(list(self.folder.glob("*.md"))), 4)  # nothing moved
        now = [line for line in self.run_archive().splitlines() if line.startswith("would move ")]
        again = apply(hashlib.sha256("\n".join(sorted(now)).encode()).hexdigest()[:8])
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(len(list((self.folder / "archive").glob("*.md"))), 2)

    def test_tracked_files_move_with_git_mv_and_a_failing_tracker_keeps_issue_handoffs(self):
        self.handoff("2026-12-18-first.md", "- Task -> #1")
        self.handoff("2026-12-19-second.md", continues="2026-12-18-first.md")
        self.handoff("2026-12-17-issues.md", "- A -> #5")
        git = ["git", "-C", str(self.project), "-c", "user.name=T", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "x"], check=True)
        (self.bin / "gh").write_text('#!/bin/sh\necho boom >&2\nexit 1\n')
        self.run_archive("--apply")
        status = subprocess.run([*git, "status", "--porcelain"], capture_output=True, text=True).stdout
        self.assertIn("R  docs/agent-memory/sessions/2026-12-18-first.md -> docs/agent-memory/sessions/archive/2026-12-18-first.md", status)
        self.assertTrue((self.folder / "2026-12-19-second.md").exists())
        self.assertTrue((self.folder / "2026-12-17-issues.md").exists())  # the tracker failed: unknown state, kept

    def test_a_cycle_or_a_backward_reference_never_archives_the_newer_handoff(self):
        self.handoff("2026-12-18-a.md", continues="2026-12-19-b.md")
        self.handoff("2026-12-19-b.md", continues="2026-12-18-a.md")
        self.handoff("2026-12-20-c.md", continues="2026-12-21-d.md")
        self.handoff("2026-12-21-d.md")
        dry = self.run_archive()
        self.assertEqual(re.findall(r"^would move (\S+):", dry, re.M), ["2026-12-18-a.md"])
        self.assertIn("continued by 2026-12-19-b.md", dry)
        self.assertIn("# 1 handoff(s)", dry)

    def test_an_existing_archive_file_is_reported_and_not_counted(self):
        self.handoff("2026-12-18-first.md")
        self.handoff("2026-12-19-second.md", continues="2026-12-18-first.md")
        (self.folder / "archive").mkdir()
        (self.folder / "archive/2026-12-18-first.md").write_text("old\n")
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "archive",
                                 "--today", "2026-12-22"], capture_output=True, text=True)
        self.assertNotIn("would move", result.stdout)
        self.assertIn("# 0 handoff(s) to move", result.stdout)
        self.assertIn("archive/2026-12-18-first.md exists", result.stderr)

    def test_a_bad_header_date_falls_back_to_the_file_name_date(self):
        self.handoff("2026-12-18-first.md")
        text = (self.folder / "2026-12-18-first.md").read_text().replace("Date: 2026-12-18", "Date: yesterday")
        (self.folder / "2026-12-18-first.md").write_text(text)
        self.handoff("2026-12-19-second.md", continues="2026-12-18-first.md")
        self.assertIn("would move 2026-12-18-first.md", self.run_archive())


class DecideTests(unittest.TestCase):
    """sessions.py decide with a fake gh and glab on PATH (no network)."""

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
            fake.write_text('#!/bin/sh\necho "$0 $*" >> "$FAKE_CALLS"\n[ -n "$FAKE_FAIL" ] && exit 1\nexit 0\n')
            fake.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def decide(self, *args, url="git@github.com:me/repo.git", fail="", config=None):
        subprocess.run(["git", "-C", str(self.project), "remote", "remove", "origin"], capture_output=True)
        subprocess.run(["git", "-C", str(self.project), "remote", "add", "origin", url], check=True)
        if config is not None:
            (self.project / "config").mkdir(exist_ok=True)
            (self.project / "config/tracker.json").write_text(json.dumps(config))
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "FAKE_CALLS": str(self.calls), "FAKE_FAIL": fail, "HOME": self.tmp.name}
        return subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.project), "decide", *args],
                              capture_output=True, text=True, env=env)

    def called(self):
        """The tracker writes; not the api reads of the write-through (they fail here: the fake prints nothing), whose
        multi-line GraphQL query spans several lines of the log."""
        lines = self.calls.read_text().splitlines() if self.calls.exists() else []
        return [call for line in lines if line.startswith(str(self.bin))
                and not (call := line.split(" ", 1)[1]).startswith("api ")]

    def test_github_comment_label_and_close_build_the_right_calls(self):
        self.assertEqual(self.decide("7", "--action", "comment", "--text", "not now: waits on X").returncode, 0)
        self.assertEqual(self.decide("7", "--action", "label", "--text", "queued").returncode, 0)
        self.assertEqual(self.decide("7", "--action", "close", "--text", "done in abc", "--yes").returncode, 0)
        self.assertEqual(self.called(), ["issue comment 7 --body not now: waits on X", "issue edit 7 --add-label queued",
                                         "issue close 7 --comment done in abc"])

    def test_gitlab_close_notes_then_closes(self):
        result = self.decide("7", "--action", "close", "--text", "done", "--yes", url="git@gitlab.com:me/repo.git")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called(), ["issue note 7 -m done", "issue close 7"])

    def test_close_without_yes_is_refused_and_writes_nothing(self):
        result = self.decide("7", "--action", "close", "--text", "done")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--yes", result.stderr)
        self.assertEqual(self.called(), [])

    def test_dry_run_prints_the_call_and_writes_nothing(self):
        result = self.decide("7", "--action", "close", "--text", "done", "--yes", "--dry-run")
        self.assertEqual(result.returncode, 0)
        self.assertIn("would run: gh issue close 7 --comment done", result.stdout)
        self.assertEqual(self.called(), [])

    def test_label_defaults_to_queue_label_and_needs_one(self):
        self.assertEqual(self.decide("7", "--action", "label", config={"queue_label": "ready"}).returncode, 0)
        self.assertEqual(self.called(), ["issue edit 7 --add-label ready"])
        (self.project / "config/tracker.json").write_text("{}")
        self.assertEqual(self.decide("7", "--action", "label").returncode, 2)
        self.assertEqual(self.decide("7", "--action", "comment").returncode, 2)

    def test_a_failing_tool_is_an_error_and_no_tracker_writes_nothing(self):
        self.assertEqual(self.decide("7", "--action", "comment", "--text", "x", fail="1").returncode, 1)
        result = self.decide("7", "--action", "comment", "--text", "x", url="git@example.org:me/repo.git")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(self.called()), 1)

    def test_text_file_carries_quotes_and_non_ascii_and_stdin_works(self):
        reason = 'it\'s "done" $HOME `x` \u2014 \u043d\u0435'
        path = Path(self.tmp.name) / "reason.txt"
        path.write_text(reason + "\n", encoding="utf-8")
        self.assertEqual(self.decide("7", "--action", "comment", "--text-file", str(path)).returncode, 0)
        self.assertEqual(self.called(), ["issue comment 7 --body " + reason])
        both = self.decide("7", "--action", "comment", "--text", "x", "--text-file", str(path))
        self.assertEqual(both.returncode, 2)
        self.assertEqual(self.decide("7", "--action", "comment", "--text-file", str(path) + ".missing").returncode, 2)

    def test_public_check_refuses_a_finding_unless_forced(self):
        (self.project / "ci").mkdir()
        (self.project / "ci/check_public.py").write_text(
            "import sys\nsys.exit(1 if 'PRIVATE' in open(sys.argv[1], encoding='utf-8').read() else 0)\n")
        refused = self.decide("7", "--action", "comment", "--text", "see PRIVATE note")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("check_public", refused.stderr)
        self.assertEqual(self.called(), [])
        self.assertEqual(self.decide("7", "--action", "comment", "--text", "a clean reason").returncode, 0)
        forced = self.decide("7", "--action", "comment", "--text", "see PRIVATE note", "--force-public")
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertEqual(self.called(), ["issue comment 7 --body a clean reason", "issue comment 7 --body see PRIVATE note"])

    def test_queue_label_must_be_a_string(self):
        result = self.decide("7", "--action", "label", config={"queue_label": 5})
        self.assertEqual(result.returncode, 1)
        self.assertIn("queue_label must be a string", result.stderr)


class PrTableTests(unittest.TestCase):
    """_pr_table with a fake gh: no fork PRs, an open PR wins, CI read only for open PRs."""

    def test_fork_skipped_open_wins_and_ci_read_only_for_open(self):
        import sessions
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "bin").mkdir()
            (base / "project").mkdir()
            subprocess.run(["git", "init", "-q", str(base / "project")], check=True)
            subprocess.run(["git", "-C", str(base / "project"), "remote", "add", "origin", "git@github.com:me/repo.git"], check=True)
            rows = [{"number": 5, "headRefName": "feat/a", "baseRefName": "main", "state": "OPEN", "isCrossRepository": False},
                    {"number": 6, "headRefName": "feat/a", "baseRefName": "main", "state": "MERGED", "isCrossRepository": False},
                    {"number": 7, "headRefName": "feat/b", "baseRefName": "main", "state": "MERGED", "isCrossRepository": False},
                    {"number": 8, "headRefName": "feat/c", "baseRefName": "main", "state": "OPEN", "isCrossRepository": True}]
            (base / "list.json").write_text(json.dumps(rows))
            (base / "bin/gh").write_text(
                '#!/bin/sh\necho "$*" >> "$FAKE_CALLS"\n'
                'case "$*" in\n"pr list"*) cat "$FAKE_LIST";;\n'
                '"pr view"*) echo \'{"statusCheckRollup": [{"conclusion": "SUCCESS", "status": "COMPLETED"}]}\';;\nesac\n')
            (base / "bin/gh").chmod(0o755)
            env = {"PATH": f"{base / 'bin'}:{os.environ['PATH']}", "FAKE_CALLS": str(base / "calls"), "FAKE_LIST": str(base / "list.json")}
            with mock.patch.dict(os.environ, env):
                found, note = sessions._pr_table(base / "project", {"feat/a", "feat/b", "feat/c"})
            self.assertEqual(note, "")
            self.assertEqual(set(found), {"feat/a", "feat/b"})  # the fork's PR for feat/c is skipped
            self.assertTrue(found["feat/a"]["pr"].startswith("#5 "))  # open wins over the newer merged one
            self.assertEqual(found["feat/a"]["ci"], "passing")
            self.assertEqual(found["feat/b"]["ci"], "-")
            calls = (base / "calls").read_text().splitlines()
            self.assertNotIn("statusCheckRollup", calls[0])
            self.assertEqual([c for c in calls if c.startswith("pr view")], ["pr view 5 --json statusCheckRollup"])
