"""The Claude Code clear handoff is tied to one process, checkout and conversation transition."""
import io
import json
import os
import subprocess
import sys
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
        settings = self.root / '.claude/settings.json'
        settings.parent.mkdir()
        hook = {'type': 'command', 'command': 'python3 "${CLAUDE_PROJECT_DIR}/scripts/auto_clear.py" --hook'}
        with patch.object(clear, 'auto_clear', return_value=True):
            for stop, expected in (None, False), ([{'hooks': [{**hook, 'async': True}]}], False), \
                    ([{'hooks': [{'type': 'command', 'command': 'make lint'}]}], False), ([{'hooks': [hook]}], True):
                with self.subTest(stop=stop):
                    settings.write_text(json.dumps({'hooks': {'Stop': stop} if stop else {}}))
                    reply = clear.arm(self.root, self.name)
                    self.assertEqual('end this turn' in reply and 'auto_clear' in reply, expected)
                    if not expected:
                        self.assertIn('Run /clear, then send Continue', reply)
        self.assertEqual(json.loads(self.marker.read_text())['cleared'], False)

    def test_session_start_writes_the_ack_only_after_loading_and_arm_clears_an_old_one(self):
        loaded = clear.loaded_path(self.marker)
        clear.arm(self.root, self.name)
        self.end()
        output, ack = clear.hook_with_ack({'hook_event_name': 'SessionStart', 'cwd': str(self.root),
                                           'session_id': 'new', 'source': 'clear'})
        self.assertIn('additionalContext', output['hookSpecificOutput'])
        self.assertEqual(ack, loaded)
        self.assertFalse(loaded.exists())  # main() writes it after printing the output
        self.assertEqual(clear.hook_with_ack({'hook_event_name': 'SessionStart', 'cwd': str(self.root),
                                              'session_id': 'new', 'source': 'clear'}), ({}, None))
        loaded.write_text('loaded')
        clear.arm(self.root, self.name)
        self.assertFalse(loaded.exists())
        # a refused start (marker not cleared, so nothing is loaded) has no ack
        self.assertEqual(clear.hook_with_ack({'hook_event_name': 'SessionStart', 'cwd': str(self.root),
                                              'session_id': 'new', 'source': 'clear'}), ({}, None))

    def test_main_writes_the_ack_after_printing_the_loaded_context_only(self):
        clear.arm(self.root, self.name)
        self.end()
        loaded = clear.loaded_path(self.marker)
        event = json.dumps({'hook_event_name': 'SessionStart', 'cwd': str(self.root), 'session_id': 'new', 'source': 'clear'})
        order = []
        with patch.object(sys, 'argv', ['clear_handoff.py', '--hook']), patch.object(sys, 'stdin', io.StringIO(event)), \
                patch('builtins.print', side_effect=lambda *a, **k: order.append(('print', loaded.exists()))), \
                patch.object(clear, 'atomic_bytes', side_effect=lambda *a: order.append(('ack', a[0]))):
            self.assertEqual(clear.main(), 0)
        self.assertEqual(order, [('print', False), ('ack', loaded)])
        with patch.object(sys, 'argv', ['clear_handoff.py', '--hook']), patch.object(sys, 'stdin', io.StringIO(event)), \
                patch('builtins.print'), patch.object(clear, 'atomic_bytes') as write:
            clear.main()  # the marker is gone: nothing was loaded, so no ack
        write.assert_not_called()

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

    def test_active_work_passes_the_own_pid_only_when_given(self):
        with patch.object(clear, 'in_flight_work', return_value=([], None)) as scan:
            clear.active_work(41, 'old')
            clear.active_work(41, 'old', own_pid=9)
        self.assertEqual([call.kwargs for call in scan.call_args_list], [{'own_pid': None}, {'own_pid': 9}])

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

    def test_a_handoff_over_the_length_limit_is_not_armed(self):
        # The limit of check_memory (#311): about 100 lines, about 120 with the data sections.
        short = self.path.read_text()
        self.path.write_text(short + 'x\n' * 100)
        with patch.object(clear, 'state_directory', return_value=self.marker.parent), \
                patch.object(clear, 'repository', return_value=(self.root,)):
            for arm in (lambda: clear.arm(self.root, self.name),
                        lambda: clear.arm_continuation(self.root, self.name, 'codex', 'old')):
                with self.assertRaisesRegex(ValueError, r'handoff has 109 lines; shorten it to about 100'):
                    arm()
            self.assertFalse(self.marker.exists())
            self.assertEqual(list(self.marker.parent.glob('continue-*.json')), [])
            self.path.write_text(short + '\n## Data state\n\nNone.\n' + 'x\n' * 100)   # 113 lines, limit 120
            self.assertIn(self.name, clear.arm(self.root, self.name))

    def test_open_items_without_an_issue_are_named_and_do_not_refuse_arming(self):
        # With `create: ask` the session cannot give an item a number without the user's yes (user decision 2026-12-27).
        self.path.write_text(self.path.read_text() + '\n## Open\n\n- Finish the parser -> #12\n- Ask about the limit\n'
                             '- Try the other client\n')
        self.assertNotIn('Open item', clear.arm(self.root, self.name))          # no tracker here: nothing to name
        (self.root / 'config').mkdir()
        (self.root / 'config/tracker.json').write_text('{"kind": "github"}')
        with patch.object(clear, 'state_directory', return_value=self.marker.parent), \
                patch.object(clear, 'repository', return_value=(self.root,)):
            for reply in (clear.arm(self.root, self.name), clear.arm_continuation(self.root, self.name, 'codex', 'old')):
                first, _, note = reply.partition('\n')
                self.assertTrue(first.startswith('Handoff armed for'), reply)
                self.assertEqual(note, 'Note: 2 Open items name no issue (lines 14, 15); they live only in this handoff.')
                # The phrase the user sends stays at the end of the first line, and it is the one that loads the handoff.
                phrase = first.partition('then send ')[2].removesuffix('.')
            self.assertRegex(phrase, r'^Continue AP-[0-9a-f]{12}$')
            self.path.write_text(self.path.read_text().replace('- Try the other client\n', ''))
            self.assertIn('Note: 1 Open item names no issue (line 14); it lives only in this handoff.', clear.arm(self.root, self.name))
            self.path.write_text(self.path.read_text() + '- Try the other client\n')
            self.assertIn('Continue task A.', clear.claim_continuation(str(self.root), 'codex', 'new', phrase))
        self.assertTrue(self.marker.exists())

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

    def test_a_marker_is_named_by_the_repository_and_the_process(self):
        # Exercise the real path derivation in a separate temporary directory.
        with patch.object(clear, 'location', wraps=REAL_LOCATION), \
                patch.object(clear.tempfile, 'gettempdir', return_value=str(self.root)), \
                patch.object(clear, 'claude_above', return_value=41), patch.object(clear, 'started', return_value='first'), \
                patch.object(clear, 'repository', side_effect=lambda path: (path, path.parents[-2] / '.git')):
            marker = clear.location(self.root)[1]
            self.assertEqual(marker, clear.location(self.root / 'worktree')[1])   # every worktree reads the same one
            self.assertNotEqual(marker, clear.location(Path('/elsewhere/project'))[1])
            with patch.object(clear, 'started', return_value='reused'):
                self.assertNotEqual(marker, clear.location(self.root)[1])


class LinkedWorktreeTests(unittest.TestCase):
    """A session in a linked worktree, in a repository whose handoffs exist only in the main checkout (#329)."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.main, self.tree, state = base / 'main', base / 'main' / '.claude' / 'worktrees' / 'task', base / 'state'
        self.main.mkdir()
        state.mkdir()

        def git(*args):
            subprocess.run(['git', '-C', str(self.main), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                            *args], check=True, capture_output=True)
        git('init', '-q')
        (self.main / '.gitignore').write_text('docs/agent-memory/sessions/\n.claude/worktrees/\n')
        git('add', '.gitignore')
        git('commit', '-q', '-m', 'start')
        git('worktree', 'add', '-q', str(self.tree), '-b', 'task')
        self.name = 'docs/agent-memory/sessions/2026-12-20-task.md'
        self.path = self.main / self.name
        self.path.parent.mkdir(parents=True)
        self.path.write_text('# Task\n\n## Work in flight\n\nNone.\n\n## Resume\n\nContinue task A.\n')
        for mocked in (patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': 'old'}),
                       patch.object(clear.tempfile, 'gettempdir', return_value=str(state)),
                       patch.object(clear, 'claude_above', return_value=41),
                       patch.object(clear, 'started', return_value='first'),
                       patch.object(clear, 'transition', return_value='clear'),
                       patch.object(clear, 'missing_clear_hooks', return_value=[]),
                       patch.object(clear, 'in_flight_work', return_value=([], None))):
            mocked.start()
            self.addCleanup(mocked.stop)

    def hook(self, kind, session, cwd=None):
        return clear.hook({'hook_event_name': kind, 'cwd': str(cwd or self.tree), 'session_id': session,
                           'reason': 'clear', 'source': 'clear'})

    def test_a_handoff_of_the_main_checkout_is_armed_in_the_worktree_and_loaded_there_once(self):
        for armed_in, name in ((self.tree, self.name), (self.tree, str(self.path)), (self.main, self.name)):
            with self.subTest(armed_in=armed_in.name, name=name):
                reply = clear.arm(armed_in, name)
                self.assertIn(str(self.path) if armed_in == self.tree else f': {self.name}.', reply)
                self.assertTrue(clear.location(self.tree)[1].is_file())   # where the Stop hook of auto_clear looks
                self.assertEqual(self.hook('SessionEnd', 'old'), {})
                loaded = self.hook('SessionStart', 'new')['hookSpecificOutput']['additionalContext']
                self.assertIn('Continue task A.', loaded)
                self.assertIn(str(self.path), loaded)   # the worktree has no such file: the whole path opens it
                self.assertEqual(self.hook('SessionStart', 'new'), {})

    def test_the_worktrees_own_handoff_wins_and_is_shown_by_its_relative_path(self):
        own = self.tree / self.name
        own.parent.mkdir(parents=True)
        own.write_text(self.path.read_text().replace('task A', 'task B'))
        self.assertIn(f': {self.name}.', clear.arm(self.tree, self.name))
        self.hook('SessionEnd', 'old')
        loaded = self.hook('SessionStart', 'new')['hookSpecificOutput']['additionalContext']
        self.assertIn('Continue task B.', loaded)
        self.assertNotIn(str(self.main / 'docs'), loaded)

    def test_a_conversation_that_starts_in_another_checkout_loads_the_worktrees_handoff_once(self):
        own = self.tree / self.name
        own.parent.mkdir(parents=True)
        own.write_text(self.path.read_text().replace('task A', 'task B'))
        sibling = self.tree.with_name('sibling')
        subprocess.run(['git', '-C', str(self.main), 'worktree', 'add', '-q', str(sibling), '-b', 'sibling'],
                       check=True, capture_output=True)
        for start_in in (self.main, sibling):
            with self.subTest(start_in=start_in.name):
                clear.arm(self.tree, self.name)
                self.hook('SessionEnd', 'old')
                loaded = self.hook('SessionStart', 'new', start_in)['hookSpecificOutput']['additionalContext']
                self.assertIn('Continue task B.', loaded)
                self.assertIn(str(own), loaded)
                self.assertEqual(self.hook('SessionStart', 'new'), {})

    def test_a_marker_that_names_a_folder_outside_the_repository_loads_nothing(self):
        other = self.main.parent / 'other'
        (other / self.path.parent.relative_to(self.main)).mkdir(parents=True)
        (other / self.name).write_text(self.path.read_text())
        for holder in (str(other), str(self.main.parent), str(self.main / 'docs'), str(self.main / 'none'), 7):
            with self.subTest(holder=holder):
                clear.arm(self.tree, self.name)
                marker = clear.location(self.tree)[1]
                marker.write_text(json.dumps({**json.loads(marker.read_text()), 'holder': holder}))
                self.hook('SessionEnd', 'old')
                with self.assertRaises(ValueError):   # main() prints {} for it
                    self.hook('SessionStart', 'new')
        self.assertEqual(clear.holder_of(self.tree, None), self.tree)   # a marker of before the field

    def test_a_missing_handoff_is_refused_with_both_places_named(self):
        with self.assertRaisesRegex(ValueError, 'of this worktree or of the main checkout'):
            clear.arm(self.tree, 'docs/agent-memory/sessions/2026-12-20-none.md')
        with self.assertRaisesRegex(ValueError, 'of this worktree or of the main checkout'):
            clear.arm(self.tree, '.gitignore')

    def test_the_continuation_phrase_loads_the_main_checkouts_handoff_in_the_worktree_only(self):
        reply = clear.arm_continuation(self.tree, self.name, 'codex', 'old')
        self.assertIn(str(self.path), reply)
        prompt = reply.partition('then send ')[2].removesuffix('.')
        self.assertIsNone(clear.claim_continuation(str(self.main), 'codex', 'new', prompt))   # armed for the worktree
        loaded = clear.claim_continuation(str(self.tree), 'codex', 'new', prompt)
        self.assertIn('Continue task A.', loaded)
        self.assertIn(str(self.path), loaded)

    def test_the_stop_hook_of_auto_clear_finds_a_marker_armed_from_the_main_checkout(self):
        import auto_clear as ac
        started = []
        clear.arm(self.main, self.name)
        transcript = self.tree / 'old.jsonl'
        transcript.write_text('')
        with patch.object(ac, 'auto_clear', return_value=True), patch.object(ac, 'active_work', return_value=None), \
                patch.object(ac, 'pane_refusal', return_value=None), patch.object(ac, 'acquire', return_value=Path('lock')):
            output = ac.hook({'hook_event_name': 'Stop', 'session_id': 'old', 'cwd': str(self.tree),
                              'transcript_path': str(transcript)}, {'TMUX': 'x', 'TMUX_PANE': '%1'}, None, lambda *args: started.append(args))
        self.assertIn('clearing this conversation', output['systemMessage'])
        self.assertEqual(started[0][2], clear.location(self.main)[1])


REAL_LOCATION = clear.location
