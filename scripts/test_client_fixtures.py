"""Real outputs of each client (scripts/fixtures/client-output/) against agent_runners.classify().

Each fixture was recorded with the pack's own command for a cross-check run, on the client version it names, by
provoking a failure that costs no model work (an unknown model, no login). A usage limit cannot be provoked on
purpose, so the limit texts stay in test_agent_runners.py. When a client update changes its messages, record the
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

    def test_every_client_has_a_recorded_model_error(self):
        clients = {json.loads(p.read_text(encoding='utf-8'))['client']
                   for p in FIXTURES.glob('*-model.json')}
        self.assertEqual(clients, {'claude', 'codex', 'opencode', 'antigravity'})


if __name__ == '__main__':
    unittest.main()
