"""Tests for scripts/preflight.py: PASS/FAIL reporting, path filtering, install steps and workflow drift."""
import contextlib
import io
import json
import sys
import tempfile
import time
import unittest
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


if __name__ == '__main__':
    unittest.main()
