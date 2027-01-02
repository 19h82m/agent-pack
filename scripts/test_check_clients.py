"""Native-discovery results must not confuse fixture output with global config."""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import check_clients as cc
from sync_agents import sync_pack


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'project'
        cc.fixture(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def skill(self, key='path'):
        return {'name': cc.SKILL, key: str(self.root / '.agents/skills' / cc.SKILL / 'SKILL.md'), 'enabled': True}

    def test_fixture_is_synchronized_and_contains_behavior_markers(self):
        self.assertEqual(sync_pack(self.root, check=True), [])
        self.assertIn('PACK_ALWAYS_8421', (self.root / 'AGENTS.md').read_text())
        self.assertNotIn('PACK_SCOPED_8421', (self.root / 'AGENTS.md').read_text())
        self.assertIn('src/smoke.py', (self.root / 'AGENTS.md').read_text())
        self.assertTrue((self.root / '.codex/agents' / (cc.AGENT + '.toml')).is_file())
        self.assertIn('permissionMode: plan', (self.root / '.claude/agents' / (cc.READONLY_AGENT + '.md')).read_text())
        self.assertIn('disable-model-invocation: true',
                      (self.root / '.agents/skills' / cc.COMMAND / 'SKILL.md').read_text())

    def test_skill_name_alone_is_not_proof_of_project_discovery(self):
        self.assertTrue(cc.discovered([self.skill()], self.root, 'path'))
        for skill in [dict(self.skill(), path='/global/SKILL.md'), dict(self.skill(), enabled=False), {}, 'unexpected']:
            self.assertFalse(cc.discovered([skill], self.root, 'path'))
        self.assertFalse(cc.discovered({}, self.root, 'path'))

    def test_codex_success_requires_correct_cwd_and_no_discovery_errors(self):
        group = {'cwd': str(self.root), 'skills': [self.skill()], 'errors': []}
        with patch.object(cc.shutil, 'which', return_value='/codex'), patch.object(cc, 'codex_skills', return_value=[group]):
            self.assertEqual(cc.probe('codex', self.root, 1)['status'], 'pass')
            group['errors'] = ['Invalid skill']
            self.assertEqual(cc.probe('codex', self.root, 1)['status'], 'fail')
            group['errors'] = []
            group['cwd'] = '/another/project'
            self.assertEqual(cc.probe('codex', self.root, 1)['status'], 'fail')

    def test_discovery_does_not_claim_subagent_execution(self):
        group = {'cwd': str(self.root), 'skills': [self.skill()], 'errors': []}
        for version in ('codex-cli 1.2.3', None):
            with self.subTest(version=version), patch.object(cc.shutil, 'which', return_value='/codex'), patch.object(cc, 'client_version', return_value=version), patch.object(cc, 'codex_skills', return_value=[group]):
                result = cc.probe('codex', self.root, 1)
            self.assertEqual(result['status'], 'pass')
            self.assertEqual(result['version'], version)
            self.assertEqual(result['checks'], {'skill_discovery': 'pass', 'command_discovery': 'manual',
                                                'subagent_discovery': 'manual', 'subagent_execution': 'manual'})

    def test_version_probe_is_read_only_and_failure_does_not_mask_discovery(self):
        completed = subprocess.CompletedProcess([], 0, 'client 1.2.3\nrevision\n')
        with patch.object(cc.subprocess, 'run', return_value=completed) as run:
            self.assertEqual(cc.client_version('/client', self.root, 1), 'client 1.2.3')
            self.assertEqual(run.call_args.args[0], ['/client', '--version'])
        with patch.object(cc.subprocess, 'run', side_effect=subprocess.TimeoutExpired('/client', 1)):
            self.assertIsNone(cc.client_version('/client', self.root, 1))

    def test_timeout_and_missing_clients_are_incomplete(self):
        with patch.object(cc.shutil, 'which', return_value=None):
            self.assertEqual(cc.probe('codex', self.root, 1)['status'], 'unavailable')
        with patch.object(cc.shutil, 'which', return_value='/codex'), patch.object(cc, 'codex_skills', side_effect=TimeoutError('timeout')):
            self.assertEqual(cc.probe('codex', self.root, 1)['status'], 'blocked')

    def test_claude_is_never_marked_pass_by_installation(self):
        with patch.object(cc.shutil, 'which', return_value='/client'):
            self.assertEqual(cc.probe('claude', self.root, 1)['status'], 'manual')

    def test_opencode_reads_the_project_config_from_a_private_server(self):
        def probe(answer, version='opencode v2.3.2'):
            with patch.object(cc.shutil, 'which', return_value='/opencode'), \
                    patch.object(cc, 'client_version', return_value=version), \
                    patch.object(cc, 'command', return_value=answer if isinstance(answer, str) else json.dumps(answer)) as run:
                return cc.probe('opencode', self.root, 1), run
        own = {'type': 'document', 'path': str(self.root / 'opencode.json'), 'info': {'commands': {cc.COMMAND: {}}}}
        found = [{'type': 'document', 'path': '/user/opencode.json', 'info': {}}, own]
        result, run = probe(found)
        self.assertEqual(run.call_args.args[0], ['/opencode', 'debug', 'config', '--standalone'])
        self.assertTrue(run.call_args.args[3]['XDG_CONFIG_HOME'].startswith(str(self.root.parent)))
        self.assertEqual(result['status'], 'pass')
        self.assertEqual(result['checks'], {'skill_discovery': 'manual', 'command_discovery': 'pass',
                                            'subagent_discovery': 'manual', 'subagent_execution': 'manual'})
        # The command of another document, or no command, is not the fixture's.
        for answer in ([], [{**own, 'path': '/elsewhere/opencode.json'}], [{**own, 'info': {}}], [{**own, 'info': None}],
                       [{**own, 'path': None}, 'x', None]):
            result = probe(answer)[0]
            self.assertEqual((result['status'], result['checks']['command_discovery']), ('fail', 'fail'), answer)
            self.assertIn('command missing', result['detail'])
        for answer in ('not json', '', '{}', 'null'):
            result = probe(answer)[0]
            self.assertEqual((result['status'], result['checks']['command_discovery']), ('fail', 'fail'), answer)
            self.assertIn('Unexpected discovery response', result['detail'])
        for old in ('1.19.4', 'opencode v2.3.1'):
            result, run = probe(found, old)
            self.assertEqual(result['status'], 'fail')
            self.assertIn('OpenCode 2.3.2 or newer', result['detail'])
            run.assert_not_called()
        self.assertEqual(probe(found, 'opencode v2.10.0')[0]['status'], 'pass')

    def test_antigravity_lists_skills_without_a_model_turn(self):
        command = {'name': cc.COMMAND, 'path': str(self.root / '.agents/skills' / cc.COMMAND / 'SKILL.md'), 'model_invocable': False}
        def probe(skills, version='1.5.17'):
            with patch.object(cc.shutil, 'which', return_value='/agy') as which, \
                    patch.object(cc, 'client_version', return_value=version), \
                    patch.object(cc, 'command', return_value=json.dumps({'command': {'data': {'skills': skills}}})) as run:
                result = cc.probe('antigravity', self.root, 1)
            which.assert_called_with('agy')
            return result, run
        result, run = probe([self.skill(), command])
        self.assertEqual(run.call_args.args[0], ['/agy', '-p', '/skills', '--output-format', 'json'])
        self.assertEqual((result['status'], result['checks']), ('pass', {
            'skill_discovery': 'pass', 'command_discovery': 'manual', 'subagent_discovery': 'manual',
            'subagent_execution': 'manual'}))
        self.assertEqual(probe([self.skill(), 'x', command])[0]['status'], 'pass')
        for skills in ([self.skill()], [command], [self.skill(), dict(command, path='/global/SKILL.md')], [self.skill(), dict(command, model_invocable=True)],
                       [dict(self.skill(), path='/global/SKILL.md'), command]):
            self.assertEqual(probe(skills)[0]['status'], 'fail')
        for old in ('1.5.16', None):
            result, run = probe([self.skill(), command], old)
            self.assertEqual(result['status'], 'fail')
            run.assert_not_called()

    def test_antigravity_readiness_has_no_login_status(self):
        completed = subprocess.CompletedProcess([], 0, '1.5.17\n')
        with patch.object(cc.shutil, 'which', return_value='/agy'), patch.object(cc.subprocess, 'run', return_value=completed) as run:
            self.assertEqual(cc.readiness('antigravity', self.root), {'installed': True, 'version': '1.5.17', 'logged_in': None})
            self.assertEqual([call.args[0] for call in run.call_args_list], [['/agy', '--version']])
        with patch.object(cc.shutil, 'which', return_value=None):
            self.assertFalse(cc.readiness('antigravity', self.root)['installed'])

    def test_release_parsing(self):
        self.assertEqual([cc.release(v) for v in ('opencode v2.3.2', '1.19.4', None, 'unknown')],
                         [(2, 3, 2), (1, 19, 4), None, None])

    def test_invalid_native_output_is_failure(self):
        with patch.object(cc.shutil, 'which', return_value='/opencode'), patch.object(cc, 'command', return_value='not JSON'):
            self.assertEqual(cc.probe('opencode', self.root, 1)['status'], 'fail')

    def test_rpc_handshake_only_lists_skills_without_starting_a_turn(self):
        server = self.root / 'fake-codex'
        server.write_text('#!' + sys.executable + '\n' + '''import json, sys
for line in sys.stdin:
    request = json.loads(line)
    method = request['method']
    if method == 'initialize':
        print(json.dumps({'id': 1, 'result': {}}), flush=True)
    elif method == 'initialized':
        continue
    elif method == 'skills/list':
        print(json.dumps({'id': 2, 'result': {'data': [{'cwd': request['params']['cwds'][0], 'skills': [], 'errors': []}]}}), flush=True)
    else:
        raise RuntimeError('Unexpected model or write request')
''')
        server.chmod(0o700)
        data = cc.codex_skills(str(server), self.root, 3)
        self.assertEqual(data, [{'cwd': str(self.root), 'skills': [], 'errors': []}])

    def test_cli_exit_codes_and_fixture_cleanup(self):
        for status, expected in [('pass', 0), ('manual', 2), ('blocked', 2), ('unavailable', 2), ('fail', 1)]:
            output = io.StringIO()
            with patch.object(cc, 'probe', return_value={'client': 'codex', 'status': status, 'detail': 'test'}), contextlib.redirect_stdout(output):
                self.assertEqual(cc.main(['--client', 'codex', '--json']), expected)
            self.assertIsNone(json.loads(output.getvalue())['fixture'])

    def test_text_report_shows_version_and_manual_execution_separately(self):
        result = {'client': 'codex', 'version': 'codex-cli 1.2.3', 'status': 'pass', 'detail': 'Discovery passed',
                  'checks': {'skill_discovery': 'pass', 'subagent_discovery': 'manual', 'subagent_execution': 'manual'}}
        output = io.StringIO()
        with patch.object(cc, 'probe', return_value=result), contextlib.redirect_stdout(output):
            self.assertEqual(cc.main(['--client', 'codex']), 0)
        self.assertIn('codex-cli 1.2.3', output.getvalue())
        self.assertIn('skill_discovery=pass', output.getvalue())
        self.assertIn('subagent_execution=manual', output.getvalue())


if __name__ == '__main__':
    unittest.main()
