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
        self.tmux = patch.object(new_session, "tmux_session", return_value="old-session").start()
        self.addCleanup(patch.stopall)

    def handoff(self, flight="None.", name="2026-12-11-topic.md"):
        (self.sessions / name).write_text(HANDOFF.format(flight=flight), encoding="utf-8")

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = new_session.main(list(argv))
        return code, out.getvalue(), err.getvalue()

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
        self.assertIn("work in flight", err)
        self.assertFalse(self.record.exists())
        self.close.assert_not_called()

    def test_starts_with_the_resume_text_and_closes_the_old_session(self):
        self.handoff()
        code, out, _ = self.run_main("--close-after", "30")
        self.assertEqual(code, 0)
        seen = json.loads(self.record.read_text())
        self.assertEqual(seen["argv"][0], "--")
        self.assertEqual(seen["argv"][1], 'Project /tmp/x. Read "this" file.\nSecond line with $HOME.')
        self.assertEqual(Path(seen["cwd"]).resolve(), self.root.resolve())
        self.assertIn("started new-session", out)
        self.close.assert_called_once_with("old-session", 30)

    def test_keep_old_and_outside_tmux_leave_the_session(self):
        self.handoff()
        code, out, _ = self.run_main("--keep-old")
        self.assertEqual(code, 0)
        self.assertIn("stays open", out)
        self.tmux.return_value = None
        self.assertEqual(self.run_main()[0], 0)
        self.close.assert_not_called()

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
        self.assertIn("would close tmux session old-session after 90 s", out)
        self.assertFalse(self.record.exists())

    def test_close_command_quotes_the_session_name(self):
        with patch.object(new_session.subprocess, "Popen") as popen:
            self.real_close("a b'c", 5)
        script = popen.call_args.args[0][2]
        self.assertEqual(script, "sleep 5; tmux kill-session -t '=a b'\"'\"'c'")
        self.assertTrue(popen.call_args.kwargs["start_new_session"])


if __name__ == "__main__":
    unittest.main()
