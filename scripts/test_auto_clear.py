"""auto_clear: the Stop hook and the detached sender; tmux, the process list and the clock are stubbed."""
import json
import subprocess
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import auto_clear as ac


def ruled(text=''):
    return f'─────\n❯\u00a0{text}\n─────\n  ⏵⏵ auto mode on\n'


EMPTY = ruled()
TYPED = ruled('ls')
RULED = '─────\n❯\n─────\n  ? for shortcuts\n'  # tmux trimmed a plain trailing space
BUSY = '✻ Working… (12s · esc to interrupt)\n' + ruled()
IN_TMUX = {'TMUX': '/tmp/tmux-1/default,1,0', 'TMUX_PANE': '%3'}


TOOL_RESULT = [{'type': 'tool_result', 'tool_use_id': 'a', 'content': 'armed'}]


def entry(at, content='next', **fields):
    """One transcript line of a user message at the given time."""
    stamp = datetime.fromtimestamp(at, UTC).isoformat().replace('+00:00', 'Z')
    return json.dumps({'type': 'user', 'timestamp': stamp, 'message': {'content': content}, **fields}) + '\n'


class FakeTmux:
    """Answers tmux calls from a table, shows what is typed in the prompt and records the keys."""

    def __init__(self, screen=None, pane_pid='100', command='claude', fail=False, mangle=''):
        self.fixed, self.pane_pid, self.command, self.fail, self.mangle = screen, pane_pid, command, fail, mangle
        self.line = ''
        self.keys = []
        self.messages = []

    @property
    def screen(self):
        return ruled(self.line) if self.fixed is None else self.fixed

    def __call__(self, *args):
        if self.fail:
            raise ValueError('tmux send-keys failed: no server')
        if args[0] == 'send-keys':
            self.keys.append(args[-1])
            if '-l' in args:
                self.line += args[-1] + self.mangle
            else:
                self.line = ''  # Enter submits and C-u clears
            return ''
        if args[0] == 'display-message' and '-p' not in args:
            self.messages.append(args[-1])
            return ''
        if args[0] == 'display-message':
            return {'#{pane_pid}': self.pane_pid, '#{pane_current_command}': self.command}[args[-1]]
        if args[0] == 'capture-pane':
            return self.screen
        raise AssertionError(args)

    def typed(self):
        return [key for key in self.keys if key not in ('Enter', 'C-u')]


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class ScreenTests(unittest.TestCase):
    def test_empty_prompt_is_accepted(self):
        for screen in (EMPTY, RULED):
            self.assertIsNone(ac.screen_refusal(screen))

    def test_typed_text_busy_turn_and_unknown_screen_are_refused(self):
        self.assertEqual(ac.screen_refusal(TYPED), 'the prompt line is not empty')
        self.assertEqual(ac.screen_refusal(BUSY), 'the turn is still running')
        self.assertEqual(ac.screen_refusal('$ ls\nfile\n'), 'the prompt line was not found')

    def test_pipes_borders_and_blanks_are_the_users_input(self):
        for line in ('❯ |', '❯ │', '❯   ', '❯ \u00a0 ', '❯ │ │', '❯ x |'):
            with self.subTest(line=line):
                self.assertEqual(ac.screen_refusal(f'─────\n{line}\n─────\n'), 'the prompt line is not empty')
        for boxed in ('╭──────╮\n│ >    │\n╰──────╯\n', '│ > │\n', '│ > ls │\n'):
            with self.subTest(boxed=boxed):
                self.assertEqual(ac.screen_refusal(boxed), 'the prompt line was not found')

    def test_an_earlier_empty_ruled_prompt_does_not_hide_the_boxed_one_with_text(self):
        old = '─────\n❯\u00a0\n  history line\n'
        boxed = '─────\n❯\u00a0ls\n─────\n  ? for shortcuts\n'
        self.assertEqual(ac.prompt_text(old + boxed), 'ls')
        self.assertEqual(ac.screen_refusal(old + boxed), 'the prompt line is not empty')

    def test_several_boxed_prompts_are_refused_as_not_found(self):
        screen = '─────\n❯\u00a0\n─────\n─────\n❯\u00a0ls\n─────\n'
        self.assertIsNone(ac.prompt_text(screen))
        self.assertEqual(ac.screen_refusal(screen), 'the prompt line was not found')

    def test_an_earlier_boxed_empty_prompt_does_not_hide_a_multiline_input(self):
        old = '─────\n❯\u00a0\n─────\n'
        multiline = '─────\n❯\u00a0first line\n  second line\n─────\n  ? for shortcuts\n'
        self.assertIsNone(ac.prompt_text(old + multiline))
        self.assertEqual(ac.screen_refusal(old + multiline), 'the prompt line was not found')

    def test_a_multiline_input_alone_or_under_a_slash_menu_is_read(self):
        multiline = '─────\n❯\u00a0first line\n  second line\n─────\n  ? for shortcuts\n'
        self.assertEqual(ac.prompt_text(multiline), 'first line')
        menu = '─────\n❯ /cl\n  more\n─────\n  ❯ /clear  Clear conversation\n'
        self.assertEqual(ac.prompt_text(menu), '/cl')

    def test_an_earlier_boxed_input_followed_by_the_current_empty_boxed_prompt_is_refused(self):
        screen = '─────\n❯\u00a0ls\n─────\n─────\n❯\u00a0\n─────\n'
        self.assertIsNone(ac.prompt_text(screen))

    def test_a_slash_menu_below_the_prompt_does_not_hide_the_typed_text(self):
        screen = '─────\n❯ /clear\n─────\n  ❯ /clear  Clear conversation\n    /compact  Compact\n'
        self.assertEqual(ac.prompt_text(screen), '/clear')


class GuardTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.marker = self.dir / 'state.json'
        self.write()

    def write(self, **changes):
        data = {'session': 'old', 'armed_at': 1000.0, 'cleared': False, **changes}
        self.marker.write_text(json.dumps(data))

    def test_environment_guards(self):
        self.assertIsNone(ac.environment_refusal(IN_TMUX))
        self.assertEqual(ac.environment_refusal({}), 'not inside tmux')
        self.assertEqual(ac.environment_refusal({'TMUX': 'x'}), 'not inside tmux')
        self.assertEqual(ac.environment_refusal({**IN_TMUX, 'AGENT_PACK_AUTO_CLEAR': '0'}), 'AGENT_PACK_AUTO_CLEAR=0')
        self.assertIsNone(ac.environment_refusal({**IN_TMUX, 'AGENT_PACK_AUTO_CLEAR': '1'}))

    def test_marker_guards(self):
        self.assertIsNone(ac.marker_refusal(self.marker, 'old', 1000.0 + ac.TTL))
        self.assertIn('older than 30 minutes', ac.marker_refusal(self.marker, 'old', 1000.0 + ac.TTL + 1))
        self.assertIn('another conversation', ac.marker_refusal(self.marker, 'other', 1001.0))
        self.write(cleared=True)
        self.assertIn('already used', ac.marker_refusal(self.marker, 'old', 1001.0))
        self.marker.unlink()
        self.assertEqual(ac.marker_refusal(self.marker, 'old', 1001.0), 'no armed handoff marker')

    def test_pane_guards(self):
        with patch.object(ac, 'parent_map', return_value={7: 100, 100: 1}), \
                patch.object(ac, 'command_name', return_value='claude'), \
                patch.object(ac, 'process_groups', return_value=('7', '7')):
            for fake, expected in ((FakeTmux(), None),
                                   (FakeTmux(command='bash'), 'not Claude Code'),
                                   (FakeTmux(pane_pid='55'), 'does not run in the pane'),
                                   (FakeTmux(screen=TYPED), 'not empty'),
                                   (FakeTmux(fail=True), 'tmux is not usable')):
                with self.subTest(expected=expected), patch.object(ac, 'tmux', fake):
                    reason = ac.pane_refusal('%3', 7)
                    if expected is None:
                        self.assertIsNone(reason)
                    else:
                        self.assertIn(expected, reason)
            with patch.object(ac, 'tmux', FakeTmux(screen=TYPED)):
                self.assertIsNone(ac.pane_refusal('%3', 7, screen=False))
            for groups in (('7', '9'), ('', '')):  # stopped or in the background: another group owns the terminal
                with self.subTest(groups=groups), patch.object(ac, 'tmux', FakeTmux()), \
                        patch.object(ac, 'process_groups', return_value=groups):
                    self.assertIn('not the foreground process group', ac.pane_refusal('%3', 7))
        with patch.object(ac, 'parent_map', return_value=None), patch.object(ac, 'tmux', FakeTmux()):
            self.assertIn('unavailable', ac.pane_refusal('%3', 7))


class HookTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name).resolve()
        self.marker = self.dir / 'state.json'
        self.marker.write_text(json.dumps({'session': 'old', 'armed_at': 1000.0, 'cleared': False}))
        self.transcript = self.dir / 'old.jsonl'
        self.transcript.write_text(entry(900) + entry(1001, TOOL_RESULT))
        self.started = []
        self.mode = True
        self.busy = None
        self.pane = None
        for mocked in (patch.object(ac, 'repository', return_value=(self.dir, self.dir)),
                       patch.object(ac, 'auto_clear', side_effect=lambda root: self.mode),
                       patch.object(ac, 'location', return_value=(self.dir, self.marker, 7)),
                       patch.object(ac, 'active_work', side_effect=lambda pid, session, own_pid=None: self.busy),
                       patch.object(ac, 'pane_refusal', side_effect=lambda pane, pid, screen=True: self.pane)):
            mocked.start()
            self.addCleanup(mocked.stop)

    def run_hook(self, event=None, env=IN_TMUX, now=1500.0):
        event = {'hook_event_name': 'Stop', 'session_id': 'old', 'cwd': str(self.dir),
                 'transcript_path': str(self.transcript)} if event is None else event
        return ac.hook(event, env, now, lambda *args: self.started.append(args))

    def test_all_guards_pass_starts_one_sender(self):
        output = self.run_hook()
        self.assertIn('clearing this conversation in tmux pane %3', output['systemMessage'])
        self.assertEqual(len(self.started), 1)
        self.assertEqual(self.started[0][:4], ('%3', 7, self.marker, 'old'))
        self.assertTrue(self.started[0][4].exists())
        self.assertEqual(self.run_hook(), {})  # the next Stop hook sees the sender lock
        self.assertEqual(len(self.started), 1)

    def test_a_project_without_auto_clear_keeps_its_behaviour(self):
        self.mode = False
        self.assertEqual(self.run_hook(), {})
        self.assertEqual(self.started, [])

    def test_no_marker_and_foreign_events_say_nothing(self):
        self.marker.unlink()
        self.assertEqual(self.run_hook(), {})
        self.assertEqual(self.run_hook({'hook_event_name': 'SessionEnd', 'session_id': 'old', 'cwd': str(self.dir)}), {})
        self.assertEqual(self.run_hook('x'), {})
        self.assertEqual(self.started, [])

    def refused(self, why, **kwargs):
        output = self.run_hook(**kwargs)
        self.assertIn(why, output['systemMessage'])
        self.assertIn('run /clear, then send Continue', output['systemMessage'])
        self.assertEqual(self.started, [])

    def test_each_guard_refuses_with_one_line(self):
        self.refused('not inside tmux', env={})
        self.refused('AGENT_PACK_AUTO_CLEAR=0', env={**IN_TMUX, 'AGENT_PACK_AUTO_CLEAR': '0'})
        self.refused('older than 30 minutes', now=1000.0 + ac.TTL + 1)
        self.busy = 'a background task runs'
        self.refused('work in flight: a background task runs')
        self.busy = None
        self.pane = 'the pane runs vim, not Claude Code, in the foreground'
        self.refused('the pane runs vim')

    def test_a_prompt_after_the_arming_refuses_until_the_handoff_is_armed_again(self):
        with self.transcript.open('a') as file:
            file.write(entry(1400))
        message = self.run_hook()['systemMessage']
        self.assertIn('the conversation went on after the handoff was armed', message)
        self.assertNotIn('run /clear', message)  # that would drop the message
        self.assertEqual(self.started, [])
        self.marker.write_text(json.dumps({'session': 'old', 'armed_at': 1450.0, 'cleared': False}))
        self.assertIn('clearing this conversation', self.run_hook()['systemMessage'])

    def test_the_notification_of_a_finished_task_and_client_texts_do_not_refuse(self):
        with self.transcript.open('a') as file:
            file.write(entry(1400, '<task-notification>', origin={'kind': 'task-notification'}))
            file.write(entry(1401, 'a skill text', isMeta=True) + '{"type": "user", "times')
        self.assertIn('clearing this conversation', self.run_hook()['systemMessage'])

    def test_another_guard_does_not_hide_a_later_message(self):
        with self.transcript.open('a') as file:
            file.write(entry(1400))
        for why, kwargs in (('older than 30 minutes', {'now': 1000.0 + ac.TTL + 1}), ('not inside tmux', {'env': {}})):
            message = self.run_hook(**kwargs)['systemMessage']
            self.assertIn(why, message)
            self.assertIn('the conversation went on', message)
            self.assertNotIn('run /clear', message)

    def test_text_beside_a_tool_result_counts_as_a_message(self):
        with self.transcript.open('a') as file:
            file.write(entry(1400, [*TOOL_RESULT, {'type': 'text', 'text': 'one more thing'}]))
        self.assertIn('the conversation went on', self.run_hook()['systemMessage'])

    def test_an_unreadable_transcript_refuses(self):
        self.transcript.unlink()
        self.refused('the transcript cannot be read')

    def test_other_conversation_marker_is_refused(self):
        self.refused('another conversation', event={'hook_event_name': 'Stop', 'session_id': 'x', 'cwd': str(self.dir)})

    def test_spawn_detaches_the_sender(self):
        with patch.object(ac.subprocess, 'Popen') as popen:
            ac.spawn('%3', 7, self.marker, 'old', self.dir / 'lock', self.transcript)
        command, options = popen.call_args.args[0], popen.call_args.kwargs
        self.assertIn('--send', command)
        self.assertTrue(options['start_new_session'])
        self.assertEqual(options['stdin'], subprocess.DEVNULL)

    def test_a_stale_sender_lock_is_replaced(self):
        lock = self.marker.with_name('state.json.sending')
        lock.write_text('')
        self.assertIsNone(ac.acquire(self.marker, lock.stat().st_mtime + 1))
        self.assertEqual(ac.acquire(self.marker, lock.stat().st_mtime + ac.LOCK_STALE + 1), lock)


class SendTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.marker = self.dir / 'state.json'
        self.marker.write_text(json.dumps({'session': 'old', 'armed_at': 1000.0, 'cleared': False}))
        self.transcript = self.dir / 'old.jsonl'
        self.transcript.write_text(entry(900))
        self.clock = Clock()
        self.fake = FakeTmux()
        for mocked in (patch.object(ac, 'tmux', self.fake),
                       patch.object(ac, 'pane_refusal', side_effect=self.pane_refusal),
                       patch.object(ac, 'active_work', side_effect=self.scan)):
            mocked.start()
            self.addCleanup(mocked.stop)
        self.screen_refusal = None
        self.busy = None
        self.scans = []
        self.ack = True  # the SessionStart clear hook writes the ack after it loaded the handoff
        self.claim_after = 3  # polls after Enter of /clear before the SessionStart hook claims the marker
        self.polls = 0

    def pane_refusal(self, pane, pid, screen=True):
        return self.screen_refusal

    def scan(self, pid, session, own_pid=None):
        self.scans.append((pid, session, own_pid))
        return self.busy

    def sleep(self, seconds):
        self.clock.sleep(seconds)
        if self.fake.keys[-2:] == ['/clear', 'Enter']:
            self.polls += 1
            if self.polls >= self.claim_after:
                self.marker.unlink(missing_ok=True)
                if self.ack:
                    ac.loaded_path(self.marker).write_text('loaded')

    def run_send(self):
        return ac.send('%3', 7, self.marker, 'old', self.transcript, self.sleep, self.clock, lambda: 1500.0)

    def follow_up(self):
        with self.transcript.open('a') as file:
            file.write(entry(1501))

    def test_a_follow_up_prompt_while_the_sender_waits_is_not_wiped(self):
        self.screen_refusal = 'the turn is still running'

        def sleep(seconds):
            self.sleep(seconds)
            if self.clock.now > 5 and self.screen_refusal:
                self.follow_up()
                self.screen_refusal = None  # its turn has ended, the prompt is empty again
        self.assertEqual(ac.send('%3', 7, self.marker, 'old', self.transcript, sleep, self.clock, lambda: 1500.0), 1)
        self.assertEqual(self.fake.keys, [])
        self.assertIn('the conversation went on', self.fake.messages[0])
        self.assertNotIn('run /clear', self.fake.messages[0])

    def test_a_follow_up_prompt_right_before_enter_stops_the_clear(self):
        real = self.fake.__call__

        def typed(*args):
            if args[0] == 'send-keys' and '-l' in args:
                self.follow_up()
            return real(*args)
        with patch.object(ac, 'tmux', typed):
            self.assertEqual(self.run_send(), 1)
        self.assertEqual(self.fake.keys, ['/clear'])
        self.assertNotIn('run /clear', self.fake.messages[0])

    def test_a_failure_after_the_clear_does_not_advise_another_clear(self):
        real = self.fake.__call__

        def broken(*args):
            if args[0] == 'send-keys' and args[-1] == ac.CONTINUE:
                raise ValueError('tmux send-keys failed: no server')
            return real(*args)
        with patch.object(ac, 'tmux', broken):
            self.assertEqual(self.run_send(), 1)
        self.assertIn('send Continue yourself', self.fake.messages[0])
        self.assertNotIn('run /clear', self.fake.messages[0])

    def test_a_message_is_shown_literally(self):
        ac.tell('%3', 'the prompt shows #(touch x) #{pane_pid} at 50% %H')
        self.assertEqual(self.fake.messages, ['the prompt shows ##(touch x) ##{pane_pid} at 50%% %%H'])

    def test_types_clear_waits_for_the_claim_and_types_continue(self):
        self.assertEqual(self.run_send(), 0)
        self.assertEqual(self.fake.typed(), ['/clear', 'Continue'])
        self.assertEqual(self.fake.keys, ['/clear', 'Enter', 'Continue', 'Enter'])
        self.assertEqual(self.fake.messages, [])

    def test_a_prompt_that_never_empties_ends_at_the_deadline_without_typing(self):
        self.screen_refusal = 'the prompt line is not empty'
        self.assertEqual(self.run_send(), 1)
        self.assertEqual(self.fake.keys, [])
        self.assertLess(self.clock.now, ac.START_DELAY + ac.IDLE_WAIT + 1)
        self.assertIn('the prompt line is not empty', self.fake.messages[0])
        self.assertIn('run /clear, then send Continue yourself', self.fake.messages[0])

    def test_a_stale_marker_is_not_used_by_the_sender(self):
        self.marker.write_text(json.dumps({'session': 'old', 'armed_at': -1000.0, 'cleared': False}))
        self.assertEqual(self.run_send(), 1)
        self.assertEqual(self.fake.keys, [])
        self.assertIn('older than 30 minutes', self.fake.messages[0])

    def test_a_vanished_marker_without_the_ack_is_a_failure_not_a_claim(self):
        self.ack = False  # SessionEnd or SessionStart dropped the marker on a refusal
        self.assertEqual(self.run_send(), 1)
        self.assertEqual(self.fake.typed(), ['/clear'])
        self.assertLess(self.clock.now, ac.START_DELAY + ac.CLAIM_WAIT)
        self.assertIn('the marker vanished', self.fake.messages[0])
        self.assertIn('send Continue yourself', self.fake.messages[0])

    def test_a_marker_that_stays_and_no_ack_end_at_the_deadline_without_continue(self):
        self.claim_after = 10 ** 9
        self.assertEqual(self.run_send(), 1)
        self.assertEqual(self.fake.typed(), ['/clear'])
        self.assertLess(self.clock.now, ac.START_DELAY + ac.CLAIM_WAIT + 2)
        self.assertIn('no ack in 60 s', self.fake.messages[0])

    def test_an_old_ack_does_not_count(self):
        ac.loaded_path(self.marker).write_text('loaded')  # left over from an earlier transition
        self.claim_after = 10 ** 9
        self.assertEqual(self.run_send(), 1)
        self.assertEqual(self.fake.typed(), ['/clear'])

    def test_work_in_flight_or_unknown_aborts_before_clear(self):
        self.busy = 'Claude Code background shell abc'
        self.assertEqual(self.run_send(), 1)
        self.assertEqual(self.fake.keys, [])
        self.assertIn('work in flight or unknown: Claude Code background shell abc', self.fake.messages[0])

    def test_text_that_does_not_reach_the_prompt_is_left_alone_not_erased(self):
        self.fake.mangle = '!'  # something else was typed in between
        self.assertEqual(self.run_send(), 1)
        self.assertEqual(self.fake.keys, ['/clear'])  # no Enter, never C-u
        self.assertIn("the prompt shows '/clear!' instead of '/clear'", self.fake.messages[0])
        self.assertIn('the typed text was left in the prompt', self.fake.messages[0])

    def test_continue_that_does_not_reach_the_prompt_is_left_alone_not_erased(self):
        def mangle_continue(sleep_seconds):
            self.sleep(sleep_seconds)
            if self.fake.keys[-2:] == ['/clear', 'Enter']:
                self.fake.mangle = '?'
        self.assertEqual(ac.send('%3', 7, self.marker, 'old', self.transcript, mangle_continue, self.clock, lambda: 1500.0), 1)
        self.assertEqual(self.fake.keys, ['/clear', 'Enter', 'Continue'])
        self.assertNotIn('C-u', self.fake.keys)

    def test_a_guard_refusal_right_before_enter_sends_no_enter(self):
        for phase, keys in (('/clear', ['/clear']), (ac.CONTINUE, ['/clear', 'Enter', 'Continue'])):
            with self.subTest(phase=phase):
                self.fake.keys.clear()
                self.fake.messages.clear()
                self.fake.line = ''
                self.polls = 0
                self.marker.write_text(json.dumps({'session': 'old', 'armed_at': 1000.0, 'cleared': False}))
                self.guards = 0
                ac.loaded_path(self.marker).unlink(missing_ok=True)

                def pane_refusal(pane, pid, screen=True, phase=phase):
                    if screen:
                        return None
                    self.guards += 1
                    return 'Claude Code is not the foreground process group of its terminal' \
                        if self.guards == (1 if phase == '/clear' else 2) else None
                with patch.object(ac, 'pane_refusal', side_effect=pane_refusal):
                    self.assertEqual(self.run_send(), 1)
                self.assertEqual(self.fake.keys, keys)
                self.assertIn('not the foreground process group', self.fake.messages[0])
                self.assertIn('the typed text was left in the prompt', self.fake.messages[0])

    def test_input_appended_while_the_guard_runs_is_not_submitted(self):
        def late_key(pane, pid, screen=True):
            if not screen:
                self.fake.line += 'x'  # the user types while the slow guard runs
            return None
        with patch.object(ac, 'pane_refusal', side_effect=late_key):
            self.assertEqual(self.run_send(), 1)
        self.assertEqual(self.fake.keys, ['/clear'])  # no Enter, never C-u
        self.assertIn("the prompt shows '/clearx' instead of '/clear'", self.fake.messages[0])

    def test_the_guard_runs_before_the_look_and_a_look_is_the_last_call_before_enter(self):
        calls = []

        def record(*args):
            calls.append('guard' if args == ('guard',) else args[-1] if args[0] == 'send-keys' else args[0])
            return self.fake(*args) if args != ("guard",) else ""

        def guard(pane, pid, screen=True):
            if not screen:
                record('guard')
            return None
        with patch.object(ac, 'tmux', record), patch.object(ac, 'pane_refusal', side_effect=guard):
            ac.type_line('%3', '/clear', self.sleep, lambda: ac.pane_refusal('%3', 7, screen=False))
        self.assertEqual(calls, ['/clear', 'guard', 'capture-pane', 'Enter'])

    def test_a_marker_that_would_expire_before_enter_is_refused_with_nothing_typed(self):
        wall = lambda: 1000.0 + ac.TTL - ac.TTL_MARGIN / 2  # fresh now, older than TTL a minute later
        self.assertEqual(ac.send('%3', 7, self.marker, 'old', self.transcript, self.sleep, self.clock, wall), 1)
        self.assertEqual(self.fake.keys, [])
        self.assertIn('older than 30 minutes', self.fake.messages[0])
        self.assertIn('run /clear, then send Continue yourself', self.fake.messages[0])

    def test_the_work_scan_counts_the_sender_as_claude_code(self):
        self.assertEqual(self.run_send(), 0)
        self.assertEqual(self.scans, [(7, 'old', 7)])

    def test_a_tmux_failure_while_typing_is_reported(self):
        def broken(*args):
            if args[0] == 'send-keys':
                raise ValueError('tmux send-keys failed: no server')
            return ''
        with patch.object(ac, 'tmux', broken):
            self.assertEqual(self.run_send(), 1)


if __name__ == '__main__':
    unittest.main()
