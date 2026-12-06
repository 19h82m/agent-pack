"""What /ap-cross-check runs of scripts/agent_runners.py, with fake claude and codex executables."""
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import agent_runners as ar

# One script serves as claude and codex; behavior.txt next to it says what the call does.
FAKE = r'''#!PYTHON
import json, os, sys, time
from pathlib import Path
step = (Path(__file__).resolve().parent / 'behavior.txt').read_text()
stdin = sys.stdin.read() if not sys.stdin.isatty() else ''
if step == 'fail':
    print('boom', file=sys.stderr); sys.exit(2)
if step == 'auth':
    print('Error: not logged in. Please run codex login', file=sys.stderr); sys.exit(1)
if step == 'limit':
    print("You've hit your usage limit. Try again in 2 hours 13 minutes.", file=sys.stderr); sys.exit(1)
if step == 'model':
    print('ERROR: {"status":400,"error":{"message":"The model is not supported","code":"model_not_found"}}',
          file=sys.stderr); sys.exit(1)
if step == 'replay':
    sys.stdout.write((Path(__file__).resolve().parent / 'replay.txt').read_text()); sys.exit(1)
if step == 'sleep':
    time.sleep(30)
if step == 'echo':
    print(json.dumps({'argv': sys.argv[1:], 'env': dict(os.environ), 'stdin': stdin})); sys.exit(0)
if step == 'token':
    print('ghp_' + 'a' * 36 + ' DB_PASSWORD=hunter2'); sys.exit(0)
'''


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        for name in ('claude', 'codex'):
            path = self.bin / name
            path.write_text(FAKE.replace('PYTHON', sys.executable))
            path.chmod(0o755)
        self.env = patch.dict(os.environ, {'PATH': f"{self.bin}:{os.environ['PATH']}", 'SECRET_TOKEN': 'leak',
                                           'DATABASE_URL': 'postgres://u:p@h/db'})  # allow-secret
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def run_fake(self, step, argv=('codex',), timeout=20, stdin_text=None):
        (self.bin / 'behavior.txt').write_text(step)
        log = self.base / 'logs/run.log'
        return ar.run(list(argv), cwd=self.base, env_allowlist=['PATH', 'HOME'], timeout=timeout, log_path=log,
                      stdin_text=stdin_text), log

    def test_success_filtered_environment_and_literal_arguments(self):
        tricky = ['codex', 'a b', '$(touch pwned)', "it's", 'line\nbreak', 'ünï', ';rm -rf x']
        result, log = self.run_fake('echo', tricky, stdin_text='prompt with `backticks`')
        self.assertIsNone(result.error)
        echoed = json.loads(result.stdout)
        self.assertEqual(echoed['argv'], tricky[1:])
        self.assertEqual(echoed['stdin'], 'prompt with `backticks`')
        self.assertNotIn('SECRET_TOKEN', echoed['env'])
        self.assertNotIn('DATABASE_URL', echoed['env'])
        self.assertFalse((self.base / 'pwned').exists())
        self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)

    def test_logs_mask_secrets(self):
        result, log = self.run_fake('token')
        self.assertIn('ghp_', result.stdout)
        text = log.read_text()
        self.assertNotIn('ghp_' + 'a' * 36, text)
        self.assertNotIn('hunter2', text)
        self.assertIn('DB_PASSWORD=[REDACTED]', text)

    def test_errors_are_classified(self):
        self.assertEqual(self.run_fake('fail')[0].error, 'nonzero')
        self.assertEqual(self.run_fake('auth')[0].error, 'auth')
        self.assertEqual(self.run_fake('model')[0].error, 'model')
        self.assertEqual(ar.run(['no-such-agent-cli'], cwd=self.base, env_allowlist=['PATH'], timeout=5,
                                log_path=self.base / 'missing.log').error, 'missing_cli')
        started = time.monotonic()
        result, _ = self.run_fake('sleep', timeout=1)
        self.assertEqual(result.error, 'timeout')
        self.assertLess(time.monotonic() - started, 15)
        self.assertIn('timed out', result.summary())

    def test_a_limit_is_told_apart_and_gives_its_reset(self):
        result, _ = self.run_fake('limit')
        self.assertEqual((result.error, result.reset), ('limit', 7980))
        self.assertIn('it resets in about 2 h 13 min', result.summary())

    def test_a_codex_limit_in_its_json_stream_is_a_limit(self):
        # A real run on 2026-11-29 was classified as "auth" and failed instead of waiting: the agent's own command output
        # in the --json stream had a line numbered 401, and only Codex's error events say why it stopped.
        listing = ''.join(f'{n:>6}\t    value = {n}\n' for n in range(390, 410)) + 'raise Unauthorized()  # log in to see\n'
        message = ('You\u2019ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit '
                   'https://chatgpt.com/settings/usage to purchase more credits or try again at 8:53 AM.')
        events = [{'type': 'thread.started', 'thread_id': 't'}, {'type': 'turn.started'},
                  {'type': 'item.started', 'item': {'type': 'command_execution', 'command': 'nl -ba app/api.py'}},
                  {'type': 'item.completed', 'item': {'type': 'command_execution', 'command': 'nl -ba app/api.py',
                                                      'aggregated_output': listing, 'exit_code': 0, 'status': 'completed'}},
                  {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'Checking the routes.'}},
                  {'type': 'error', 'message': message}, {'type': 'turn.failed', 'error': {'message': message}}]
        # json.dumps escapes the apostrophe as \u2019, as a client may.
        (self.bin / 'replay.txt').write_text(''.join(json.dumps(event) + '\n' for event in events))
        result, _ = self.run_fake('replay')
        self.assertEqual(result.error, 'limit')
        self.assertTrue(0 < result.reset <= 86400, result.reset)
        self.assertIn('codex hit a usage or rate limit; it resets in about', result.summary())
        # A failure that is not a limit still reads the error events, not the agent's work.
        events[-2:] = [{'type': 'turn.failed', 'error': {'message': 'stream disconnected'}}]
        (self.bin / 'replay.txt').write_text(''.join(json.dumps(event) + '\n' for event in events))
        self.assertEqual(self.run_fake('replay')[0].error, 'nonzero')
        self.assertEqual(ar.codex_errors('{"type": "error", "message": "a"}\nnot json\n{"type": "turn.failed", "error": '
                                         '{"message": "b"}}'), ['a', 'b'])

    def test_on_start_gets_the_pid(self):
        seen = []
        result = ar.run([sys.executable, '-c', 'pass'], cwd=self.base, env_allowlist=['PATH'], timeout=10,
                        log_path=self.base / 'pid.log', on_start=seen.append)
        self.assertIsNone(result.error)
        self.assertEqual(len(seen), 1)

    def test_argv_never_bypasses_permissions(self):
        claude = ar.claude_intake('opus', 'high', output='json')
        self.assertEqual(claude[claude.index('--permission-mode') + 1], 'dontAsk')
        self.assertEqual(claude[claude.index('--allowedTools') + 1:], ['Read', 'Glob', 'Grep'])
        self.assertEqual(claude[claude.index('--effort') + 1], 'high')
        self.assertNotIn('--effort', ar.claude_intake('opus'))
        codex = ar.codex_exec('/w', '/o', model='gpt-x', effort='low')
        self.assertEqual(codex[codex.index('-s') + 1], 'read-only')
        self.assertEqual(codex[codex.index('-m') + 1], 'gpt-x')
        self.assertEqual(codex[-3:], ['-c', 'model_reasoning_effort=low', '-'])
        # An execpolicy "allow" rule (the user's or the repository's) would run its command outside the sandbox.
        self.assertIn('--ignore-rules', codex)
        # MCP servers run outside the sandbox: none from the user's config, nor the built-in apps server.
        self.assertIn('--ignore-user-config', codex)
        self.assertEqual(codex[codex.index('features.apps=false') - 1], '-c')
        self.assertIn('--json', codex)
        self.assertNotIn('-m', ar.codex_exec('/w', '/o'))
        agy = ar.antigravity_exec('/w', model='gemini-x', effort='low')
        settings = json.loads(agy[agy.index('--settings') + 1])
        self.assertEqual(settings['permissions'], {'allow': ['read_file(/w)'], 'deny': list(ar.ANTIGRAVITY_DENY)})
        self.assertEqual((settings['agentMode'], settings['toolPermission']), ('accept-edits', 'request-review'))
        self.assertEqual(agy[agy.index('--agent') + 1], ar.ANTIGRAVITY_AGENT)
        self.assertIn('\ntools: [read_file]\n', ar.ANTIGRAVITY_AGENT_FILE)
        self.assertEqual(agy[-4:], ['--model', 'gemini-x', '--effort', 'low'])
        self.assertFalse([arg for arg in claude + codex + agy if 'bypass' in arg or 'danger' in arg])


class OutputTests(unittest.TestCase):
    def test_an_effort_a_client_does_not_take_is_refused(self):
        self.assertIsNone(ar.effort_error('claude', 'opus', None))
        self.assertIsNone(ar.effort_error('claude', 'opus', 'max'))
        self.assertIsNone(ar.effort_error('codex', None, 'minimal'))
        self.assertIsNone(ar.effort_error('antigravity', 'x', 'xhigh'))
        for name, effort in (('claude', 'minimal'), ('codex', 'max'), ('codex', 3)):
            self.assertTrue(ar.effort_error(name, 'x', effort), (name, effort))

    def test_only_what_a_client_reports_is_read(self):
        self.assertIsNone(ar.usage(ar.Result(['claude'], 0, None, 'plain text', '')))
        self.assertIsNone(ar.usage(ar.Result(['claude'], 0, None, '{"result": "x"}', '')))
        self.assertIsNone(ar.usage(ar.Result(['codex'], 0, None, '', 'no count here')))
        self.assertIsNone(ar.usage(ar.Result(['agy'], 0, None, 'not JSON', '')))
        answer = json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'usage': {'total_tokens': 7}}})
        self.assertEqual(ar.usage(ar.Result(['agy'], 0, None, '{"event": "init"}\n' + answer, '')), {'cost_usd': None, 'tokens': 7})
        self.assertIsNone(ar.usage(ar.Result(['agy'], 0, None, '{"event": "result", "result": {"usage": 5}}', '')))
        self.assertEqual(ar.usage(ar.Result(['codex'], 1, 'nonzero', '', 'x\ntokens used\n1,234\n')),
                         {'cost_usd': None, 'tokens': 1234})
        stdout = '\n'.join(['{"type": "system"}', json.dumps({'type': 'result', 'total_cost_usd': 0.01, 'usage': {
            'input_tokens': 5, 'output_tokens': 7}})])
        self.assertEqual(ar.usage(ar.Result(['claude'], 0, None, stdout, '')), {'cost_usd': 0.01, 'tokens': 12})

    def test_actions_read_each_clients_output_as_steps(self):
        claude = [json.dumps({'type': 'system', 'subtype': 'init', 'timestamp': '2026-11-04T01:00:00Z'}),
                  json.dumps({'type': 'assistant', 'timestamp': '2026-11-04T01:00:01.250Z', 'message': {'content': [
                      {'type': 'thinking', 'thinking': 'hmm'}, {'type': 'text', 'text': 'I  will\nadd it.'},
                      {'type': 'tool_use', 'name': 'Bash', 'input': {'command': 'git push'}}]}}),
                  json.dumps({'type': 'user', 'timestamp': '2026-11-04T01:00:02Z', 'message': {'content': [
                      {'type': 'tool_result', 'is_error': False, 'content': 'fine'},
                      {'type': 'tool_result', 'is_error': True, 'content': 'denied'}]}}),
                  json.dumps({'type': 'result', 'subtype': 'success'}), '[1, 2]', 'not json', '   ']
        self.assertEqual([action for line in claude for action in ar.actions('claude', line)], [
            {'kind': 'says', 'text': 'I will add it.', 'at': '2026-11-04T01:00:01Z'},
            {'kind': 'tool', 'tool': 'Bash', 'target': 'git push', 'at': '2026-11-04T01:00:01Z'},
            {'kind': 'failed', 'text': 'denied', 'at': '2026-11-04T01:00:02Z'},
            {'kind': 'finished', 'text': 'success'}, {'kind': 'line', 'text': 'not json'}])
        # Codex's --json, in the shape of a real run: a command when it starts and if it fails, files, messages, the end.
        codex = [json.dumps({'type': 'thread.started', 'thread_id': 't'}), json.dumps({'type': 'turn.started'}),
                 json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'I will read it.'}}),
                 json.dumps({'type': 'item.started', 'item': {'type': 'command_execution', 'command': 'cat a',
                                                              'aggregated_output': '', 'exit_code': None, 'status': 'in_progress'}}),
                 json.dumps({'type': 'item.completed', 'item': {'type': 'command_execution', 'command': 'cat a',
                                                                'aggregated_output': 'x\n', 'exit_code': 0, 'status': 'completed'}}),
                 json.dumps({'type': 'item.started', 'item': {'type': 'command_execution', 'command': 'cat b'}}),
                 json.dumps({'type': 'item.completed', 'item': {'type': 'command_execution', 'command': 'cat b',
                                                                'aggregated_output': 'no such file\n', 'exit_code': 1, 'status': 'failed'}}),
                 json.dumps({'type': 'item.started', 'item': {'type': 'file_change', 'changes': [{'path': '/w/a', 'kind': 'update'}]}}),
                 json.dumps({'type': 'item.completed', 'item': {'type': 'file_change', 'status': 'completed', 'changes': [
                     {'path': '/w/a', 'kind': 'update'}, {'path': '/w/b', 'kind': 'add'}]}}),
                 json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'Done.'}}),
                 json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 100, 'cached_input_tokens': 60, 'output_tokens': 5}}),
                 json.dumps({'type': 'error', 'message': 'gone'}),
                 json.dumps({'type': 'turn.failed', 'error': {'message': 'refused'}})]
        self.assertEqual(ar.Result(['codex'], 1, 'model', '\n'.join(codex), '').summary(), 'codex exited 1: failed: refused')
        self.assertEqual([action for line in codex for action in ar.actions('codex', line)], [
            {'kind': 'says', 'text': 'I will read it.'}, {'kind': 'tool', 'tool': 'shell', 'target': 'cat a'},
            {'kind': 'tool', 'tool': 'shell', 'target': 'cat b'}, {'kind': 'failed', 'text': 'exit 1: no such file'},
            {'kind': 'tool', 'tool': 'update', 'target': '/w/a'}, {'kind': 'tool', 'tool': 'add', 'target': '/w/b'},
            {'kind': 'says', 'text': 'Done.'}, {'kind': 'finished', 'text': 'completed'}, {'kind': 'failed', 'text': 'gone'},
            {'kind': 'failed', 'text': 'refused'}])
        stdout = '\n'.join(codex)
        self.assertEqual(ar.usage(ar.Result(['codex'], 0, None, stdout, '')), {'cost_usd': None, 'tokens': 105})
        self.assertEqual(ar.usage(ar.Result(['codex'], 0, None, 'text with "turn.completed" in it', '')), None)
        # Text clients keep their lines, without colour codes.
        self.assertEqual(ar.actions('codex', '\x1b[0m  exec ls\x1b[90m '), [{'kind': 'line', 'text': 'exec ls'}])
        self.assertEqual(len(ar.actions('codex', 'x' * 1000)[0]['text']), ar.ACTION_TEXT)

    def test_limit_reset_reads_the_clients_messages(self):
        now = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
        for text, seconds in (('Claude AI usage limit reached|1793530800', 3600),
                              ('{"type":"usage_limit_reached","resets_in_seconds":4500}', 4500),
                              ("You've hit your usage limit. Try again in 1 day 2 hours.", 93600),
                              ('5-hour limit reached ∙ resets 3pm (Europe/Sofia)', 10800),
                              ('limit reached, resets 9:30am (UTC)', 84600),
                              ('Rate limit reached', None)):
            with self.subTest(text=text):
                self.assertTrue(ar.LIMIT.search(text))
                self.assertEqual(ar.limit_reset(text, now), seconds)
        self.assertIsNone(ar.LIMIT.search('Implemented rate limiting; 2 tests failed'))


if __name__ == '__main__':
    unittest.main()
