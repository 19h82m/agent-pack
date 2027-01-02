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

    def test_vendored_parts_name_their_source_commit(self):
        # A license notice means the part came from elsewhere; the rule asks for its repository and exact commit. A
        # skill names them in SKILL.md, a rule in its notice RULE.LICENSE.
        source = re.compile(r'https://github\.com/[\w.-]+/[\w.-]+\S*.*\b[0-9a-f]{40}\b')
        named = [d / 'SKILL.md' for d in SKILLS.iterdir() if (d / 'LICENSE').is_file()] + list(RULE.parent.rglob('*.LICENSE'))
        self.assertIn(RULE.parent / 'karpathy-guidelines.LICENSE', named)
        for path in named:
            lines = path.read_text(encoding='utf-8').splitlines()
            self.assertTrue(any(source.search(line) for line in lines), path)


if __name__ == '__main__':
    unittest.main()
