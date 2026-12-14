"""Real outputs of each client (scripts/fixtures/client-output/) against agent_runners.classify().

Each fixture was recorded with the pack's own command for a cross-check run, on the client version it names, by
provoking a failure that costs no model work (an unknown model, no login). A usage limit cannot be provoked on
purpose, so the limit texts stay in test_agent_runners.py; antigravity-limit.json is a real run that hit agy's quota. When a client update changes its messages, record the
case again and add the new file next to the old one: both versions must keep classifying."""
import json
import unittest
from pathlib import Path

import agent_runners

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'client-output'


class ClientFixtureTests(unittest.TestCase):
    def test_every_recorded_output_is_classified_as_expected(self):
        files = sorted(FIXTURES.glob('*.json'))
        self.assertTrue(files, f'no fixtures in {FIXTURES}')
        for path in files:
            data = json.loads(path.read_text(encoding='utf-8'))
            with self.subTest(fixture=path.name, version=data['version']):
                error, reset = agent_runners.classify(data['cli'], data['code'], data['stdout'], data['stderr'])
                self.assertEqual(error, data['expect']['error'])
                if 'reset' in data['expect']:
                    self.assertEqual(reset, data['expect']['reset'])
                if 'session' in data['expect']:
                    self.assertEqual(agent_runners.session_id(data['cli'], data['stdout']), data['expect']['session'])
                result = agent_runners.Result([data['cli']], data['code'], error, data['stdout'], data['stderr'])
                self.assertEqual(agent_runners.session_lost(result), data['expect'].get('session_lost', False))

    def test_the_free_models_come_from_a_recorded_model_list_in_its_order(self):
        """opencode-models.json: `opencode models`, whose free models auto-free tries in order."""
        data = json.loads((FIXTURES / 'opencode-models.json').read_text(encoding='utf-8'))
        self.assertEqual(agent_runners.free_models(data['stdout']), data['expect']['free'])
        self.assertNotIn('ollama/qwen3.5:2b', data['expect']['free'])

    def test_every_client_has_a_recorded_model_error(self):
        clients = {json.loads(p.read_text(encoding='utf-8'))['client']
                   for p in FIXTURES.glob('*-model.json')}
        self.assertEqual(clients, {'claude', 'codex', 'opencode', 'antigravity'})

    def test_every_client_has_a_recorded_continued_session(self):
        """*-session.json: a run that continued a session (its id comes from the output); *-no-session.json: a session
        the client does not have (OpenCode makes a new session for an unknown id; its case is a session whose start
        folder was removed)."""
        found = {p.name.rsplit('-', 1)[0] for p in FIXTURES.glob('*-session.json') if '-no-' not in p.name}
        self.assertEqual(found, {'claude', 'codex', 'opencode', 'antigravity'})
        lost = {p.name.removesuffix('-no-session.json') for p in FIXTURES.glob('*-no-session.json')}
        self.assertEqual(lost, {'claude', 'codex', 'opencode', 'antigravity'})


if __name__ == '__main__':
    unittest.main()
