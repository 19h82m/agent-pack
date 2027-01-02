"""Cross-check in rounds: names, settings, worktrees, rounds, the status block, limits, fallbacks, resume, check and the
one-shot review, with fake claude, codex, agy and opencode clients in a temporary Git repository."""
import argparse
import atexit
import contextlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import agent_runners as ar
import bootstrap
import cross_check as cc
import cross_check_final as ccf
import cross_check_launch as ccl
import cross_check_prompts as ccp
import cross_check_runner as ccr
import cross_check_worktree as ccw
import run_usage

# Runs in these tests must not reach the real Fleet panel's folder; the stand-in goes when the tests end.
os.environ['FLEET_HOME'] = tempfile.mkdtemp(prefix='fleet-')
atexit.register(shutil.rmtree, os.environ['FLEET_HOME'], ignore_errors=True)

def external_agents():
    """The shipped config/agents.json with review steps that start at external agents, which these tests run on fakes;
    the shipped ones start at Claude Code (AgentsConfigTests checks them)."""
    agents = json.loads((cc.ROOT / 'templates/agents.json').read_text())
    steps = agents['steps']
    steps['parallel.review'] = {'agent': 'codex', 'fallbacks': ['antigravity', 'opencode']}
    steps['parallel.review-low'] = steps.pop('parallel.review-fixup')
    steps['parallel.review-2'] = {'agent': 'antigravity', 'fallbacks': ['opencode']}
    steps[cc.REVIEW_STEP] = {'agent': 'codex', 'fallbacks': ['antigravity', 'subagent:ap-reviewer']}
    return agents


FAKE = r'''#!PYTHON
import json, sys
from pathlib import Path
here = Path(__file__).resolve().parent
name = Path(sys.argv[0]).name
if sys.argv[1:] == ['--version']:
    print((here / 'version').read_text() if (here / 'version').exists() else f'{name} 9.9.9 (fake)'); sys.exit(0)
if sys.argv[-1:] == ['--help']:
    print('--permission-mode --allowedTools --output-format --model --effort --sandbox --ignore-rules --ignore-user-config '
          '--ephemeral'); sys.exit(0)
if sys.argv[1:] == ['auth', 'list']:
    print('0 credentials'); sys.exit(0)
if sys.argv[1:] in (['auth', 'status'], ['login', 'status']):
    logged_in = not (here / 'logged-out').exists()
    if name == 'claude':
        ends = (here / 'login-expires').read_text() if (here / 'login-expires').exists() else None
        print(json.dumps({'loggedIn': logged_in, **({'loginExpiresAt': ends} if ends else {})}))
        sys.exit(0 if logged_in else 1)
    print('Logged in using ChatGPT' if logged_in else 'Not logged in'); sys.exit(0 if logged_in else 1)
if name == 'opencode' and sys.argv[1:2] == ['models']:
    # As `opencode models` lists them; the file models replaces the list, models-broken makes it fail.
    if (here / 'models-broken').exists():
        print('database is locked', file=sys.stderr); sys.exit(1)
    print((here / 'models').read_text() if (here / 'models').exists() else
          'ollama/qwen3.5:2b\nopencode/a-free\nopencode/paid\nopencode/b-free', end='\n'); sys.exit(0)
# The session a run continues (each client's flag), and whether this client lost its sessions.
flag = {'claude': '--resume', 'codex': 'resume', 'opencode': '--session', 'agy': '--conversation'}[name]
resumed = sys.argv[sys.argv.index(flag) + 1] if flag in sys.argv else None
lost = (here / f'lost-{name}').exists()
if sys.argv[1:3] == ['session', 'export']:
    if (here / 'export-broken').exists():
        print('database is locked', file=sys.stderr); sys.exit(1)
    if lost:
        print(f'Session not found: {sys.argv[-1]}', file=sys.stderr); sys.exit(1)
    # As OpenCode 2.5.1: the folder the session began in; export-location reports another one ('' none).
    home = here / 'export-location' if (here / 'export-location').exists() else here / f'home-{sys.argv[-1]}'
    found = home.read_text() if home.exists() else ''
    print(json.dumps({'info': {'id': sys.argv[-1], 'location': {'directory': found}}} if found else {})); sys.exit(0)
stdin = sys.stdin.read()
import os, time
if name == 'opencode':
    stdin = Path(sys.argv[sys.argv.index('--file') + 1]).read_text()
with (here / 'calls.log').open('a') as log:
    log.write(json.dumps({'name': name, 'pid': os.getpid(), 'argv': sys.argv[1:], 'cwd': os.getcwd(), 'stdin': stdin,
                          'seen': sorted(p.name for p in Path.cwd().iterdir()),
                          'env': {k: os.environ.get(k) for k in ('OPENCODE_CONFIG_CONTENT', 'XDG_CONFIG_HOME', 'OPENCODE_DISABLE_CLAUDE_CODE',
                                                    'OPENCODE_DISABLE_PROJECT_CONFIG', 'OPENCODE_DISABLE_AUTOUPDATE')}}) + '\n')
if resumed and lost:
    # The content of lost-NAME is the client's stdout then (agy's real one is a result event with zero usage).
    print((here / f'lost-{name}').read_text(), end='')
    print(f'error: conversation "{resumed}" not found' if name == 'agy' else
          f'No conversation found with session ID: {resumed}', file=sys.stderr); sys.exit(1)
session = resumed or f"{name}-{len((here / 'calls.log').read_text().splitlines())}"
if name == 'opencode':
    # OpenCode 2.5.1 continues a session only while the folder it began in exists.
    home = here / f'home-{session}'
    if not resumed:
        home.write_text(os.getcwd())
    elif not Path(home.read_text()).is_dir():
        print(json.dumps({'type': 'error', 'sessionID': '', 'error': {'type': 'unknown',
                          'message': f'Location not found: {home.read_text()}'}})); sys.exit(1)
# Claude Code's cost, Codex's and agy's usage are the session's totals: each answered turn of the session so far.
counter = here / f'turns-{session}'
try:
    turns = int(counter.read_text()) + 1
except (FileNotFoundError, ValueError):  # left empty by a run stopped while writing
    turns = 1
# One file per client: both run at the same time.
steps = json.loads((here / f'behavior-{name}.json').read_text())
# The last step repeats; the file is left alone then, so runs at once never read it half written.
if len(steps) > 1:
    step = steps.pop(0)
    tmp = here / f'behavior-{name}.json.{os.getpid()}.tmp'  # atomic, like the turn counter below
    tmp.write_text(json.dumps(steps))
    os.replace(tmp, here / f'behavior-{name}.json')
else:
    step = steps[0]
if step == 'limit':
    print("You've hit your usage limit. Try again in 1 minute.", file=sys.stderr); sys.exit(1)
if step.startswith('limit-'):
    # A limit that resets in that many seconds.
    print(f"You've hit your usage limit. Try again in {step[6:]} seconds.", file=sys.stderr); sys.exit(1)
if step == 'free-limit':
    # As OpenCode 2.3.2 reports the free limit: an error event of the session it started.
    print(json.dumps({'type': 'error', 'sessionID': session, 'error': {'type': 'provider.free-limit',
                      'message': 'Free usage limit reached.', 'status': 429}})); sys.exit(1)
if step == 'model':
    print('ERROR: {"error":{"message":"The model is not supported","code":"model_not_found"}}', file=sys.stderr)
    sys.exit(1)
if step == 'fail':
    print('boom', file=sys.stderr); sys.exit(2)
if step == 'fail-after-codex-turn-2':
    # Fails only once a Codex session has counted its second turn, so the run that stop() ends after this failure
    # has always answered (on a slow machine Codex was still running and the test counted 100 instead of 200).
    end = time.time() + 10
    while time.time() < end and not any(p.read_text() == '2' for p in here.glob('turns-codex-*')):
        time.sleep(0.05)
    print('boom', file=sys.stderr); sys.exit(2)
if step == 'auth':
    print('Error: not logged in', file=sys.stderr); sys.exit(1)
if step == 'sleep':
    time.sleep(30)
if step == 'budget':
    print(json.dumps({'type': 'result', 'subtype': 'error_max_budget_usd', 'is_error': True, 'result': None,
                      'errors': ['Reached maximum budget ($1.5)']})); sys.exit(1)
if name == 'agy' and step in ('refused-model', 'error0'):
    # As agy reports an error: a result event naming the conversation, with zero usage.
    error = 'Model unavailable: gemini-x' if step == 'refused-model' else 'the request failed'
    print(json.dumps({'event': 'result', 'result': {'conversation_id': session, 'status': 'ERROR', 'response': '',
                      'error': error, 'num_turns': 0, 'usage': {'input_tokens': 0, 'output_tokens': 0,
                      'cache_read_tokens': 0, 'total_tokens': 0}}})); sys.exit(1)
# Atomic, so a run stopped with SIGTERM never leaves the counter empty for the next one.
tmp = counter.with_name(f'{counter.name}.{os.getpid()}.tmp')
tmp.write_text(str(turns))
os.replace(tmp, counter)
counts ={'ok': (1, 1, 0), 'secret': (1, 1, 0), 'other-model': (1, 1, 0), 'agree': ([], [], ['C-04'])}.get(step)
text = f'# {name} answer ({step})\n'
if step == 'secret':
    text += 'Found GITHUB_TOKEN=ghp_' + 'a' * 36 + ' in the env file.\n'
if counts:
    text += '```cross-check-status\n' + json.dumps(dict(zip(('open', 'new', 'decisions'), counts))) + '\n```\n'
if step == 'findings':
    text += '**Findings: 1 blocking, 0 fix before deploy, 2 low**\n'
if step.startswith('answer:'):
    text += step[7:] + '\n'
if 'End of review.' in stdin and step != 'unfinished':
    text += '\nEnd of review.\n'  # a review that ran to its end
if name == 'agy':
    rule = json.loads(sys.argv[sys.argv.index('--settings') + 1])['permissions']['allow'][0]
    if step == 'write':
        (Path(rule[len('read_file('):-1]) / 'written.txt').write_text('x')
    if step == 'link':
        text = f"See [app.py](file://{rule[len('read_file('):-1]}/app.py#L1).\n" + text
    # As agy names its model: in the init event; other-model reports one it was not asked for.
    model = 'gemini-other' if step == 'other-model' else sys.argv[sys.argv.index('--model') + 1]
    print(json.dumps({'event': 'init', 'conversation_id': session, 'init': {'model': model}}))
    for index, state in ((1, 'ACTIVE'), (1, 'DONE'), (2, 'ACTIVE')):
        print(json.dumps({'event': 'step_update', 'step_update': {'step_index': index, 'state': state, 'step_type': 'tool'}}))
    result = {'conversation_id': session, 'status': 'SUCCESS', 'response': text, 'num_turns': 1,
              'usage': {'input_tokens': 900 * turns, 'output_tokens': 60 * turns, 'cache_read_tokens': 300 * turns, 'total_tokens': 960 * turns}}
    if step == 'denied':
        result.update(response='', denied_actions=[{'action': 'read_file'}])
    if step == 'error':
        result.update(status='ERROR', response='', error='the request failed')
    print(json.dumps({'event': 'result', 'result': result}))
elif name == 'opencode':
    if step == 'write':
        rules = json.loads(os.environ['OPENCODE_CONFIG_CONTENT'])['permission']['external_directory']
        (Path(next(k for k in rules if k != '*' and not k.endswith('/**'))) / 'written.txt').write_text('x')
    if step == 'error':
        print(json.dumps({'type': 'error', 'error': {'name': 'ProviderAuthError', 'data': {'message': 'invalid api key'}}}))
        sys.exit(0)
    for event in ({'type': 'step_start', 'part': {}}, {'type': 'text', 'part': {'text': 'Reading.'}},
                  {'type': 'tool_use', 'part': {'tool': 'read', 'state': {'status': 'completed', 'input': {'filePath': 'x'}}}},
                  {'type': 'step_finish', 'part': {'cost': 0.01, 'tokens': {'input': 500, 'output': 20, 'cache': {'read': 100}}}},
                  {'type': 'step_start', 'part': {}}, {'type': 'text', 'part': {'text': text}},
                  {'type': 'step_finish', 'part': {'cost': 0.02, 'tokens': {'input': 700, 'output': 40, 'reasoning': 5}}}):
        print(json.dumps({**event, 'sessionID': session}))
elif '-o' in sys.argv and '--json' in sys.argv:
    print(json.dumps({'type': 'thread.started', 'thread_id': session}))
    for command in ('ls', 'pwd'):
        print(json.dumps({'type': 'item.started', 'item': {'type': 'command_execution', 'command': command}}))
    print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 1200 * turns, 'cached_input_tokens': 1000 * turns,
                                                          'cache_write_input_tokens': 100 * turns, 'output_tokens': 34 * turns,
                                                          'reasoning_output_tokens': 10}}))
    print('tokens used\n234', file=sys.stderr)
    Path(sys.argv[sys.argv.index('-o') + 1]).write_text(text)
elif '-o' in sys.argv:
    print('exec\n/bin/bash -lc ls\nexec\n/bin/bash -lc pwd\ntokens used\n1,234', file=sys.stderr)
    Path(sys.argv[sys.argv.index('-o') + 1]).write_text(text)
elif 'json' in sys.argv:
    print(json.dumps({'type': 'result', 'session_id': session, 'result': text, 'num_turns': 3, 'total_cost_usd': 0.25 * turns,
                      'usage': {'input_tokens': 100, 'output_tokens': 20, 'cache_read_input_tokens': 400}}))
else:
    print(text)
'''


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=T', '-c', 'user.email=t@example.com', *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class CrossCheckTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo = base / 'proj'
        self.repo.mkdir()
        git(self.repo, 'init', '-q', '-b', 'main')
        (self.repo / 'app.py').write_text('print(1)\n')
        (self.repo / '.gitignore').write_text('reports/cross-check/*/*\n!reports/cross-check/*/final-result.md\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'first')
        self.sha = git(self.repo, 'rev-parse', 'HEAD')
        self.bin = base / 'bin'
        self.bin.mkdir()
        for name in ('claude', 'codex', 'agy', 'opencode'):
            path = self.bin / name
            path.write_text(FAKE.replace('PYTHON', sys.executable))
            path.chmod(0o755)
        self.behave()
        # Only the fakes, Git and Python: a real claude or codex on PATH must not answer.
        tools = {str(Path(sys.executable).parent), str(Path(subprocess.run(['which', 'git'], capture_output=True,
                                                                              text=True).stdout.strip()).parent)}
        self.env = patch.dict(os.environ, {'PATH': ':'.join([str(self.bin), *sorted(tools)]),
                                           'CODEX_HOME': str(Path(self.tmp.name) / 'codex-home')})
        self.env.start()
        self.config = json.loads((cc.ROOT / 'templates/cross-check.json').read_text())
        self.config.update(env_allowlist=['PATH', 'HOME'], timeout_seconds=60)
        self.slept = []

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def behave(self, **steps):
        for name in ('claude', 'codex', 'agy', 'opencode'):
            (self.bin / f'behavior-{name}.json').write_text(json.dumps(steps.get(name, ['ok'])))

    def calls(self, name=None):
        path = self.bin / 'calls.log'
        found = [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []
        return [c for c in found if name is None or c['name'] == name]

    def start(self, task='Провери импортите', **kwargs):
        kwargs.setdefault('now', datetime(2026, 11, 11, 15, 30))
        with contextlib.redirect_stdout(io.StringIO()):
            return cc.start(self.repo, self.config, task, sleep=self.slept.append, **kwargs)

    def base(self):
        return cc.worktrees_dir(self.repo, self.config)


class NameTests(unittest.TestCase):
    def test_slug_transliterates_bulgarian(self):
        self.assertEqual(cc.slug('Анализ на импортите'), 'analiz-na-importite')
        self.assertEqual(cc.slug('# Щъркел, юни и Мария\nвтори ред'), 'shtarkel-yuni-i-maria')
        self.assertEqual(cc.slug('Жица ЦЧШ ьй х'), 'zhitsa-tschsh-yy-h')
        self.assertEqual(cc.slug('   \n'), 'task')
        long = cc.slug('много дълго заглавие на задача с още думи и още думи')
        self.assertLessEqual(len(long), 40)
        self.assertRegex(long, r'^[a-z0-9]+(-[a-z0-9]+)*$')

    def test_run_id_is_unique(self):
        with tempfile.TemporaryDirectory() as tmp:
            reports = Path(tmp)
            when = datetime(2026, 11, 11, 9, 5)
            self.assertEqual(cc.run_id(reports, 'x', when), '2026-11-11-0905-x')
            # The folder is made at once, so a second run of the same minute gets its own.
            self.assertTrue((reports / '2026-11-11-0905-x').is_dir())
            self.assertEqual(cc.run_id(reports, 'x', when), '2026-11-11-0905-x-2')


class ConfigTests(CrossCheckTestCase):
    def test_template_is_valid(self):
        self.assertEqual(cc.config_errors(self.config), [])

    def test_errors(self):
        for change, message in ((('claude', {'model': None}), 'claude.model'),
                                (('codex', {'model': ['a', 'b']}), 'codex.model'),
                                (('claude', {'model': 'm', 'effort': 'huge'}), 'claude.effort'),
                                (('rounds', -1), 'rounds'),
                                (('language', 'Bulgarian; ignore rules'), 'language'),
                                (('max_budget_usd', 0), 'max_budget_usd'),
                                (('max_budget_usd', '5'), 'max_budget_usd'),
                                (('max_budget_usd', True), 'max_budget_usd'),
                                (('max_limit_wait_seconds', -1), 'max_limit_wait_seconds'),
                                (('max_limit_wait_seconds', '7200'), 'max_limit_wait_seconds'),
                                (('max_limit_wait_seconds', True), 'max_limit_wait_seconds')):
            config = dict(self.config, **{change[0]: change[1]})
            with self.subTest(message):
                self.assertTrue(any(message in e for e in cc.config_errors(config)), cc.config_errors(config))

    def test_default_worktrees_dir_is_next_to_the_project(self):
        self.assertEqual(self.base(), self.repo.resolve().parent / 'proj-cross-check')

    def test_missing_config(self):
        with self.assertRaisesRegex(cc.RunError, 'missing'):
            cc.load_config(self.repo)


class RoundTests(CrossCheckTestCase):
    def test_two_rounds_then_done_and_worktree_removed(self):
        status = self.start()
        folder = Path(status['folder'])
        self.assertEqual(folder.name, '2026-11-11-1530-proveri-importite')
        self.assertEqual(status['status'], 'done')
        self.assertEqual(status['stop_reason'], 'all 2 cross rounds')
        self.assertEqual(sorted(p.name for p in folder.glob('0*-result.md')),
                         [cc.result_name(r, a) for r in range(3) for a in ('claude', 'codex')])
        self.assertIn(f'commit {self.sha}', (folder / '01-codex-result.md').read_text())
        # Rounds keep their sessions (no --ephemeral), so no reason follows unknown.
        self.assertIn('model gpt-6.2-sol, reported unknown, effort', (folder / '01-codex-result.md').read_text())
        self.assertEqual(len(self.calls()), 6)
        self.assertFalse(self.base().exists())
        self.assertEqual(len(cc.listed_worktrees(self.repo)), 1)
        # The agents ran in the worktree of the commit, read-only.
        claude, codex = self.calls('claude')[0], self.calls('codex')[0]
        self.assertEqual(Path(claude['cwd']).parent, self.base())
        self.assertIn('Read', claude['argv'])
        self.assertNotIn('Bash', ' '.join(claude['argv']))
        self.assertEqual(claude['argv'][claude['argv'].index('--model') + 1], 'opus')
        self.assertIn('read-only', codex['argv'])
        self.assertEqual(codex['argv'][codex['argv'].index('-m') + 1], 'gpt-6.2-sol')
        self.assertIn('model_reasoning_effort=medium', codex['argv'])
        self.assertEqual(claude['argv'][claude['argv'].index('--effort') + 1], 'medium')
        # Only final-result.md would be kept in Git.
        self.assertEqual(git(self.repo, 'status', '--porcelain'), '')

    def test_round_prompts_carry_both_answers_as_data(self):
        # A new session each round, as before reuse_sessions: the full prompt every time.
        self.config['reuse_sessions'] = False
        self.start()
        round1 = self.calls('claude')[1]['stdin']
        self.assertIn('<your-previous-answer>\n<!-- cross-check', round1)
        self.assertIn('# claude answer', round1)
        self.assertIn('<other-answer agent="Codex">', round1)
        self.assertIn('# codex answer', round1)
        self.assertIn('Провери импортите', self.calls('codex')[0]['stdin'])
        self.assertIn('C-01', self.calls('claude')[0]['stdin'])
        self.assertIn('X-01', self.calls('codex')[0]['stdin'])
        # The results are in English unless language names another, whatever the task's language.
        self.assertIn('Write in English.', self.calls('codex')[0]['stdin'])

    def test_early_stop_when_both_agree(self):
        self.behave(claude=['ok', 'agree'], codex=['ok', 'agree'])
        status = self.start()
        self.assertEqual(status['stop_reason'], 'no dispute after round 1')
        self.assertEqual(status['completed_round'], 1)
        self.assertEqual(len(self.calls()), 4)

    def test_one_side_agreeing_does_not_stop(self):
        self.behave(claude=['ok', 'agree'], codex=['ok'])
        self.assertEqual(self.start()['completed_round'], 2)

    def test_rounds_zero_and_more(self):
        self.assertEqual(self.start(max_rounds=0)['stop_reason'], 'round 0 only')
        self.assertEqual(len(self.calls()), 2)
        status = self.start(max_rounds=3)
        self.assertEqual(status['completed_round'], 3)
        self.assertTrue(status['folder'].endswith('-proveri-importite-2'))

    def test_missing_block_gets_one_more_run_then_fails(self):
        self.behave(claude=['noblock', 'ok'], codex=['ok'])
        self.assertEqual(self.start(max_rounds=0)['status'], 'done')
        self.assertIn('without a valid cross-check-status block', self.calls('claude')[1]['stdin'])
        self.behave(claude=['noblock'], codex=['ok'])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'failed')
        self.assertIn('no cross-check-status block twice', status['error'])
        self.assertFalse(self.base().exists())

    def test_claude_gets_only_read_tools_and_the_budget(self):
        self.config['max_budget_usd'] = None  # null: no cap (the template's default is 10)
        self.start(max_rounds=0)
        argv = self.calls('claude')[0]['argv']
        self.assertEqual(argv[argv.index('--tools') + 1], 'Read,Glob,Grep')
        self.assertIn('--strict-mcp-config', argv)
        self.assertNotIn('--max-budget-usd', argv)
        self.assertNotIn('--tools', self.calls('codex')[0]['argv'])
        self.config['max_budget_usd'] = 1.5
        self.behave(claude=['ok', 'budget'], codex=['ok'])
        status = self.start(max_rounds=1)
        argv = self.calls('claude')[-1]['argv']
        self.assertEqual(argv[argv.index('--max-budget-usd') + 1], '1.5')
        self.assertEqual(status['status'], 'failed')
        self.assertIn('claude, round 1: reached max_budget_usd ($1.5)', status['error'])

    def test_limit_waits_then_continues(self):
        self.behave(claude=['limit', 'ok'], codex=['ok'])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'done')
        self.assertEqual(self.slept, [120])
        self.assertEqual(status.get('waiting'), {})

    def test_the_settings_say_how_often_a_run_waits_for_a_limit(self):
        self.config['limit_waits'] = 1
        self.behave(claude=['limit', 'limit', 'ok'], codex=['ok'])
        self.assertEqual(self.start(max_rounds=0)['status'], 'failed')
        self.assertEqual(self.slept, [120])
        for key in ('limit_waits', 'limit_wait_seconds'):
            for bad in (-1, True, '5'):
                self.assertIn(f'{key} is a whole number from 0', cc.config_errors({**self.config, key: bad}))
            self.config.pop(key)
        self.assertEqual(cc.config_errors(self.config), [])  # a file from before the settings

    def test_a_limit_that_resets_past_the_cap_fails_the_run_for_resume(self):
        self.assertEqual(self.config['max_limit_wait_seconds'], 7200)
        # The fake's limit resets in a minute: a wait of 120 s each time; the second would pass the cap of 200 s.
        self.config['max_limit_wait_seconds'] = 200
        self.behave(claude=['limit', 'limit', 'ok'], codex=['ok'])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'failed')
        self.assertEqual(self.slept, [120])
        self.assertIn('claude, round 0: its usage limit resets at', status['error'])
        self.assertIn('would pass max_limit_wait_seconds (200) of config/cross-check.json', status['error'])
        self.assertIn(f"run resume {status['run']} after the reset", status['error'])
        self.assertEqual(status.get('waiting'), {})
        # A project file from before the setting waits as before, up to the default.
        del self.config['max_limit_wait_seconds']
        self.assertEqual(cc.config_errors(self.config), [])
        self.behave(claude=['limit', 'ok'], codex=['ok'])
        self.assertEqual(self.start(max_rounds=0)['status'], 'done')

    def test_round_results_mask_credentials_an_agent_quotes(self):
        self.behave(claude=['secret'], codex=['secret'])
        folder = Path(self.start(max_rounds=0)['folder'])
        for name in ('00-claude-result.md', '00-codex-result.md'):
            text = (folder / name).read_text()
            self.assertIn('Found GITHUB_TOKEN=', text)
            self.assertNotIn('ghp_' + 'a' * 36, text)

    def test_effort_of_the_run_for_both_agents(self):
        status = self.start(max_rounds=0, efforts={'claude': 'xhigh', 'codex': 'xhigh'})
        claude, codex = self.calls('claude')[0], self.calls('codex')[0]
        self.assertEqual(claude['argv'][claude['argv'].index('--effort') + 1], 'xhigh')
        self.assertIn('model_reasoning_effort=xhigh', codex['argv'])
        self.assertEqual(cc.read_status(Path(status['folder']))['claude']['effort'], 'xhigh')
        self.assertIn('effort xhigh', (Path(status['folder']) / '00-codex-result.md').read_text())

    def test_each_agent_gets_its_own_effort(self):
        status = self.start(max_rounds=0, efforts={'claude': 'max', 'codex': 'low'})
        claude, codex = self.calls('claude')[0], self.calls('codex')[0]
        self.assertEqual(claude['argv'][claude['argv'].index('--effort') + 1], 'max')
        self.assertIn('model_reasoning_effort=low', codex['argv'])
        # An agent left out keeps the settings' effort.
        status = self.start(max_rounds=0, efforts={'claude': None, 'codex': 'high'})
        self.assertEqual(cc.read_status(Path(status['folder']))['claude']['effort'], 'medium')
        self.assertEqual(cc.read_status(Path(status['folder']))['codex']['effort'], 'high')

    def test_an_effort_a_client_does_not_take_is_refused_before_the_run(self):
        for effort in ('huge', 'max', 'minimal'):
            with self.assertRaisesRegex(cc.RunError, 'effort'):
                self.start(efforts={'claude': effort, 'codex': effort})
        # Each agent's effort is checked against its own client: Claude Code takes max, Codex does not.
        with self.assertRaisesRegex(cc.RunError, '^codex effort'):
            self.start(efforts={'claude': 'max', 'codex': 'max'})
        self.assertFalse(cc.reports_dir(self.repo, self.config).exists())
        self.assertEqual(self.calls(), [])

    def test_a_side_that_fails_stops_the_other(self):
        self.behave(claude=['sleep'], codex=['fail'])
        begun = datetime.now()
        status = self.start(max_rounds=0)
        self.assertLess((datetime.now() - begun).total_seconds(), 20)   # claude sleeps for 30 seconds
        self.assertEqual(status['status'], 'failed')
        self.assertIn('codex, round 0', status['error'])

    def test_refused_model_fails_without_fallback_and_resume_continues(self):
        self.behave(claude=['ok', 'model', 'ok'], codex=['ok'])
        status = self.start(efforts={'claude': 'xhigh', 'codex': 'xhigh'})
        self.assertEqual(status['status'], 'failed')
        self.assertIn('claude, round 1', status['error'])
        self.assertEqual(status['completed_round'], 0)
        self.assertFalse(self.base().exists())
        models = {c['argv'][c['argv'].index('--model') + 1] for c in self.calls('claude')}
        self.assertEqual(models, {'opus'})
        self.assertFalse((Path(status['folder']) / '01-codex-result.md').exists())
        before = len(self.calls())
        status = cc.resume(self.repo, self.config, status['run'], sleep=self.slept.append)
        self.assertEqual((status['status'], status['completed_round']), ('done', 2))
        self.assertEqual(len(self.calls()) - before, 4)
        # The resumed rounds keep the run's effort, not the settings' high.
        self.assertEqual({c['argv'][c['argv'].index('--effort') + 1] for c in self.calls('claude')}, {'xhigh'})
        self.assertFalse(self.base().exists())

    def test_resume_refuses_a_live_run(self):
        status = self.start(max_rounds=0)
        self.assertIsNone(cc.read_status(Path(status['folder']))['pid'])
        cc.write_status(Path(status['folder']), {**status, 'status': 'running', 'pid': os.getpid()})
        with self.assertRaisesRegex(cc.RunError, 'still running'):
            cc.resume(self.repo, self.config, status['run'])

    def test_a_reused_pid_is_not_the_run(self):
        status = self.start(max_rounds=0)
        self.assertIsNone(cc.read_status(Path(status['folder']))['pid_started'])
        started = cc.process_started(os.getpid())
        self.assertIsInstance(started, int)
        running = {**status, 'status': 'running', 'pid': os.getpid()}
        self.assertTrue(cc.alive({**running, 'pid_started': started}))
        # status.json from before the start time was kept, or a system without /proc: the pid alone decides.
        self.assertTrue(cc.alive({**running, 'pid_started': None}))
        # Another process got the run's pid after it ended (a reboot, a crash).
        cc.write_status(Path(status['folder']), {**running, 'pid_started': started - 1})
        self.assertEqual(cc.resume(self.repo, self.config, status['run'])['status'], 'done')
        self.assertIsNone(cc.read_status(Path(status['folder']))['pid_started'])

    def test_a_pid_that_names_no_single_process_is_not_alive(self):
        # 0 and negative pids name process groups, True is an int to Python, 2**31 overflows kill(2)'s pid_t.
        for pid in (0, -1, True, 2 ** 31, 2 ** 64):
            self.assertFalse(cc.alive({'status': 'running', 'pid': pid}), pid)
        reports = cc.reports_dir(self.repo, self.config)
        for run, pid in (('2026-12-01-1000-huge', 2 ** 31), ('2026-12-02-1000-zero', 0)):
            (reports / run).mkdir(parents=True)
            cc.write_status(reports / run, {'run': run, 'status': 'starting', 'pid': pid})
        self.assertEqual([s['run'] for s in cc.pending(self.repo, self.config)],
                         ['2026-12-01-1000-huge', '2026-12-02-1000-zero'])

    def test_two_runs_at_once_keep_apart(self):
        from concurrent.futures import ThreadPoolExecutor
        when = datetime(2026, 11, 11, 15, 30)
        with contextlib.redirect_stdout(io.StringIO()), ThreadPoolExecutor(2) as pool:
            done = list(pool.map(lambda _: cc.start(self.repo, self.config, 'Провери импортите', max_rounds=0,
                                                    now=when, sleep=self.slept.append), range(2)))
        self.assertEqual({s['status'] for s in done}, {'done'})
        self.assertEqual(sorted(s['run'] for s in done), ['2026-11-11-1530-proveri-importite',
                                                          '2026-11-11-1530-proveri-importite-2'])
        self.assertFalse(self.base().exists())

    def test_interruption_removes_the_worktree(self):
        with patch.object(cc.Runner, 'run', side_effect=KeyboardInterrupt):
            status = self.start()
        self.assertEqual(status['status'], 'interrupted')
        self.assertFalse(self.base().exists())
        self.assertEqual(cc.read_status(Path(status['folder']))['status'], 'interrupted')


    def failing_removal(self):
        """remove_worktree fails for a worktree that exists, as when Git or its lock refuses."""
        real = ccw.unlocked_remove_worktree

        def refuse(repo, base, path):
            if path.exists():
                raise cc.RunError('git worktree remove: busy')
            real(repo, base, path)
        return patch.object(ccw, 'unlocked_remove_worktree', refuse)

    def test_a_worktree_that_cannot_be_removed_does_not_replace_a_finished_run(self):
        handler = signal.getsignal(signal.SIGTERM)
        with self.failing_removal():
            status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'done')
        self.assertIs(signal.getsignal(signal.SIGTERM), handler)
        saved = cc.read_status(Path(status['folder']))
        self.assertEqual((saved['status'], saved['pid']), ('done', None))
        self.assertIn('git worktree remove: busy', ' '.join(saved['warnings']))
        self.assertEqual([p.name for p in cc.clean(self.repo, self.config)], [status['run']])

    def test_an_error_of_git_or_the_system_ends_the_run_as_failed(self):
        for number, error in enumerate((subprocess.CalledProcessError(128, ['git', 'status']), OSError(28, 'No space left'))):
            with self.subTest(error=error), patch.object(cc.Runner, 'run', side_effect=error):
                status = self.start(name=f'error-{number}')
                saved = cc.read_status(Path(status['folder']))
                self.assertEqual((saved['status'], saved['pid'], saved['current_round']), ('failed', None, None))
                self.assertIn(str(error), saved['error'])

    def test_an_unexpected_error_is_raised_and_leaves_no_running_status(self):
        with patch.object(cc.Runner, 'run', side_effect=ValueError('a defect')), self.assertRaisesRegex(ValueError, 'a defect'):
            self.start()
        saved = cc.read_status(cc.find_run(self.repo, self.config))
        self.assertEqual((saved['status'], saved['error']), ('failed', 'ValueError: a defect'))

    def test_a_stop_ends_the_wait_for_a_limit(self):
        runner = cc.Runner(self.repo, Path(self.tmp.name), self.config, {})
        waiting = threading.Thread(target=runner.sleep, args=(20,), daemon=True)
        waiting.start()
        runner.stop()
        waiting.join(5)
        self.assertFalse(waiting.is_alive())

    def test_a_resumed_run_forgets_the_wait_of_the_killed_one(self):
        status = self.start(max_rounds=0)
        cc.write_status(Path(status['folder']), {**status, 'status': 'running', 'completed_round': -1,
                                                 'waiting': {'claude': '2026-11-11T16:00:00'}})
        status = cc.resume(self.repo, self.config, status['run'], sleep=self.slept.append)
        self.assertEqual(status['status'], 'done')
        self.assertNotIn('waiting: ', cc.summary(status))


class SessionTests(CrossCheckTestCase):
    """reuse_sessions: round 0 records each agent's session, rounds 1..N continue it with only the round's instructions
    and the other agent's answer, and the restrictions of a new run."""
    def test_round_0_records_the_sessions_and_later_rounds_continue_them_read_only(self):
        status = self.start(max_rounds=2)
        self.assertEqual((status['status'], status['reuse_sessions']), ('done', True))
        claude, codex = self.calls('claude'), self.calls('codex')
        self.assertEqual(status['sessions'], {'claude': next(c['argv'][c['argv'].index('--resume') + 1] for c in claude[1:]),
                                              'codex': codex[1]['argv'][codex[1]['argv'].index('resume') + 1]})
        self.assertNotIn('--resume', claude[0]['argv'])
        self.assertNotIn('resume', codex[0]['argv'])
        # Codex keeps its session (no --ephemeral) to continue it.
        self.assertNotIn('--ephemeral', codex[0]['argv'])
        for call in claude[1:]:
            argv = call['argv']
            self.assertEqual(argv[argv.index('--resume') + 1], status['sessions']['claude'])
            self.assertEqual(argv[argv.index('--tools') + 1], 'Read,Glob,Grep')
            self.assertEqual(argv[argv.index('--permission-mode') + 1], 'dontAsk')
            self.assertIn('--strict-mcp-config', argv)
            self.assertEqual(Path(call['cwd']), Path(claude[0]['cwd']))
        for call in codex[1:]:
            argv = call['argv']
            self.assertEqual(argv[argv.index('-s') + 1], 'read-only')
            self.assertEqual(argv[argv.index('-C') + 1], codex[0]['argv'][codex[0]['argv'].index('-C') + 1])
            for option in ('--ignore-rules', '--ignore-user-config', 'features.apps=false'):
                self.assertIn(option, argv)
            # The options of exec come before resume, which takes the session and the prompt on stdin.
            self.assertEqual(argv[-3:], ['resume', status['sessions']['codex'], '-'])
        # A continued session gets the round's instructions and the other's answer, not the task or its own answer.
        round1 = claude[1]['stdin']
        self.assertNotIn('Провери импортите', round1)
        self.assertNotIn('<your-previous-answer>', round1)
        self.assertNotIn('{{', round1)
        self.assertRegex(round1, r'(?s)<other-answer agent="Codex">.*# codex answer')
        self.assertIn('cross-check-status', round1)
        self.assertIn('Провери импортите', claude[0]['stdin'])
        # Each resumed round reports its own tokens and cost, marked as resumed: the clients report the session's
        # totals (the fake as they do), so the previous run's are taken off.
        kinds = ('tokens', 'cost_usd', 'input_tokens', 'cache_read_tokens', 'cache_write_tokens', 'output_tokens')
        for round_no in ('1', '2'):
            for agent in ('claude', 'codex'):
                used = status['usage'][round_no][agent]
                self.assertEqual(used['resumed'], 1)
                self.assertEqual({k: used.get(k) for k in kinds},
                                 {k: status['usage']['0'][agent].get(k) for k in kinds}, (round_no, agent))
        self.assertEqual(status['usage']['2']['claude']['cost_usd'], 0.25)
        self.assertEqual(status['session_usage']['codex']['input_tokens'], 3 * 100)
        self.assertNotIn('resumed', status['usage']['0']['claude'])

    def test_reuse_sessions_false_runs_as_before(self):
        self.config['reuse_sessions'] = False
        status = self.start(max_rounds=2)
        self.assertEqual((status['status'], status['reuse_sessions']), ('done', False))
        self.assertNotIn('sessions', status)
        self.assertFalse(any('--resume' in c['argv'] for c in self.calls('claude')))
        self.assertTrue(all('--ephemeral' in c['argv'] and 'resume' not in c['argv'] for c in self.calls('codex')))
        records = [row for row in run_usage.read_records(self.repo) if row['client'] == 'codex']
        self.assertEqual(len(records), len(self.calls('codex')))
        self.assertTrue(all('session' in row and row.get('role') == 'cross-check' for row in records))
        self.assertIn('<your-previous-answer>', self.calls('claude')[1]['stdin'])
        self.assertIn('Провери импортите', self.calls('codex')[2]['stdin'])
        self.assertNotIn('resumed', status['usage']['1']['claude'])

    def test_the_setting_is_checked(self):
        self.config['reuse_sessions'] = 'yes'
        self.assertIn('reuse_sessions is true or false', cc.config_errors(self.config))

    def test_a_lost_session_gives_way_to_a_new_one_with_the_full_prompt(self):
        (self.bin / 'lost-claude').write_text('')
        status = self.start(max_rounds=2)
        self.assertEqual(status['status'], 'done')
        self.assertEqual([(m['agent'], m['round']) for m in status['session_fallback']], [('claude', 1), ('claude', 2)])
        self.assertIn('No conversation found', status['session_fallback'][0]['why'])
        claude = self.calls('claude')
        # Round 0, then in each round a failed resume and a new session with the full prompt.
        self.assertEqual(len(claude), 5)
        self.assertIn('--resume', claude[1]['argv'])
        self.assertNotIn('--resume', claude[2]['argv'])
        self.assertIn('Провери импортите', claude[2]['stdin'])
        self.assertIn('<your-previous-answer>', claude[2]['stdin'])
        self.assertEqual(status['usage']['1']['claude']['runs'], 2)
        # The round was answered by the new session, not a continued one.
        self.assertNotIn('resumed', status['usage']['1']['claude'])
        self.assertIn('session: claude started a new session in round 1; why: claude exited 1', cc.summary(status))
        # The log the note cites keeps the failed attempt; the new session's run has a log of its own.
        cited = Path(re.search(r'\(log (.+)\)$', status['session_fallback'][0]['why'])[1])
        self.assertIn('No conversation found', cited.read_text())
        self.assertEqual(len(list(cited.parent.glob('01-claude*.log'))), 2)
        # Codex kept its session.
        self.assertIn('resume', self.calls('codex')[2]['argv'])

    def test_another_error_of_a_continued_session_fails_as_before(self):
        self.behave(claude=['ok', 'fail'])
        status = self.start(max_rounds=1)
        self.assertEqual((status['status'], status.get('session_fallback')), ('failed', None))
        self.assertIn('claude exited 2', status['error'])

    def test_a_missing_block_is_asked_again_in_the_same_session(self):
        self.behave(claude=['noblock', 'ok'])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'done')
        first, again = self.calls('claude')
        self.assertEqual(again['argv'][again['argv'].index('--resume') + 1], status['sessions']['claude'])
        self.assertTrue(again['stdin'].startswith('Your previous answer ended without a valid cross-check-status block'))

    def test_resume_continues_the_recorded_sessions(self):
        self.behave(claude=['ok', 'ok', 'fail', 'ok'])
        status = self.start(max_rounds=2)
        self.assertEqual((status['status'], status['completed_round']), ('failed', 1))
        sessions = dict(status['sessions'])
        # The failed round stops codex with SIGTERM without waiting (Runner.stop), so its turn counter can be left
        # empty; under load that made this test flaky. Leave it empty on purpose: the fake must survive it.
        (self.bin / f"turns-{sessions['codex']}").write_text('')
        with contextlib.redirect_stdout(io.StringIO()):
            status = cc.resume(self.repo, self.config, status['run'], sleep=self.slept.append)
        self.assertEqual(status['status'], 'done')
        last = self.calls('claude')[-1]['argv']
        self.assertEqual(last[last.index('--resume') + 1], sessions['claude'])
        last = self.calls('codex')[-1]['argv']
        self.assertEqual(last[-3:], ['resume', sessions['codex'], '-'])

    def test_opencode_and_antigravity_continue_apart_with_the_same_restrictions(self):
        self.config.update(second='opencode', fallbacks=[], opencode={'model': 'opencode/free', 'effort': None})
        status = self.start(max_rounds=1)
        self.assertEqual(status['status'], 'done')
        first, later = self.calls('opencode')
        self.assertEqual(later['argv'][later['argv'].index('--session') + 1], status['sessions']['opencode'])
        self.assertNotIn('--session', first['argv'])
        self.assertEqual(later['env']['OPENCODE_CONFIG_CONTENT'], first['env']['OPENCODE_CONFIG_CONTENT'])
        self.assertEqual(later['seen'], ['prompt.md'])
        self.assertNotIn('Провери импортите', later['stdin'])
        self.config.update(second='antigravity')
        status = self.start(max_rounds=1)
        first, later = self.calls('agy')
        self.assertEqual(later['argv'][later['argv'].index('--conversation') + 1], status['sessions']['antigravity'])
        self.assertEqual(later['argv'][later['argv'].index('--settings') + 1],
                         first['argv'][first['argv'].index('--settings') + 1])
        self.assertEqual(status['usage']['1']['antigravity']['tokens'], status['usage']['0']['antigravity']['tokens'])
        # The file list is in the session already.
        self.assertNotIn('<files>', json.loads(later['stdin'])['message']['content'])
        self.assertIn('<files>', json.loads(first['stdin'])['message']['content'])

    def agy_run(self, **changes):
        self.config.update({'second': 'antigravity', 'fallbacks': [], **changes})

    def assert_round_usage(self, status, round_no, agent, tokens):
        used = status['usage'][round_no][agent]
        self.assertEqual((used['tokens'], used['input_tokens'], used['output_tokens'], used['cache_read_tokens']),
                         tuple(n * tokens for n in (1260, 900, 60, 300)), (round_no, agent, used))

    def test_a_lost_antigravity_session_counts_only_the_new_one(self):
        # agy's real answer for a session it does not have: a result event with its id and zero usage.
        fixture = json.loads((cc.ROOT / 'scripts/fixtures/client-output/antigravity-no-session.json').read_text())
        self.agy_run()
        (self.bin / 'lost-agy').write_text(fixture['stdout'])
        status = self.start(max_rounds=1)
        self.assertEqual(status['status'], 'done')
        self.assertEqual([(m['agent'], m['round']) for m in status['session_fallback']], [('antigravity', 1)])
        self.assert_round_usage(status, '0', 'antigravity', 1)
        self.assert_round_usage(status, '1', 'antigravity', 1)
        self.assertEqual(status['session_usage']['antigravity']['tokens'], 1260)

    def test_a_takeover_after_round_0_counts_the_failed_run_as_it_reported(self):
        self.agy_run(fallbacks=['opencode'], fallback_on=list(cc.TRIGGERS),
                     opencode={'model': 'opencode/free', 'effort': None})
        self.behave(agy=['ok', 'refused-model'])
        status = self.start(max_rounds=1)
        self.assertEqual((status['status'], status['agents']), ('done', ['claude', 'opencode']))
        self.assert_round_usage(status, '0', 'antigravity', 1)
        self.assert_round_usage(status, '1', 'antigravity', 0)
        self.assertNotIn('--session', self.calls('opencode')[0]['argv'])
        self.assertEqual(status['session_usage']['antigravity']['tokens'], 1260)

    def test_resume_after_another_error_counts_from_the_last_answered_run(self):
        self.agy_run()
        self.behave(agy=['ok', 'error0', 'ok'])
        status = self.start(max_rounds=1)
        self.assertEqual((status['status'], status['completed_round']), ('failed', 0))
        self.assertEqual(status['session_usage']['antigravity']['tokens'], 1260)
        with contextlib.redirect_stdout(io.StringIO()):
            status = cc.resume(self.repo, self.config, status['run'], sleep=self.slept.append)
        self.assertEqual(status['status'], 'done')
        self.assertIn('--conversation', self.calls('agy')[-1]['argv'])
        self.assert_round_usage(status, '1', 'antigravity', 1)

    def test_an_interrupted_round_neither_loses_nor_counts_twice(self):
        # Codex answers round 1 in its session, Claude Code fails: the round is not saved, so its usage is counted
        # when resume runs the round again, Codex's discarded run included.
        self.behave(claude=['ok', 'fail-after-codex-turn-2', 'ok'])
        status = self.start(max_rounds=1)
        self.assertEqual((status['status'], status['completed_round']), ('failed', 0))
        self.assertEqual(status['session_usage']['codex']['input_tokens'], 100)
        with contextlib.redirect_stdout(io.StringIO()):
            status = cc.resume(self.repo, self.config, status['run'], sleep=self.slept.append)
        self.assertEqual(status['status'], 'done')
        self.assertEqual(status['usage']['1']['codex']['input_tokens'], 200)
        self.assertEqual(status['session_usage']['codex']['input_tokens'], 300)
        self.assertEqual(sum(status['usage'][r]['codex']['input_tokens'] for r in ('0', '1')), 300)

    def test_an_opencode_lookup_that_fails_otherwise_keeps_the_session(self):
        self.config.update(second='opencode', fallbacks=[], opencode={'model': 'opencode/free', 'effort': None})
        (self.bin / 'export-broken').write_text('')
        status = self.start(max_rounds=1)
        self.assertEqual(status['status'], 'done')
        self.assertNotIn('session_fallback', status)
        # The folder the run that started the session recorded is made again.
        self.assertIn('--session', self.calls('opencode')[1]['argv'])
        self.assertEqual(self.calls('opencode')[1]['cwd'], self.calls('opencode')[0]['cwd'])

    def test_an_opencode_session_goes_on_in_the_folder_it_began_in(self):
        self.config.update(second='opencode', fallbacks=[], opencode={'model': 'opencode/free', 'effort': None})
        status = self.start(max_rounds=2)
        self.assertEqual(status['status'], 'done')
        self.assertNotIn('session_fallback', status)
        runs = self.calls('opencode')
        self.assertTrue(all('--session' in c['argv'] for c in runs[1:]))
        self.assertEqual({c['cwd'] for c in runs}, {runs[0]['cwd']})
        self.assertTrue(Path(runs[0]['cwd']).name.startswith(ccl.START_PREFIX))
        self.assertFalse(Path(runs[0]['cwd']).exists())

    def test_a_repeated_answer_goes_on_in_the_new_opencode_session_and_its_folder(self):
        # Round 0 starts the session; its answer lacks the block, so the reason alone goes to the same session.
        self.config.update(second='opencode', fallbacks=[], opencode={'model': 'opencode/free', 'effort': None})
        self.behave(opencode=['noblock', 'ok'])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'done')
        self.assertNotIn('session_fallback', status)
        first, again = self.calls('opencode')[:2]
        self.assertIn('--session', again['argv'])
        self.assertEqual(again['cwd'], first['cwd'])
        self.assertIn('without a valid cross-check-status block', again['stdin'])

    def test_an_inconclusive_lookup_keeps_the_folder_the_session_began_in(self):
        self.config.update(second='opencode', fallbacks=[], opencode={'model': 'opencode/free', 'effort': None})
        real = ar.opencode_session
        looked = []

        def flaky(*args, **kwargs):
            looked.append(args[0])
            return None if len(looked) == 2 else real(*args, **kwargs)
        with patch.object(ar, 'opencode_session', flaky):
            status = self.start(max_rounds=2)
        self.assertEqual(status['status'], 'done')
        self.assertNotIn('session_fallback', status)
        self.assertEqual(len({c['cwd'] for c in self.calls('opencode')}), 1)

    def test_a_folder_that_cannot_be_made_again_keeps_the_correction(self):
        self.config.update(second='opencode', fallbacks=[], opencode={'model': 'opencode/free', 'effort': None})
        self.behave(opencode=['noblock', 'ok'])
        with patch.object(ccr.Runner, 'home_of', lambda runner, agent, session: False if session else None):
            status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'done')
        self.assertIn('cannot be made again', status['session_fallback'][0]['why'])
        again = self.calls('opencode')[1]
        self.assertNotIn('--session', again['argv'])
        self.assertIn('without a valid cross-check-status block', again['stdin'])

    def fail_around_the_made_again_folder(self, after_the_run):
        """Fail before or after the second actual OpenCode call, and count removal of its recreated folder."""
        self.config.update(second='opencode', fallbacks=[], opencode={'model': 'opencode/free', 'effort': None})
        made, removed, failed = [], [], []
        real_home, real_state, real_rmtree = ccr.Runner.home_of, ccl.tree_state, shutil.rmtree

        def home_of(runner, agent, session):
            found = real_home(runner, agent, session)
            made.extend([found] if found else [])
            return found

        def tree_state(worktree):
            if made and not failed and (len(self.calls('opencode')) > 1) == after_the_run:
                failed.append(True)
                raise OSError('no worktree state')
            return real_state(worktree)

        def rmtree(path, *args, **kwargs):
            removed.extend([Path(path)] if Path(path) in made else [])
            return real_rmtree(path, *args, **kwargs)
        with patch.object(ccr.Runner, 'home_of', home_of), patch.object(ccl, 'tree_state', tree_state), \
                patch.object(shutil, 'rmtree', rmtree):
            status = self.start(max_rounds=1)
        self.assertEqual((status['status'], status['error']), ('failed', 'OSError: no worktree state'))
        self.assertEqual(len(self.calls('opencode')), 2 if after_the_run else 1)
        return made, removed

    def test_a_failure_before_the_run_removes_the_folder_made_again_once(self):
        made, removed = self.fail_around_the_made_again_folder(after_the_run=False)
        self.assertTrue(made and not made[0].exists())
        self.assertEqual(removed, made)

    def test_a_failure_after_the_run_removes_the_folder_made_again_once(self):
        made, removed = self.fail_around_the_made_again_folder(after_the_run=True)
        self.assertTrue(made and not made[0].exists())
        self.assertEqual(removed, made)

    def test_failed_start_folder_removal_reports_a_warning(self):
        self.config.update(second='opencode', fallbacks=[], opencode={'model': 'opencode/free', 'effort': None})
        real = shutil.rmtree
        leftover = []
        def remove(path, *args, **kwargs):
            if Path(path).name.startswith(ccl.START_PREFIX):
                leftover.append(Path(path))
                raise PermissionError('cleanup denied')
            return real(path, *args, **kwargs)
        with patch.object(shutil, 'rmtree', remove), contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(self.start(max_rounds=0)['status'], 'done')
        for path in leftover:
            self.addCleanup(real, path, ignore_errors=True)
        self.assertTrue(leftover)
        self.assertIn('could not remove cross-check start folder', errors.getvalue())
        self.assertIn('cleanup denied', errors.getvalue())

    def test_an_opencode_session_folder_that_exists_is_not_used(self):
        self.config.update(second='opencode', fallbacks=[], opencode={'model': 'opencode/free', 'effort': None})
        taken = Path(tempfile.mkdtemp(prefix=ccl.START_PREFIX))
        self.addCleanup(shutil.rmtree, taken, ignore_errors=True)
        (taken / 'opencode.json').write_text('{}')
        (self.bin / 'export-location').write_text(str(taken))
        status = self.start(max_rounds=1)
        self.assertEqual(status['status'], 'done')
        self.assertIn('cannot be made again', status['session_fallback'][0]['why'])
        self.assertTrue(all(c['cwd'] != str(taken) for c in self.calls('opencode')))
        self.assertTrue((taken / 'opencode.json').exists())

    def test_an_opencode_session_whose_folder_is_gone_starts_afresh(self):
        # Resume in a new process with no folder from the lookup: the run fails with "Location not found" and the
        # round starts a new session.
        self.config.update(second='opencode', fallbacks=[], opencode={'model': 'opencode/free', 'effort': None})
        self.behave(opencode=['ok', 'fail', 'ok'])
        status = self.start(max_rounds=1)
        self.assertEqual((status['status'], status['completed_round']), ('failed', 0))
        (self.bin / 'export-location').write_text('')
        with contextlib.redirect_stdout(io.StringIO()):
            status = cc.resume(self.repo, self.config, status['run'], sleep=self.slept.append)
        self.assertEqual(status['status'], 'done')
        self.assertIn('Location not found', status['session_fallback'][0]['why'])
        self.assertNotIn('--session', self.calls('opencode')[-1]['argv'])

    def test_a_lost_opencode_session_is_found_before_the_run(self):
        # OpenCode would make a new, empty session under an id it does not know.
        self.config.update(second='opencode', fallbacks=[], opencode={'model': 'opencode/free', 'effort': None})
        (self.bin / 'lost-opencode').write_text('')
        status = self.start(max_rounds=1)
        self.assertEqual(status['status'], 'done')
        self.assertTrue(all('--session' not in c['argv'] for c in self.calls('opencode')))
        self.assertIn('opencode has no session', status['session_fallback'][0]['why'])


class ChangesTests(CrossCheckTestCase):
    def test_uncommitted_changes_only_with_the_flag(self):
        (self.repo / 'app.py').write_text('print(2)\n')
        (self.repo / 'new.py').write_text('x = 1\n')
        status = self.start(max_rounds=0)
        self.assertTrue(any('--with-changes' in w for w in status['warnings']))
        self.assertTrue(any('untracked' in w for w in status['warnings']))
        self.assertNotIn('changes.patch', os.listdir(status['folder']))
        status = self.start(max_rounds=0, with_changes=True)
        self.assertTrue(status['with_changes'])
        patch_text = (Path(status['folder']) / 'changes.patch').read_text()
        self.assertIn('+print(2)', patch_text)
        self.assertNotIn('new.py', patch_text)
        seen = self.calls('claude')[-1]['seen']
        self.assertIn('app.py', seen)
        self.assertNotIn('new.py', seen)

    def test_a_patch_may_end_with_an_empty_line(self):
        (self.repo / 'app.py').write_text('a\nb\n\n')
        git(self.repo, 'commit', '-qam', 'second')
        (self.repo / 'app.py').write_text('a2\nb\n\n')
        self.assertEqual(self.start(max_rounds=0, with_changes=True)['status'], 'done')

    def test_a_patch_that_does_not_apply_leaves_no_worktree(self):
        bad = Path(self.tmp.name) / 'bad.patch'
        bad.write_text('not a patch\n')
        with self.assertRaises(cc.RunError):
            cc.add_worktree(self.repo, self.base(), 'r', self.sha, bad)
        self.assertEqual(len(cc.listed_worktrees(self.repo)), 1)
        self.assertFalse(self.base().exists())

    def test_worktree_has_the_change(self):
        (self.repo / 'app.py').write_text('print(2)\n')
        base = self.base()
        path = cc.add_worktree(self.repo, base, 'r', self.sha)
        self.assertEqual((path / 'app.py').read_text(), 'print(1)\n')
        cc.remove_worktree(self.repo, base, path)
        patch_file = Path(self.tmp.name) / 'p.patch'
        patch_file.write_text(git(self.repo, 'diff', 'HEAD', '--binary') + '\n')
        path = cc.add_worktree(self.repo, base, 'r', self.sha, patch_file)
        self.assertEqual((path / 'app.py').read_text(), 'print(2)\n')
        cc.remove_worktree(self.repo, base, path)
        self.assertFalse(base.exists())


class WorktreeTests(CrossCheckTestCase):
    def test_refuses_outside_its_folder(self):
        with self.assertRaisesRegex(cc.RunError, 'outside'):
            cc.remove_worktree(self.repo, self.base(), Path(self.tmp.name) / 'elsewhere' / 'r')

    def test_clean_leaves_a_live_run(self):
        base, reports = self.base(), cc.reports_dir(self.repo, self.config)
        for run, pid in (('live', os.getpid()), ('dead', None)):
            (reports / run).mkdir(parents=True)
            cc.write_status(reports / run, {'run': run, 'status': 'running', 'pid': pid})
            cc.add_worktree(self.repo, base, run, self.sha)
        self.assertEqual([p.name for p in cc.clean(self.repo, self.config)], ['dead'])
        self.assertTrue((base / 'live').is_dir())

    def test_clean_leaves_the_worktree_of_a_live_review(self):
        base = self.base()
        live = cc.review_name(datetime(2026, 12, 6, 12, 0))
        # The same pid with another start time: a process that got the pid of a finished review.
        reused = f'review-20261206-120000-{os.getpid()}-1-7'
        for name in (live, reused):
            cc.add_worktree(self.repo, base, name, self.sha)
        self.assertEqual([p.name for p in cc.clean(self.repo, self.config)], [reused])
        self.assertTrue((base / live).is_dir())

    def test_clean_removes_leftovers_only(self):
        base = self.base()
        cc.add_worktree(self.repo, base, 'a', self.sha)
        other = Path(self.tmp.name) / 'other'
        git(self.repo, 'worktree', 'add', '-q', '--detach', str(other), self.sha)
        self.assertEqual([p.name for p in cc.clean(self.repo, self.config)], ['a'])
        self.assertIn(other.resolve(), [p.resolve() for p in cc.listed_worktrees(self.repo)])

    def test_clean_goes_on_after_a_damaged_status_and_a_failed_removal(self):
        base, reports = self.base(), cc.reports_dir(self.repo, self.config)
        for run, written in (('a', '{not json'), ('b', '[]'), ('c', None), ('d', None)):
            cc.add_worktree(self.repo, base, run, self.sha)
            if written:
                (reports / run).mkdir(parents=True)
                (reports / run / 'status.json').write_text(written)
        real = ccw.unlocked_remove_worktree

        def refuse(repo, folder, path):
            if path.name == 'c':
                raise cc.RunError('git worktree remove: busy')
            real(repo, folder, path)
        with patch.object(ccw, 'unlocked_remove_worktree', refuse), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual([p.name for p in cc.clean(self.repo, self.config)], ['d'])
        # Whether a run with a damaged status still lives is not known, so its worktree stays.
        self.assertTrue((base / 'a').is_dir() and (base / 'b').is_dir())
        self.assertEqual(len(err.getvalue().splitlines()), 3, err.getvalue())

    def test_removal_leaves_a_half_made_worktree_of_another_run(self):
        # `git worktree add` makes .git/worktrees/<name> before its gitdir and locked files; a prune then removed it.
        half = self.repo / '.git/worktrees/being-added'
        half.mkdir(parents=True)
        path = cc.add_worktree(self.repo, self.base(), 'r', self.sha)
        cc.remove_worktree(self.repo, self.base(), path)
        self.assertTrue(half.is_dir())
        self.assertFalse(self.base().exists())

    def test_a_folder_removed_by_hand_is_still_removed_from_the_list(self):
        path = cc.add_worktree(self.repo, self.base(), 'r', self.sha)
        shutil.rmtree(path)
        cc.remove_worktree(self.repo, self.base(), path)
        self.assertEqual(len(cc.listed_worktrees(self.repo)), 1)

    def test_worktree_changes_wait_for_the_other_run(self):
        import threading
        held, release = threading.Event(), threading.Event()

        def other_run():
            with cc.worktree_lock(self.repo):
                held.set()
                release.wait(10)

        thread = threading.Thread(target=other_run)
        thread.start()
        held.wait(10)
        try:
            with patch.object(ccw, 'WORKTREE_LOCK_WAIT', 0.2), self.assertRaisesRegex(cc.RunError, 'stayed locked'):
                cc.add_worktree(self.repo, self.base(), 'r', self.sha)
        finally:
            release.set()
            thread.join()
        self.assertEqual(len(cc.listed_worktrees(self.repo)), 1)
        cc.remove_worktree(self.repo, self.base(), cc.add_worktree(self.repo, self.base(), 'r', self.sha))


class StatusTests(CrossCheckTestCase):
    def test_block(self):
        self.assertEqual(cc.parse_block('x\n```cross-check-status\n{"open": 0, "new": 2, "decisions": 1}\n```')[0],
                         {'open': 0, 'new': 2, 'decisions': 1})
        self.assertIsNone(cc.parse_block('no block')[0])
        self.assertIsNone(cc.parse_block('```cross-check-status\n{"open": -1, "new": 0, "decisions": 0}\n```')[0])
        self.assertIsNone(cc.parse_block('```cross-check-status\nnot json\n```')[0])
        self.assertEqual(cc.parse_block('```cross-check-status\n{"open": ["C-02"], "new": [], "decisions": ["C-04", "X-1"]}'
                                        '\n```')[0],
                         {'open': 1, 'new': 0, 'decisions': 2,
                          'ids': {'open': ['C-02'], 'new': [], 'decisions': ['C-04', 'X-1']}})
        self.assertIsNone(cc.parse_block('```cross-check-status\n{"open": [1], "new": 0, "decisions": 0}\n```')[0])

    def test_summary_and_find(self):
        status = self.start(max_rounds=0)
        found = cc.find_run(self.repo, self.config)
        self.assertEqual(found.name, status['run'])
        text = cc.summary(cc.read_status(found))
        self.assertIn('finished: round 0 and 0 of 0 cross rounds', text)
        self.assertIn('00-codex-result.md', text)

    def test_pending_lists_ended_runs_without_a_final_result(self):
        reports = cc.reports_dir(self.repo, self.config)
        runs = {'2026-12-01-1000-done': ('done', None, 2), '2026-12-02-1000-final': ('done', None, 2),
                '2026-12-03-1000-live': ('running', os.getpid(), 0), '2026-12-04-1000-gone': ('running', None, -1),
                '2026-12-05-1000-failed': ('failed', None, 0),
                # A pid above any pid_max (Linux at most 2**22, macOS 99999) names no process.
                '2026-12-06-1000-died': ('starting', 2 ** 31 - 1, -1)}
        for run, (state, pid, last) in runs.items():
            (reports / run).mkdir(parents=True)
            cc.write_status(reports / run, {'run': run, 'status': state, 'pid': pid, 'completed_round': last,
                                            'rounds': 2, 'created': '2026-12-01T10:00:00'})
        (reports / '2026-12-02-1000-final' / 'final-result.md').write_text('# Final\n')
        before = {p: p.read_bytes() for p in reports.rglob('*') if p.is_file()}
        self.assertEqual([s['run'] for s in cc.pending(self.repo, self.config)],
                         ['2026-12-01-1000-done', '2026-12-04-1000-gone', '2026-12-05-1000-failed',
                          '2026-12-06-1000-died'])
        out = io.StringIO()
        with patch.object(cc, 'ROOT', self.repo), patch.object(cc, 'load_config', lambda *a, **k: self.config), \
                contextlib.redirect_stdout(out):
            self.assertEqual(cc.main(['pending']), 0)
        self.assertEqual(out.getvalue().splitlines(), [
            '2026-12-01-1000-done: started 2026-12-01T10:00:00, last finished round 2 of 2, done',
            '2026-12-04-1000-gone: started 2026-12-01T10:00:00, last finished round none of 2, running (its process '
            'ended)',
            '2026-12-05-1000-failed: started 2026-12-01T10:00:00, last finished round 0 of 2, failed',
            '2026-12-06-1000-died: started 2026-12-01T10:00:00, last finished round none of 2, starting (its process '
            'ended)'])
        self.assertEqual(sorted(p.name for p in reports.iterdir()), sorted(runs))
        self.assertEqual({p: p.read_bytes() for p in reports.rglob('*') if p.is_file()}, before)

    def test_pending_reports_a_damaged_status_and_lists_the_other_runs(self):
        reports = cc.reports_dir(self.repo, self.config)
        damaged = {'2026-12-01-1000-broken': '{"run": ', '2026-12-02-1000-list': '[]', '2026-12-03-1000-empty': '{}'}
        for run, text in damaged.items():
            (reports / run).mkdir(parents=True)
            (reports / run / 'status.json').write_text(text)
        (reports / '2026-12-04-1000-folder' / 'status.json').mkdir(parents=True)
        (reports / '2026-12-05-1000-bare').mkdir()
        cc.write_status(reports / '2026-12-05-1000-bare', {'run': '2026-12-05-1000-bare', 'status': 'failed'})
        out = io.StringIO()
        with patch.object(cc, 'ROOT', self.repo), patch.object(cc, 'load_config', lambda *a, **k: self.config), \
                contextlib.redirect_stdout(out):
            self.assertEqual(cc.main(['pending']), 0)
        lines = out.getvalue().splitlines()
        self.assertEqual([line.split(':')[0] for line in lines], [*damaged, '2026-12-04-1000-folder',
                                                                  '2026-12-05-1000-bare'])
        self.assertTrue(all('status.json unreadable (' in line for line in lines[:4]), lines)
        self.assertEqual(lines[4], '2026-12-05-1000-bare: started unknown, last finished round none of unknown, failed')

    def test_pending_survives_crafted_json(self):
        reports = cc.reports_dir(self.repo, self.config)
        crafted = {'2026-12-01-1000-deep': '[' * 100000 + ']' * 100000,
                   '2026-12-02-1000-surrogate': '{"run": "a\\ud800b", "status": "failed"}'}
        for run, text in crafted.items():
            (reports / run).mkdir(parents=True)
            (reports / run / 'status.json').write_text(text)
        cc.write_status(reports / '2026-12-03-1000-ok', {'run': '2026-12-03-1000-ok', 'status': 'failed'})
        out = io.BytesIO()
        stdout = io.TextIOWrapper(out, encoding='utf-8', errors='strict')
        with patch.object(cc, 'ROOT', self.repo), patch.object(cc, 'load_config', lambda *a, **k: self.config), \
                patch.object(sys, 'stdout', stdout):
            self.assertEqual(cc.main(['pending']), 0)
            stdout.flush()
        lines = out.getvalue().decode().splitlines()
        self.assertEqual(len(lines), 3, lines)
        self.assertTrue(lines[0].startswith('2026-12-01-1000-deep: status.json unreadable ('), lines[0])
        self.assertTrue(lines[1].startswith('a\\ud800b: started unknown'), lines[1])
        self.assertTrue(lines[2].startswith('2026-12-03-1000-ok: '), lines[2])

    def test_pending_prints_one_plain_line_per_run(self):
        self.assertEqual(cc.pending_line({'run': 'r', 'status': 'failed', 'completed_round': False, 'rounds': True}),
                         'r: started unknown, last finished round none of unknown, failed')
        self.assertEqual(cc.pending_line({'run': 'r', 'unreadable': 'first\nsecond'}),
                         'r: status.json unreadable (first second)')
        self.assertEqual(cc.pending_line({'run': 'r', 'status': 'done', 'created': 'a\r\nb', 'completed_round': 1,
                                          'rounds': 2}),
                         'r: started a b, last finished round 1 of 2, done')

    def test_pending_without_runs(self):
        self.assertEqual(cc.pending(self.repo, self.config), [])

    def test_usage_of_each_agent_per_round(self):
        # Claude Code's answer comes from its JSON result; a run that waited for a limit counts in its round.
        self.behave(claude=['limit', 'ok'], codex=['ok'])
        status = self.start(max_rounds=1)
        folder = Path(status['folder'])
        self.assertIn('--output-format json', ' '.join(self.calls('claude')[0]['argv']))
        self.assertIn('--json', self.calls('codex')[0]['argv'])
        self.assertTrue((folder / '00-claude-result.md').read_text().endswith('# claude answer (ok)\n'
                                                                              '```cross-check-status\n'
                                                                              '{"open": 1, "new": 1, "decisions": 0}\n'
                                                                              '```\n'))
        usage = cc.read_status(folder)['usage']
        self.assertEqual(sorted(usage), ['0', '1'])
        claude, codex = usage['0']['claude'], usage['0']['codex']
        self.assertEqual((claude['runs'], claude['tokens'], claude['cost_usd'], claude['steps']), (2, 520, 0.25, 3))
        self.assertEqual((codex['runs'], codex['tokens'], codex['cost_usd'], codex['steps']), (1, 1234, None, 2))
        self.assertGreaterEqual(claude['seconds'], 0)
        text = cc.summary(cc.read_status(folder))
        self.assertRegex(text, r'usage round 0: claude \d+s, 520 tokens, \$0\.25, 3 steps, 2 runs; '
                               r'codex \d+s, 1,234 tokens, 2 steps')
        self.assertRegex(text, r'\| Claude Code \| opus \| medium \| \d+s \| 1,040 \| \$0\.50 \| 6 \|')
        self.assertRegex(text, r'\| Codex \| gpt-6\.2-sol \| medium \| \d+s \| 2,468 \| — \| 4 \|')
        self.assertRegex(text, r'run time: \d+s, rounds 0-1; from start to end \d+s')
        self.assertIn('Claude Code waited 2m 00s for its usage limit', text)
        # Tokens by kind per run: Claude Code 100 input, 400 cache read, 20 output; Codex's --json 1,200 input of which
        # 1,000 cached and 100 written to the cache, and 34 output, counted like Claude Code's (stderr's "tokens used"
        # leaves out the cache).
        self.assertIn('Claude Code tokens: 200 input, 800 cache read, 40 output', text)
        self.assertIn('Codex tokens: 200 input, 2,000 cache read, 200 cache write, 68 output', text)
        self.assertIn('| 0 | 1 / 1 / 0 | 1 / 1 / 0 |', text)
        self.assertIn('| 1 | 1 / 1 / 0 | 1 / 1 / 0 |', text)
        self.assertNotIn('code moved', text)
        (self.repo / 'app.py').write_text('print(2)\n')
        git(self.repo, 'commit', '-q', '-am', 'second')
        self.assertIn('code moved: HEAD ', cc.summary(cc.read_status(folder)))
        self.assertIn('is 1 commit after the checked commit; changed: app.py', cc.summary(cc.read_status(folder)))
        git(self.repo, 'checkout', '-q', '--orphan', 'other')
        git(self.repo, 'commit', '-q', '-m', 'unrelated')
        self.assertIn('does not descend from the checked commit', cc.summary(cc.read_status(folder)))

    def test_usage_table_waits_for_a_round_and_takes_the_slower_agent(self):
        self.assertEqual(cc.usage_table({'usage': {}}), [])
        status = {'claude': {'model': 'm', 'effort': None}, 'codex': {'model': 'x', 'effort': 'low'},
                  'usage': {'0': {'claude': {'seconds': 70, 'tokens': None, 'cost_usd': None, 'steps': None},
                                  'codex': {'seconds': 20, 'tokens': 5, 'cost_usd': None, 'steps': 1}}}}
        self.assertEqual(cc.usage_table(status)[2:], ['| Claude Code | m | default | 1m 10s | — | — | — |',
                                                      '| Codex | x | low | 20s | 5 | — | 1 |', 'run time: 1m 10s, round 0'])

    def test_describe_and_combine(self):
        self.assertEqual(cc.describe({'seconds': 125.4, 'tokens': None, 'steps': 0, 'runs': 1}), '2m 05s, 0 steps')
        self.assertEqual(cc.combine({'tokens': None, 'seconds': 1.5}, {'tokens': 7, 'seconds': 2}),
                         {'tokens': 7, 'seconds': 3.5})


class CheckTests(CrossCheckTestCase):
    def test_check_names_what_is_missing(self):
        (self.repo / 'config').mkdir()
        (self.repo / cc.CONFIG).write_text(json.dumps(self.config))
        self.assertEqual(cc.check(self.repo), [])
        (self.bin / 'codex').unlink()
        self.assertEqual(cc.check(self.repo), ['codex is not installed or not on PATH'])
        (self.bin / 'logged-out').write_text('')
        self.assertIn('claude is not logged in', cc.check(self.repo))
        (self.repo / cc.CONFIG).unlink()
        self.assertTrue(any('missing' in p for p in cc.check(self.repo)))


    def test_login_warning_when_the_sign_in_ends_before_a_run_could(self):
        self.config.update(rounds=2, timeout_seconds=3600)
        now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
        self.assertIsNone(cc.login_warning(self.repo, self.config, now))
        (self.bin / 'login-expires').write_text('2026-11-20T14:30:00.000Z')
        self.assertIn("Claude Code's sign-in ends at", cc.login_warning(self.repo, self.config, now))
        self.assertIsNone(cc.login_warning(self.repo, self.config, datetime(2026, 11, 20, 11, 0, tzinfo=UTC)))


class CheckOutputTests(unittest.TestCase):
    def test_ready_names_the_rounds_models_and_effort(self):
        out = io.StringIO()
        with patch.object(cc, 'check', return_value=[]), patch.object(cc, 'login_warning', return_value=None), \
                patch.object(cc.ar, 'opencode_models', return_value=([], None)), contextlib.redirect_stdout(out):
            self.assertEqual(cc.main(['check']), 0)
        config = cc.load_config(cc.ROOT)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[:2], ['full mode: ready', f"rounds: {config['rounds']}"])
        first, other = cc.pair(config)
        self.assertTrue(lines[2].startswith(f"{first}: {cc.NAMES[first]}, model {config[first]['model']}, effort "
                                            f"{config[first].get('effort') or 'default'}"), lines[2])
        self.assertIn(f'{other}: {cc.NAMES[other]}, model ', out.getvalue())


class SecondAgentTests(CrossCheckTestCase):
    def setUp(self):
        super().setUp()
        self.config['second'] = 'antigravity'

    def test_a_round_records_the_reported_model_and_warns_when_it_is_another(self):
        self.behave(agy=['ok', 'other-model'])
        status = self.start(max_rounds=1)
        folder = Path(status['folder'])
        self.assertIn('model gemini-4-neon, reported gemini-4-neon,', (folder / '00-antigravity-result.md').read_text())
        self.assertIn('model gemini-4-neon, reported gemini-other,', (folder / '01-antigravity-result.md').read_text())
        self.assertEqual(status['usage']['1']['antigravity']['model'], 'gemini-other')
        self.assertIn('warning: antigravity, round 1: reported model gemini-other, not gemini-4-neon',
                      cc.summary(status))

    def test_the_run_starts_apart_from_the_worktree_and_only_reads_it(self):
        status = self.start(max_rounds=1)
        self.assertEqual((status['status'], status['agents']), ('done', ['claude', 'antigravity']))
        self.assertNotIn('codex', status)
        folder = Path(status['folder'])
        self.assertIn('# agy answer (ok)', (folder / '01-antigravity-result.md').read_text())
        self.assertEqual(self.calls('codex'), [])
        worktree = str(self.base() / status['run'])
        call, again = self.calls('agy')
        # The folder it starts in holds nothing of the project, whose hooks and MCP servers agy would run.
        self.assertFalse(Path(call['cwd']).is_relative_to(worktree))
        self.assertEqual(call['seen'], ['.agents'])
        self.assertEqual(self.calls('claude')[0]['cwd'], worktree)
        settings = json.loads(call['argv'][call['argv'].index('--settings') + 1])
        self.assertEqual(settings['permissions']['allow'], [f'read_file({worktree})'])
        message = json.loads(call['stdin'])
        text = message['message']['content']
        self.assertEqual(message['event'], 'user')
        self.assertIn('between Claude Code and Antigravity', text)
        self.assertIn(f'The folder {worktree} is a worktree', text)
        self.assertIn('<files>\n.gitignore\napp.py\n</files>', text)
        self.assertIn('A-01', text)
        self.assertIn('# claude answer (ok)', json.loads(again['stdin'])['message']['content'])
        self.assertIn('Your working folder is a worktree', self.calls('claude')[0]['stdin'])
        for prompt in (text, self.calls('claude')[0]['stdin']):
            self.assertNotIn('{{', prompt)
        self.assertEqual(status['usage']['0']['antigravity'] | {'seconds': 0}, {
            'runs': 1, 'seconds': 0, 'tokens': 1260, 'cost_usd': None, 'steps': 2, 'input_tokens': 900,
            'cache_read_tokens': 300, 'output_tokens': 60, 'model': 'gemini-4-neon'})
        text = cc.summary(status)
        self.assertIn('| Antigravity | gemini-4-neon | medium |', text)
        self.assertIn('Antigravity open / new / decisions', text)
        self.assertIn('01-antigravity-result.md', text)
        self.assertNotIn('Codex', text)

    def test_a_changed_worktree_fails_the_run(self):
        self.behave(agy=['write'])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'failed')
        self.assertIn('antigravity, round 0: the worktree changed during its run (written.txt);', status['error'])
        self.assertFalse((Path(status['folder']) / '00-antigravity-result.md').exists())
        self.assertFalse(self.base().exists())

    def test_a_write_to_a_changed_or_new_file_is_seen(self):
        (self.repo / 'app.py').write_text('print(2)\n')
        (self.repo / 'new.py').write_text('x\n')
        git(self.repo, 'add', 'new.py')
        change = Path(self.tmp.name) / 'changes.patch'
        change.write_text(git(self.repo, 'diff', 'HEAD', '--binary') + '\n')
        path = cc.add_worktree(self.repo, self.base(), 'r', self.sha, change)
        before = cc.tree_state(path)
        for name in ('app.py', 'new.py'):
            (path / name).write_text('changed\n')
            self.assertNotEqual(cc.tree_state(path), before, name)
            before = cc.tree_state(path)
        cc.remove_worktree(self.repo, self.base(), path)

    def test_a_commit_made_during_a_run_counts_as_a_change(self):
        def commit(*args, **kwargs):
            (self.repo / 'app.py').write_text('print(2)\n')
            git(self.repo, 'commit', '-q', '-am', 'by the agent')
            return real(*args, **kwargs)
        real = ccl.ar.run
        with patch.object(ccl.ar, 'run', commit):
            *_, changed = ccl.launch(self.repo, self.config, 'antigravity', self.repo, 'brief', Path(self.tmp.name) / 'a.log')
        self.assertEqual(cc.tree_state(self.repo), {})
        self.assertEqual(changed, ['HEAD'])

    def test_tree_state_names_every_kind_of_change(self):
        (self.repo / 'gone.py').write_text('x\n')
        (self.repo / 'link').symlink_to('app.py')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'second')
        path = cc.add_worktree(self.repo, self.base(), 'r', git(self.repo, 'rev-parse', 'HEAD'))
        self.assertEqual(cc.tree_state(path), {})
        (path / 'gone.py').unlink()
        (path / 'app.py').chmod(0o755)
        (path / 'link').unlink()
        (path / 'link').symlink_to('other')
        (path / 'нов.py').write_text('x\n')
        (path / 'reports/cross-check/r').mkdir(parents=True)
        (path / 'reports/cross-check/r/ignored.md').write_text('x\n')
        self.assertEqual(set(cc.tree_state(path)), {'gone.py', 'app.py', 'link', 'нов.py', 'reports/cross-check/r/ignored.md'})
        cc.remove_worktree(self.repo, self.base(), path)

    def test_an_old_agy_is_refused_before_a_run_and_its_version_is_kept(self):
        (self.bin / 'version').write_text('1.5.16')
        with self.assertRaisesRegex(cc.RunError, r'agy 1\.5\.17 or newer is needed \(found 1\.5\.16\)'):
            self.start(max_rounds=0)
        self.assertFalse((self.repo / self.config['reports_dir']).exists())
        (self.bin / 'version').write_text('1.5.17')
        self.behave(agy=['fail', 'ok'])
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], status['agy_versions']), ('failed', ['1.5.17']))
        (self.bin / 'version').write_text('1.5.16')
        with self.assertRaisesRegex(cc.RunError, 'found 1.5.16'):
            cc.resume(self.repo, self.config, status['run'])
        (self.bin / 'version').write_text('1.6.0')
        status = cc.resume(self.repo, self.config, status['run'])
        self.assertEqual((status['status'], cc.read_status(Path(status['folder']))['agy_versions']), ('done', ['1.5.17', '1.6.0']))
        # A run without Antigravity does not ask for it.
        (self.bin / 'agy').unlink()
        with self.assertRaisesRegex(cc.RunError, 'antigravity is not installed'):
            self.start(max_rounds=0)
        self.config['second'] = 'codex'
        self.assertNotIn('agy_versions', self.start(max_rounds=0))

    def test_uncommitted_changes_are_not_taken_for_a_write(self):
        (self.repo / 'old.py').write_text('x\n')
        (self.repo / 'app.py').write_bytes(b'print("\xe9")\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-qm', 'second')
        (self.repo / 'app.py').write_bytes(b'print("\xea")\n')
        (self.repo / 'нов.py').write_text('x\n')
        (self.repo / 'old.py').unlink()
        git(self.repo, 'add', '-A')
        self.assertEqual(self.start(max_rounds=0, with_changes=True)['status'], 'done')
        text = json.loads(self.calls('agy')[0]['stdin'])['message']['content']
        self.assertIn('<files>\n.gitignore\napp.py\nнов.py\n</files>', text)

    def test_the_file_list_is_cut(self):
        path = cc.add_worktree(self.repo, self.base(), 'r', self.sha)
        with patch.object(ccp, 'FILES_LIMIT', 12):
            self.assertIn('<files>\n.gitignore\n(the list is cut here)\n</files>', cc.access(path))
        cc.remove_worktree(self.repo, self.base(), path)

    def test_a_refused_action_is_named_in_the_repeated_prompt(self):
        self.behave(agy=['denied', 'ok'])
        self.assertEqual(self.start(max_rounds=0)['status'], 'done')
        first, second = self.calls('agy')
        self.assertNotIn('ended the answer', first['stdin'])
        self.assertIn('a refused action (read_file) ended the answer', json.loads(second['stdin'])['message']['content'])

    def test_an_error_in_the_result_fails_although_agy_exits_0(self):
        self.behave(agy=['error'])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'failed')
        self.assertIn('agy exited 0: the request failed', status['error'])

    def test_resume_keeps_the_agents_of_the_run(self):
        self.behave(agy=['fail', 'ok'])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'failed')
        self.config['second'] = 'codex'
        with contextlib.redirect_stdout(io.StringIO()):
            status = cc.resume(self.repo, self.config, status['run'])
        self.assertEqual((status['status'], self.calls('codex')), ('done', []))

    def test_a_run_from_before_the_choice_had_codex(self):
        self.config['second'] = 'codex'
        status = self.start(max_rounds=0)
        del status['agents']
        self.assertEqual(cc.agents_of(status), ('claude', 'codex'))
        self.assertIn('| Codex |', cc.summary(status))
        # Resumed while the settings name Antigravity.
        status.update(status='failed', rounds=1)
        cc.write_status(Path(status['folder']), status)
        self.config['second'] = 'antigravity'
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cc.resume(self.repo, self.config, status['run'])['status'], 'done')
        self.assertEqual((len(self.calls('codex')), self.calls('agy')), (2, []))

    def test_settings_choose_the_default_and_the_command_another(self):
        (self.repo / 'config').mkdir()
        path = self.repo / cc.CONFIG
        old = {k: v for k, v in self.config.items() if k not in ('second', 'antigravity')}
        path.write_text(json.dumps(old))
        self.assertEqual(cc.pair(cc.load_config(self.repo)), ('claude', 'codex'))
        with self.assertRaisesRegex(cc.RunError, 'antigravity.model'):
            cc.load_config(self.repo, 'antigravity')
        path.write_text(json.dumps(self.config))
        self.assertEqual(cc.pair(cc.load_config(self.repo)), ('claude', 'antigravity'))
        self.assertEqual(cc.pair(cc.load_config(self.repo, 'codex')), ('claude', 'codex'))
        path.write_text(json.dumps({k: v for k, v in self.config.items() if k != 'codex'}))
        self.assertEqual(cc.pair(cc.load_config(self.repo)), ('claude', 'antigravity'))
        for wrong in ('claude', 'cursor', 1):
            self.assertTrue(any('second is' in e for e in cc.config_errors({**self.config, 'second': wrong})), wrong)
        # The section of an agent that takes no part is not checked.
        self.assertEqual(cc.config_errors({**self.config, 'codex': {'model': None}}), [])

    def test_each_agent_run_of_a_round_leaves_a_usage_record(self):
        status = self.start(max_rounds=1, check={'task': 'T-9', 'level': '4'})
        rows = run_usage.read_records(self.repo)
        self.assertEqual(sorted((row['round'], row['side']) for row in rows),
                         [(n, side) for n in range(status['completed_round'] + 1) for side in (0, 1)])
        for row in rows:
            self.assertEqual((row['role'], row['cross_check'], row['task'], row['level'], row['status']),
                             ('cross-check', status['run'], 'T-9', '4', 'answered'))

    def test_efforts_belong_to_the_agents_of_the_run(self):
        status = self.start(max_rounds=0, efforts={'antigravity': 'high'})
        self.assertEqual(status['antigravity']['effort'], 'high')
        argv = self.calls('agy')[0]['argv']
        self.assertEqual(argv[argv.index('--effort') + 1], 'high')
        for efforts, message in (({'codex': 'high'}, 'codex: not an agent of this run'),
                                 ({'antigravity': 'minimal'}, 'antigravity takes low')):
            with self.assertRaisesRegex(cc.RunError, message):
                self.start(max_rounds=0, efforts=efforts)

    def test_check_looks_at_the_chosen_agents_and_the_version(self):
        (self.repo / 'config').mkdir()
        (self.repo / cc.CONFIG).write_text(json.dumps(self.config))
        (self.bin / 'codex').unlink()
        self.assertEqual(cc.check(self.repo), [])
        self.assertEqual(cc.check(self.repo, 'codex'), ['codex is not installed or not on PATH'])
        (self.bin / 'version').write_text('1.5.16')
        self.assertEqual(cc.check(self.repo), ['agy 1.5.17 or newer is needed (found 1.5.16)'])
        (self.bin / 'agy').unlink()
        self.assertEqual(cc.check(self.repo), ['antigravity is not installed or not on PATH'])
        # With broken settings only Claude Code is known to take part.
        (self.repo / cc.CONFIG).write_text('{')
        self.assertEqual(len(cc.check(self.repo)), 1)


class LevelStartTests(CrossCheckTestCase):
    """start --level: the rounds and the step of a cross-check level."""
    def setUp(self):
        super().setUp()
        (self.repo / 'config').mkdir()
        (self.repo / cc.CONFIG).write_text(json.dumps(self.config))
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(external_agents()))
        self.light()

    def light(self, step='cross-check.second', **more):
        """A project whose level 4 is a light cross-check, the default until 2.19.2."""
        (self.repo / 'config/check-levels.json').write_text(json.dumps({'levels': {'4': {
            'check': 'cross-check', 'steps': [step], 'needs_reason': True, **more}}}))

    def main(self, *args, command='start'):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(cc, 'ROOT', self.repo), patch('sys.stdin', io.StringIO('Check the imports')), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cc.main([command, *args])
        return code, out.getvalue() + err.getvalue()

    def test_check_takes_the_step_and_rounds_start_would(self):
        path = self.repo / cc.AGENTS_CONFIG
        data = json.loads(path.read_text())
        data['steps']['own.check'] = data['steps']['cross-check.second']
        path.write_text(json.dumps(data))
        self.light('own.check')
        for level, rounds, step in (('4', 0, 'own.check'), ('5', 2, 'cross-check.second')):
            with self.subTest(level=level):
                code, out = self.main('--level', level, command='check')   # no reason needed to ask
                self.assertEqual(code, 0, out)
                self.assertIn(f'rounds: {rounds}\n', out)
                self.assertIn(f'step: {step} of', out)
        self.assertIn('level 2 is a review', self.main('--level', '2', command='check')[1])
        self.assertIn('step parallel.review-low:', self.main('--review', '--level', '1', command='check')[1])

    def test_negative_round_count_leaves_no_run_folder(self):
        reports = cc.reports_dir(self.repo, self.config)
        before = list(reports.glob('*'))
        code, out = self.main('--rounds', '-1')
        self.assertEqual(code, 1, out)
        self.assertIn('--rounds is a whole number from 0', out)
        self.assertEqual(list(reports.glob('*')), before)
        self.assertEqual(self.calls(), [])

    def test_the_level_sets_the_rounds_and_an_option_wins(self):
        for args, rounds in ((('--level', '4', '--reason', 'a shared contract'), 0), (('--level', '5'), 2),
                             (('--level', '5', '--rounds', '1'), 1)):
            with self.subTest(args=args):
                code, out = self.main('--name', f'r{rounds}', *args)
                self.assertEqual(code, 0, out)
                status = next(s for s in map(cc.read_status, cc.reports_dir(self.repo, self.config).glob(f'*-r{rounds}')))
                self.assertEqual((status['rounds'], status['step'], status['check']['level']),
                                 (rounds, 'cross-check.second', args[1]))

    def test_the_rounds_of_a_level_with_guard_mutation_carry_the_guard_check(self):
        for args, asked in ((('--level', '5'), True), (('--level', '4', '--reason', 'a contract'), True), ((), False)):
            with self.subTest(args=args):
                before = len(self.calls())
                self.assertEqual(self.main('--name', f'g{len(args)}', *args)[0], 0)
                prompts = [call['stdin'] for call in self.calls()[before:]]
                self.assertTrue(all(('Guard check, by reading only' in text) == asked for text in prompts), args)
                self.assertTrue(prompts)
        (self.repo / 'config/check-levels.json').write_text('{"levels": {"5": {"guard_mutation": false}}}')
        before = len(self.calls())
        self.assertEqual(self.main('--name', 'off', '--level', '5')[0], 0)
        self.assertFalse(any('Guard check' in call['stdin'] for call in self.calls()[before:]))

    def efforts(self, *args):
        """The effort each agent of a run was started with, and its output."""
        before, records = len(self.calls()), len(run_usage.read_records(self.repo))
        code, out = self.main('--name', 'e', '--level', '4', '--reason', 'a contract', *args)
        self.assertEqual(code, 0, out)
        calls = {call['name']: call['argv'] for call in self.calls()[before:]}
        found = {'codex': next(a for a in calls['codex'] if a.startswith('model_reasoning_effort=')).partition('=')[2],
                 'antigravity': calls['agy'][calls['agy'].index('--effort') + 1]}
        self.assertEqual({r['client']: r['effort'] for r in run_usage.read_records(self.repo)[records:]}, found)
        return found, out

    def test_the_level_s_effort_reaches_both_sides_and_an_option_wins(self):
        self.assertEqual(self.efforts()[0], {'codex': 'medium', 'antigravity': 'medium'})
        self.light(effort='xhigh')
        found, out = self.efforts()
        self.assertEqual(found, {'codex': 'xhigh', 'antigravity': 'xhigh'})
        self.assertIn("note: OpenCode's auto-free takes no effort; the level's xhigh does not apply to it", out)
        found, out = self.efforts('--effort', 'low')
        self.assertEqual(found, {'codex': 'low', 'antigravity': 'low'})
        self.assertNotIn('note: OpenCode', out)
        self.assertEqual(self.efforts('--codex-effort', 'low')[0], {'codex': 'low', 'antigravity': 'xhigh'})
        code, out = self.main('--level', '4', command='check')
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r'codex: Codex, model \S+, effort xhigh')

    def test_effort_takes_the_level_s_place_for_a_named_opencode_model_too(self):
        seen = []

        def started(*args, **kwargs):
            seen.append((args[1]['opencode']['effort'], args[7]['opencode']))   # from the level, from an option
            raise cc.RunError('stop')

        def run(*args):
            with patch.object(cc, 'start', started):
                self.assertEqual(self.main('--level', '4', '--reason', 'a contract', *args)[0], 1)
            return seen[-1]

        self.light(effort='high')
        self.assertEqual(run('--effort', 'low'), (None, None))   # auto-free takes none
        agents = json.loads((self.repo / cc.AGENTS_CONFIG).read_text())
        agents['clients']['opencode'] = {'model': 'opencode/paid', 'effort': None}
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(agents))
        self.assertEqual(run(), ('high', None))
        self.assertEqual(run('--effort', 'low'), (None, 'low'))
        self.assertEqual(run('--effort', 'low', '--opencode-effort', 'max'), (None, 'max'))
        self.assertEqual(run('--codex-effort', 'low'), ('high', None))
        self.light()   # no level's effort: --effort leaves OpenCode out, as before
        self.assertEqual(run('--effort', 'low'), (None, None))

    def test_a_review_level_and_a_missing_reason_are_refused(self):
        for args, message in ((('--level', '2'), 'level 2 is a review: use review --level 2'),
                              (('--level', '4'), 'level 4 needs --reason')):
            code, out = self.main(*args)
            self.assertEqual(code, 1)
            self.assertIn(message, out)
        (self.repo / 'config/check-levels.json').unlink()
        self.assertIn('level 4 is a review: use review --level 4', self.main('--level', '4', '--reason', 'x')[1])
        self.assertEqual(self.calls(), [])


class FallbackTests(CrossCheckTestCase):
    """The fallback second agent: Antigravity takes over at once when Codex hits its usage limit."""
    def setUp(self):
        super().setUp()
        self.config['fallback'] = 'antigravity'

    def files(self, status):
        return sorted(p.name for p in Path(status['folder']).glob('0*-result.md'))

    def test_a_limit_in_round_0_switches_at_once_for_the_whole_run(self):
        self.behave(codex=['limit', 'ok'])
        status = self.start(max_rounds=1)
        self.assertEqual((status['status'], self.slept), ('done', []))
        self.assertEqual(status['agents'], ['claude', 'antigravity'])
        self.assertEqual({k: status['switch'][-1][k] for k in ('from', 'to', 'round')},
                         {'from': 'codex', 'to': 'antigravity', 'round': 0})
        self.assertIn('codex hit a usage or rate limit', status['switch'][-1]['why'])
        self.assertEqual(self.files(status), ['00-antigravity-result.md', '00-claude-result.md',
                                              '01-antigravity-result.md', '01-claude-result.md'])
        self.assertEqual((len(self.calls('codex')), len(self.calls('agy'))), (1, 2))
        # The fallback started in round 0 has nobody's answer to take over: no note.
        self.assertNotIn('took over', json.loads(self.calls('agy')[0]['stdin'])['message']['content'])
        self.assertEqual(sorted(status['usage']['0']), ['antigravity', 'claude', 'codex'])
        text = cc.summary(status)
        self.assertIn('| Codex | gpt-6.2-sol | medium |', text)
        self.assertIn('| Antigravity | gemini-4-neon | medium |', text)
        self.assertIn('fallback: Antigravity took over from Codex in round 0 and kept the side to the end; why: '
                      'codex hit a usage or rate limit', text)
        self.assertIn('01-antigravity-result.md', text)
        self.assertIn('| 0 | 1 / 1 / 0 | — | 1 / 1 / 0 |', text)

    def test_a_limit_in_a_later_round_reruns_it_with_the_fallback(self):
        self.behave(codex=['ok', 'limit', 'ok'])
        status = self.start(max_rounds=2)
        self.assertEqual((status['status'], self.slept, status['switch'][-1]['round']), ('done', [], 1))
        self.assertEqual(self.files(status), ['00-claude-result.md', '00-codex-result.md', '01-antigravity-result.md',
                                              '01-claude-result.md', '02-antigravity-result.md', '02-claude-result.md'])
        self.assertEqual(len(self.calls('codex')), 2)
        # The fallback checks Codex's answer of round 0 as its side's own, and keeps Codex's IDs.
        first = json.loads(self.calls('agy')[0]['stdin'])['message']['content']
        self.assertIn('<your-previous-answer>\n<!-- cross-check', first)
        self.assertRegex(first, r'(?s)<your-previous-answer>.*# codex answer \(ok\).*</your-previous-answer>')
        self.assertIn('In round 1 Antigravity took over from Codex', first)
        self.assertIn("written by Codex: check it like your own, keep its IDs as given and number points you add A-NN", first)
        self.assertNotIn('{{', first)
        # Claude Code's round 1 started before the switch and checks Codex; round 2 checks Antigravity's round 1.
        claude1, claude2 = self.calls('claude')[1]['stdin'], self.calls('claude')[2]['stdin']
        self.assertRegex(claude1, r'(?s)<other-answer agent="Codex">.*# codex answer')
        self.assertRegex(claude2, r'(?s)<other-answer agent="Antigravity">.*# agy answer')
        self.assertIn("Codex's points keep their IDs (X-NN) and Antigravity's own are A-NN", claude2)
        # The fallback has no session of its own when it takes over: a new one with the full prompt (above). Codex's
        # round 1 continued its round-0 session; round 2 continues the fallback's own session of round 1.
        self.assertNotIn('--conversation', self.calls('agy')[0]['argv'])
        self.assertIn('resume', self.calls('codex')[1]['argv'])
        agy2 = self.calls('agy')[1]
        self.assertEqual(agy2['argv'][agy2['argv'].index('--conversation') + 1], status['sessions']['antigravity'])
        second = json.loads(agy2['stdin'])['message']['content']
        self.assertNotIn('<your-previous-answer>', second)
        self.assertRegex(second, r'(?s)<other-answer agent="Claude Code">.*# claude answer')
        text = cc.summary(status)
        self.assertIn('Codex open / new / decisions | Antigravity open / new / decisions', text)
        self.assertIn('| 0 | 1 / 1 / 0 | 1 / 1 / 0 | — |', text)
        self.assertIn('| 1 | 1 / 1 / 0 | — | 1 / 1 / 0 |', text)
        self.assertIn('took over from Codex in round 1', text)
        # A status block of the fallback may name the replaced agent's IDs.
        self.assertEqual(cc.parse_block('```cross-check-status\n{"open": ["X-03"], "new": ["A-01"], "decisions": []}\n```')[0]
                         ['ids'], {'open': ['X-03'], 'new': ['A-01'], 'decisions': []})

    def test_a_fallback_that_hits_its_limit_too_waits(self):
        self.behave(codex=['limit'], agy=['limit', 'ok'])
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], self.slept, status['switch'][-1]['to']), ('done', [120], 'antigravity'))
        self.assertEqual(sorted(status['waited_seconds']), ['antigravity'])
        self.assertEqual(len(self.calls('codex')), 1)

    def test_without_a_fallback_the_run_waits_as_before(self):
        self.config['fallback'] = None
        self.behave(codex=['limit', 'ok'])
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], self.slept, status['agents']), ('done', [120], ['claude', 'codex']))
        self.assertNotIn('switch', status)
        self.assertEqual(self.calls('agy'), [])

    def test_a_fallback_whose_client_is_not_ready_lets_the_run_wait(self):
        (self.bin / 'version').write_text('1.5.16')
        self.behave(codex=['limit', 'ok'])
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], self.slept, status['agents']), ('done', [120], ['claude', 'codex']))
        self.assertIn('round 0: agy 1.5.17 or newer is needed', status['fallback_skipped'])
        self.assertIn('fallback not ready, skipped: round 0: agy 1.5.17', cc.summary(status))

    def test_resume_after_a_switch_keeps_the_fallback(self):
        self.behave(claude=['ok', 'ok', 'fail', 'ok'], codex=['ok', 'limit', 'ok'])
        status = self.start(max_rounds=2)
        self.assertEqual((status['status'], status['completed_round'], status['switch'][-1]['round']), ('failed', 1, 1))
        self.config['fallback'] = None
        with contextlib.redirect_stdout(io.StringIO()):
            status = cc.resume(self.repo, self.config, status['run'], sleep=self.slept.append)
        self.assertEqual((status['status'], status['agents']), ('done', ['claude', 'antigravity']))
        self.assertEqual(len(self.calls('codex')), 2)
        self.assertTrue((Path(status['folder']) / '02-antigravity-result.md').is_file())
        self.assertFalse((Path(status['folder']) / '02-codex-result.md').exists())

    def test_the_fallback_runs_from_round_0_when_the_second_cannot(self):
        (self.bin / 'codex').unlink()
        (self.repo / 'config').mkdir()
        (self.repo / cc.CONFIG).write_text(json.dumps(self.config))
        self.assertEqual(cc.check(self.repo), [])
        self.assertEqual(cc.check(self.repo, fallback='none'), ['codex is not installed or not on PATH'])
        out = io.StringIO()
        with patch.object(cc, 'ROOT', self.repo), patch.object(cc, 'login_warning', return_value=None), \
                contextlib.redirect_stdout(out):
            self.assertEqual(cc.main(['check']), 0)
        self.assertIn('codex: Codex, model gpt-6.2-sol, effort medium; not ready: codex is not installed or not on PATH',
                      out.getvalue())
        self.assertIn('fallback antigravity: Antigravity, model gemini-4-neon, effort medium; ready', out.getvalue())
        self.assertIn('start uses the fallback antigravity from round 0', out.getvalue())
        status = self.start(max_rounds=0, efforts={'antigravity': 'high'})
        self.assertEqual((status['status'], status['agents'], status['switch'][-1]['why']),
                         ('done', ['claude', 'antigravity'], 'codex is not installed or not on PATH'))
        self.assertEqual(status['antigravity']['effort'], 'high')
        (self.bin / 'agy').unlink()
        # As start says it: the side's agent, then each fallback that could not stand in.
        self.assertEqual(cc.check(self.repo), ['codex is not installed or not on PATH',
                                               'antigravity is not installed or not on PATH'])

    def test_settings_and_the_command_choose_the_fallback(self):
        self.assertEqual(cc.config_errors(self.config), [])
        for wrong in ('codex', 'claude', 'cursor'):
            self.assertTrue(any('fallback is' in e for e in cc.config_errors({**self.config, 'fallback': wrong})), wrong)
        (self.repo / 'config').mkdir()
        (self.repo / cc.CONFIG).write_text(json.dumps(self.config))
        self.assertEqual(cc.fallbacks_of(cc.load_config(self.repo)), ['antigravity'])
        self.assertEqual(cc.fallbacks_of(cc.load_config(self.repo, fallback='none')), [])
        # A --second that is the settings' fallback leaves the run without one; one named too must differ.
        self.assertEqual(cc.fallbacks_of(cc.load_config(self.repo, 'antigravity')), [])
        self.assertEqual(cc.fallbacks_of(cc.load_config(self.repo, 'antigravity', 'codex')), ['codex'])
        with self.assertRaisesRegex(cc.RunError, 'fallback is'):
            cc.load_config(self.repo, fallback='codex')
        status = self.start(max_rounds=0)
        self.assertEqual((status['sides'][1]['fallbacks'], status['antigravity']['model']), (['antigravity'], 'gemini-4-neon'))
        self.assertIn('fallback: antigravity if codex hits its usage limit or cannot run', cc.summary(status))


class AgentsConfigTests(CrossCheckTestCase):
    """config/agents.json: a step's agent and ordered fallbacks, when they take over, the clients; without it the same
    from config/cross-check.json."""
    def setUp(self):
        super().setUp()
        (self.repo / 'config').mkdir()
        (self.repo / cc.CONFIG).write_text(json.dumps(self.config))
        self.template = external_agents()

    def write(self, agents):
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(agents))

    def test_template_is_valid_and_the_pack_uses_it(self):
        template = json.loads((cc.ROOT / 'templates/agents.json').read_text())
        self.assertEqual(cc.agents_errors(template), [])
        self.assertEqual(json.loads((cc.ROOT / cc.AGENTS_CONFIG).read_text()), template)
        self.assertEqual(set(template['steps']), {*cc.STEPS, *cc.REVIEW_STEPS})
        self.assertEqual(template['fallback_on'], list(cc.TRIGGERS))
        self.assertEqual(template['weak'], list(cc.DEFAULT_WEAK))
        self.assertEqual(cc.step_of(template, 'queue.held-review'), template['steps'][cc.DEFAULT_STEP])
        # Claude Code gives the first review of every level and tier (user decisions 2027-01-01, #335).
        self.assertEqual(cc.step_chain(template, 'parallel.review-low'), ['subagent:ap-reviewer'])
        for step in (cc.REVIEW_STEP, 'parallel.review', 'parallel.review-deep'):
            self.assertEqual(cc.step_chain(template, step), ['code-review', 'subagent:ap-reviewer'])
        # The second review of a high tier is another vendor's; a fixup's review stays on the cheaper external models.
        self.assertEqual(cc.step_chain(template, 'parallel.review-2'), ['codex', 'antigravity', 'opencode'])
        self.assertEqual(cc.step_chain(template, 'parallel.review-fixup'), ['codex', 'antigravity', 'opencode'])
        self.write(template)
        for step, codex in (('parallel.review-2', {'model': 'gpt-6.3-astra', 'effort': 'high'}),
                            ('parallel.review-fixup', {'model': 'gpt-6.1-terra', 'effort': 'medium'})):
            self.assertEqual(cc.load_config(self.repo, step=step, review=True)['codex'], codex)
        for step, model in ((cc.REVIEW_STEP, 'sonnet'), ('parallel.review', 'sonnet'), ('parallel.review-deep', 'opus')):
            self.assertEqual(cc.load_config(self.repo, step=step, review=True)['code-review'], {'model': model, 'effort': 'xhigh'})

    def test_a_project_without_the_fixup_step_keeps_its_light_one(self):
        args = argparse.Namespace(command='review', fixup=True, since='HEAD', level=None, step=None, second=None)
        self.write(self.template)
        self.assertEqual(cc.level_plan(self.repo, args)['step'], 'parallel.review-low')
        del self.template['steps']['parallel.review-low']
        self.write(self.template)
        self.assertEqual(cc.level_plan(self.repo, args)['step'], cc.REVIEW_STEP)

    def test_a_step_may_override_the_clients_for_itself_only(self):
        self.write(self.template)
        low = cc.load_config(self.repo, step='parallel.review-low', review=True)
        self.assertEqual(low['codex'], {'model': 'gpt-6.1-terra', 'effort': 'medium'})
        self.assertEqual(low['antigravity'], {'model': 'gemini-4-hydrogen', 'effort': 'medium'})
        normal = cc.load_config(self.repo, step='parallel.review', review=True)
        self.assertEqual(normal['codex']['model'], 'gpt-6.2-sol')
        self.assertEqual(normal['antigravity']['model'], 'gemini-4-neon')
        self.assertEqual(low['opencode'], normal['opencode'])
        self.assertEqual(cc.step_chain(self.template, 'parallel.review-low'), ['codex', 'antigravity', 'opencode'])

    def test_a_step_clients_key_merges_per_client_and_follows_inherit(self):
        self.template['steps']['parallel.review-low']['clients'] = {'codex': {'effort': 'high'}}
        self.template['steps']['queue.held-review'] = {'inherit': 'parallel.review-low'}
        self.write(self.template)
        config = cc.load_config(self.repo, step='queue.held-review', review=True)
        self.assertEqual(config['codex'], {'model': 'gpt-6.2-sol', 'effort': 'high'})

    def test_a_step_effort_keeps_the_model_from_cross_check_json(self):
        # A project without clients.codex in config/agents.json takes Codex's section from config/cross-check.json;
        # a step that sets only the effort must not drop that model.
        (self.repo / cc.CONFIG).write_text(json.dumps({**self.config, 'codex': {'model': 'gpt-legacy', 'effort': 'low'}}))
        del self.template['clients']['codex']
        self.template['steps']['parallel.review-low']['clients'] = {'codex': {'effort': 'high'}}
        self.write(self.template)
        config = cc.load_config(self.repo, step='parallel.review-low', review=True)
        self.assertEqual(config['codex'], {'model': 'gpt-legacy', 'effort': 'high'})
        self.assertEqual(cc.load_config(self.repo, step='parallel.review', review=True)['codex'],
                         {'model': 'gpt-legacy', 'effort': 'low'})

    def test_a_step_of_two_sides_may_take_clients(self):
        self.template['steps'][cc.DEFAULT_STEP]['clients'] = {'codex': {'model': 'gpt-side', 'effort': 'low'}}
        self.write(self.template)
        self.assertEqual(cc.load_config(self.repo)['codex'], {'model': 'gpt-side', 'effort': 'low'})
        self.assertEqual(cc.load_config(self.repo, step='parallel.review', review=True)['codex']['model'], 'gpt-6.2-sol')

    def test_bad_step_clients_are_refused(self):
        for bad in ({'nobody': {'model': 'x'}}, {'codex': 'gpt'}, {'codex': {'speed': 1}}, ['codex']):
            with self.subTest(bad=bad):
                self.template['steps']['parallel.review-low']['clients'] = bad
                self.assertTrue(any('steps.parallel.review-low.clients' in e for e in cc.agents_errors(self.template)))
        self.template['steps']['parallel.review-low']['clients'] = {'codex': {'effort': 'extreme'}}
        self.write(self.template)
        with self.assertRaisesRegex(cc.RunError, 'codex.effort'):
            cc.load_config(self.repo, step='parallel.review-low', review=True)

    def test_the_command_line_effort_still_beats_the_step_clients(self):
        self.template['steps'][cc.DEFAULT_STEP]['clients'] = {'codex': {'effort': 'low'}}
        self.write(self.template)
        self.config = cc.load_config(self.repo)
        self.assertEqual(self.config['codex']['effort'], 'low')
        self.start(max_rounds=0, efforts={'codex': 'high'})
        self.assertIn('model_reasoning_effort=high', self.calls('codex')[0]['argv'])

    def test_without_it_everything_comes_from_cross_check_json_as_before(self):
        self.config.update(second='antigravity', fallback='codex')
        (self.repo / cc.CONFIG).write_text(json.dumps(self.config))
        config = cc.load_config(self.repo)
        self.assertEqual((config['chain'], config['fallback_on']), (['antigravity', 'codex'], ['limit', 'not_ready']))
        for step in ('parallel.review', 'queue.held-review'):
            self.assertEqual(cc.load_config(self.repo, step=step)['chain'], ['antigravity', 'codex'])
        # The queue's task review stays with the reviewer subagent, as before the file.
        self.assertEqual(cc.load_config(self.repo, review=True)['chain'], ['subagent:ap-reviewer'])
        del self.config['fallback'], self.config['second']
        (self.repo / cc.CONFIG).write_text(json.dumps(self.config))
        self.assertEqual(cc.load_config(self.repo)['chain'], ['codex'])

    def test_it_names_the_chain_the_triggers_and_the_clients(self):
        self.template['clients']['codex'] = {'model': 'gpt-other', 'effort': 'high'}
        self.write(self.template)
        config = cc.load_config(self.repo, step='parallel.review')
        self.assertEqual((config['second'], config['fallbacks']), ('codex', ['antigravity', 'opencode']))
        self.assertEqual(config['fallback_on'], list(cc.TRIGGERS))
        self.assertEqual(config['codex'], {'model': 'gpt-other', 'effort': 'high'})
        # A client it does not name keeps the section of config/cross-check.json; fallback_on absent: all triggers.
        del self.template['clients']['antigravity'], self.template['fallback_on']
        self.write(self.template)
        config = cc.load_config(self.repo)
        self.assertEqual(config['antigravity'], self.config['antigravity'])
        self.assertEqual(config['fallback_on'], list(cc.TRIGGERS))

    def test_the_command_line_overrides_the_step(self):
        self.write(self.template)
        # A step of one agent; the default step has two sides (SidesTests).
        load = lambda *args, step='parallel.review': cc.load_config(self.repo, *args, step=step)['chain']
        self.assertEqual(load('antigravity'), ['antigravity', 'opencode'])
        self.assertEqual(load(None, 'opencode,antigravity'), ['codex', 'opencode', 'antigravity'])
        self.assertEqual(load('opencode', 'none'), ['opencode'])
        self.assertEqual(load(), ['codex', 'antigravity', 'opencode'])
        for second, fallback in ((None, 'codex'), (None, 'antigravity,antigravity'), ('codex', 'claude')):
            with self.assertRaisesRegex(cc.RunError, 'fallback is'):
                load(second, fallback)
        with self.assertRaisesRegex(cc.RunError, 'no step nope'):
            load(step='nope')
        self.assertEqual(cc.fallback_list('codex, opencode'), 'codex, opencode')
        for wrong in ('cursor', 'codex,cursor', ''):
            with self.assertRaises(argparse.ArgumentTypeError):
                cc.fallback_list(wrong)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cc.main(['check', '--fallback', 'codex,cursor'])

    def test_a_subagent_stays_last_after_the_command_line(self):
        # Without agents.json the review step is the reviewer subagent alone.
        load = lambda *args, **kwargs: cc.load_config(self.repo, *args, review=True, **kwargs)['chain']
        self.assertEqual(load(fallback='codex'), ['codex', 'subagent:ap-reviewer'])
        self.assertEqual(load('antigravity'), ['antigravity', 'subagent:ap-reviewer'])
        self.write(self.template)
        self.assertEqual(load(fallback='opencode'), ['codex', 'opencode', 'subagent:ap-reviewer'])
        self.assertEqual(load(fallback='none'), ['codex', 'subagent:ap-reviewer'])
        self.assertEqual(load('opencode'), ['opencode', 'antigravity', 'subagent:ap-reviewer'])
        self.assertEqual(load('opencode', 'none'), ['opencode', 'subagent:ap-reviewer'])

    def test_weak_names_clients_or_their_models(self):
        # A space around the model would never match a run's model, so the mark would be lost without a word.
        for wrong in ('opencode', ['cursor'], ['opencode:'], ['opencode: auto-free'], ['opencode:auto-free '], [1], None):
            with self.subTest(wrong=wrong):
                self.assertTrue(any(e.startswith('weak is a list') for e in
                                    cc.agents_errors({**self.template, 'weak': wrong})))
        for right in ([], ['codex'], ['code-review:haiku'], ['opencode:ollama/qwen3.5:2b']):
            self.assertEqual(cc.agents_errors({**self.template, 'weak': right}), [])

    def test_a_missing_weak_takes_the_default(self):
        load = lambda: cc.load_config(self.repo, review=True)['weak']
        self.assertEqual(load(), ['opencode:auto-free'])   # without agents.json
        self.write({k: v for k, v in self.template.items() if k != 'weak'})
        self.assertEqual(load(), ['opencode:auto-free'])
        self.write({**self.template, 'weak': []})
        self.assertEqual(load(), [])

    def test_effort_leaves_the_opencode_variant_alone(self):
        self.write(self.template)
        seen = []

        def started(*args, **kwargs):
            seen.append(args[7])
            raise cc.RunError('stop')

        for argv in (['start', '--effort', 'high'], ['start', '--effort', 'high', '--opencode-effort', 'max']):
            with patch.object(cc, 'ROOT', self.repo), patch.object(cc, 'start', started), \
                    patch('sys.stdin', io.StringIO('task')), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cc.main(argv), 1)
        self.assertEqual([(e['codex'], e['antigravity'], e['opencode']) for e in seen],
                         [('high', 'high', None), ('high', 'high', 'max')])

    def test_resume_takes_the_chain_of_the_run_not_the_current_step(self):
        self.behave(claude=['fail', 'ok'])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'failed')
        # The default step now names a client without a model; the run's own chain is codex alone.
        self.write({**self.template, 'clients': {**self.template['clients'], 'opencode': {'model': None}}})
        with self.assertRaisesRegex(cc.RunError, 'opencode.model'):
            cc.load_config(self.repo)
        out = io.StringIO()
        with patch.object(cc, 'ROOT', self.repo), contextlib.redirect_stdout(out):
            self.assertEqual(cc.main(['resume', status['run']]), 0, out.getvalue())
            self.assertEqual(cc.main(['status', status['run']]), 0)
        self.assertEqual(cc.read_status(Path(status['folder']))['agents'], ['claude', 'codex'])

    def test_an_error_names_the_file_that_holds_it(self):
        clients = self.template['clients']
        def error(agents, **config):
            self.write(agents)
            (self.repo / cc.CONFIG).write_text(json.dumps({**self.config, **config}))
            with self.assertRaises(cc.RunError) as raised:
                cc.load_config(self.repo)
            return str(raised.exception)
        self.assertEqual(error({**self.template, 'clients': {**clients, 'codex': {'model': None}}}),
                         'config/agents.json: codex.model must name one model (no list, no default)')
        self.assertEqual(error({**self.template, 'clients': {**clients, 'codex': {'model': None}}}, rounds=-1),
                         'config/cross-check.json: rounds is a whole number from 0; '
                         'config/agents.json: codex.model must name one model (no list, no default)')
        steps = self.template['steps']
        own = {**steps, cc.DEFAULT_STEP: {**steps[cc.DEFAULT_STEP], 'clients': {'codex': {'effort': 'huge'}}}}
        self.assertTrue(error({**self.template, 'steps': own}).startswith('config/agents.json: codex.effort: '))
        # A client agents.json says nothing about keeps the section, and the error, of cross-check.json.
        without = {**self.template, 'clients': {name: found for name, found in clients.items() if name != 'codex'}}
        self.assertEqual(error(without, codex={'model': None}),
                         'config/cross-check.json: codex.model must name one model (no list, no default)')
        # One that neither file sets belongs in agents.json, also when the step sets its effort.
        for step_clients in ({}, {'codex': {'effort': 'high'}}):
            own = {**steps, cc.DEFAULT_STEP: {**steps[cc.DEFAULT_STEP], 'clients': step_clients}}
            self.config.pop('codex', None)
            self.assertEqual(error({**without, 'steps': own}),
                             'config/agents.json: codex.model must name one model (no list, no default)')
        (self.repo / cc.AGENTS_CONFIG).unlink()
        with self.assertRaisesRegex(cc.RunError, '^config/cross-check.json: no step nowhere$'):
            (self.repo / cc.CONFIG).write_text(json.dumps(self.config))
            cc.load_config(self.repo, step='nowhere')

    def test_a_wrong_fallback_of_the_command_line_names_the_option(self):
        rule = 'fallback is codex, antigravity, opencode other than the second agent, each once, or none'
        def error(**options):
            with self.assertRaises(cc.RunError) as raised:
                cc.load_config(self.repo, **options)
            return str(raised.exception)
        self.write(self.template)
        for wrong in ('codex,codex', 'claude'):
            self.assertEqual(error(fallback=wrong, review=True), f'--fallback: {rule}')
        self.assertEqual(error(second='codex', fallback='codex', review=True), f'--fallback: {rule}')
        # What the file says stays the file's error, beside the option's and under an option that did not cause it.
        (self.repo / cc.AGENTS_CONFIG).unlink()
        (self.repo / cc.CONFIG).write_text(json.dumps({**self.config, 'rounds': -1}))
        self.assertEqual(error(fallback='codex'),
                         f'--fallback: {rule}; config/cross-check.json: rounds is a whole number from 0')
        (self.repo / cc.CONFIG).write_text(json.dumps({**self.config, 'fallback': 'cursor'}))
        for options in ({}, {'second': 'antigravity'}, {'pair': ['antigravity', 'codex']}):
            self.assertIn(f'config/cross-check.json: {rule}', error(**options))

    def test_a_malformed_step_is_told_what_is_wrong_with_it(self):
        def errors(step):
            return cc.agents_errors({**self.template, 'steps': {**self.template['steps'], 'x': step}})
        self.assertEqual(errors({'agent': 'codex', 'fallback': ['antigravity']}),
                         ['steps.x: no key fallback; a step has "agent", "fallbacks" and "clients"'])
        self.assertEqual(errors({'agent': 'codex', 'fallbacks': 'antigravity'}), ['steps.x: "fallbacks" is a list'])
        self.assertEqual(errors({'agent': 'cursor'}),
                         ['steps.x: each agent is codex, antigravity, opencode, code-review, subagent:NAME or skill:NAME'])
        pair = [{'agent': 'claude'}, {'agent': 'codex'}]
        self.assertEqual(errors({'sides': pair, 'clients': {'codex': {'effort': 'high'}}}), [])
        self.assertEqual(errors({'sides': pair[:1], 'clients': {}}),
                         ['steps.x.sides is a list of two {"agent", "fallbacks"}'])
        self.assertEqual(errors({'sides': pair, 'agent': 'codex'}), ['steps.x: no key agent; a step of two sides has "sides" and "clients"'])

    def test_check_of_a_tier_refuses_a_pair(self):
        self.write(self.template)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, out = self.check_review('--tier', 'normal', '--mode', 'group', '--pair', 'claude,codex')
        self.assertEqual(code, 1, out)
        self.assertIn('leave out --pair', err.getvalue())

    def test_a_cross_check_run_takes_external_agents_only(self):
        self.write(self.template)
        with self.assertRaisesRegex(cc.RunError, 'step queue.task-review names subagent:ap-reviewer'):
            cc.load_config(self.repo, step=cc.REVIEW_STEP)
        config = cc.load_config(self.repo, review=True)
        self.assertEqual((config['chain'][-1], config['fallbacks']), ('subagent:ap-reviewer', ['antigravity']))

    def check_review(self, *args):
        out = io.StringIO()
        with patch.object(cc, 'ROOT', self.repo), contextlib.redirect_stdout(out):
            code = cc.main(['check', '--review', *args])
        return code, out.getvalue()

    def test_check_review_accepts_a_step_that_ends_in_a_subagent(self):
        # Plain check refuses queue.task-review (a cross-check run takes no subagent); --review walks it as review does.
        self.write(self.template)
        code, out = self.check_review('--step', cc.REVIEW_STEP)
        self.assertEqual(code, 0, out)
        self.assertIn('review uses codex (Codex)', out)
        (self.bin / 'codex').unlink()
        (self.bin / 'agy').unlink()
        (self.bin / 'opencode').unlink()
        code, out = self.check_review()
        self.assertEqual(code, 0, out)
        self.assertIn('codex: not ready', out)
        self.assertIn('review uses the subagent ap-reviewer', out)
        # A step without a subagent fails when none of its agents is ready.
        code, out = self.check_review('--step', 'parallel.review-2')
        self.assertEqual(code, 1, out)
        self.assertIn('review: no agent of step parallel.review-2 can answer', out)

    def test_a_skill_of_the_session_may_only_end_the_chain_of_a_step_of_one_agent(self):
        steps = self.template['steps']

        def errors(name, step):
            return cc.agents_errors({**self.template, 'steps': {**steps, name: step}})

        for step in ({'agent': 'codex', 'fallbacks': ['antigravity', 'skill:code-review']}, {'agent': 'skill:code-review'}):
            self.assertEqual(errors(cc.REVIEW_STEP, step), [])
        for step in ({'agent': 'skill:code-review', 'fallbacks': ['codex']},
                     {'agent': 'codex', 'fallbacks': ['skill:code-review', 'subagent:ap-reviewer']}):
            self.assertIn('a subagent or a skill can only be the last entry', ' '.join(errors(cc.REVIEW_STEP, step)))
        self.assertIn('or skill:NAME', ' '.join(errors(cc.REVIEW_STEP, {'agent': 'skill:'})))
        for side in ({'agent': 'skill:code-review'}, {'agent': 'codex', 'fallbacks': ['skill:code-review']}):
            self.assertIn('no subagent or skill', ' '.join(errors(cc.DEFAULT_STEP, {'sides': [{'agent': 'antigravity'}, side]})))
        self.write({**self.template, 'steps': {**steps, cc.REVIEW_STEP: {'agent': 'codex', 'fallbacks': ['skill:code-review']}}})
        with self.assertRaisesRegex(cc.RunError, 'names skill:code-review; a cross-check run takes'):
            cc.load_config(self.repo, step=cc.REVIEW_STEP)
        # The command line replaces the external agents only.
        self.assertEqual(cc.load_config(self.repo, 'antigravity', 'none', review=True)['chain'],
                         ['antigravity', 'skill:code-review'])

    def test_code_review_is_an_agent_of_review_steps_only_and_names_its_effort(self):
        steps = self.template['steps']

        def write(**section):
            self.write({**self.template, 'steps': {**steps, cc.REVIEW_STEP: {
                'agent': 'code-review', 'fallbacks': ['codex'], 'clients': {'code-review': section}}}})

        write(model='sonnet', effort='xhigh')
        config = cc.load_config(self.repo, review=True)
        self.assertEqual((config['chain'], config['code-review']),
                         (['code-review', 'codex'], {'model': 'sonnet', 'effort': 'xhigh'}))
        self.assertEqual(cc.with_effort(config, config['chain'], 'high')['code-review']['effort'], 'high')
        self.assertIn("review uses code-review (Claude Code's /code-review), model sonnet", self.check_review()[1])
        with self.assertRaisesRegex(cc.RunError, 'names code-review; a cross-check run takes codex, antigravity, opencode only'):
            cc.load_config(self.repo, step=cc.REVIEW_STEP)
        for section, why in (({'model': 'sonnet'}, 'code-review.effort must name'), ({'effort': 'high'}, 'code-review.model'),
                             ({'model': 'sonnet', 'effort': 'ultra'}, 'code-review.effort: claude takes')):
            write(**section)
            with self.subTest(section=section), self.assertRaisesRegex(cc.RunError, f'config/agents.json: {why}'):
                cc.load_config(self.repo, review=True)
        self.assertIn('each agent is', ' '.join(cc.agents_errors({**self.template, 'steps': {**steps, cc.DEFAULT_STEP: {
            'sides': [{'agent': 'code-review'}, {'agent': 'codex'}]}}})))

    def test_check_review_accepts_a_step_that_ends_in_a_skill(self):
        self.template['steps'][cc.REVIEW_STEP]['fallbacks'] = ['skill:code-review']
        self.write(self.template)
        self.assertIn('review uses codex (Codex)', self.check_review()[1])
        (self.bin / 'codex').unlink()
        code, out = self.check_review()
        self.assertEqual(code, 0, out)
        self.assertIn('review uses the skill code-review', out)

    def test_errors(self):
        steps = self.template['steps']
        for change, message in (
                ({'fallback_on': ['limit', 'crash']}, 'fallback_on'),
                ({'clients': {'cursor': {'model': 'm'}}}, 'clients'),
                ({'steps': {**steps, 'cross-check.second': {'agent': 'claude'}}}, 'each agent is'),
                ({'steps': {**steps, 'cross-check.second': {'agent': 'codex', 'fallbacks': ['codex']}}}, 'once'),
                ({'steps': {**steps, cc.REVIEW_STEP: {'agent': 'subagent:ap-reviewer', 'fallbacks': ['codex']}}},
                 'only be the last'),
                ({'steps': {**steps, 'parallel.review': {'inherit': 'nope'}}}, 'inherit names another step'),
                ({'steps': {**steps, 'a': {'inherit': 'b'}, 'b': {'inherit': 'a'}}}, 'circle'),
                ({'steps': {}}, 'steps maps'),
                ({'steps': {**steps, 'cross-check.second': {'agent': 'codex', 'fallbacks': 5}}}, '"fallbacks" is a list'),
                ({'steps': {**steps, 'parallel.review': {'inherit': []}}}, 'inherit names another step')):
            with self.subTest(message):
                self.write({**self.template, **change})
                with self.assertRaisesRegex(cc.RunError, message):
                    cc.load_config(self.repo)
        # A client of the chain needs its model; an OpenCode effort is a variant of a model that names none.
        clients = self.template['clients']
        for client, message in (({'opencode': {'model': None}}, 'opencode.model'),
                                ({'opencode': {'model': 'p/m#x', 'effort': 'high'}}, 'opencode.effort')):
            self.write({**self.template, 'clients': {**clients, **client}})
            with self.assertRaisesRegex(cc.RunError, message):
                cc.load_config(self.repo)


class ChainTests(CrossCheckTestCase):
    """The ordered fallbacks: each trigger of fallback_on passes the second role on, in order, once per agent."""
    def setUp(self):
        super().setUp()
        self.config.update(fallbacks=['antigravity', 'opencode'], fallback_on=list(cc.TRIGGERS),
                           opencode={'model': 'opencode/free', 'effort': None})

    def test_the_chain_goes_on_in_order_and_records_each_switch(self):
        self.behave(codex=['limit'], agy=['auth'])
        status = self.start(max_rounds=1)
        self.assertEqual((status['status'], self.slept, status['agents']), ('done', [], ['claude', 'opencode']))
        self.assertEqual([(m['from'], m['to'], m['round'], m['on']) for m in status['switch']],
                         [('codex', 'antigravity', 0, 'limit'), ('antigravity', 'opencode', 0, 'auth')])
        self.assertEqual(cc.members(status), ('claude', 'codex', 'antigravity', 'opencode'))
        self.assertEqual((cc.agent_at(status, 1, 0), cc.agent_at(status, 1, 1)), ('opencode', 'opencode'))
        self.assertEqual(sorted(p.name for p in Path(status['folder']).glob('0*-result.md')),
                         ['00-claude-result.md', '00-opencode-result.md', '01-claude-result.md', '01-opencode-result.md'])
        text = cc.summary(status)
        self.assertIn('fallback: Antigravity took over from Codex in round 0; why: codex hit a usage', text)
        self.assertIn('fallback: OpenCode took over from Antigravity in round 0 and kept the side to the end; why: '
                      'agy', text)
        self.assertIn('| OpenCode | opencode/free | default |', text)
        self.assertIn('$0.03', text)
        self.assertNotIn('fallback: opencode if', text)

    def test_a_later_switch_tells_the_next_round_who_wrote_what(self):
        self.behave(codex=['ok', 'limit'], agy=['model'])
        status = self.start(max_rounds=2)
        self.assertEqual(status['status'], 'done')
        self.assertEqual([(m['from'], m['to'], m['round']) for m in status['switch']],
                         [('codex', 'antigravity', 1), ('antigravity', 'opencode', 1)])
        first, second = self.calls('opencode')[0]['stdin'], self.calls('opencode')[1]['stdin']
        self.assertIn('In round 1 Antigravity took over from Codex, which hit its usage limit', first)
        self.assertIn('In round 1 OpenCode took over from Antigravity, which refused its model', first)
        self.assertIn('written by Codex: check it like your own', first)
        self.assertRegex(first, r'(?s)<your-previous-answer>.*# codex answer')
        self.assertNotIn('written by', second)
        self.assertEqual(cc.agent_at(status, 1, 0), 'codex')

    def test_the_chain_runs_out(self):
        self.behave(codex=['auth'], agy=['auth'], opencode=['error'])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'failed')
        self.assertIn('opencode, round 0: opencode exited 0: invalid api key', status['error'])
        self.assertEqual((len(self.calls('codex')), len(self.calls('agy')), len(self.calls('opencode'))), (1, 1, 1))
        # A usage limit of the last one waits for its reset; an agent that already answered never comes back.
        self.behave(codex=['limit'], agy=['limit'], opencode=['limit', 'ok'])
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], self.slept, status['agents'][1]), ('done', [120], 'opencode'))

    def test_each_trigger_passes_the_role_on_only_when_fallback_on_has_it(self):
        self.config['timeout_seconds'] = 2
        for step, trigger in (('limit', 'limit'), ('auth', 'auth'), ('model', 'model'), ('sleep', 'timeout')):
            for listed in (True, False):
                with self.subTest(trigger=trigger, listed=listed):
                    self.slept.clear()
                    self.behave(codex=[step, 'ok'])
                    self.config['fallback_on'] = [t for t in cc.TRIGGERS if listed or t != trigger]
                    status = self.start(max_rounds=0)
                    if listed:
                        self.assertEqual((status['status'], status['agents'][1], status['switch'][0]['on']),
                                         ('done', 'antigravity', trigger))
                    elif trigger == 'limit':
                        self.assertEqual((status['status'], status['agents'][1], self.slept), ('done', 'codex', [120]))
                    else:
                        self.assertEqual((status['status'], status['agents'][1]), ('failed', 'codex'))
        # Another error never passes the role on.
        self.config['fallback_on'] = list(cc.TRIGGERS)
        self.behave(codex=['fail'])
        self.assertEqual(self.start(max_rounds=0)['status'], 'failed')

    def test_a_client_that_cannot_run_is_skipped_at_start_and_later(self):
        (self.bin / 'codex').unlink()
        (self.bin / 'version').write_text('1.5.16')  # agy too old; the fake opencode is 1.5.16 too, also too old
        (self.bin / 'opencode').write_text(FAKE.replace('PYTHON', sys.executable).replace(
            "(here / 'version').read_text() if (here / 'version').exists() else ", ''))
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], status['agents'][1]), ('done', 'opencode'))
        self.assertEqual(status['switch'][0]['from'], 'codex')
        self.assertIn('agy 1.5.17 or newer is needed', status['switch'][0]['why'])
        # not_ready out of fallback_on: the run does not start.
        self.config['fallback_on'] = ['limit']
        with self.assertRaisesRegex(cc.RunError, 'codex is not installed'):
            self.start(max_rounds=0)

    def test_start_refuses_a_second_agent_that_cannot_run(self):
        (self.bin / 'version').write_text('2.3.1')
        self.config.update(second='opencode', fallbacks=[])
        with self.assertRaisesRegex(cc.RunError, 'OpenCode 2.3.2 or newer is needed'):
            self.start(max_rounds=0)
        # A fallback that is ready does not help when not_ready is not a trigger.
        self.config.update(fallbacks=['codex'], fallback_on=['limit'])
        with self.assertRaisesRegex(cc.RunError, 'OpenCode 2.3.2 or newer is needed'):
            self.start(max_rounds=0)
        self.assertEqual(self.calls('opencode'), [])

    def test_a_fallback_that_cannot_run_is_skipped_mid_run(self):
        (self.bin / 'version').write_text('1.5.16')  # agy too old; the fake opencode reads no version file
        (self.bin / 'opencode').write_text(FAKE.replace('PYTHON', sys.executable).replace(
            "(here / 'version').read_text() if (here / 'version').exists() else ", ''))
        self.behave(codex=['ok', 'limit'])
        status = self.start(max_rounds=1)
        self.assertEqual(status['status'], 'done')
        self.assertEqual([(m['from'], m['to'], m['round'], m['on']) for m in status['switch']],
                         [('codex', 'opencode', 1, 'limit')])
        self.assertTrue(status['fallback_skipped'].startswith('round 1: agy 1.5.17 or newer is needed'),
                        status['fallback_skipped'])
        self.assertEqual(self.calls('agy'), [])

    def test_opencode_starts_apart_reads_only_and_reports_its_usage(self):
        self.config.update(second='opencode', fallbacks=[])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'done')
        call = self.calls('opencode')[0]
        worktree = self.base() / status['run']
        self.assertNotEqual(Path(call['cwd']).resolve(), worktree.resolve())
        self.assertEqual(call['seen'], ['prompt.md'])
        self.assertIn(f'The folder {worktree}', call['stdin'])
        self.assertIn('give its absolute path', call['stdin'])
        rules = json.loads(call['env']['OPENCODE_CONFIG_CONTENT'])['permission']
        self.assertEqual(rules['external_directory'][f'{worktree}/**'], 'allow')
        self.assertNotEqual(call['env']['XDG_CONFIG_HOME'], os.environ.get('XDG_CONFIG_HOME'))
        self.assertFalse(Path(call['env']['XDG_CONFIG_HOME']).exists())
        # ~/.claude/CLAUDE.md and Claude skills, the start folder's settings and instructions and self-updates stay out.
        self.assertEqual([call['env'][name] for name in ('OPENCODE_DISABLE_CLAUDE_CODE', 'OPENCODE_DISABLE_PROJECT_CONFIG',
                                                         'OPENCODE_DISABLE_AUTOUPDATE')], ['1', '1', '1'])
        used = status['usage']['0']['opencode']
        self.assertEqual((used['cost_usd'], used['steps'], used['input_tokens'], used['output_tokens'],
                          used['cache_read_tokens']), (0.03, 1, 1200, 65, 100))
        self.assertTrue((Path(status['folder']) / '00-opencode-result.md').read_text().strip().endswith('```'))
        self.behave(opencode=['write'])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'failed')
        self.assertIn('the worktree changed during its run (written.txt)', status['error'])

    def test_a_status_from_before_the_chain_is_read(self):
        self.config.update(fallbacks=['antigravity'], fallback_on=list(cc.LEGACY_TRIGGERS))
        self.behave(codex=['ok', 'limit'])
        status = self.start(max_rounds=2)
        # As 0.97.0 wrote it: one switch as an object and one fallback, no fallbacks, fallback_on or step.
        status.update(switch=status['switch'][0], fallback='antigravity', status='failed', rounds=3)
        for key in ('sides', 'fallback_on', 'step'):
            del status[key]
        status['switch'] = {k: v for k, v in status['switch'].items() if k != 'side'}
        cc.write_status(Path(status['folder']), status)
        self.assertEqual((cc.members(status), cc.agent_at(status, 1, 0), cc.agent_at(status, 1, 2)),
                         (('claude', 'codex', 'antigravity'), 'codex', 'antigravity'))
        self.assertEqual((cc.chain_of(status), cc.fallbacks_left(status), cc.triggers_of(status)),
                         (['codex', 'antigravity'], [], ['limit', 'not_ready']))
        self.assertIn('fallback: Antigravity took over from Codex in round 1 and kept the side to the end', cc.summary(status))
        self.behave(agy=['limit', 'ok'])
        with contextlib.redirect_stdout(io.StringIO()):
            status = cc.resume(self.repo, self.config, status['run'], sleep=self.slept.append)
        self.assertEqual((status['status'], self.slept), ('done', [120]))


class FreeModelTests(CrossCheckTestCase):
    """OpenCode's auto-free: the free models `opencode models` lists, in order, the next after a limit or refused model."""
    def setUp(self):
        super().setUp()
        self.config.update(second='opencode', fallbacks=['antigravity'], fallback_on=list(cc.TRIGGERS),
                           opencode={'model': 'auto-free', 'effort': None})

    def models(self):
        return [c['argv'][c['argv'].index('-m') + 1] for c in self.calls('opencode')]

    def test_the_first_free_model_answers(self):
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], self.models()), ('done', ['opencode/a-free']))
        self.assertEqual(status['free_models'], [{'round': 0, 'model': 'opencode/a-free', 'skipped': []}])
        self.assertIn('opencode free model, round 0: opencode/a-free answered', cc.summary(status))

    def test_a_limit_or_a_refused_model_goes_on_to_the_next_free_model(self):
        for step in ('limit', 'model'):
            with self.subTest(step=step):
                (self.bin / 'calls.log').unlink(missing_ok=True)
                self.behave(opencode=[step, 'ok'])
                status = self.start(max_rounds=0)
                self.assertEqual((status['status'], status['agents'][1], self.slept), ('done', 'opencode', []))
                self.assertEqual(self.models(), ['opencode/a-free', 'opencode/b-free'])
                entry = status['free_models'][0]
                self.assertEqual((entry['model'], [s['model'] for s in entry['skipped']]),
                                 ('opencode/b-free', ['opencode/a-free']))
                self.assertIn('opencode free model, round 0: opencode/b-free answered; skipped opencode/a-free: opencode',
                              cc.summary(status))
                self.assertTrue((Path(status['folder']) / 'logs' / '00-opencode-free1.log').is_file())

    def test_when_every_free_model_fails_the_agent_fallback_takes_over(self):
        self.behave(opencode=['limit', 'model'])
        status = self.start(max_rounds=0)
        # The limited model stands for the run: a limit is a trigger as well, and the earliest reset is waited for.
        self.assertEqual((status['status'], status['agents'][1], status['switch'][0]['on']),
                         ('done', 'antigravity', 'limit'))
        self.assertEqual(self.models(), ['opencode/a-free', 'opencode/b-free'])
        entry = status['free_models'][0]
        self.assertEqual((entry['model'], [s['model'] for s in entry['skipped']]),
                         (None, ['opencode/a-free', 'opencode/b-free']))
        self.assertIn('opencode free model, round 0: none answered', cc.summary(status))

    def test_no_free_model_hands_over_without_a_run(self):
        (self.bin / 'models').write_text('opencode/paid\n')
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], status['agents'][1], self.calls('opencode')), ('done', 'antigravity', []))
        self.assertIn(cc.NO_FREE_MODEL, status['switch'][0]['why'])
        self.assertEqual(status['free_models'], [{'round': 0, 'model': None, 'skipped': []}])
        self.assertIn(cc.NO_FREE_MODEL, (Path(status['folder']) / 'logs' / '00-opencode.log').read_text())

    def test_a_list_that_cannot_be_read_is_no_refused_model(self):
        # Another error than a trigger: the run fails, naming the real cause, and no model is started.
        (self.bin / 'models-broken').write_text('')
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], self.calls('opencode')), ('failed', []))
        self.assertIn('opencode models exited 1: database is locked', status['error'])
        self.assertIn('database is locked', (Path(status['folder']) / 'logs' / '00-opencode.log').read_text())
        # A timeout of the list is the timeout trigger.
        timeout = cc.ar.Result(['opencode', 'models'], None, 'timeout', '', 'opencode models did not answer in 60 s')
        with patch.object(cc.ar, 'opencode_models', return_value=([], timeout)):
            status = self.start(max_rounds=0)
        self.assertEqual((status['status'], status['switch'][0]['on']), ('done', 'timeout'))
        # No opencode at all: not_ready.
        (self.bin / 'models-broken').unlink()
        self.assertEqual(cc.ar.opencode_models(['PATH'])[1], None)
        (self.bin / 'opencode').unlink()
        found, why = cc.ar.opencode_models(['PATH'])
        self.assertEqual((found, why.error), ([], 'missing_cli'))

    def test_the_listing_reports_a_timeout(self):
        (self.bin / 'models').write_text('opencode/a-free\n')
        self.assertEqual(cc.ar.opencode_models(['PATH']), (['opencode/a-free'], None))
        slow = self.bin / 'opencode'
        slow.write_text(f'#!{sys.executable}\nimport time\ntime.sleep(5)\n')
        found, why = cc.ar.opencode_models(['PATH'], timeout=1)
        self.assertEqual((found, why.error), ([], 'timeout'))
        self.assertIn('did not answer', why.summary())

    def test_the_next_free_model_continues_the_session_the_first_started(self):
        self.behave(opencode=['free-limit', 'ok'])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'done')
        first, second = self.calls('opencode')
        self.assertNotIn('--session', first['argv'])
        started = second['argv'][second['argv'].index('--session') + 1]
        self.assertTrue(started.startswith('opencode-'))
        # The saved session is the one the answer came from, which holds the first model's attempt too.
        self.assertEqual(status['sessions']['opencode'], started)

    def test_when_every_free_model_is_limited_the_earliest_reset_is_waited_for(self):
        self.config.update(fallbacks=[], max_limit_wait_seconds=120)
        for steps, order in ((['limit-5', 'limit-300', 'ok'], ['a', 'b', 'a']),
                             (['limit-300', 'limit-5', 'ok'], ['a', 'b', 'b'])):
            with self.subTest(steps=steps):
                (self.bin / 'calls.log').unlink(missing_ok=True)
                self.slept.clear()
                self.behave(opencode=steps)
                status = self.start(max_rounds=0)
                self.assertEqual((status['status'], self.slept), ('done', [65]), status.get('error'))
                # After the wait the list starts again from the model whose limit reset first.
                self.assertEqual(self.models(), [f'opencode/{name}-free' for name in order])
                self.assertEqual([entry['model'] for entry in status['free_models']],
                                 [None, f'opencode/{order[-1]}-free'])

    def test_resets_are_compared_as_points_in_time(self):
        # a-free resets 100 s after its attempt ended at 10, b-free 50 s after 70: a-free is first, 40 s from now.
        clock = iter((0, 10, 10, 70, 70))
        now = [0]

        def tick():
            now[0] = next(clock, now[0])
            return now[0]
        results = [ar.Result(['opencode'], 1, 'limit', '', '', reset=100), ar.Result(['opencode'], 1, 'limit', '', '', reset=50)]
        state = {}
        with patch.object(ar, 'opencode_models', return_value=(['opencode/a-free', 'opencode/b-free'], None)), \
                patch.object(ar, 'run', side_effect=results), patch.object(ccl, 'time', argparse.Namespace(monotonic=tick)):
            result = cc.launch(self.repo, self.config, 'opencode', self.repo, 'Check', Path(self.tmp.name) / 'l.log',
                               free_state=state)[0]
        self.assertEqual((result.model, state['next'], result.reset), ('opencode/a-free', 'opencode/a-free', 40))

    def test_a_reset_the_client_does_not_name_counts_from_the_end_of_its_own_attempt(self):
        # a-free ends at 0 without a reset time, b-free 40 s later with one in 300 s: a-free has 20 of its 60 s left.
        self.config.update(fallbacks=[], limit_wait_seconds=60, max_limit_wait_seconds=100)
        self.behave(opencode=['free-limit', 'limit-300', 'ok'])
        clock, run = [0], ar.run

        def timed(*args, **kwargs):
            if any('b-free' in str(arg) for arg in args[0]):
                clock[0] += 40
            return run(*args, **kwargs)
        with patch.object(ar, 'run', timed), patch.object(ccl, 'time', argparse.Namespace(monotonic=lambda: clock[0])):
            status = self.start(max_rounds=0)
        self.assertEqual((status['status'], self.slept), ('done', [80]), status.get('error'))
        self.assertIn('did not say when it resets', status['free_models'][0]['skipped'][0]['why'])

    def test_a_limit_without_a_reset_time_waits_as_the_settings_say(self):
        # Both the choice of the earliest model (launch) and the wait itself (runner) take limit_wait_seconds.
        self.config.update(fallbacks=[], limit_wait_seconds=60)
        self.behave(opencode=['free-limit', 'limit-300', 'ok'])
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], self.slept), ('done', [120]), status.get('error'))
        self.assertEqual(self.models(), ['opencode/a-free', 'opencode/b-free', 'opencode/a-free'])

    def test_a_refused_model_is_skipped_after_a_limit_wait(self):
        self.config.update(fallbacks=[])
        self.behave(opencode=['limit-30', 'model', 'ok'])
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], self.slept), ('done', [90]))
        self.assertEqual(self.models(), ['opencode/a-free', 'opencode/b-free', 'opencode/a-free'])

    def test_a_failure_names_the_log_of_its_own_attempt(self):
        self.config.update(fallbacks=[])
        self.behave(opencode=['model', 'fail'])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'failed')
        self.assertIn('00-opencode-free1.log', status['error'])

    def test_a_stop_starts_no_further_model(self):
        log = Path(self.tmp.name) / 'launch.log'
        with self.assertRaisesRegex(cc.RunError, 'opencode: stopped'):
            cc.launch(self.repo, self.config, 'opencode', self.repo, 'Check', log, stopped=lambda: True)
        self.assertEqual(self.calls('opencode'), [])
        self.behave(opencode=['limit', 'ok'])
        asked = []
        with self.assertRaisesRegex(cc.RunError, 'opencode: stopped') as stopped:
            cc.launch(self.repo, self.config, 'opencode', self.repo, 'Check', log,
                      stopped=lambda: asked.append(1) or len(asked) > 1)
        # The model that already ran keeps its usage record.
        cc.record_runs(self.repo, self.config, 'opencode', stopped.exception, None, None)
        self.assertEqual([(row['model'], row['status']) for row in run_usage.read_records(self.repo)],
                         [('opencode/a-free', 'limit')])
        self.assertEqual(self.models(), ['opencode/a-free'])

    def test_a_named_model_runs_once_as_before(self):
        self.config.update(opencode={'model': 'opencode/paid', 'effort': None}, fallbacks=[])
        self.behave(opencode=['model', 'ok'])
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], self.models()), ('failed', ['opencode/paid']))
        self.assertNotIn('free_models', status)

    def test_auto_free_takes_no_effort(self):
        with self.assertRaisesRegex(cc.RunError, 'opencode effort: OpenCode takes an effort only with a named model'):
            self.start(max_rounds=0, efforts={'opencode': 'high'})

    def test_check_prints_the_free_list(self):
        (self.repo / 'config').mkdir()
        (self.repo / cc.CONFIG).write_text(json.dumps(self.config))
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(external_agents()))
        for listing, expected in (('opencode/big-pickle\nopencode/paid\nopencode/x-free\n',
                                   '  free models, in this order: opencode/big-pickle, opencode/x-free'),
                                  ('opencode/paid\n', f'  {cc.NO_FREE_MODEL}')):
            (self.bin / 'models').write_text(listing)
            out = io.StringIO()
            with patch.object(cc, 'ROOT', self.repo), patch.object(cc, 'login_warning', return_value=None), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(cc.main(['check']), 0, out.getvalue())
            self.assertIn(f'fallback opencode: OpenCode, model auto-free, effort default; ready\n{expected}\n',
                          out.getvalue())


class ReviewTests(CrossCheckTestCase):
    """review: one read-only answer of the first ready agent of a step, else the subagent it ends in (exit 3)."""
    def setUp(self):
        super().setUp()
        (self.repo / 'config').mkdir()
        (self.repo / cc.CONFIG).write_text(json.dumps(self.config))
        # The CLI prints resolved paths; macOS temporary directories may use a symlink alias.
        self.output = Path(self.tmp.name).resolve() / 'run' / 'reviews' / 'T-1.md'

    def main(self, *args, brief='Review HEAD~1..HEAD for task T-1'):
        out = io.StringIO()
        with patch.object(cc, 'ROOT', self.repo), patch('sys.stdin', io.StringIO(brief)), contextlib.redirect_stdout(out):
            code = cc.main(['review', '--output', str(self.output), *args])
        return code, out.getvalue()

    def agents(self):
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(external_agents()))

    def code_review(self, *fallbacks):
        """A step of /code-review, and a second commit to review."""
        agents = external_agents()
        agents['steps'][cc.REVIEW_STEP] = {'agent': 'code-review', 'fallbacks': list(fallbacks),
                                           'clients': {'code-review': {'model': 'sonnet', 'effort': 'xhigh'}}}
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(agents))
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'second')
        return git(self.repo, 'rev-parse', 'HEAD')

    CODE_REVIEW_ANSWER = 'answer:```json\n' + json.dumps([
        {'file': 'app.py', 'line': 1, 'summary': 'Prints\n1.', 'failure_scenario': 'Any run.', 'severity': 'important'},
        {'file': 'b.py', 'line': None, 'summary': 'Old.', 'failure_scenario': 'x', 'severity': 'pre_existing'},
        {'file': 'c.py', 'line': 3, 'summary': 'Name.', 'failure_scenario': 'y', 'severity': 'nit'}], indent=1) + '\n```\n\nRead only.'

    def test_code_review_reviews_the_range_in_a_copy_as_the_benchmark_runs_it(self):
        head = self.code_review('codex')
        self.behave(claude=[self.CODE_REVIEW_ANSWER])
        code, out = self.main('--since', self.sha, '--author', 'claude')
        self.assertEqual(code, 0, out)
        call, = self.calls('claude')
        budget = self.config.get('max_budget_usd')
        self.assertEqual(['claude', *call['argv']], [
            *cc.claude_argv('code-review', '', 'xhigh', self.sha, 'sonnet'), '--strict-mcp-config',
            *(['--max-budget-usd', str(budget)] if budget else [])])
        self.assertEqual(call['stdin'], '')
        copy = Path(call['cwd'])
        self.assertEqual((copy.name, copy.parent.parent.resolve()), ('copy', self.base().resolve()))
        self.assertFalse(self.base().exists())
        text = self.output.read_text()
        self.assertTrue(text.startswith(f'<!-- review by code-review, model sonnet, reported unknown, effort xhigh, commit {head}, '
                                        'not independent: the author is also claude -->'), text[:300])
        self.assertIn('## fix before deploy\n\n1. `app.py:1` Prints 1.\n   Fails when: Any run.\n\n## low\n\n'
                      '2. `b.py` (pre-existing) Old.', text)
        self.assertEqual(len(cc.previous_findings(text)[0]), 3)
        rows = json.loads((self.output.parent / 'T-1-findings.json').read_text())
        self.assertEqual([(row['reference'], row['weight']) for row in rows],
                         [('app.py:1', 'MEDIUM'), ('b.py', 'LOW'), ('c.py:3', 'LOW')])
        self.assertIn(f'pr-comment: Review: code-review, not independent, {self.sha}..{head}, 0 blocking, 1 fix before deploy, '
                      '2 low', out)
        self.assertIn('/code-review read the range, not the brief', out)
        self.assertNotIn('the guard check', out)
        row, = self.usage_rows()
        self.assertEqual((row['client'], row['status'], row['ephemeral'], row['session']), ('claude', 'answered', False, 'claude-1'))
        record = run_usage.read_records(self.repo)[-1]
        self.assertEqual((record['client'], record['role'], record['effort'], record['start']),
                         ('claude', 'code-review', 'xhigh', self.sha))

    def test_code_review_says_the_guard_check_is_left(self):
        self.code_review()
        self.behave(claude=['answer:```json\n[]\n```'])
        code, out = self.main('--since', self.sha, '--level', '3')
        self.assertEqual(code, 0, out)
        self.assertIn('the level asks for the guard check, which /code-review does not make', out)
        self.assertIn('0 blocking, 0 fix before deploy, 0 low', out)

    def test_code_review_reads_a_copy_at_the_reviewed_commit(self):
        reviewed = self.code_review()
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'later')
        self.behave(claude=['answer:```json\n[]\n```'])
        seen, launch = [], cc.launch
        def spy(repo, config, agent, place, *args, **kwargs):
            seen.append((agent, git(place, 'rev-parse', 'HEAD'), git(place, 'for-each-ref')))
            return launch(repo, config, agent, place, *args, **kwargs)
        with patch.object(cc, 'launch', spy):
            code, out = self.main('--since', self.sha, '--ref', reviewed)
        self.assertEqual((code, seen), (0, [('code-review', reviewed, '')]), out)

    def test_from_code_review_takes_the_list_of_findings_only(self):
        finding = '```json\n[{"file": "a.py", "line": 1, "summary": "S", "severity": "important"}]\n```'
        for answer, counts in ((f'{finding}\n\nAn example:\n\n```json\n[]\n```', (0, 1, 0)),
                               (f'{finding}\n\n```json\n{{"a": 1}}\n```', (0, 1, 0)), ('```json\n[]\n```', (0, 0, 0)), ('(none)\n', (0, 0, 0))):
            with self.subTest(answer=answer):
                self.assertEqual(tuple(cc.findings_counts(cc.from_code_review(answer).removesuffix(cc.REVIEW_END))), counts)
        for answer in ('```json\n{}\n```', '```json\n""\n```', '```json\n[1]\n```', '```json\n[\n```', 'No issues found.',
                       '```json\n[]\n```\n\n```json\n{"error": "failed"}\n```'):
            with self.subTest(answer=answer):
                self.assertEqual(cc.from_code_review(answer), answer)

    def test_code_review_gives_way_without_a_committed_range_or_a_list(self):
        self.code_review('codex')
        for args in ((), ('--since', self.sha, '--with-changes')):
            with self.subTest(args=args):
                code, out = self.main(*args)
                self.assertEqual((code, self.calls('claude')), (0, []), out)
                self.assertIn('skipped code-review: not ready: it reviews a committed range', out)
                self.assertIn('review: codex (Codex) answered in', out)
        for answer in ('ok', 'answer:```json\n[{"file": "a", "severity": "new"}]\n```'):
            self.behave(claude=[answer])
            with self.subTest(answer=answer):
                code, out = self.main('--since', self.sha)
                self.assertIn('skipped code-review: an answer without its end line, likely cut off', out)
                self.assertIn('review: codex (Codex) answered in', out)
                self.assertFalse(self.base().exists())

    def test_code_review_runs_without_the_settings_of_the_reviewed_commit(self):
        for name in cc.PROJECT_SETTINGS:
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_text('{"hooks": {}}')
        git(self.repo, 'add', '-f', *cc.PROJECT_SETTINGS)
        git(self.repo, 'commit', '-q', '-m', 'settings')
        copy = cc.add_copy(self.repo, self.base(), cc.review_name(), git(self.repo, 'rev-parse', 'HEAD'))
        self.assertEqual([name for name in cc.PROJECT_SETTINGS if (copy / name).exists()], [])
        self.assertEqual(git(copy, 'status', '--porcelain'), '')
        self.assertIn('hooks', git(copy, 'show', 'HEAD:.mcp.json'))

    def test_a_busy_worktree_lock_does_not_lose_the_answer_of_code_review(self):
        copy = cc.add_copy(self.repo, self.base(), cc.review_name(), self.sha)
        with patch('cross_check_worktree.worktree_lock', side_effect=cc.RunError('busy')):
            cc.remove_copy(self.repo, copy)
        self.assertFalse(copy.parent.exists())

    def test_code_review_of_the_second_step_brings_its_model(self):
        self.code_review()
        agents = json.loads((self.repo / cc.AGENTS_CONFIG).read_text())
        agents['steps']['parallel.review-2'] = agents['steps'][cc.REVIEW_STEP]
        agents['steps'][cc.REVIEW_STEP] = {'agent': 'subagent:ap-reviewer'}
        for default in (None, {'model': 'haiku', 'effort': 'low'}):
            with self.subTest(default=default):
                if default:
                    agents['clients']['code-review'] = default
                (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(agents))
                self.behave(claude=[self.CODE_REVIEW_ANSWER])
                code, out = self.main('--since', self.sha, '--author', 'codex')
                self.assertEqual(code, 0, out)
                self.assertIn('review by code-review, model sonnet', self.output.read_text())

    def test_what_code_review_leaves_is_a_next_line_of_a_tier(self):
        self.code_review()
        agents = json.loads((self.repo / cc.AGENTS_CONFIG).read_text())
        agents['steps']['parallel.review'] = agents['steps'][cc.REVIEW_STEP]
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(agents))
        self.behave(claude=[self.CODE_REVIEW_ANSWER])
        code, out = self.main('--since', self.sha, '--tier', 'normal', '--mode', 'group')
        self.assertEqual(code, 3, out)
        self.assertIn('result 1: code-review reviewed in', out)
        self.assertIn('next: check yourself what /code-review did not read', out)

    def test_an_unknown_severity_of_code_review_ranks_high(self):
        answer = cc.from_code_review('```json\n[{"file": "a.py", "summary": "S", "severity": "critical"}]\n```')
        self.assertIn('Findings: 0 blocking, 1 fix before deploy, 0 low', answer)

    def test_clean_removes_the_copy_of_a_dead_review_only(self):
        dead = cc.add_copy(self.repo, self.base(), 'review-20261111-153000-999999999-1-1', self.sha)
        live = cc.add_copy(self.repo, self.base(), cc.review_name(), self.sha)
        self.assertEqual(cc.clean(self.repo, self.config), [dead.parent])
        self.assertEqual((dead.exists(), live.is_dir()), (False, True))

    def test_a_failed_diff_leaves_no_scratch_folder(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(tempfile, 'tempdir', folder), \
                patch.object(cc, 'uncommitted', side_effect=cc.RunError('git diff failed')):
            with self.assertRaisesRegex(cc.RunError, 'git diff failed'):
                cc.review(self.repo, cc.load_config(self.repo, review=True), 'Review it', self.output, with_changes=True)
            self.assertEqual(os.listdir(folder), [])

    def test_a_review_asks_antigravity_for_its_version_once(self):
        import check_clients
        config = {**cc.load_config(self.repo, review=True), 'chain': ['antigravity']}
        with patch.object(check_clients, 'client_version', wraps=check_clients.client_version) as asked:
            self.assertTrue(cc.review_check(self.repo, config)[1])
            self.assertEqual(asked.call_count, 1)
            asked.reset_mock()
            cc.review(self.repo, config, 'Review it', self.output)
            self.assertEqual(asked.call_count, 1)
        with patch.object(check_clients, 'client_version', return_value='0.0.1'):
            self.assertFalse(cc.review_check(self.repo, config)[1])   # an old one is still refused

    def test_the_first_ready_agent_answers_read_only(self):
        self.agents()
        code, out = self.main('--ref', 'HEAD')
        self.assertEqual(code, 0, out)
        self.assertIn('review: codex (Codex) answered in', out)
        text = self.output.read_text()
        self.assertTrue(text.startswith(f'<!-- review by codex, model gpt-6.2-sol, reported unknown (ephemeral Codex run), effort medium, '
                                        f'commit {self.sha}'))
        self.assertIn('# codex answer', text)
        prompt = self.calls('codex')[0]['stdin']
        self.assertIn('<brief>\nReview HEAD~1..HEAD for task T-1\n</brief>', prompt)
        self.assertIn('Read-only: do not write', prompt)
        self.assertNotIn('{{', prompt)
        argv = self.calls('codex')[0]['argv']
        self.assertEqual(argv[argv.index('-s') + 1], 'read-only')
        self.assertTrue((self.output.parent / 'T-1-logs' / 'codex.log').is_file())
        self.assertEqual(self.calls('claude'), [])
        # The worktree is gone.
        self.assertFalse(any(p.name.startswith('review-') for p in cc.listed_worktrees(self.repo)))

    def test_the_header_names_the_model_the_client_reported_and_warns_on_another(self):
        self.agents()
        self.behave(codex=['limit'])
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertIn('model gemini-4-neon, reported gemini-4-neon, effort', self.output.read_text().splitlines()[0])
        self.assertNotIn('warning', out)
        self.behave(codex=['limit'], agy=['other-model'])
        code, out = self.main()
        self.assertIn('model gemini-4-neon, reported gemini-other, effort', self.output.read_text().splitlines()[0])
        self.assertIn('warning: antigravity reported model gemini-other, not gemini-4-neon', out)

    def usage_rows(self):
        return [json.loads(line) for line in cc.review_usage_path(self.repo).read_text().splitlines()]

    def run_records(self):
        return run_usage.read_records(self.repo)

    def test_each_run_leaves_a_usage_record_with_the_task_and_level(self):
        self.agents()
        self.behave(codex=['limit'])
        code, out = self.main('--task', 'T-1', '--level', '2', '--reason', 'ordinary logic')
        self.assertEqual(code, 0, out)
        failed, answered = self.run_records()
        self.assertEqual((failed['client'], failed['status']), ('codex', 'limit'))
        self.assertEqual((answered['client'], answered['status'], answered['role']), ('antigravity', 'answered', 'review'))
        for row in (failed, answered):
            self.assertEqual((row['task'], row['level'], row['reason'], row['sha']),
                             ('T-1', '2', 'ordinary logic', self.sha))
        self.assertIn(f"usage record: {answered['run']}; once its findings", out)

    def test_a_named_step_with_a_level_and_a_start_records_all_three(self):
        # What the /ap-parallel texts run: the tier's step, its check level and the commit the range starts after.
        self.agents()
        self.levels(levels={'3': {'effort': 'high'}})
        (self.repo / 'app.py').write_text('print(2)\n')
        git(self.repo, 'commit', '-q', '-am', 'the task')
        head = git(self.repo, 'rev-parse', 'HEAD')
        code, out = self.main('--step', 'parallel.review-2', '--level', '3', '--since', self.sha, '--task', 'T-1')
        self.assertEqual(code, 0, out)
        row = self.run_records()[-1]
        self.assertEqual([row[key] for key in ('step', 'level', 'effort', 'start', 'sha', 'task')],
                         ['parallel.review-2', '3', 'high', self.sha, head, 'T-1'])
        self.assertNotIn('also a review', out)
        self.assertIn(f'{self.sha}..{head}', out.split('pr-comment: ')[1])

    def test_a_level_the_project_refuses_stops_before_any_agent_and_the_step_alone_still_reviews(self):
        # What the /ap-parallel texts tell the coordinator on this exit 1: the same command without --level.
        self.agents()
        for own, said in (({'needs_reason': True}, 'cross-check: level 3 needs --reason'),
                          ({'check': 'cross-check', 'steps': ['cross-check.second']}, 'cross-check: level 3 is a cross-check')):
            with self.subTest(own=own):
                self.levels(levels={'3': own})
                self.assertIn(said, self.refused('--step', 'parallel.review-2', '--level', '3', '--since', 'HEAD'))
                self.assertEqual(self.calls(), [])
        code, out = self.main('--step', 'parallel.review-2', '--since', 'HEAD', '--task', 'T-1')
        self.assertEqual(code, 0, out)
        self.assertEqual((self.run_records()[-1]['step'], self.run_records()[-1].get('level')), ('parallel.review-2', None))

    def test_the_usage_record_id_is_on_a_line_of_its_own(self):
        self.agents()
        code, out = self.main('--task', 'T-1')
        self.assertEqual(code, 0, out)
        run = self.run_records()[-1]['run']
        self.assertIn(f'\nusage record id: {run}\n', out)

    LISTED = ('## Blocking\n1. **a.py:3** crashes\n\n## Low\n1. **b.py** no test\n\n```json\n[{"rank": "blocking", '
              '"file": "a.py", "line": 3, "title": "Crashes on\\n empty input"},\n {"rank": "Low", "file": "b.py", '
              '"line": null, "title": "No test, липсва"}]\n```\n\nFindings: 1 blocking, 0 fix before deploy, 1 low')

    def test_a_json_list_of_findings_becomes_a_file_the_coordinator_fills(self):
        self.agents()
        self.behave(codex=['answer:' + self.LISTED])
        code, out = self.main()
        self.assertEqual(code, 0, out)
        file = self.output.resolve().with_name(f'{self.output.stem}-findings.json')
        rows = json.loads(file.read_text())
        self.assertEqual(rows, [
            {'id': 'F1', 'defect': 'Crashes on empty input', 'reference': 'a.py:3', 'weight': 'HIGH', 'verdict': '', 'status': ''},
            {'id': 'F2', 'defect': 'No test, липсва', 'reference': 'b.py', 'weight': 'LOW', 'verdict': '', 'status': ''}])
        run = self.run_records()[-1]['run']
        self.assertIn(f'usage record: {run}; once its findings are checked, with verdict and status filled in the file: '
                      f'python3 -B scripts/run_usage.py findings {run} --file {file}\n', out)
        self.assertIn(f'\nusage record id: {run}\n', out)
        self.assertNotIn('note:', out)
        self.assertIn('1 blocking, 0 fix before deploy, 1 low\n', out)   # the Findings line still counts
        # As written it is refused; filled in, the same file is recorded.
        with self.assertRaisesRegex(ValueError, r'finding 1 \(F1\): status, verdict must be filled'):
            run_usage.finding_outcome(self.repo, run, rows)
        rows[0].update(verdict='REAL', status='fixed')
        rows[1].update(verdict='WRONG', status='rejected')
        run_usage.finding_outcome(self.repo, run, rows)
        self.assertEqual([self.run_records()[-1][key] for key in ('confirmed', 'rejected')], [1, 1])

    def test_an_answer_without_a_valid_list_counts_as_before_and_leaves_no_older_file(self):
        self.agents()
        file = self.output.with_name(f'{self.output.stem}-findings.json')
        file.parent.mkdir(parents=True)
        entry = '{"rank": "low", "file": "a.py", "line": 1, "title": "x"}'
        for block in ('', '```json\n[{"rank": \n```', '```json\n{"rank": "low"}\n```', '```json\n["x"]\n```',
                      f"```json\n[{entry.replace('low', 'urgent')}]\n```", f"```json\n[{entry.replace('1', 'true')}]\n```",
                      '```json\n' + '[' * 100000 + '\n```'):
            with self.subTest(block[:40]):
                file.write_text('[]')
                self.behave(codex=[f'answer:{block}\nFindings: 0 blocking, 1 fix before deploy, 0 low'])
                code, out = self.main()
                self.assertEqual(code, 0, out)
                self.assertIn('note: no findings file', out)
                self.assertFalse(file.exists())
                run = self.run_records()[-1]
                self.assertEqual((run['status'], run['findings']), ('answered', [0, 1, 0]))
                self.assertIn(f"scripts/run_usage.py outcome {run['run']} --confirmed N --rejected N\n", out)
                self.assertIn('0 blocking, 1 fix before deploy, 0 low\n', out)

    def test_an_older_findings_file_that_is_not_the_untouched_list_is_kept_under_another_name(self):
        self.agents()
        file = self.output.with_name(f'{self.output.stem}-findings.json')
        file.parent.mkdir(parents=True)
        filled = json.dumps([{'id': 'F1', 'defect': 'x', 'reference': 'a.py:1', 'weight': 'LOW', 'verdict': 'REAL',
                              'status': 'fixed'}])
        none = 'Findings: 0 blocking, 0 fix before deploy, 0 low'
        for number, (older, answer) in enumerate((
                (filled, self.LISTED), (filled, none), ('by hand', self.LISTED), (filled.replace('fixed', ''), none),
                # A list by hand without the two fields, a value that is not the empty text, brackets too deep to read.
                ('[{"id": "F1", "defect": "by hand"}]', none), ('[{"verdict": false, "status": ""}]', none),
                ('[{"verdict": "", "status": null}]', none), ('[' * 100000, none)), 1):
            with self.subTest(number):
                file.write_text(older)
                self.behave(codex=['answer:' + answer])
                code, out = self.main()
                self.assertEqual(code, 0, out)
                kept = file.with_name(f'{self.output.stem}-findings.{number}.json')
                self.assertEqual(kept.read_text(), older)   # the first free number: the earlier ones stay
                self.assertIn(f'note: {file} was filled in or not written by a review; kept as {kept}\n', out)
                self.assertEqual(file.exists(), answer is self.LISTED)
                if file.exists():
                    self.assertEqual([row['verdict'] for row in json.loads(file.read_text())], ['', ''])

    def test_a_kept_findings_file_takes_no_name_in_use_and_one_that_cannot_be_moved_is_named(self):
        self.agents()
        file = self.output.with_name(f'{self.output.stem}-findings.json')
        file.parent.mkdir(parents=True)
        filled = '[{"verdict": "REAL", "status": "fixed"}]'
        file.write_text(filled)
        link = file.with_name(f'{self.output.stem}-findings.1.json')
        link.symlink_to(file.parent / 'missing')   # dangling: exists() is false for it
        self.behave(codex=['answer:' + self.LISTED])
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertTrue(link.is_symlink())
        self.assertEqual(file.with_name(f'{self.output.stem}-findings.2.json').read_text(), filled)
        # The move fails: the review still ends, the older file stays, and no command names it for this run.
        file.write_text(filled)
        self.behave(codex=['answer:' + self.LISTED])
        with patch.object(cc.Path, 'replace', side_effect=PermissionError(13, 'Permission denied')):
            code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertEqual(file.read_text(), filled)
        self.assertIn(f"note: no findings file: the older {file} cannot be read, moved or removed, it is not this review's: "
                      '[Errno 13] Permission denied\n', out)
        run = self.run_records()[-1]['run']
        self.assertIn(f'scripts/run_usage.py outcome {run} --confirmed N --rejected N\n', out)
        self.assertNotIn('run_usage.py findings', out)
        self.assertIn('1 blocking, 0 fix before deploy, 1 low\n', out)

    def test_the_findings_file_masks_secrets_and_a_list_that_differs_from_the_count_is_named(self):
        self.agents()
        token = 'ghp_' + 'a' * 36
        listed = json.dumps([{'rank': 'fix before deploy', 'file': 'a.py', 'line': '3-5', 'title': f'Logs {token}'}])
        # An earlier JSON block of the answer is no list of findings: the last one counts.
        self.behave(codex=[f'answer:```json\n{{"a": 1}}\n```\n```json\n{listed}\n```\n'
                           'Findings: 0 blocking, 2 fix before deploy, 0 low'])
        code, out = self.main()
        self.assertEqual(code, 0, out)
        text = self.output.with_name(f'{self.output.stem}-findings.json').read_text()
        self.assertNotIn(token, text)
        self.assertEqual([(r['reference'], r['weight']) for r in json.loads(text)], [('a.py:3-5', 'MEDIUM')])
        self.assertIn('lists other findings than the Findings line counts', out)

    def test_the_json_list_is_no_part_of_a_parsed_finding(self):
        found, quoted = cc.previous_findings(self.LISTED)
        self.assertEqual([line.split('\n')[0] for line in found], ['[blocking] **a.py:3** crashes', '[low] **b.py** no test'])
        self.assertNotIn('"rank"', ''.join(found))
        self.assertIn('"rank"', quoted)

    def fixup_brief(self, *args, previous=None):
        (self.repo / 'a.txt').write_text('fix\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'Fix the parser', '-m', 'Body line of the fix')
        file = self.repo / 'prev.md'
        file.write_text(previous if previous is not None else
                        '<!-- review by codex -->\n# Review\n\n## Blocking\n1. **a.py:3** crashes on empty input\n'
                        '2. **b.py:9** wrong sum\n\n## Fix before deploy\n- **c.py** missing test\n\n## Low\nNone\n')
        out = io.StringIO()
        with patch.object(cc, 'ROOT', self.repo), contextlib.redirect_stdout(out):
            code = cc.main(['fixup-brief', '--previous', str(file), '--since', self.sha, *args])
        return code, out.getvalue()

    def test_fixup_brief_prints_the_range_commits_and_numbered_findings(self):
        code, out = self.fixup_brief('--task', 'T-7', '--tier', 'low')
        head = git(self.repo, 'rev-parse', 'HEAD')
        self.assertEqual(code, 0, out)
        self.assertIn(f'{self.sha}..{head}', out)
        self.assertIn('of task T-7', out)
        self.assertIn('Tier/level: low', out)
        self.assertIn('Fix the parser', out)
        self.assertIn('Body line of the fix', out)
        self.assertIn('1. [blocking] **a.py:3** crashes on empty input', out)
        self.assertIn('2. [blocking] **b.py:9** wrong sum', out)
        self.assertIn('3. [fix before deploy] **c.py** missing test', out)
        self.assertNotIn('\n4. ', out)   # "None" under Low is no finding
        self.assertIn('Standing decisions:', out)
        self.assertNotIn('--base --since', out)
        self.assertNotIn('--base', out.replace('without --base', ''))
        self.assertIn('--since <sha>', out)

    def test_fixup_brief_keeps_bold_numbered_items_with_their_bullets(self):
        code, out = self.fixup_brief(previous=(
            '<!-- review by codex -->\n\nReviewed the wave.\n\n## Fix before deploy\n\n'
            '**1. Guard checks disappear during fixup reviews — confirmed**\n\n'
            '- `scripts/cross_check.py:430` returns the plan without `guards`.\n\n'
            '**Fix:** Preserve `guard_mutation`.\n\n'
            '**2. Queue resumption bypasses the token budget — confirmed**\n\n- `queue_state.py:639` allows it.\n\n'
            '## Low\n\n**3. The size budget excludes native config — confirmed**\n\nShould be narrower.\n'))
        self.assertEqual(code, 0, out)
        self.assertIn('1. [fix before deploy] Guard checks disappear during fixup reviews — confirmed\n', out)
        self.assertIn('   - `scripts/cross_check.py:430` returns the plan without `guards`.\n   **Fix:** Preserve', out)
        self.assertIn('2. [fix before deploy] Queue resumption bypasses the token budget — confirmed\n'
                      '   - `queue_state.py:639` allows it.\n', out)
        self.assertIn('3. [low] The size budget excludes native config — confirmed\n   Should be narrower.', out)
        self.assertNotIn('\n4. ', out)
        self.assertNotIn('no ranked findings parsed', out)

    def test_fixup_brief_quotes_the_whole_review_after_the_parsed_list(self):
        # Steps inside a finding and text before its title do not survive parsing whole: the quote keeps them.
        code, out = self.fixup_brief(previous=(
            '## Fix before deploy\n\nEvidence paragraph before the title.\n\n'
            '**1. Parser loses data**\n\n1. Reproduce the issue\n2. Apply the fix\n'))
        self.assertEqual(code, 0, out)
        self.assertIn('1. [fix before deploy] Parser loses data', out)
        self.assertIn('The previous review in full (the source; the list above is parsed from it):', out)
        for line in ('> Evidence paragraph before the title.', '> 1. Reproduce the issue', '> 2. Apply the fix'):
            self.assertIn(line, out)

    def test_fixup_brief_loses_no_finding_of_a_mixed_format_review(self):
        code, out = self.fixup_brief(previous=(
            '## Blocking\n### 1. Parser loses data\n\nEvidence line.\n\nFix line.\n'
            '**2. Bold item**\n- bullet under it\n1. **Third** — text\n## Fix before deploy\n- **Fourth:** text\n'
            '- Fifth\n## Low\nNone\n'))
        self.assertEqual(code, 0, out)
        self.assertIn('1. [blocking] 1. Parser loses data\n   Evidence line.\n   Fix line.\n', out)
        self.assertIn('2. [blocking] Bold item\n   - bullet under it\n', out)
        self.assertIn('3. [blocking] **Third** — text', out)
        self.assertIn('4. [fix before deploy] **Fourth:** text', out)
        self.assertIn('5. [fix before deploy] Fifth', out)
        self.assertNotIn('\n6. ', out)

    def test_fixup_brief_keeps_the_text_of_a_ranked_section_without_items(self):
        code, out = self.fixup_brief(previous='## Blocking\nThe loop never ends.\nIt hangs on empty input.\n## Low\nNone\n')
        self.assertIn('1. [blocking] The loop never ends.\n   It hangs on empty input.', out)
        self.assertNotIn('\n2. ', out)

    def test_fixup_brief_quotes_the_answer_when_no_ranked_finding_is_found(self):
        code, out = self.fixup_brief(previous='The reviewer wrote prose only.\n')
        self.assertEqual(code, 0, out)
        self.assertIn('> The reviewer wrote prose only.', out)

    def refused(self, *args):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.main(*args)[0], 1)
        return err.getvalue()

    def test_the_level_chooses_the_step(self):
        self.agents()
        for args, step in ((('--level', '1'), 'parallel.review-low'), (('--level', '2'), 'queue.task-review'),
                           (('--level', '1', '--step', 'parallel.review'), 'parallel.review')):
            with self.subTest(args=args):
                code, out = self.main(*args)
                self.assertEqual(code, 0, out)
                self.assertEqual(self.run_records()[-1]['step'], step)
                self.assertNotIn('also a review', out)
        code, out = self.main('--level', '3')
        self.assertEqual(self.run_records()[-1]['step'], 'queue.task-review')
        self.assertIn(f'by another agent, the same brief on stdin: --ref {self.sha} --level 3 --step parallel.review-2', out)
        code, out = self.main('--level', '3', '--step', 'parallel.review-2')
        self.assertEqual(self.run_records()[-1]['step'], 'parallel.review-2')
        self.assertNotIn('also a review', out)

    def test_level_4_names_its_verifier_after_either_review_and_not_for_a_fixup(self):
        self.agents()
        said = 'level 4: once every review of the range has answered, run the subagent ap-verifier'
        for more in ((), ('--step', 'parallel.review-2')):
            with self.subTest(more=more):
                code, out = self.main('--level', '4', '--reason', 'a contract', '--since', 'HEAD', *more)
                self.assertIn(code, (0, cc.USE_SUBAGENT), out)
                self.assertEqual(out.count(said), 1, out)
                self.assertIn(f'on {self.sha}..{self.sha} with the findings of all its reviews', out)
        for args in (('--level', '3'), ('--fixup', '--since', 'HEAD', '--level', '4')):
            with self.subTest(args=args):
                self.assertNotIn('verifier', self.main(*args)[1])
        (self.repo / 'config/check-levels.json').write_text('{"levels": {"4": {"verifier": null}}}')
        self.assertNotIn('verifier', self.main('--level', '4', '--reason', 'a contract')[1])

    def test_only_a_level_with_guard_mutation_asks_for_it(self):
        self.agents()
        for level, asked in (('2', False), ('3', True)):
            with self.subTest(level=level):
                self.assertEqual(self.main('--level', level)[0], 0)
                stdin = self.calls()[-1]['stdin']
                self.assertEqual('Guard check, by reading only' in stdin, asked)
                self.assertNotIn('worktree of the checked commit', stdin)
        (self.repo / 'config/check-levels.json').write_text('{"levels": {"2": {"guard_mutation": true}}}')
        self.assertEqual(self.main('--level', '2')[0], 0)
        self.assertIn('name the test that would fail if that guard were removed', self.calls()[-1]['stdin'])

    def test_the_text_of_the_guard_check_is_static(self):
        for word in ('worktree', 'neutralise', 'rerun', 'restore'):
            self.assertNotIn(word, ccp.GUARD_MUTATION)

    def test_the_subagent_fallback_names_the_guard_check_when_the_level_asks(self):
        for level, asked in (('2', False), ('3', True)):
            with self.subTest(level=level):
                code, out = self.main('--level', level)   # no config/agents.json: the chain is the subagent
                self.assertEqual(code, cc.USE_SUBAGENT, out)
                self.assertEqual(ccp.GUARD_MUTATION in out, asked)

    def test_a_level_that_is_no_review_is_refused(self):
        self.agents()
        self.assertIn('level 0 is no check', self.refused('--level', '0'))
        self.assertIn('level 5 is a cross-check: use start --level 5', self.refused('--level', '5'))
        self.assertIn('level 4 needs --reason', self.refused('--level', '4'))
        self.assertEqual(self.calls(), [])
        (self.repo / 'config/check-levels.json').write_text('{"levels": {"2": {"needs_reason": true}}}')
        self.assertIn('level 2 needs --reason', self.refused('--level', '2', '--reason', ' '))
        (self.repo / 'config/check-levels.json').write_text('{"levels": 1}')
        self.assertIn('levels must be a JSON object', self.refused('--level', '2'))
        self.assertEqual(self.main()[0], 0)  # without a level the file is not read

    def test_a_fixup_takes_the_lighter_step(self):
        self.agents()
        self.assertIn('name it with --since', self.refused('--fixup'))
        code, out = self.main('--fixup', '--since', 'HEAD', '--level', '5')
        self.assertEqual(code, 0, out)
        self.assertEqual((self.run_records()[-1]['step'], self.run_records()[-1]['level']), ('parallel.review-low', '5'))
        self.assertIn('fixup reviews: at most 2 per change, then the user decides', out)
        self.assertIn('Guard check, by reading only', self.calls()[-1]['stdin'])  # level 5 keeps its guard check
        self.assertEqual(self.main('--fixup', '--since', 'HEAD', '--level', '2')[0], 0)
        self.assertNotIn('Guard check, by reading only', self.calls()[-1]['stdin'])
        self.assertEqual(self.main('--fixup', '--since', 'HEAD')[0], 0)
        self.assertNotIn('Guard check, by reading only', self.calls()[-1]['stdin'])

    def first_review(self, *args):
        """A level 2 review that keeps its session, then another output for its fixup's review; the first output."""
        self.agents()
        (self.repo / 'config/check-levels.json').write_text('{"fixup": {"same_reviewer": true}}')
        code, out = self.main('--level', '2', *args)
        self.assertEqual(code, 0, out)
        first, self.output = self.output, self.output.with_name('T-1-fixup.md')
        self.assertIn(f'session kept: review a fixup in it with --fixup --since {self.sha} --continue {first}', out)
        return first

    def fixup(self, first):
        return self.main('--fixup', '--since', 'HEAD', '--continue', str(first), brief='The fixup of T-1')

    def test_two_readers_can_claim_a_saved_review_only_once(self):
        first = self.first_review()
        one, two = cc.saved_review(first), cc.saved_review(first)
        barrier = threading.Barrier(2)
        claimed = []
        def competing(saved):
            barrier.wait(timeout=5)
            claimed.append(cc.claim_saved_review(saved))
        threads = [threading.Thread(target=competing, args=(saved,)) for saved in (one, two)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertCountEqual(claimed, [True, False])
        self.assertFalse(one['file'].exists())

    def test_a_replaced_saved_review_cannot_be_consumed_by_a_stale_reader(self):
        first = self.first_review()
        earlier = cc.saved_review(first)
        path = earlier['file']
        replacement = json.loads(path.read_text())
        replacement['session'] = 'another-session'
        cc.atomic_bytes(path, json.dumps(replacement).encode(), 0o600)
        self.assertFalse(cc.claim_saved_review(earlier))
        self.assertEqual(cc.saved_review(first)['session'], 'another-session')

    def test_the_same_reviewer_continues_its_session_for_the_fixup(self):
        first = self.first_review()
        code, out = self.fixup(first)
        self.assertEqual(code, 0, out)
        self.assertIn('it continued its earlier session', out)
        one, two = self.calls('codex')
        self.assertNotIn('--ephemeral', one['argv'])
        self.assertEqual(two['argv'][-3:], ['resume', 'codex-1', '-'])
        self.assertEqual(two['argv'][two['argv'].index('-s') + 1], 'read-only')
        # The first review's model goes on, not the lighter step's, in a worktree the prompt names as new.
        self.assertEqual(two['argv'][two['argv'].index('-m') + 1], 'gpt-6.2-sol')
        self.assertIn('<brief>\nThe fixup of T-1\n</brief>', two['stdin'])
        self.assertIn(f'after the commit you reviewed, {self.sha}', two['stdin'])
        self.assertNotIn('{{', two['stdin'])
        # Codex reports the session's totals: the fixup counts only its own, and the ledger finds the session's id.
        rows = self.usage_rows()
        self.assertEqual([(r['session'], r['ephemeral'], r['input'], r['output']) for r in rows],
                         [('codex-1', False, 100, 34)] * 2)
        self.assertEqual([r.get('resumed') for r in self.run_records()], [None, True])
        # The fixup's review can be continued too, from its own totals.
        second, self.output = self.output, self.output.with_name('T-1-fixup-2.md')
        self.assertEqual(self.fixup(second)[0], 0)
        self.assertEqual(self.usage_rows()[-1]['input'], 100)

    def test_the_package_goes_in_the_prompt_only_when_enabled(self):
        self.agents()
        first = self.sha
        (self.repo / 'app.py').write_text('print("{{TASK}} {{SHA}}")\n')
        git(self.repo, 'commit', '-q', '-am', 'a change')
        self.assertEqual(self.main('--since', first, brief='Review {{PACKAGE}} and {{SHA}}')[0], 0)
        self.assertNotIn('<package>', self.calls('codex')[-1]['stdin'])
        self.assertIn('<brief>\nReview {{PACKAGE}} and {{SHA}}\n</brief>', self.calls('codex')[-1]['stdin'])
        self.config['review_package'] = {'enabled': True}
        (self.repo / cc.CONFIG).write_text(json.dumps(self.config))
        self.assertEqual(self.main('--since', first)[0], 0)
        prompt = self.calls('codex')[-1]['stdin']
        self.assertIn('+print("{{TASK}} {{SHA}}")', prompt)   # the diff's own placeholders are not filled
        self.assertTrue(prompt.rstrip().endswith('</package>'))
        self.assertEqual(self.main()[0], 0)   # no range, no package
        self.assertNotIn('<package>', self.calls('codex')[-1]['stdin'])
        self.config['review_package'] = {'enabled': 'yes'}
        self.assertIn('review_package.enabled is true or false', cc.config_errors(self.config))

    def test_a_package_that_cannot_be_made_costs_no_review(self):
        self.agents()
        first = self.sha
        (self.repo / 'app.py').write_text('print(2)\n')
        git(self.repo, 'commit', '-q', '-am', 'a change')
        self.config['review_package'] = {'enabled': True}
        (self.repo / cc.CONFIG).write_text(json.dumps(self.config))
        for error in (RecursionError('too deep'), ValueError('too large')):
            with self.subTest(error=error), patch.object(cc, 'package_section', side_effect=error):
                code, out = self.main('--since', first)
                self.assertEqual(code, 0, out)
                self.assertIn(f'note: no review package: {error}', out)
                self.assertNotIn('<package>', self.calls('codex')[-1]['stdin'])

    def test_a_saved_session_is_continued_once(self):
        first = self.first_review()
        self.assertEqual(self.fixup(first)[0], 0)
        self.output = self.output.with_name('T-1-fixup-again.md')
        code, out = self.fixup(first)
        self.assertEqual(code, 0, out)
        self.assertIn('saved none; a new one starts', out)
        self.assertNotIn('resume', self.calls('codex')[-1]['argv'])

    def test_a_session_of_another_head_is_not_continued(self):
        first = self.first_review()
        git(self.repo, 'commit', '--allow-empty', '-m', 'a later head')
        code, out = self.fixup(first)   # --since HEAD is now that later head
        self.assertEqual(code, 0, out)
        self.assertIn(f'reviewed {self.sha}, not', out)
        self.assertNotIn('it continued its earlier session', out)
        self.assertNotIn('resume', self.calls('codex')[-1]['argv'])

    def test_no_fixup_reviews_leaves_them_to_the_user(self):
        self.agents()
        (self.repo / 'config/check-levels.json').write_text('{"fixup": {"max_rounds": 0}}')
        self.assertIn('the user decides', self.refused('--fixup', '--since', 'HEAD'))
        self.assertEqual(self.calls(), [])

    def test_a_missing_second_step_names_another_agent_instead(self):
        self.agents()
        path = self.repo / cc.AGENTS_CONFIG
        data = json.loads(path.read_text())
        del data['steps']['parallel.review-2']
        path.write_text(json.dumps(data))
        code, out = self.main('--level', '3')
        self.assertEqual(code, 0, out)
        self.assertNotIn('--step parallel.review-2', out)
        self.assertIn('--level 3 --step queue.task-review --second <an agent that has not reviewed it> --fallback none', out)
        code, out = self.main('--level', '3', '--step', 'queue.task-review', '--second', 'antigravity', '--fallback', 'none')
        self.assertEqual(code, 0, out)
        self.assertIn('review: antigravity', out)
        self.assertNotIn('also a review', out)

    def test_a_session_that_cannot_go_on_gives_way_to_a_new_one_on_the_lighter_step(self):
        first = self.first_review()
        (self.bin / 'lost-codex').write_text('')
        code, out = self.fixup(first)
        self.assertEqual(code, 0, out)
        self.assertIn('skipped codex:', out)
        self.assertNotIn('it continued its earlier session', out)
        last = self.calls('codex')[-1]
        self.assertNotIn('resume', last['argv'])
        self.assertEqual(last['argv'][last['argv'].index('-m') + 1], 'gpt-6.1-terra')
        self.assertIn('You are Codex, the reviewer of one change', last['stdin'])

    def test_opencode_continues_from_the_folder_its_session_began_in(self):
        self.agents()
        first = self.first_review('--second', 'opencode', '--fallback', 'none')
        code, out = self.fixup(first)
        self.assertEqual(code, 0, out)
        one, two = self.calls('opencode')
        self.assertEqual((one['cwd'], two['argv'][two['argv'].index('--session') + 1]), (two['cwd'], 'opencode-1'))
        self.assertFalse(Path(two['cwd']).exists())
        (self.bin / 'lost-opencode').write_text('')
        second, self.output = self.output, self.output.with_name('T-1-fixup-2.md')
        code, out = self.fixup(second)
        self.assertIn('opencode: its earlier session cannot be continued', out)
        self.assertIn('review: codex (Codex) answered', out)

    def test_without_same_reviewer_no_session_is_kept_or_continued(self):
        self.agents()
        code, out = self.main('--level', '2')
        self.assertNotIn('session kept', out)
        self.assertIn('--ephemeral', self.calls('codex')[0]['argv'])
        code, out = self.main('--fixup', '--since', 'HEAD', '--continue', str(self.output))
        self.assertEqual(code, 0, out)
        self.assertIn('no session to continue: fixup.same_reviewer is false', out)
        self.assertIn('--continue goes with --fixup', self.refused('--level', '2', '--continue', 'x'))
        self.assertIn('--continue goes with --fixup', self.refused('--fixup', '--since', 'HEAD', '--continue', 'x',
                                                                 '--second', 'codex'))
        (self.repo / 'config/check-levels.json').write_text('{"fixup": {"same_reviewer": true}}')
        self.assertIn('x saved none', self.main('--fixup', '--since', 'HEAD', '--continue', 'x')[1])

    def levels(self, **values):
        (self.repo / 'config/check-levels.json').write_text(json.dumps(values))

    def test_the_level_s_effort_reaches_the_clients_and_the_usage_record(self):
        self.agents()
        self.levels(levels={'2': {'effort': 'xhigh'}}, fixup={'effort': 'low'})
        self.behave(codex=['limit'])
        for args, effort in ((('--level', '2'), 'xhigh'), (('--fixup', '--since', 'HEAD'), 'low'),
                             (('--level', '2', '--fixup', '--since', 'HEAD'), 'low'), ((), 'medium'),
                             (('--level', '3'), 'medium')):
            with self.subTest(args=args):
                code, out = self.main(*args)
                self.assertEqual(code, 0, out)
                self.assertIn(f'model_reasoning_effort={effort}', self.calls('codex')[-1]['argv'])
                agy = self.calls('agy')[-1]['argv']
                self.assertEqual(agy[agy.index('--effort') + 1], effort)
                self.assertEqual([(r['client'], r['effort']) for r in self.run_records()[-2:]],
                                 [('codex', effort), ('antigravity', effort)])
                self.assertIn(f', effort {effort}, commit', self.output.read_text().splitlines()[0])

    def test_an_effort_a_client_does_not_take_is_an_error_but_for_auto_free(self):
        self.agents()
        self.levels(levels={'2': {'effort': 'high'}})
        by_hand = ('--level', '2', '--second', 'opencode', '--fallback', 'none')
        code, out = self.main(*by_hand)
        self.assertEqual(code, 0, out)
        self.assertIn("note: OpenCode's auto-free takes no effort; the level's high does not apply to it", out)
        self.assertIsNone(self.run_records()[-1]['effort'])
        agents = json.loads((self.repo / cc.AGENTS_CONFIG).read_text())
        before = len(self.calls())
        agents['clients']['opencode'] = {'model': 'p/m#x', 'effort': None}
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(agents))
        self.assertIn("opencode: the level's effort high: p/m#x already names a variant", self.refused(*by_hand))
        self.assertEqual(len(self.calls()), before)
        config = {'opencode': {'model': 'p/m', 'effort': None}}
        self.assertEqual(cc.with_effort(config, ['opencode'], 'high')['opencode']['effort'], 'high')
        self.assertIs(cc.with_effort(config, ['opencode'], None), config)

    def test_a_chain_that_ends_in_a_skill_names_it_with_the_range_and_the_effort(self):
        agents = external_agents()
        agents['steps'][cc.REVIEW_STEP]['fallbacks'] = ['skill:code-review']
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(agents))
        self.levels(levels={'2': {'effort': 'xhigh'}})
        self.behave(codex=['limit'])
        first = self.sha
        git(self.repo, 'commit', '--allow-empty', '-q', '-m', 'a change')
        head = git(self.repo, 'rev-parse', 'HEAD')
        git(self.repo, 'update-ref', 'refs/remotes/origin/main', first)
        for args in (('--since', first), ('--base', 'main')):   # the base's name is no part of a Git range
            with self.subTest(args=args):
                code, out = self.main('--level', '2', '--author', 'claude', *args)
                self.assertEqual(code, cc.USE_SUBAGENT, out)
                self.assertIn(f'run the skill code-review at effort xhigh on {first}..{head}\n', out)
                self.assertIn(f'/code-review xhigh {first}..{head};', out)
                self.assertIn('not independent: the skill code-review runs in Claude Code, which wrote the work', out)
                self.assertNotIn('weak fallback', out)
                self.assertFalse(self.output.exists())
        code, out = self.main()   # no level and no range: neither is made up
        self.assertEqual(code, cc.USE_SUBAGENT, out)
        self.assertIn(f'run the skill code-review on {head}\n', out)
        self.assertIn('/code-review <the range of the brief>;', out)
        found = cc.review(self.repo, cc.load_config(self.repo, review=True), 'Review it', self.output)
        self.assertEqual((found['kind'], found['agent'], 'weak' in found), ('skill', 'code-review', False))

    def test_the_subagent_fallback_names_the_level_s_effort(self):
        self.levels(levels={'2': {'effort': 'high'}})
        code, out = self.main('--level', '2')   # no config/agents.json: the chain is the subagent
        self.assertEqual(code, cc.USE_SUBAGENT, out)
        self.assertIn(f'run the subagent ap-reviewer on its own model at effort high on {self.sha}\n', out)
        self.agents()
        self.levels(levels={'1': {'effort': 'high'}})
        self.behave(codex=['auth'], agy=['auth'], opencode=['auth'])
        self.assertIn('instead runs with model sonnet at effort high', self.refused('--level', '1'))

    def test_a_missing_step_falls_back_and_the_subagent_s_model_is_named(self):
        # Without config/agents.json there is no parallel.review-low, and the default step is the subagent.
        code, out = self.main('--level', '1')
        self.assertEqual(code, cc.USE_SUBAGENT, out)
        self.assertIn('has no step parallel.review-low; queue.task-review is used', out)
        self.assertIn('run the subagent ap-reviewer with model sonnet', out)
        self.assertIn('run the subagent ap-reviewer on its own model', self.main('--level', '2')[1])
        # The lighter step ends without a subagent: the error names the model too.
        self.agents()
        self.behave(codex=['auth'], agy=['auth'], opencode=['auth'])
        self.assertIn('a subagent that reviews instead runs with model sonnet', self.refused('--level', '1'))

    def test_a_failed_run_and_its_fallback_both_record_their_usage(self):
        self.agents()
        for step, status in (('limit', 'limit'), ('unfinished', 'cut_off')):
            with self.subTest(step=step):
                cc.review_usage_path(self.repo).unlink(missing_ok=True)
                self.behave(codex=[step])
                code, out = self.main()
                self.assertEqual(code, 0, out)
                rows = self.usage_rows()
                self.assertEqual([(r['client'], r['status']) for r in rows], [('codex', status), ('antigravity', 'answered')])
                self.assertGreater(rows[1]['output'], 0)
        # The cut-off answer cost tokens too: they are on its own row.
        self.assertEqual((rows[0]['input'], rows[0]['cached'], rows[0]['write'], rows[0]['output']), (100, 1000, 100, 34))

    def test_a_run_that_changed_the_worktree_records_its_usage(self):
        self.agents()
        self.behave(codex=['limit'], agy=['write'])
        code, out = self.main()
        self.assertNotEqual(code, 0, out)
        rows = self.usage_rows()
        self.assertEqual([(r['client'], r['status']) for r in rows], [('codex', 'limit'), ('antigravity', 'changed_worktree')])
        self.assertGreater(rows[1]['output'], 0)

    def test_the_answer_masks_credentials_it_quotes(self):
        self.agents()
        self.behave(codex=['secret'])
        code, out = self.main()
        self.assertEqual(code, 0, out)
        text = self.output.read_text()
        self.assertIn('Found GITHUB_TOKEN=', text)
        self.assertNotIn('ghp_' + 'a' * 36, text)

    def test_an_answer_that_quotes_a_key_s_begin_marker_keeps_the_lines_after_it(self):
        self.agents()
        marker = '-----BEGIN OPENSSH ' + 'PRIVATE KEY-----'
        self.behave(codex=[f'answer:1. The fixture writes `{marker}` as it is.\n2. The second finding.'])
        code, out = self.main()
        self.assertEqual(code, 0, out)
        text = self.output.read_text()
        self.assertNotIn(marker, text)
        self.assertIn('\n2. The second finding.\n', text)

    def test_an_answer_without_the_end_line_is_cut_off_and_the_next_agent_answers(self):
        self.agents()
        self.behave(codex=['unfinished'])
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertIn('codex: an answer without its end line', out)
        self.assertIn('review: antigravity (Antigravity) answered', out)
        text = self.output.read_text()
        self.assertIn('# agy answer', text)
        self.assertNotIn('End of review.', text)
        self.assertIn('then the line `End of review.` alone', self.calls('codex')[0]['stdin'])

    def test_opencode_review_records_each_free_attempt_with_its_session(self):
        self.agents()
        self.behave(opencode=['limit', 'ok'])
        code, out = self.main('--second', 'opencode', '--fallback', 'none')
        self.assertEqual(code, 0, out)
        rows = [row for row in self.usage_rows() if row['client'] == 'opencode']
        self.assertEqual([(row['model'], row['status']) for row in rows],
                         [('opencode/a-free', 'limit'), ('opencode/b-free', 'answered')])
        self.assertTrue(rows[-1]['session'])

    def test_it_falls_back_along_the_chain_and_ends_in_the_subagent(self):
        # A project's own chain with OpenCode before the subagent; the template's leaves it out.
        agents = external_agents()
        agents['steps'][cc.REVIEW_STEP]['fallbacks'] = ['antigravity', 'opencode', 'subagent:ap-reviewer']
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(agents))
        self.behave(codex=['limit'], agy=['auth'])
        code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertIn('skipped codex: codex hit a usage or rate limit', out)
        self.assertIn('skipped antigravity: agy exited', out)
        self.assertIn('review: opencode (OpenCode) answered', out)
        self.assertTrue(self.output.read_text().startswith('<!-- review by opencode, model auto-free, reported '
                                                           'opencode/a-free,'))
        self.assertEqual(self.slept, [])
        self.assertIn('The folder', self.calls('opencode')[0]['stdin'])
        self.behave(codex=['model'], agy=['limit'], opencode=['limit', 'model'])
        self.output.unlink()
        code, out = self.main()
        self.assertEqual(code, cc.USE_SUBAGENT, out)
        self.assertIn('skipped opencode free model opencode/a-free: opencode hit a usage or rate limit', out)
        self.assertIn('skipped opencode free model opencode/b-free: opencode exited 1', out)
        self.assertIn('run the subagent ap-reviewer', out)
        self.assertFalse(self.output.exists())

    def test_it_prints_the_pr_comment_line_with_the_answer_s_counts(self):
        self.agents()
        self.behave(codex=['findings'])
        code, out = self.main('--author', 'codex')
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r'pr-comment: Review: codex, not independent, [0-9a-f]{40}, 1 blocking, 0 fix before '
                              r'deploy, 2 low\n')
        self.assertIn('Findings: N blocking, N fix before deploy, N low', self.calls('codex')[0]['stdin'])
        self.behave()
        code, out = self.main()
        self.assertIn('Review: codex, ', out)
        self.assertIn('counts unknown (no Findings line in the answer)', out)
        with patch.object(cc, 'git', return_value='b' * 40) as git:
            start = cc.review_start(Path('.'), 'abc', base='main')
        git.assert_called_once_with(Path('.'), 'merge-base', 'origin/main', 'abc')
        self.assertEqual(start[1], 'b' * 40)
        line = cc.comment_line({'agent': 'codex', 'sha': 'a' * 40, 'counts': (0, 1, 3)}, start[0])
        self.assertEqual(line, f"Review: codex, origin/main {'b' * 40}..{'a' * 40}, 0 blocking, 1 fix before deploy, 3 low")
        # A fixup's review starts after the reviewed head; uncommitted changes are named.
        with patch.object(cc, 'git', return_value='c' * 40):
            start = cc.review_start(Path('.'), since='HEAD~1')
        self.assertIn(f"{'c' * 40}..{'a' * 40} with uncommitted changes,",
                      cc.comment_line({'agent': 'codex', 'sha': 'a' * 40, 'counts': None}, start[0], with_changes=True))
        self.assertEqual(cc.review_start(Path('.')), ('', ''))
        with self.assertRaises(cc.RunError):
            cc.review_start(Path('.'), base='main', since='HEAD~1')
        # A missing base fails before any agent runs.
        before = len(self.calls('codex'))
        code, out = self.main('--base', 'no-such-branch')
        self.assertEqual(code, 1, out)
        self.assertEqual(len(self.calls('codex')), before)
        # Only a last Findings line counts, not counts quoted in the body.
        self.assertIsNone(cc.findings_counts('Example: Findings: 0 blocking, 0 fix before deploy, 0 low.\nDone.'))
        self.assertEqual(cc.findings_counts('x\n`Findings: 2 blocking, 0 fix before deploy, 1 low`\n'), (2, 0, 1))

    def test_a_review_by_the_author_s_own_agent_is_marked_not_independent(self):
        self.agents()
        self.behave(codex=['limit'])
        code, out = self.main('--author', 'antigravity')
        self.assertEqual(code, 0, out)
        self.assertIn('review: antigravity (Antigravity) answered', out)
        self.assertIn('not independent: Antigravity reviewed work written by Antigravity', out)
        self.assertIn(', not independent: the author is also antigravity -->', self.output.read_text().splitlines()[0])
        self.behave(codex=['limit'], agy=['limit'], opencode=['limit'])
        code, out = self.main('--author', 'claude')
        self.assertEqual(code, cc.USE_SUBAGENT, out)
        self.assertIn('not independent: the subagent ap-reviewer runs in Claude Code, which wrote the work', out)
        code, out = self.main('--author', 'codex')
        self.assertIn('not independent: without an external agent this session reviews the work of Codex itself', out)
        self.behave()
        code, out = self.main('--author', 'claude')
        self.assertEqual(code, 0, out)
        self.assertNotIn('not independent', out + self.output.read_text())   # codex reviews Claude's work

    def test_a_weak_fallback_s_review_is_marked_and_a_codex_one_is_not(self):
        self.agents()
        by_hand = ('--second', 'opencode', '--fallback', 'none')
        code, out = self.main(*by_hand, '--author', 'claude')
        self.assertEqual(code, 0, out)
        self.assertIn(', weak fallback -->', self.output.read_text().splitlines()[0])
        self.assertIn('review: weak fallback: OpenCode is listed in weak of config/agents.json', out)
        self.assertIn('pr-comment: Review: opencode, weak fallback, ', out)
        code, out = self.main(*by_hand, '--author', 'opencode')
        self.assertIn('not independent: the author is also opencode, weak fallback -->', self.output.read_text())
        self.assertIn('pr-comment: Review: opencode, not independent, weak fallback, ', out)
        code, out = self.main('--author', 'claude')
        self.assertIn('review: codex (Codex) answered', out)
        self.assertNotIn('weak fallback', out + self.output.read_text())

    def test_a_continued_session_of_a_free_model_keeps_the_weak_mark(self):
        self.agents()
        config = cc.load_config(self.repo, 'opencode', 'none', review=True)
        cc.review(self.repo, config, 'Review it', self.output, keep=True)
        earlier = cc.saved_review(str(self.output))
        self.assertEqual(earlier['section']['model'], 'opencode/a-free')   # no longer auto-free
        found = cc.review(self.repo, config, 'Review the fixup', self.output, keep=True, earlier=earlier)
        self.assertEqual((found['continued'], found['weak']), (True, True))

    def test_a_continued_session_keeps_the_mark_of_its_first_review_s_step(self):
        # A fixup's review runs on its own step (check-levels.json: parallel.review-low), whose settings may give the
        # client another model than the step of the review it continues.
        self.agents()
        free = cc.load_config(self.repo, 'opencode', 'none', review=True)
        paid = {**free, 'opencode': {**free['opencode'], 'model': 'opencode/paid'}}
        self.assertEqual((cc.is_weak(free, 'opencode'), cc.is_weak(paid, 'opencode')), (True, False))
        for first, fixup, weak in ((free, paid, True), (paid, free, False)):
            with self.subTest(weak=weak):
                self.assertIs(cc.review(self.repo, first, 'Review it', self.output, keep=True)['weak'], weak)
                earlier = cc.saved_review(str(self.output))
                self.assertIs(earlier['weak'], weak)
                found = cc.review(self.repo, fixup, 'Review the fixup', self.output, keep=True, earlier=earlier)
                self.assertEqual((found['continued'], found['weak']), (True, weak))
                self.assertEqual(', weak fallback -->' in self.output.read_text().splitlines()[0], weak)
                self.assertIs(cc.saved_review(str(self.output))['weak'], weak)   # a second fixup keeps it too
        # A session saved before the mark existed takes the step's answer, as it did.
        cc.review(self.repo, free, 'Review it', self.output, keep=True)
        earlier = cc.saved_review(str(self.output))
        del earlier['weak']
        found = cc.review(self.repo, paid, 'Review the fixup', self.output, keep=True, earlier=earlier)
        self.assertEqual((found['continued'], found['weak']), (True, False))

    def test_links_into_the_removed_worktree_point_to_the_project(self):
        self.agents()
        self.behave(codex=['limit'], agy=['link'])
        code, out = self.main()
        self.assertEqual(code, 0, out)
        text = self.output.read_text()
        self.assertIn('See [app.py](app.py#L1).', text)
        self.assertNotIn(str(self.base()), text)

    def test_relative_paths_handles_percent_encoding(self):
        worktree = Path('/w/proj cross-check/review-1')
        self.assertEqual(cc.relative_paths('[a](file:///w/proj%20cross-check/review-1/a.py#L2) and '
                                           '/w/proj cross-check/review-1/b.py:3', worktree), '[a](a.py#L2) and b.py:3')

    def test_without_agents_json_the_reviewer_subagent_reviews_as_before(self):
        code, out = self.main()
        self.assertEqual((code, self.calls()), (cc.USE_SUBAGENT, []))
        self.assertIn('run the subagent ap-reviewer', out)

    def test_another_error_or_a_chain_without_a_subagent_fails(self):
        self.agents()
        self.behave(codex=['fail'])
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.main()[0], 1)
        self.assertIn('codex exited 2: boom', err.getvalue())
        self.behave(codex=['auth'], agy=['auth'], opencode=['auth'])
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.main('--step', 'parallel.review')[0], 1)
        self.assertIn('no agent of step parallel.review answered', err.getvalue())
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.main(brief='  ')[0], 1)
        self.assertIn('the brief is empty', err.getvalue())

    def test_a_worktree_that_cannot_be_removed_does_not_replace_the_answer(self):
        self.agents()
        real = ccw.unlocked_remove_worktree

        def refuse(repo, base, path):
            if path.exists():
                raise cc.RunError('git worktree remove: busy')
            real(repo, base, path)
        with patch.object(ccw, 'unlocked_remove_worktree', refuse), contextlib.redirect_stderr(io.StringIO()) as err:
            code, out = self.main()
        self.assertEqual(code, 0, out)
        self.assertIn('review: codex (Codex) answered in', out)
        self.assertIn('git worktree remove: busy', err.getvalue())

    def test_the_ledger_counts_model_requests_not_tool_calls(self):
        self.agents()
        code, out = self.main('--second', 'opencode', '--fallback', 'none')
        self.assertEqual(code, 0, out)
        # The fake reports one tool call and the usage of two requests.
        self.assertEqual(self.usage_rows()[-1]['requests'], 2)

    # review --tier: the whole review of an /ap-parallel task or group by its tier (#306).

    def second_output(self):
        return self.output.with_name('T-1-2.md')

    def reviewer(self, path):
        return path.read_text().splitlines()[0].split('review by ')[1].split(',')[0]

    def test_a_tier_names_its_step_and_its_level(self):
        self.agents()
        for tier, mode, step, level in (('low', 'queue', 'parallel.review-low', '1'),
                                        ('low', 'group', 'parallel.review-low', '1'),
                                        ('normal', 'queue', 'queue.task-review', '2'),
                                        ('normal', 'group', 'parallel.review', '2')):
            with self.subTest(tier=tier, mode=mode):
                code, out = self.main('--tier', tier, '--mode', mode, '--since', 'HEAD', '--task', 'T-1')
                self.assertEqual(code, 0, out)
                row = self.run_records()[-1]
                self.assertEqual((row['step'], row['level'], row['task']), (step, level, 'T-1'))
                self.assertIn(f'tier {tier} ({mode}): level {level}; steps {step}\n', out)
                self.assertIn(f'result 1: codex reviewed in {self.output}\n', out)
                self.assertTrue(out.endswith('next: nothing to run\n'), out)
                self.assertFalse(self.second_output().exists())

    def test_a_high_tier_gets_a_second_review_by_an_agent_that_has_not_reviewed_it(self):
        self.agents()
        for mode, first in (('queue', 'queue.task-review'), ('group', 'parallel.review')):
            with self.subTest(mode=mode):
                code, out = self.main('--tier', 'high', '--mode', mode, '--since', 'HEAD', '--author', 'claude')
                self.assertEqual(code, 0, out)
                self.assertIn(f'tier high ({mode}): level 3; steps {first}, parallel.review-2\n', out)
                self.assertEqual((self.reviewer(self.output), self.reviewer(self.second_output())), ('codex', 'antigravity'))
                self.assertEqual([(row['step'], row['level']) for row in self.run_records()[-2:]],
                                 [(first, '3'), ('parallel.review-2', '3')])
                self.assertIn(f'result 1: codex reviewed in {self.output}\n', out)
                self.assertIn(f'result 2: antigravity reviewed in {self.second_output()}\n', out)
                self.assertTrue(out.endswith('next: nothing to run\n'), out)
        # The first chain fell back to the second step's agent: the second review goes to the next one.
        self.behave(codex=['limit'])
        code, out = self.main('--tier', 'high', '--mode', 'queue', '--since', 'HEAD', '--author', 'claude')
        self.assertEqual(code, 0, out)
        self.assertEqual((self.reviewer(self.output), self.reviewer(self.second_output())), ('antigravity', 'opencode'))
        self.assertIn(f'result 2: opencode reviewed in {self.second_output()}, weak fallback\n', out)

    def test_the_shipped_steps_fall_back_to_the_subagent_and_another_vendor_second(self):
        (self.repo / cc.AGENTS_CONFIG).write_text((cc.ROOT / 'templates/agents.json').read_text())
        for mode in ('queue', 'group'):
            with self.subTest(mode=mode):
                code, out = self.main('--tier', 'high', '--mode', mode, '--since', 'HEAD', '--author', 'claude')
                self.assertEqual(code, cc.USE_SUBAGENT, out)
                self.assertIn('result 1: the subagent ap-reviewer reviews', out)
                self.assertIn(f'result 2: codex reviewed in {self.second_output()}\n', out)
                self.assertIn('model gpt-6.3-astra', self.second_output().read_text())
                # Codex wrote it: its own subagent is no second vendor, so an external agent gives the first review.
                code, out = self.main('--tier', 'high', '--mode', mode, '--since', 'HEAD', '--author', 'codex')
                self.assertEqual(code, 0, out)
                self.assertIn(f'result 1: antigravity reviewed in {self.output}\n', out)
                self.assertIn(f'result 2: opencode reviewed in {self.second_output()}, weak fallback\n', out)
        code, out = self.main('--level', '2', '--author', 'claude')
        self.assertEqual(code, cc.USE_SUBAGENT, out)
        self.assertIn('skipped code-review: not ready', out)   # no --base or --since
        self.assertIn('review: no external agent of step queue.task-review answered; run the subagent ap-reviewer', out)
        code, out = self.main('--level', '2', '--author', 'codex')
        self.assertEqual((code, self.reviewer(self.output)), (0, 'antigravity'), out)
        self.assertEqual(self.main('--level', '2', '--author', 'codex', '--fallback', 'none')[0], cc.USE_SUBAGENT)
        code, out = self.main('--level', '3', '--author', 'opencode')
        self.assertIn(f'--step parallel.review-2 --second antigravity --fallback opencode --output {self.second_output()}\n', out)
        code, out = self.main('--fixup', '--since', 'HEAD', '--author', 'claude')
        self.assertEqual((code, self.run_records()[-1]['step']), (0, 'parallel.review-fixup'), out)

    def test_the_shipped_levels_start_at_code_review(self):
        (self.repo / cc.AGENTS_CONFIG).write_text((cc.ROOT / 'templates/agents.json').read_text())
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'work')
        clean = 'answer:```json\n[]\n```'
        for level, model, author in (('2', 'sonnet', 'claude'), ('3', 'sonnet', 'claude'), ('4', 'opus', 'claude'), ('2', 'sonnet', 'codex')):
            with self.subTest(level=level, author=author):
                self.behave(claude=[clean])
                code, out = self.main('--level', level, '--reason', 'a contract', '--since', self.sha, '--author', author)
                self.assertEqual(code, 0, out)
                self.assertIn(f'review by code-review, model {model}, reported unknown, effort xhigh', self.output.read_text())
                self.assertEqual('review: not independent' in out, author == 'claude', out)
                self.assertEqual(f"--level {level} --reason 'a contract' --step parallel.review-2" in out, level in '34', out)
                self.assertEqual(f'--output {self.second_output()}' in out, level in '34', out)
                self.assertNotIn('--second', out)   # no second step starts at /code-review
        for tier, mode in (('normal', 'group'), ('normal', 'queue'), ('high', 'group'), ('high', 'queue')):
            with self.subTest(tier=tier, mode=mode):
                self.behave(claude=[clean])
                code, out = self.main('--tier', tier, '--mode', mode, '--since', self.sha, '--author', 'claude')
                self.assertEqual(code, cc.USE_SUBAGENT, out)   # the brief's criteria are left to the session
                self.assertIn(f'result 1: code-review reviewed in {self.output}, not independent\n', out)
                self.assertIn('review by code-review, model sonnet, reported unknown, effort xhigh', self.output.read_text())
                self.assertEqual(f'result 2: codex reviewed in {self.second_output()}\n' in out, tier == 'high', out)
        # /code-review gives no answer: the subagent on its own model, also where the project lacks the step of level 4.
        agents = json.loads((self.repo / cc.AGENTS_CONFIG).read_text())
        for lacks in (False, True):
            if lacks:
                del agents['steps']['parallel.review-deep']
                (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(agents))
            self.behave(claude=['ok'])
            code, out = self.main('--level', '4', '--reason', 'a contract', '--since', self.sha, '--author', 'claude')
            self.assertEqual(code, cc.USE_SUBAGENT, out)
            self.assertIn('run the subagent ap-reviewer on its own model', out)
        # Codex wrote it and /code-review gives no answer: another vendor comes before the author's own subagent.
        self.behave(claude=['ok'])
        code, out = self.main('--level', '2', '--since', self.sha, '--author', 'codex')
        self.assertEqual((code, self.reviewer(self.output)), (0, 'antigravity'), out)

    def test_a_failed_code_review_hands_over_whatever_the_reason(self):
        self.code_review('subagent:ap-reviewer')
        path = self.repo / cc.AGENTS_CONFIG
        agents = json.loads(path.read_text())
        agents['fallback_on'] = ['limit', 'not_ready']
        path.write_text(json.dumps(agents))
        for step, why in (('budget', 'reached max_budget_usd ($'), ('fail', 'skipped code-review: ')):
            with self.subTest(step=step):
                self.behave(claude=[step])
                code, out = self.main('--level', '3', '--since', self.sha)
                self.assertEqual(code, cc.USE_SUBAGENT, out)
                self.assertIn(why, out)
                self.assertIn('--step parallel.review-2', out)   # the second review is still named

    def test_the_author_s_agent_gives_a_further_review_only_when_no_other_can(self):
        self.agents()
        agents = json.loads((self.repo / cc.AGENTS_CONFIG).read_text())
        agents['steps'][cc.SECOND_STEP] = {'agent': 'codex', 'fallbacks': ['antigravity']}
        agents['steps'][cc.REVIEW_STEP] = agents['steps']['parallel.review'] = {'agent': 'opencode'}
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(agents))
        for agy, second in (('ok', 'antigravity'), ('limit', 'codex')):
            for mode in ('queue', 'group'):
                with self.subTest(second=second, mode=mode):
                    self.behave(agy=[agy])
                    code, out = self.main('--tier', 'high', '--mode', mode, '--since', 'HEAD', '--author', 'codex')
                    self.assertEqual((code, self.reviewer(self.second_output())), (0, second), out)
            self.behave(agy=[agy])
            code, out = self.main('--level', '3', '--step', cc.SECOND_STEP, '--author', 'codex')
            self.assertEqual((code, self.reviewer(self.output)), (0, second), out)
        self.behave()
        code, out = self.main('--step', cc.SECOND_STEP, '--second', 'codex', '--author', 'codex')
        self.assertEqual((code, self.reviewer(self.output)), (0, 'codex'), out)   # named by hand

    def test_the_line_of_the_further_review_reviews_the_same_range(self):
        self.agents()
        brief = self.repo.parent / 'the brief.md'
        brief.write_text('Review it')
        start = self.sha
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'work')
        head = git(self.repo, 'rev-parse', 'HEAD')
        code, out = self.main('--level', '3', '--since', 'HEAD~1', '--author', 'codex', '--task', 'T-1', '--task-file', str(brief))
        self.assertEqual(code, 0, out)
        line = re.search(r'by another agent: (.*?)(?: \(when .*)?$', out, re.M)[1]
        self.assertIn(f"--ref {head} --since {start} --author codex --task T-1 --task-file '{brief}' --level 3", line)
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'later')
        with patch.object(cc, 'ROOT', self.repo), contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(cc.main(['review', *shlex.split(line)]), 0)
        self.assertIn(f'{start}..{head}', said.getvalue())
        self.assertEqual(self.reviewer(self.second_output()), 'antigravity')
        git(self.repo, 'update-ref', 'refs/remotes/origin/main', start)
        out = self.main('--level', '3', '--base', 'main')[1]
        self.assertRegex(out, r'by another agent, the same brief on stdin: --ref \w{40} --base main --level 3')
        out = self.main('--level', '3', '--with-changes')[1]
        self.assertIn('by another agent, before the code changes, the same brief on stdin: --with-changes --level 3', out)

    def test_sigterm_stops_the_client_and_removes_the_copy(self):
        self._assert_signal_stops_the_client_and_removes_the_copy(signal.SIGTERM)

    def test_sighup_stops_the_client_and_removes_the_copy(self):
        if not hasattr(signal, 'SIGHUP'):
            self.skipTest('SIGHUP is not available on this platform')
        self._assert_signal_stops_the_client_and_removes_the_copy(signal.SIGHUP)

    def test_nohup_ignored_sighup_lets_the_review_finish(self):
        if not hasattr(signal, 'SIGHUP'):
            self.skipTest('SIGHUP is not available on this platform')
        self.code_review()
        self.behave(claude=['answer:```json\n[]\n```'])
        started = self.repo.parent / 'started'
        wrapper = self.bin / 'claude'
        # Signal the parent process with SIGHUP once the client starts, then return a valid answer.
        text = wrapper.read_text().replace(
            "stdin = sys.stdin.read()\n",
            f"stdin = sys.stdin.read()\nimport os, signal, time\n"
            f"if not Path({str(started)!r}).exists():\n"
            f"    Path({str(started)!r}).write_text('1')\n"
            f"    os.kill(os.getppid(), signal.SIGHUP)\n"
            f"    time.sleep(0.2)\n",
        )
        wrapper.write_text(text)
        code = ('import signal, sys; from pathlib import Path; import cross_check as cc; '
                'signal.signal(signal.SIGHUP, signal.SIG_IGN); '
                'cc.ROOT = Path(sys.argv[1]); sys.exit(cc.main(sys.argv[2:]))')
        process = subprocess.Popen([sys.executable, '-B', '-c', code, str(self.repo), 'review', '--output', str(self.output),
                                    '--since', self.sha], cwd=cc.ROOT / 'scripts', stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = process.communicate(input='Review it', timeout=15)
        self.assertEqual(process.returncode, 0, out + err)
        self.assertTrue(started.exists())
        self.assertTrue(self.output.is_file())
        self.assertFalse(self.base().exists())

    def _assert_signal_stops_the_client_and_removes_the_copy(self, sig):
        self.code_review()
        self.behave(claude=['sleep'])
        code = ('import signal, sys; from pathlib import Path; import cross_check as cc; '
                'signal.signal(signal.SIGHUP, signal.SIG_DFL); '
                'cc.ROOT = Path(sys.argv[1]); sys.exit(cc.main(sys.argv[2:]))')
        # The fake writes its call just before it sleeps.
        process = subprocess.Popen([sys.executable, '-B', '-c', code, str(self.repo), 'review', '--output', str(self.output),
                                    '--since', self.sha], cwd=cc.ROOT / 'scripts', stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(process.kill)
        process.stdin.write('Review it')
        process.stdin.close()
        process.stdin = None
        end = time.monotonic() + 20
        while not self.calls('claude') and time.monotonic() < end:
            time.sleep(0.05)
        call, = self.calls('claude')
        self.assertTrue(Path(call['cwd']).is_dir())
        process.send_signal(sig)
        _, err = process.communicate(timeout=15)   # less than the client's sleep
        self.assertEqual(process.returncode, 130, err)
        self.assertIn('interrupted', err)
        self.assertRaises(ProcessLookupError, os.kill, call['pid'], 0)
        self.assertFalse(self.base().exists())

    def test_a_worktree_inside_the_main_checkout_gets_its_copy_outside_it(self):
        (self.repo / 'CLAUDE.md').write_text('main\n')
        inside, beside = self.repo / '.claude/worktrees/feat', self.repo.parent / 'feat'
        for number, tree in enumerate((inside, beside)):
            git(self.repo, 'worktree', 'add', '-q', '-b', f'b{number}', str(tree))
        parent = self.repo.resolve().parent
        self.assertEqual(cc.worktrees_dir(inside, self.config), parent / 'proj-.claude-worktrees-feat-cross-check')
        self.assertEqual(cc.worktrees_dir(beside, self.config), parent / 'feat-cross-check')
        base = cc.worktrees_dir(inside, self.config)
        copy = cc.add_copy(inside, base, cc.review_name(), self.sha)
        self.assertEqual([p for p in copy.parents if (p / 'CLAUDE.md').exists()], [])
        cc.remove_copy(inside, copy)
        self.assertFalse(base.exists())

    def test_a_worktree_inside_a_checkout_whose_git_folder_lies_elsewhere_gets_its_copy_outside_it(self):
        parent = self.repo.resolve().parent
        own, above = parent / 'own', parent / 'super'
        git(parent, 'clone', '-q', '--separate-git-dir', str(parent / 'own.git'), str(self.repo), str(own))
        git(parent, 'init', '-q', str(above))
        git(above, '-c', 'protocol.file.allow=always', 'submodule', '--quiet', 'add', str(self.repo), 'sub')
        for main, name in ((own, 'own'), (above / 'sub', 'sub')):
            with self.subTest(main=name):
                inside = main / '.claude/worktrees/feat'
                git(main, 'worktree', 'add', '-q', '-b', 'feat', str(inside))
                base = main.parent / f'{name}-.claude-worktrees-feat-cross-check'
                self.assertEqual(cc.worktrees_dir(inside, self.config), base)
                deeper = inside / 'deeper'   # a worktree in a worktree: outside both
                git(main, 'worktree', 'add', '-q', '-b', 'deeper', str(deeper))
                self.assertEqual(cc.worktrees_dir(deeper, self.config).parent, main.parent)
                self.assertEqual(cc.worktrees_dir(main, self.config), main.parent / f'{name}-cross-check')

    def test_the_callers_git_dir_does_not_move_the_copies(self):
        parent = self.repo.resolve().parent
        git(parent, 'init', '-q')   # another repository around the project, such as one of the home folder
        inside = self.repo / '.claude/worktrees/hooked'
        git(self.repo, 'worktree', 'add', '-q', '-b', 'hooked', str(inside))
        base = cc.worktrees_dir(inside, self.config)
        self.assertEqual(base.parent, parent)
        hook = {'GIT_DIR': git(inside, 'rev-parse', '--absolute-git-dir').strip()}
        with patch.dict(os.environ, hook):
            self.assertEqual(cc.worktrees_dir(inside, self.config), base)

    def test_an_interrupted_worktree_add_stays_an_interruption_and_leaves_nothing(self):
        real = ccw.git

        def interrupted(repo, *args, **kwargs):
            found = real(repo, *args, **kwargs)
            if args[:2] == ('worktree', 'add'):   # as a killed `git worktree add` leaves it
                real(repo, 'worktree', 'lock', '--reason', 'initializing', args[-2])
                raise KeyboardInterrupt
            return found
        with patch.object(ccw, 'git', interrupted), self.assertRaises(KeyboardInterrupt):
            cc.add_worktree(self.repo, self.base(), 'run', self.sha)
        self.assertEqual((self.base() / 'run').exists(), False)
        with patch.object(ccw, 'git', interrupted), RoundTests.failing_removal(self), self.assertRaises(KeyboardInterrupt):
            cc.add_worktree(self.repo, self.base(), 'run', self.sha)

    def test_author_chain_borrows_no_agent_the_chain_has(self):
        agents = json.loads((cc.ROOT / 'templates/agents.json').read_text())
        agents['steps'][cc.SECOND_STEP] = {**agents['steps'][cc.REVIEW_STEP], 'fallbacks': ['antigravity']}
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(agents))
        self.assertEqual(cc.author_chain(self.repo, ['code-review', 'subagent:ap-reviewer'], 'codex'),
                         ['code-review', 'antigravity', 'subagent:ap-reviewer'])

    def test_both_reviews_of_a_tier_cover_the_commit_of_its_start(self):
        self.agents()
        real, real_worktree = cc.review_command, cc.add_worktree
        for args in (('--since', 'HEAD'), ('--with-changes',)):
            with self.subTest(args=args):
                patches = []

                def seen(repo, base, name, sha, patch, patches=patches):
                    patches.append(patch and patch.read_text())
                    return real_worktree(repo, base, name, sha, patch)
                sha = git(self.repo, 'rev-parse', 'HEAD')
                (self.repo / 'app.py').write_text(f'print({args!r})\n')

                def then_commit(*given, **named):
                    found = real(*given, **named)
                    git(self.repo, 'commit', '-q', '-am', 'meanwhile')
                    (self.repo / 'app.py').write_text('print("later")\n')
                    return found
                with patch.object(cc, 'review_command', then_commit), patch.object(cc, 'add_worktree', seen):
                    code, out = self.main('--tier', 'high', '--mode', 'queue', *args)
                self.assertEqual(len(patches), 2)
                self.assertEqual(patches[0], patches[1])  # the later edit is in neither
                self.assertEqual('with-changes' in (patches[0] or ''), '--with-changes' in args)
                self.assertEqual(code, 0, out)
                for path in (self.output, self.second_output()):
                    self.assertIn(f'commit {sha}', path.read_text().splitlines()[0])
                rows = self.run_records()[-2:]
                self.assertEqual([row['sha'] for row in rows], [sha, sha])
                self.assertEqual({row.get('start') for row in rows}, {sha if '--since' in args else None})

    def test_a_subagent_of_a_tier_gets_the_patch_the_other_review_read(self):
        self.agents()
        self.behave(codex=['limit'], opencode=['auth'])
        (self.repo / 'app.py').write_text('print("first")\n')
        real = cc.review_command

        def then_edit(*given, **named):
            try:
                return real(*given, **named)
            finally:
                (self.repo / 'app.py').write_text('print("later")\n')
        with patch.object(cc, 'review_command', then_edit):
            code, out = self.main('--tier', 'high', '--mode', 'queue', '--with-changes')
        self.assertEqual(code, cc.USE_SUBAGENT, out)
        kept = self.output.with_name('T-1-changes.patch')
        self.assertIn(f'the uncommitted changes to review are the patch {kept}', out.split('next: ')[1])
        self.assertIn('+print("first")', kept.read_text())
        self.assertNotIn('later', kept.read_text())

    def test_a_second_review_no_other_agent_gives_goes_to_the_reviewer_subagent(self):
        self.agents()
        self.behave(codex=['limit'], opencode=['auth'])
        code, out = self.main('--tier', 'high', '--mode', 'queue', '--since', 'HEAD', '--author', 'claude')
        self.assertEqual(code, cc.USE_SUBAGENT, out)
        self.assertEqual(self.reviewer(self.output), 'antigravity')
        self.assertFalse(self.second_output().exists())
        self.assertIn(f'result 1: antigravity reviewed in {self.output}\n', out)
        self.assertIn('result 2: the subagent ap-reviewer reviews (', out)
        self.assertIn('), not independent\n', out.split('result 2: ')[1])
        self.assertTrue(out.endswith(f'next: run the subagent ap-reviewer on its own model on {self.sha}..{self.sha}, with the '
                                     f'same brief; its report goes to {self.second_output()}; it includes the guard check: '
                                     f'{cc.GUARD_MUTATION}\n'), out)
        self.assertNotIn('nothing to run', out)

    def test_the_same_subagent_never_gives_both_reviews_of_a_tier(self):
        self.agents()
        self.behave(codex=['auth'], agy=['auth'], opencode=['auth'])
        code, out = self.main('--tier', 'high', '--mode', 'queue', '--since', 'HEAD', '--author', 'claude')
        self.assertEqual(code, cc.USE_SUBAGENT, out)
        self.assertIn('result 1: the subagent ap-reviewer reviews (', out)
        self.assertIn('result 2: no review: the subagent ap-reviewer already gives review 1 and no other agent '
                      'answered (', out)
        self.assertEqual(out.count('next: '), 1, out)
        self.assertIn(f'next: run the subagent ap-reviewer on its own model on {self.sha}..{self.sha}, with the same brief; '
                      f'its report goes to {self.output}; it includes the guard check above\n', out)
        self.assertEqual(out.count(cc.GUARD_MUTATION), 1, out)

    def test_a_chain_without_an_answer_is_the_reviewer_subagent_s_review_in_a_tier(self):
        # parallel.review ends in no subagent: review alone exits 1 there, and the texts sent the coordinator to the subagent.
        self.agents()
        self.behave(codex=['auth'], agy=['auth'], opencode=['auth'])
        code, out = self.main('--tier', 'normal', '--mode', 'group', '--since', 'HEAD', '--author', 'claude')
        self.assertEqual(code, cc.USE_SUBAGENT, out)
        self.assertIn('result 1: the subagent ap-reviewer reviews (no agent of step parallel.review answered', out)
        self.assertIn('next: run the subagent ap-reviewer with model sonnet on ', out)

    def test_a_tier_s_subagent_runs_on_the_tier_s_model_and_the_level_s_effort(self):
        # No config/agents.json: the queue's step is the subagent, and a low task has no step of its own.
        self.levels(levels={'2': {'effort': 'high'}})
        for tier, said in (('low', 'with model sonnet on'), ('normal', 'with model sonnet at effort high on'),
                           ('high', 'on its own model on')):
            with self.subTest(tier=tier):
                code, out = self.main('--tier', tier, '--mode', 'queue', '--since', 'HEAD')
                self.assertEqual((code, self.calls()), (cc.USE_SUBAGENT, []), out)
                self.assertIn(f'next: run the subagent ap-reviewer {said} {self.sha}..{self.sha}, with the same brief', out)
                self.assertEqual('has no step parallel.review-low; queue.task-review is used' in out, tier == 'low')
        # A project names another model for a tier.
        (self.repo / 'config/parallel.json').write_text(json.dumps({'review_tiers': {'high': {'subagent_model': 'haiku'}}}))
        self.assertIn('next: run the subagent ap-reviewer with model haiku on ',
                      self.main('--tier', 'high', '--mode', 'queue', '--since', 'HEAD')[1])

    def test_a_tier_at_a_level_with_a_verifier_names_it_once_after_its_reviews(self):
        self.agents()
        self.levels(levels={'3': {'verifier': 'ap-verifier'}})
        code, out = self.main('--tier', 'high', '--mode', 'queue', '--since', 'HEAD')
        self.assertEqual(code, cc.USE_SUBAGENT, out)
        self.assertEqual(out.count('run the subagent ap-verifier'), 1, out)
        self.assertIn('next: once every review above has answered, run the subagent ap-verifier', out.splitlines()[-1])
        # It reads the changes the reviews read, also when no review is left to the session.
        (self.repo / 'app.py').write_text('print(2)\n')
        code, out = self.main('--tier', 'high', '--mode', 'queue', '--with-changes')
        patch_file = self.output.with_name(f'{self.output.stem}-changes.patch')
        self.assertIn('run the subagent ap-verifier', out.splitlines()[-1])
        self.assertIn(f'the uncommitted changes to review are the patch {patch_file}', out.splitlines()[-1])
        self.assertIn('print(2)', patch_file.read_text())

    def test_a_level_the_project_refuses_is_reviewed_without_it_and_the_tier_says_so(self):
        self.agents()
        self.levels(levels={'3': {'needs_reason': True}})
        code, out = self.main('--tier', 'high', '--mode', 'queue', '--since', 'HEAD', '--task', 'T-1')
        self.assertEqual(code, 0, out)
        self.assertIn('note: level 3 does not apply here (level 3 needs --reason', out)
        self.assertIn('tier high (queue): no level; steps queue.task-review, parallel.review-2\n', out)
        self.assertEqual([(row['step'], row.get('level')) for row in self.run_records()[-2:]],
                         [('queue.task-review', None), ('parallel.review-2', None)])

    def test_a_tier_whose_chain_ends_in_a_skill_names_the_command_and_the_report(self):
        agents = external_agents()
        agents['steps'][cc.REVIEW_STEP]['fallbacks'] = ['skill:code-review']
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(agents))
        self.levels(levels={'2': {'effort': 'xhigh'}})
        self.behave(codex=['limit'])
        code, out = self.main('--tier', 'normal', '--mode', 'queue', '--since', 'HEAD', '--author', 'claude')
        self.assertEqual(code, cc.USE_SUBAGENT, out)
        self.assertIn('result 1: the skill code-review reviews (', out)
        self.assertIn(f'next: run the skill code-review in this session, never through a subagent: /code-review xhigh '
                      f'{self.sha}..{self.sha} (never --fix or --comment); check the brief\'s acceptance criteria beside it and '
                      f'write the findings to {self.output} under a line with the skill, its effort, the range and not '
                      'independent\n', out)

    def test_the_guard_check_of_a_tier_s_level_reaches_what_the_session_runs(self):
        self.agents()
        self.behave(codex=['auth'], agy=['auth'], opencode=['auth'])
        code, out = self.main('--tier', 'high', '--mode', 'group', '--since', 'HEAD')
        self.assertEqual(code, cc.USE_SUBAGENT, out)
        self.assertIn('; it includes the guard check: ' + cc.GUARD_MUTATION, out.split('next: ')[1])
        self.assertNotIn('guard check', self.main('--tier', 'normal', '--mode', 'group', '--since', 'HEAD')[1])

    def test_a_step_the_project_lacks_takes_another_of_the_tier(self):
        agents = external_agents()
        del agents['steps']['parallel.review-low'], agents['steps']['parallel.review-2']
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(agents))
        code, out = self.main('--tier', 'low', '--mode', 'group', '--since', 'HEAD')
        self.assertEqual(code, 0, out)
        self.assertIn('config/agents.json has no step parallel.review-low; parallel.review is used', out)
        self.assertEqual(self.run_records()[-1]['step'], 'parallel.review')
        # A missing second step: the rest of the first step's chain, never the agent that reviewed already.
        code, out = self.main('--tier', 'high', '--mode', 'group', '--since', 'HEAD')
        self.assertEqual(code, 0, out)
        self.assertIn('config/agents.json has no step parallel.review-2; the other agents of parallel.review are asked', out)
        self.assertEqual((self.reviewer(self.output), self.reviewer(self.second_output())), ('codex', 'antigravity'))
        # Only the agents after the one that answered: those before it failed a moment ago.
        self.behave(codex=['limit'])
        code, out = self.main('--tier', 'high', '--mode', 'group', '--since', 'HEAD')
        self.assertEqual(code, 0, out)
        self.assertEqual((self.reviewer(self.output), self.reviewer(self.second_output())), ('antigravity', 'opencode'))
        self.assertEqual(len(self.calls('codex')), 3)   # the low review, then once per high tier, never for a second review

    def test_a_project_s_own_tier_table_is_read_and_a_wrong_one_refused(self):
        self.agents()
        (self.repo / 'config/parallel.json').write_text(json.dumps({'review_tiers': {'normal': {'queue': ['parallel.review']}}}))
        code, out = self.main('--tier', 'normal', '--mode', 'queue', '--since', 'HEAD')
        self.assertEqual(code, 0, out)
        self.assertEqual((self.run_records()[-1]['step'], self.run_records()[-1]['level']), ('parallel.review', '2'))
        (self.repo / 'config/parallel.json').write_text(json.dumps({'review_tiers': {'normal': {'queue': []}}}))
        self.assertIn("config/parallel.json: 'review_tiers.normal.queue' must be a list of step names",
                      self.refused('--tier', 'normal', '--mode', 'queue'))

    def test_a_tier_refuses_the_options_it_sets_itself(self):
        self.agents()
        for args, said in ((('--tier', 'low'), '--tier and --mode go together'),
                           (('--mode', 'queue'), '--tier and --mode go together'),
                           (('--tier', 'low', '--mode', 'queue', '--level', '1'), '--tier sets the step, the level and the agents'),
                           (('--tier', 'low', '--mode', 'queue', '--step', 'parallel.review'), 'leave out --step'),
                           (('--tier', 'low', '--mode', 'queue', '--fixup', '--since', 'HEAD'), 'leave out --fixup'),
                           (('--tier', 'low', '--mode', 'queue', '--second', 'codex'), 'leave out --second')):
            with self.subTest(args=args):
                self.assertIn(said, self.refused(*args))
        self.assertEqual(self.calls(), [])
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.main('--tier', 'low', '--mode', 'queue', brief='  ')[0], 1)
        self.assertIn('the brief is empty', err.getvalue())

    def test_wrong_settings_stop_a_tier_instead_of_becoming_the_subagent_s_review(self):
        template = external_agents()
        two_sides = {**template, 'steps': {**template['steps'], 'parallel.review-2': template['steps']['cross-check.second']}}
        for agents, tiers, tier, said in (
                ('{broken', {}, 'normal', 'config/agents.json: '),
                (json.dumps(template), {'normal': {'queue': ['cross-check.second']}}, 'normal', 'step cross-check.second has two sides'),
                (json.dumps(template), {'normal': {'queue': ['no.such-step']}}, 'normal', 'no step no.such-step'),
                # The second review's step: nothing runs, the first review neither.
                (json.dumps(two_sides), {}, 'high', 'steps.parallel.review-2: review runs it')):
            with self.subTest(said=said):
                (self.repo / cc.AGENTS_CONFIG).write_text(agents)
                (self.repo / 'config/parallel.json').write_text(json.dumps({'review_tiers': tiers}))
                for run in (self.main, self.check_tier):
                    out = io.StringIO()
                    with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(out):
                        code = run('--tier', tier, '--mode', 'queue')[0]
                    self.assertEqual(code, 1, err.getvalue())
                    self.assertIn(said, err.getvalue())
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.output.exists())
        (self.repo / 'config/parallel.json').write_text('[]')
        self.assertIn('config/parallel.json must be an object', self.refused('--tier', 'normal', '--mode', 'queue'))

    def test_check_review_names_no_level_when_the_review_would_run_without_it(self):
        self.agents()
        self.levels(levels={'3': {'needs_reason': True}})
        code, out = self.check_tier('--tier', 'high', '--mode', 'queue')
        self.assertEqual(code, 0, out)
        self.assertIn('note: level 3 does not apply here (level 3 needs --reason', out)
        self.assertIn('tier high (queue): no level; steps queue.task-review, parallel.review-2\n', out)
        # With its reason the review keeps the level.
        code, out = self.main('--tier', 'high', '--mode', 'queue', '--since', 'HEAD', '--reason', 'a permission check')
        self.assertEqual(code, 0, out)
        self.assertIn('tier high (queue): level 3; steps ', out)
        self.assertEqual([row['level'] for row in self.run_records()[-2:]], ['3', '3'])

    def check_tier(self, *args):
        out = io.StringIO()
        with patch.object(cc, 'ROOT', self.repo), contextlib.redirect_stdout(out):
            code = cc.main(['check', '--review', *args])
        return code, out.getvalue()

    def test_check_review_names_who_reviews_each_step_of_a_tier(self):
        self.agents()
        code, out = self.check_tier('--tier', 'high', '--mode', 'queue')
        self.assertEqual(code, 0, out)
        self.assertIn('tier high (queue): level 3; steps queue.task-review, parallel.review-2\n', out)
        self.assertIn('step queue.task-review: codex, then antigravity, then subagent:ap-reviewer\n'
                      'review uses codex (Codex), model gpt-6.2-sol\n', out)
        self.assertIn('step parallel.review-2: antigravity, then opencode\nreview uses antigravity (Antigravity)', out)
        self.assertEqual(self.calls(), [])
        # Without config/agents.json a low task is the subagent's.
        (self.repo / cc.AGENTS_CONFIG).unlink()
        code, out = self.check_tier('--tier', 'low', '--mode', 'queue')
        self.assertEqual(code, 0, out)
        self.assertIn('has no step parallel.review-low; queue.task-review is used', out)
        self.assertIn('review uses the subagent ap-reviewer', out)

    def test_check_review_fails_when_a_review_of_the_tier_would_fall_to_the_reviewer_subagent(self):
        self.agents()
        (self.bin / 'codex').unlink()
        # The second review never asks the agent that would give the first.
        code, out = self.check_tier('--tier', 'high', '--mode', 'queue')
        self.assertEqual(code, 0, out)
        self.assertIn('review uses antigravity (Antigravity)', out.split('step parallel.review-2: ')[0])
        self.assertIn('step parallel.review-2: opencode\nreview uses opencode (OpenCode)', out)
        (self.bin / 'agy').unlink()
        (self.bin / 'opencode').unlink()
        # queue.task-review ends in a subagent of its own; parallel.review-2 and parallel.review end in none.
        code, out = self.check_tier('--tier', 'normal', '--mode', 'queue')
        self.assertEqual(code, 0, out)
        self.assertNotIn('reviews instead', out)
        code, out = self.check_tier('--tier', 'high', '--mode', 'queue')
        self.assertEqual(code, 1, out)
        self.assertIn('review uses the subagent ap-reviewer', out.split('step parallel.review-2: ')[0])
        self.assertIn('review: no agent of step parallel.review-2 can answer\n'
                      'review 2: the subagent ap-reviewer reviews instead, on its own model, unless it gives an earlier '
                      'review of the tier\n', out)
        code, out = self.check_tier('--tier', 'normal', '--mode', 'group')
        self.assertEqual(code, 1, out)
        self.assertIn('review 1: the subagent ap-reviewer reviews instead, with model sonnet', out)
        self.assertEqual(self.calls(), [])
        # Without config/agents.json a high task has one review, the subagent's: the second has no agent to ask.
        (self.repo / cc.AGENTS_CONFIG).unlink()
        code, out = self.check_tier('--tier', 'high', '--mode', 'queue')
        self.assertEqual(code, 1, out)
        self.assertIn('step queue.task-review: no agent is left\n', out)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cc.main(['check', '--tier', 'high', '--mode', 'queue']), 1)
        self.assertIn('--tier and --mode are for check --review', err.getvalue())

    def test_a_tier_of_three_steps_asks_a_third_agent(self):
        self.agents()
        steps = ['queue.task-review', 'parallel.review-2', 'parallel.review']
        (self.repo / 'config/parallel.json').write_text(json.dumps({'review_tiers': {'high': {'queue': steps}}}))
        third = self.output.with_name('T-1-3.md')
        code, out = self.main('--tier', 'high', '--mode', 'queue', '--since', 'HEAD', '--author', 'claude')
        self.assertEqual(code, 0, out)
        self.assertIn(f'review 3 of 3: step parallel.review, output {third}\n', out)
        self.assertEqual([self.reviewer(path) for path in (self.output, self.second_output(), third)],
                         ['codex', 'antigravity', 'opencode'])
        self.assertTrue(out.endswith(f'result 1: codex reviewed in {self.output}\n'
                                     f'result 2: antigravity reviewed in {self.second_output()}\n'
                                     f'result 3: opencode reviewed in {third}, weak fallback\n'
                                     'next: nothing to run\n'), out)
        code, out = self.check_tier('--tier', 'high', '--mode', 'queue')
        self.assertEqual(code, 0, out)
        self.assertIn('step parallel.review-2: antigravity, then opencode\n', out)
        self.assertIn('step parallel.review: opencode\nreview uses opencode (OpenCode)', out)
        # No third agent is left: the reviewer subagent gives the third review.
        self.behave(opencode=['auth'])
        third.unlink()
        code, out = self.main('--tier', 'high', '--mode', 'queue', '--since', 'HEAD', '--author', 'claude')
        self.assertEqual(code, cc.USE_SUBAGENT, out)
        self.assertIn('result 3: the subagent ap-reviewer reviews (', out)
        self.assertIn(f'its report goes to {third}; it includes the guard check: ', out.split('next: ')[1])
        self.assertFalse(third.exists())


class SidesTests(CrossCheckTestCase):
    """Any two agents argue, each side with its own ordered fallbacks (user decision 2026-12-08)."""
    def setUp(self):
        super().setUp()
        (self.repo / 'config').mkdir()
        (self.repo / cc.CONFIG).write_text(json.dumps(self.config))
        self.template = external_agents()
        self.write(self.template)

    def write(self, agents):
        (self.repo / cc.AGENTS_CONFIG).write_text(json.dumps(agents))

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(cc, 'ROOT', self.repo), patch.object(cc, 'login_warning', return_value=None), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cc.main(list(argv))
        return code, out.getvalue() + err.getvalue()

    def test_the_default_pair_is_antigravity_and_codex_with_claude_last(self):
        self.assertEqual(cc.step_of(self.template, cc.DEFAULT_STEP), {'sides': [
            {'agent': 'antigravity', 'fallbacks': ['opencode', 'claude']},
            {'agent': 'codex', 'fallbacks': ['opencode', 'claude']}]})
        self.assertEqual(cc.step_of(self.template, 'queue.held-review'), cc.step_of(self.template, cc.DEFAULT_STEP))
        config = cc.load_config(self.repo)
        self.assertEqual((cc.pair(config), cc.sides_of(config)[0]['fallbacks']),
                         (('antigravity', 'codex'), ['opencode', 'claude']))

    def test_the_steps_review_uses_stay_single_agent(self):
        # /ap-parallel and the queue run `review` on these steps; a sides step there would refuse every review.
        for step in ('parallel.review', cc.REVIEW_STEP, 'parallel.review-2'):
            with self.subTest(step):
                found = cc.step_of(self.template, step)
                self.assertNotIn('sides', found)
                self.assertIn(found['agent'], cc.SECONDS)
                self.assertTrue(cc.load_config(self.repo, step=step, review=True)['chain'])
        self.assertEqual(cc.step_chain(self.template, 'parallel.review'), ['codex', 'antigravity', 'opencode'])

    def test_sides_errors(self):
        steps = self.template['steps']
        side = lambda agent, *fallbacks: {'agent': agent, 'fallbacks': list(fallbacks)}
        for sides, message in (
                ([side('codex')], 'list of two'),
                ([side('codex'), side('codex', 'opencode')], 'different agents'),
                ([side('codex', 'subagent:ap-reviewer'), side('antigravity')], 'no subagent'),
                ([side('codex', 'opencode', 'opencode'), side('antigravity')], 'once in a side'),
                ([side('codex', 'codex'), side('antigravity')], 'once in a side'),
                ([side('cursor'), side('antigravity')], 'each agent is'),
                ([{'agent': 'codex', 'model': 'x'}, side('antigravity')], 'list of two'),
                ('codex,antigravity', 'list of two')):
            with self.subTest(message):
                self.write({**self.template, 'steps': {**steps, cc.DEFAULT_STEP: {'sides': sides}}})
                with self.assertRaisesRegex(cc.RunError, message):
                    cc.load_config(self.repo)
        self.write({**self.template, 'steps': {**steps, cc.DEFAULT_STEP: {'sides': [side('claude'), side('codex')],
                                                                          'agent': 'codex'}}})
        with self.assertRaisesRegex(cc.RunError, 'no key agent'):
            cc.load_config(self.repo)

    def test_codex_against_antigravity_end_to_end(self):
        self.config = cc.load_config(self.repo)
        status = self.start(max_rounds=1)
        self.assertEqual((status['status'], status['agents']), ('done', ['antigravity', 'codex']))
        self.assertEqual(status['sides'], [{'agent': 'antigravity', 'fallbacks': ['opencode', 'claude']},
                                           {'agent': 'codex', 'fallbacks': ['opencode', 'claude']}])
        self.assertEqual(self.calls('claude'), [])
        self.assertEqual(sorted(p.name for p in Path(status['folder']).glob('0*-result.md')),
                         ['00-antigravity-result.md', '00-codex-result.md', '01-antigravity-result.md',
                          '01-codex-result.md'])
        agy = json.loads(self.calls('agy')[0]['stdin'])['message']['content']
        self.assertIn('between Antigravity and Codex', agy)
        self.assertNotIn('{{', agy)
        # Round 1: each checks the other's round-0 answer.
        self.assertRegex(json.loads(self.calls('agy')[1]['stdin'])['message']['content'],
                         r'(?s)<other-answer agent="Codex">.*# codex answer')
        self.assertRegex(self.calls('codex')[1]['stdin'], r'(?s)<other-answer agent="Antigravity">.*# agy answer')
        text = cc.summary(status)
        self.assertIn('Antigravity open / new / decisions | Codex open / new / decisions', text)
        self.assertIn('01-antigravity-result.md', text)
        self.assertIn('fallback: opencode, then claude if antigravity', text)
        self.assertIn('fallback: opencode, then claude if codex', text)
        self.assertNotIn('not independent', text)
        self.assertNotIn('Claude Code', text)

    def test_a_fallback_on_each_side_and_claude_as_the_last(self):
        self.config = cc.load_config(self.repo)
        self.behave(agy=['limit'], codex=['ok', 'auth'])
        status = self.start(max_rounds=1)
        self.assertEqual((status['status'], self.slept), ('done', []))
        self.assertEqual([(m['side'], m['from'], m['to'], m['round']) for m in status['switch']],
                         [(0, 'antigravity', 'opencode', 0), (1, 'codex', 'claude', 1)])
        # OpenCode, on the other side by then, is skipped; Claude Code reads only, as before.
        self.assertEqual(status['agents'], ['opencode', 'claude'])
        self.assertEqual(len(self.calls('opencode')), 2)
        argv = self.calls('claude')[0]['argv']
        self.assertEqual(argv[argv.index('--tools') + 1], cc.CLAUDE_TOOLS)
        self.assertIn("written by Codex: check it like your own", self.calls('claude')[0]['stdin'])
        self.assertEqual(sorted(p.name for p in Path(status['folder']).glob('01-*-result.md')),
                         ['01-claude-result.md', '01-opencode-result.md'])
        self.assertEqual(cc.members(status), ('antigravity', 'opencode', 'codex', 'claude'))
        self.assertEqual((cc.agent_at(status, 1, 0), cc.agent_at(status, 1, 1)), ('codex', 'claude'))
        text = cc.summary(status)
        self.assertIn('fallback: OpenCode took over from Antigravity in round 0 and kept the side to the end', text)
        self.assertIn('fallback: Claude Code took over from Codex in round 1 and kept the side to the end', text)
        self.assertIn("Claude Code took part in this run, so the session's final check is not independent of one side",
                      text)

    def test_a_side_never_takes_the_agent_of_the_other_side(self):
        self.config.update(sides=[{'agent': 'codex', 'fallbacks': ['antigravity']},
                                  {'agent': 'antigravity', 'fallbacks': ['opencode']}],
                           opencode={'model': 'opencode/free', 'effort': None})
        self.behave(codex=['limit', 'ok'])
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], self.slept, status['agents']), ('done', [120], ['codex', 'antigravity']))
        self.assertNotIn('switch', status)
        # Mid-run: side 1 passes to OpenCode in round 0; in round 1 side 0's only fallback is that agent, so it waits.
        self.slept.clear()
        self.config.update(sides=[{'agent': 'codex', 'fallbacks': ['opencode']},
                                  {'agent': 'antigravity', 'fallbacks': ['opencode']}])
        self.behave(codex=['ok', 'limit', 'ok'], agy=['limit'])
        status = self.start(max_rounds=1)
        self.assertEqual((status['status'], self.slept, status['agents']), ('done', [120], ['codex', 'opencode']))
        self.assertEqual([(m['side'], m['to']) for m in status['switch']], [(1, 'opencode')])

    def test_two_sides_failing_at_once_never_take_the_same_fallback(self):
        # Both sides hit a limit in round 0 and both chains name OpenCode next. The readiness check of the side that
        # asks first is held until the other side has taken OpenCode, so the first must see it taken.
        self.config = cc.load_config(self.repo)
        self.behave(agy=['limit'], codex=['limit'])
        real, write, asked, taken = cc.client_problems, cc.write_status, [], threading.Event()
        guard = threading.Lock()

        def problems(repo, name):
            if name == 'opencode':
                with guard:
                    asked.append(name)
                    first = len(asked) == 1
                if first:
                    taken.wait(10)
            return real(repo, name)

        def written(folder, status):
            write(folder, status)
            if 'opencode' in (status.get('agents') or []):
                taken.set()

        with patch.object(ccr, 'client_problems', problems), patch.object(ccr, 'write_status', written):
            status = self.start(max_rounds=0)
        self.assertTrue(taken.is_set())
        self.assertEqual(asked, ['opencode', 'opencode'])  # both sides reached the patched check, so the race ran
        self.assertEqual((status['status'], sorted(status['agents'])), ('done', ['claude', 'opencode']))
        self.assertEqual(sorted(m['to'] for m in status['switch']), ['claude', 'opencode'])

    def test_claude_over_budget_on_a_side_with_fallbacks_fails_the_run(self):
        self.config = cc.load_config(self.repo, pair=['claude', 'codex'])
        self.assertEqual(cc.sides_of(self.config)[0], {'agent': 'claude', 'fallbacks': ['opencode']})
        self.config['max_budget_usd'] = 1.5
        self.behave(claude=['budget'])
        status = self.start(max_rounds=0)
        self.assertEqual(status['status'], 'failed')
        self.assertIn('reached max_budget_usd', status['error'])
        self.assertNotIn('switch', status)
        self.assertEqual(self.calls('opencode'), [])

    def test_the_other_side_reads_the_replaced_agents_answer_then_the_fallbacks(self):
        self.config = cc.load_config(self.repo)
        self.behave(agy=['ok', 'limit'])
        status = self.start(max_rounds=2)
        self.assertEqual(status['status'], 'done')
        self.assertEqual([(m['side'], m['from'], m['to'], m['round']) for m in status['switch']],
                         [(0, 'antigravity', 'opencode', 1)])
        round1, round2 = self.calls('codex')[1]['stdin'], self.calls('codex')[2]['stdin']
        self.assertRegex(round1, r'(?s)<other-answer agent="Antigravity">.*# agy answer')
        self.assertRegex(round2, r'(?s)<other-answer agent="OpenCode">.*# opencode answer')
        self.assertIn("written by Antigravity: check it like your own", self.calls('opencode')[0]['stdin'])

    def test_fallback_takes_any_agent_and_an_old_form_step_refuses_claude(self):
        self.assertEqual(cc.fallback_list('opencode,claude'), 'opencode,claude')
        self.assertEqual(cc.sides_of(cc.load_config(self.repo, fallback='claude'))[1]['fallbacks'], ['claude'])
        with self.assertRaisesRegex(cc.RunError, 'fallback is'):
            cc.load_config(self.repo, fallback='claude', step='parallel.review')
        self.assertEqual(self.main('check', '--fallback', 'opencode,claude')[0], 0)

    def test_check_warns_of_claudes_sign_in_only_when_claude_takes_part(self):
        out = io.StringIO()
        with patch.object(cc, 'ROOT', self.repo), patch.object(cc, 'login_warning', return_value='warning: sign-in'), \
                contextlib.redirect_stdout(out):
            self.assertEqual(cc.main(['check', '--fallback', 'none']), 0)
            self.assertNotIn('warning: sign-in', out.getvalue())
            self.assertEqual(cc.main(['check']), 0)
        self.assertIn('warning: sign-in', out.getvalue())

    def test_check_gives_a_spare_to_one_side_only_as_start_does(self):
        self.write({**self.template, 'steps': {**self.template['steps'], cc.DEFAULT_STEP: {'sides': [
            {'agent': 'codex', 'fallbacks': ['opencode']}, {'agent': 'antigravity', 'fallbacks': ['opencode']}]}}})
        (self.bin / 'codex').unlink()
        (self.bin / 'agy').unlink()
        self.assertTrue(any('agy' in p or 'antigravity' in p for p in cc.check(self.repo)), cc.check(self.repo))
        with self.assertRaisesRegex(cc.RunError, 'not installed'):
            self.start(max_rounds=0)

    def test_a_claude_side_that_cannot_run_starts_with_its_fallback(self):
        self.config = cc.load_config(self.repo, pair=['claude', 'antigravity'])
        (self.bin / 'logged-out').write_text('')
        self.assertEqual(cc.check(self.repo, pair=['claude', 'antigravity']), [])
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], status['agents']), ('done', ['opencode', 'antigravity']))
        self.assertEqual((status['switch'][0]['side'], status['switch'][0]['from']), (0, 'claude'))
        self.assertEqual(self.calls('claude'), [])

    def test_a_review_step_that_resolves_to_sides_is_refused(self):
        self.write({**self.template, 'steps': {**self.template['steps'], 'parallel.review': {'inherit': cc.DEFAULT_STEP}}})
        with self.assertRaisesRegex(cc.RunError, 'steps.parallel.review: review runs it'):
            cc.load_config(self.repo)

    def test_a_side_that_cannot_run_starts_with_its_fallback(self):
        (self.bin / 'agy').unlink()
        code, out = self.main('check')
        self.assertEqual(code, 0, out)
        self.assertIn('antigravity: Antigravity, model gemini-4-neon, effort medium; not ready', out)
        self.assertIn('fallback opencode: OpenCode, model auto-free', out)
        self.assertIn('fallback claude: Claude Code, model opus, effort medium, at most $10 per round; ready', out)
        self.assertIn('codex: Codex, model gpt-6.2-sol, effort medium; ready', out)
        self.assertIn('start uses the fallback opencode from round 0 in place of antigravity', out)
        self.assertIn('fallback: opencode, then claude take over at once, in this order, if codex', out)
        self.config = cc.load_config(self.repo)
        status = self.start(max_rounds=0)
        self.assertEqual((status['status'], status['agents']), ('done', ['opencode', 'codex']))
        self.assertEqual(status['switch'][0]['side'], 0)
        (self.bin / 'opencode').unlink()
        (self.bin / 'claude').unlink()
        self.assertEqual(self.main('check')[0], 1)

    def test_pair_second_and_fallback_on_the_command_line(self):
        sides = lambda **kwargs: cc.sides_of(cc.load_config(self.repo, **kwargs))
        self.assertEqual(sides(pair=['codex', 'antigravity']),
                         [{'agent': 'codex', 'fallbacks': ['opencode', 'claude']},
                          {'agent': 'antigravity', 'fallbacks': ['opencode', 'claude']}])
        # The other side's agent and a side's own leave its fallbacks.
        self.assertEqual(sides(pair=['claude', 'opencode']),
                         [{'agent': 'claude', 'fallbacks': []}, {'agent': 'opencode', 'fallbacks': []}])
        self.assertEqual(sides(fallback='none'), [{'agent': 'antigravity', 'fallbacks': []},
                                                  {'agent': 'codex', 'fallbacks': []}])
        self.assertEqual(sides(fallback='opencode,codex'), [{'agent': 'antigravity', 'fallbacks': ['opencode']},
                                                            {'agent': 'codex', 'fallbacks': ['opencode']}])
        with self.assertRaisesRegex(cc.RunError, 'use --pair'):
            cc.load_config(self.repo, 'opencode')
        # The old form: --pair puts both sides in place of Claude Code and the step's agent; its fallbacks stay.
        self.write({**self.template, 'steps': {**self.template['steps'], 'old': {
            'agent': 'codex', 'fallbacks': ['antigravity', 'opencode']}}})
        self.assertEqual(sides(step='old'), [{'agent': 'claude', 'fallbacks': []},
                                             {'agent': 'codex', 'fallbacks': ['antigravity', 'opencode']}])
        self.assertEqual(sides(step='old', pair=['opencode', 'codex']),
                         [{'agent': 'opencode', 'fallbacks': []}, {'agent': 'codex', 'fallbacks': ['antigravity']}])
        # --fallback stands beside the pair, not beside the agent that the pair replaced (#359); a side's own agent is left out.
        for given, left in (('codex', ['codex']), ('opencode', ['opencode']), ('antigravity', []), ('none', []),
                            ('antigravity,codex', ['codex'])):
            self.assertEqual(sides(step='old', pair=['claude', 'antigravity'], fallback=given),
                             [{'agent': 'claude', 'fallbacks': []}, {'agent': 'antigravity', 'fallbacks': left}], given)
        for options in ({'fallback': 'codex'}, {'pair': ['claude', 'antigravity'], 'fallback': 'codex,codex'},
                        {'pair': ['claude', 'antigravity'], 'fallback': 'claude'}):
            with self.assertRaisesRegex(cc.RunError, '--fallback: fallback is'):
                cc.load_config(self.repo, step='old', **options)
        with self.assertRaisesRegex(cc.RunError, '--second and --pair'):
            cc.load_config(self.repo, 'antigravity', step='old', pair=['claude', 'opencode'])
        for wrong in ('codex', 'codex,codex', 'codex,cursor', 'a,b,c'):
            with self.assertRaises(argparse.ArgumentTypeError):
                cc.pair_list(wrong)
        seen = []

        def started(*args, **kwargs):
            seen.append(args)
            raise cc.RunError('stop')

        with patch.object(cc, 'start', started), patch('sys.stdin', io.StringIO('task')):
            self.assertEqual(self.main('start', '--pair', 'opencode,claude', '--effort', 'high')[0], 1)
        self.assertEqual((cc.pair(seen[0][1]), seen[0][7]['claude'], seen[0][7]['opencode']),
                         (('opencode', 'claude'), 'high', None))

    def test_review_refuses_a_sides_step(self):
        code, out = self.main('review', '--output', str(Path(self.tmp.name) / 'r.md'), '--step', 'queue.held-review')
        self.assertEqual(code, 1)
        self.assertIn('step queue.held-review has two sides; review takes a step with one agent', out)
        code, out = self.main('check', '--review', '--step', cc.DEFAULT_STEP)
        self.assertEqual(code, 1)
        self.assertIn('has two sides', out)
        self.assertEqual(self.calls(), [])

    def test_a_status_from_before_the_sides_is_read_and_resumed(self):
        self.config.update(fallbacks=['antigravity', 'opencode'], opencode={'model': 'opencode/free', 'effort': None})
        self.behave(claude=['ok', 'ok', 'fail', 'ok'], codex=['ok', 'limit'])
        status = self.start(max_rounds=2)
        self.assertEqual((status['status'], status['completed_round']), ('failed', 1))
        # As 0.99 wrote it: no sides, the second side's fallbacks, switch entries without a side.
        del status['sides']
        status.update(fallbacks=['antigravity', 'opencode'],
                      switch=[{k: v for k, v in m.items() if k != 'side'} for m in status['switch']])
        cc.write_status(Path(status['folder']), status)
        self.assertEqual(cc.sides_of(status), [{'agent': 'claude', 'fallbacks': []},
                                               {'agent': 'codex', 'fallbacks': ['antigravity', 'opencode']}])
        self.assertEqual((cc.fallbacks_left(status, 1), cc.agent_at(status, 1, 0)), (['opencode'], 'codex'))
        code, out = self.main('status', status['run'])
        self.assertEqual(code, 1, out)
        self.assertIn('fallback: opencode if antigravity', out)
        self.assertIn('not independent of one side', out)
        with contextlib.redirect_stdout(io.StringIO()):
            status = cc.resume(self.repo, self.config, status['run'], sleep=self.slept.append)
        self.assertEqual((status['status'], status['agents']), ('done', ['claude', 'antigravity']))
        self.assertTrue((Path(status['folder']) / '02-antigravity-result.md').is_file())
        # Even older: no agents at all (Claude Code and Codex).
        self.assertEqual(cc.sides_of({'status': 'done'}), [{'agent': 'claude', 'fallbacks': []},
                                                           {'agent': 'codex', 'fallbacks': []}])


class FinalCheckTests(CrossCheckTestCase):
    """#315: the form of final-result.md is checked before the person approves the plan."""
    TASK = ('### T1 (X-01, A-02): the import is unused\n\n'
            '- Checked scenarios: a start of the app.\n'
            '- Evidence: `app.py:1` prints and imports nothing.\n'
            '- Defect: none of the imports is used.\n'
            '- Proposed change: drop the line.\n'
            '- Acceptance criteria: a test that fails at the checked commit.\n'
            '- Found by: both agents; confirmed by reading the cited line.\n')

    def run_folder(self, tasks, with_changes=False, name='2026-12-27-1000-final'):
        folder = cc.reports_dir(self.repo, self.config) / name
        folder.mkdir(parents=True)
        cc.write_status(folder, {'run': name, 'status': 'done', 'repo': str(self.repo), 'sha': self.sha,
                                 'with_changes': with_changes, 'created': '2026-12-27T10:00:00'})
        if tasks is not None:
            (folder / 'final-result.md').write_text('# Final result\n\n- Checked commit: `' + self.sha + '`\n\n## Tasks\n\n'
                                                    + tasks + '\n## Decisions and questions\n\nNone.\n')
        return folder

    def test_a_file_in_the_form_of_the_template_passes(self):
        problems, summary = cc.final_problems(self.run_folder(self.TASK))
        self.assertEqual(problems, [])
        self.assertEqual(summary, f'final-result: form ok (1 task, 1 cited place read at {self.sha[:12]})')
        # Bold labels are the same labels, and a section without tasks is a result too.
        bold = re.sub(r'- ([A-Z][a-z ]+):', r'- **\1:**', self.TASK)
        self.assertIn('**Found by:**', bold)
        self.assertEqual(cc.final_problems(self.run_folder(bold, name='2026-12-27-1001-bold'))[0], [])
        # Labels as real files wrote them: words between the label and its colon, or no colon.
        loose = (self.TASK.replace('- Acceptance criteria:', '- Acceptance (fix):')
                 .replace('- Found by: both agents;', '- Found by both agents;'))
        self.assertEqual(cc.final_problems(self.run_folder(loose, name='2026-12-27-1005-loose'))[0], [])
        problems, summary = cc.final_problems(self.run_folder('None.\n', name='2026-12-27-1002-none'))
        self.assertEqual((problems, summary), ([], f'final-result: form ok (0 tasks, 0 cited places read at {self.sha[:12]})'))

    def test_a_task_without_a_part_or_with_a_wrong_citation_is_named(self):
        def without(label):
            return ''.join(line for line in self.TASK.splitlines(True) if not line.startswith(f'- {label}'))
        tasks = (without('Acceptance') + '\n'
                 + without('Found by').replace('T1', 'T2') + '\n'
                 + without('Evidence').replace('T1', 'T3') + '\n'
                 + self.TASK.replace('T1', 'T4').replace('`app.py:1`', 'the first line of the app') + '\n'
                 + self.TASK.replace('T1', 'T5').replace('app.py:1', 'lib/none.py:3') + '\n'
                 + self.TASK.replace('T1', 'T6').replace('app.py:1', 'app.py:1-7') + '\n'
                 + self.TASK.replace('T1', 'T7').replace('Acceptance criteria: a test that fails at the checked commit.',
                                                         'Acceptance criteria:'))
        problems, summary = cc.final_problems(self.run_folder(tasks))
        short = self.sha[:12]
        self.assertEqual(problems, [
            'T1 (X-01, A-02): no `Acceptance criteria:` item',
            'T2 (X-01, A-02): no `Found by:` item (who found it and how this session confirmed it)',
            'T3 (X-01, A-02): no `Evidence:` item',
            'T4 (X-01, A-02): its `Evidence:` item cites no path:line',
            f'T5 (X-01, A-02): lib/none.py:3 names no file at {short}; write the path from the repository root',
            f'T6 (X-01, A-02): app.py:1-7 is past the end of the file at {short} (1 line)',
            'T7 (X-01, A-02): no `Acceptance criteria:` item'])
        self.assertEqual(summary, 'final-result: 7 problems; correct final-result.md and run final-check again')

    def test_a_citation_is_read_at_the_checked_commit_not_in_the_working_tree(self):
        folder = self.run_folder(self.TASK.replace('app.py:1', 'app.py:3'))
        (self.repo / 'app.py').write_text('print(1)\nprint(2)\nprint(3)\n')
        git(self.repo, 'commit', '-q', '-am', 'later')
        self.assertEqual(cc.final_problems(folder)[0],
                         [f'T1 (X-01, A-02): app.py:3 is past the end of the file at {self.sha[:12]} (1 line)'])

    def test_a_run_with_uncommitted_changes_checks_the_form_only(self):
        folder = self.run_folder(self.TASK.replace('app.py:1', 'app.py:3'), with_changes=True)
        problems, summary = cc.final_problems(folder)
        self.assertEqual(problems, [])
        self.assertEqual(summary, 'final-result: form ok (1 task; cited places not read: the run applied uncommitted '
                                  'changes, so its lines are not those of the commit)')

    def test_the_command_runs_the_check_and_the_template_names_the_labels_it_reads(self):
        command = (cc.ROOT / 'config/commands/ap-cross-check.md').read_text()
        template = (cc.ROOT / 'templates/cross-check/final.md').read_text()
        self.assertIn('scripts/cross_check.py final-check RUN', command)
        self.assertLess(command.index('final-check RUN'), command.index('Then ask for approval of that plan'))
        for text in ('`## Tasks`', *(f'`{label}`' for _, label, _ in ccf.PARTS)):
            self.assertIn(text, template)

    def test_a_missing_file_or_tasks_section_is_a_problem_and_the_command_exits_1(self):
        self.assertEqual(cc.final_problems(self.run_folder(None))[0], ['no final-result.md in the run folder'])
        folder = self.run_folder(self.TASK, name='2026-12-27-1003-headless')
        (folder / 'final-result.md').write_text('# Final result\n\n' + self.TASK)
        self.assertEqual(cc.final_problems(folder)[0], ['no `## Tasks` section'])
        good = self.run_folder(self.TASK, name='2026-12-27-1004-good')
        for run, code, last in ((folder.name, 1, 'final-result: 1 problem; correct final-result.md and run final-check again'),
                                (good.name, 0, f'final-result: form ok (1 task, 1 cited place read at {self.sha[:12]})'),
                                (None, 0, f'final-result: form ok (1 task, 1 cited place read at {self.sha[:12]})')):
            out = io.StringIO()
            with patch.object(cc, 'ROOT', self.repo), patch.object(cc, 'load_config', lambda *a, **k: self.config), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(cc.main(['final-check'] + ([run] if run else [])), code)
            self.assertEqual(out.getvalue().splitlines()[-1], last)
            self.assertEqual('final-result: no `## Tasks` section' in out.getvalue().splitlines(), code == 1)

    def check(self, run):
        """`final-check RUN` as the command line runs it: exit code, stdout lines, stderr."""
        out, err = io.StringIO(), io.StringIO()
        with patch.object(cc, 'ROOT', self.repo), patch.object(cc, 'load_config', lambda *a, **k: self.config), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cc.main(['final-check', run])
        return code, out.getvalue().splitlines(), err.getvalue()

    def test_an_unreadable_status_or_file_is_a_message_not_a_traceback(self):
        for number, written in enumerate(('{not json', '{}', '[]', json.dumps({'repo': str(self.repo)}),
                                          json.dumps({'repo': str(self.repo), 'sha': 7}))):
            folder = self.run_folder(self.TASK, name=f'2026-12-27-110{number}-status')
            (folder / 'status.json').write_text(written)
            code, out, err = self.check(folder.name)
            self.assertEqual((code, out), (1, []), written)
            self.assertRegex(err, rf'^cross-check: {folder.name}: status\.json (cannot be read|names no repo and sha)', written)
        folder = self.run_folder(self.TASK, name='2026-12-27-1109-bytes')
        (folder / 'final-result.md').write_bytes(b'## Tasks\n\n\xff\xfe\n')
        self.assertEqual(self.check(folder.name), (1, [
            'final-result: final-result.md is not UTF-8 text',
            'final-result: 1 problem; correct final-result.md and run final-check again'], ''))

    def test_a_code_fence_supplies_no_label_and_hides_no_task(self):
        missing = ['no `Evidence:` item', 'no `Acceptance criteria:` item',
                   'no `Found by:` item (who found it and how this session confirmed it)']
        items = ''.join(self.TASK.splitlines(True)[2:])
        # An example of the form inside a fence is text: the task has no item of its own.
        for number, (start, end) in enumerate((('```', '```'), ('~~~md', '~~~'), ('````', '````'))):
            example = f'### T1: an example only\n\n{start}\n{items}{end}\n'
            problems = cc.final_problems(self.run_folder(example, name=f'2026-12-27-120{number}-fence'))[0]
            self.assertEqual(problems, [f'T1: {problem}' for problem in missing], start)
        # A longer fence holds a shorter one and a heading as text; the task after it is still read.
        nested = (self.TASK + '\n````md\n```\n### T9: not a task\n```\n````\n\n~~~\n```\n~~~\n\n'
                  + '### T2: after the fences\n\n' + items.replace('- Found by: both agents;', '- Checked by: both agents;'))
        problems, summary = cc.final_problems(self.run_folder(nested, name='2026-12-27-1205-nested'))
        self.assertEqual(problems, ['T2: no `Found by:` item (who found it and how this session confirmed it)'])
        # A fence under a label is that item's text, blank lines and all.
        quoted = self.TASK.replace('- Evidence: `app.py:1` prints and imports nothing.\n',
                                   '- Evidence:\n  ```\n\n  app.py:1: print(1)\n  ```\n')
        self.assertIn('- Evidence:\n  ```', quoted)
        self.assertEqual(cc.final_problems(self.run_folder(quoted, name='2026-12-27-1206-quoted')),
                         ([], f'final-result: form ok (1 task, 1 cited place read at {self.sha[:12]})'))

    def test_a_nested_line_is_the_text_of_its_item_not_another_label(self):
        # An empty item is not filled by the sibling a writer indented under it.
        empty = self.TASK.replace('- Proposed change: drop the line.\n- Acceptance criteria: a test that fails at the checked commit.\n',
                                  '- Acceptance criteria:\n  - Proposed change: drop the line.\n')
        self.assertIn('- Acceptance criteria:\n  - Proposed', empty)
        nested = self.TASK.replace('- Found by:', '  - Found by:')
        self.assertIn('checked commit.\n  - Found by:', nested)
        for number, (tasks, expected) in enumerate((
                (empty, ['T1 (X-01, A-02): no `Acceptance criteria:` item']),
                (nested, ['T1 (X-01, A-02): no `Found by:` item (who found it and how this session confirmed it)']),
                # A nested list is the item's text, and items indented alike are still the items.
                (self.TASK.replace('- Acceptance criteria: a test that fails at the checked commit.\n',
                                   '- Acceptance criteria:\n  - Unit: a test fails before the change\n'), []),
                (self.TASK.replace('- Acceptance criteria: a test that fails at the checked commit.\n',
                                   '- Acceptance criteria:\n\t- Acceptance tests pass\n'), []),
                (re.sub(r'(?m)^- ', '  - ', self.TASK), []))):
            problems = cc.final_problems(self.run_folder(tasks, name=f'2026-12-27-130{number}-nested'))[0]
            self.assertEqual(problems, expected, tasks)

    def test_a_citation_in_the_heading_of_a_task_is_read(self):
        tasks = self.TASK.replace('the import is unused', 'the import of lib/none.py:9 is unused')
        self.assertEqual(cc.final_problems(self.run_folder(tasks))[0], [
            f'T1 (X-01, A-02): lib/none.py:9 names no file at {self.sha[:12]}; write the path from the repository root'])

    def test_a_citation_in_backticks_is_one_path(self):
        (self.repo / 'src').mkdir()
        (self.repo / 'src/my file.py').write_text('one\ntwo\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'a path with a space')
        self.sha = git(self.repo, 'rev-parse', 'HEAD')
        short = self.sha[:12]
        for number, (cited, expected) in enumerate((
                ('`src/my file.py:2`', []),
                ('`./src/my file.py:1-2`', []),
                # The file after the space exists at the root; the cited one does not.
                ('`gone/my app.py:1`', [f'T1 (X-01, A-02): gone/my app.py:1 names no file at {short}; '
                                        'write the path from the repository root']),
                ('`src/my file.py:3`', [f'T1 (X-01, A-02): src/my file.py:3 is past the end of the file at {short} (2 lines)']),
                # A span that holds more than one citation is read as before.
                ('`rg -n "print" app.py:1`', []),
                ('`app.py:1, app.py:1-1`', []),
                ('`/etc/app.py:1` and `~/app.py:1`, but app.py:1', []))):
            tasks = self.TASK.replace('`app.py:1`', cited)
            self.assertIn(cited, tasks)
            self.assertEqual(cc.final_problems(self.run_folder(tasks, name=f'2026-12-27-140{number}-span'))[0], expected, cited)

    def test_files_without_an_extension_and_paths_with_signs_are_citations(self):
        for name in ('Dockerfile', '.gitignore', 'src/routes/$id.tsx', 'app/(auth)/page.tsx', 'app/[slug]/page.tsx',
                     'lib/@scope/a+b.ts'):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('one\ntwo\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'paths')
        self.sha = git(self.repo, 'rev-parse', 'HEAD')
        short, number = self.sha[:12], 0
        for name in ('Dockerfile', '.gitignore', 'src/routes/$id.tsx', 'app/(auth)/page.tsx', 'app/[slug]/page.tsx',
                     'lib/@scope/a+b.ts'):
            for form in ('`{}`', '{}', '({})'):
                for line, expected in ((2, []), (3, [f'T1 (X-01, A-02): {name}:3 is past the end of the file at {short} (2 lines)'])):
                    number += 1
                    cited = form.format(f'{name}:{line}')
                    tasks = self.TASK.replace('`app.py:1`', cited)
                    self.assertEqual(cc.final_problems(self.run_folder(tasks, name=f'2026-12-27-{number}-path'))[0], expected, cited)
        for cited, expected in (
                # A name without an extension is a citation only when the commit has the file: this is a host, a time, an ID.
                ('`app.py:1` on localhost:8080 at 10:30, `127.0.0.1:8080`, X-01:3', []),
                ('`localhost:8080`', ['T1 (X-01, A-02): its `Evidence:` item cites no path:line']),
                # The sign a client puts before a path it mentions is not part of it.
                ('@app.py:1', []),
                ('user@example.com:22 and `app.py:1`', None)):
            number += 1
            tasks = self.TASK.replace('`app.py:1`', cited)
            problems = cc.final_problems(self.run_folder(tasks, name=f'2026-12-27-{number}-other'))[0]
            if expected is not None:
                self.assertEqual(problems, expected, cited)
        folder = self.run_folder(self.TASK.replace('`app.py:1`', '`Dockerfile:9`'), with_changes=True, name='2026-12-27-999-changes')
        self.assertEqual(cc.final_problems(folder)[0], [])

    def test_tasks_that_are_no_headings_are_a_problem(self):
        (self.repo / 'Dockerfile').write_text('one\ntwo\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'docker')
        self.sha = git(self.repo, 'rev-parse', 'HEAD')
        listed = self.TASK.replace('### T1', '- **T1**')
        for number, tasks in enumerate((listed, self.TASK.replace('### ', '#### '), '1. T1: drop the import\n',
                                        'T1: drop the import, see `app.py:1`\n', '**T1** drop the import\n',
                                        'T1: drop the import\n', 'X-01, A-02: drop the import\n', 'T1.1: drop the import\n',
                                        'Drop the line of Dockerfile:2\n', '', '\n\n')):
            problems = cc.final_problems(self.run_folder(tasks, name=f'2026-12-27-170{number}-list'))[0]
            self.assertEqual(problems, ['the `## Tasks` section has no `### ` heading: start each task with one, or write '
                                        '`None.` when there is none'], tasks)

    def test_a_sentence_that_there_is_no_task_is_no_problem(self):
        for number, tasks in enumerate(('None.\n', 'No tasks: both agents agree.\n', 'Няма.\n')):
            self.assertEqual(cc.final_problems(self.run_folder(tasks, name=f'2026-12-27-180{number}-none'))[0], [], tasks)

    def test_line_zero_and_a_reversed_range_are_named_as_such(self):
        for number, (cited, expected) in enumerate((('app.py:0', 'app.py:0 is no line: lines count from 1'),
                                                    ('app.py:0-1', 'app.py:0-1 is no line: lines count from 1'),
                                                    ('app.py:9-1', 'app.py:9-1 is a reversed range'))):
            tasks = self.TASK.replace('`app.py:1`', f'`{cited}`')
            self.assertEqual(cc.final_problems(self.run_folder(tasks, name=f'2026-12-27-190{number}-line'))[0],
                             [f'T1 (X-01, A-02): {expected}'])

    def test_a_line_number_too_long_for_int_is_past_the_end(self):
        short = self.sha[:12]
        tasks = self.TASK.replace('`app.py:1`', '`app.py:1`, app.py:' + '1' * 4301 + ' and app.py:1-' + '9' * 4301)
        self.assertEqual(cc.final_problems(self.run_folder(tasks))[0], [
            f'T1 (X-01, A-02): app.py:111111111... is past the end of the file at {short} (1 line)',
            f'T1 (X-01, A-02): app.py:1-999999999... is past the end of the file at {short} (1 line)'])
        # A long number is read whole: its first digits are not another line, nor the citation of another file.
        for number, (cited, expected) in enumerate((
                ('app.py:1-0000000010', f'app.py:1-000000001... is past the end of the file at {short} (1 line)'),
                ('app.py:0000000010-0000000011', f'app.py:000000001...-000000001... is past the end of the file at {short} (1 line)'),
                ('`gone/my app.py:0000000010`', f'gone/my app.py:000000001... names no file at {short}; '
                                                'write the path from the repository root'),
                # Only the line numbers are cut in a message, not the digits of a path.
                ('lib/20261227103000_none.py:3', f'lib/20261227103000_none.py:3 names no file at {short}; '
                                                 'write the path from the repository root'),
                ('`app.py:0000000001-' + '0' * 4300 + '1`', None))):
            tasks = self.TASK.replace('`app.py:1`', cited)
            problems = cc.final_problems(self.run_folder(tasks, name=f'2026-12-27-160{number}-digits'))[0]
            self.assertEqual(problems, [f'T1 (X-01, A-02): {expected}'] if expected else [], cited[:60])

    def test_a_label_followed_by_white_space_only_is_empty(self):
        for number, rest in enumerate(('\t', ' \t ', '\xa0', '\r')):
            tasks = re.sub(r'- ([A-Z][a-z ]+):', r'- **\1:**', self.TASK).replace(
                '**Acceptance criteria:** a test that fails at the checked commit.', '**Acceptance criteria:**' + rest)
            self.assertIn('**Acceptance criteria:**' + rest + '\n', tasks)
            folder = self.run_folder(tasks, name=f'2026-12-27-150{number}-blank')
            (folder / 'final-result.md').write_bytes((folder / 'final-result.md').read_bytes().replace(b'\n', b'\r\n'))
            self.assertEqual(cc.final_problems(folder)[0], ['T1 (X-01, A-02): no `Acceptance criteria:` item'], repr(rest))

    def test_the_template_says_when_the_cited_places_are_not_read(self):
        template = (cc.ROOT / 'templates/cross-check/final.md').read_text()
        self.assertIn('`--with-changes`', template[template.index('`Evidence:`'):template.index('3. **Decisions')])


class BootstrapTests(CrossCheckTestCase):
    def test_files_are_in_the_pack(self):
        paths = bootstrap.pack_paths(bootstrap.ROOT)
        for rel in ('scripts/cross_check.py', 'templates/cross-check/round-0.md',
                    'templates/cross-check.json', 'config/cross-check.json', 'config/commands/ap-cross-check.md',
                    'scripts/agent_runners.py'):
            self.assertIn(rel, paths)
        self.assertIn('config/cross-check.json', bootstrap.PROJECT_OWNED)
        # cross_check.py is split into modules: each ships to projects and is installed by `uvx … agent-pack`.
        import tomllib
        installed = tomllib.loads((cc.ROOT / 'pyproject.toml').read_text())['tool']['setuptools']['py-modules']
        modules = sorted(path.stem for path in (cc.ROOT / 'scripts').glob('cross_check_*.py'))
        self.assertEqual(modules, [f'cross_check_{m}' for m in ('common', 'config', 'final', 'launch', 'prompts',
                                                                 'runner', 'status', 'worktree')])
        for module in modules:
            self.assertIn(f'scripts/{module}.py', paths)
            self.assertIn(module, installed)

    def test_the_final_step_checks_every_task_in_the_sources(self):
        """Two agents can agree on a wrong point; the session's final step is the independent check of every task,
        not only of the points they still dispute (user decision 2026-12-08)."""
        command = (cc.ROOT / 'config/commands/ap-cross-check.md').read_text()
        template = (cc.ROOT / 'templates/cross-check/final.md').read_text()
        for text in (command, template):
            self.assertIn('every point that becomes a task', text)
        self.assertNotIn('Where they still disagree on a point that matters, check it in the sources yourself', command)

    def test_gitignore_gap(self):
        (self.repo / 'scripts').mkdir()
        (self.repo / 'scripts/cross_check.py').write_text('')
        gaps = bootstrap.integration_gaps(cc.ROOT, self.repo)
        self.assertFalse(any('cross-check' in g for g in gaps), gaps)
        (self.repo / '.gitignore').write_text('')
        gaps = bootstrap.integration_gaps(cc.ROOT, self.repo)
        self.assertTrue(any('reports/cross-check/*/*' in g for g in gaps), gaps)


class FleetMirrorTests(unittest.TestCase):
    def test_write_status_copies_the_run_for_the_fleet_panel(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'myapp' / 'reports' / 'cross-check' / '2026-11-30-1200-review'
            folder.mkdir(parents=True)
            (folder / 'task.md').write_text('\nReview the CSV export\nmore\n')
            with patch.dict(os.environ, {'FLEET_HOME': str(Path(tmp) / 'fleet')}):
                cc.write_status(folder, {'run': folder.name, 'repo': str(Path(tmp) / 'myapp'), 'status': 'running',
                                         'agents': ['claude', 'antigravity'], 'current_round': 1, 'rounds': 2,
                                         'pid': 4242, 'pid_started': 777})
            row = json.loads((Path(tmp) / 'fleet' / 'runs' / f'myapp-{folder.name}.json').read_text())
            self.assertEqual((row['project'], row['status'], row['task']), ('myapp', 'running', 'Review the CSV export'))
            # The panel can tell a live run from one whose pid another process got.
            self.assertEqual((row['pid'], row['pid_started']), (4242, 777))
            self.assertEqual(row['agents'], ['claude', 'antigravity'])

    def test_the_mirror_creates_a_missing_fleet_folder_private_and_keeps_an_existing_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / 'nested' / 'fleet'
            old = os.umask(0o022)
            try:
                with patch.dict(os.environ, {'FLEET_HOME': str(home)}):
                    cc.write_status(Path(tmp), {'run': 'r', 'status': 'done'})
            finally:
                os.umask(old)
            for path in (Path(tmp) / 'nested', home, home / 'runs'):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700, path)
            existing = Path(tmp) / 'shared'
            existing.mkdir()
            existing.chmod(0o755)
            with patch.dict(os.environ, {'FLEET_HOME': str(existing)}):
                cc.write_status(Path(tmp), {'run': 'r', 'status': 'done'})
            self.assertEqual(stat.S_IMODE(existing.stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE((existing / 'runs').stat().st_mode), 0o700)

    def test_a_mirror_failure_does_not_stop_the_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocked = Path(tmp) / 'file'
            blocked.write_text('')
            with patch.dict(os.environ, {'FLEET_HOME': str(blocked)}):
                cc.write_status(Path(tmp), {'run': 'r', 'status': 'done'})
            self.assertTrue((Path(tmp) / 'status.json').is_file())

    def test_record_review_usage_appends_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            cc.record_review_usage(
                repo, 'codex', 'gpt-6.2-sol', 'abc1234', 'queue.task-review',
                {'input_tokens': 1200, 'cache_read_tokens': 400, 'output_tokens': 80, 'steps': 4, 'cost_usd': None},
                requests=5,
            )
            log = cc.review_usage_path(repo)
            self.assertTrue(log.is_file())
            rows = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['client'], 'codex')
            self.assertEqual(rows[0]['model'], 'gpt-6.2-sol')
            self.assertEqual(rows[0]['requests'], 5)
            self.assertEqual(rows[0]['input'], 1200)
            self.assertEqual(rows[0]['cached'], 400)
            self.assertEqual(rows[0]['output'], 80)
            self.assertTrue(rows[0]['ephemeral'])


if __name__ == '__main__':
    unittest.main()
