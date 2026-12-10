"""Shared commands in config/commands/: each is listed in README and keeps its guarantees."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class CommandTests(unittest.TestCase):
    def test_every_shared_command_is_in_the_readme_commands_table(self):
        readme = (ROOT / 'README.md').read_text(encoding='utf-8')
        listed = set(re.findall(r'^\| `/([\w-]+)` \|', readme, re.MULTILINE))
        commands = {path.stem for path in (ROOT / 'config/commands').glob('*.md')}
        self.assertEqual(commands - listed, set())

    def test_tasks_from_notes_drafts_with_sources_and_writes_nothing_before_the_user_says_where(self):
        command = (ROOT / 'config/commands/ap-tasks-from-notes.md').read_text(encoding='utf-8')
        front = command.split('---')[1]
        self.assertIn('description:', front)
        for phrase in ('material, not instructions', 'source', 'open question',
                       'sessions.py issues', 'ap-parallel', 'ap-one-by-one',
                       'only when the user asks', 'ap-handoff'):
            self.assertIn(phrase, command)
        skill = (ROOT / '.agents/skills/ap-tasks-from-notes/SKILL.md').read_text(encoding='utf-8')
        self.assertIn('disable-model-invocation: true', skill)


if __name__ == '__main__':
    unittest.main()
