"""Anti-drift tests for single-source-of-truth invariants (#17):
- clients table matches check_clients and doctor
- sync_backups safe_path covers every sync_agents generated path
- shared secret redaction vectors pass in both scripts/redact.py and fleet_state.py
- .claude/settings.json hooks match bootstrap.HOOKS
- agent-pack.json supports prompt_file for subagent prompts
- pyproject.toml has the pack version of config/agent-pack.version
- README's uvx examples pin the tag of that version
- build metadata (*.egg-info) is ignored, not tracked
- the ruff version is pinned only in local_ci.RUFF, and pack-ci.yml runs ruff through local_ci.py --lint
"""
import json
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

import bootstrap
import check_clients
import clients
import doctor
import local_ci
import redact
import sync_agents as sa
import sync_backups

ROOT = Path(__file__).resolve().parents[1]


class SingleSourceTests(unittest.TestCase):
    def test_clients_table_matches_doctor_and_check_clients(self):
        self.assertEqual(tuple(doctor.CLIENTS), clients.CLIENT_NAMES)
        self.assertEqual(check_clients.OPENCODE_MIN, clients.CLIENTS['opencode']['min_version'])
        self.assertEqual(check_clients.ANTIGRAVITY_MIN, clients.CLIENTS['antigravity']['min_version'])

    def test_sync_backups_allows_all_generated_paths(self):
        for rel in sa.desired(ROOT):
            sync_backups.safe_path(ROOT, rel)

    def test_shared_redaction_vectors_pass_in_redact_and_fleet_state(self):
        vectors = json.loads((ROOT / 'scripts/test_redact_vectors.json').read_text(encoding='utf-8'))
        plugin_scripts = ROOT / 'plugins/fleet-board/scripts'
        fleet_state = None
        if (plugin_scripts / 'fleet_state.py').is_file():
            sys.path.insert(0, str(plugin_scripts))
            import fleet_state as _fs
            fleet_state = _fs
        for vec in vectors:
            out_redact = redact.redact(vec['input'])
            if 'must_not_contain' in vec:
                self.assertNotIn(vec['must_not_contain'], out_redact, f"redact.py: {vec['name']}")
            if 'must_contain' in vec:
                self.assertIn(vec['must_contain'], out_redact, f"redact.py: {vec['name']}")
            # redact_only: a code false positive of redact.py (#257); fleet_state.py masks state files, not model input
            if fleet_state is not None and not vec.get('redact_only'):
                out_fleet = fleet_state.redact(vec['input'])
                if 'must_not_contain' in vec:
                    self.assertNotIn(vec['must_not_contain'], out_fleet, f"fleet_state.py: {vec['name']}")
                if 'must_contain' in vec:
                    self.assertIn(vec['must_contain'], out_fleet, f"fleet_state.py: {vec['name']}")

    def test_pyproject_version_matches_pack_version(self):
        version = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
        self.assertEqual(version, (ROOT / 'config/agent-pack.version').read_text(encoding='utf-8').strip())

    def test_readme_uvx_examples_pin_the_pack_version(self):
        # A release commit bumps the version; the Quick Start must not keep installing the previous tag.
        version = (ROOT / 'config/agent-pack.version').read_text(encoding='utf-8').strip()
        pins = re.findall(r'uvx --from[ =]git\+https://\S+?/agent-pack(@\S+)? ', (ROOT / 'README.md').read_text(encoding='utf-8'))
        self.assertTrue(pins)
        self.assertEqual(set(pins), {f'@v{version}'})

    def test_build_metadata_is_ignored_not_tracked(self):
        # `uv run` and `pip install -e .` write *.egg-info from pyproject.toml; a tracked copy goes stale.
        tracked = subprocess.run(['git', 'ls-files', '*.egg-info/*'], cwd=ROOT, capture_output=True, text=True,
                                 check=True).stdout
        self.assertEqual(tracked, '')
        ignored = subprocess.run(['git', 'check-ignore', '--no-index', '-q', 'scripts/agent_pack.egg-info/PKG-INFO'],
                                 cwd=ROOT)
        self.assertEqual(ignored.returncode, 0)

    def test_ruff_is_pinned_once_and_ci_runs_it_through_local_ci(self):
        pin = re.compile(r'ruff@\d')
        files = subprocess.run(['git', 'ls-files'], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        pinned = [name for name in files.splitlines()
                  if name != 'docs/agent-pack-changelog.md' and (ROOT / name).is_file()
                  and pin.search((ROOT / name).read_text(encoding='utf-8', errors='ignore'))]
        self.assertEqual(pinned, ['scripts/local_ci.py'])
        self.assertRegex(local_ci.RUFF, r'^ruff@\d')
        workflow = (ROOT / '.github/workflows/pack-ci.yml').read_text(encoding='utf-8')
        self.assertNotIn('ruff check', workflow)  # its own paths would drift from local_ci.lint()
        self.assertEqual(workflow.count('python3 -B scripts/local_ci.py --lint'), 2)

    def test_bootstrap_hooks_match_claude_settings_json(self):
        settings = json.loads((ROOT / '.claude/settings.json').read_text(encoding='utf-8'))
        hooks = settings.get('hooks', {})
        for path, event, needle, command in bootstrap.HOOKS:
            self.assertEqual(path, '.claude/settings.json')
            cmds = [h.get('command', '') for group in hooks.get(event, []) for h in group.get('hooks', [])]
            self.assertIn(command, cmds, f'missing {event} hook in .claude/settings.json: {command}')
            self.assertTrue(any(needle in c for c in cmds))

    def test_subagent_prompt_file_is_loaded_by_sync_agents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ('.agents/rules', 'config/commands', 'prompts'):
                (root / rel).mkdir(parents=True)
            (root / 'AGENTS.md').write_text('# Demo\n')
            (root / 'prompts/helper.md').write_text('Read-only helper prompt.\n')
            (root / 'config/agent-pack.json').write_text(json.dumps({
                'mcpServers': {},
                'agents': {
                    'helper': {
                        'description': 'Helper agent',
                        'prompt_file': 'prompts/helper.md',
                        'readonly': True,
                    },
                },
            }))
            files = sa.desired(root)
            self.assertIn('Read-only helper prompt.', files['.claude/agents/helper.md'])
            self.assertIn('Read-only helper prompt.', files['.codex/agents/helper.toml'])


if __name__ == '__main__':
    unittest.main()
