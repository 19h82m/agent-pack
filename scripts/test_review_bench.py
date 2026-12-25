"""scripts/review_bench.py: no test calls a model or a client; `run` gets a fake runner."""
import contextlib
import io
import json
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent_runners as ar
import bootstrap
import review_bench as rb

ROOT = Path(__file__).resolve().parents[1]
A, B = 'a' * 9, 'b' * 9


def git(cwd, *args):
    return subprocess.run(['git', '-C', str(cwd), '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def quiet(function, *args):
    """function(*args) and what it printed."""
    with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
        result = function(*args)
    return result, out.getvalue() + err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.root = self.tmp / 'project'
        shutil.copytree(ROOT / 'templates', self.root / 'templates')
        (self.root / 'config').mkdir()
        self.bench = self.root / 'reports/review-benchmark'

    def settings(self, **values):
        (self.root / 'config/review-benchmark.json').write_text(json.dumps(values))

    def verdicts(self, *lines):
        self.bench.mkdir(parents=True, exist_ok=True)
        (self.bench / 'verdicts.txt').write_text(''.join(line + '\n' for line in lines))

    def main(self, *args):
        return quiet(rb.main, [str(arg) for arg in args], self.root)


class ConfigTests(Base):
    def test_the_template_and_the_pack_config_are_the_defaults(self):
        for name in ('templates/review-benchmark.json', 'config/review-benchmark.json'):
            if name.startswith('config/') and not (ROOT / 'ci').is_dir():
                continue  # a project fills its own
            self.assertEqual(json.loads((ROOT / name).read_text()), rb.DEFAULTS, name)

    def test_invalid_settings_are_refused(self):
        for values in ({'unknown': 1}, {'dir': ''}, {'changes': [{'base': 'x'}]}, {'decisions': 'a.md'},
                       {'integration_branch': ''}, {'timeout_seconds': True}, {'hide_names': ['']}):
            self.settings(**values)
            with self.subTest(values=values), self.assertRaises(ValueError):
                rb.load_config(self.root)

    def test_the_config_is_shipped_and_project_owned(self):
        self.assertIn('config/review-benchmark.json', bootstrap.PACK_FILES)
        self.assertIn('config/review-benchmark.json', bootstrap.PROJECT_OWNED)
        self.assertIn('templates/review-benchmark/judge-rules.txt', bootstrap.pack_paths(ROOT))

    def test_init_copies_the_missing_files_only(self):
        self.bench.mkdir(parents=True)
        (self.bench / 'README.md').write_text('own\n')
        self.assertEqual(self.main('init')[0], 0)
        self.assertEqual((self.bench / 'README.md').read_text(), 'own\n')
        self.assertIn('reproduced_high_medium', (self.bench / 'results.csv').read_text())
        self.assertTrue((self.bench / 'judge-rules.txt').is_file())


class CopyTests(Base):
    def setUp(self):
        super().setUp()
        git(self.tmp, 'init', '-q', str(self.root))
        self.commits = []
        for number in range(3):
            (self.root / 'code.txt').write_text(f'{number}\n')
            (self.root / '.claude/agents').mkdir(parents=True, exist_ok=True)
            (self.root / '.claude/agents/ap-reviewer.md').write_text('review\n')
            (self.root / '.codex/agents').mkdir(parents=True, exist_ok=True)
            (self.root / '.codex/agents/ap-reviewer.toml').write_text('developer_instructions = "Look hard."\n')
            git(self.root, 'add', 'code.txt', '.claude', '.codex')
            git(self.root, 'commit', '-qm', f'change {number}')
            self.commits.append(git(self.root, 'rev-parse', 'HEAD'))
        self.calls = []

    def test_the_copy_has_no_later_history(self):
        base, commit, later = self.commits
        work = self.tmp / 'work'
        work.mkdir()
        copy = rb.make_copy(self.root, base, commit, work, 'trunk')
        self.assertEqual(git(copy, 'rev-parse', 'HEAD'), commit)
        self.assertEqual(set(git(copy, 'log', '--all', '--format=%H').split()), {commit, base})
        self.assertNotIn(later, git(copy, 'for-each-ref'))
        self.assertEqual(git(copy, 'for-each-ref', '--format=%(refname) %(objectname)'),
                         f'refs/remotes/origin/trunk {base}')
        self.assertEqual(git(copy, 'remote'), '')
        other = self.tmp / 'other'
        other.mkdir()
        self.assertEqual(git(rb.make_copy(self.root, base, commit, other), 'for-each-ref'), '')

    def fake_run(self, answer='Found a bug.', error=None, is_error=False):
        def run(argv, **kwargs):
            self.calls.append((argv, kwargs))
            if argv[0] == 'codex':
                Path(argv[argv.index('-o') + 1]).write_text(answer)
                stdout = ''
            else:
                stdout = json.dumps({'type': 'result', 'result': answer, 'total_cost_usd': 1.5,
                                     'modelUsage': {'model-x': {}}, 'is_error': is_error})
            return ar.Result(argv, 1 if error else 0, error, stdout, '')
        return run

    def review(self, kind, effort='high', **fake):
        out = self.tmp / 'out'
        with mock.patch.object(ar, 'run', self.fake_run(**fake)), \
                mock.patch.object(tempfile, 'tempdir', str(self.tmp)):
            code, said = self.main('run', kind, self.commits[0], self.commits[1], effort, out)
        return code, said, out / self.commits[1][:9]

    def test_each_kind_gets_its_argument_list_and_review_file(self):
        (self.root / 'config/agents.json').write_text('{"clients": {"codex": {"model": "model-c"}}}')
        base = self.commits[0]
        code, said, folder = self.review('code-review')
        self.assertEqual(code, 0, said)
        argv, kwargs = self.calls[-1]
        self.assertEqual(argv[:3], ['claude', '-p', '/code-review high --include-nits --include-pre-existing '
                                                    f'--max-findings all {base}..HEAD'])
        tools = argv[argv.index('--allowedTools') + 1:]
        self.assertEqual(tools[-1], 'Agent')
        self.assertIn('Bash(git merge-base:*)', tools)
        self.assertFalse([tool for tool in tools if 'grep:' in tool or 'rg:' in tool])
        self.assertIsNone(kwargs['stdin_text'])
        self.assertIn('PATH', kwargs['env_allowlist'])
        self.assertEqual(kwargs['timeout'], 2400)
        self.assertNotEqual(kwargs['cwd'], self.root)
        self.assertEqual((folder / 'code-review-high.md').read_text(), 'Found a bug.\n')
        self.assertIn('$1.5 model-x, 12 characters', said)

        code, said, folder = self.review('subagent:ap-reviewer')
        self.assertEqual(code, 0, said)
        argv, kwargs = self.calls[-1]
        self.assertEqual(argv[:6], ['claude', '-p', '--agent', 'ap-reviewer', '--effort', 'high'])
        self.assertNotIn('Agent', argv)
        self.assertIn(f'Review the range {base}..{self.commits[1]}', kwargs['stdin_text'])
        self.assertIn('change 1', kwargs['stdin_text'])
        self.assertNotIn('change 2', kwargs['stdin_text'])
        self.assertTrue((folder / 'subagent-ap-reviewer-high.md').is_file())

        code, said, folder = self.review('codex:ap-reviewer')
        self.assertEqual(code, 0, said)
        argv, kwargs = self.calls[-1]
        self.assertEqual(argv[:2], ['codex', 'exec'])
        self.assertEqual(argv[argv.index('-s') + 1], 'read-only')
        for part in ('--no-subagents', '--ignore-rules', 'developer_instructions="Look hard."',
                     'model_reasoning_effort=high'):
            self.assertIn(part, argv)
        self.assertEqual(argv[argv.index('-m') + 1], 'model-c')
        self.assertEqual(argv[-1], '-')
        self.assertIn('Review the range', kwargs['stdin_text'])
        self.assertIn('subscription', said)
        self.assertTrue((folder / 'codex-ap-reviewer-high.md').is_file())

    def test_a_failed_review_leaves_no_review_file(self):
        for kind, fake in (('code-review', {'error': 'limit'}), ('code-review', {'is_error': True}),
                           ('codex:ap-reviewer', {'error': 'nonzero'}), ('subagent:ap-reviewer', {'answer': ''})):
            with self.subTest(kind=kind, fake=fake):
                code, _, folder = self.review(kind, **fake)
                self.assertEqual(code, 1)
                self.assertEqual(list(folder.glob('*.md')), [])

    def test_bad_arguments_fail_before_a_client_starts(self):
        base, commit = self.commits[:2]
        inside = self.root / 'out'
        linked = self.tmp / 'linked'
        git(self.root, 'worktree', 'add', '-q', '--detach', str(linked))
        for args in (('gemini', base, commit, 'high', self.tmp / 'out'),
                     ('subagent:../x', base, commit, 'high', self.tmp / 'out'),
                     ('subagent:none', base, commit, 'high', self.tmp / 'out'),
                     ('codex:ap-reviewer', base, commit, 'max', self.tmp / 'out'),
                     ('code-review', base, commit, 'high', 'relative'),
                     ('code-review', base, commit, 'high', inside),
                     ('code-review', base, commit, 'high', linked / 'out'),
                     ('code-review', 'nothing', commit, 'high', self.tmp / 'out')):
            with self.subTest(args=args), mock.patch.object(ar, 'run', self.fake_run()), \
                    mock.patch.object(tempfile, 'tempdir', str(self.tmp)):
                self.assertEqual(self.main('run', *args)[0], 2)
        self.assertEqual(self.calls, [])


class BlindTests(Base):
    def setUp(self):
        super().setUp()
        self.out = self.tmp / 'out'
        for commit, names in ((A, ('code-review-high', 'codex-rev-low')), (B, ('code-review-high',))):
            (self.out / commit).mkdir(parents=True)
            for name in names:
                (self.out / commit / f'{name}.md').write_text(
                    f'<!-- model gpt-9 -->\n{name}: Codex, Claude Code, Opus, gpt-6.2-sol and Zorgbot found it.\n')
        self.verdicts(f'{A} | lost row, x.py | REAL | HIGH | old@d', f'{B} | other | REAL | LOW | old@d | t.py')

    def test_names_are_hidden_and_the_key_is_outside(self):
        self.settings(hide_names=['Zorgbot'], project='an invoice tool', decisions=['docs/DECIDED.md'])
        judge = self.tmp / 'judge'
        self.assertEqual(self.main('blind', self.out, judge, '--seed', 1)[0], 0)
        key = json.loads((self.tmp / 'judge-key.json').read_text())
        self.assertEqual(sorted(key[A].values()), ['code-review-high', 'codex-rev-low'])
        self.assertEqual(sorted(key[A]), ['A', 'B'])
        self.assertFalse(list(judge.glob('*key*')))
        text = (judge / f'{A}-A.md').read_text()
        self.assertEqual(text.split(': ', 1)[1], 'reviewer, reviewer, reviewer, reviewer and reviewer found it.\n')
        self.assertNotIn('gpt-9', text)
        self.assertEqual((judge / f'{A}-known.md').read_text(), 'K1 | lost row, x.py | REAL | HIGH\n')
        rules = (judge / 'judge-rules.txt').read_text()
        self.assertIn(f'{self.root} (an invoice tool).', rules)
        self.assertIn('documented decision in docs/DECIDED.md says', rules)
        self.assertNotIn('STILL OPEN', rules)
        self.assertNotRegex(rules, r'\{\w+\}')
        self.assertEqual(self.main('blind', self.out, judge)[0], 2)  # JUDGE exists

    def test_the_integration_rule_and_the_projects_own_rules(self):
        self.settings(integration_branch='trunk')
        self.assertIn('still in origin/trunk with STILL OPEN', rb.judge_rules(self.root, rb.load_config(self.root)))
        (self.bench / 'judge-rules.txt').write_text('own rules of {repository}\n')
        self.assertEqual(rb.judge_rules(self.root, rb.load_config(self.root)), f'own rules of {self.root}\n')

    def test_the_shuffle_is_seeded(self):
        keys = []
        for number, seed in enumerate((3, 3)):
            rb.blind(self.root, self.out, self.tmp / f'j{number}', random.Random(seed))
            keys.append((self.tmp / f'j{number}-key.json').read_text())
        self.assertEqual(*keys)


class CountTests(Base):
    def setUp(self):
        super().setUp()
        self.verdicts(f'{A} | first | REAL | HIGH | one@d', f'{A} | second | UNSURE | - | two@d',
                      f'{B} | third | REAL | MEDIUM | two@d')
        self.key = self.tmp / 'key.json'
        self.key.write_text(json.dumps({A: {'A': 'one', 'B': 'two'}}))
        self.answers = self.tmp / 'answers.txt'

    def merge(self, text, *flags):
        self.answers.write_text(text)
        return self.main('merge', self.answers, self.key, 'r2', *flags)

    def rows(self):
        return (self.bench / 'verdicts.txt').read_text().splitlines()

    def test_merge_known_new_and_changed_lines(self):
        answers = (f'A few words first.\n{A} | K1 | REAL | HIGH | B | same, x.py:1\n'
                   f'{A} | K2 | REAL | LOW | A, B | CHANGED x.py:2\n'
                   f'{A} | NEW off by one, y.py | WRONG | - | A | y.py:3\n')
        before = self.rows()
        code, said = self.merge(answers)
        self.assertEqual(code, 0, said)
        self.assertIn(f"CHANGED {A} K2 ['UNSURE', '-'] -> REAL LOW", said)
        self.assertIn(f'NEW {A} WRONG - off by one, y.py', said)
        self.assertEqual(self.rows(), before)  # no --write
        self.assertIn('written', self.merge(answers, '--write')[1])
        self.assertEqual(self.rows(), [
            f'{A} | first | REAL | HIGH | one@d, two@r2 | -',
            f'{A} | second | REAL | LOW | one@r2, two@d, two@r2 | -',
            f'{B} | third | REAL | MEDIUM | two@d | -',
            f'{A} | off by one, y.py | WRONG | - | one@r2 | -'])

    def test_an_unread_line_stops_the_write(self):
        before = self.rows()
        for line in (f'{A} | K1 | MAYBE | HIGH | A | r', f'{A} | K9 | REAL | HIGH | A | r',
                     f'{A} | K0 | REAL | HIGH | A | r', f'{A} | K1 | REAL | HIGH | Z | r',
                     f'{B} | K1 | REAL | HIGH | A | r'):
            with self.subTest(line=line):
                code, said = self.merge(f'{A} | NEW fine | REAL | LOW | A | r\n{line}\n', '--write')
                self.assertEqual(code, 1)
                self.assertIn('UNREAD', said)
                self.assertEqual(self.rows(), before)

    def test_show_counts_and_reproduced_is_counted(self):
        code, said = self.main('reproduced', A, 1, 'tests/test_x.py')
        self.assertEqual(code, 0, said)
        self.assertEqual(self.rows()[0], f'{A} | first | REAL | HIGH | one@d | tests/test_x.py')
        said = self.main('show')[1].splitlines()
        self.assertEqual(said[0], 'known high or medium 2, high 1, reproduced 1')
        self.assertEqual(said[1].split(), ['review', 'found', 'reproduced', 'high', 'low', 'wrong', 'unsure'])
        self.assertEqual([line.split() for line in said[2:]],
                         [['one@d', '1', '1', '1', '0', '0', '0'], ['two@d', '1', '0', '0', '0', '0', '1']])
        self.assertEqual(self.main('show', B + 'ffff')[1].splitlines()[0],
                         'known high or medium 1, high 0, reproduced 0')
        self.assertEqual(self.main('reproduced', A, 1, '-')[0], 0)
        self.assertIn('reproduced 0', self.main('show')[1])

    def test_reproduced_refuses_a_wrong_number_or_reference(self):
        before = self.rows()
        for args in ((A, 0, 'x'), (A, 3, 'x'), ('c' * 9, 1, 'x'), (A, 1, 'a | b'), (A, 1, ''), (A, 1, 'a\nb')):
            with self.subTest(args=args):
                self.assertEqual(self.main('reproduced', *args)[0], 2)
        self.assertEqual(self.rows(), before)

    def test_show_without_verdicts(self):
        (self.bench / 'verdicts.txt').unlink()
        self.assertIn('known high or medium 0', self.main('show')[1])


if __name__ == '__main__':
    unittest.main()
