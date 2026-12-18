"""Tests for scripts/preflight.py: PASS/FAIL reporting, path filtering, install steps and workflow drift."""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import preflight


class PreflightTests(unittest.TestCase):
    def test_preflight_runs_checks_with_install_and_path_filtering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'config').mkdir()
            (root / 'config/ci-checks.json').write_text(json.dumps({
                'pr_base': 'main',
                'workflow': '.github/workflows/ci.yml',
                'checks': [
                    {'name': 'ok-check', 'install': [f'{sys.executable} -c "print(1)"'],
                     'command': f'{sys.executable} -c "print(2)"', 'paths': ['src/**']},
                    {'name': 'skip-check', 'command': f'{sys.executable} -c "raise SystemExit(1)"',
                     'paths': ['docs/**']},
                    {'name': 'fail-check', 'command': f'{sys.executable} -c "print(\'boom\'); raise SystemExit(1)"',
                     'paths': ['src/**']},
                ],
            }))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = preflight.main(['--root', str(root), '--path', 'src/app.py'])
            out = buf.getvalue()
            self.assertEqual(code, 1)
            self.assertIn('PASS ok-check', out)
            self.assertIn('SKIP skip-check', out)
            self.assertIn('FAIL fail-check', out)
            self.assertIn('boom', out)

    def test_workflow_drift_warns_when_declared_command_differs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'config').mkdir()
            (root / '.github/workflows').mkdir(parents=True)
            (root / '.github/workflows/ci.yml').write_text('run: pytest -q\n')
            (root / 'config/ci-checks.json').write_text(json.dumps({
                'workflow': '.github/workflows/ci.yml',
                'checks': [
                    {'name': 'tests', 'command': 'pytest -q'},
                    {'name': 'lint', 'command': 'ruff check .'},
                ],
            }))
            warnings = preflight.workflow_drift(root)
            self.assertEqual(len(warnings), 1)
            self.assertIn('lint', warnings[0])
            self.assertIn('ruff check .', warnings[0])

    def test_pr_base_resolution_and_pr_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'config').mkdir()
            (root / 'config/parallel.json').write_text(json.dumps({'pr_base': 'develop'}))
            self.assertEqual(preflight.resolved_pr_base(root), 'develop')
            (root / 'config/ci-checks.json').write_text(json.dumps({'pr_base': 'staging', 'checks': []}))
            self.assertEqual(preflight.resolved_pr_base(root), 'staging')

            def fake_run(argv, **kwargs):
                class Res:
                    returncode = 0
                r = Res()
                r.stdout = json.dumps({
                    'number': 42, 'baseRefName': 'main', 'headRefName': 'feat/x', 'url': 'u',
                    'statusCheckRollup': [{'name': 'ci', 'status': 'IN_PROGRESS', 'conclusion': ''}],
                })
                return r

            with patch.object(preflight.subprocess, 'run', side_effect=fake_run):
                code, lines = preflight.check_pr(root, '42')
            self.assertEqual(code, 1)
            text = '\n'.join(lines)
            self.assertIn('WRONG BASE', text)
            self.assertIn('do not merge', text)
            self.assertIn('CHECKS NOT GREEN', text)

            def fake_green(argv, **kwargs):
                class Res:
                    returncode = 0
                r = Res()
                r.stdout = json.dumps({
                    'number': 42, 'baseRefName': 'staging', 'headRefName': 'feat/x', 'url': 'u',
                    'statusCheckRollup': [{'name': 'ci', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'}],
                })
                return r

            with patch.object(preflight.subprocess, 'run', side_effect=fake_green):
                code, lines = preflight.check_pr(root, '42')
            self.assertEqual(code, 0)
            self.assertIn('OK: PR #42 base=staging checks=green', lines[0])

            def fake_behind(argv, **kwargs):
                return subprocess.CompletedProcess(argv, 0, json.dumps({
                    'number': 42, 'baseRefName': 'staging', 'headRefName': 'feat/x', 'url': 'u',
                    'mergeStateStatus': 'BEHIND',
                    'statusCheckRollup': [{'name': 'ci', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'}],
                }))

            def fake_no_checks(argv, **kwargs):
                return subprocess.CompletedProcess(argv, 0, json.dumps({
                    'number': 42, 'baseRefName': 'staging', 'headRefName': 'feat/x', 'url': 'u',
                    'statusCheckRollup': []}))

            # Right after a push no check is registered yet: not green.
            with patch.object(preflight.subprocess, 'run', side_effect=fake_no_checks):
                code, lines = preflight.check_pr(root, '42')
            self.assertEqual(code, 1)
            self.assertTrue(lines[0].startswith('NO CHECKS YET'), lines)

            # Only skipped checks prove nothing about the head (pack CI skips the push-only jobs on a PR).
            def fake_skipped(argv, **kwargs):
                return subprocess.CompletedProcess(argv, 0, json.dumps({
                    'number': 42, 'baseRefName': 'staging', 'headRefName': 'feat/x', 'url': 'u',
                    'statusCheckRollup': [{'name': 'checks-macos', 'status': 'COMPLETED', 'conclusion': 'SKIPPED'},
                                          {'context': 'legacy', 'state': 'SKIPPED'}]}))

            with patch.object(preflight.subprocess, 'run', side_effect=fake_skipped):
                code, lines = preflight.check_pr(root, '42')
            self.assertEqual(code, 1)
            self.assertTrue(lines[0].startswith('NO CHECK PASSED'), lines)

            # An /ap-parallel run's PR targets the run's base, not pr_base: --base names it (#175).
            with patch.object(preflight.subprocess, 'run', side_effect=fake_run):
                self.assertIn("WRONG BASE: PR #42 targets 'main', expected 'staging'",
                              preflight.check_pr(root, '42')[1][0])
            with patch.object(preflight.subprocess, 'run', side_effect=fake_green):   # the PR targets staging
                code, lines = preflight.check_pr(root, '42', base_branch='release')
                self.assertEqual(code, 1)
                self.assertIn("expected 'release'", lines[0])
            (root / 'config/ci-checks.json').write_text(json.dumps({'pr_base': 'main', 'checks': []}))
            with patch.object(preflight.subprocess, 'run', side_effect=fake_green):   # pr_base main, run base staging
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(preflight.main(['--root', str(root), '--check-pr', '42', '--base', 'staging']), 0)
                    self.assertEqual(preflight.main(['--root', str(root), '--check-pr', '42']), 1)
                self.assertIn('OK: PR #42 base=staging', out.getvalue())
                self.assertIn("WRONG BASE: PR #42 targets 'staging', expected 'main'", out.getvalue())
            (root / 'config/ci-checks.json').write_text(json.dumps({'pr_base': 'staging', 'checks': []}))

            # Green checks but a base with newer commits under "require up-to-date branches": not mergeable.
            with patch.object(preflight.subprocess, 'run', side_effect=fake_behind):
                code, lines = preflight.check_pr(root, '42')
            self.assertEqual(code, 1)
            self.assertTrue(lines[0].startswith('BEHIND: staging has newer commits'), lines)


    def test_wait_polls_until_the_checks_are_done_and_stops_at_its_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'config').mkdir()
            (root / 'config/ci-checks.json').write_text(json.dumps({'pr_base': 'main', 'checks': []}))
            states = [[], [{'name': 'checks', 'status': 'IN_PROGRESS', 'conclusion': ''}],
                      [{'name': 'checks', 'status': 'COMPLETED', 'conclusion': 'SUCCESS'}]]

            def view(rows, base='main'):
                def run(argv, **kwargs):
                    return subprocess.CompletedProcess(argv, 0, json.dumps({
                        'number': 7, 'baseRefName': base, 'headRefName': 'x', 'url': 'u', 'statusCheckRollup': rows}))
                return run

            # Registered late, then running, then green: three views, two waits.
            slept = []
            with patch.object(preflight.subprocess, 'run', side_effect=lambda argv, **kw: view(states.pop(0))(argv)):
                code, lines = preflight.wait_pr(root, '7', None, 30, sleep=slept.append, clock=lambda: 0)
            self.assertEqual((code, lines[-1], slept), (0, 'OK: PR #7 base=main checks=green', [20, 20]))
            # A failed check, a wrong base or BEHIND ends the wait at once.
            for rows, base in (([{'name': 'checks', 'status': 'COMPLETED', 'conclusion': 'FAILURE'},
                                 {'name': 'lint', 'status': 'QUEUED', 'conclusion': ''}], 'main'), ([], 'dev')):
                slept = []
                with patch.object(preflight.subprocess, 'run', side_effect=view(rows, base)):
                    code, _ = preflight.wait_pr(root, '7', None, 30, sleep=slept.append, clock=lambda: 0)
                self.assertEqual((code, slept), (1, []))
            # Still running at the deadline: exit 1 with TIMEOUT.
            now, timeouts = [0.0], []
            queued = view([{'name': 'c', 'status': 'QUEUED'}])

            def timed(argv, **kwargs):
                timeouts.append(kwargs['timeout'])
                return queued(argv)
            with patch.object(preflight.subprocess, 'run', side_effect=timed):
                code, lines = preflight.wait_pr(root, '7', None, 1, sleep=lambda s: now.__setitem__(0, now[0] + s),
                                                clock=lambda: now[0])
            # Each gh call gets only the time left: 60, 40, 20 s, then at least 1 s at the deadline.
            self.assertEqual(timeouts, [60, 40, 20, 1])
            self.assertEqual(code, 1)
            self.assertTrue(lines[-1].startswith('TIMEOUT: checks still not done after 1 min'), lines)
            self.assertEqual(now[0], 60)
            # A gh call that the deadline cut short and that did not answer is the TIMEOUT, not a gh error; one that
            # had its full 60 s is a gh error.
            now[0], calls = 0.0, []

            def slow_last(argv, **kwargs):
                calls.append(kwargs['timeout'])
                if len(calls) == 4:
                    raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
                return queued(argv)
            with patch.object(preflight.subprocess, 'run', side_effect=slow_last):
                code, lines = preflight.wait_pr(root, '7', None, 1, sleep=lambda s: now.__setitem__(0, now[0] + s),
                                                clock=lambda: now[0])
            self.assertEqual(code, 1)
            self.assertEqual(lines[0], 'pr-guard: gh pr view did not answer within 1 s')
            self.assertTrue(lines[-1].startswith('TIMEOUT: checks still not done after 1 min'), lines)

            def silent(argv, **kwargs):
                raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
            with patch.object(preflight.subprocess, 'run', side_effect=silent):
                self.assertEqual(preflight.wait_pr(root, '7', None, 30, sleep=self.fail, clock=lambda: 0),
                                 (1, ['pr-guard: gh pr view did not answer within 60 s']))
            # gh pr view failing ends the wait at once with its error.
            with patch.object(preflight.subprocess, 'run',
                              side_effect=lambda argv, **kw: subprocess.CompletedProcess(argv, 1, 'no PR')):
                self.assertEqual(preflight.wait_pr(root, '7', None, 30, sleep=self.fail, clock=lambda: 0),
                                 (1, ['pr-guard: gh pr view failed: no PR']))
            with self.assertRaises(SystemExit):
                preflight.main(['--wait', '5'])   # --wait needs --check-pr
            for minutes in ('nan', 'inf', '0'):
                with self.assertRaises(SystemExit):
                    preflight.main(['--check-pr', '7', '--wait', minutes])

    def test_a_check_without_a_runner_stops_blocking_after_its_wait(self):
        """GitHub often finds no macOS runner: the job queues and is cancelled after 15 min, while a started one takes
        about 1.5 min. A check named in no_runner_wait_minutes blocks at most that long (user decision 2026-12-08)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'config').mkdir()
            (root / 'config/ci-checks.json').write_text(json.dumps({'pr_base': 'main', 'checks': [],
                                                                    'no_runner_wait_minutes': {'checks-macos': 10}}))
            now = datetime(2026, 12, 8, 17, 30, tzinfo=UTC)

            def verdict(*macos, other=('COMPLETED', 'SUCCESS')):
                rows = [{'name': 'checks (3.11)', 'status': other[0], 'conclusion': other[1],
                         'startedAt': '2026-12-08T17:16:00Z'}]
                rows += [{'name': f'checks-macos ({n})', 'status': s, 'conclusion': c, 'startedAt': started}
                         for n, (s, c, started) in enumerate(macos)]
                out = json.dumps({'number': 7, 'baseRefName': 'main', 'statusCheckRollup': rows})
                with patch.object(preflight.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, out)):
                    return preflight.check_pr(root, '7', now=now)

            queued_long = ('QUEUED', '', '2026-12-08T17:16:00Z')   # 14 min
            queued_short = ('QUEUED', '', '2026-12-08T17:25:00Z')  # 5 min
            code, lines = verdict(queued_long, ('COMPLETED', 'CANCELLED', '2026-12-08T17:00:00Z'))
            self.assertEqual(code, 0, lines)
            self.assertTrue(any('no runner' in line and 'checks-macos (0)' in line for line in lines), lines)
            self.assertTrue(any(line.startswith('OK: PR #7') for line in lines), lines)
            code, lines = verdict(queued_short)
            self.assertEqual(code, 1, lines)
            self.assertIn('checks-macos (0)', lines[0])
            # A started macOS job that failed is a real failure; other checks keep the old rule.
            self.assertEqual(verdict(('COMPLETED', 'FAILURE', '2026-12-08T17:16:00Z'))[0], 1)
            self.assertEqual(verdict(queued_long, other=('QUEUED', ''))[0], 1)
            # A started job found a runner: it blocks until it ends, however long it runs.
            self.assertEqual(verdict(('IN_PROGRESS', '', '2026-12-08T17:16:00Z'))[0], 1)
            # Only a check let go for want of a runner: it does not block, NO CHECK PASSED is for GitHub skips only.
            code, lines = verdict(('COMPLETED', 'CANCELLED', '2026-12-08T17:00:00Z'), other=('COMPLETED', 'SKIPPED'))
            self.assertEqual(code, 0, lines)
            self.assertFalse([line for line in lines if 'NO CHECK PASSED' in line], lines)
            # Without the key nothing changes: a queued macOS job blocks.
            (root / 'config/ci-checks.json').write_text(json.dumps({'pr_base': 'main', 'checks': []}))
            self.assertEqual(verdict(queued_long)[0], 1)

    def test_check_that_hangs_times_out_and_its_children_are_killed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # The child keeps the output pipe open; without a process-group kill the run would never return.
            start = time.monotonic()
            ok, output = preflight.run_check(root, {'name': 'slow', 'command': 'echo started; sleep 30 & wait',
                                                    'timeout_seconds': 1})
            self.assertLess(time.monotonic() - start, 15)
            self.assertFalse(ok)
            self.assertIn('timed out after 1 s', output)
            self.assertIn('started', output)
            ok, output = preflight.run_check(root, {'name': 'slow install', 'install': ['sleep 30'],
                                                    'command': 'true', 'timeout_seconds': 1})
            self.assertFalse(ok)
            self.assertIn('install timed out', output)
            with self.assertRaisesRegex(ValueError, 'must be a positive number'):
                preflight.run_check(root, {'name': 'bad', 'command': 'true', 'timeout_seconds': 0})


    def test_the_top_level_timeout_applies_to_a_check_without_its_own(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'config').mkdir()
            config = root / 'config/ci-checks.json'
            checks = [{'name': 'a', 'command': 'true'}, {'name': 'b', 'command': 'true', 'timeout_seconds': 5}]
            for top, expected in (({}, [900, 5]), ({'timeout_seconds': 60}, [60, 5])):
                config.write_text(json.dumps({'checks': checks, **top}))
                self.assertEqual([preflight.check_timeout(c) for c in preflight.load_config(root)['checks']], expected)
            for bad in (0, '60', True, None):
                config.write_text(json.dumps({'checks': checks, 'timeout_seconds': bad}))
                with self.assertRaisesRegex(ValueError, 'timeout_seconds must be a positive number'):
                    preflight.load_config(root)

    def test_a_detached_child_that_keeps_the_pipe_does_not_outlast_the_timeout(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(preflight, 'KILL_GRACE', 0.5):
            start = time.monotonic()
            # setsid leaves the process group, so the kill does not reach it and it holds stdout.
            code, output = preflight.run_shell('echo started; setsid sleep 12 & sleep 12', Path(tmp), 1)
            self.assertLess(time.monotonic() - start, 8)
            self.assertIsNone(code)
            self.assertIn('started', output)

    def test_review_needed_follows_the_base_setting_and_skips_a_docs_only_branch(self):
        def git(cwd, *args):
            subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args], cwd=cwd,
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def commit(cwd, name, text=None):
            path = cwd / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name if text is None else text)
            git(cwd, 'add', name)
            git(cwd, 'commit', '-q', '-m', name)

        def needed(root, setting=None, raw=None, pr=None):
            # The setting counts as origin/main has it: another clone changes it there.
            if raw is not None or setting is not None:
                config = raw if raw is not None else json.dumps({'review_before_merge': setting})
                git(admin, 'pull', '-q', '--rebase', 'origin', 'main')
                commit(admin, 'config/ci-checks.json', config)
                git(admin, 'push', '-q', 'origin', 'main')
                git(root, 'fetch', '-q', 'origin')
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                code = preflight.main(['--root', str(root), '--review-needed', *([pr] if pr else [])])
            out = buf.getvalue().strip()
            if pr is None and code == 0:
                # Without a PR the line names this checkout's merge base and HEAD, the range a review brief names.
                head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=root, capture_output=True, text=True).stdout.strip()
                base = subprocess.run(['git', 'merge-base', 'HEAD', 'origin/main'], cwd=root, capture_output=True,
                                      text=True).stdout.strip()
                at = f', merge base {base} head {head}'
                if at in out:
                    out = out.replace(at, '')
                elif not out.startswith('review: off'):
                    self.fail(f'{at!r} not in {out!r}')
            return code, out

        with tempfile.TemporaryDirectory() as tmp:
            origin, root, admin = Path(tmp) / 'origin.git', Path(tmp) / 'work', Path(tmp) / 'admin'
            git(tmp, 'init', '-q', '--bare', '-b', 'main', str(origin))
            git(tmp, 'clone', '-q', str(origin), str(root))
            git(root, 'checkout', '-q', '-b', 'main')
            # The pack-managed template says code; only the project's own file on the base decides.
            commit(root, 'templates/ci-checks.json', json.dumps({'review_before_merge': 'code'}))
            git(root, 'push', '-q', 'origin', 'main')
            git(tmp, 'clone', '-q', str(origin), str(admin))
            git(root, 'checkout', '-q', '-b', 'docs')
            commit(root, 'docs/guide.md')
            commit(root, 'CHANGELOG.md')
            self.assertEqual(needed(root), (0, 'review: off (review_before_merge is not set in '
                                               'config/ci-checks.json on origin/main)'))
            self.assertEqual(needed(root, 'off'), (0, 'review: off (review_before_merge is off on origin/main)'))
            self.assertEqual(needed(root, 'code'), (0, 'review: skipped, documentation only (2 files)'))
            # Without a PR number the base is fetched first: a setting pushed since this clone last fetched counts.
            git(admin, 'pull', '-q', '--rebase', 'origin', 'main')
            commit(admin, 'config/ci-checks.json', json.dumps({'review_before_merge': 'all'}))
            git(admin, 'push', '-q', 'origin', 'main')
            self.assertEqual(needed(root), (0, 'review: needed (2 files changed against origin/main)'))
            needed(root, 'code')
            commit(root, 'AGENTS.md')
            # A branch that turns its own review off does not skip it.
            commit(root, 'config/ci-checks.json', json.dumps({'review_before_merge': 'off'}))
            self.assertEqual(needed(root), (0, 'review: needed (4 files changed against origin/main; '
                                               'not documentation: AGENTS.md, config/ci-checks.json)'))
            # A move of code into docs/ removes a code file, so it is not documentation only.
            git(root, 'checkout', '-q', '-b', 'move', 'origin/main')
            commit(root, 'scripts/old.py')
            git(root, 'push', '-q', 'origin', 'move:main')
            git(root, 'fetch', '-q', 'origin')
            (root / 'docs').mkdir(exist_ok=True)
            git(root, 'mv', 'scripts/old.py', 'docs/old.py')
            git(root, 'commit', '-q', '-m', 'move')
            self.assertEqual(needed(root), (0, 'review: needed (2 files changed against origin/main; '
                                               'not documentation: scripts/old.py)'))
            self.assertEqual(needed(root, 'sometimes')[0], 1)
            self.assertEqual(needed(root, raw='[]')[0], 1)
            # With a PR number, its own base and head count: a PR to release, where review is on, whose head
            # has code while this checkout's HEAD is a docs-only commit.
            git(root, 'checkout', '-q', '-b', 'release', 'origin/main')
            commit(root, 'config/ci-checks.json', json.dumps({'review_before_merge': 'code'}))
            git(root, 'push', '-q', 'origin', 'release')
            commit(root, 'scripts/new.py')
            pr_head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=root, capture_output=True, text=True).stdout.strip()
            # Before the push, --base names the branch the PR will target (an /ap-parallel run's base), whose setting
            # counts: origin/main's setting is malformed now, release's is code.
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                code = preflight.main(['--root', str(root), '--review-needed', '--base', 'release'])
                for wrong in (['--review-needed', '7', '--base', 'release'], ['--review-needed', '7', '--base', ''],
                              ['--review-needed', '--base', ''], ['--pr-base', '--base', 'release'],
                              ['--base', 'release'], ['--check-pr', '7', '--base', ''],
                              ['--review-needed', '--check-pr', '7', '--base', 'release'],
                              ['--review-needed', '7', '--check-pr', '7', '--base', 'release']):
                    with self.assertRaises(SystemExit):  # --base: a branch, with --review-needed without a PR only
                        preflight.main(['--root', str(root), *wrong])
            self.assertEqual(code, 0)
            self.assertTrue(buf.getvalue().startswith('review: needed (1 files changed against origin/release, merge base '),
                            buf.getvalue())
            git(root, 'checkout', '-q', '-b', 'local-docs', 'origin/release')
            commit(root, 'docs/more.md')
            real_run = subprocess.run

            def fake_run(argv, **kwargs):
                if argv[0] == 'gh':
                    return subprocess.CompletedProcess(argv, 0, json.dumps({'baseRefName': 'release',
                                                                            'headRefOid': pr_head}))
                return real_run(argv, **kwargs)

            with patch.object(preflight.subprocess, 'run', side_effect=fake_run):
                code, out = needed(root, pr='9')
            self.assertEqual(code, 0)
            merge_base = subprocess.run(['git', 'rev-parse', 'origin/release'], cwd=root, capture_output=True,
                                        text=True).stdout.strip()
            self.assertEqual(out, f'review: needed (1 files changed against origin/release, PR #9 merge base '
                                  f'{merge_base} head {pr_head}; '
                                  'not documentation: scripts/new.py)')

    def test_conflicts_fail_on_the_base_and_warn_on_open_pull_requests(self):
        real_run = subprocess.run

        def git(cwd, *args):
            real_run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args], cwd=cwd, check=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def commit(cwd, name, text):
            (cwd / name).write_text(text)
            git(cwd, 'add', name)
            git(cwd, 'commit', '-q', '-m', name)

        with tempfile.TemporaryDirectory() as tmp:
            origin, root = Path(tmp) / 'origin.git', Path(tmp) / 'work'
            git(tmp, 'init', '-q', '--bare', '-b', 'main', str(origin))
            git(tmp, 'clone', '-q', str(origin), str(root))
            git(root, 'checkout', '-q', '-b', 'main')
            commit(root, 'CHANGELOG.md', '# Changelog\n\n## [Unreleased]\n')
            git(root, 'push', '-q', 'origin', 'main')
            # Another open pull request (#7) adds its entry under [Unreleased].
            git(root, 'checkout', '-q', '-b', 'other')
            commit(root, 'CHANGELOG.md', '# Changelog\n\n## [Unreleased]\n\n- other\n')
            git(root, 'push', '-q', 'origin', 'other:refs/pull/7/head')
            git(root, 'checkout', '-q', '-b', 'mine', 'main')
            commit(root, 'CHANGELOG.md', '# Changelog\n\n## [Unreleased]\n\n- mine\n')
            prs = [{'number': 7, 'headRefName': 'other'}, {'number': 8, 'headRefName': 'mine'}]

            def fake_run(argv, **kwargs):
                if argv[0] == 'gh':
                    return subprocess.CompletedProcess(argv, 0, json.dumps(prs))
                return real_run(argv, **kwargs)

            with patch.object(preflight.subprocess, 'run', side_effect=fake_run):
                code, lines = preflight.check_conflicts(root)
                self.assertEqual(code, 0)
                self.assertTrue(lines[0].startswith('WARN: overlaps PR #7 (other): CHANGELOG.md'), lines)
                self.assertIn('1 other open pull request(s) checked', lines[-1])
                # #7 merges first: now the base conflicts, and preflight fails until the branch is rebased.
                git(root, 'push', '-q', 'origin', 'other:main')
                prs.pop(0)
                code, lines = preflight.check_conflicts(root)
                self.assertEqual(code, 1)
                self.assertTrue(lines[0].startswith('CONFLICT with origin/main: CHANGELOG.md'), lines)

    def test_status_reports_not_run_fresh_stale_fail_and_partial(self):
        def git(cwd, *args):
            subprocess.run(['git', *args], cwd=cwd, check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Outside Git: exit 2
            code, line = preflight.preflight_status(root)
            self.assertEqual(code, 2)
            self.assertIn('not a git worktree', line)

            git(root, 'init', '-q', '-b', 'main')
            git(root, 'config', 'user.email', 'test@example.com')
            git(root, 'config', 'user.name', 'Test')
            (root / 'config').mkdir()
            (root / 'config/ci-checks.json').write_text(json.dumps({
                'checks': [{'name': 'ok', 'command': f'{sys.executable} -c "print(1)"'}],
            }))
            (root / 'app.py').write_text('x = 1\n')
            git(root, 'add', '.')
            git(root, 'commit', '-q', '-m', 'init')

            # Before first run: not run (exit 2)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = preflight.main(['--root', str(root), '--status'])
            self.assertEqual(code, 2)
            self.assertIn('not run', buf.getvalue())

            # Run preflight with an untracked file present; real index must stay clean
            (root / 'notes.txt').write_text('hello\n')
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(preflight.main(['--root', str(root)]), 0)
            staged = subprocess.run(['git', 'diff', '--cached', '--name-only'], cwd=root,
                                    capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(staged, '')
            # Stamp must live inside .git/, not pollute git status
            self.assertTrue((root / '.git' / preflight.STAMP_NAME).is_file())

            # Immediately after: fresh PASS (exit 0) and no objects written to .git/objects by --status
            (root / 'untracked_secret.txt').write_text('never-store-me\n')
            objs_before = set((root / '.git/objects').rglob('*'))
            code, line = preflight.preflight_status(root)
            objs_after = set((root / '.git/objects').rglob('*'))
            self.assertEqual(objs_after, objs_before)
            self.assertEqual(code, 2)  # untracked file made it stale
            self.assertIn('stale', line)

            # Force-added ignored file in real index must be included in snapshot
            (root / '.gitignore').write_text('ignored.txt\n')
            (root / 'ignored.txt').write_text('v1\n')
            git(root, 'add', '-f', 'ignored.txt')
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(preflight.main(['--root', str(root)]), 0)
            code, line = preflight.preflight_status(root)
            self.assertEqual(code, 0)
            self.assertIn('fresh PASS', line)
            (root / 'ignored.txt').write_text('v2\n')
            code, line = preflight.preflight_status(root)
            self.assertEqual(code, 2)
            self.assertIn('stale', line)

            # All-skipped run (--path matches nothing) must NOT report fresh PASS
            (root / 'config/ci-checks.json').write_text(json.dumps({
                'checks': [{'name': 'app-only', 'command': f'{sys.executable} -c "print(1)"',
                            'paths': ['app.py']}],
            }))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(preflight.main(['--root', str(root), '--path', 'README.md']), 0)
            code, line = preflight.preflight_status(root)
            self.assertEqual(code, 2)
            self.assertIn('no checks ran', line)

            # Legacy all-skipped stamp (without 'ran' field, passed: true, only skip entries) also returns exit 2
            stamp_path = root / '.git' / preflight.STAMP_NAME
            legacy = json.loads(stamp_path.read_text(encoding='utf-8'))
            legacy.pop('ran', None)
            legacy['passed'] = True
            stamp_path.write_text(json.dumps(legacy), encoding='utf-8')
            code, line = preflight.preflight_status(root)
            self.assertEqual(code, 2)
            self.assertIn('no checks ran', line)

            # assume-unchanged flag on tracked file must not hide an edit from --status
            (root / 'config/ci-checks.json').write_text(json.dumps({
                'checks': [{'name': 'ok', 'command': f'{sys.executable} -c "print(1)"'}],
            }))
            git(root, 'update-index', '--assume-unchanged', 'app.py')
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(preflight.main(['--root', str(root)]), 0)
            self.assertEqual(preflight.preflight_status(root)[0], 0)
            (root / 'app.py').write_text('x = 99\n')
            code, line = preflight.preflight_status(root)
            self.assertEqual(code, 2)
            self.assertIn('stale', line)
            git(root, 'update-index', '--no-assume-unchanged', 'app.py')

            # Edit a file: stale (exit 2)
            (root / 'app.py').write_text('x = 2\n')
            code, line = preflight.preflight_status(root)
            self.assertEqual(code, 2)
            self.assertIn('stale', line)

            # Failing check with --path filter: fresh FAIL (exit 1) and notes partial scope
            (root / 'config/ci-checks.json').write_text(json.dumps({
                'checks': [{'name': 'bad', 'command': f'{sys.executable} -c "raise SystemExit(1)"',
                            'paths': ['app.py']}],
            }))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(preflight.main(['--root', str(root), '--path', 'app.py']), 1)
            code, line = preflight.preflight_status(root)
            self.assertEqual(code, 1)
            self.assertIn('fresh FAIL', line)
            self.assertIn('partial (--path app.py)', line)

            # Partial PASS: exit 0 normally, exit 2 under --require-full
            (root / 'config/ci-checks.json').write_text(json.dumps({
                'checks': [{'name': 'ok', 'command': f'{sys.executable} -c "print(1)"',
                            'paths': ['app.py']}],
            }))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(preflight.main(['--root', str(root), '--path', 'app.py']), 0)
            self.assertEqual(preflight.preflight_status(root)[0], 0)
            code, line = preflight.preflight_status(root, require_full=True)
            self.assertEqual(code, 2)
            self.assertIn('--require-full', line)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                preflight.main(['--root', str(root), '--require-full'])
            self.assertEqual(raised.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
