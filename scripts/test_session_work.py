"""session_work.py finds the background work of a Claude Code, Codex or OpenCode session and agent commands under the
tmux panes, and keeps every session but a cleanly checked Claude Code one open."""
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import session_work as work

SESSION = "11111111-2222-3333-4444-555555555555"


class ClientTests(unittest.TestCase):
    def test_innermost_client_wins(self):
        claude = {"CLAUDE_CODE_SESSION_ID": SESSION}
        self.assertEqual(work.client(claude), "claude")
        self.assertEqual(work.client({**claude, "CODEX_THREAD_ID": "t"}), "codex")
        self.assertEqual(work.client({**claude, "OPENCODE_SESSION_ID": "ses_1"}), "opencode")
        self.assertEqual(work.client({}), "unknown")

    def test_agent_command(self):
        for argv, expected in (
                (["claude", "-p", "--permission-mode", "dontAsk"], "claude -p"),
                (["/usr/bin/node", "/opt/bin/claude", "--print", "x"], "claude -p"),
                (["claude", "--resume", "abc"], None),   # an interactive session
                (["codex", "exec", "-C", "/w"], "codex exec"),
                (["codex", "app-server"], None),
                (["opencode", "run", "--session", "s"], "opencode run"),
                (["opencode", "serve"], None),
                (["agy", "--agent", "a", "--print=", "--input-format", "stream-json"], "agy --print"),
                (["agy"], None),
                (["python3", "-B", "scripts/cross_check.py", "review", "--step", "x"], "cross_check.py review"),
                (["python3", "-B", "scripts/sessions.py", "list"], None),
                ([], None)):
            with self.subTest(argv=argv):
                self.assertEqual(work.agent_command(argv), expected)

    def test_agent_processes_skip_this_scripts_ancestors(self):
        parents = {10: 1, 11: 10, 12: 11, 13: 10, 14: 13, 20: 1, 21: 20}
        argv = {11: ["codex", "exec"], 12: ["python3", "new_session.py"], 13: ["bash"],
                14: ["opencode", "run"], 21: ["claude", "-p"]}
        with patch.object(work, "argv_of", side_effect=lambda pid: argv.get(pid, [])):
            # pane 10: 11 is this script's ancestor; 14 runs beside it; pane 20 belongs to another tmux session
            self.assertEqual(work.agent_processes([10], parents, {12, 11, 10, 1}), ["opencode run (pid 14)"])
            self.assertEqual(work.agent_processes([], parents, set()), [])

    def test_ancestors_stop_at_a_loop(self):
        self.assertEqual(work.ancestors({5: 4, 4: 1, 1: 0}, 5), {5, 4, 1})
        self.assertEqual(work.ancestors({5: 6, 6: 5}, 5), {5, 6})


class RecordTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def claude_env(self):
        return {"CLAUDE_CODE_SESSION_ID": SESSION, "CLAUDE_CONFIG_DIR": str(self.root / "config"),
                "CLAUDE_CODE_TMPDIR": str(self.root / "tmp")}

    def test_claude_agents_until_notified_and_shells_while_held(self):
        env = self.claude_env()
        proc = patch.object(work, "PROC", self.root)   # macOS has no /proc; open_files is replaced below
        proc.start()
        self.addCleanup(proc.stop)
        self.assertIsNone(work.claude_work(env, set()))   # no transcript yet
        projects = self.root / "config/projects/-w"
        projects.mkdir(parents=True)
        notified = '<task-notification>\\n<task-id>adone</task-id>\\n<output-file>x</output-file>\\n<status>completed</status>'
        (projects / f"{SESSION}.jsonl").write_text(json.dumps({"content": notified}) + "\n")
        tasks = self.root / f"tmp/claude-{os.getuid()}/-w/{SESSION}/tasks"
        tasks.mkdir(parents=True)
        for agent in ("adone", "arun"):
            target = projects / f"agent-{agent}.jsonl"
            target.write_text("")
            (tasks / f"{agent}.output").symlink_to(target)
        for shell in ("bheld", "bdone"):
            (tasks / f"{shell}.output").write_text("")
        with patch.object(work, "open_files", return_value={str(tasks / "bheld.output")}) as held:
            found = work.claude_work(env, {7})
        held.assert_called_once_with({7})
        self.assertEqual(found, ["Claude Code background agent arun", "Claude Code background shell bheld"])

    def codex_rollout(self, thread, *payloads):
        folder = self.root / "codex/sessions/2026/12/11"
        folder.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps({"type": "event_msg", "payload": payload}) for payload in payloads]
        (folder / f"rollout-2026-12-11T13-00-00-{thread}.jsonl").write_text("\n".join([*lines, "not json"]) + "\n")

    def test_codex_subagents_whose_last_turn_did_not_end(self):
        env = {"CODEX_THREAD_ID": "parent", "CODEX_HOME": str(self.root / "codex")}
        self.assertIsNone(work.codex_work(env, set()))
        activity = [{"type": "item_completed", "item": {"type": "SubAgentActivity", "kind": kind, "agent_thread_id": child}}
                    for child, kind in (("busy", "started"), ("done", "started"), ("aborted", "started"),
                                        ("busy", "interacted"), ("lost", "started"))]
        self.codex_rollout("parent", {"type": "task_started"}, *activity)
        self.codex_rollout("busy", {"type": "task_started"}, {"type": "task_complete"}, {"type": "task_started"})
        self.codex_rollout("done", {"type": "task_started"}, {"type": "task_complete"})
        self.codex_rollout("aborted", {"type": "task_started"}, {"type": "turn_aborted"})
        self.assertEqual(work.codex_work(env, set()),
                         ["Codex subagent busy", "Codex subagent lost (rollout not found)"])

    def test_opencode_busy_child_sessions_at_any_depth(self):
        data = self.root / "data"
        env = {"OPENCODE_SESSION_ID": "ses_parent", "XDG_DATA_HOME": str(data)}
        self.assertIsNone(work.opencode_work(env, set()))
        (data / "opencode").mkdir(parents=True)
        with sqlite3.connect(data / "opencode/opencode.db") as db:
            db.execute("CREATE TABLE session_v2 (id TEXT, parent_id TEXT, title TEXT, time_busy INT, time_idle INT)")
            db.executemany("INSERT INTO session_v2 VALUES (?, ?, ?, ?, ?)", [
                ("ses_parent", None, "main", 50, 10),         # this session is busy running the script itself
                ("ses_a", "ses_parent", "review", 30, None),
                ("ses_b", "ses_parent", "", 20, 40),          # finished
                ("ses_c", "ses_b", "", 45, 40),               # grandchild, busy again
                ("ses_d", "ses_other", "", 45, None)])        # another session's child
        db.close()
        self.assertEqual(work.opencode_work(env, set()),
                         ["OpenCode subagent session ses_a (review)", "OpenCode subagent session ses_c"])
        self.assertIsNone(work.opencode_work({**env, "OPENCODE_SESSION_ID": "ses_missing"}, set()))


class DecisionTests(unittest.TestCase):
    def decide(self, env, own, parents=None, processes=()):
        reader = patch.dict(work.READERS, {name: (lambda e, m: own) for name in work.READERS})
        with reader, patch.object(work, "parent_map", return_value={1: 0} if parents is None else parents), \
                patch.object(work, "agent_processes", return_value=list(processes)):
            return work.in_flight_work(env, [1])

    def test_only_a_clean_claude_session_may_close(self):
        claude = {"CLAUDE_CODE_SESSION_ID": SESSION}
        self.assertEqual(self.decide(claude, []), ([], None))
        found, keep = self.decide(claude, ["Claude Code background agent a"], processes=["codex exec (pid 3)"])
        self.assertEqual(found, ["Claude Code background agent a", "codex exec (pid 3)"])
        self.assertEqual(self.decide(claude, None)[1], "the claude session's records were not found")
        self.assertEqual(self.decide({"CODEX_THREAD_ID": "t"}, [])[1], "codex leaves no record of background shells")
        self.assertIn("not Claude Code, Codex or OpenCode", self.decide({}, None)[1])

    def test_without_proc_nothing_closes(self):
        with patch.object(work, "parent_map", return_value=None), \
                patch.dict(work.READERS, {"claude": lambda e, m: []}):
            self.assertEqual(work.in_flight_work({"CLAUDE_CODE_SESSION_ID": SESSION}, [1]),
                             ([], "processes cannot be listed here (no /proc)"))


if __name__ == "__main__":
    unittest.main()
