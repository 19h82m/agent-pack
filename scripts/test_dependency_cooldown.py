"""Tests for scripts/dependency_cooldown.py: nothing is written without --apply; the user's own values stay."""
import contextlib
import io
import os
import stat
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
        platform = patch.object(dependency_cooldown.sys, 'platform', 'linux')
        platform.start()
        self.addCleanup(platform.stop)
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

    def put(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, str):
            text = text.encode()
        path.write_bytes(text)

    def test_quoted_keys_count_as_set(self):
        self.put(self.npmrc, '"min-release-age" = 30\n')
        self.put(self.pnpm, '"minimumReleaseAge": 60\n')
        self.put(self.uv, '"exclude-newer" = "2 days"\n')
        out = self.run_cli('--apply')
        self.assertEqual(out.count('kept your own setting'), 3)
        self.assertEqual(self.npmrc.read_text(), '"min-release-age" = 30\n')
        self.assertEqual(self.pnpm.read_text(), '"minimumReleaseAge": 60\n')
        self.assertEqual(self.uv.read_text(), '"exclude-newer" = "2 days"\n')

    def test_uv_nested_exclude_newer_is_not_the_global_one(self):
        self.put(self.uv, '[[index]]\nname = "x"\nexclude-newer = "1 day"\n\n[pip]\nexclude-newer = "3 days"\n')
        self.run_cli('--apply')
        text = self.uv.read_text()
        self.assertTrue(text.startswith('exclude-newer = "7 days"\n\n[[index]]'))
        self.assertEqual(text.count('exclude-newer'), 3)

    def test_uv_that_does_not_parse_is_left_alone_with_the_line_to_add(self):
        self.put(self.uv, 'a = = 1\n')
        out = self.run_cli('--apply')
        self.assertEqual(self.uv.read_text(), 'a = = 1\n')
        self.assertIn('add this line by hand: exclude-newer = "7 days"', out)

    def test_uv_insertion_that_would_break_the_file_is_not_written(self):
        self.put(self.uv, 'x = [\n[1],\n]\n')
        out = self.run_cli('--apply')
        self.assertEqual(self.uv.read_text(), 'x = [\n[1],\n]\n')
        self.assertIn('uv: left', out)

    def test_pnpm_shapes_that_are_not_a_plain_block_mapping_are_left_alone(self):
        for text in ('{storeDir: /s}\n', '  storeDir: /s\n', '- a\n', 'a: 1\n---\nb: 2\n'):
            with self.subTest(text=text):
                self.put(self.pnpm, text)
                out = self.run_cli('--apply')
                self.assertEqual(self.pnpm.read_text(), text)
                self.assertIn('add this line by hand: minimumReleaseAge: 10080', out)

    def test_pnpm_leading_document_marker_and_nested_lines_are_edited(self):
        self.put(self.pnpm, '---\n# c\nstoreDir: /s\nlist:\n  - a\n')
        self.run_cli('--apply')
        self.assertEqual(self.pnpm.read_text(), '---\n# c\nstoreDir: /s\nlist:\n  - a\nminimumReleaseAge: 10080\n')

    def test_crlf_and_mode_are_kept(self):
        self.put(self.npmrc, b'registry=x\r\n')
        self.npmrc.chmod(0o600)
        self.run_cli('--apply')
        self.assertEqual(self.npmrc.read_bytes(), b'registry=x\r\nmin-release-age=7\r\n')
        self.assertEqual(self.npmrc.stat().st_mode & 0o777, 0o600)

    def test_a_symlink_is_written_through_to_its_target(self):
        real = self.home / 'dotfiles/npmrc'
        self.put(real, 'registry=x\n')
        self.npmrc.symlink_to(real)
        self.run_cli('--apply')
        self.assertTrue(self.npmrc.is_symlink())
        self.assertEqual(real.read_text(), 'registry=x\nmin-release-age=7\n')

    def test_the_shown_diff_hides_registry_tokens(self):
        self.put(self.npmrc, '//registry.npmjs.org/:_authToken=abcDEF123456\n')
        out = self.run_cli()
        self.assertNotIn('abcDEF123456', out)
        self.assertIn('_authToken=[REDACTED]', out)
        self.run_cli('--apply')
        self.assertIn('abcDEF123456', self.npmrc.read_text())

    def test_the_shown_diff_hides_quoted_and_yaml_credentials(self):
        secrets = {'"//registry.example/:_authToken"=abcDEF123456': 'abcDEF123456',
                   '//registry.example/:_authToken="abc def"': 'def',
                   '_auth: "x y zSECRET"': 'zSECRET', '_password: hunter2pw': 'hunter2pw',
                   '_auth: "abc \\" tailSECRET"': 'tailSECRET', "_authToken: 'it''s tailSECRET'": 'tailSECRET'}
        for line, secret in secrets.items():
            with self.subTest(line=line):
                self.put(self.npmrc, line + '\n')
                self.assertNotIn(secret, self.run_cli())
        self.put(self.pnpm, '_authToken: yamlSECRET\n')
        self.assertNotIn('yamlSECRET', self.run_cli())

    def test_new_files_follow_the_umask(self):
        old = os.umask(0o077)
        try:
            self.run_cli('--apply')
        finally:
            os.umask(old)
        for path in (self.npmrc, self.pnpm, self.uv):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600, path)

    def test_a_target_that_is_not_a_regular_file_is_left_alone(self):
        self.npmrc.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(self.npmrc)
        self.pnpm.mkdir(parents=True)
        out = self.run_cli('--apply')
        self.assertTrue(stat.S_ISFIFO(self.npmrc.lstat().st_mode))
        self.assertTrue(self.pnpm.is_dir())
        self.assertIn('npm: left', out)
        self.assertIn('pnpm: left', out)

    def test_pnpm_quoted_key_with_an_escape_is_left_alone(self):
        text = '"minimumReleaseAg\\u0065": 60\n'
        self.put(self.pnpm, text)
        out = self.run_cli('--apply')
        self.assertEqual(self.pnpm.read_text(), text)
        self.assertIn('add this line by hand: minimumReleaseAge: 10080', out)

    def test_mixed_line_endings_are_left_alone(self):
        self.put(self.npmrc, b'a=1\r\nb=2\n')
        out = self.run_cli('--apply')
        self.assertEqual(self.npmrc.read_bytes(), b'a=1\r\nb=2\n')
        self.assertIn('add this line by hand: min-release-age=7', out)

    def test_uv_insertion_that_parses_but_changes_a_string_is_not_written(self):
        text = 's = \"\"\"\n[x]\n\"\"\"\n'
        self.put(self.uv, text)
        out = self.run_cli('--apply')
        self.assertEqual(self.uv.read_text(), text)
        self.assertIn('uv: left', out)

    def test_pnpm_location_order_and_platforms(self):
        home = self.home
        with patch.object(dependency_cooldown.sys, 'platform', 'darwin'):
            self.assertEqual(dependency_cooldown._pnpm_config(home), home / 'Library/Preferences/pnpm/config.yaml')
            with patch.dict(os.environ, {'XDG_CONFIG_HOME': '/x'}):
                self.assertEqual(dependency_cooldown._pnpm_config(home), Path('/x/pnpm/config.yaml'))
        with patch.object(dependency_cooldown.sys, 'platform', 'linux'):
            self.assertEqual(dependency_cooldown._pnpm_config(home), home / '.config/pnpm/config.yaml')
            with patch.dict(os.environ, {'XDG_CONFIG_HOME': '/x', 'PNPM_CONFIG_HOME': '/p'}):
                self.assertEqual(dependency_cooldown._pnpm_config(home), Path('/p/config.yaml'))

    def test_an_abbreviated_apply_is_rejected(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            dependency_cooldown.main(['--app'])
        self.assertFalse(self.npmrc.exists())


if __name__ == '__main__':
    unittest.main()
