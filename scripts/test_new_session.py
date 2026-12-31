"""new_session.py starts the next session from a handoff only when asked, and closes the old one only after a start."""
import io
import json
import os
import shlex
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import new_session

HANDOFF = """# Topic

Date: 2026-12-11

## Work in flight

{flight}

## Resume

Project /tmp/x. Read "this" file.
Second line with $HOME.

## Suggested memory notes

None.
"""


class NewSessionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.sessions = self.root / "docs/agent-memory/sessions"
        self.sessions.mkdir(parents=True)
        self.mode("auto")
        self.record = self.root / "argv.json"
        fake = self.root / "fake_launch.py"
        fake.write_text("import json, os, sys\n"
                        f"json.dump({{'argv': sys.argv[1:], 'cwd': os.getcwd()}}, open({str(self.record)!r}, 'w'))\n"
                        "print('started new-session')\n"
                        "sys.exit(int(os.environ.get('FAKE_EXIT', '0')))\n")
        env = patch.dict(os.environ, {"AGENT_PACK_NEW_SESSION": f"{shlex.quote(sys.executable)} {shlex.quote(str(fake))} --"})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("FAKE_EXIT", None)
        cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, cwd)
        self.real_close = new_session.schedule_close
        self.close = patch.object(new_session, "schedule_close").start()
        self.tmux = patch.object(new_session, "tmux_session", return_value=("$7", "old-session")).start()
        self.work = patch.object(new_session, "in_flight_work", return_value=([], None)).start()
        self.panes = patch.object(new_session, "tmux_panes", return_value=[101]).start()
        self.addCleanup(patch.stopall)

    def mode(self, mode):
        (self.root / "config").mkdir(exist_ok=True)
        (self.root / "config/agent-pack.json").write_text(json.dumps({"invocation": {"new_session": mode}}))

    def handoff(self, flight="None.", name="2026-12-11-topic.md"):
        (self.sessions / name).write_text(HANDOFF.format(flight=flight), encoding="utf-8")

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = new_session.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_manual_mode_starts_nothing(self):
        self.handoff()
        (self.root / "config/agent-pack.json").write_text("{}")   # the default
        code, _, err = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("invocation.new_session is manual", err)
        self.assertFalse(self.record.exists())
        self.close.assert_not_called()

    def test_propose_mode_needs_the_users_yes(self):
        self.handoff()
        self.mode("propose")
        code, _, err = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("--confirmed", err)
        self.assertFalse(self.record.exists())
        code, out, _ = self.run_main("--confirmed")
        self.assertEqual(code, 0)
        self.assertTrue(self.record.exists())
        self.assertIn("closes in 90 s", out)

    def test_session_mode_falls_back_to_manual(self):
        for text in ("not json", "[]", '{"invocation": []}', '{"invocation": {"new_session": "always"}}',
                     '{"invocation": {"new_session": "auto", "other": 1}}',
                     '{"invocation": {"new_session": "auto", "auto_commands": ["missing"]}}'):
            (self.root / "config/agent-pack.json").write_text(text)
            self.assertEqual(new_session.session_mode(self.root), "manual", text)
        (self.root / "config/agent-pack.json").unlink()
        self.assertEqual(new_session.session_mode(self.root), "manual")

    def test_unset_command_starts_nothing(self):
        self.handoff()
        os.environ["AGENT_PACK_NEW_SESSION"] = ""
        code, _, err = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("AGENT_PACK_NEW_SESSION is not set", err)
        self.assertFalse(self.record.exists())
        self.close.assert_not_called()

    def test_work_in_flight_keeps_the_session(self):
        self.handoff("- Background agent reviewing #160, writes /tmp/review.md")
        code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("work in flight, so this session stays: - Background agent", err)
        self.assertFalse(self.record.exists())
        self.close.assert_not_called()

    def test_running_work_keeps_the_session(self):
        self.handoff()
        self.work.return_value = (["Claude Code background agent a1", "codex exec (pid 9)"], None)
        code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("work still runs in this session, so nothing started and it stays: "
                      "Claude Code background agent a1; codex exec (pid 9)", err)
        self.assertEqual(self.work.call_args.args[1], [101])
        self.panes.assert_called_once_with("$7")
        self.assertFalse(self.record.exists())
        self.close.assert_not_called()

    def test_keep_old_starts_beside_running_work_and_names_it(self):
        self.handoff()
        self.work.return_value = (["Claude Code background agent a1", "codex exec (pid 9)"], None)
        named = ("this session stays open (close it yourself); work still running in it: "
                 "Claude Code background agent a1; codex exec (pid 9)")
        code, out, _ = self.run_main("--keep-old", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn(f"would start; {named}", out)
        self.assertFalse(self.record.exists())
        code, out, _ = self.run_main("--keep-old")
        self.assertEqual(code, 0)
        self.assertTrue(self.record.exists())
        self.assertIn(f"started from 2026-12-11-topic.md; {named}", out)
        self.close.assert_not_called()

    def test_keep_old_refuses_a_handoff_with_work_in_flight(self):
        self.handoff("- Background agent reviewing #160")
        for argv in (["--keep-old"], ["--keep-old", "--dry-run"]):
            code, out, err = self.run_main(*argv)
            self.assertEqual((code, out), (1, ""))
            self.assertIn("could take that work for its own; set its Work in flight to None.", err)
            self.assertIn("- Background agent reviewing #160", err)
            self.assertNotIn("this session stays", err)
        self.assertFalse(self.record.exists())
        self.close.assert_not_called()

    def test_unchecked_client_starts_but_keeps_the_old_session(self):
        self.handoff()
        self.work.return_value = ([], "codex leaves no record of background shells")
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertTrue(self.record.exists())
        self.assertIn("this session stays open (codex leaves no record of background shells; close it yourself)", out)
        self.close.assert_not_called()
        self.assertIn("would start; this session stays open (codex", self.run_main("--dry-run")[1])

    def test_starts_with_the_resume_text_and_closes_the_old_session(self):
        self.handoff()
        code, out, _ = self.run_main("--close-after", "30")
        self.assertEqual(code, 0)
        seen = json.loads(self.record.read_text())
        self.assertEqual(seen["argv"][0], "--")
        self.assertEqual(seen["argv"][1], 'Project /tmp/x. Read "this" file.\nSecond line with $HOME.')
        self.assertEqual(Path(seen["cwd"]).resolve(), self.root.resolve())
        self.assertIn("started new-session", out)
        self.close.assert_called_once_with("$7", "old-session", 30)

    def test_keep_old_and_outside_tmux_leave_the_session(self):
        self.handoff()
        code, out, _ = self.run_main("--keep-old")
        self.assertEqual(code, 0)
        self.assertIn("stays open", out)
        self.tmux.return_value = None
        self.assertEqual(self.run_main()[0], 0)
        self.close.assert_not_called()
        self.assertEqual(self.work.call_args.args[1], [])   # outside tmux no panes are searched

    def test_failed_start_keeps_the_session(self):
        self.handoff()
        os.environ["FAKE_EXIT"] = "3"
        code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("exited 3; this session stays", err)
        self.close.assert_not_called()

    def test_dry_run_and_named_handoff(self):
        self.handoff(name="2026-12-10-older.md")
        self.handoff("- something", name="2026-12-11-newer.md")
        code, out, _ = self.run_main("--dry-run", "--handoff", "2026-12-10-older.md")
        self.assertEqual(code, 0)
        self.assertIn("2026-12-10-older.md", out)
        self.assertIn("would close tmux session old-session ($7) after 90 s unless renamed or work runs then", out)
        self.assertFalse(self.record.exists())

    def test_default_handoff_checks_the_same_file_it_launches(self):
        self.handoff("- CI of #162 still running")
        (self.root / "2026-12-11-topic.md").write_text(HANDOFF.format(flight="None."), encoding="utf-8")
        code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("work in flight", err)
        self.assertFalse(self.record.exists())

    def test_a_name_fills_the_placeholder_and_without_one_the_option_is_left_out(self):
        self.handoff()
        base = os.environ["AGENT_PACK_NEW_SESSION"].removesuffix(" --")
        for setting, argv, given in (
                ("-n {name} --", ["--name", "app-Manager-1"], ["-n", "app-Manager-1", "--"]),
                ("--name={name} --", ["--name", "app-Manager-1"], ["--name=app-Manager-1", "--"]),
                ("-n {name} --", [], ["--"]), ("--name={name} --", [], ["--"]), ("-v {name} --", [], ["--"]),
                ("{name} --", [], ["--"]), ("-- {name}", [], ["--"])):
            with self.subTest(setting=setting, argv=argv):
                os.environ["AGENT_PACK_NEW_SESSION"] = f"{base} {setting}"
                code, out, _ = self.run_main(*argv)
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(self.record.read_text())["argv"][:-1], given)
                self.assertNotIn("without the name", out)

    def test_a_command_without_the_placeholder_starts_unnamed_and_says_so(self):
        self.handoff()
        for argv in (["--name", "app-Manager-1", "--dry-run"], ["--name", "app-Manager-1"]):
            code, out, _ = self.run_main(*argv)
            self.assertEqual(code, 0)
            self.assertIn("without the name app-Manager-1: AGENT_PACK_NEW_SESSION has no {name}", out)
        self.assertEqual(json.loads(self.record.read_text())["argv"][:-1], ["--"])

    def test_a_name_that_is_no_plain_word_is_refused(self):
        self.handoff()
        for name in ("", "-x", "a b", "a;b", "a$b", "a\nb"):
            with self.subTest(name=name), self.assertRaises(SystemExit):
                self.run_main(f"--name={name}")
        self.assertFalse(self.record.exists())

    def test_tmux_session_reads_id_and_name(self):
        patch.stopall()
        done = new_session.subprocess.CompletedProcess([], 0, stdout="$3 agent-pack 2026\n")
        with patch.dict(os.environ, {"TMUX": "/tmp/tmux-1/default,1,0", "TMUX_PANE": "%5"}), \
                patch.object(new_session.subprocess, "run", return_value=done) as run:
            self.assertEqual(new_session.tmux_session(), ("$3", "agent-pack 2026"))
        self.assertIn("#{session_id} #S", run.call_args.args[0])
        done.stdout = "$4 work \n"
        with patch.dict(os.environ, {"TMUX": "/tmp/tmux-1/default,1,0", "TMUX_PANE": "%5"}), \
                patch.object(new_session.subprocess, "run", return_value=done):
            self.assertEqual(new_session.tmux_session(), ("$4", "work "))   # a trailing space stays in the name
        with patch.dict(os.environ, {"TMUX": "", "TMUX_PANE": ""}):
            self.assertIsNone(new_session.tmux_session())

    def test_close_command_targets_the_session_id(self):
        with patch.object(new_session.subprocess, "Popen") as popen:
            self.real_close("$12", "it's old", 5)
        script = popen.call_args.args[0][2]
        check = shlex.join([sys.executable, "-B", str(Path(new_session.__file__).resolve().with_name("session_work.py")),
                            "--tmux", "$12"])
        self.assertEqual(script, f"sleep 5; {check} && [ \"$(tmux display-message -p -t '$12' '#S' 2>/dev/null)\" = "
                                 "'it'\"'\"'s old' ] && tmux kill-session -t '$12'")
        self.assertTrue(popen.call_args.kwargs["start_new_session"])

    def test_close_script_kills_only_a_session_that_kept_its_name_and_runs_nothing(self):
        tmux = self.root / "bin/tmux"
        tmux.parent.mkdir()
        names = self.root / "name.txt"
        tmux.write_text("#!/bin/sh\n"
                        f"log={shlex.quote(str(self.root / 'tmux.log'))}\n"
                        "echo \"$*\" >> \"$log\"\n"
                        f"[ \"$1\" = display-message ] && cat {shlex.quote(str(names))}\n"
                        "exit 0\n")
        tmux.chmod(0o755)
        rename = ["sh", "-c", f"printf 'renamed\\n' > {shlex.quote(str(names))}"]   # a rename during the check
        for name, check, killed in (("it's old ", ["true"], True), ("renamed", ["true"], False),
                                    ("it's old", ["true"], False), ("it's old ", ["false"], False),
                                    ("it's old ", rename, False)):
            with self.subTest(name=name, check=check):
                with patch.object(new_session.subprocess, "Popen") as popen:
                    self.real_close("$12", "it's old ", 0, check)
                (self.root / "tmux.log").unlink(missing_ok=True)
                names.write_text(name + "\n")
                env = {**os.environ, "PATH": f"{tmux.parent}:{os.environ['PATH']}"}
                new_session.subprocess.run(["sh", "-c", popen.call_args.args[0][2]], env=env, check=False, timeout=10)
                calls = (self.root / "tmux.log").read_text().splitlines() if (self.root / "tmux.log").exists() else []
                self.assertEqual(calls[:1], [] if check == ["false"] else ["display-message -p -t $12 #S"])
                self.assertEqual("kill-session -t $12" in calls, killed, calls)

if __name__ == "__main__":
    unittest.main()
