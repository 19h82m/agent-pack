"""What /ap-cross-check runs of scripts/agent_runners.py, with fake claude, codex and opencode executables."""
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import agent_runners as ar
from cross_check_launch import run_usage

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
if step in ('replay', 'replay0'):
    sys.stdout.write((Path(__file__).resolve().parent / 'replay.txt').read_text()); sys.exit(step == 'replay')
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
        for name in ('claude', 'codex', 'opencode'):
            path = self.bin / name
            path.write_text(FAKE.replace('PYTHON', sys.executable))
            path.chmod(0o755)
        self.env = patch.dict(os.environ, {'PATH': f"{self.bin}:{os.environ['PATH']}", 'SECRET_TOKEN': 'leak',
                                           'DATABASE_URL': 'postgres://u:p@h/db'})  # allow-secret
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def run_fake(self, step, argv=('codex',), timeout=20, stdin_text=None, env_extra=None):
        (self.bin / 'behavior.txt').write_text(step)
        log = self.base / 'logs/run.log'
        return ar.run(list(argv), cwd=self.base, env_allowlist=['PATH', 'HOME'], timeout=timeout, log_path=log,
                      stdin_text=stdin_text, env_extra=env_extra), log

    def test_success_filtered_environment_and_literal_arguments(self):
        tricky = ['codex', 'a b', '$(touch pwned)', "it's", 'line\nbreak', 'ünï', ';rm -rf x']
        result, log = self.run_fake('echo', tricky, stdin_text='prompt with `backticks`')
        self.assertIsNone(result.error)
        echoed = json.loads(result.stdout)
        self.assertEqual(echoed['argv'], tricky[1:])
        self.assertEqual(echoed['stdin'], 'prompt with `backticks`')
        self.assertNotIn('SECRET_TOKEN', echoed['env'])
        self.assertNotIn('DATABASE_URL', echoed['env'])
        self.assertEqual(echoed['env']['AGENT_PACK_CONTEXT_HEADLESS'], '1')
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

    def test_opencode_errors_come_from_its_error_events_also_after_exit_0(self):
        work = [{'type': 'step_start', 'part': {}},
                {'type': 'tool_use', 'part': {'tool': 'read', 'state': {'status': 'completed', 'input': {
                    'filePath': '/w/a.py'}, 'output': '401\tdef login(): raise Unauthorized'}}}]
        for error, expected in (({'name': 'ProviderAuthError', 'data': {'message': 'Unauthorized: invalid api key'}}, 'auth'),
                                ({'name': 'APIError', 'data': {'message': 'Rate limit exceeded, try again in 5 minutes'}},
                                 'limit'),
                                # OpenCode 2.3.2 on a free model of OpenCode Zen (seen 2026-12-07, status 429).
                                ({'type': 'provider.free-limit', 'message': 'Free usage limit reached. Connect a provider '
                                  'or subscribe to OpenCode Go to keep going, or switch models.', 'status': 429}, 'limit'),
                                ('Model not found: opencode/gone', 'model'), ('stream closed', 'nonzero')):
            with self.subTest(expected):
                lines = [*work, {'type': 'error', 'error': error}]
                (self.bin / 'replay.txt').write_text(''.join(json.dumps(event) + '\n' for event in lines))
                result, _ = self.run_fake('replay0', ('opencode', 'run'))
                self.assertEqual(result.error, expected)
                self.assertEqual(result.code, 0)
                if expected != 'limit':
                    self.assertIn(ar.error_message(error), result.summary())
        # The agent's own work (a line numbered 401) is no error when no error event came.
        (self.bin / 'replay.txt').write_text(''.join(json.dumps(event) + '\n' for event in work))
        self.assertIsNone(self.run_fake('replay0', ('opencode', 'run'))[0].error)

    def test_env_extra_sets_variables_of_the_run(self):
        result, _ = self.run_fake('echo', ('opencode',), env_extra={'OPENCODE_CONFIG_CONTENT': '{}', 'XDG_CONFIG_HOME': '/x'})
        env = json.loads(result.stdout)['env']
        self.assertEqual((env['OPENCODE_CONFIG_CONTENT'], env['XDG_CONFIG_HOME']), ('{}', '/x'))
        self.assertNotIn('SECRET_TOKEN', env)

    def test_on_start_gets_the_pid(self):
        seen = []
        result = ar.run([sys.executable, '-c', 'pass'], cwd=self.base, env_allowlist=['PATH'], timeout=10,
                        log_path=self.base / 'pid.log', on_start=seen.append)
        self.assertIsNone(result.error)
        self.assertEqual(len(seen), 1)

    def test_timeout_still_applies_after_stdout_and_stderr_close(self):
        # A process that closes both output streams and keeps running must still be killed at the deadline.
        code = 'import os, sys, time; sys.stdout.write("before-close\\n"); sys.stdout.flush(); os.close(1); os.close(2); time.sleep(10)'
        started = time.monotonic()
        result = ar.run([sys.executable, '-c', code], cwd=self.base, env_allowlist=['PATH'], timeout=1.0,
                        log_path=self.base / 'eof-timeout.log')
        elapsed = time.monotonic() - started
        self.assertEqual(result.error, 'timeout')
        self.assertLess(elapsed, 5.0)
        self.assertIn('before-close', result.stdout)
        # A process that closes both streams early and exits within the deadline keeps its exit code and output.
        quick = 'import os, sys, time; sys.stdout.write("quick-ok\\n"); sys.stdout.flush(); os.close(1); os.close(2); time.sleep(0.05)'
        ok = ar.run([sys.executable, '-c', quick], cwd=self.base, env_allowlist=['PATH'], timeout=5,
                    log_path=self.base / 'eof-ok.log')
        self.assertIsNone(ok.error)
        self.assertEqual(ok.code, 0)
        self.assertEqual(ok.stdout, 'quick-ok\n')

    def test_truncated_stdin_fails_even_when_process_exits_zero(self):
        # A 512 KiB prompt exceeds the OS pipe buffer; closing stdin early must not pass as a valid run.
        big = 'x' * (512 * 1024)
        early = 'import os, sys; os.read(0, 16); os.close(0); print("ok")'
        result = ar.run([sys.executable, '-c', early], cwd=self.base, env_allowlist=['PATH'], timeout=5,
                        log_path=self.base / 'stdin-cut.log', stdin_text=big)
        self.assertEqual(result.error, 'stdin')
        self.assertIn('closed stdin', result.summary())
        # A process that fails on startup without reading stdin keeps its real error classification (e.g. auth).
        auth_early = 'import os, sys; os.close(0); print("Error: not logged in", file=sys.stderr); sys.exit(1)'
        auth = ar.run([sys.executable, '-c', auth_early], cwd=self.base, env_allowlist=['PATH'], timeout=5,
                      log_path=self.base / 'stdin-auth.log', stdin_text=big)
        self.assertEqual(auth.error, 'auth')
        # Reading the entire large prompt succeeds normally.
        full = 'import sys; data = sys.stdin.read(); print(len(data))'
        ok = ar.run([sys.executable, '-c', full], cwd=self.base, env_allowlist=['PATH'], timeout=5,
                    log_path=self.base / 'stdin-ok.log', stdin_text=big)
        self.assertIsNone(ok.error)
        self.assertEqual(ok.stdout.strip(), str(len(big)))
        # A descendant that inherits stdin and finishes reading after the parent exits within the timeout still succeeds.
        child_out = self.base / 'child-count.txt'
        child_tmp = self.base / 'child-count.txt.tmp'
        handoff = (f'import subprocess, sys; '
                   f'subprocess.Popen([sys.executable, "-c", '
                   f'"import os, sys, time; time.sleep(1.2); data = sys.stdin.read(); '
                   f'open({str(child_tmp)!r}, \'w\').write(str(len(data))); '
                   f'os.replace({str(child_tmp)!r}, {str(child_out)!r})"], '
                   f'stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)')
        inherited = ar.run([sys.executable, '-c', handoff], cwd=self.base, env_allowlist=['PATH'], timeout=5,
                           log_path=self.base / 'stdin-inherited.log', stdin_text=big)
        self.assertIsNone(inherited.error)
        wait_until = time.monotonic() + 2.0
        while not child_out.is_file() and time.monotonic() < wait_until:
            time.sleep(0.02)
        self.assertTrue(child_out.is_file(), 'descendant did not finish writing its stdin byte count')
        self.assertEqual(child_out.read_text(), str(len(big)))
        # A descendant that holds stdin open without reading after the parent exits 0 must time out and be killed.
        holder_pid = self.base / 'holder.pid'
        holder_tmp = self.base / 'holder.pid.tmp'
        hold = (f'import os, subprocess, sys; '
                f'p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], '
                f'stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); '
                f'open({str(holder_tmp)!r}, "w").write(str(p.pid)); '
                f'os.replace({str(holder_tmp)!r}, {str(holder_pid)!r})')
        started = time.monotonic()
        stuck = ar.run([sys.executable, '-c', hold], cwd=self.base, env_allowlist=['PATH'], timeout=1.0,
                       log_path=self.base / 'stdin-held-timeout.log', stdin_text=big)
        self.assertEqual(stuck.error, 'timeout')
        self.assertLess(time.monotonic() - started, 5.0)
        self.assertTrue(holder_pid.is_file(), 'holder pid file was not written before timeout')
        descendant = int(holder_pid.read_text())
        kill_deadline = time.monotonic() + 2.0
        alive = True
        while time.monotonic() < kill_deadline:
            probe = subprocess.run(['ps', '-o', 'stat=', '-p', str(descendant)], capture_output=True, text=True)
            state = probe.stdout.strip()
            if probe.returncode != 0 or not state or state.startswith('Z'):
                alive = False
                break
            time.sleep(0.05)
        self.assertFalse(alive, f'descendant {descendant} holding stdin survived timeout kill')

    def test_fault_injection_never_reports_false_success(self):
        # Exit code 1 with a valid-looking client JSON payload is still a failure.
        for cli, payload in (
            ('claude', json.dumps({'type': 'result', 'subtype': 'success', 'result': 'all good'})),
            ('codex', json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 1, 'output_tokens': 1}})),
            ('agy', json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'output': 'all good'}})),
            ('opencode', json.dumps({'type': 'text', 'part': {'text': 'all good'}})),
        ):
            with self.subTest(nonzero_with_valid_json=cli):
                self.assertEqual(ar.classify(cli, 1, payload + '\n', '')[0], 'nonzero')
        # Valid JSON printed before hanging past the deadline is still a timeout.
        hang = ('import json, sys, time; '
                'print(json.dumps({"event": "result", "result": {"status": "SUCCESS"}}), flush=True); '
                'time.sleep(10)')
        timed = ar.run([sys.executable, '-c', hang], cwd=self.base, env_allowlist=['PATH'], timeout=1.0,
                       log_path=self.base / 'timeout-after-output.log')
        self.assertEqual(timed.error, 'timeout')
        self.assertIn('"SUCCESS"', timed.stdout)
        # Trailing incomplete UTF-8 sequence at EOF is replaced rather than silently dropped.
        bad_utf8 = 'import sys; sys.stdout.buffer.write(b"A\\xe2")'
        utf8 = ar.run([sys.executable, '-c', bad_utf8], cwd=self.base, env_allowlist=['PATH'], timeout=5,
                      log_path=self.base / 'utf8-eof.log')
        self.assertIsNone(utf8.error)
        self.assertEqual(utf8.stdout, 'A\ufffd')
        # Timeout kills the entire process group, including spawned grandchildren.
        pid_file = self.base / 'grandchild.pid'
        pid_tmp = self.base / 'grandchild.pid.tmp'
        spawn = (f'import os, subprocess, sys, time; '
                 f'p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"]); '
                 f'open({str(pid_tmp)!r}, "w").write(str(p.pid)); '
                 f'os.replace({str(pid_tmp)!r}, {str(pid_file)!r}); '
                 f'time.sleep(30)')
        pg = ar.run([sys.executable, '-c', spawn], cwd=self.base, env_allowlist=['PATH'], timeout=1.0,
                    log_path=self.base / 'pg-kill.log')
        self.assertEqual(pg.error, 'timeout')
        self.assertTrue(pid_file.is_file(), 'grandchild pid file was not written before timeout')
        grandchild = int(pid_file.read_text())
        # Give the kernel a brief moment to terminate the SIGKILLed grandchild (a zombie 'Z' is already dead).
        deadline = time.monotonic() + 2.0
        alive = True
        while time.monotonic() < deadline:
            probe = subprocess.run(['ps', '-o', 'stat=', '-p', str(grandchild)], capture_output=True, text=True)
            state = probe.stdout.strip()
            if probe.returncode != 0 or not state or state.startswith('Z'):
                alive = False
                break
            time.sleep(0.05)
        self.assertFalse(alive, f'grandchild {grandchild} survived process-group timeout kill')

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
        opencode = ar.opencode_exec('/s/start/prompt.md', model='opencode/m', effort='high')
        self.assertEqual(opencode[:2], ['opencode', 'run'])
        for flag in ('--standalone', '--archived'):
            self.assertIn(flag, opencode)
        self.assertEqual(opencode[opencode.index('--agent') + 1], ar.OPENCODE_AGENT)
        self.assertEqual(opencode[opencode.index('--format') + 1], 'json')
        self.assertEqual(opencode[opencode.index('-m') + 1], 'opencode/m#high')
        self.assertEqual(opencode[opencode.index('--file') + 1], '/s/start/prompt.md')
        self.assertNotIn('--auto', opencode)
        self.assertNotIn('-m', ar.opencode_exec('/p'))
        self.assertEqual(ar.opencode_exec('/p', 'p/m')[ar.opencode_exec('/p', 'p/m').index('-m') + 1], 'p/m')
        self.assertFalse([arg for arg in claude + codex + agy + opencode if 'bypass' in arg or 'danger' in arg])

    def test_a_continued_session_keeps_the_restrictions_of_a_new_run(self):
        """Each client's resume flag is added to the argv of a new run; nothing of it is left out."""
        fresh, resumed = ar.claude_intake('opus', 'high', 'json'), ar.claude_intake('opus', 'high', 'json', session='S')
        self.assertEqual(resumed[resumed.index('--resume') + 1], 'S')
        self.assertEqual([a for a in resumed if a not in ('--resume', 'S')], fresh)
        fresh = ar.codex_exec('/w', '/o', model='gpt-x', effort='low')
        kept = ar.codex_exec('/w', '/o', model='gpt-x', effort='low', keep=True)
        resumed = ar.codex_exec('/w', '/o', model='gpt-x', effort='low', session='T')
        # A session to continue must be saved: --ephemeral only when no later run continues it.
        self.assertIn('--ephemeral', fresh)
        self.assertEqual([a for a in fresh if a != '--ephemeral'], kept)
        self.assertEqual(resumed, [*kept[:-1], 'resume', 'T', '-'])
        fresh, resumed = ar.opencode_exec('/p', 'p/m'), ar.opencode_exec('/p', 'p/m', session='ses_1')
        self.assertEqual(resumed, [*fresh[:2], '--session', 'ses_1', *fresh[2:]])
        fresh, resumed = ar.antigravity_exec('/w', 'g', 'low'), ar.antigravity_exec('/w', 'g', 'low', session='C')
        self.assertEqual(resumed, [fresh[0], '--conversation', 'C', *fresh[1:]])

    def test_session_ids_and_a_lost_session(self):
        self.assertEqual(ar.session_id('claude', json.dumps({'type': 'result', 'session_id': 'a'})), 'a')
        self.assertEqual(ar.session_id('codex', '{"type":"thread.started","thread_id":"b"}\n{"type":"turn.started"}'), 'b')
        self.assertEqual(ar.session_id('opencode', '{"type":"step_start","sessionID":"ses_c","part":{}}'), 'ses_c')
        self.assertEqual(ar.session_id('agy', '{"event":"result","result":{"conversation_id":"d","status":"SUCCESS"}}'), 'd')
        self.assertIsNone(ar.session_id('claude', 'not json'))
        self.assertIsNone(ar.session_id('codex', '{"type":"turn.started"}'))
        lost = ar.Result(['claude'], 1, 'nonzero', '', 'No conversation found with session ID: x\n')
        self.assertTrue(ar.session_lost(lost))
        self.assertFalse(ar.session_lost(ar.Result(['claude'], 2, 'nonzero', '', 'boom\n')))
        # A limit stays a limit, also with a lost session's words in the output.
        self.assertFalse(ar.session_lost(ar.Result(['claude'], 1, 'limit', '', 'no conversation found; usage limit')))
        # The agent's own work in the stream may quote those words (a file it read): only the client's errors count.
        read = json.dumps({'type': 'item.completed', 'item': {'type': 'command_execution', 'status': 'completed',
                                                              'aggregated_output': 'NO_SESSION: no rollout found'}})
        self.assertFalse(ar.session_lost(ar.Result(['codex'], 1, 'nonzero', read, 'stream disconnected\n')))
        failed = json.dumps({'type': 'error', 'message': 'no rollout found for thread id x'})
        self.assertTrue(ar.session_lost(ar.Result(['codex'], 1, 'nonzero', read + '\n' + failed, '')))
        said = json.dumps({'event': 'step_update', 'step_update': {'text': 'conversation "x" not found'}})
        self.assertFalse(ar.session_lost(ar.Result(['agy'], 1, 'nonzero', said, 'error: boom\n')))
        gone = json.dumps({'event': 'result', 'result': {'status': 'ERROR', 'error': 'conversation "x" not found'}})
        self.assertTrue(ar.session_lost(ar.Result(['agy'], 1, 'nonzero', gone, '')))
        # OpenCode 2.5.1's refusal of a session whose folder is gone; another client's same words are its own error.
        nowhere = json.dumps({'type': 'error', 'error': {'type': 'unknown', 'message': 'Location not found: /tmp/x'}})
        self.assertTrue(ar.session_lost(ar.Result(['opencode'], 1, 'nonzero', nowhere, '')))
        elsewhere = json.dumps({'event': 'result', 'result': {'status': 'ERROR', 'error': 'Location not found: /tmp/x'}})
        self.assertFalse(ar.session_lost(ar.Result(['agy'], 1, 'nonzero', elsewhere, '')))

    def test_an_opencode_session_is_missing_only_when_opencode_says_so_and_gives_its_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / 'opencode'
            fake.write_text(f'#!{sys.executable}\nimport json, os, sys, time\n'
                            f'open({str(Path(tmp) / "seen")!r}, "w").write(json.dumps([sys.argv[1:], '
                            'os.environ.get("XDG_CONFIG_HOME"), os.environ.get("OPENCODE_DISABLE_PROJECT_CONFIG")]))\n'
                            'if sys.argv[-1] == "ses_slow": time.sleep(5)\n'
                            'if sys.argv[-1] == "ses_gone": print(f"Session not found: {sys.argv[-1]}", file=sys.stderr)\n'
                            'if sys.argv[-1] == "ses_locked": print("database is locked", file=sys.stderr)\n'
                            'if sys.argv[-1] == "ses_ok": print(json.dumps({"info": {"id": "ses_ok", '
                            '"location": {"directory": "/tmp/cross-check-start-x"}}}, indent=2))\n'
                            'if sys.argv[-1] == "ses_relative": print(json.dumps({"info": {"location": {"directory": "x"}}}))\n'
                            'sys.exit(0 if sys.argv[-1] in ("ses_ok", "ses_relative") else 1)\n')
            fake.chmod(0o755)
            with patch.dict(os.environ, {'PATH': f"{tmp}:{os.environ['PATH']}"}):
                self.assertEqual(ar.opencode_session('ses_ok', '/w', ['PATH']), '/tmp/cross-check-start-x')
                argv, config_home, isolated = json.loads((Path(tmp) / 'seen').read_text())
                self.assertEqual(ar.opencode_session('ses_gone', '/w', ['PATH']), ar.MISSING)
                # Any other failure, or no absolute folder, says nothing about the session: the run itself finds out.
                self.assertIsNone(ar.opencode_session('ses_locked', '/w', ['PATH']))
                self.assertIsNone(ar.opencode_session('ses_slow', '/w', ['PATH'], timeout=1))
                self.assertIsNone(ar.opencode_session('ses_relative', '/w', ['PATH']))
            with patch.dict(os.environ, {'PATH': tmp + '/none'}):
                self.assertIsNone(ar.opencode_session('ses_gone', '/w', ['PATH']))
        self.assertEqual(argv, ['session', 'export', '--standalone', 'ses_ok'])
        self.assertNotEqual(config_home, os.environ.get('XDG_CONFIG_HOME'))
        self.assertEqual(isolated, '1')

    def test_opencode_may_only_read_the_worktree(self):
        settings = json.loads(ar.opencode_settings('/w/run'))
        rules = settings['permission']
        # The last matching rule wins: everything refused first, then reads and searches, the worktree alone outside.
        self.assertEqual(list(rules)[0], '*')
        self.assertEqual(rules['*'], 'deny')
        self.assertEqual({k: v for k, v in rules.items() if v == 'allow'}, dict.fromkeys(('read', 'glob', 'grep', 'list'), 'allow'))
        for tool in ('edit', 'bash', 'webfetch', 'websearch', 'task', 'question'):
            self.assertNotIn(tool, rules)
        self.assertEqual(rules['external_directory'], {'*': 'deny', '/w/run': 'allow', '/w/run/**': 'allow'})
        self.assertEqual((settings['mcp'], settings['plugin'], settings['share']), ({}, [], 'disabled'))
        self.assertEqual(settings['agent'][ar.OPENCODE_AGENT]['permission'], rules)
        self.assertEqual(settings['agent'][ar.OPENCODE_AGENT]['mode'], 'primary')

    def test_opencode_env_keeps_claude_code_project_settings_and_updates_out(self):
        env = ar.opencode_env('/w/run', '/s/config')
        self.assertEqual(env['XDG_CONFIG_HOME'], '/s/config')
        self.assertEqual(json.loads(env['OPENCODE_CONFIG_CONTENT']), json.loads(ar.opencode_settings('/w/run')))
        # Names read by OpenCode 2.3.2: ~/.claude/CLAUDE.md and Claude skills, the start folder's settings and
        # instructions, and its self-update stay out.
        for name in ('OPENCODE_DISABLE_CLAUDE_CODE', 'OPENCODE_DISABLE_PROJECT_CONFIG', 'OPENCODE_DISABLE_AUTOUPDATE'):
            self.assertEqual(env[name], '1', name)


class OutputTests(unittest.TestCase):
    def test_an_effort_a_client_does_not_take_is_refused(self):
        self.assertIsNone(ar.effort_error('claude', 'opus', None))
        self.assertIsNone(ar.effort_error('claude', 'opus', 'max'))
        self.assertIsNone(ar.effort_error('codex', None, 'minimal'))
        self.assertIsNone(ar.effort_error('antigravity', 'x', 'xhigh'))
        for name, effort in (('claude', 'minimal'), ('codex', 'max'), ('codex', 3)):
            self.assertTrue(ar.effort_error(name, 'x', effort), (name, effort))
        # OpenCode's effort is a variant of its model: any short lowercase name, only with a model that names none.
        self.assertIsNone(ar.effort_error('opencode', 'opencode/m', 'high'))
        self.assertIsNone(ar.effort_error('opencode', 'opencode/m', None))
        for model, effort in (('opencode/m', 'High'), ('opencode/m#low', 'high'), (None, 'high'), ('p/m', 'a b')):
            self.assertTrue(ar.effort_error('opencode', model, effort), (model, effort))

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

    def test_a_headless_code_review_reports_its_tokens_per_model_only(self):
        # Claude Code's answer to `claude -p "/code-review ..."`: no turns, zeros in usage, the counts in modelUsage.
        zero = dict.fromkeys(ar.CLAUDE_MODEL_USAGE, 0)
        model = {'inputTokens': 1, 'outputTokens': 20, 'cacheReadInputTokens': 300, 'cacheCreationInputTokens': 4000}
        result = ar.Result(['claude'], 0, None, json.dumps({'type': 'result', 'num_turns': 0, 'total_cost_usd': 2.5, 'usage': zero,
                                                            'modelUsage': {'a': model, 'b': {'outputTokens': 5}}}), '')
        self.assertEqual(ar.usage(result), {'cost_usd': 2.5, 'tokens': 4326})
        used = run_usage(result, 1)
        self.assertEqual({key: used[key] for key in ('tokens', 'steps', 'input_tokens', 'output_tokens', 'cache_read_tokens',
                                                     'cache_write_tokens')},
                         {'tokens': 4326, 'steps': None, 'input_tokens': 1, 'output_tokens': 25, 'cache_read_tokens': 300,
                          'cache_write_tokens': 4000})

    def test_a_client_that_could_not_start_has_no_exit_code_in_its_summary(self):
        with patch.object(ar.shutil, 'which', return_value='/bin/opencode'), \
                patch.object(ar.subprocess, 'run', side_effect=PermissionError(13, 'Permission denied')):
            found, why = ar.opencode_models(['PATH'])
        self.assertEqual((found, why.error), ([], 'nonzero'))
        self.assertEqual(why.summary(), 'opencode models could not start: [Errno 13] Permission denied')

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

    def test_opencode_answer_usage_and_steps(self):
        # The shape of OpenCode 2's --format json (from the retired task workflow's runs); not checked against 2.3.2 here.
        events = [{'type': 'step_start', 'part': {'type': 'step-start'}},
                  {'type': 'text', 'part': {'type': 'text', 'text': 'Let me read the files.'}},
                  {'type': 'tool_use', 'part': {'tool': 'read', 'state': {'status': 'completed', 'input': {
                      'filePath': '/w/app.py'}}}},
                  {'type': 'tool_use', 'part': {'tool': 'grep', 'state': {'status': 'error', 'input': {'pattern': 'x'},
                                                                          'error': 'refused'}}},
                  {'type': 'step_finish', 'part': {'cost': 0.0125, 'tokens': {
                      'input': 1000, 'output': 50, 'reasoning': 10, 'cache': {'read': 400, 'write': 20}}}},
                  {'type': 'step_start', 'part': {}},
                  {'type': 'text', 'part': {'text': '# Review\n'}}, {'type': 'text', 'part': {'text': 'No findings.'}},
                  {'type': 'step_finish', 'part': {'cost': 0.0025, 'tokens': {'input': 200, 'output': 30}}},
                  {'type': 'step_start', 'part': {}}, {'type': 'step_finish', 'part': {'tokens': {}}}]
        stdout = 'not json\n' + ''.join(json.dumps(event) + '\n' for event in events)
        self.assertEqual(ar.opencode_text(stdout), '# Review\nNo findings.')
        self.assertEqual(ar.opencode_text('{"type": "text", "part": {"text": "only"}}'), 'only')
        self.assertEqual(ar.opencode_text(''), '')
        self.assertEqual(ar.usage(ar.Result(['opencode'], 0, None, stdout, '')), {'cost_usd': 0.015, 'tokens': 1710})
        self.assertIsNone(ar.usage(ar.Result(['opencode'], 0, None, 'plain', '')))
        self.assertEqual([action for line in stdout.splitlines() for action in ar.actions('opencode', line)], [
            {'kind': 'line', 'text': 'not json'}, {'kind': 'says', 'text': 'Let me read the files.'},
            {'kind': 'tool', 'tool': 'read', 'target': '/w/app.py'}, {'kind': 'tool', 'tool': 'grep', 'target': 'x'},
            {'kind': 'failed', 'text': 'refused'}, {'kind': 'says', 'text': '# Review'}, {'kind': 'says', 'text': 'No findings.'}])
        self.assertEqual(ar.actions('opencode', json.dumps({'type': 'error', 'error': {'data': {'message': 'no key'}}})),
                         [{'kind': 'failed', 'text': 'no key'}])

    def test_limit_reset_reads_the_clients_messages(self):
        now = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
        for text, seconds in (('Claude AI usage limit reached|1793530800', 3600),
                              ('{"type":"usage_limit_reached","resets_in_seconds":4500}', 4500),
                              ("You've hit your usage limit. Try again in 1 day 2 hours.", 93600),
                              ('5-hour limit reached ∙ resets 3pm (Europe/Sofia)', 10800),
                              ('limit reached, resets 9:30am (UTC)', 84600),
                              ('Individual quota reached. Please upgrade your subscription to increase your limits.'
                               ' Resets in 11h51m56s.', 42716),
                              ('RESOURCE_EXHAUSTED (code 429)', None),
                              ('Rate limit reached', None)):
            with self.subTest(text=text):
                self.assertTrue(ar.LIMIT.search(text))
                self.assertEqual(ar.limit_reset(text, now), seconds)
        self.assertIsNone(ar.LIMIT.search('Implemented rate limiting; 2 tests failed'))



class ReportedModelTests(unittest.TestCase):
    """The model a run really used, where its client says so (recorded outputs in scripts/fixtures/client-output/)."""
    @staticmethod
    def fixture(name):
        data = json.loads((Path(__file__).resolve().parent / 'fixtures/client-output' / f'{name}.json').read_text())
        return ar.Result([data['cli']], data['code'], None, data['stdout'], data['stderr'])

    def test_claude_and_antigravity_report_it_in_their_output(self):
        self.assertEqual(ar.reported_model(self.fixture('claude-session')), 'claude-opus-5-5')
        self.assertEqual(ar.reported_model(self.fixture('antigravity-session')), 'gemini-4-neon')
        self.assertIsNone(ar.reported_model(self.fixture('opencode-session')))   # OpenCode's events name none

    def test_codex_reports_it_in_the_rollout_file_of_its_thread(self):
        result = self.fixture('codex-session')
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'CODEX_HOME': home}):
            self.assertIsNone(ar.reported_model(result))
            folder = Path(home) / 'sessions/2026/12/06'
            folder.mkdir(parents=True)
            (folder / 'rollout-2026-12-06T10-00-00-01a24d50-0ac5-7130-86ed-a8a718a9cd55.jsonl').write_text(
                json.dumps({'type': 'session_meta', 'payload': {}}) + '\n'
                + json.dumps({'type': 'turn_context', 'payload': {'model': 'gpt-6.1'}}) + '\n'
                + json.dumps({'type': 'turn_context', 'payload': {'model': 'gpt-6.2-sol'}}) + '\n')
            self.assertEqual(ar.reported_model(result), 'gpt-6.2-sol')    # the last turn of a continued session

    def test_an_ephemeral_codex_run_says_why_its_model_is_unknown(self):
        # codex-cli 0.174.0 with --ephemeral writes no rollout file and names no model in its --json events.
        ephemeral = ar.Result(['codex', 'exec', '--ephemeral', '--json'], 0, None, '', '')
        kept = ar.Result(['codex', 'exec', '--json'], 0, None, '', '')
        self.assertEqual(ar.unreported_why(ephemeral), 'ephemeral Codex run')
        self.assertIsNone(ar.unreported_why(kept))
        self.assertIsNone(ar.unreported_why(ar.Result(['opencode', 'run', '--ephemeral'], 0, None, '', '')))
        self.assertEqual(ar.reported_text({'model': None, 'model_unknown': 'ephemeral Codex run'}),
                         'unknown (ephemeral Codex run)')
        self.assertEqual(ar.reported_text({'model': 'gpt-6.2-sol', 'model_unknown': 'x'}), 'gpt-6.2-sol')
        self.assertEqual(ar.reported_text(None), 'unknown')

    def test_a_reported_model_differs_only_when_it_does_not_name_the_requested_one(self):
        self.assertIsNone(ar.model_mismatch('opus', 'claude-opus-5-5'))
        self.assertIsNone(ar.model_mismatch('gpt-6.2-sol', None))
        self.assertIsNone(ar.model_mismatch(ar.AUTO_FREE, 'opencode/a-free'))
        self.assertEqual(ar.model_mismatch('gemini-4-neon', 'gemini-3-flash'), 'reported model gemini-3-flash, not gemini-4-neon')


class StopSignalTests(unittest.TestCase):
    def test_stopped_by_sigterm_handles_sighup_unless_ignored_and_shields_cleanup(self):
        if not hasattr(signal, 'SIGHUP'):
            self.skipTest('SIGHUP is not available on this platform')
        # Normal SIGHUP ends the block with KeyboardInterrupt, and a second SIGINT, SIGTERM or SIGHUP is ignored.
        for first, second in ((signal.SIGHUP, signal.SIGINT),
                              (signal.SIGINT, signal.SIGINT),
                              (signal.SIGINT, signal.SIGTERM),
                              (signal.SIGTERM, signal.SIGINT),
                              (signal.SIGTERM, signal.SIGTERM),
                              (signal.SIGTERM, signal.SIGHUP)):
            with self.subTest(first=first.name, second=second.name):
                code = (
                    'import os, signal, sys; '
                    'import agent_runners as ar; '
                    'first, second = getattr(signal, sys.argv[1]), getattr(signal, sys.argv[2]); '
                    'signal.signal(signal.SIGHUP, signal.SIG_DFL); '
                    'cleaned = False\n'
                    'try:\n'
                    '    with ar.stopped_by_sigterm():\n'
                    '        try:\n'
                    '            os.kill(os.getpid(), first)\n'
                    '        finally:\n'
                    '            os.kill(os.getpid(), second)\n'
                    '            cleaned = True\n'
                    'except KeyboardInterrupt:\n'
                    '    assert cleaned, "second signal interrupted cleanup"\n'
                    '    assert signal.getsignal(signal.SIGHUP) == signal.SIG_DFL\n'
                    '    sys.exit(0)\n'
                    'sys.exit(1)\n'
                )
                done = subprocess.run([sys.executable, '-B', '-c', code, first.name, second.name],
                                      cwd=Path(__file__).resolve().parent, capture_output=True, text=True, timeout=10)
                self.assertEqual(done.returncode, 0, done.stderr or done.stdout)
        # Started with SIGHUP ignored (nohup), SIGHUP stays ignored and the block finishes normally.
        code = (
            'import os, signal, sys; '
            'import agent_runners as ar; '
            'signal.signal(signal.SIGHUP, signal.SIG_IGN); '
            'with ar.stopped_by_sigterm():\n'
            '    os.kill(os.getpid(), signal.SIGHUP)\n'
            '    assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN\n'
            'assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN\n'
        )
        done = subprocess.run([sys.executable, '-B', '-c', code],
                              cwd=Path(__file__).resolve().parent, capture_output=True, text=True, timeout=10)
        self.assertEqual(done.returncode, 0, done.stderr or done.stdout)

    def test_stopped_by_sigterm_keeps_custom_sigint_handler_ignored_during_cleanup(self):
        code = (
            'import os, signal, sys; '
            'import agent_runners as ar; '
            'seen = []\n'
            'def custom(signum, frame):\n'
            '    seen.append(signum)\n'
            '    raise KeyboardInterrupt\n'
            'signal.signal(signal.SIGINT, custom)\n'
            'cleaned = False\n'
            'try:\n'
            '    with ar.stopped_by_sigterm():\n'
            '        try:\n'
            '            os.kill(os.getpid(), signal.SIGINT)\n'
            '        finally:\n'
            '            os.kill(os.getpid(), signal.SIGINT)\n'
            '            os.kill(os.getpid(), signal.SIGTERM)\n'
            '            cleaned = True\n'
            'except KeyboardInterrupt:\n'
            '    assert cleaned and seen == [signal.SIGINT]\n'
            '    assert signal.getsignal(signal.SIGINT) is custom\n'
            '    sys.exit(0)\n'
            'sys.exit(1)\n'
        )
        done = subprocess.run([sys.executable, '-B', '-c', code],
                              cwd=Path(__file__).resolve().parent, capture_output=True, text=True, timeout=10)
        self.assertEqual(done.returncode, 0, done.stderr or done.stdout)


if __name__ == '__main__':
    unittest.main()
