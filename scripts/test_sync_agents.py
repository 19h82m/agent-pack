"""Adapter behavior and conflict preservation in isolated repositories."""
import contextlib
import io
import json
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

import session_guard as sg
import sync_agents as sa


class PackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for rel in [".agents/rules", ".agents/skills", "config/commands"]:
            (self.root / rel).mkdir(parents=True)
        (self.root / "AGENTS.md").write_text("# Project\n\nKeep this hand-written instruction.\n")
        self.rule = self.root / ".agents/rules/demo.md"
        self.rule.write_text('---\nalwaysApply: true\n---\nDo useful work.\n')
        self.config = self.root / "config/agent-pack.json"
        self.config.write_text('{"mcpServers": {}, "agents": {}}')

    def tearDown(self):
        self.tmp.cleanup()

    def configure(self, value):
        self.config.write_text(json.dumps(value))

    def test_idempotence_and_native_config_parsing(self):
        self.assertTrue(sa.sync_pack(self.root))
        self.assertEqual(sa.sync_pack(self.root, check=True), [])
        self.assertEqual(sa.sync_pack(self.root), [])
        self.assertEqual(tomllib.loads((self.root / '.codex/config.toml').read_text()), {})
        self.assertIn('Keep this hand-written instruction.', (self.root / 'AGENTS.md').read_text())
        self.assertIn('Do useful work.', (self.root / 'AGENTS.md').read_text())
        self.assertEqual(str((self.root / '.claude/skills').readlink()), '../.agents/skills')
        self.assertEqual(str((self.root / '.claude/rules/demo.md').readlink()), '../../.agents/rules/demo.md')

    def test_check_does_not_write(self):
        before = sorted(str(p.relative_to(self.root)) for p in self.root.rglob('*'))
        self.assertTrue(sa.sync_pack(self.root, check=True))
        self.assertEqual(before, sorted(str(p.relative_to(self.root)) for p in self.root.rglob('*')))

    def test_check_names_the_command_that_fixes_drift(self):
        with patch.object(sa, 'ROOT', self.root), patch('sys.argv', ['sync_agents.py', '--check']), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(sa.main(), 1)
        self.assertIn('out of sync: ', out.getvalue())
        self.assertEqual(err.getvalue(), 'run python3 scripts/sync_agents.py to update them\n')
        sa.sync_pack(self.root)
        with patch.object(sa, 'ROOT', self.root), patch('sys.argv', ['sync_agents.py', '--check']), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(sa.main(), 0)
        self.assertEqual(err.getvalue(), '')

    def test_mcp_environment_translation_without_reading_secrets(self):
        servers = {'local': {'command': 'example', 'args': ['serve'], 'env': {'TOKEN': {'env': 'TOKEN'}}},
                   'remote': {'url': 'https://example.invalid/mcp', 'headers': {'X-Key': {'env': 'API_KEY'}}}}
        with patch.dict('os.environ', {'TOKEN': 'DO-NOT-EXPORT'}):
            self.configure({'mcpServers': servers})
            sa.sync_pack(self.root)
        claude = json.loads((self.root / '.mcp.json').read_text())
        oc = json.loads((self.root / 'opencode.json').read_text())
        codex = tomllib.loads((self.root / '.codex/config.toml').read_text())
        self.assertEqual(claude['mcpServers']['local']['env']['TOKEN'], '$' + '{TOKEN}')
        self.assertEqual(oc['mcp']['servers']['local']['command'], ['example', 'serve'])
        self.assertEqual(oc['mcp']['servers']['local']['environment']['TOKEN'], '{env:TOKEN}')
        self.assertEqual(codex['mcp_servers']['local']['env_vars'], ['TOKEN'])
        self.assertEqual(codex['mcp_servers']['remote']['env_http_headers'], {'X-Key': 'API_KEY'})
        self.assertNotIn('DO-NOT-EXPORT', (self.root / '.agents/mcp_config.json').read_text())
        self.assertNotIn('DO-NOT-EXPORT', (self.root / '.codex/config.toml').read_text())

    def test_antigravity_mcp_inherits_variables_and_leaves_out_header_references(self):
        servers = {
            'local': {'command': 'example', 'args': ['serve'], 'env': {'TOKEN': {'env': 'TOKEN'}, 'LEVEL': 'info'}},
            'inherit': {'command': 'example', 'env': {'TOKEN': {'env': 'TOKEN'}}},
            'remote': {'url': 'https://example.invalid/mcp', 'headers': {'X-Label': 'literal'}},
            'plain': {'url': 'https://example.invalid/plain'},
            'secret': {'url': 'https://example.invalid/mcp', 'headers': {'X-Label': 'a', 'X-Key': {'env': 'API_KEY'}}}}
        self.configure({'mcpServers': {name: {**server, 'antigravity': True} for name, server in servers.items()}})
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            sa.sync_pack(self.root)
        self.assertEqual(json.loads((self.root / '.agents/mcp_config.json').read_text())['mcpServers'], {
            'local': {'command': 'example', 'args': ['serve'], 'env': {'LEVEL': 'info'}},
            'inherit': {'command': 'example', 'args': []},
            'remote': {'serverUrl': 'https://example.invalid/mcp', 'headers': {'X-Label': 'literal'}},
            'plain': {'serverUrl': 'https://example.invalid/plain'}})
        self.assertIn('warning: MCP server secret is left out', errors.getvalue())
        self.assertEqual(errors.getvalue().count('warning:'), 1)
        self.assertNotIn('antigravity', (self.root / '.mcp.json').read_text() + (self.root / 'opencode.json').read_text()
                         + (self.root / '.codex/config.toml').read_text())
        self.assertIn('secret', json.loads((self.root / '.mcp.json').read_text())['mcpServers'])
        self.assertEqual(sa.sync_pack(self.root, check=True), [])

    def test_antigravity_gets_only_the_mcp_servers_chosen_for_it(self):
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            self.configure({'mcpServers': {
                'absent': {'command': 'example'}, 'no': {'command': 'example', 'antigravity': False},
                'yes': {'command': 'example', 'antigravity': True},
                'secret': {'url': 'https://example.invalid/mcp', 'headers': {'X-Key': {'env': 'API_KEY'}}}}})
            sa.sync_pack(self.root)
        self.assertEqual(set(json.loads((self.root / '.agents/mcp_config.json').read_text())['mcpServers']), {'yes'})
        self.assertEqual(set(json.loads((self.root / '.mcp.json').read_text())['mcpServers']), {'absent', 'no', 'yes', 'secret'})
        self.assertNotIn('warning', errors.getvalue())
        self.configure({'mcpServers': {'bad': {'command': 'example', 'antigravity': 'yes'}}})
        with self.assertRaisesRegex(ValueError, 'antigravity must be true or false'):
            sa.sync_pack(self.root)

    def test_antigravity_subagents_cannot_be_main_agents_and_readonly_ones_cannot_write(self):
        self.configure({'agents': {'reviewer': {'description': 'Review "code"', 'prompt': 'Find bugs.', 'readonly': True},
                                   'runner': {'description': 'Run tests', 'prompt': 'Run them.'}}})
        sa.sync_pack(self.root)
        self.assertEqual((self.root / '.agents/agents/reviewer.md').read_text(),
                         '---\nname: reviewer\ndescription: "Review \\"code\\""\nmainAgent: false\nsubagent: true\n'
                         'inheritMcp: false\ntools: [read_file, run_command, manage_task]\n---\n\nFind bugs.\n')
        runner = (self.root / '.agents/agents/runner.md').read_text()
        self.assertIn('\nmainAgent: false\nsubagent: true\ntools: [read_file, edit_file, write_file, run_command, ', runner)
        self.assertNotIn('inheritMcp', runner)
        native = self.root / '.agents/agents/native.md'
        native.write_text('---\nname: native\n---\n')
        self.configure({})
        sa.sync_pack(self.root)
        self.assertFalse((self.root / '.agents/agents/reviewer.md').exists())
        self.assertTrue(native.exists())

    def test_rejects_unsupported_mcp_before_writing(self):
        self.configure({'mcpServers': {'bad': {'command': 'x', 'env': {'KEY': {'env': 'OTHER'}}}}})
        with self.assertRaises(ValueError):
            sa.sync_pack(self.root)
        self.assertFalse((self.root / '.codex').exists())

    def test_codex_hooks_run_the_context_watch(self):
        sa.sync_pack(self.root)
        hooks = json.loads((self.root / '.codex/hooks.json').read_text())['hooks']
        self.assertEqual(set(hooks), {'PreToolUse', 'PostToolUse', 'UserPromptSubmit'})
        guard = hooks['PreToolUse'][0]
        for tool, expected in (('Bash', True), ('apply_patch', True), ('mcp__x__Bash', False)):
            self.assertEqual(bool(re.search(guard['matcher'], tool)), expected)
        self.assertIn('exec python3 "$r/scripts/session_guard.py" --hook --client codex', guard['hooks'][0]['command'])
        self.assertEqual(hooks['UserPromptSubmit'], hooks['PostToolUse'])
        command = hooks['PostToolUse'][0]['hooks'][0]['command']
        self.assertIn('r="$(git rev-parse --show-toplevel 2>/dev/null)" && ', command)
        self.assertIn('exec python3 "$r/scripts/context_watch.py" --hook --client codex', command)
        self.assertNotIn('CLAUDE_PROJECT_DIR', command)  # else sync would take it for the legacy Claude hook
        self.assertIn('.codex/hooks.json', json.loads((self.root / sa.STATE).read_text()))

    def test_codex_hook_command_outside_a_pack_checkout_prints_empty_output(self):
        # live test 2026-12-14: Codex also ran the hook from ~/.codex/memories, a git repository without the script
        command = sa.CODEX_HOOKS['hooks']['PostToolUse'][0]['hooks'][0]['command']
        other = self.root / 'other repo'  # a space in the path: the command quotes it
        other.mkdir()
        subprocess.run(['git', 'init', '-q', str(other)], check=True)
        for cwd in (other, self.root):  # self.root is no git repository either
            run = subprocess.run(['sh', '-c', command], cwd=cwd, input='{}', capture_output=True, text=True)
            self.assertEqual((run.returncode, run.stdout.strip(), run.stderr), (0, '{}', ''))
        (other / 'scripts').mkdir()  # a checkout with the script: it runs, with the hook's stdin and arguments
        (other / 'scripts/context_watch.py').write_text('import sys; print(sys.stdin.read(), sys.argv[1:])\n')
        run = subprocess.run(['sh', '-c', command], cwd=other / 'scripts', input='{"a": 1}', capture_output=True,
                             text=True)
        self.assertEqual((run.returncode, run.stdout.strip(), run.stderr),
                         (0, "{\"a\": 1} ['--hook', '--client', 'codex']", ''))

    def test_projects_own_codex_hooks_are_not_overwritten(self):
        (self.root / '.codex').mkdir(exist_ok=True)
        (self.root / '.codex/hooks.json').write_text('{"hooks": {}}\n')
        with self.assertRaisesRegex(ValueError, 'Unmanaged file would be overwritten: .codex/hooks.json'):
            sa.sync_pack(self.root)

    def test_antigravity_hooks_run_the_subagent_context_watch(self):
        # agy runs a workspace hook with sh -c in the folder that holds hooks.json (.agents/)
        sa.sync_pack(self.root)
        hooks = json.loads((self.root / '.agents/hooks.json').read_text())
        self.assertEqual(list(hooks), ['agent-pack-context', 'agent-pack-irreversible-guard'])
        self.assertEqual(list(hooks['agent-pack-context']), ['PreInvocation'])
        command = hooks['agent-pack-context']['PreInvocation'][0]['command']
        self.assertIn('.agents/hooks.json', json.loads((self.root / sa.STATE).read_text()))
        run = subprocess.run(['sh', '-c', command], cwd=self.root / '.agents', input='{}', capture_output=True,
                             text=True)
        self.assertEqual((run.returncode, run.stdout.strip(), run.stderr), (0, '{}', ''))  # no script: {}
        (self.root / 'scripts').mkdir(exist_ok=True)
        (self.root / 'scripts/context_watch.py').write_text('import sys; print(sys.stdin.read(), sys.argv[1:])\n')
        run = subprocess.run(['sh', '-c', command], cwd=self.root / '.agents', input='{"a": 1}', capture_output=True,
                             text=True)
        self.assertEqual((run.returncode, run.stdout.strip(), run.stderr),
                         (0, "{\"a\": 1} ['--hook', '--client', 'antigravity']", ''))

    def test_antigravity_hooks_run_the_irreversible_guard_before_run_command(self):
        sa.sync_pack(self.root)
        groups = json.loads((self.root / '.agents/hooks.json').read_text())['agent-pack-irreversible-guard']['PreToolUse']
        self.assertEqual([group['matcher'] for group in groups], ['run_command'])
        command = groups[0]['hooks'][0]['command']
        run = subprocess.run(['sh', '-c', command], cwd=self.root / '.agents', input='{}', capture_output=True,
                             text=True)
        self.assertEqual((run.returncode, run.stdout.strip(), run.stderr), (0, '{}', ''))  # no script: {}
        (self.root / 'scripts').mkdir(exist_ok=True)
        (self.root / 'scripts/irreversible_guard.py').write_text('import sys; print(sys.stdin.read(), sys.argv[1:])\n')
        run = subprocess.run(['sh', '-c', command], cwd=self.root / '.agents', input='{"a": 1}', capture_output=True,
                             text=True)
        self.assertEqual((run.returncode, run.stdout.strip(), run.stderr),
                         (0, "{\"a\": 1} ['--hook', '--client', 'antigravity']", ''))

    def test_projects_own_antigravity_hooks_are_not_overwritten(self):
        (self.root / '.agents').mkdir(exist_ok=True)
        (self.root / '.agents/hooks.json').write_text('{}\n')
        with self.assertRaisesRegex(ValueError, 'Unmanaged file would be overwritten: .agents/hooks.json'):
            sa.sync_pack(self.root)
        (self.root / '.agents/hooks.json').unlink()
        (self.root / '.agents/hooks.json').symlink_to('missing.json')  # a dangling link is the project's too
        with self.assertRaisesRegex(ValueError, 'Unmanaged file would be overwritten: .agents/hooks.json'):
            sa.sync_pack(self.root)
        self.assertTrue((self.root / '.agents/hooks.json').is_symlink())

    def test_unicode_and_escaped_text_round_trip_in_codex_outputs(self):
        text = 'Преглед 🔎 "quoted"\\path\nnext\tline\x7f'
        self.configure({'agents': {'reviewer': {'description': text, 'prompt': text}},
                        'mcpServers': {'local': {'command': 'example', 'args': [text], 'env': {'LABEL': text}},
                                       'remote': {'url': 'https://example.invalid/mcp', 'headers': {'X-Label': text}}}})
        sa.sync_pack(self.root)
        agent = tomllib.loads((self.root / '.codex/agents/reviewer.toml').read_text())
        mcp = tomllib.loads((self.root / '.codex/config.toml').read_text())['mcp_servers']
        self.assertEqual(agent['description'], text)
        self.assertEqual(agent['developer_instructions'], text)
        self.assertEqual(mcp['local']['args'], [text])
        self.assertEqual(mcp['local']['env']['LABEL'], text)
        self.assertEqual(mcp['remote']['http_headers']['X-Label'], text)

    def test_invalid_generated_toml_is_rejected_before_writing(self):
        generate = sa.desired
        def invalid(*args):
            files = generate(*args)
            files['.codex/config.toml'] = 'broken = ['
            return files
        with patch.object(sa, 'desired', side_effect=invalid):
            with self.assertRaisesRegex(ValueError, r'\.codex/config.toml'):
                sa.sync_pack(self.root)
        self.assertFalse((self.root / '.claude').exists())
        self.assertFalse((self.root / '.codex').exists())

    def test_shared_subagent_generation_and_deletion(self):
        self.configure({'agents': {'reviewer': {'description': 'Review code', 'prompt': 'Find bugs.'}}})
        sa.sync_pack(self.root)
        config = tomllib.loads((self.root / '.codex/agents/reviewer.toml').read_text())
        self.assertEqual(config['developer_instructions'], 'Find bugs.')
        self.assertTrue((self.root / '.claude/agents/reviewer.md').read_text().startswith('---\nname: reviewer\n'))
        self.assertIn('mode: subagent', (self.root / '.opencode/agents/reviewer.md').read_text())
        native = self.root / '.codex/agents/native.toml'
        native.write_text('name = "native"')
        self.configure({})
        sa.sync_pack(self.root)
        self.assertFalse((self.root / '.codex/agents/reviewer.toml').exists())
        self.assertTrue(native.exists())

    def test_readonly_subagent_gets_native_restrictions(self):
        self.configure({'agents': {'reviewer': {'description': 'Review code', 'prompt': 'Find bugs.', 'readonly': True},
                                   'runner': {'description': 'Run tests', 'prompt': 'Run them.'}}})
        sa.sync_pack(self.root)
        shared = (self.root / '.claude/agents/reviewer.md').read_text()
        self.assertNotIn('readonly', shared)
        self.assertIn('\npermissionMode: plan\n', shared)
        self.assertIn('\ndisallowedTools: Write, Edit, NotebookEdit\n', shared)
        opencode = (self.root / '.opencode/agents/reviewer.md').read_text()
        rules = re.findall(r'  - action: (\S+)\n    resource: "(.*)"\n    effect: (\S+)\n', opencode)
        self.assertIn('mode: subagent\npermissions:\n  - action: edit\n', opencode)
        self.assertEqual(rules[:3], [('edit', '*', 'deny'), ('shell', '*', 'ask'), ('shell', 'git status *', 'allow')])
        self.assertEqual(rules[-2:], [('shell', '*>*', 'ask'), ('shell', '*--ou*', 'ask')])
        self.assertFalse([r for r in rules if r[1].startswith(('rg', 'fd'))])
        self.assertEqual(set(tomllib.loads((self.root / '.codex/agents/reviewer.toml').read_text())),
                         {'name', 'description', 'developer_instructions'})
        self.assertNotIn('permissionMode', (self.root / '.claude/agents/runner.md').read_text())
        self.assertNotIn('permission', (self.root / '.opencode/agents/runner.md').read_text())
        self.assertEqual(json.loads((self.root / 'opencode.json').read_text())['mcp'], {'servers': {}})

    def run_hook(self, client, error=None):
        argv = ['sync_agents.py', '--hook'] + ([client] if client else [])
        effect = ValueError(error) if error else None
        with patch.object(sa, 'sync_pack', side_effect=effect, return_value=[]), patch('sys.argv', argv), \
                patch('sys.stdin', io.StringIO('{}')), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()):
            code = sa.main()
        return code, json.loads(out.getvalue())

    def test_hook_reports_errors_to_the_agent_without_blocking(self):
        self.assertEqual(self.run_hook(None, 'Rule conflict'), (0, {}))
        self.assertEqual(self.run_hook('claude'), (0, {}))
        code, claude = self.run_hook('claude', 'Rule conflict')
        self.assertEqual(code, 0)
        self.assertEqual(claude['hookSpecificOutput']['hookEventName'], 'PostToolUse')
        self.assertIn('Rule conflict', claude['hookSpecificOutput']['additionalContext'])

    def test_client_settings_merge_into_generated_configs(self):
        (self.root / 'config/commands/handoff.md').write_text('Write a handoff.\n')
        self.configure({'clients': {
            'codex': {'model': 'example-model', 'features': {'web_search': True}, 'profiles': {'fast': {'tags': ['a']}}},
            'opencode': {'model': 'example/model',
                         'permissions': [sa.rule('shell', '*', 'ask'), sa.rule('skill', '*', 'allow')]}},
            'mcpServers': {'local': {'command': 'example'}}})
        sa.sync_pack(self.root)
        codex = tomllib.loads((self.root / '.codex/config.toml').read_text())
        self.assertEqual(codex['model'], 'example-model')
        self.assertEqual(codex['features'], {'web_search': True})
        self.assertEqual(codex['profiles']['fast']['tags'], ['a'])
        self.assertEqual(codex['mcp_servers']['local']['command'], 'example')
        oc = json.loads((self.root / 'opencode.json').read_text())
        self.assertEqual(oc['model'], 'example/model')
        # The last matching rule wins: the project's rules after the pack's default, the denied command skill last.
        self.assertEqual(oc['permissions'], [sa.rule('external_directory', '*', 'ask'), sa.rule('shell', '*', 'ask'),
                                             sa.rule('skill', '*', 'allow'), sa.rule('skill', 'handoff', 'deny')])
        self.assertIn('handoff', oc['commands'])

    def test_opencode_asks_before_external_directories_unless_the_project_chooses(self):
        sa.sync_pack(self.root)
        ask, allow = (sa.rule('external_directory', '*', effect) for effect in ('ask', 'allow'))
        self.assertEqual(json.loads((self.root / 'opencode.json').read_text())['permissions'], [ask])
        self.configure({'clients': {'opencode': {'permissions': [allow]}}})
        sa.sync_pack(self.root)
        self.assertEqual(json.loads((self.root / 'opencode.json').read_text())['permissions'], [ask, allow])

    def test_client_settings_cannot_replace_managed_values(self):
        (self.root / 'config/commands/handoff.md').write_text('Write a handoff.\n')
        for clients, message in [({'opencode': {'permission': {'skill': {'handoff': 'allow'}}}}, '1.x name; OpenCode 2 uses permissions'),
                                 ({'opencode': {'mcp': {}}}, 'clients.opencode.mcp'),
                                 ({'opencode': {'command': {'x': {}}}}, '1.x name; OpenCode 2 uses commands'),
                                 ({'codex': {'mcp_servers': {}}}, 'mcp_servers'),
                                 ({'opencode': {'commands': {}}}, 'clients.opencode.commands'),
                                 ({'opencode': {'permissions': {'shell': 'ask'}}}, 'permissions must be a list'),
                                 ({'opencode': {'permissions': [{'action': 'shell'}]}}, 'permissions must be a list'),
                                 ({'codex': {'list': [{'table': 1}]}}, 'clients.codex.list'),
                                 ({'claude': {}}, 'codex and opencode'),
                                 ({'codex': {'bad': float('inf')}}, 'config.toml')]:
            self.configure({'clients': clients})
            with self.assertRaisesRegex(ValueError, message):
                sa.sync_pack(self.root)
            self.assertFalse((self.root / '.codex').exists())

    def test_each_client_gets_only_its_own_subagent_model(self):
        models = {'claude': {'model': 'claude-x-1', 'effort': 'high'}, 'codex': {'model': 'gpt-x-2', 'effort': 'minimal'}}
        self.configure({'agents': {'reviewer': {'description': 'Review', 'prompt': 'Find bugs.', 'models': models},
                                   'runner': {'description': 'Run', 'prompt': 'Run.',
                                              'models': {'codex': {'model': 'gpt-x-2'}}}}})
        sa.sync_pack(self.root)
        claude = (self.root / '.claude/agents/reviewer.md').read_text()
        self.assertIn('\ndescription: "Review"\nmodel: "claude-x-1"\neffort: "high"\n---\n', claude)
        codex = tomllib.loads((self.root / '.codex/agents/reviewer.toml').read_text())
        self.assertEqual((codex['model'], codex['model_reasoning_effort']), ('gpt-x-2', 'minimal'))
        self.assertEqual(set(tomllib.loads((self.root / '.codex/agents/runner.toml').read_text())),
                         {'name', 'description', 'model', 'developer_instructions'})
        self.assertNotIn('model', (self.root / '.claude/agents/runner.md').read_text())
        # No client file names another client's model, and OpenCode and Antigravity name none.
        for path, own in (('.claude/agents/reviewer.md', 'claude-x-1'), ('.codex/agents/reviewer.toml', 'gpt-x-2'),
                          ('.opencode/agents/reviewer.md', None), ('.agents/agents/reviewer.md', None),
                          ('.claude/agents/runner.md', None), ('.opencode/agents/runner.md', None),
                          ('.agents/agents/runner.md', None)):
            text = (self.root / path).read_text()
            for model in ('claude-x-1', 'gpt-x-2'):
                self.assertEqual(model in text, model == own, f'{path}: {model}')
            self.assertEqual('model' in text.replace('model-invocation', ''), own is not None, path)

    def test_subagent_model_frontmatter_parses_as_strings(self):
        """model and effort are quoted, so an id such as 1.5 or one with a colon stays the string it is."""
        for model in ('1.5', 'claude-x:latest', 'provider/m@2026'):
            with self.subTest(model=model):
                self.configure({'agents': {'reviewer': {'description': 'Review', 'prompt': 'Find.', 'models': {
                    'claude': {'model': model, 'effort': 'medium'}}}}})
                sa.sync_pack(self.root)
                front = (self.root / '.claude/agents/reviewer.md').read_text().split('---\n')[1]
                fields = dict(line.split(': ', 1) for line in front.splitlines())
                self.assertEqual((json.loads(fields['model']), json.loads(fields['effort'])), (model, 'medium'))
                try:
                    import yaml
                except ImportError:
                    continue
                self.assertEqual(yaml.safe_load(front)['model'], model)

    def test_subagent_models_are_checked_strictly(self):
        for models, message in (({'antigravity': {'model': 'gemini-4-neon'}}, 'agy 1.5.25 agent files have no effort'),
                                ({'opencode': {'model': 'opencode/big-pickle'}}, "OpenCode subagents use the session"),
                                ({'gemini': {'model': 'x'}}, 'unknown client'),
                                ({'claude': {'model': 'x', 'temperature': 1}}, 'effort optional'),
                                ({'claude': {'effort': 'medium'}}, 'effort optional'),
                                ({'claude': {'model': 'x\ny: z'}}, 'one model id'),
                                ({'claude': {'model': 'true'}}, 'one model id'),
                                ({'claude': {'model': 'Null'}}, 'one model id'),
                                ({'codex': {'model': 'no'}}, 'one model id'),
                                ({'claude': {'model': 'custom:'}}, 'one model id'),
                                ({'claude': {'model': 'x', 'effort': 'minimal'}}, 'effort is one of low'),
                                ({'codex': {'model': 'x', 'effort': 'max'}}, 'effort is one of minimal'),
                                ('claude-x', 'models maps')):
            with self.subTest(models=models):
                self.configure({'agents': {'reviewer': {'description': 'Review', 'prompt': 'Find.', 'models': models}}})
                with self.assertRaisesRegex(ValueError, message):
                    sa.sync_pack(self.root)
                self.assertFalse((self.root / '.claude/agents/reviewer.md').exists())

    def test_readonly_must_be_boolean(self):
        self.configure({'agents': {'reviewer': {'description': 'Review', 'prompt': 'Find bugs.', 'readonly': 'yes'}}})
        with self.assertRaisesRegex(ValueError, 'readonly'):
            sa.sync_pack(self.root)
        self.assertFalse((self.root / '.claude/agents/reviewer.md').exists())

    def test_check_reports_hand_edited_agent_output(self):
        self.configure({'agents': {'reviewer': {'description': 'Review code', 'prompt': 'Find bugs.'}}})
        sa.sync_pack(self.root)
        output = self.root / '.opencode/agents/reviewer.md'
        output.write_text(output.read_text() + 'Extra.\n')
        with self.assertRaisesRegex(ValueError, 'Edited generated file'):
            sa.sync_pack(self.root, check=True)

    def test_edited_generated_output_is_preserved(self):
        sa.sync_pack(self.root)
        target = self.root / '.codex/config.toml'
        target.write_text('model = "local-choice"\n')
        with self.assertRaisesRegex(ValueError, 'Edited generated file'):
            sa.sync_pack(self.root)
        self.assertIn('local-choice', target.read_text())

    def test_unmanaged_config_is_preserved(self):
        (self.root / 'opencode.json').write_text('{"model": "local"}')
        with self.assertRaisesRegex(ValueError, 'Unmanaged file'):
            sa.sync_pack(self.root)
        self.assertFalse((self.root / '.claude').exists())

    def test_generated_agent_name_collision_is_rejected(self):
        (self.root / '.claude/agents').mkdir(parents=True)
        (self.root / '.claude/agents/reviewer.md').write_text('My native reviewer')
        self.configure({'agents': {'reviewer': {'description': 'Review', 'prompt': 'Read code'}}})
        with self.assertRaisesRegex(ValueError, 'Unmanaged file'):
            sa.sync_pack(self.root)

    def test_commands_become_explicit_skills_and_opencode_commands(self):
        command = self.root / 'config/commands/review.md'
        command.write_text('---\ndescription: Review the diff\n---\nInspect $ARGUMENTS.\n')
        sa.sync_pack(self.root)
        skill = self.root / '.agents/skills/review/SKILL.md'
        self.assertIn('name: review', skill.read_text())
        self.assertIn('disable-model-invocation: true', skill.read_text())
        self.assertIn('Inspect $ARGUMENTS.', skill.read_text())
        policy = self.root / '.agents/skills/review/agents/openai.yaml'
        self.assertIn('allow_implicit_invocation: false', policy.read_text())
        oc = json.loads((self.root / 'opencode.json').read_text())
        self.assertEqual(oc['commands']['review'], {'description': 'Review the diff', 'template': 'Inspect $ARGUMENTS.'})
        self.assertEqual(oc['permissions'], [sa.rule('external_directory', '*', 'ask'), sa.rule('skill', 'review', 'deny')])
        command.unlink()
        sa.sync_pack(self.root)
        self.assertFalse((self.root / '.agents/skills/review').exists())
        self.assertNotIn('commands', json.loads((self.root / 'opencode.json').read_text()))

    def test_excluded_command_skills_are_not_generated_and_unchanged_copies_are_removed(self):
        (self.root / "config/commands/review.md").write_text("Review.\n")
        (self.root / "config/commands/audit.md").write_text("Audit.\n")
        sa.sync_pack(self.root)
        self.assertTrue((self.root / ".agents/skills/review/SKILL.md").is_file())
        self.configure({"skills": {"exclude": ["review"]}})
        sa.sync_pack(self.root)
        self.assertFalse((self.root / ".agents/skills/review").exists())
        self.assertTrue((self.root / ".agents/skills/audit/SKILL.md").is_file())
        self.assertNotIn("review", (self.root / "opencode.json").read_text())
        self.assertEqual(sa.sync_pack(self.root, check=True), [])

    def test_an_edited_generated_copy_of_an_excluded_skill_is_kept_and_reported(self):
        (self.root / "config/commands/review.md").write_text("Review.\n")
        sa.sync_pack(self.root)
        skill = self.root / ".agents/skills/review/SKILL.md"
        skill.write_text(skill.read_text() + "Project edit.\n")
        self.configure({"skills": {"exclude": ["review"]}})
        with contextlib.redirect_stderr(io.StringIO()) as err:
            sa.sync_pack(self.root)
        self.assertIn("Project edit.", skill.read_text())
        self.assertIn("skill review is left out", err.getvalue())
        self.assertNotIn(".agents/skills/review/SKILL.md", json.loads((self.root / sa.STATE).read_text()))
        self.assertEqual(sa.sync_pack(self.root, check=True), [])

    def test_exclude_is_validated_and_refused_for_a_command_the_model_starts(self):
        (self.root / "config/commands/review.md").write_text("Review.\n")
        self.configure({"skills": {"exclude": "review"}})
        with self.assertRaisesRegex(ValueError, "skills.exclude must be a list"):
            sa.sync_pack(self.root)
        for bad in (["Bad"], ["a/b"], [1], ["../review"], [""]):
            self.configure({"skills": {"exclude": bad}})
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "skills.exclude must be a list"):
                sa.sync_pack(self.root)
        self.configure({"skills": {"other": 1}})
        with self.assertRaisesRegex(ValueError, "skills supports exclude only"):
            sa.sync_pack(self.root)
        self.configure({"skills": {"exclude": ["review"]}, "invocation": {"auto_commands": ["review"]}})
        with self.assertRaisesRegex(ValueError, "starts: review"):
            sa.sync_pack(self.root)

    def test_unknown_excluded_names_are_listed(self):
        (self.root / "config/commands/review.md").write_text("Review.\n")
        self.configure({"skills": {"exclude": ["review", "missing"]}})
        self.assertEqual(sa.unknown_excluded(self.root, self.root), ["missing"])

    def test_auto_commands_may_be_started_by_the_model(self):
        (self.root / 'config/commands/review.md').write_text('---\ndescription: Review\n---\nReview.\n')
        (self.root / 'config/commands/ship.md').write_text('---\ndescription: Ship\n---\nShip.\n')
        self.configure({'invocation': {'auto_commands': ['review'], 'new_session': 'propose'}})
        sa.sync_pack(self.root)
        skills = self.root / '.agents/skills'
        self.assertNotIn('disable-model-invocation', (skills / 'review/SKILL.md').read_text())
        self.assertIn('allow_implicit_invocation: true', (skills / 'review/agents/openai.yaml').read_text())
        self.assertIn('disable-model-invocation: true', (skills / 'ship/SKILL.md').read_text())
        self.assertIn('allow_implicit_invocation: false', (skills / 'ship/agents/openai.yaml').read_text())
        oc = json.loads((self.root / 'opencode.json').read_text())
        self.assertEqual(set(oc['commands']), {'review', 'ship'})
        self.assertEqual(oc['permissions'], [sa.rule('external_directory', '*', 'ask'), sa.rule('skill', 'ship', 'deny')])

    def test_invalid_invocation_is_rejected(self):
        (self.root / 'config/commands/review.md').write_text('Review.\n')
        for invocation, error in (({'auto_commands': ['nope']}, 'names no command in config/commands: nope'),
                                  ({'auto_commands': 'review'}, 'must be a list'),
                                  ({'new_session': 'always'}, 'new_session is one of'),
                                  ({'other': 1}, 'auto_commands and new_session only')):
            self.configure({'invocation': invocation})
            with self.assertRaisesRegex(ValueError, error):
                sa.sync_pack(self.root)

    def test_command_cannot_overwrite_a_skill(self):
        (self.root / '.agents/skills/review').mkdir()
        (self.root / '.agents/skills/review/SKILL.md').write_text('---\nname: review\n---\nMine.\n')
        (self.root / 'config/commands/review.md').write_text('Review.\n')
        with self.assertRaisesRegex(ValueError, 'Unmanaged file'):
            sa.sync_pack(self.root)

    def test_memory_notes_with_paths_are_listed_for_codex_and_opencode(self):
        sa.sync_pack(self.root)
        self.assertNotIn('Memory notes for files', (self.root / 'AGENTS.md').read_text())
        memory = self.root / 'docs/agent-memory'
        memory.mkdir(parents=True)
        note = memory / 'deploy.md'
        note.write_text('# Deploy\n\nStatus: candidate\nPaths: `deploy/**`, Makefile\n\n## Validation\n')
        self.assertEqual(sa.sync_pack(self.root, check=True), ['AGENTS.md'])
        sa.sync_pack(self.root)
        self.assertIn('### Memory notes for files', (self.root / 'AGENTS.md').read_text())
        self.assertIn('- docs/agent-memory/deploy.md (candidate): Deploy. Paths: `deploy/**`, `Makefile`.',
                      (self.root / 'AGENTS.md').read_text())
        note.write_text(note.read_text().replace('candidate', 'deprecated'))
        sa.sync_pack(self.root)
        self.assertNotIn('deploy.md', (self.root / 'AGENTS.md').read_text())

    def test_scoped_rule_is_indexed_not_always_injected(self):
        self.rule.write_text('---\ndescription: Backend code\npaths:\n  - "backend/*.py"\n---\nSCOPED BODY\n')
        sa.sync_pack(self.root)
        agents = (self.root / 'AGENTS.md').read_text()
        self.assertIn('- .agents/rules/demo.md: Backend code. Paths: `backend/*.py`.', agents)
        self.assertNotIn('SCOPED BODY', agents)
        self.assertTrue((self.root / '.claude/rules/demo.md').is_symlink())

    def test_on_demand_rule_is_indexed_without_a_claude_link(self):
        self.rule.write_text('---\ndescription: Review checklist\nalwaysApply: false\n---\nON DEMAND\n')
        sa.sync_pack(self.root)
        self.assertIn('- .agents/rules/demo.md: Review checklist. On demand.', (self.root / 'AGENTS.md').read_text())
        self.assertFalse((self.root / '.claude/rules/demo.md').is_symlink())

    def test_rule_edit_reaches_agents_and_claude_through_the_link(self):
        sa.sync_pack(self.root)
        self.rule.write_text(self.rule.read_text() + 'New decision.\n')
        self.assertIn('New decision.', (self.root / '.claude/rules/demo.md').read_text())
        self.assertEqual(sa.sync_pack(self.root, check=True), ['AGENTS.md'])
        sa.sync_pack(self.root)
        self.assertIn('New decision.', (self.root / 'AGENTS.md').read_text())

    def test_nested_rules_keep_their_folder(self):
        nested = self.root / '.agents/rules/general/style.md'
        nested.parent.mkdir()
        nested.write_text('---\nalwaysApply: true\n---\nSee [skill](../../skills/x/SKILL.md).\n')
        sa.sync_pack(self.root)
        self.assertEqual(str((self.root / '.claude/rules/general/style.md').readlink()), '../../../.agents/rules/general/style.md')
        agents = (self.root / 'AGENTS.md').read_text()
        self.assertIn('### Shared rule: general/style', agents)
        self.assertIn('[skill](.agents/skills/x/SKILL.md)', agents)
        nested.unlink()
        sa.sync_pack(self.root)
        self.assertFalse((self.root / '.claude/rules/general').exists())

    def test_claude_md_import_skips_always_on_links(self):
        scoped = self.root / '.agents/rules/scoped.md'
        scoped.write_text('---\npaths:\n  - "src/*.py"\n---\nScoped.\n')
        sa.sync_pack(self.root)
        claude = self.root / 'CLAUDE.md'
        claude.write_text('```\n@AGENTS.md\n```\n')
        self.assertEqual(sa.sync_pack(self.root, check=True), [])
        claude.write_text('@AGENTS.md\n\n# Claude Code\n')
        sa.sync_pack(self.root)
        self.assertFalse((self.root / '.claude/rules/demo.md').is_symlink())
        self.assertTrue((self.root / '.claude/rules/scoped.md').is_symlink())
        self.assertIn('Do useful work.', (self.root / 'AGENTS.md').read_text())
        claude.write_text('# Claude Code\n')
        sa.sync_pack(self.root)
        self.assertTrue((self.root / '.claude/rules/demo.md').is_symlink())

    def test_claude_md_import_inside_a_sentence_counts_but_not_in_code(self):
        claude = self.root / 'CLAUDE.md'
        for text, imports in [('A project whose CLAUDE.md imports @AGENTS.md is supported.\n', True),
                              ('Read @./AGENTS.md first.\n', True),
                              ('A project whose CLAUDE.md imports `@AGENTS.md` is supported.\n', False),
                              ('Mail me@AGENTS.md or see @AGENTS.md.bak.\n', False),
                              ('```\nimports @AGENTS.md here\n```\n', False)]:
            claude.write_text(text)
            self.assertEqual(sa.claude_imports_agents(self.root), imports, text)

    def test_project_files_in_claude_rules_are_kept_and_never_overwritten(self):
        own = self.root / '.claude/rules/claude-only.md'
        own.parent.mkdir(parents=True)
        own.write_text('Mine.\n')
        (self.root / '.claude/rules/elsewhere.md').symlink_to('/tmp')
        sa.sync_pack(self.root)
        self.assertEqual(own.read_text(), 'Mine.\n')
        self.assertTrue((self.root / '.claude/rules/elsewhere.md').is_symlink())
        (self.root / '.claude/rules/demo.md').unlink()
        (self.root / '.claude/rules/demo.md').write_text('An old copy.\n')
        with self.assertRaisesRegex(ValueError, 'Unmanaged file would be overwritten: .claude/rules/demo.md'):
            sa.sync_pack(self.root)

    def test_unindented_and_flow_paths_stay_scoped(self):
        for front in ('paths:\n- "src/**"\n- "**/*.{ts,tsx}"', 'paths: ["src/**", "**/*.{ts,tsx}"]'):
            self.rule.write_text(f'---\n{front}\n---\nScoped.\n')
            sa.sync_pack(self.root)
            self.assertTrue((self.root / '.claude/rules/demo.md').is_symlink())
            self.assertIn('Paths: `src/**`, `**/*.{ts,tsx}`.', (self.root / 'AGENTS.md').read_text())

    def test_trigger_is_accepted_outside_always_on_rules(self):
        for front in ('trigger: glob\npaths:\n  - "a/*"', 'description: on demand\ntrigger: manual'):
            self.rule.write_text(f'---\n{front}\n---\nText.\n')
            sa.sync_pack(self.root)
        self.rule.write_text('---\nalwaysApply: true\n---\ntrigger: in the body\n')
        sa.sync_pack(self.root)

    def test_cursor_rule_metadata_is_rejected(self):
        for front, message in [('globs:\n  - "a/*"', 'globs is Cursor-only'),
                               ('alwaysApply: true\npaths:\n  - "a/*"', 'cannot have paths'),
                               ('trigger: always_on\nalwaysApply: true', 'cannot have trigger')]:
            self.rule.write_text(f'---\n{front}\n---\nBody\n')
            with self.assertRaisesRegex(ValueError, message):
                sa.sync_pack(self.root)
        self.assertFalse((self.root / '.claude').exists())

    def test_cursor_era_layout_must_be_migrated_with_0_99_first(self):
        for rel in ('.cursor/rules/old.mdc', '.cursor/skills/x/SKILL.md', '.cursor/agent-pack-state.json'):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{}')
            with self.assertRaisesRegex(ValueError, 'Cursor-era layout.*agent-pack 0.99 first'):
                sa.sync_pack(self.root, check=True)
            shutil.rmtree(self.root / '.cursor')
        (self.root / '.claude').mkdir()
        (self.root / '.claude/agents').symlink_to('../.cursor/agents')
        with self.assertRaisesRegex(ValueError, r'\.claude/agents'):
            sa.sync_pack(self.root)
        (self.root / '.claude/agents').unlink()
        (self.root / '.claude/agents').symlink_to('../shared-agents')
        self.assertNotIn('Cursor-era', str(sa.legacy_layout(self.root)))

    def test_legacy_directory_requires_migration(self):
        legacy = self.root / '.claude/skills'
        legacy.mkdir(parents=True)
        (legacy / 'personal.md').write_text('Keep me')
        with self.assertRaisesRegex(ValueError, 'use --migrate'):
            sa.sync_pack(self.root)
        self.assertEqual((legacy / 'personal.md').read_text(), 'Keep me')
        sa.sync_pack(self.root, migrate=True)
        self.assertTrue(legacy.is_symlink())

    def test_parallel_processes_produce_consistent_outputs(self):
        import subprocess
        import sys
        code = "import sys; sys.path.insert(0, sys.argv[1]); from sync_agents import sync_pack; from pathlib import Path; sync_pack(Path(sys.argv[2]))"
        processes = [subprocess.Popen([sys.executable, '-B', '-c', code, str(sa.ROOT / 'scripts'), str(self.root)],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(4)]
        for process in processes:
            stdout, stderr = process.communicate(timeout=15)
            self.assertEqual(process.returncode, 0, (stdout, stderr))
        self.assertEqual(sa.sync_pack(self.root, check=True), [])

    def test_hook_defers_writes_in_the_actual_checkout_of_another_session(self):
        import os
        import sys
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        sa.sync_pack(self.root)
        _, common = sg.repository(self.root)
        owner = {'session': 'owner', 'pid': os.getpid(), 'start': sg.started(os.getpid()),
                 'at': sg.time.time(), 'branch': 'main'}
        with sg.state(common) as data:
            data['folders'][str(self.root.resolve())] = owner
        self.rule.write_text(self.rule.read_text() + 'New rule.\n')
        before = (self.root / 'AGENTS.md').read_bytes()
        other = {'session': 'other', 'pid': os.getppid(), 'start': sg.started(os.getppid())}
        event = json.dumps({'session_id': 'other', 'cwd': str(self.root / 'other-worktree')})
        with (patch.object(sa, 'ROOT', self.root), patch.object(sg, 'me', return_value=other),
              patch.object(sys, 'argv', ['sync', '--hook', 'claude']), patch.object(sys, 'stdin', io.StringIO(event)),
              contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(sa.main(), 0)
        self.assertIn('another live session', output.getvalue())
        self.assertEqual((self.root / 'AGENTS.md').read_bytes(), before)
        self.assertEqual(sg.read_state(common)[1]['folders'][str(self.root.resolve())], owner)
        with patch.object(sg, 'me', return_value=owner):
            self.assertTrue(sa.sync_pack(self.root, hook_event={'session_id': 'owner'}))
        self.assertIn('New rule.', (self.root / 'AGENTS.md').read_text())
        self.assertEqual(sg.read_state(common)[1]['folders'][str(self.root.resolve())], owner)

    def test_sync_error_is_visible_in_hook_stderr(self):
        import subprocess
        import sys
        self.rule.write_text('No frontmatter.\n')
        code = "import sys; sys.path.insert(0, sys.argv[1]); import sync_agents; from pathlib import Path; sync_agents.ROOT=Path(sys.argv[2]); sys.argv=['sync', '--hook']; raise SystemExit(sync_agents.main())"
        result = subprocess.run([sys.executable, '-B', '-c', code, str(sa.ROOT / 'scripts'), str(self.root)],
                                input='{}', capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '{}\n')
        self.assertIn('Missing frontmatter', result.stderr)

    def test_manifest_cannot_delete_outside_managed_paths(self):
        (self.root / sa.STATE).write_text('{"../outside": "hash"}')
        with self.assertRaisesRegex(ValueError, 'Invalid managed output path'):
            sa.sync_pack(self.root)


    def test_shipped_subagents_reach_every_client_with_their_readonly_limits(self):
        """The pack's own config/agent-pack.json."""
        shipped = json.loads((sa.ROOT / 'config/agent-pack.json').read_text())['agents']
        self.assertEqual(set(shipped), {'ap-reviewer', 'ap-security-reviewer', 'ap-explorer', 'ap-docs-sync',
                                        'ap-test-runner', 'ap-task-implementer', 'ap-verifier'})
        self.assertEqual({name for name, agent in shipped.items() if agent.get('readonly')},
                         {'ap-reviewer', 'ap-security-reviewer', 'ap-explorer', 'ap-docs-sync', 'ap-verifier'})
        for name, agent in shipped.items():
            self.assertRegex(agent['description'], r'^Use (to|before) .*\. Not for ', name)
            # Pack-owned prompt files, so an upgrade delivers prompt fixes; the project-owned JSON only points there.
            self.assertEqual(agent['prompt_file'], f'config/subagents/{name}.md', name)
        prompts = {name: (sa.ROOT / agent['prompt_file']).read_text().strip() for name, agent in shipped.items()}
        shutil.copytree(sa.ROOT / 'config/subagents', self.root / 'config/subagents')
        self.configure({'agents': shipped})
        sa.sync_pack(self.root)
        for name, agent in shipped.items():
            claude = (self.root / f'.claude/agents/{name}.md').read_text()
            opencode = (self.root / f'.opencode/agents/{name}.md').read_text()
            antigravity = (self.root / f'.agents/agents/{name}.md').read_text()
            codex = tomllib.loads((self.root / f'.codex/agents/{name}.toml').read_text())
            self.assertEqual(codex['developer_instructions'], prompts[name])
            readonly = bool(agent.get('readonly'))
            self.assertEqual('permissionMode: plan' in claude, readonly, name)
            self.assertEqual('action: edit' in opencode, readonly, name)
            self.assertEqual('inheritMcp: false' in antigravity, readonly, name)
            self.assertEqual('write_file' in antigravity, not readonly, name)
            # Explicit models (user decisions 2026-12-06, 2026-12-07 and, the cheaper Codex model for the simple
            # agents, 2026-12-11, #155), each only in its own client's file.
            # The two reviewers on Sonnet at high and on Astra: user decisions 2027-01-01 (#335).
            reviewer = name in ('ap-reviewer', 'ap-security-reviewer')
            claude_model = {'ap-reviewer': 'sonnet', 'ap-security-reviewer': 'sonnet', 'ap-explorer': 'haiku', 'ap-docs-sync': 'sonnet',
                            'ap-test-runner': 'sonnet', 'ap-verifier': 'sonnet'}.get(name, 'opus')
            effort = 'high' if reviewer else 'medium'
            self.assertIn(f'\nmodel: "{claude_model}"\neffort: "{effort}"\n', claude, name)
            codex_model = ('gpt-6.3-astra' if reviewer else
                           'gpt-6.1-terra' if name in ('ap-explorer', 'ap-docs-sync', 'ap-test-runner') else 'gpt-6.2-sol')
            self.assertEqual((codex['model'], codex['model_reasoning_effort']), (codex_model, 'high' if name == 'ap-security-reviewer' else 'medium'), name)
            self.assertNotIn('model:', opencode + antigravity)
        # The security reviewer has a checklist of its own (user decision 2026-12-08), not the general review's.
        for phrase in ('authorization', 'injection', 'secret', 'migration', 'threat'):
            self.assertIn(phrase, prompts['ap-security-reviewer'].lower())
        implementer = prompts['ap-task-implementer']
        for phrase in ('STATUS: NEEDS_DECISION', '[contract]', 'SendMessage', 'git checkout --', 'git apply', 'Never use git stash', 'test_lock',
                       'Never push'):
            self.assertIn(phrase, implementer)
        queue = (sa.ROOT / 'config/commands/ap-parallel/queue.md').read_text()
        # The test lock: only for tests on the shared resource, always with an acquire timeout, BLOCKED instead of
        # waiting forever, on a path every worktree shares.
        for text in (implementer, prompts['ap-reviewer'], prompts['ap-test-runner'], queue):
            for phrase in ('flock -w 600 -E 75', '$(git rev-parse --git-common-dir)', 'lock busy for 10 min', 'disposable'):
                self.assertIn(phrase, text)
        self.assertNotIn('flock /tmp/', queue + implementer + prompts['ap-test-runner'])
        self.assertIn('`ap-task-implementer` subagent', queue)
        self.assertIn('**Full brief**', queue)

if __name__ == '__main__':
    unittest.main()
