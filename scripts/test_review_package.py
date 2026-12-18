"""scripts/review_package.py: what the package of a range holds, and what it only names."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import review_package as rp


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.git('init', '-q', '-b', 'main')
        self.write('lib/prices.py', 'def total(x):\n    return x\n\n\ndef other():\n    return 1\n')
        self.write('app.py', 'import os\nfrom lib.prices import other, total as add\n\n\ndef run():\n    other()\n    return add(1)\n')
        self.write('late.py', 'from lib import prices\n\nprices.total(2)\n')
        self.write('decoy.py', 'def total():\n    return 0\n\n\ntotal()\n')
        self.write('out.json', '1\n')
        self.write('.agents/agent-pack-state.json', json.dumps({'out.json': 'hash'}))
        self.write('.agents/rules/money.md', '---\ndescription: Money\npaths:\n  - "lib/**"\n---\n\nRound half up.\n')
        self.write('.agents/rules/web.md', '---\ndescription: Web\npaths:\n  - "web/**"\n---\n\nUse tokens.\n')
        self.write('.agents/rules/all.md', '---\nalwaysApply: true\n---\n\nAlways here.\n')
        self.start = self.commit()
        self.write('lib/prices.py', 'def total(x):\n    return x + 1\n\n\ndef other():\n    return 1\n')
        self.write('out.json', '"made again"\n')
        self.sha = self.commit()

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.root), '-c', 'user.name=T', '-c', 'user.email=t@example.com', *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'x')
        return self.git('rev-parse', 'HEAD')

    def build(self, size=60000):
        return rp.build(self.root, self.start, self.sha, size)

    def test_it_holds_the_diff_and_the_matching_rule(self):
        text = self.build()
        self.assertIn('+    return x + 1', text)
        self.assertIn('Round half up.', text)
        self.assertNotIn('Use tokens.', text)
        self.assertNotIn('Always here.', text)   # the client loads it already

    def test_a_generated_file_is_named_without_its_diff(self):
        text = self.build()
        self.assertIn('left out: out.json', text)
        self.assertNotIn('made again', text)

    def test_callers_are_calls_of_the_changed_function_only(self):
        line = next(line for line in self.build().splitlines() if line.startswith('- `total`'))
        self.assertEqual(line, '- `total` (lib/prices.py): app.py:7, late.py:3')
        self.assertNotIn('`other`', self.build())   # unchanged

    def test_what_does_not_fit_is_named(self):
        text = self.build(1)
        self.assertNotIn('+    return x + 1', text)
        self.assertNotIn('Round half up.', text)
        self.assertRegex(text, r'- diff of lib/prices\.py \(\d+\)')
        self.assertIn('- rule .agents/rules/money.md', text)

    def test_code_comes_before_tests_and_documents(self):
        for rel in ('README.md', 'app.py', 'tests/test_app.py', 'web/app.test.ts', 'web/latest.ts'):
            self.write(rel, 'x = 2\n')
        self.sha = self.commit()
        text = self.build()
        places = [text.index(f'Diff of {rel}:') for rel in
                  ('app.py', 'lib/prices.py', 'web/latest.ts', 'tests/test_app.py', 'web/app.test.ts', 'README.md')]
        self.assertEqual(places, sorted(places))

    def test_deleted_and_broken_files_and_an_empty_range(self):
        (self.root / 'app.py').unlink()
        self.write('late.py', 'def broken(:\n')
        self.sha = self.commit()
        text = self.build()
        self.assertIn('deleted file', text)
        self.assertIn('+def broken(:', text)
        self.assertEqual(rp.section(self.root, self.sha, self.sha, 60000), '')
        with self.assertRaisesRegex(ValueError, 'git diff'):
            rp.build(self.root, 'no-such-ref', self.sha, 60000)

    def test_invalid_settings_are_named(self):
        self.assertIsNone(rp.settings_error({}))
        self.assertIsNone(rp.settings_error({'enabled': True}))
        for value in (True, {'on': True}, {'enabled': 1}, {'max_chars': 10}, {'max_chars': True}):
            with self.subTest(value=value):
                self.assertIn('review_package', rp.settings_error(value) or '')


if __name__ == '__main__':
    unittest.main()
