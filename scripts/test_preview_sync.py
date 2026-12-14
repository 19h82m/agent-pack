"""Preview must match apply, preserve input files, and retain conflict checks."""
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import sync_agents as sa

LEGACY_HOOK = '{"hooks": [{"command": "python3 \\"${CLAUDE_PROJECT_DIR}/scripts/context_watch.py\\" --hook"}]}'


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for rel in ['.agents/rules', 'config/commands']:
            (self.root / rel).mkdir(parents=True)
        (self.root / 'config/agent-pack.json').write_text('{}')
        (self.root / 'AGENTS.md').write_text('# Project\n')
        (self.root / '.agents/rules/demo.md').write_text('---\nalwaysApply: true\n---\nOriginal.\n')

    def tearDown(self):
        self.tmp.cleanup()

    def snapshot(self):
        result = {}
        for path in self.root.rglob('*'):
            if path.is_symlink():
                value = ('symlink', str(path.readlink()))
            elif path.is_file():
                value = ('file', path.read_bytes(), path.stat().st_mtime_ns)
            else:
                value = ('directory', path.stat().st_mtime_ns)
            result[str(path.relative_to(self.root))] = value
        return result

    def preview(self, **kwargs):
        before = self.snapshot()
        changes = sa.sync_pack(self.root, preview=True, **kwargs)
        self.assertEqual(before, self.snapshot())
        return changes

    def assert_matches_apply(self, changes, **kwargs):
        sa.sync_pack(self.root, **kwargs)
        for _, rel, _, after in changes:
            path = self.root / rel
            if after is None:
                self.assertFalse(path.exists() or path.is_symlink(), rel)
            elif after[0] == 'symlink':
                self.assertEqual(str(path.readlink()), after[1], rel)
            else:
                self.assertEqual(path.read_text(), after[1], rel)
        self.assertEqual(sa.sync_pack(self.root, preview=True), [])

    def test_fresh_preview_matches_apply_including_state_and_links(self):
        changes = self.preview()
        operations = {rel: op for op, rel, _, _ in changes}
        self.assertEqual(operations['.claude/rules/demo.md'], 'create')
        self.assertEqual(operations['AGENTS.md'], 'update')
        self.assertEqual(operations[sa.STATE], 'create')
        self.assertEqual(operations['.claude/skills'], 'create')
        self.assert_matches_apply(changes)

    def test_check_and_preview_report_the_same_paths(self):
        changes = self.preview()
        self.assertEqual(sa.sync_pack(self.root, check=True), [rel for _, rel, _, _ in changes])
        self.assert_matches_apply(changes)
        # A fresh checkout needs no local baseline: tracked outputs alone are in sync.
        self.assertEqual(sa.sync_pack(self.root, check=True), [])

    def test_check_reports_legacy_hook_using_the_preview_path(self):
        sa.sync_pack(self.root)
        legacy = self.root / '.codex/hooks.json'
        legacy.write_text(LEGACY_HOOK)
        self.assertEqual(sa.sync_pack(self.root, check=True), ['.codex/hooks.json'])
        # Codex's import from Claude writes this file again, so the error names the setting.
        with self.assertRaisesRegex(ValueError, 'external-agent-import-sync-enabled = false'):
            sa.sync_pack(self.root)
        self.assert_matches_apply(self.preview(migrate=True), migrate=True)

    def test_rule_edit_reaches_agents_in_preview(self):
        sa.sync_pack(self.root)
        path = self.root / '.agents/rules/demo.md'
        path.write_text(path.read_text() + 'New decision.\n')
        changes = self.preview()
        after = {rel: value for _, rel, _, value in changes}
        self.assertEqual(set(after), {'AGENTS.md'})
        self.assertIn('New decision.', after['AGENTS.md'][1])
        self.assert_matches_apply(changes)

    def test_scoped_rule_and_generated_deletions(self):
        rule = self.root / '.agents/rules/demo.md'
        rule.write_text('---\npaths:\n  - "src/*.py"\n---\nScoped.\n')
        command = self.root / 'config/commands/review.md'
        command.write_text('Review the changes.\n')
        self.assert_matches_apply(self.preview())
        command.unlink()
        rule.unlink()
        changes = self.preview()
        deleted = {rel for op, rel, _, _ in changes if op == 'delete'}
        self.assertIn('.claude/rules/demo.md', deleted)
        self.assertIn('.agents/skills/review/SKILL.md', deleted)
        self.assert_matches_apply(changes)

    def test_errors_do_not_produce_a_misleading_plan(self):
        sa.sync_pack(self.root)
        (self.root / '.agents/rules/demo.md').write_text('---\nglobs:\n  - "src/*.py"\n---\nCursor metadata.\n')
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'globs is Cursor-only'):
            sa.sync_pack(self.root, preview=True)
        self.assertEqual(before, self.snapshot())

    def test_unmanaged_and_edited_outputs_still_block_preview(self):
        path = self.root / 'opencode.json'
        path.write_text('{"model":"personal"}')
        with self.assertRaisesRegex(ValueError, 'Unmanaged file'):
            sa.sync_pack(self.root, preview=True)
        path.unlink()
        sa.sync_pack(self.root)
        path.write_text('{"model":"personal"}')
        with self.assertRaisesRegex(ValueError, 'Edited generated file'):
            sa.sync_pack(self.root, preview=True)

    def test_own_hook_mentioning_claude_variable_is_not_legacy(self):
        hooks = self.root / '.codex/hooks.json'
        hooks.parent.mkdir()
        hooks.write_text('{"command": "echo ${CLAUDE_PROJECT_DIR}/tools/lint.py"}')
        self.assertFalse(sa.legacy_codex_hook(hooks.read_text()))
        self.assertFalse(sa.legacy_codex_hook('CLAUDE_PROJECT_DIR/scripts/notify.py'))  # not JSON
        self.assertTrue(sa.legacy_codex_hook(LEGACY_HOOK))
        self.assertFalse(sa.legacy_codex_hook('{"command": "echo \\"${CLAUDE_PROJECT_DIR}/scripts/notify.py\\""}'))
        with self.assertRaisesRegex(ValueError, 'Unmanaged file would be overwritten: .codex/hooks.json'):
            sa.sync_pack(self.root, migrate=True)

    def test_migration_preview_preserves_directory_and_legacy_hook(self):
        path = self.root / '.claude/skills'
        path.mkdir(parents=True)
        (path / 'personal.md').write_text('Keep me')
        legacy = self.root / '.codex/hooks.json'
        legacy.parent.mkdir()
        legacy.write_text(LEGACY_HOOK)
        with self.assertRaisesRegex(ValueError, 'use --migrate'):
            sa.sync_pack(self.root, preview=True)
        changes = self.preview(migrate=True)
        plan = {rel: (op, before, after) for op, rel, before, after in changes}
        self.assertEqual(plan['.claude/skills'][1][0], 'directory')
        # the legacy Claude hook is replaced by the pack's Codex hook, not deleted
        self.assertEqual(plan['.codex/hooks.json'][0], 'update')
        self.assertIn('--client codex', plan['.codex/hooks.json'][2][1])
        self.assert_matches_apply(changes, migrate=True)

    def test_diff_output_and_missing_final_newline(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            sa.print_preview([('update', 'demo', ('file', 'old'), ('file', 'new'))])
        self.assertIn('UPDATE (1):', output.getvalue())
        self.assertIn('--- a/demo\n+++ b/demo', output.getvalue())
        self.assertIn('-old\n\\ No newline at end of file', output.getvalue())
        self.assertIn('+new\n\\ No newline at end of file', output.getvalue())

    def test_cli_preview_exit_status_and_exclusive_modes(self):
        code = "import sys;sys.path.insert(0,sys.argv[1]);import sync_agents as s;from pathlib import Path;s.ROOT=Path(sys.argv[2]);sys.argv=['sync']+sys.argv[3:];raise SystemExit(s.main())"
        command = [sys.executable, '-B', '-c', code, str(sa.ROOT / 'scripts'), str(self.root)]
        before = self.snapshot()
        result = subprocess.run(command + ['--preview'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('CREATE', result.stdout)
        self.assertEqual(before, self.snapshot())
        result = subprocess.run(command + ['--preview', '--check'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        (self.root / 'opencode.json').write_text('personal')
        result = subprocess.run(command + ['--preview'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, '')


if __name__ == '__main__':
    unittest.main()
