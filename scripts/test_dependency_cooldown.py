"""Tests for scripts/dependency_cooldown.py: nothing is written without --apply; the user's own values stay."""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import dependency_cooldown


class CooldownTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        env = {'HOME': str(self.home)}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        for var in ('XDG_CONFIG_HOME', 'PNPM_CONFIG_HOME'):
            os.environ.pop(var, None)
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)
        self.npmrc = self.home / '.npmrc'
        self.pnpm = self.home / '.config/pnpm/config.yaml'
        self.uv = self.home / '.config/uv/uv.toml'

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(dependency_cooldown.main(list(args)), 0)
        return out.getvalue()

    def test_without_apply_writes_nothing_and_prints_the_diff(self):
        self.npmrc.write_text('registry=x\n')
        before = (self.npmrc.read_text(), self.npmrc.stat().st_mtime_ns)
        out = self.run_cli()
        self.assertEqual((self.npmrc.read_text(), self.npmrc.stat().st_mtime_ns), before)
        self.assertFalse(self.pnpm.exists() or self.uv.exists())
        self.assertIn('+min-release-age=7', out)
        self.assertIn('+minimumReleaseAge: 10080', out)
        self.assertIn('+exclude-newer = "7 days"', out)

    def test_apply_creates_the_files(self):
        self.run_cli('--apply')
        self.assertEqual(self.npmrc.read_text(), 'min-release-age=7\n')
        self.assertEqual(self.pnpm.read_text(), 'minimumReleaseAge: 10080\n')
        self.assertEqual(self.uv.read_text(), 'exclude-newer = "7 days"\n')

    def test_days_changes_every_value_pnpm_in_minutes(self):
        self.run_cli('--apply', '--days', '3')
        self.assertIn('min-release-age=3', self.npmrc.read_text())
        self.assertIn('minimumReleaseAge: 4320', self.pnpm.read_text())
        self.assertIn('"3 days"', self.uv.read_text())

    def test_existing_values_and_exclude_lists_are_kept(self):
        npm = '; mine\nmin-release-age=30\nmin-release-age-exclude[]=left-pad\n'
        pnpm = 'minimumReleaseAge: 60\nminimumReleaseAgeExclude:\n  - foo\n'
        uv = 'exclude-newer = "2 days"\n\n[pip]\nexclude-newer-package = { a = "2020-01-01T00:00:00Z" }\n'
        for path, text in ((self.npmrc, npm), (self.pnpm, pnpm), (self.uv, uv)):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        out = self.run_cli('--apply')
        self.assertEqual((self.npmrc.read_text(), self.pnpm.read_text(), self.uv.read_text()), (npm, pnpm, uv))
        self.assertEqual(out.count('kept your own setting'), 3)

    def test_unrelated_lines_stay_and_uv_key_goes_before_the_first_table(self):
        self.npmrc.write_text('registry=x\n# c')
        self.pnpm.parent.mkdir(parents=True)
        self.pnpm.write_text('storeDir: /s')
        self.uv.parent.mkdir(parents=True)
        self.uv.write_text('index-strategy = "first-index"\n[pip]\nsystem = true\n')
        self.run_cli('--apply')
        self.assertEqual(self.npmrc.read_text(), 'registry=x\n# c\nmin-release-age=7\n')
        self.assertEqual(self.pnpm.read_text(), 'storeDir: /s\nminimumReleaseAge: 10080\n')
        self.assertEqual(self.uv.read_text(),
                         'index-strategy = "first-index"\nexclude-newer = "7 days"\n\n[pip]\nsystem = true\n')

    def test_xdg_config_home_is_respected(self):
        xdg = self.home / 'xdg'
        with patch.dict(os.environ, {'XDG_CONFIG_HOME': str(xdg)}):
            self.run_cli('--apply')
        self.assertTrue((xdg / 'pnpm/config.yaml').is_file() and (xdg / 'uv/uv.toml').is_file())
        self.assertFalse(self.pnpm.exists())

    def test_bad_days_is_rejected(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            dependency_cooldown.main(['--days', '0'])


if __name__ == '__main__':
    unittest.main()
