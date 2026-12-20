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

    def test_related_paths_are_hints_from_the_checked_commit(self):
        self.write('lib/helper.py', 'def helper(): pass\n')
        self.write('tests/test_prices.py', 'from lib.prices import total\n')
        self.start = self.commit()
        self.write('lib/prices.py', 'from lib.helper import helper\ndef total(x): return x + 1\n')
        self.sha = self.commit()
        self.write('tests/prices_test.py', 'untracked')
        self.assertEqual(rp.related_paths(self.root, self.sha, ['lib/prices.py']),
                         ['tests/test_prices.py', 'lib/helper.py'])
        self.assertIn('Candidate tests and direct local dependencies', self.build())

    def test_what_does_not_fit_is_named(self):
        self.write('.agents/rules/money.md', '---\npaths:\n  - "lib/**"\n---\n\n' + 'Round half up. ' * 60)
        self.start = self.commit()
        self.write('lib/prices.py', 'def total(x):\n    return x + 1\n' + '# more\n' * 100)
        self.sha = self.commit()
        text = self.build(700)
        self.assertNotIn('+# more', text)
        self.assertNotIn('Round half up.', text)
        self.assertRegex(text, r'- diff of lib/prices\.py \(\d+\)')
        self.assertIn('- rule .agents/rules/money.md', text)

    def test_the_rendered_package_stays_within_max_chars(self):
        whole = len(rp.section(self.root, self.start, self.sha, 60000))
        made = 0
        for size in sorted({*range(1, whole, 60), whole - 1, whole, whole + 1}):
            try:
                text = rp.section(self.root, self.start, self.sha, size)
            except ValueError as error:
                self.assertIn('do not fit in max_chars', str(error))
                self.assertEqual(made, 0)   # only below the size that holds the names
                continue
            made += 1
            self.assertLessEqual(len(text), size)
            self.assertEqual('Too large for this package' in text, size < whole)
        self.assertGreater(made, 1)

    def test_a_symlink_is_not_followed_into_the_prompt(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        secret = Path(outside.name) / 'secret.md'
        for rel, text in (('.agents/rules/leak.md', '---\npaths:\n  - "lib/**"\n---\n\nSECRET\n'),
                          ('docs/agent-memory/leak.md', '# SECRET\n\nStatus: approved\nPaths: lib/**\n'),
                          ('lib/leak.py', 'def SECRET():\n    pass\n\n\nSECRET()\n')):
            with self.subTest(rel=rel):
                secret.write_text(text)
                (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
                (self.root / rel).symlink_to(secret)
                self.sha = self.commit()
                text = self.build()
                self.assertNotIn('SECRET', text)
                self.assertIn('+    return x + 1', text)
                if rel.endswith('.md'):
                    self.assertIn(f'{rel} is or goes through a symlink', text)
                (self.root / rel).unlink()
        # The folder itself, and the list of generated files.
        (self.root / '.agents/rules').rename(Path(outside.name) / 'rules')
        (self.root / '.agents/rules').symlink_to(Path(outside.name) / 'rules')
        state = self.root / '.agents/agent-pack-state.json'
        state.unlink()
        secret.write_text('{"lib/prices.py": "hash"}')
        state.symlink_to(secret)
        self.sha = self.commit()
        text = self.build()
        self.assertNotIn('Rule .agents/rules/', text)
        self.assertIn('.agents/rules is or goes through a symlink', text)
        self.assertIn('Diff of lib/prices.py:', text)

    def test_a_symlink_loop_is_skipped(self):
        for rel in ('lib/loop.py', '.agents/rules/loop.md'):
            (self.root / rel).symlink_to(Path(rel).name)
        self.sha = self.commit()
        text = self.build()
        self.assertIn('.agents/rules/loop.md is or goes through a symlink', text)
        self.assertIn('- `total` (lib/prices.py): app.py:7, late.py:3', text)

    def test_a_rule_with_braces_matches(self):
        self.write('.agents/rules/ts.md', '---\npaths:\n  - "**/*.{ts,tsx}"\n---\n\nNo any.\n')
        self.start = self.commit()
        self.write('web/app.ts', 'x\n')
        self.sha = self.commit()
        self.assertIn('No any.', self.build())
        for glob, rel, expected in (('**/*.{ts,tsx}', 'a/b.tsx', True), ('**/*.{ts,tsx}', 'a.js', False),
                                    ('{src,lib}/**/*.py', 'lib/a/b.py', True), ('{a,b{c,d}}.py', 'bd.py', True),
                                    ('{a,b{c,d}}.py', 'b.py', False), ('a{b', 'a{b', True), ('a}b,c', 'a}b,c', True)):
            with self.subTest(glob=glob, rel=rel):
                self.assertEqual(bool(rp.rule_regex(glob).fullmatch(rel)), expected)

    def called(self, files, changes):
        """The callers' lines after files are committed, then changes (None deletes)."""
        for rel, text in files.items():
            self.write(rel, text)
        self.start = self.commit()
        for rel, text in changes.items():
            if text is None:
                (self.root / rel).unlink()
            else:
                self.write(rel, text)
        self.sha = self.commit()
        return [line for line in self.build().splitlines() if line.startswith('- `')]

    def test_a_caller_belongs_to_the_module_it_imports(self):
        old, new = 'def total():\n    return 1\n', 'def total():\n    return 2\n'
        lines = self.called({
            'a/prices.py': old, 'b/prices.py': old, 'src/pkg/__init__.py': '', 'src/pkg/rates.py': old, 'util/json.py': old,
            'one.py': 'from a.prices import total\ntotal()\n',
            'two.py': 'import b.prices\nb.prices.total()\n',
            'b/near.py': 'from .prices import total\ntotal()\n',
            'b/script.py': 'import prices\nprices.total()\n',
            'tests/test_rates.py': 'from pkg import rates\nrates.total()\n',
            'unclear.py': 'from prices import total\ntotal()\n',
            'library.py': 'import json\njson.total()\n',
        }, {rel: new for rel in ('a/prices.py', 'b/prices.py', 'src/pkg/rates.py', 'util/json.py')})
        self.assertEqual(lines, ['- `total` (a/prices.py): one.py:2',
                                 '- `total` (b/prices.py): b/near.py:2, b/script.py:2, two.py:2',
                                 '- `total` (src/pkg/rates.py): tests/test_rates.py:2'])

    def test_a_shadowed_name_is_no_call(self):
        old, new = 'def total(x):\n    return 1\n', 'def total(x):\n    return 2\n'
        lines = self.called({'m.py': old, 'use.py': '''from m import total


def parameter(total):
    total(1)


def local():
    total = len
    total([])


def inner(x=total(1)):
    def deep():
        return total(2)
    return deep


class Box:
    def total(self):
        return total(3)


[total(4) for total in ()]
[total(5) for x in ()]


def outer():
    total = len

    def again():
        global total
        total(6)
    return again
'''}, {'m.py': new})
        self.assertEqual(lines, ['- `total` (m.py): use.py:13, use.py:15, use.py:21, use.py:25, use.py:33'])

    def test_a_changed_decorator_and_a_deleted_function_keep_their_callers(self):
        lines = self.called({
            'm.py': 'import f\n\n\n@f.before\ndef kept():\n    pass\n\n\ndef next_to():\n    pass\ndef gone():\n    pass\n\n\ngone()\n',
            'old.py': 'def lost():\n    pass\n',
            'use.py': 'import old\nfrom m import gone, kept, next_to\nkept()\ngone()\nnext_to()\nold.lost()\n',
        }, {'m.py': 'import f\n\n\n@f.after\ndef kept():\n    pass\n\n\ndef next_to():\n    pass\n\n\ngone()\n', 'old.py': None})
        self.assertEqual(lines, ['- `gone` (m.py): m.py:13, use.py:4', '- `kept` (m.py): use.py:3', '- `lost` (old.py): use.py:6'])

    def test_a_file_the_parser_gives_up_on_is_skipped(self):
        # total() in it makes it a candidate caller; it is changed as well.
        self.write('deep.py', 'total()\nx = ' + '+'.join(['1'] * 20000) + '\n')
        self.sha = self.commit()
        self.assertIn('- `total` (lib/prices.py): app.py:7, late.py:3', self.build())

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
