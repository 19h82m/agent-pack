"""docs/configuration.md names every setting a project can change: each key of the config templates, the subagent
fields of config/agent-pack.json and every AGENT_PACK_* environment variable the scripts read."""
import json
import re
import unittest
from pathlib import Path

import bootstrap
import queue_state

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / 'docs/configuration.md'
AGENT_PACK_KEYS = ('mcpServers', 'agents', 'clients', 'context', 'always_on_warn_percent', 'window_tokens', 'handoff_at_percent',
                   'subagent_handoff_at_tokens', 'transition', 'description', 'prompt',
                   'sessions', 'same_folder', 'same_file', 'idle_minutes', 'recent_days', 'ignore_paths',
                   'manager', 'max_sessions', 'stop_at_percent',
                   'prompt_file', 'readonly', 'models', 'model', 'effort')


def keys(value, prefix=''):
    """Top-level keys and the keys of nested objects, except maps whose keys are names (steps, clients, risky)."""
    found = set()
    if isinstance(value, dict):
        for key, inner in value.items():
            found.add(key)
            if key not in ('steps', 'clients', 'line_env'):
                found |= keys(inner)
    return found


class ConfigurationDocsTests(unittest.TestCase):
    def setUp(self):
        self.text = DOC.read_text(encoding='utf-8')

    def assert_named(self, names, source):
        missing = sorted(name for name in names if f'`{name}`' not in self.text)
        self.assertEqual(missing, [], f'docs/configuration.md does not name these keys of {source}')

    def test_a_claude_round_has_a_dollar_cap_by_default_and_the_docs_say_which(self):
        # Highest Claude Code round in 336 rounds of a real project's cross-checks: $7.79 (2026-11 to 2026-12);
        # $10 stops a runaway round without failing a normal one (user decision 2026-12-10).
        template = json.loads((ROOT / 'templates/cross-check.json').read_text(encoding='utf-8'))
        self.assertEqual(template['max_budget_usd'], 10)
        self.assertEqual(json.loads((ROOT / 'config/cross-check.json').read_text(encoding='utf-8'))['max_budget_usd'], 10)
        self.assertIn('| `max_budget_usd` | 10 |', self.text)

    def test_every_template_key_is_named(self):
        for path in sorted((ROOT / 'templates').glob('*.json')):
            with self.subTest(template=path.name):
                self.assert_named(keys(json.loads(path.read_text(encoding='utf-8'))), path.name)

    def test_agent_pack_json_fields_are_named(self):
        self.assert_named(AGENT_PACK_KEYS, 'config/agent-pack.json')

    def test_every_environment_variable_is_named(self):
        names = set()
        for path in [*(ROOT / 'scripts').glob('*.py'), *(ROOT / 'ci').glob('*.py')]:
            if not path.name.startswith('test_'):
                names |= set(re.findall(r'AGENT_PACK_[A-Z_]+', path.read_text(encoding='utf-8')))
        self.assertTrue(names)
        self.assert_named(names, 'scripts/ and ci/')

    def test_projects_get_the_page(self):
        self.assertIn('docs/configuration.md', bootstrap.PACK_FILES)


    def test_the_parallel_test_isolation_example_is_a_valid_config(self):
        section = self.text.split('### Example: a project with Postgres and pytest', 1)[1]
        example = json.loads(re.search(r'```json\n(.*?)\n```', section, re.S)[1])
        self.assertEqual(queue_state.parallel_errors(example), [])
        for key in ('test_lock', 'line_setup', 'line_teardown', 'line_env', 'checks', 'prechecks'):
            self.assertIn(key, example)


if __name__ == '__main__':
    unittest.main()
