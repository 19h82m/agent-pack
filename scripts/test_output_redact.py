"""The output redaction hooks mask secrets in Bash output in the tool's own shape (redact.py's vectors and the exact
values of .env files), stay silent when nothing matches, and ask before an edit writes the placeholder into a file."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import output_redact as hook
import sync_agents as sa

SCRIPT = Path(hook.__file__).resolve()
VECTORS = json.loads((SCRIPT.parent / 'test_redact_vectors.json').read_text(encoding='utf-8'))


def bash(stdout, stderr='', **extra):
    return {'hook_event_name': 'PostToolUse', 'tool_name': 'Bash', 'tool_input': {'command': 'x'},
            'tool_response': {'stdout': stdout, 'stderr': stderr, 'interrupted': False, 'isImage': False, **extra}}


class RedactTestCase(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('AGENT_PACK_REDACT_OUTPUT', None)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def run_hook(self, event):
        stdin = event if isinstance(event, str) else json.dumps(event)
        with patch('sys.stdin', io.StringIO(stdin)), patch('sys.stdout', new_callable=io.StringIO) as out, \
                patch('sys.stderr', new_callable=io.StringIO) as err, patch.object(hook, 'ROOT', self.root):
            self.assertEqual(hook.main(['--hook']), 0)
        return json.loads(out.getvalue()), err.getvalue()


class BashOutputTests(RedactTestCase):
    def test_the_redact_vectors_are_masked_through_the_hook(self):
        for vector in VECTORS:
            result, _ = self.run_hook(bash('before\n' + vector['input'] + '\nafter', stderr=vector['input']))
            if 'must_not_contain' in vector:
                updated = result['hookSpecificOutput']['updatedToolOutput']
                for key in ('stdout', 'stderr'):
                    self.assertNotIn(vector['must_not_contain'], updated[key], vector['name'])
                    self.assertIn('[REDACTED', updated[key], vector['name'])
                self.assertTrue(updated['stdout'].startswith('before\n') and updated['stdout'].endswith('\nafter'))
            if 'must_contain' in vector:
                self.assertEqual(result, {}, vector['name'])   # nothing to mask: Claude reads the original

    def test_the_output_shape_is_kept(self):
        event = bash('token ghp_0123456789abcdefghij0123456789ab', interrupted=True, returnCodeInterpretation='x')
        event['tool_response']['interrupted'] = True
        result, _ = self.run_hook(event)
        output = result['hookSpecificOutput']
        self.assertEqual(output['hookEventName'], 'PostToolUse')
        self.assertEqual(output['updatedToolOutput'], {'stdout': 'token [REDACTED]', 'stderr': '', 'interrupted': True,
                                                       'isImage': False, 'returnCodeInterpretation': 'x'})
        self.assertIn('masked 1 secret-like value(s)', output['additionalContext'])
        self.assertIn('command ran with the real values', output['additionalContext'])

    def test_nothing_to_mask_gives_no_output(self):
        for event in (bash('On branch main\nnothing to commit'), bash('already [REDACTED] in a file'),
                      bash('sk-abcdefghij0123456789abcdef', isImage=True),
                      {**bash('sk-abcdefghij0123456789abcdef'), 'tool_name': 'Read'},
                      {**bash('x'), 'tool_response': 'sk-abcdefghij0123456789abcdef'}):
            self.assertEqual(self.run_hook(event), ({}, ''))

    def test_exact_values_of_env_files_are_masked(self):
        (self.root / '.env').write_text('# local\nexport DB_PASSWORD="hunter22x"\nAPP_ENV=development\nPORT=3000\n'
                                        "SESSION_SIGNING=Zq81mVw0pL4kR7tY # rotated\nSHORT_TOKEN=abc\n")
        (self.root / '.env.local').write_text("STRIPE_KEY='rk_live_51Habc0123'\n")
        (self.root / '.env.example').write_text('EXAMPLE_SECRET=example-secret-value\n')
        self.assertEqual(hook.env_values(self.root), ['rk_live_51Habc0123', 'Zq81mVw0pL4kR7tY', 'hunter22x'])
        result, _ = self.run_hook(bash('pass hunter22x sign Zq81mVw0pL4kR7tY key rk_live_51Habc0123 env development '
                                       'port 3000 abc example-secret-value'))
        self.assertEqual(result['hookSpecificOutput']['updatedToolOutput']['stdout'],
                         'pass [REDACTED] sign [REDACTED] key [REDACTED] env development port 3000 abc '
                         'example-secret-value')

    def test_the_opt_out_turns_the_hooks_off(self):
        os.environ['AGENT_PACK_REDACT_OUTPUT'] = '0'
        self.assertEqual(self.run_hook(bash('DB_PASSWORD=topsecretvalue123')), ({}, ''))
        self.assertEqual(self.run_hook({'hook_event_name': 'PreToolUse', 'tool_name': 'Write',
                                        'tool_input': {'file_path': '/x', 'content': '[REDACTED]'}}), ({}, ''))

    def test_malformed_input_prints_nothing_to_do(self):
        for stdin in ('', 'not json', '[]', 'null', '{"hook_event_name": "PostToolUse", "tool_name": "Bash"}',
                      '{"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_response": {"stdout": 5}}'):
            result, _ = self.run_hook(stdin)
            self.assertEqual(result, {}, stdin)

    def test_an_error_of_its_own_lets_the_output_through(self):
        with patch.object(hook, 'redact', side_effect=RuntimeError('boom')):
            result, err = self.run_hook(bash('DB_PASSWORD=topsecretvalue123'))
        self.assertEqual(result, {})
        self.assertIn('output_redact: RuntimeError: boom; the output is not masked', err)

    def test_the_script_runs_as_a_hook(self):
        run = subprocess.run([sys.executable, '-B', str(SCRIPT), '--hook'], capture_output=True, text=True,
                             input=json.dumps(bash('Authorization: Bearer abcdefghij0123456789TOKEN')))
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)['hookSpecificOutput']['updatedToolOutput']['stdout'],
                         'Authorization: Bearer [REDACTED]')


class PlaceholderTests(RedactTestCase):
    def edit(self, tool, **given):
        return self.run_hook({'hook_event_name': 'PreToolUse', 'tool_name': tool, 'tool_input': given})[0]

    def assert_asks(self, result):
        output = result['hookSpecificOutput']
        self.assertEqual((output['hookEventName'], output['permissionDecision']), ('PreToolUse', 'ask'))
        self.assertIn('[REDACTED]', output['permissionDecisionReason'])

    def test_an_edit_that_adds_the_placeholder_asks(self):
        self.assert_asks(self.edit('Edit', file_path='/p/.env', old_string='TOKEN=', new_string='TOKEN=[REDACTED]'))
        self.assert_asks(self.edit('Write', file_path=str(self.root / 'new.env'), content='KEY=[REDACTED]\n'))

    def test_an_edit_that_keeps_the_placeholders_it_had_passes(self):
        self.assertEqual(self.edit('Edit', file_path='/p/r.py', old_string='"[REDACTED]" x', new_string='"[REDACTED]" y'),
                         {})
        self.assertEqual(self.edit('Edit', file_path='/p/r.py', old_string='a', new_string='b'), {})
        path = self.root / 'redact.py'
        path.write_text('MARK = "[REDACTED]"\n')
        self.assertEqual(self.edit('Write', file_path=str(path), content='MARK = "[REDACTED]"  # mark\n'), {})
        self.assert_asks(self.edit('Write', file_path=str(path), content='"[REDACTED]" "[REDACTED PRIVATE KEY]"\n'))

    def test_other_tools_and_shapes_pass(self):
        self.assertEqual(self.edit('Read', file_path='/p/x'), {})
        self.assertEqual(self.edit('Write', file_path='/p/x', content=5), {})
        self.assertEqual(self.run_hook({'hook_event_name': 'PreToolUse', 'tool_name': 'Edit', 'tool_input': 'x'})[0], {})


class RegistrationTests(unittest.TestCase):
    def test_the_pack_settings_register_both_hooks(self):
        settings = json.loads((hook.ROOT / '.claude/settings.json').read_text())['hooks']
        command = 'python3 "${CLAUDE_PROJECT_DIR}/scripts/output_redact.py" --hook'
        for event, matcher in (('PostToolUse', 'Bash'), ('PreToolUse', 'Edit|Write')):
            groups = [group for group in settings[event] if command in json.dumps(group['hooks']).replace('\\"', '"')]
            self.assertEqual([group['matcher'] for group in groups], [matcher], event)
        self.assertTrue(sa.PACK_CLAUDE_HOOK.match(command))


if __name__ == '__main__':
    unittest.main()
