"""The PreToolUse hook names matching memory notes once per session and never blocks."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import note_context

NOTE = '# Task trust boundary\n\nStatus: approved\nPaths: `scripts/task_*.py`\n\n## Validation\n'


class NoteContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'repo'
        (self.root / 'docs/agent-memory').mkdir(parents=True)
        (self.root / 'docs/agent-memory/trust.md').write_text(NOTE)
        state = Path(self.tmp.name) / 'state'
        state.mkdir()
        self.state = patch('tempfile.tempdir', str(state))
        self.state.start()

    def tearDown(self):
        self.state.stop()
        self.tmp.cleanup()

    def context(self, path, session='s1', **extra):
        event = {'tool_name': 'Edit', 'tool_input': {'file_path': path}, 'session_id': session, **extra}
        return note_context.context(event, self.root)

    def test_matching_file_names_the_note_once_per_session(self):
        text = self.context(str(self.root / 'scripts/task_core.py'))
        self.assertIn('docs/agent-memory/trust.md (approved: Task trust boundary)', text)
        self.assertIn('scripts/task_core.py', text)
        self.assertIsNone(self.context(str(self.root / 'scripts/task_store.py')))
        self.assertIsNotNone(self.context(str(self.root / 'scripts/task_store.py'), session='s2'))

    def test_relative_paths_use_the_cwd_and_other_files_get_nothing(self):
        self.assertIsNotNone(self.context('task_core.py', cwd=str(self.root / 'scripts')))
        self.assertIsNone(self.context(str(self.root / 'scripts/sync_agents.py')))
        self.assertIsNone(self.context('/elsewhere/scripts/task_core.py'))
        self.assertIsNone(self.context(str(self.root / 'docs/agent-memory/trust.md')))
        event = {'tool_name': 'Edit', 'tool_input': {'notebook_path': str(self.root / 'scripts/task_x.py')}}
        self.assertIsNotNone(note_context.context(event, self.root))

    def test_hook_never_blocks(self):
        script = Path(__file__).with_name('note_context.py')
        for stdin in ('not json', '[]', '{"tool_input": {"file_path": 5}}', ''):
            with self.subTest(stdin=stdin):
                result = subprocess.run([sys.executable, '-B', str(script), '--hook'], input=stdin,
                                        capture_output=True, text=True)
                self.assertEqual((result.returncode, json.loads(result.stdout)), (0, {}))


if __name__ == '__main__':
    unittest.main()
