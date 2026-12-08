"""The skill-acceptance rule ships scoped, so it costs no always-on context, and loads where skills and commands are
written."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULE = ROOT / '.agents' / 'rules' / 'skill-acceptance.md'
SKILLS = ROOT / '.agents' / 'skills'


class SkillAcceptanceRuleTests(unittest.TestCase):
    def test_rule_is_scoped_to_skills_and_commands(self):
        text = RULE.read_text(encoding='utf-8')
        front = text.split('---', 2)[1]
        self.assertNotIn('alwaysApply', front)
        self.assertIn('.agents/skills/**', front)
        self.assertIn('config/commands/**', front)

    def test_rule_covers_third_party_skills(self):
        text = RULE.read_text(encoding='utf-8').lower()
        for word in ('license', 'commit', 'script', 'changelog', 'description'):
            self.assertIn(word, text)

    def test_vendored_skills_name_their_source_commit(self):
        # A skill that carries its own LICENSE came from elsewhere; the rule asks for its repository and exact commit.
        source = re.compile(r'https://github\.com/[\w.-]+/[\w.-]+\S*.*\b[0-9a-f]{40}\b')
        vendored = [d for d in SKILLS.iterdir() if (d / 'LICENSE').is_file()]
        self.assertTrue(vendored)
        for skill in vendored:
            text = (skill / 'SKILL.md').read_text(encoding='utf-8')
            self.assertTrue(any(source.search(line) for line in text.splitlines()), skill.name)


if __name__ == '__main__':
    unittest.main()
