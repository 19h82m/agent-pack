"""The skill-acceptance rule ships scoped, so it costs no always-on context, and loads where skills and commands are
written."""
import unittest
from pathlib import Path

RULE = Path(__file__).resolve().parent.parent / '.agents' / 'rules' / 'skill-acceptance.md'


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


if __name__ == '__main__':
    unittest.main()
