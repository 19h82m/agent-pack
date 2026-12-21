"""The Claude Code clear handoff is tied to one process, checkout and conversation transition."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import clear_handoff as clear


class ClearHandoffTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.marker = self.root / 'local' / 'state.json'
        self.marker.parent.mkdir()
        self.name = 'docs/agent-memory/sessions/2026-12-20-task.md'
        self.path = self.root / self.name
        self.path.parent.mkdir(parents=True)
        self.path.write_text('# Task\n\n## Work in flight\n\nNone.\n\n## Resume\n\nContinue task A.\n')
        for mocked in (patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': 'old'}),
                       patch.object(clear, 'location', return_value=(self.root, self.marker, 41)),
                       patch.object(clear, 'transition', return_value='clear'),
                       patch.object(clear, 'missing_clear_hooks', return_value=[]),
                       patch.object(clear, 'in_flight_work', return_value=([], None))):
            mocked.start()
            self.addCleanup(mocked.stop)

    def end(self, session='old', reason='clear'):
        return clear.hook({'hook_event_name': 'SessionEnd', 'cwd': str(self.root), 'session_id': session, 'reason': reason})

    def start(self, session='new', source='clear'):
        return clear.hook({'hook_event_name': 'SessionStart', 'cwd': str(self.root), 'session_id': session, 'source': source})

    def test_continuation_claim_checks_client_worktree_and_old_session(self):
        other = self.root / 'other'
        other.mkdir()
        with patch.object(clear, 'state_directory', return_value=self.marker.parent), \
                patch.object(clear, 'repository', side_effect=lambda cwd: (cwd,)):
            for client, reset in clear.NEW_CONVERSATION.items():
                with self.subTest(client=client):
                    reply = clear.arm_continuation(self.root, self.name, client, 'old')
                    self.assertIn(reset, reply)
                    prompt = reply.partition('then send ')[2].removesuffix('.')
                    self.assertIsNone(clear.claim_continuation(str(other), client, 'new', prompt))
                    self.assertIsNone(clear.claim_continuation(str(self.root), 'claude', 'new', prompt))
                    self.assertIsNone(clear.claim_continuation(str(self.root), client, 'old', prompt))
                    self.assertIsNone(clear.claim_continuation(str(self.root), client, 'new', 'Continue'))
                    loaded = clear.claim_continuation(str(self.root), client, 'new', prompt)
                    self.assertIn('Continue task A.', loaded)
                    self.assertIsNone(clear.claim_continuation(str(self.root), client, 'other', prompt))

    def test_continuation_claim_expires_and_file_changes_invalidate_it(self):
        with patch.object(clear, 'state_directory', return_value=self.marker.parent), \
                patch.object(clear, 'repository', return_value=(self.root,)):
            def arm():
                return clear.arm_continuation(self.root, self.name, 'codex', 'old').partition('then send ')[2][:-1]
            prompt = arm()
            future = clear.time.time() + clear.TTL + 1
            with patch.object(clear.time, 'time', return_value=future):
                self.assertIsNone(clear.claim_continuation(str(self.root), 'codex', 'new', prompt))
            prompt = arm()
            self.path.write_text(self.path.read_text().replace('task A', 'task B'))
            self.assertIsNone(clear.claim_continuation(str(self.root), 'codex', 'new', prompt))

    def test_exact_handoff_is_loaded_once_only_after_old_session_clears(self):
        self.assertIn(self.name, clear.arm(self.root, self.name))
        self.assertEqual(self.start(source='startup'), {})
        self.assertEqual(self.end(), {})
        loaded = self.start()['hookSpecificOutput']['additionalContext']
        self.assertIn('Continue task A.', loaded)
        self.assertNotIn('Work in flight', loaded)
        self.assertEqual(self.start(), {})

    def test_arm_tells_the_agent_whether_the_stop_hook_clears(self):
        manual = clear.arm(self.root, self.name)
        self.assertIn('Run /clear, then send Continue', manual)
        with patch.object(clear, 'auto_clear', return_value=True):
            automatic = clear.arm(self.root, self.name)
        self.assertIn('auto_clear', automatic)
        self.assertIn('end this turn', automatic)
        self.assertEqual(json.loads(self.marker.read_text())['cleared'], False)

    def test_wrong_session_cannot_approve_the_transition(self):
        clear.arm(self.root, self.name)
        self.end(session='unrelated')
        self.assertEqual(self.start(), {})

    def test_later_clear_discards_old_marker_when_previous_start_was_missed(self):
        clear.arm(self.root, self.name)
        self.end()
        self.assertTrue(json.loads(self.marker.read_text())['cleared'])
        self.end(session='intervening')
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.start(session='third'), {})

    def test_background_scan_is_scoped_to_the_current_process(self):
        with patch.object(clear, 'in_flight_work', return_value=([], None)) as scan:
            clear.arm(self.root, self.name)
        self.assertEqual(scan.call_args.args[1], [41])

    def test_non_object_hook_input_is_ignored(self):
        for value in (None, '', [], 0):
            self.assertEqual(clear.hook(value), {})

    def test_exit_and_changed_file_never_load(self):
        clear.arm(self.root, self.name)
        self.end(reason='logout')
        self.assertEqual(self.start(), {})
        clear.arm(self.root, self.name)
        self.end()
        self.path.write_text(self.path.read_text().replace('task A', 'task B'))
        self.assertEqual(self.start(), {})

    def test_busy_or_untrusted_handoff_is_not_armed(self):
        with patch.object(clear, 'in_flight_work', return_value=(['background shell'], None)):
            with self.assertRaisesRegex(ValueError, 'background shell'):
                clear.arm(self.root, self.name)
        with self.assertRaises(ValueError):
            clear.arm(self.root, 'outside.md')
        self.path.write_text(self.path.read_text().replace('None.', 'A worker is running.'))
        with self.assertRaisesRegex(ValueError, 'work in flight'):
            clear.arm(self.root, self.name)
        self.assertFalse(self.marker.exists())

    def test_work_started_after_arming_prevents_loading(self):
        clear.arm(self.root, self.name)
        with patch.object(clear, 'in_flight_work', return_value=(['background shell'], None)):
            self.end()
        self.assertFalse(self.marker.exists())

    def test_arming_refuses_missing_hooks(self):
        with patch.object(clear, 'missing_clear_hooks', return_value=['SessionEnd']):
            with self.assertRaisesRegex(ValueError, 'SessionEnd'):
                clear.arm(self.root, self.name)
        self.assertFalse(self.marker.exists())

    def test_large_resume_uses_reference_and_expired_marker_is_dropped(self):
        with self.path.open('a') as stream:
            stream.write('x' * clear.MAX_CONTEXT_CHARS)
        clear.arm(self.root, self.name)
        self.end()
        self.assertIn('Read the Resume section', self.start()['hookSpecificOutput']['additionalContext'])
        clear.arm(self.root, self.name)
        self.end()
        data = json.loads(self.marker.read_text())
        with patch.object(clear.time, 'time', return_value=data['armed_at'] + clear.TTL + 1):
            self.assertEqual(self.start(), {})

    def test_process_identity_and_worktree_use_separate_markers(self):
        # Exercise the real path derivation in a separate temporary directory.
        with patch.object(clear, 'location', wraps=REAL_LOCATION), \
                patch.object(clear.tempfile, 'gettempdir', return_value=str(self.root)), \
                patch.object(clear, 'claude_above', return_value=41), patch.object(clear, 'started', return_value='first'), \
                patch.object(clear, 'repository', side_effect=lambda path: (path, self.root / '.git')):
            marker = clear.location(self.root)[1]
            self.assertNotEqual(marker, clear.location(self.root / 'worktree')[1])
            with patch.object(clear, 'started', return_value='reused'):
                self.assertNotEqual(marker, clear.location(self.root)[1])


REAL_LOCATION = clear.location
