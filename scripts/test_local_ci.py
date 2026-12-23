"""local_ci: the CI steps per Python, where they stop, and what counts as not run."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import local_ci


class LocalCiTests(unittest.TestCase):
    def test_every_script_is_typed_or_listed_as_untyped(self):
        scripts = {f'scripts/{path.name}' for path in (local_ci.ROOT / 'scripts').glob('*.py') if not path.name.startswith('test_')}
        self.assertEqual(sorted(local_ci.UNTYPED), list(local_ci.UNTYPED))
        for listed in (local_ci.TYPED, local_ci.UNTYPED):
            self.assertEqual(len(set(listed)), len(listed), 'a script is listed twice')
        self.assertEqual(set(local_ci.TYPED) & set(local_ci.UNTYPED), set())
        self.assertEqual(sorted(scripts - set(local_ci.TYPED) - set(local_ci.UNTYPED)), [],
                         'new script: annotate it and add it to local_ci.TYPED, or to local_ci.UNTYPED')
        self.assertEqual(sorted((set(local_ci.TYPED) | set(local_ci.UNTYPED)) - scripts), [], 'listed script is gone')

    def test_each_python_runs_the_tests_then_the_checks_of_pack_ci(self):
        names = [name for name, _ in local_ci.steps(['py'])]
        root = Path(local_ci.__file__).parents[1]
        plugins = ['plugin tests'] if (root / local_ci.PLUGIN_TESTS).is_dir() else []
        public = ['guard tests', 'public check'] if (root / local_ci.PUBLIC_CHECK / 'check_public.py').is_file() else []
        self.assertEqual(names, ['tests', *plugins, *public, 'doctor', 'memory', 'sync', 'clean tree', 'no new files'])
        self.assertEqual(dict(local_ci.steps(['py']))['doctor'], ['py', '-B', 'scripts/doctor.py'])
        self.assertEqual(local_ci.VERSIONS[0], '3.11')
        path = root / '.github/workflows/pack-ci.yml'
        if not path.is_file() or (root / 'config/agent-pack.lock.json').is_file():
            return  # a project bootstrap copied this into (it has a lock); its own CI is not the pack's
        ci = path.read_text()
        for command in ('scripts/doctor.py', 'scripts/check_memory.py', 'scripts/sync_agents.py --check', 'git diff --exit-code',
                        'git ls-files --others --exclude-standard',
                        'python -B -m pytest -q -n auto -p no:cacheprovider scripts plugins/fleet-board/scripts',
                        *(f'--with={package}' for package in local_ci.PYTEST),
                        "unittest discover -s ci -p 'test_*.py'", 'ci/check_public.py', 'ci/check_changelog.py --base',
                        'plugins/fleet-board/tsconfig.json'):
            self.assertIn(command, ci)
        self.assertIn("python-version: ['3.11',", ci)
        # Each job that runs the checks (Linux and macOS) runs doctor.py, not only one of them.
        jobs = ci.split('\n  checks-macos:')
        self.assertEqual(len(jobs), 2)
        for job in (jobs[0].split('\n  checks:')[1], jobs[1]):
            self.assertIn('- run: python3 -B scripts/doctor.py', job)
        # GitHub runs the public check with the deny list of the PRIVATE_WORDS secret, never printing a word.
        self.assertIn('secrets.PRIVATE_WORDS', ci)
        self.assertIn('ci/check_public.py --hide-words', ci)
        # One run per pull request: the merge into main runs nothing, and macOS runs only by hand before a release.
        self.assertNotIn('\n  push:', ci)
        self.assertIn("if: github.event_name == 'workflow_dispatch'", jobs[1])

    def test_a_python_stops_at_its_first_failing_step(self):
        calls = []

        def step(argv, cwd, env=None):
            calls.append(argv)
            return (len(calls) != 2, 'line\n' * 40)
        with patch.object(local_ci.shutil, 'which', return_value='/bin/uv'), patch.object(local_ci, 'step', step):
            label, status, detail = local_ci.job('3.11', local_ci.ROOT)
        names = [name for name, _ in local_ci.steps(['py'])]
        self.assertEqual((label, status), ('python 3.11', 'FAILED'))
        self.assertTrue(detail.startswith(f'at {names[1]} (after tests):'))
        self.assertEqual(len(detail.splitlines()), 31)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][:5], ['/bin/uv', 'run', '--no-project', '--python', '3.11'])

    def test_without_uv_a_python_is_not_run_and_that_fails_the_run(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(local_ci.shutil, 'which', return_value=None):
            self.assertEqual(local_ci.job('3.14', Path('.'))[1], 'NOT RUN')
            # ruff runs only where ruff.toml is: the pack has one, projects do not.
            self.assertEqual(local_ci.lint(Path(tmp))[1], 'SKIP')
            (Path(tmp) / 'ruff.toml').write_text('')
            self.assertEqual(local_ci.lint(Path(tmp))[1], 'NOT RUN')
            self.assertEqual(local_ci.tsx_check(Path(tmp))[1], 'SKIP')
            (Path(tmp) / local_ci.PLUGIN_TSCONFIG).parent.mkdir(parents=True)
            (Path(tmp) / local_ci.PLUGIN_TSCONFIG).write_text('{}')
            self.assertEqual(local_ci.tsx_check(Path(tmp))[1], 'NOT RUN')
        found = [('python 3.11', 'OK', ''), ('python 3.14', 'NOT RUN', 'no uv'), ('ruff', 'SKIP', ''),
                 ('fleet-board tsc', 'SKIP', '')]
        with patch.object(local_ci, 'job', side_effect=found[:2]), patch.object(local_ci, 'lint', return_value=found[2]), \
                patch.object(local_ci, 'tsx_check', return_value=found[3]), \
                patch.object(local_ci.subprocess, 'run'), patch('builtins.print'):
            self.assertEqual(local_ci.main(['--all']), 1)
        # By default only the oldest Python runs here; CI and --all run each one.
        with patch.object(local_ci, 'job', return_value=found[0]) as job, \
                patch.object(local_ci, 'lint', return_value=found[2]), \
                patch.object(local_ci, 'tsx_check', return_value=found[3]), \
                patch.object(local_ci.subprocess, 'run'), patch('builtins.print'):
            self.assertEqual(local_ci.main([]), 0)
        self.assertEqual([call.args[0] for call in job.call_args_list], [local_ci.VERSIONS[0]])

    def test_a_project_without_the_pack_tests_runs_doctor_instead(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp)
            (checkout / 'scripts').mkdir()
            self.assertEqual(local_ci.steps(['py'], checkout)[0], ('doctor', ['py', '-B', 'scripts/doctor.py']))
            (checkout / 'scripts/test_x.py').write_text('')
            names = [name for name, _ in local_ci.steps(['py'], checkout)]
            self.assertEqual(names[0], 'tests')
            # The pack runs doctor too, as its shipped workflow agent-pack.yml does in a project.
            self.assertEqual(names.count('doctor'), 1)

    def test_plugin_and_public_steps_follow_the_checked_commit_not_the_working_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp)
            names = [name for name, _ in local_ci.steps(['py'], checkout)]
            self.assertNotIn('plugin tests', names)
            self.assertNotIn('public check', names)
            (checkout / local_ci.PLUGIN_TESTS).mkdir(parents=True)
            (checkout / local_ci.PUBLIC_CHECK).mkdir()
            (checkout / local_ci.PUBLIC_CHECK / 'check_public.py').write_text('')
            names = [name for name, _ in local_ci.steps(['py'], checkout)]
            self.assertIn('plugin tests', names)
            self.assertIn('public check', names)

    def test_the_public_check_gets_the_untracked_deny_list_of_the_working_tree(self):
        calls = {}

        def step(argv, cwd, env=None):
            calls[argv[-1]] = env
            return True, ''
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as checkout:
            (Path(checkout) / local_ci.PUBLIC_CHECK).mkdir()
            (Path(checkout) / local_ci.PUBLIC_CHECK / 'check_public.py').write_text('')
            with patch.object(local_ci, 'ROOT', Path(root)), patch.object(local_ci, 'step', step), \
                    patch.object(local_ci.shutil, 'which', return_value='/bin/uv'):
                self.assertEqual(local_ci.job('3.11', Path(checkout))[1], 'OK')
                self.assertIsNone(calls[f'{local_ci.PUBLIC_CHECK}/check_public.py'])
                (Path(root) / '.private-words').write_text('')
                local_ci.job('3.11', Path(checkout))
        env = calls[f'{local_ci.PUBLIC_CHECK}/check_public.py']
        self.assertEqual(env['AGENT_PACK_PRIVATE_WORDS'], str(Path(root) / '.private-words'))
        self.assertIsNone(calls['--check'])

    def test_the_changelog_check_runs_against_the_pr_base_where_the_checkout_has_it(self):
        calls = []
        with tempfile.TemporaryDirectory() as checkout, patch.object(
                local_ci, 'step', lambda argv, cwd, env=None: calls.append(argv) or (False, 'unchanged\n')), \
                patch.object(local_ci.preflight, 'resolved_pr_base', return_value='develop'):
            self.assertEqual(local_ci.changelog_check(Path(checkout))[1], 'SKIP')
            (Path(checkout) / local_ci.PUBLIC_CHECK).mkdir()
            (Path(checkout) / local_ci.PUBLIC_CHECK / 'check_changelog.py').write_text('')
            label, status, detail = local_ci.changelog_check(Path(checkout))
        self.assertEqual((label, status, detail), ('changelog', 'FAILED', 'unchanged'))
        self.assertEqual(calls[0][-2:], ['--base', 'origin/develop'])

    def test_ruff_checks_ci_where_the_checkout_has_it(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(local_ci.shutil, 'which', return_value='/bin/uv'), \
                patch.object(local_ci, 'step', return_value=(True, '')) as step:
            (Path(tmp) / 'ruff.toml').write_text('')
            local_ci.lint(Path(tmp))
            self.assertNotIn('ci', step.call_args[0][0])
            (Path(tmp) / local_ci.PUBLIC_CHECK).mkdir()
            self.assertEqual(local_ci.lint(Path(tmp))[2], 'scripts plugins ci')
            self.assertEqual(step.call_args[0][0][-3:], ['scripts', 'plugins', 'ci'])

    def test_lint_runs_ruff_and_mypy_in_the_working_tree(self):
        for ruff, mypy, code in (('OK', 'OK', 0), ('SKIP', 'SKIP', 0), ('FAILED', 'OK', 1), ('OK', 'FAILED', 1),
                                 ('OK', 'NOT RUN', 1)):
            with patch.object(local_ci, 'lint', return_value=('ruff', ruff, '')) as lint, \
                    patch.object(local_ci, 'typecheck', return_value=('mypy', mypy, '')) as typecheck, \
                    patch.object(local_ci.subprocess, 'run') as run, patch('builtins.print'):
                self.assertEqual(local_ci.main(['--lint']), code)
            lint.assert_called_once_with(local_ci.ROOT)
            typecheck.assert_called_once_with(local_ci.ROOT)
            run.assert_not_called()

    def test_mypy_checks_the_typed_modules_where_the_checkout_has_ruff_toml(self):
        root = Path(local_ci.__file__).parents[1]
        for module in local_ci.TYPED:
            self.assertTrue((root / module).is_file(), module)
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(local_ci.shutil, 'which', return_value=None):
                self.assertEqual(local_ci.typecheck(Path(tmp))[1], 'SKIP')
                (Path(tmp) / 'ruff.toml').write_text('')
                self.assertEqual(local_ci.typecheck(Path(tmp))[1], 'NOT RUN')
            with patch.object(local_ci.shutil, 'which', return_value='/bin/uv'), \
                    patch.object(local_ci, 'step', return_value=(False, 'scripts/x.py:1: error\n')) as step:
                (Path(tmp) / 'scripts').mkdir()
                (Path(tmp) / 'scripts' / 'local_ci.py').write_text(f'TYPED = {local_ci.TYPED!r}\n')
                # a module not yet committed is named, not reported as an unreadable file by mypy
                status, detail = local_ci.typecheck(Path(tmp))[1:]
                self.assertEqual(status, 'FAILED')
                self.assertTrue(detail.startswith('missing from the checked tree'), detail)
                step.assert_not_called()
                for module in local_ci.TYPED:
                    (Path(tmp) / module).parent.mkdir(parents=True, exist_ok=True)
                    if module != 'scripts/local_ci.py':   # it holds the TYPED list read above
                        (Path(tmp) / module).write_text('')
                self.assertEqual(local_ci.typecheck(Path(tmp)), ('mypy', 'FAILED', 'scripts/x.py:1: error'))
        argv = step.call_args[0][0]
        self.assertEqual(argv[:4], ['/bin/uv', 'tool', 'run', local_ci.MYPY])
        self.assertTrue(local_ci.MYPY.startswith('mypy@'))
        for flag in ('--python-version', '3.11', '--follow-imports=silent', '--check-untyped-defs',
                     '--disallow-untyped-defs'):
            self.assertIn(flag, argv)
        self.assertEqual(argv[-len(local_ci.TYPED):], list(local_ci.TYPED))

    def test_mypy_checks_the_typed_list_of_the_checked_commit(self):
        # --ref <older commit>: that commit's TYPED, not this checkout's; none at all (before #131) skips mypy
        with tempfile.TemporaryDirectory() as tmp, patch.object(local_ci.shutil, 'which', return_value='/bin/uv'), \
                patch.object(local_ci, 'step', return_value=(True, '')) as step:
            (Path(tmp) / 'ruff.toml').write_text('')
            (Path(tmp) / 'scripts').mkdir()
            self.assertEqual(local_ci.typecheck(Path(tmp)), ('mypy', 'SKIP', 'no TYPED in the checked scripts/local_ci.py'))
            (Path(tmp) / 'scripts' / 'local_ci.py').write_text('VERSIONS = ()\n')
            self.assertEqual(local_ci.typecheck(Path(tmp))[1], 'SKIP')
            (Path(tmp) / 'scripts' / 'local_ci.py').write_text("TYPED = BASE + ('scripts/old.py',)\n")
            self.assertEqual(local_ci.typecheck(Path(tmp))[1], 'FAILED')
            # not a tuple of strings, or a file that does not parse: FAILED, never mypy and never SKIP
            for bad in ("TYPED = 1\n", "TYPED = (1,)\n", "TYPED = ['scripts/old.py']\n", "TYPED = ('scripts/old.py',\n"):
                (Path(tmp) / 'scripts' / 'local_ci.py').write_text(bad)
                self.assertEqual(local_ci.typecheck(Path(tmp))[1], 'FAILED', bad)
            step.assert_not_called()
            (Path(tmp) / 'scripts' / 'local_ci.py').write_text("TYPED: tuple[str, ...] = ('scripts/old.py',)\n")
            (Path(tmp) / 'scripts' / 'old.py').write_text('')
            self.assertEqual(local_ci.typecheck(Path(tmp)), ('mypy', 'OK', '1 modules'))
            step.assert_called_once()
            self.assertEqual(step.call_args[0][0][-1], 'scripts/old.py')
        self.assertEqual(local_ci.checked_typed(local_ci.ROOT), local_ci.TYPED)

    def test_new_untracked_files_fail_the_clean_tree_step(self):
        with patch.object(local_ci.subprocess, 'run') as run:
            run.return_value.returncode, run.return_value.stdout = 0, 'stray.txt\n'
            self.assertFalse(local_ci.step(['git', 'ls-files', '--others', '--exclude-standard'], '.')[0])
            self.assertTrue(local_ci.step(['git', 'diff', '--exit-code'], '.')[0])


if __name__ == '__main__':
    unittest.main()
