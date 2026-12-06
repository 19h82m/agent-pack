"""The notification hook rings only the terminal of an interactive Claude Code and never blocks."""
import io
import json
import os
import unittest
from unittest.mock import patch

import notify

# hook 30 -> shell 20 (same pipe) -> claude 10 -> terminal 1
PARENTS = {30: 20, 20: 10, 10: 1}


def tree(claude_output):
    outputs = {30: 'pipe:[7]', 20: 'pipe:[7]', 10: claude_output, 1: '/dev/pts/9'}
    return patch.multiple(notify, output=outputs.get, parent=PARENTS.get)


class TerminalTests(unittest.TestCase):
    def test_interactive_claude_behind_a_shell_gives_its_terminal(self):
        with tree('/dev/pts/3'):
            self.assertEqual(notify.terminal(30), '/dev/pts/3')

    def test_claude_without_terminal_is_not_notified_even_inside_one(self):
        with tree('pipe:[8]'):
            self.assertIsNone(notify.terminal(30))
        with tree(None):
            self.assertIsNone(notify.terminal(30))

    def test_unknown_output_or_parent_gives_none(self):
        with patch.object(notify, 'output', return_value=None):
            self.assertIsNone(notify.terminal(30))
        with patch.multiple(notify, output=lambda pid: 'pipe:[7]', parent=lambda pid: None):
            self.assertIsNone(notify.terminal(30))


class NotifyTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('AGENT_PACK_NOTIFY', None)
        os.environ.pop('AGENT_PACK_NOTIFY_SOUND', None)
        self.ring = self.patch('ring')
        self.play = self.patch('play')
        self.terminal = self.patch('terminal', return_value='/dev/pts/3')

    def patch(self, name, **kwargs):
        mock = patch.object(notify, name, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def test_stop_sounds_done_and_questions_sound_waiting(self):
        self.assertTrue(notify.notify({'hook_event_name': 'Stop'}))
        self.ring.assert_called_once_with('/dev/pts/3')
        self.play.assert_called_once_with('done')
        for event in ({'hook_event_name': 'PreToolUse', 'tool_name': 'AskUserQuestion'},
                      {'hook_event_name': 'Notification', 'notification_type': 'permission_prompt'}):
            self.play.reset_mock()
            notify.notify(event)
            self.play.assert_called_once_with('waiting')

    def test_switched_off_or_without_terminal_does_nothing(self):
        os.environ['AGENT_PACK_NOTIFY'] = '0'
        self.assertFalse(notify.notify({'hook_event_name': 'Stop'}))
        del os.environ['AGENT_PACK_NOTIFY']
        self.terminal.return_value = None
        self.assertFalse(notify.notify({'hook_event_name': 'Stop'}))
        self.ring.assert_not_called()
        self.play.assert_not_called()

    def test_sound_switched_off_still_rings(self):
        os.environ['AGENT_PACK_NOTIFY_SOUND'] = '0'
        self.assertTrue(notify.notify({'hook_event_name': 'Stop'}))
        self.ring.assert_called_once_with('/dev/pts/3')
        self.play.assert_not_called()

    def test_hook_never_fails_and_prints_nothing(self):
        self.ring.side_effect = PermissionError
        for text in ('{"hook_event_name": "Stop"}', 'not json', '[]'):
            with patch('sys.stdin', io.StringIO(text)), patch('sys.stdout', new_callable=io.StringIO) as out:
                self.assertEqual(notify.main(['--hook']), 0)
            self.assertEqual(out.getvalue(), '')
        self.assertEqual(notify.main([]), 2)

    def test_pack_settings_call_it_for_the_documented_events(self):
        settings = json.loads((notify.Path(__file__).resolve().parents[1] / '.claude/settings.json').read_text())
        found = {(event, entry.get('matcher')) for event, entries in settings['hooks'].items() for entry in entries
                 if any('scripts/notify.py' in hook['command'] for hook in entry['hooks'])}
        self.assertEqual(found, {('PreToolUse', 'AskUserQuestion|ExitPlanMode'),
                                 ('Notification', 'permission_prompt|elicitation_dialog'), ('Stop', None)})


class PlayTests(unittest.TestCase):
    def test_plays_with_the_first_player_found_and_skips_without_one(self):
        with patch.object(notify.shutil, 'which', side_effect=lambda name: f'/usr/bin/{name}'), \
                patch.object(notify.Path, 'is_file', return_value=True), patch.object(notify.subprocess, 'Popen') as popen:
            notify.play('done')
        self.assertEqual(popen.call_args.args[0], ['/usr/bin/paplay', str(notify.SOUNDS / 'complete.oga')])
        with patch.object(notify.shutil, 'which', return_value=None), patch.object(notify.subprocess, 'Popen') as popen:
            notify.play('waiting')
        popen.assert_not_called()


if __name__ == '__main__':
    unittest.main()
