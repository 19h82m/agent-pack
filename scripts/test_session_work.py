"""session_work.py finds the background work of a Claude Code, Codex or OpenCode session and agent commands under the
tmux panes, and keeps every session but a cleanly checked Claude Code one open."""
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr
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
        def note(task, status, kind="task-notification", kind_type="user"):
            content = f"<task-notification>\n<task-id>{task}</task-id>\n<output-file>x</output-file>\n<status>{status}</status>"
            return json.dumps({"type": kind_type, "origin": {"kind": kind}, "message": {"content": content}})
        absorbed = json.dumps({"type": "attachment", "attachment": {
            "type": "queued_command", "origin": {"kind": "task-notification"},
            "prompt": "<task-notification>\n<task-id>amidturn</task-id>\n<status>killed</status>"}})
        def peer(task, handback, kind_type="queued_command"):   # a subagent's report or message to the parent
            origin = {"kind": "peer", "from": task, "senderTaskId": task, "body": "report"}
            if handback:
                origin["handbackToolUseId"] = "toolu_1"
            return json.dumps({"type": "attachment", "attachment": {
                "type": kind_type, "origin": origin, "prompt": f'<agent-message from="{task}">\nreport'}})
        queued = json.dumps({"type": "queue-operation", "operation": "enqueue",   # typed by a person: not proof
                             "content": "<task-notification>\n<task-id>aqueued</task-id>\n<status>completed</status>"})
        quoted = json.dumps({"type": "user", "message": {"content": "<task-id>aquoted</task-id> <status>completed</status>"}})
        (projects / f"{SESSION}.jsonl").write_text("\n".join([
            note("adone", "completed"), note("aagain", "completed"), note("aagain", "running"),
            note("aforged", "completed", kind="human"), note("ablob", "completed", kind_type="api-request-blob"),
            absorbed, queued, quoted, peer("ahandback", True), peer("apeer", False), peer("aother", True, "other"),
            peer("aresumed", True), note("aresumed", "running"),   # the last record counts: resumed after it
            peer("alater", True), peer("alater", False),            # a plain message after the hand-back: still done
            "not json <task-notification>", "[]"]) + "\n")
        tasks = self.root / f"tmp/claude-{os.getuid()}/-w/{SESSION}/tasks"
        tasks.mkdir(parents=True)
        for agent in ("adone", "arun", "aagain", "aforged", "ablob", "aquoted", "amidturn", "aqueued", "ahandback",
                      "apeer", "aother", "aresumed", "alater"):
            target = projects / f"agent-{agent}.jsonl"
            target.write_text("")
            (tasks / f"{agent}.output").symlink_to(target)
        for shell in ("bheld", "bdone", "bown"):
            (tasks / f"{shell}.output").write_text("")
        # The foreground command running the script: its shell (ancestor 7) writes stdout to bown.output, and a
        # sibling in the same pipe (`new_session.py ... | tail`) holds that file too.
        (self.root / "7/fd").mkdir(parents=True)
        (self.root / "7/fd/1").symlink_to(tasks / "bown.output")
        with patch.object(work, "open_files", return_value={str(tasks / "bheld.output"),
                                                            str(tasks / "bown.output")}) as held:
            found = work.claude_work(env, {7})
        held.assert_called_once_with({7})
        self.assertEqual(found, ["Claude Code background agent aagain", "Claude Code background agent ablob",
                                 "Claude Code background agent aforged", "Claude Code background agent aother",
                                 "Claude Code background agent apeer", "Claude Code background agent aqueued",
                                 "Claude Code background agent aquoted", "Claude Code background agent aresumed",
                                 "Claude Code background agent arun", "Claude Code background shell bheld"])
        with patch.object(work, "PROC", self.root / "missing"), patch.object(work, "open_files") as held:
            # without /proc (macOS) agents are still checked; shells are not, and in_flight_work keeps the session
            self.assertEqual(work.claude_work(env, set())[0], "Claude Code background agent aagain")
        held.assert_not_called()

    def test_nested_background_agent_notifications_and_resumption(self):
        env = self.claude_env()
        projects = self.root / "config/projects/-w"
        children = projects / SESSION / "subagents"
        children.mkdir(parents=True)
        tasks = self.root / f"tmp/claude-{os.getuid()}/-w/{SESSION}/tasks"
        tasks.mkdir(parents=True)
        def note(task, status, timestamp=None):
            return json.dumps({"type": "user", "origin": {"kind": "task-notification"}, "timestamp": timestamp,
                               "message": {"content": f"<task-notification><task-id>{task}</task-id><status>{status}</status>"}})
        (projects / f"{SESSION}.jsonl").write_text("\n".join([
            note("resumed", "running", "2026-12-19T13:00:00Z"),
            note("finished-later", "running", "2026-12-19T11:00:00Z"),
            note("ambiguous", "running")]))
        (children / "agent-parent.jsonl").write_text("\n".join([
            note("nested-done", "completed"), note("resumed", "completed", "2026-12-19T12:00:00Z"),
            note("finished-later", "completed", "2026-12-19T12:00:00Z"), note("ambiguous", "completed")]))
        for task in ("nested-done", "nested-active", "resumed", "finished-later", "ambiguous"):
            target = children / f"agent-{task}.jsonl"
            target.touch()
            (tasks / f"{task}.output").symlink_to(target)
        self.assertEqual(work.claude_work(env, set()), ["Claude Code background agent ambiguous",
                         "Claude Code background agent nested-active", "Claude Code background agent resumed"])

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
                                        ("busy", "interacted"), ("lost", "started"), ("empty", "started"),
                                        ("nested", "started"))]
        self.codex_rollout("parent", {"type": "task_started"}, *activity)
        self.codex_rollout("busy", {"type": "task_started"}, {"type": "task_complete"}, {"type": "task_started"})
        self.codex_rollout("done", {"type": "task_started"}, {"type": "task_complete"})
        self.codex_rollout("aborted", {"type": "task_started"}, {"type": "turn_aborted"})
        self.codex_rollout("empty")
        grandchild = {"type": "item_completed", "item": {"type": "SubAgentActivity", "agent_thread_id": "grandchild"}}
        back = {"type": "item_completed", "item": {"type": "SubAgentActivity", "agent_thread_id": "parent"}}
        self.codex_rollout("nested", {"type": "task_started"}, grandchild, back, {"type": "task_complete"})
        self.codex_rollout("grandchild", {"type": "task_started"})
        self.assertEqual(work.codex_work(env, set()),
                         ["Codex subagent busy", "Codex subagent lost (rollout not found)",
                          "Codex subagent empty (no turn ended yet)", "Codex subagent grandchild"])
        real = work.codex_events
        def unreadable(path):
            if "grandchild" in path.name:
                raise PermissionError(13, "Permission denied")
            return real(path)
        with patch.object(work, "codex_events", side_effect=unreadable):   # keeps what it found before
            self.assertEqual(work.codex_work(env, set())[-2:], ["Codex subagent empty (no turn ended yet)",
                                                               "Codex subagent grandchild (rollout unreadable: Permission denied)"])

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
        with patch.dict(work.READERS, {"claude": lambda e, m: []}), \
                patch.object(work, "parent_map", return_value={1: 0}):
            self.assertEqual(work.in_flight_work(claude, None), ([], "the tmux session's panes could not be listed"))

    def test_own_pid_replaces_this_process_when_choosing_the_ancestors_to_skip(self):
        parents = {10: 1, 11: 10, 12: 11, 13: 10, 20: 1}   # 12 is this process, 11 the client's, 13 runs beside it
        seen = []
        def agents(panes, parent_map, mine):
            seen.append(mine)
            return []
        env = {"CLAUDE_CODE_SESSION_ID": SESSION}
        for kwargs, expected in (({}, {12, 11, 10, 1}), ({"own_pid": 11}, {11, 10, 1}), ({"own_pid": None}, {12, 11, 10, 1})):
            with self.subTest(kwargs=kwargs), patch.dict(work.READERS, {"claude": lambda e, m: []}), \
                    patch.object(work, "parent_map", return_value=parents), patch.object(work.os, "getpid", return_value=12), \
                    patch.object(work, "agent_processes", side_effect=agents):
                self.assertEqual(work.in_flight_work(env, [10], **kwargs), ([], None))
                self.assertEqual(seen[-1], expected)

    def test_missing_claude_transcript_is_reported_without_proc(self):
        with patch.object(work, 'parent_map', return_value=None), patch.dict(work.READERS, {'claude': lambda e, m: None}):
            self.assertEqual(work.in_flight_work({'CLAUDE_CODE_SESSION_ID': SESSION}, [1]),
                             ([], "the claude session's records were not found"))

    def test_tmux_panes_and_the_command_line(self):
        done = work.subprocess.CompletedProcess([], 0, stdout="101\n202\n")
        with patch.object(work.subprocess, "run", return_value=done) as run:
            self.assertEqual(work.tmux_panes("$3"), [101, 202])
        self.assertEqual(run.call_args.args[0][:5], ["tmux", "list-panes", "-s", "-t", "$3"])
        for result in (work.subprocess.CompletedProcess([], 1, stdout="101\n"), work.subprocess.CompletedProcess([], 0, stdout="")):
            with patch.object(work.subprocess, "run", return_value=result):
                self.assertIsNone(work.tmux_panes("$3"))
        with patch.object(work.subprocess, "run", side_effect=OSError("no tmux")):
            self.assertIsNone(work.tmux_panes("$3"))
        for outcome, code in ((([], None), 0), ((["codex exec (pid 4)"], None), 1), (([], "reason"), 1)):
            with self.subTest(outcome=outcome), patch.object(work, "tmux_panes", return_value=[1]) as panes, \
                    patch.object(work, "in_flight_work", return_value=outcome), redirect_stderr(io.StringIO()):
                self.assertEqual(work.main(["--tmux", "$3"]), code)
            panes.assert_called_once_with("$3")

    def test_without_proc_nothing_closes(self):
        with patch.object(work, "parent_map", return_value=None), \
                patch.dict(work.READERS, {"claude": lambda e, m: []}):
            self.assertEqual(work.in_flight_work({"CLAUDE_CODE_SESSION_ID": SESSION}, [1]),
                             ([], "processes cannot be listed here (no /proc)"))


if __name__ == "__main__":
    unittest.main()
