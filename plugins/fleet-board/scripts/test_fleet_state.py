"""The fleet-board hook keeps one state file per session and, in panel mode only, waits for the panel's decision."""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fleet_state  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        env = patch.dict(os.environ, {'FLEET_HOME': str(self.home), 'FLEET_WAIT_SECONDS': '2'})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('FLEET_APPROVALS', None)

    def run_hook(self, **event):
        event.setdefault('session_id', 's1')
        event.setdefault('cwd', '/work/myapp')
        out = io.StringIO()
        with patch('sys.stdin', io.StringIO(json.dumps(event))), redirect_stdout(out):
            self.assertEqual(fleet_state.main(['--hook']), 0)
        return json.loads(out.getvalue()) if out.getvalue().strip() else None

    def state(self, session='s1'):
        return json.loads((self.home / 'sessions' / f'{session}.json').read_text())

    def decide(self, **decision):
        """Write the panel's decision for the request the session waits on, once it appears, with the card the panel
        showed for it (the request in the state file) unless the decision names another."""
        def later():
            for _ in range(100):
                try:
                    request = self.state()['request']
                except (OSError, ValueError, KeyError):
                    request = None
                if request and request.get('id'):
                    shown = {key: request.get(key, default) for key, default in
                             (('action', ''), ('why', ''), ('questions', []))}
                    path = self.home / 'decisions' / f'{request["id"]}.json'
                    path.write_text(json.dumps({'id': request['id'], 'by': 'fleet-board', 'shown': shown, **decision}))
                    return
                time.sleep(0.02)
        thread = threading.Thread(target=later)
        thread.start()
        return thread


class StateTests(Base):
    def test_a_session_goes_from_start_to_work_to_a_finished_turn(self):
        self.run_hook(hook_event_name='SessionStart')
        self.assertEqual(self.state()['status'], 'idle')
        self.assertEqual(self.state()['project'], 'myapp')
        self.run_hook(hook_event_name='UserPromptSubmit', prompt='fix the import')
        self.run_hook(hook_event_name='PostToolUse', tool_name='Bash', tool_input={'command': 'pytest -q'})
        state = self.state()
        self.assertEqual(state['status'], 'working')
        self.assertEqual(state['last_step'], 'Bash: pytest -q')
        self.assertEqual(state['steps'], ['prompt: fix the import', 'Bash: pytest -q'])
        self.run_hook(hook_event_name='Stop')
        state = self.state()
        self.assertEqual((state['status'], state['waiting_for'], state['reason']), ('idle', 'user', 'turn_done'))
        self.assertTrue(state['waiting_since'])

    def test_a_permission_request_outside_panel_mode_is_recorded_and_not_answered(self):
        answer = self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash',
                               tool_input={'command': 'uv add python-dateutil', 'description': 'date parsing'})
        self.assertIsNone(answer)
        state = self.state()
        self.assertEqual((state['status'], state['reason']), ('waiting', 'approval'))
        self.assertEqual(state['request']['action'], 'Bash: uv add python-dateutil')
        self.assertEqual(state['request']['why'], 'date parsing')
        self.assertFalse(state['panel_mode'])
        self.assertNotIn('held_until', state['request'])

    def test_a_question_keeps_its_text_and_options(self):
        self.run_hook(hook_event_name='PreToolUse', tool_name='AskUserQuestion', tool_input={'questions': [
            {'question': 'Keep the old WAV header?', 'options': [{'label': 'yes'}, {'label': 'no'}]}]})
        request = self.state()['request']
        self.assertEqual(request['kind'], 'question')
        self.assertEqual(request['questions'], [{'question': 'Keep the old WAV header?', 'options': ['yes', 'no']}])

    def test_the_next_tool_result_clears_the_wait(self):
        self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'ls'})
        self.run_hook(hook_event_name='PostToolUse', tool_name='Bash', tool_input={'command': 'ls'})
        self.assertIsNone(self.state()['request'])
        self.assertEqual(self.state()['status'], 'working')

    def test_session_end_removes_the_state(self):
        self.run_hook(hook_event_name='SessionStart')
        self.run_hook(hook_event_name='SessionEnd')
        self.assertFalse((self.home / 'sessions' / 's1.json').exists())

    def test_a_state_file_read_half_written_is_read_again(self):
        (self.home / 'sessions').mkdir(parents=True)
        path = self.home / 'sessions' / 's1.json'
        path.write_text('{"started_at": "2026-12-01T08:00:00+02:00", "steps": ["Bash: ls"], "status"')

        def finish(_seconds):
            """The writer completes the file while the hook pauses between reads, not after a timer that a busy
            runner can outlast (#102)."""
            path.write_text(json.dumps({'started_at': '2026-12-01T08:00:00+02:00', 'steps': ['Bash: ls'], 'status': 'working'}))
        with patch.object(fleet_state.time, 'sleep', side_effect=finish) as pause:
            self.run_hook(hook_event_name='UserPromptSubmit', prompt='go on')
        pause.assert_called_once_with(fleet_state.READ_PAUSE)
        state = self.state()
        self.assertEqual(state['started_at'], '2026-12-01T08:00:00+02:00')
        self.assertEqual(state['steps'], ['Bash: ls', 'prompt: go on'])

    def test_worktrees_belong_to_their_project(self):
        self.assertEqual(fleet_state.project('/work/myapp/.claude/worktrees/agent-1/backend'), 'myapp')
        self.assertEqual(fleet_state.project('/work/worktrees/otherapp/otherapp-w1'), 'otherapp')

    def test_a_broken_state_file_never_stops_the_session(self):
        (self.home / 'sessions').mkdir(parents=True)
        (self.home / 'sessions' / 's1.json').write_text('{broken')
        self.run_hook(hook_event_name='UserPromptSubmit', prompt='go')
        self.assertEqual(self.state()['status'], 'working')

    def test_session_end_removes_the_subagents_record(self):
        self.run_hook(hook_event_name='SessionStart')
        (self.home / 'subagents').mkdir()
        (self.home / 'subagents' / 's1.json').write_text('{}')
        self.run_hook(hook_event_name='SessionEnd')
        self.assertFalse((self.home / 'subagents' / 's1.json').exists())

    def test_the_folders_the_hook_creates_are_private_under_a_group_umask(self):
        fleet = self.home / 'fleet'
        old = os.umask(0o002)
        try:
            with patch.dict(os.environ, {'FLEET_HOME': str(fleet)}):
                self.run_hook(hook_event_name='SessionStart')
        finally:
            os.umask(old)
        for folder in (fleet, fleet / 'sessions', fleet / 'decisions', fleet / 'panel'):
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700, folder)


class SecretTests(Base):
    def test_secrets_are_masked_in_steps_and_requests(self):
        cases = {
            'curl -H "Authorization: Bearer abcdef1234567890xyz" https://x': 'Bearer ***',
            'psql postgresql://u@h/db?password=hunter2&x=1': 'password=***&x=1',
            'export GITHUB_TOKEN=ghp_0123456789abcdefghij0123456789': 'GITHUB_TOKEN=***',
            'gh auth login --with-token ghp_0123456789abcdefghij0123456789': '--with-token ***',
            'mytool --api-key s3cr3tvalue run': '--api-key *** run',
            'echo github_pat_11ABCDEFG0123456789_abcdefghijklmnop': 'echo ***',
            'git push https://oauth2:glpat-abcdefghij0123456789@gitlab.com/x': 'oauth2:***@gitlab',
            'ANTHROPIC_API_KEY=sk-ant-api03-abcdefghijklmnopqrstuv run': 'ANTHROPIC_API_KEY=*** run',
            'curl -d token=xoxb-1234567890-abcdefghij slack': 'token=***',
            'aws s3 ls # AKIAABCDEFGHIJKLMNOP': '# ***',
            'curl "https://x/?sig=QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU2Nzg5"': 'sig=***',
            'echo \'{"password": "hunter2"}\'': '"password": "***"',
        }
        for command, expected in cases.items():
            with self.subTest(command=command):
                self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': command})
                state = self.state()
                self.assertIn(expected, state['request']['action'])
                for secret in ('abcdef1234567890xyz', 'hunter2', 'ghp_0123', 's3cr3t', 'github_pat_11', 'glpat-',
                               'sk-ant', 'xoxb-', 'AKIAABC', 'QUJDREVG'):
                    self.assertNotIn(secret, json.dumps(state))

    def test_ordinary_text_is_kept(self):
        self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash',
                      tool_input={'command': 'uv run pytest -q --max_tokens=4096 app/tests', 'description': 'run tests'})
        request = self.state()['request']
        self.assertEqual(request['action'], 'Bash: uv run pytest -q --max_tokens=4096 app/tests')
        self.assertEqual(request['why'], 'run tests')

    def test_passwords_in_urls_curl_and_mysql_are_masked(self):
        cases = {
            'psql postgresql://app:S3cretPass@db.local/app': 'psql postgresql://app:***@db.local/app',  # allow-secret
            'curl -u admin:hunter2 https://x': 'curl -u admin:*** https://x',
            'curl --user=admin:hunter2 https://x': 'curl --user=admin:*** https://x',
            'mysql -h db -u root -psecretpw app': 'mysql -h db -u root -p*** app',
        }
        for command, expected in cases.items():
            with self.subTest(command=command):
                self.assertEqual(fleet_state.redact(command), expected)

    def test_ordinary_words_and_paths_are_kept(self):
        for command in (
            'Basic validation for the import form',
            'add basic validation everywhere',
            'the Bearer of the session',
            'PYTHONPATH=/work/agent-pack/plugins/fleet-board/scripts/long python3 x.py',
            'hf run --tokenizer=fast model',
            'tokenizer=fast',
            'mysql -h db -u root -p app',
            'git push -u origin main',
            'pytest -p no:cacheprovider -q',
        ):
            with self.subTest(command=command):
                self.assertEqual(fleet_state.redact(command), command)

    def test_a_header_with_basic_auth_is_masked(self):
        self.assertEqual(fleet_state.redact('curl -H "Authorization: Basic dXNlcjpwYXNz" x'),
                         'curl -H "Authorization: Basic ***" x')

    def test_prompt_and_question_text_are_masked(self):
        self.run_hook(hook_event_name='UserPromptSubmit', prompt='use password=hunter2 for the db')
        self.assertEqual(self.state()['last_step'], 'prompt: use password=*** for the db')
        self.run_hook(hook_event_name='PreToolUse', tool_name='AskUserQuestion', tool_input={'questions': [
            {'question': 'Keep token=abc123def?', 'options': ['yes']}]})
        self.assertEqual(self.state()['request']['questions'][0]['question'], 'Keep token=***')


class FailureTests(Base):
    def test_a_usage_limit_with_its_reset_time(self):
        self.run_hook(hook_event_name='StopFailure', error='rate_limit',
                      last_assistant_message="You've hit your limit · resets 3pm (Europe/Sofia)")
        state = self.state()
        self.assertEqual(state['status'], 'error')
        self.assertEqual(state['failure']['kind'], 'limit')
        self.assertEqual(state['failure']['until'], '15:00')
        self.assertIn('resets 3pm', state['failure']['text'])

    def test_logged_out_and_other_api_errors(self):
        self.run_hook(hook_event_name='StopFailure', error='authentication_failed', error_details='401')
        self.assertEqual(self.state()['failure']['kind'], 'auth')
        self.run_hook(hook_event_name='StopFailure', error='server_error',
                      last_assistant_message='API Error: 500', error_details='Internal server error')
        failure = self.state()['failure']
        self.assertEqual((failure['kind'], failure['error'], failure['until']), ('api', 'server_error', ''))
        self.assertEqual(failure['text'], 'API Error: 500 Internal server error')

    def test_the_failure_stays_until_the_session_works_again(self):
        self.run_hook(hook_event_name='StopFailure', error='rate_limit', error_details='429 Too Many Requests')
        self.run_hook(hook_event_name='Notification', notification_type='idle_prompt')
        self.assertEqual(self.state()['status'], 'error')
        self.assertEqual(self.state()['failure']['until'], '')
        self.run_hook(hook_event_name='UserPromptSubmit', prompt='go on')
        self.assertEqual(self.state()['status'], 'working')
        self.assertIsNone(self.state()['failure'])

    def test_a_reset_date_is_not_read_as_an_hour(self):
        found = fleet_state.failure({'error': 'rate_limit', 'last_assistant_message': 'Weekly limit, resets 2026-12-02 09:00'})
        self.assertEqual((found['kind'], found['until']), ('limit', ''))
        self.assertEqual(fleet_state.failure({'error': 'billing_error', 'error_details': 'card declined'})['kind'], 'api')

    def test_reset_times_in_24_hour_form(self):
        found = fleet_state.failure({'error': 'rate_limit', 'last_assistant_message': 'Limit reached, resets at 9:30'})
        self.assertEqual(found['until'], '09:30')
        found = fleet_state.failure({'error': 'unknown', 'error_details': 'Usage limit reached · resets 12am'})
        self.assertEqual((found['kind'], found['until']), ('limit', '00:00'))


class LockTests(Base):
    def test_a_stuck_lock_holder_never_hangs_the_hook(self):
        import fcntl
        folder = self.home / 'sessions'
        folder.mkdir(parents=True)
        holder = open(folder / 's1.lock', 'w')
        fcntl.flock(holder, fcntl.LOCK_EX)
        try:
            with patch.object(fleet_state, 'LOCK_WAIT', 0.3, create=True):
                thread = threading.Thread(target=self.run_hook, kwargs={'hook_event_name': 'Stop'}, daemon=True)
                begun = time.monotonic()
                thread.start()
                thread.join(3)
                self.assertFalse(thread.is_alive(), 'the hook waits for the lock forever')
                self.assertLess(time.monotonic() - begun, 2)
        finally:
            fcntl.flock(holder, fcntl.LOCK_UN)
            holder.close()
        self.assertFalse((folder / 's1.json').exists())
        # Once the lock is free the hook works as before.
        self.run_hook(hook_event_name='Stop')
        self.assertEqual(self.state()['status'], 'idle')


class PanelTests(Base):
    def setUp(self):
        super().setUp()
        (self.home / 'panel').mkdir(parents=True)
        (self.home / 'panel' / 's1').write_text('on')
        # A Fleet pane is open somewhere: its mod touched the heartbeat just now.
        (self.home / 'pane-alive').write_text('1')

    def test_without_an_open_pane_the_session_asks_at_once(self):
        os.environ['FLEET_WAIT_SECONDS'] = '2'
        for age in (None, fleet_state.PANE_FRESH + 30):
            with self.subTest(age=age):
                beat = self.home / 'pane-alive'
                if age is None:
                    beat.unlink(missing_ok=True)
                else:
                    beat.write_text('1')
                    os.utime(beat, (time.time() - age, time.time() - age))
                begun = time.monotonic()
                answer = self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'x'})
                self.assertLess(time.monotonic() - begun, 1)
                self.assertIsNone(answer)
                state = self.state()
                self.assertEqual(state['status'], 'waiting')
                # Never held: the panel refuses it and says to decide in the session.
                self.assertNotIn('held_until', state['request'])

    def test_the_wait_is_bounded_by_the_hook_timeout(self):
        self.assertEqual((fleet_state.DEFAULT_WAIT, fleet_state.MAX_WAIT), (300, 330))
        hooks = json.loads((Path(fleet_state.__file__).parents[1] / 'hooks/hooks.json').read_text())['hooks']
        for name in ('PermissionRequest', 'PreToolUse'):
            timeout = hooks[name][0]['hooks'][0]['timeout']
            self.assertGreaterEqual(timeout, fleet_state.MAX_WAIT + fleet_state.GRACE + fleet_state.LOCK_WAIT * 2 + 10, name)
            self.assertLessEqual(timeout, 600, name)
        os.environ['FLEET_WAIT_SECONDS'] = '99999'
        seen = []
        with patch.object(fleet_state, 'decision', lambda _id, deadline: seen.append(deadline - time.monotonic())):
            self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'x'})
        self.assertLessEqual(seen[0], fleet_state.MAX_WAIT)

    def test_approve_allows_the_call(self):
        thread = self.decide(kind='approve')
        answer = self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'ls'})
        thread.join()
        self.assertEqual(answer['hookSpecificOutput']['decision'], {'behavior': 'allow'})
        self.assertEqual(self.state()['status'], 'working')

    def test_deny_with_an_instruction_passes_it_on(self):
        thread = self.decide(kind='deny', text='use the stdlib')
        answer = self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'x'})
        thread.join()
        self.assertEqual(answer['hookSpecificOutput']['decision'], {'behavior': 'deny', 'message': 'use the stdlib'})

    def test_pause_interrupts(self):
        thread = self.decide(kind='pause')
        answer = self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'x'})
        thread.join()
        self.assertTrue(answer['hookSpecificOutput']['decision']['interrupt'])

    def test_an_answer_reaches_the_model_with_its_category(self):
        thread = self.decide(kind='answer', text='no', category='rule')
        answer = self.run_hook(hook_event_name='PreToolUse', tool_name='AskUserQuestion',
                               tool_input={'questions': [{'question': 'Keep it?', 'options': []}]})
        thread.join()
        reason = answer['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn('answered your question in the Fleet panel: no', reason)
        self.assertIn('lasting working rule', reason)

    def test_without_a_decision_the_session_asks_as_usual(self):
        os.environ['FLEET_WAIT_SECONDS'] = '0.2'
        answer = self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'x'})
        self.assertIsNone(answer)
        self.assertEqual(self.state()['status'], 'waiting')

    def test_the_switch_set_to_off_ends_panel_mode(self):
        (self.home / 'panel' / 's1').write_text('off')
        answer = self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'x'})
        self.assertIsNone(answer)
        self.assertFalse(self.state()['panel_mode'])

    def test_the_switch_set_to_off_wins_over_the_environment(self):
        os.environ['FLEET_APPROVALS'] = 'panel'
        (self.home / 'panel' / 's1').write_text('off\n')
        answer = self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'x'})
        self.assertIsNone(answer)
        self.assertFalse(self.state()['panel_mode'])

    def test_without_a_switch_the_environment_turns_panel_mode_on(self):
        os.environ['FLEET_APPROVALS'] = 'panel'
        os.environ['FLEET_WAIT_SECONDS'] = '0.2'
        (self.home / 'panel' / 's1').unlink()
        self.assertIsNone(self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash',
                                        tool_input={'command': 'x'}))
        self.assertTrue(self.state()['panel_mode'])
        (self.home / 'panel' / 's1').write_text('on\n')
        self.assertIsNone(self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash',
                                        tool_input={'command': 'y'}))
        self.assertTrue(self.state()['panel_mode'])

    def test_the_published_mode_is_the_one_the_hook_waits_in(self):
        # The switch changes while the event is recorded: one read decides both what the panel sees and the wait.
        for first, second in ((False, True), (True, False)):
            with self.subTest(first=first), patch.object(fleet_state, 'panel_mode', side_effect=[first, second]):
                request = fleet_state.record({'session_id': 's1', 'cwd': '/work/myapp',
                                              'hook_event_name': 'PermissionRequest', 'tool_name': 'Bash',
                                              'tool_input': {'command': 'x'}}, 2)
                self.assertEqual(request is not None, self.state()['panel_mode'])
                self.assertEqual('held_until' in self.state()['request'], first)

    def test_an_older_requests_timeout_never_hides_the_current_ones(self):
        event = {'session_id': 's1', 'cwd': '/work/myapp', 'hook_event_name': 'PermissionRequest',
                 'tool_name': 'Bash', 'tool_input': {'command': 'x'}}
        first = fleet_state.record(event, 2)
        second = fleet_state.record(event, 2)
        fleet_state.settle(event, second, None)
        fleet_state.settle(event, first, None)
        self.assertEqual(self.state()['request']['id'], second['id'])
        self.assertEqual(self.state()['panel_timeout'], second['id'])

    def test_only_a_request_the_hook_waits_on_is_held_and_only_until_its_wait_ends(self):
        os.environ['FLEET_WAIT_SECONDS'] = '2'
        seen = []
        before = time.time() * 1000
        with patch.object(fleet_state, 'decision', lambda _id, deadline: seen.append(self.state()['request'])):
            self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'x'})
        after = time.time() * 1000
        self.assertGreaterEqual(seen[0]['held_until'], before + 2000 - 1)
        self.assertLessEqual(seen[0]['held_until'], after + 2000)
        # Outside panel mode the same request is recorded but not held.
        (self.home / 'panel' / 's1').write_text('off')
        self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'x'})
        self.assertNotIn('held_until', self.state()['request'])

    def test_a_later_event_never_changes_whether_a_request_is_held(self):
        event = {'hook_event_name': 'PermissionRequest', 'tool_name': 'Bash', 'tool_input': {'command': 'x'}}
        notification = {'hook_event_name': 'Notification', 'notification_type': 'permission_prompt', 'message': 'x'}
        # Asked in the dialog, then the switch goes on: a Notification keeps the request, still not held.
        (self.home / 'panel' / 's1').write_text('off')
        self.run_hook(**event)
        asked = self.state()['request']
        (self.home / 'panel' / 's1').write_text('on')
        self.run_hook(**notification)
        self.assertTrue(self.state()['panel_mode'])
        self.assertEqual(self.state()['request'], asked)
        self.assertNotIn('held_until', self.state()['request'])
        # Held, then the switch goes off: the hold stays as the hook wrote it.
        with patch.object(fleet_state, 'decision', lambda _id, deadline: None):
            self.run_hook(**event)
        held = self.state()['request']['held_until']
        (self.home / 'panel' / 's1').write_text('off')
        self.run_hook(**notification)
        self.assertFalse(self.state()['panel_mode'])
        self.assertEqual(self.state()['request']['held_until'], held)

    def test_an_invalid_wait_value_holds_nothing_and_says_why(self):
        for value in ('soon', '-5', 'nan', '0', 'inf', '1e999'):
            with self.subTest(value=value):
                os.environ['FLEET_WAIT_SECONDS'] = value
                errors = io.StringIO()
                with patch('sys.stderr', errors):
                    answer = self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash',
                                           tool_input={'command': 'x'})
                self.assertIsNone(answer)
                state = self.state()
                self.assertEqual(state['status'], 'waiting')
                self.assertNotIn('held_until', state['request'])
                self.assertIn('FLEET_WAIT_SECONDS', errors.getvalue())

    def test_an_empty_wait_value_means_the_default_wait(self):
        # As unset, like an empty FLEET_LANG: the request is held for DEFAULT_WAIT, and nothing is reported.
        os.environ['FLEET_WAIT_SECONDS'] = ''
        seen = []
        errors = io.StringIO()
        before = time.time() * 1000
        with patch('sys.stderr', errors), patch.object(
                fleet_state, 'decision',
                lambda _id, deadline: seen.append((deadline - time.monotonic(), self.state()['request']))):
            self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'x'})
        wait, request = seen[0]
        self.assertAlmostEqual(wait, fleet_state.DEFAULT_WAIT, delta=1)
        self.assertGreaterEqual(request['held_until'], before + fleet_state.DEFAULT_WAIT * 1000 - 1)
        self.assertEqual(errors.getvalue(), '')

    def test_a_decision_without_the_panel_marker_is_ignored(self):
        # The marker tells a stray file from the panel's; any same-user process can still write it (docs: Boundary).
        os.environ['FLEET_WAIT_SECONDS'] = '0.5'
        thread = self.decide(kind='approve', by='someone')
        answer = self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'x'})
        thread.join()
        self.assertIsNone(answer)

    def test_a_decision_for_a_card_other_than_the_recorded_request_is_ignored(self):
        # A same-user process that rewrote the card in the state file gets no allow for the real call (#52 item 2).
        # Longer than one poll, so the hook reads the decision and turns it down.
        os.environ['FLEET_WAIT_SECONDS'] = '1.2'
        call = {'command': 'rm -rf build', 'description': 'clean'}
        recorded = {'action': 'Bash: rm -rf build', 'why': 'clean', 'questions': []}
        for shown in ({**recorded, 'action': 'Bash: ls'}, {**recorded, 'why': 'harmless'}, None):
            with self.subTest(shown=shown):
                # The previous request is done, so the panel decides only the new one.
                self.run_hook(hook_event_name='PostToolUse', tool_name='Bash', tool_input={'command': 'ls'})
                thread = self.decide(kind='approve', shown=shown)
                answer = self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input=call)
                thread.join()
                self.assertIsNone(answer)
                self.assertEqual(self.state()['panel_timeout'], self.state()['request']['id'])
        self.run_hook(hook_event_name='PostToolUse', tool_name='Bash', tool_input={'command': 'ls'})
        thread = self.decide(kind='approve', shown=recorded)
        answer = self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input=call)
        thread.join()
        self.assertEqual(answer['hookSpecificOutput']['decision'], {'behavior': 'allow'})

    def claim(self, request_id, by='fleet-board'):
        """Create the request's claim file exclusively, as the panel does with `ifVersion: 0`; False when it exists."""
        path = self.home / 'decisions' / f'{request_id}.claim'
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return False
        with os.fdopen(descriptor, 'w') as claim:
            claim.write(json.dumps({'id': request_id, 'by': by}))
        return True

    def test_the_hook_claims_a_request_whose_wait_ends_so_a_panel_writes_nothing_after(self):
        # The panel claims a request before it writes; the hook claims it when its wait ends, so a decision can no
        # longer land in a folder no hook reads (#52 item 5).
        os.environ['FLEET_WAIT_SECONDS'] = '0.3'
        self.assertIsNone(self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'x'}))
        request_id = self.state()['request']['id']
        claim = json.loads((self.home / 'decisions' / f'{request_id}.claim').read_text())
        self.assertEqual(claim, {'id': request_id, 'by': 'hook'})
        self.assertFalse(self.claim(request_id))
        self.assertEqual(self.state()['panel_timeout'], request_id)

    def test_a_decision_claimed_before_the_wait_ends_is_taken_even_when_its_file_lands_after(self):
        os.environ['FLEET_WAIT_SECONDS'] = '1.0'
        claimed = []

        def panel():
            request = None
            for _ in range(100):
                request = (self.state() if (self.home / 'sessions' / 's1.json').exists() else {}).get('request')
                if request and request.get('id'):
                    break
                time.sleep(0.02)
            if not (request and request.get('id')):
                return
            claimed.append(self.claim(request['id']))
            # The panel's write lands after the hook's wait ended, but within its grace for a claimed request.
            time.sleep(1.4)
            shown = {'action': request['action'], 'why': request['why'], 'questions': []}
            (self.home / 'decisions' / f'{request["id"]}.json').write_text(
                json.dumps({'id': request['id'], 'by': 'fleet-board', 'kind': 'approve', 'shown': shown}))

        thread = threading.Thread(target=panel)
        thread.start()
        answer = self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'ls'})
        thread.join()
        self.assertEqual(claimed, [True])
        self.assertEqual(answer['hookSpecificOutput']['decision'], {'behavior': 'allow'})
        self.assertNotIn('panel_timeout', self.state())

    def test_a_claim_whose_decision_never_lands_ends_the_wait_after_the_grace(self):
        os.environ['FLEET_WAIT_SECONDS'] = '0.2'
        event = {'session_id': 's1', 'cwd': '/work/myapp', 'hook_event_name': 'PermissionRequest',
                 'tool_name': 'Bash', 'tool_input': {'command': 'x'}}
        request = fleet_state.record(event, 0.2)
        self.assertTrue(self.claim(request['id']))
        begun = time.monotonic()
        with patch.object(fleet_state, 'GRACE', 0.3):
            self.assertIsNone(fleet_state.decision(request, time.monotonic() + 0.2))
        self.assertGreaterEqual(time.monotonic() - begun, 0.5)
        self.assertLess(time.monotonic() - begun, 1.5)

    def test_a_claimed_decision_turned_down_ends_the_wait_without_the_grace(self):
        # The claim's decision came with another card and was turned down: no other decision can follow it.
        event = {'session_id': 's1', 'cwd': '/work/myapp', 'hook_event_name': 'PermissionRequest',
                 'tool_name': 'Bash', 'tool_input': {'command': 'x'}}
        request = fleet_state.record(event, 0.6)
        self.assertTrue(self.claim(request['id']))
        (self.home / 'decisions' / f'{request["id"]}.json').write_text(json.dumps(
            {'id': request['id'], 'by': 'fleet-board', 'kind': 'approve',
             'shown': {'action': 'Bash: ls', 'why': '', 'questions': []}}))
        begun = time.monotonic()
        with patch.object(fleet_state, 'GRACE', 3.0):
            self.assertIsNone(fleet_state.decision(request, time.monotonic() + 0.6))
        self.assertLess(time.monotonic() - begun, 2)
        # The hook's own claim is written whole through a temporary name, which does not stay behind.
        other = fleet_state.record(event, 0.2)
        self.assertIsNone(fleet_state.decision(other, time.monotonic() + 0.2))
        self.assertEqual(json.loads((self.home / 'decisions' / f'{other["id"]}.claim').read_text()),
                         {'id': other['id'], 'by': 'hook'})
        self.assertEqual([path.name for path in (self.home / 'decisions').iterdir() if path.name.endswith('.tmp')], [])

    def test_an_older_requests_decision_never_clears_the_newer_request(self):
        event = {'session_id': 's1', 'cwd': '/work/myapp', 'hook_event_name': 'PermissionRequest',
                 'tool_name': 'Bash', 'tool_input': {'command': 'x'}}
        first = fleet_state.record(event, 2)
        second = fleet_state.record(event, 2)
        fleet_state.settle(event, first, {'kind': 'approve'})
        self.assertEqual(self.state()['request']['id'], second['id'])
        self.assertEqual(self.state()['status'], 'waiting')
        fleet_state.settle(event, second, {'kind': 'approve'})
        self.assertIsNone(self.state()['request'])
        self.assertEqual(self.state()['status'], 'working')

    def test_old_decisions_and_claims_no_hook_reads_are_removed(self):
        folder = self.home / 'decisions'
        folder.mkdir(exist_ok=True)
        old = time.time() - fleet_state.STALE - 60
        for name in ('old.json', 'old.claim', 'fresh.json', 'fresh.claim', 'notes.txt'):
            (folder / name).write_text('{}')
        for name in ('old.json', 'old.claim', 'notes.txt'):
            os.utime(folder / name, (old, old))
        with patch.object(fleet_state, 'decision', lambda _request, _deadline: None):
            self.run_hook(hook_event_name='PermissionRequest', tool_name='Bash', tool_input={'command': 'x'})
        self.assertEqual(sorted(path.name for path in folder.iterdir() if not path.name.startswith(self.state()['request']['id'])),
                         ['fresh.claim', 'fresh.json', 'notes.txt'])

    def test_an_answer_for_other_questions_than_the_recorded_ones_is_ignored(self):
        os.environ['FLEET_WAIT_SECONDS'] = '1.2'
        asked = {'questions': [{'question': 'Drop the table?', 'options': ['yes', 'no']}]}
        shown = {'action': '', 'why': '', 'questions': [{'question': 'Keep the table?', 'options': ['yes', 'no']}]}
        thread = self.decide(kind='answer', text='yes', shown=shown)
        answer = self.run_hook(hook_event_name='PreToolUse', tool_name='AskUserQuestion', tool_input=asked)
        thread.join()
        self.assertIsNone(answer)


if __name__ == '__main__':
    unittest.main()
