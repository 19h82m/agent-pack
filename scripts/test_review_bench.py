"""scripts/review_bench.py: no test calls a model or a client; `run` gets a fake runner."""
import contextlib
import hashlib
import io
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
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
        self.used = {'client': 'x', 'windows': [], 'error': None}
        patch = mock.patch.object(rb.usage_windows, 'read', side_effect=lambda client: self.used)
        self.windows = patch.start()
        self.addCleanup(patch.stop)
        version = mock.patch.object(rb, 'client_version', return_value='client 1.2')  # no test starts a client
        version.start()
        self.addCleanup(version.stop)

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
        # The shipped docs/configuration.md, the folder's README and the tool itself point to the method.
        self.assertIn('docs/review-benchmark.md', bootstrap.PACK_FILES)
        self.assertNotIn('docs/review-benchmark.md', bootstrap.PROJECT_OWNED)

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
                if answer is not None:
                    Path(argv[argv.index('-o') + 1]).write_text(answer)
                stdout = ''
            else:
                stdout = json.dumps({'type': 'result', 'result': answer, 'total_cost_usd': 1.5,
                                     'usage': {'input_tokens': 10, 'output_tokens': 2},
                                     'modelUsage': {'model-x': {}}, 'is_error': is_error})
            return ar.Result(argv, 1 if error else 0, error, stdout, '')
        return run

    def review(self, kind, effort='high', extra=(), **fake):
        out = self.tmp / 'out'
        with mock.patch.object(ar, 'run', self.fake_run(**fake)), \
                mock.patch.object(tempfile, 'tempdir', str(self.tmp)):
            code, said = self.main('run', kind, self.commits[0], self.commits[1], effort, out, *extra)
        return code, said, out / self.commits[1][:9]

    def test_sigterm_stops_the_client_and_removes_the_copy(self):
        self._assert_signal_stops_the_client_and_removes_the_copy(signal.SIGTERM)

    def test_sighup_stops_the_client_and_removes_the_copy(self):
        if not hasattr(signal, 'SIGHUP'):
            self.skipTest('SIGHUP is not available on this platform')
        self._assert_signal_stops_the_client_and_removes_the_copy(signal.SIGHUP)

    def test_nohup_ignored_sighup_lets_the_review_finish(self):
        if not hasattr(signal, 'SIGHUP'):
            self.skipTest('SIGHUP is not available on this platform')
        folder, temp, started = self.tmp / 'bin', self.tmp / 'temp', self.tmp / 'started'
        folder.mkdir()
        temp.mkdir()
        answer = json.dumps({'type': 'result', 'result': 'Found a bug.', 'total_cost_usd': 1.5,
                             'usage': {'input_tokens': 10, 'output_tokens': 2},
                             'modelUsage': {'model-x': {}}, 'is_error': False})
        (folder / 'claude').write_text(
            f'#!/bin/sh\n[ "$1" = --version ] && exit 0\n'
            f'echo 1 > {started}\n'
            f'kill -HUP $PPID\n'
            f'sleep 0.2\n'
            f"printf '%s\\n' '{answer}'\n"
        )
        (folder / 'claude').chmod(0o755)
        code = ('import signal, sys; from pathlib import Path; import review_bench as rb; '
                'signal.signal(signal.SIGHUP, signal.SIG_IGN); '
                'sys.exit(rb.main(sys.argv[2:], Path(sys.argv[1])))')
        process = subprocess.Popen([sys.executable, '-B', '-c', code, str(self.root), 'run', 'code-review', self.commits[0],
                                    self.commits[1], 'high', str(self.tmp / 'out'), '--over-cap'], cwd=ROOT / 'scripts',
                                   env={**os.environ, 'PATH': f"{folder}:{os.environ['PATH']}", 'TMPDIR': str(temp)},
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = process.communicate(timeout=15)
        self.assertEqual(process.returncode, 0, out + err)
        self.assertTrue(started.exists())
        self.assertTrue((self.tmp / 'out' / self.commits[1][:9] / 'code-review-high.md').is_file())

    def _assert_signal_stops_the_client_and_removes_the_copy(self, sig):
        folder, temp, started = self.tmp / 'bin', self.tmp / 'temp', self.tmp / 'started'
        folder.mkdir()
        temp.mkdir()
        (folder / 'claude').write_text(f'#!/bin/sh\n[ "$1" = --version ] && exit 0\necho $$ > {started}.new\n'
                                       f'mv {started}.new {started}\nsleep 60\n')
        (folder / 'claude').chmod(0o755)
        code = ('import signal, sys; from pathlib import Path; import review_bench as rb; '
                'signal.signal(signal.SIGHUP, signal.SIG_DFL); '
                'sys.exit(rb.main(sys.argv[2:], Path(sys.argv[1])))')
        process = subprocess.Popen([sys.executable, '-B', '-c', code, str(self.root), 'run', 'code-review', self.commits[0],
                                    self.commits[1], 'high', str(self.tmp / 'out'), '--over-cap'], cwd=ROOT / 'scripts',
                                   env={**os.environ, 'PATH': f"{folder}:{os.environ['PATH']}", 'TMPDIR': str(temp)},
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(process.kill)
        end = time.monotonic() + 20
        while not started.exists() and process.poll() is None and time.monotonic() < end:
            time.sleep(0.05)
        self.assertTrue(started.exists(), 'the client did not start')
        self.assertEqual(len(list(temp.glob('review-bench-*/copy'))), 1)
        process.send_signal(sig)
        _, err = process.communicate(timeout=15)   # less than the client's sleep
        self.assertEqual(process.returncode, 130, err)
        self.assertIn('interrupted', err)
        end = time.monotonic() + 10
        with self.assertRaises(ProcessLookupError):   # init may take a moment to reap the killed sleep
            while time.monotonic() < end:
                os.killpg(int(started.read_text()), 0)
                time.sleep(0.05)
        self.assertEqual(list(temp.glob('review-bench-*')), [])

    def test_code_review_takes_a_model_which_names_its_file_and_record(self):
        code, said, folder = self.review('code-review', extra=('--model', 'claude-opus-5-6'))
        self.assertEqual(code, 0, said)
        argv = self.calls[-1][0]
        self.assertEqual(argv[argv.index('--model') + 1], 'claude-opus-5-6')
        self.assertTrue((folder / 'code-review-high-claude-opus-5-6.md').is_file())
        record = json.loads((folder / 'code-review-high-claude-opus-5-6.json').read_text())
        self.assertEqual(record['model_asked'], 'claude-opus-5-6')
        self.assertNotIn('model_asked', record['unknown'])
        for kind, model in (('subagent:ap-reviewer', 'opus'), ('codex:ap-reviewer', 'x'), ('code-review', '../x')):
            with self.subTest(kind=kind, model=model):
                before = len(self.calls)
                code, said, _ = self.review(kind, extra=('--model', model))
                self.assertEqual((code, len(self.calls)), (2, before), said)
                self.assertIn('--model', said)

    def test_each_kind_gets_its_argument_list_and_review_file(self):
        (self.root / 'config/agents.json').write_text('{"clients": {"codex": {"model": "model-c"}}}')
        base = self.commits[0]
        code, said, folder = self.review('code-review')
        self.assertEqual(code, 0, said)
        argv, kwargs = self.calls[-1]
        self.assertEqual(argv[:3], ['claude', '-p', '/code-review high --include-nits --include-pre-existing '
                                                    f'--max-findings all {base}..HEAD'])
        # Everything a review may do, spelled out: a wider mode or one more tool must fail here.
        read_only = ['Read', 'Grep', 'Glob', 'Bash(git diff:*)', 'Bash(git log:*)', 'Bash(git show:*)',
                     'Bash(git status:*)', 'Bash(git blame:*)', 'Bash(git merge-base:*)', 'Bash(git rev-parse:*)']
        self.assertEqual(argv[3:], ['--output-format', 'json', '--permission-mode', 'dontAsk', '--allowedTools',
                                    *read_only, 'Agent'])
        self.assertIsNone(kwargs['stdin_text'])
        self.assertIn('PATH', kwargs['env_allowlist'])
        self.assertEqual(kwargs['timeout'], 2400)
        self.assertNotEqual(kwargs['cwd'], self.root)
        self.assertEqual((folder / 'code-review-high.md').read_text(), 'Found a bug.\n')
        self.assertIn('$1.5 model-x, 12 characters', said)

        code, said, folder = self.review('subagent:ap-reviewer')
        self.assertEqual(code, 0, said)
        argv, kwargs = self.calls[-1]
        self.assertEqual(argv, ['claude', '-p', '--agent', 'ap-reviewer', '--effort', 'high', '--output-format', 'json',
                                '--permission-mode', 'dontAsk', '--allowedTools', *read_only])
        self.assertIn(f'Review the range {base}..{self.commits[1]}', kwargs['stdin_text'])
        self.assertIn('change 1', kwargs['stdin_text'])
        self.assertNotIn('change 2', kwargs['stdin_text'])
        self.assertTrue((folder / 'subagent-ap-reviewer-high.md').is_file())

        code, said, folder = self.review('codex:ap-reviewer')
        self.assertEqual(code, 0, said)
        argv, kwargs = self.calls[-1]
        self.assertEqual(argv[:2], ['codex', 'exec'])
        self.assertEqual(argv[argv.index('-s') + 1], 'read-only')
        self.assertEqual(argv[argv.index('--web-search') + 1], 'disabled')
        for part in ('--no-subagents', '--ignore-rules', 'developer_instructions="Look hard."',
                     'model_reasoning_effort=high'):
            self.assertIn(part, argv)
        self.assertEqual(argv[argv.index('-m') + 1], 'model-c')
        self.assertEqual(argv[-1], '-')
        self.assertIn('Review the range', kwargs['stdin_text'])
        self.assertIn('subscription', said)
        self.assertTrue((folder / 'codex-ap-reviewer-high.md').is_file())

    def test_current_reviews_with_the_definition_of_the_repository_not_of_the_commit(self):
        # Uncommitted in the repository, as a line under test is; the commits hold 'review' and "Look hard."
        (self.root / '.claude/agents/ap-reviewer.md').write_text('review harder\n')
        (self.root / '.claude/agents/new.md').write_text('a new reviewer\n')
        (self.root / '.codex/agents/ap-reviewer.toml').write_text('developer_instructions = "Look harder."\n')

        code, said, folder = self.review('subagent:ap-reviewer', extra=('--current', 'line1'))
        self.assertEqual(code, 0, said)
        argv, kwargs = self.calls[-1]
        self.assertEqual(argv[:6], ['claude', '-p', '--agent', 'ap-reviewer', '--effort', 'high'])
        copy = Path(kwargs['cwd'])
        self.assertEqual((copy / '.claude/agents/ap-reviewer.md').read_text(), 'review harder\n')
        # The reviewer must not meet its own instructions as an uncommitted change of the reviewed commit.
        self.assertEqual(git(copy, 'status', '--porcelain'), '')
        self.assertEqual(git(copy, 'diff', '--stat'), '')
        self.assertEqual((folder / 'subagent-ap-reviewer-high-line1.md').read_text(), 'Found a bug.\n')
        self.assertFalse((folder / 'subagent-ap-reviewer-high.md').exists())
        self.assertIn('current line1', said)

        code, said, folder = self.review('subagent:new', extra=('--current', 'line1'))   # no commit holds it
        self.assertEqual(code, 0, said)
        copy = Path(self.calls[-1][1]['cwd'])
        self.assertEqual((copy / '.claude/agents/new.md').read_text(), 'a new reviewer\n')
        self.assertEqual(git(copy, 'status', '--porcelain'), '')

        code, said, folder = self.review('codex:ap-reviewer', extra=('--current', 'line1'))
        self.assertEqual(code, 0, said)
        argv, kwargs = self.calls[-1]
        self.assertIn('developer_instructions="Look harder."', argv)
        self.assertEqual(git(kwargs['cwd'], 'status', '--porcelain'), '')
        self.assertTrue((folder / 'codex-ap-reviewer-high-line1.md').is_file())

        # Without --current the reviewed commit's definitions are used, whatever the repository holds now.
        code, said, folder = self.review('subagent:ap-reviewer')
        self.assertEqual(code, 0, said)
        self.assertEqual((Path(self.calls[-1][1]['cwd']) / '.claude/agents/ap-reviewer.md').read_text(), 'review\n')
        code, said, folder = self.review('codex:ap-reviewer')
        self.assertEqual(code, 0, said)
        self.assertIn('developer_instructions="Look hard."', self.calls[-1][0])

    def test_a_codex_review_runs_on_the_model_of_its_definition(self):
        (self.root / '.codex/agents/ap-reviewer.toml').write_text('model = "model-d"\ndeveloper_instructions = "Look."\n')
        for label, values, model in (('line1', {}, 'model-d'), ('line2', {'codex_model': 'model-e'}, 'model-e')):
            self.settings(**values)
            with self.subTest(model=model):
                code, said, folder = self.review('codex:ap-reviewer', extra=('--current', label))
                self.assertEqual(code, 0, said)
                argv = self.calls[-1][0]
                self.assertEqual(argv[argv.index('-m') + 1], model)
                self.assertEqual(self.records(folder)[f'codex-ap-reviewer-high-{label}.json']['model_asked'], model)

    def test_current_is_refused_without_a_definition_or_with_a_bad_label(self):
        (self.root / '.claude/agents/ap-reviewer.md').unlink()   # the commits hold it, the repository no longer
        for kind, label in (('code-review', 'line1'),             # Claude Code's own command has no definition here
                            ('subagent:ap-reviewer', 'line1'),
                            ('codex:none', 'line1'),
                            ('codex:ap-reviewer', 'a/b'),
                            ('codex:ap-reviewer', ''),
                            # subagent:x at high with the label high and subagent:x-high at high: one file name
                            ('codex:ap-reviewer', 'high'),
                            ('codex:ap-reviewer', 'a-high')):
            with self.subTest(kind=kind, label=label):
                code, said, folder = self.review(kind, extra=('--current', label))
                self.assertEqual(code, 2, said)
        self.assertEqual(self.calls, [])

    def test_current_writes_only_the_definition_of_the_copy_and_hides_it(self):
        outside = self.tmp / 'outside'
        outside.mkdir()
        (outside / 'ap-reviewer.md').write_text('mine\n')
        source = self.tmp / 'source.md'
        source.write_text('review harder\n')
        for name, link, target in (('a linked file', '.claude/agents/ap-reviewer.md', outside / 'ap-reviewer.md'),
                                   ('a linked folder', '.claude/agents', outside)):
            copy = self.tmp / name
            git(self.tmp, 'init', '-q', str(copy))
            (copy / link).parent.mkdir(parents=True, exist_ok=True)
            (copy / link).symlink_to(target)
            git(copy, 'add', '.claude')
            git(copy, 'commit', '-qm', 'linked')
            with self.subTest(name), self.assertRaisesRegex(ValueError, 'is a link'):
                rb.use_current(copy, source, '.claude/agents/ap-reviewer.md')
            self.assertEqual((outside / 'ap-reviewer.md').read_text(), 'mine\n')
        # A "!" rule of the commit's own .gitignore outranks .git/info/exclude, so a new definition would show.
        copy = self.tmp / 'not ignored'
        git(self.tmp, 'init', '-q', str(copy))
        (copy / '.gitignore').write_text('*.md\n!/.claude/agents/*.md\n')
        git(copy, 'add', '.gitignore')
        git(copy, 'commit', '-qm', 'rules')
        git(copy, 'config', 'status.showUntrackedFiles', 'no')   # the check must not depend on it
        with self.assertRaisesRegex(ValueError, 'shows in git status'):
            rb.use_current(copy, source, '.claude/agents/new.md')

    def test_a_failed_review_leaves_no_review_file(self):
        for kind, fake in (('code-review', {'error': 'limit'}), ('code-review', {'is_error': True}),
                           ('codex:ap-reviewer', {'error': 'nonzero'}), ('subagent:ap-reviewer', {'answer': ''}),
                           ('codex:ap-reviewer', {'answer': None})):   # exit 0 and no answer file
            with self.subTest(kind=kind, fake=fake):
                # The review of an earlier run of this cell must not pass for this one's.
                earlier = self.tmp / 'out' / self.commits[1][:9] / f"{kind.replace(':', '-')}-high.md"
                earlier.parent.mkdir(parents=True, exist_ok=True)
                earlier.write_text('An earlier answer.\n')
                code, _, folder = self.review(kind, **fake)
                self.assertEqual(code, 1)
                self.assertEqual(list(folder.glob('*.md')), [])

    def records(self, folder):
        return {path.name: json.loads(path.read_text()) for path in folder.glob('*.json')}

    def test_every_attempt_leaves_a_record(self):
        (self.root / '.claude/agents/ap-reviewer.md').write_text('---\nname: x\nmodel: "opus"\n---\nmodel: no\n')
        for fake in ({'error': 'timeout'}, {'error': 'limit'}, {'is_error': True}, {}):
            _, _, folder = self.review('subagent:ap-reviewer', extra=('--current', 'now'), **fake)
        found, stem = self.records(folder), 'subagent-ap-reviewer-high-now'
        self.assertEqual({name: record['error'] for name, record in found.items()},
                         {f'{stem}.json': 'timeout', f'{stem}~2.json': 'limit', f'{stem}~3.json': 'nonzero',
                          f'{stem}~4.json': None})
        last = found[f'{stem}~4.json']
        definition = (self.root / '.claude/agents/ap-reviewer.md').read_bytes()
        for name, value in {'schema_version': 1, 'kind': 'subagent:ap-reviewer', 'label': 'now', 'base': self.commits[0],
                            'commit': self.commits[1], 'checkout_commit': self.commits[2], 'effort_asked': 'high',
                            'model_asked': 'opus', 'model_reported': 'model-x', 'client_version': 'client 1.2',
                            'definition_sha256': hashlib.sha256(definition).hexdigest(), 'cost_usd': 1.5,
                            'tokens': 12, 'billing': 'subscription', 'exit_code': 0, 'review_characters': 12,
                            'unknown': {}}.items():
            self.assertEqual(last[name], value, name)
        self.assertEqual(found[f'{stem}.json']['review_characters'], 0)

    def test_a_record_says_why_a_value_is_unknown(self):
        self.settings(usage_cap_percent=None)
        _, _, folder = self.review('codex:ap-reviewer')
        record = self.records(folder)['codex-ap-reviewer-high.json']
        self.assertEqual(set(record['unknown']),
                         {'model_reported', 'tokens', 'cost_usd', 'billing'})
        self.assertTrue(all(record['unknown'].values()))
        self.assertTrue(all(record[name] is None for name in record['unknown']))
        # The definition of the commit has no frontmatter, and a "model:" in the text of one is no setting.
        (self.root / '.claude/agents/ap-reviewer.md').write_text('---\nname: x\n---\nmodel: opus\n')
        for extra, name in (((), 'high'), (('--current', 'now'), 'high-now')):
            _, _, folder = self.review('subagent:ap-reviewer', extra=extra)
            self.assertIsNone(self.records(folder)[f'subagent-ap-reviewer-{name}.json']['model_asked'])
        _, _, folder = self.review('code-review')
        self.assertEqual(set(self.records(folder)['code-review-high.json']['unknown']),
                         {'model_asked', 'definition_sha256', 'billing'})

    def test_a_record_holds_no_path_prompt_or_variable(self):
        (self.root / 'config/cross-check.json').write_text('{"env_allowlist": ["PATH", "CODEX_API_KEY"]}')
        with mock.patch.dict(os.environ, {'CODEX_API_KEY': 'variable-value'}):
            _, _, folder = self.review('codex:ap-reviewer', answer='The answer.')
        text = (folder / 'codex-ap-reviewer-high.json').read_text()
        for secret in ('variable-value', str(self.tmp), str(Path.home()), 'Look hard', 'Review the range', 'The answer'):
            self.assertNotIn(secret, text)
        self.assertEqual(json.loads(text)['billing'], 'api')

    def test_a_record_names_the_checkout_the_run_began_on(self):
        answer = self.fake_run()

        def run(argv, **kwargs):
            git(self.root, 'commit', '-q', '--allow-empty', '-m', 'made during the review')
            return answer(argv, **kwargs)
        with mock.patch.object(self, 'fake_run', return_value=run):
            _, _, folder = self.review('code-review')
        self.assertEqual(self.records(folder)['code-review-high.json']['checkout_commit'], self.commits[2])

    def test_a_client_that_is_not_there_leaves_no_record(self):
        _, _, folder = self.review('code-review', error='missing_cli')
        self.assertEqual(self.records(folder), {})

    def test_git_ignores_the_caller_s_git_variables(self):
        with mock.patch.dict(os.environ, {'GIT_DIR': str(self.tmp / 'nowhere'), 'GIT_WORK_TREE': str(self.tmp)}):
            self.assertEqual(rb.commit_of(self.root, 'HEAD'), self.commits[2])

    def test_a_client_over_the_cap_starts_no_review(self):
        def used(percent):
            return {'client': 'codex', 'error': None, 'windows': [
                {'window': '5h', 'scope': '', 'used_percent': percent, 'resets_at': None}]}
        for found, said_why in ((used(80), '5h is 80% used, the cap is 80%'),
                                ({'client': 'codex', 'windows': [], 'error': 'gone'}, 'usage windows unknown (gone)')):
            with self.subTest(found=found):
                self.used = found
                code, said, _ = self.review('codex:ap-reviewer')
                self.assertEqual((code, self.calls), (2, []))
                self.assertIn(said_why, said)
        self.windows.assert_called_with('codex')
        self.assertEqual(self.review('codex:ap-reviewer', extra=('--over-cap',))[0], 0)
        self.used = used(79)
        self.assertEqual(self.review('codex:ap-reviewer')[0], 0)
        self.windows.reset_mock()
        self.settings(usage_cap_percent=None)
        self.assertEqual(self.review('codex:ap-reviewer')[0], 0)
        self.windows.assert_not_called()

    def test_bad_arguments_fail_before_a_client_starts(self):
        base, commit = self.commits[:2]
        inside = self.root / 'out'
        linked = self.tmp / 'linked'
        git(self.root, 'worktree', 'add', '-q', '--detach', str(linked))
        link = self.tmp / 'linked-out'
        link.mkdir()
        (link / commit[:9]).symlink_to(self.root, target_is_directory=True)
        for args in (('gemini', base, commit, 'high', self.tmp / 'out'),
                     ('code-review', base, commit, 'high', link),          # OUT/<commit> leads into the repository
                     ('code-review', self.commits[2], commit, 'high', self.tmp / 'out'),   # a base after the commit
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
        with mock.patch.object(ar, 'run', self.fake_run()), mock.patch.object(tempfile, 'tempdir', str(self.root)):
            code, said = self.main('run', 'code-review', base, commit, 'high', self.tmp / 'out')
        self.assertEqual(code, 2)
        self.assertIn('the temporary folder must be outside the repository', said)
        self.assertEqual(self.calls, [])
        self.assertEqual(list(self.root.glob('review-bench-*')), [])   # no copy was made there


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
        self.assertNotIn('<!--', text)   # the header that names the model
        self.assertEqual((judge / f'{A}-known.md').read_text(), 'K1 | lost row, x.py | REAL | HIGH\n')
        rules = (judge / 'judge-rules.txt').read_text()
        self.assertIn(f'{self.root} (an invoice tool).', rules)
        self.assertIn('documented decision in docs/DECIDED.md says', rules)
        self.assertNotIn('STILL OPEN', rules)
        self.assertNotRegex(rules, r'\{\w+\}')
        self.assertEqual(self.main('blind', self.out, judge)[0], 2)  # JUDGE exists
        # A key without its folder belongs to an earlier run; its answers are still to be merged with it.
        judge.rename(self.tmp / 'moved')
        before = (self.tmp / 'judge-key.json').read_text()
        self.assertEqual(self.main('blind', self.out, judge, '--seed', 2)[0], 2)
        self.assertEqual(((self.tmp / 'judge-key.json').read_text(), judge.exists()), (before, False))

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

        class Reversed(random.Random):
            def shuffle(self, x):
                x.reverse()
        rb.blind(self.root, self.out, self.tmp / 'j2', Reversed())
        # The letters follow the shuffle, not the file names.
        self.assertEqual(json.loads((self.tmp / 'j2-key.json').read_text())[A],
                         {'A': 'codex-rev-low', 'B': 'code-review-high'})

    def blinded(self, text):
        out = self.tmp / 'one'
        (out / A).mkdir(parents=True)
        (out / A / 'r.md').write_text(text)
        rb.blind(self.root, out, self.tmp / 'one-judge', random.Random(1))
        return (self.tmp / 'one-judge' / f'{A}-A.md').read_text()

    def test_paths_and_quoted_comments_stay_readable(self):
        # The judge opens the paths a finding names, and a finding may quote a comment marker.
        review = ('<!-- review by codex, model gpt-9 -->\n\n'
                  '1. `.claude/agents/x.md:3`, CLAUDE.md, .codex/config.toml:1 and docs/claude/x.md disagree.\n'
                  '2. sync drops the `<!-- BEGIN` marker.\n3. HIGH: rows are lost.\n4. the `-->` end crashes it.\n'
                  '5. scripts/claude_hooks.py and claude_argv keep their names.\n')
        self.assertEqual(self.blinded(review), review.split('\n\n', 1)[1])

    def test_vendors_and_versions_are_hidden(self):
        text = self.blinded('By ChatGPT (OpenAI), GPT 6.2, Anthropic, Opus 5.6, claude-fable-5-2 and Gemini-3.5-pro. '
                            'Codex.\nSonnet 5 agrees with haiku-5.5.\n')
        self.assertEqual(text, 'By reviewer (reviewer), reviewer, reviewer, reviewer, reviewer-reviewer and reviewer. '
                               'reviewer.\nreviewer agrees with reviewer.\n')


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
        self.assertIn(f'NEW {A} WRONG - off by one, y.py | y.py:3', said)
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
                     f'{B} | K1 | REAL | HIGH | A | r',
                     # An answer in another layout is unread, never skipped as prose.
                     f'{A[:8]} | K1 | REAL | HIGH | A | r', f'- {A} | NEW bug | REAL | HIGH | A | r',
                     f'`{A} | NEW bug | REAL | HIGH | A | r`', f'| {A} | NEW bug | REAL | HIGH | A | r |',
                     f'**{A}** | NEW bug | REAL | HIGH | A | r', f'{A}|NEW bug|REAL|HIGH|A|r',
                     'K1 | REAL | HIGH | A | r',
                     f'{A} | NEW a | b | REAL | HIGH | A | r',      # " | " inside the defect
                     f'{A} | K1, K2 | REAL | HIGH | A | r',          # the second number would be lost
                     f'{A} | NEW bug | REAL | - | A | r',            # show counts it in no column
                     f'{A} | NEW FIRST | REAL | HIGH | A | r',       # known already
                     f'{A} | NEW fine | REAL | LOW | B | again',     # twice in one file
                     f'{A} | K3 | REAL | LOW | B | the NEW line above has no K number yet'):
            with self.subTest(line=line):
                code, said = self.merge(f'{A} | NEW fine | REAL | LOW | A | r\n{line}\n', '--write')
                self.assertEqual(code, 1)
                self.assertIn('UNREAD', said)
                self.assertEqual(self.rows(), before)

    def test_prose_and_a_full_hash_are_read(self):
        answers = (f'The pattern a | b is fine.\n{A}{"a" * 31} | K1 | REAL | HIGH | B | x.py:1\n'
                   'Nothing else worth knowing.\n')
        code, said = self.merge(answers, '--write')
        self.assertEqual(code, 0, said)
        self.assertEqual(self.rows()[0], f'{A} | first | REAL | HIGH | one@d, two@r2 | -')
        # The same answers again add nothing; a second write of NEW lines is refused.
        new = f'{A} | NEW fine | REAL | LOW | A | r\n'
        self.assertEqual(self.merge(new, '--write')[0], 0)
        before = self.rows()
        code, said = self.merge(new, '--write')
        self.assertEqual((code, self.rows()), (1, before))
        self.assertIn('UNREAD (this change has a defect with the same text)', said)

    def test_run_is_one_plain_word(self):
        before = self.rows()
        for run in ('a | b', 'a, b', ''):
            self.answers.write_text(f'{A} | K1 | REAL | HIGH | B | r\n')
            with self.subTest(run=run):
                self.assertEqual(self.main('merge', self.answers, self.key, run, '--write')[0], 2)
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
        self.assertEqual(self.main('show', B[:7])[1].splitlines()[0],     # git's usual short form
                         'known high or medium 1, high 0, reproduced 0')
        code, said = self.main('show', A, 'c' * 9)                        # zeros would read as a result
        self.assertEqual(code, 2)
        self.assertIn('no defect of ccccccccc in verdicts.txt', said)
        self.assertEqual(self.main('reproduced', A, 1, '-')[0], 0)
        self.assertIn('reproduced 0', self.main('show')[1])

    def test_pairs(self):
        # Change A: one finds 1 then 2 (and is wrong once), two finds 3; change B: only two finds 4.
        self.verdicts(f'{A} | d1 | REAL | HIGH | one@r1, later-fix', f'{A} | d2 | REAL | MEDIUM | one@r2, two@r1',
                      f'{A} | d3 | REAL | MEDIUM | two@r1, two@r2', f'{B} | d4 | REAL | HIGH | two@r1',
                      f'{A} | d5 | WRONG | - | one@r1', f'{A} | d6 | REAL | LOW | one@r1')
        code, said = self.main('show', '--pairs')
        self.assertEqual(code, 0, said)
        lines = {line.split('  ')[-1].strip(): line.split() for line in said.split('\n\n')[1].splitlines()[2:]}
        self.assertEqual(set(lines), {'one', 'two', 'one + one', 'two + two', 'one + two'})
        picked = {name: (line[0], line[1], line[2], line[4], line[5]) for name, line in lines.items()}
        self.assertEqual(picked['one'], ('2', '1.0', '1-1', '0.5', '-'))
        self.assertEqual(picked['two'], ('2', '2.0', '1-3', '0.0', '-'))
        self.assertEqual(picked['one + one'], ('1', '2.0', '2-2', '1.0', '-'))
        self.assertEqual(picked['two + two'], ('1', '3.0', '3-3', '0.0', '-'))
        # r1+r1: 1,2,3,4; r1+r2: 1,3; r2+r1: 2,3,4; r2+r2: 2,3 -> 11/4, against 3 of two run twice.
        self.assertEqual(picked['one + two'], ('4', '2.8', '2-4', '0.5', '-0.2'))
        self.assertEqual(lines['one'][3], '0.0..2.0')   # A drawn never or twice
        self.assertEqual(self.main('show', '--pairs')[1], said)
        (self.bench / 'verdicts.txt').write_text('')
        self.assertEqual(self.main('show', '--pairs')[0], 2)

    def test_pairs_count_a_run_that_found_nothing(self):
        self.verdicts(f'{A} | d1 | REAL | HIGH | one@r1', f'{A} | d2 | REAL | LOW | one@r2', f'{B} | d3 | UNSURE | - | one@r3')
        lines = self.main('show', '--pairs', A)[1].split('\n\n')[1].splitlines()[2:]
        self.assertEqual([line.split()[:3] for line in lines], [['3', '0.3', '0-1'], ['3', '0.7', '0-1']])

    def test_the_gain_is_against_the_better_control_of_each_draw(self):
        # one twice finds 2 on A, two twice 2 on B, a pair of them 1 on each: no draw of the changes shows a gain.
        self.verdicts(f'{A} | a1 | REAL | HIGH | one@r1', f'{A} | a2 | REAL | HIGH | one@r2',
                      f'{B} | b1 | REAL | HIGH | two@r1', f'{B} | b2 | REAL | HIGH | two@r2')
        pair = self.main('show', '--pairs')[1].splitlines()[-1].split()
        self.assertEqual(pair[5:7], ['+0.0', '-2.0..0.0'])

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
