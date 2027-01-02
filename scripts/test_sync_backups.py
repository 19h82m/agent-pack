"""Round-trip recovery, failure recovery, edit guards, and archive isolation."""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import sync_agents as sa
import sync_backups as sb
from test_preview_sync import LEGACY_HOOK


class BackupTests(unittest.TestCase):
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

    def latest(self):
        # Only backup folders: the .gitignore beside them can have the same or a later modification time.
        folders = [path for path in (self.root / sb.BACKUPS).iterdir() if path.is_dir()]
        return sorted(folders, key=lambda p: p.stat().st_mtime_ns)[-1]

    def manifest(self, folder=None):
        return json.loads(((folder or self.latest()) / 'manifest.json').read_text())

    def assert_before_restored(self, manifest):
        for entry in manifest['entries']:
            self.assertEqual(sb.fingerprint(self.root / entry['path']), entry['before'], entry['path'])

    def test_initial_sync_round_trip_and_manifest_permissions(self):
        sa.sync_pack(self.root)
        folder = self.latest()
        manifest = self.manifest()
        self.assertEqual(manifest['status'], 'complete')
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual((folder / 'manifest.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual((folder.parent.stat().st_mode & 0o777), 0o700)
        self.assertIn('.claude/rules/demo.md', {e['path'] for e in manifest['entries']})
        self.assertTrue(sa.sync_pack(self.root, rollback=folder.name))
        self.assert_before_restored(manifest)
        self.assertEqual(self.manifest(folder)['status'], 'rolled-back')
        self.assertEqual(sa.sync_pack(self.root, rollback=folder.name), [])

    def test_update_delete_and_source_edit_round_trip(self):
        command = self.root / 'config/commands/review.md'
        command.write_text('Review this.\n')
        sa.sync_pack(self.root)
        command.unlink()
        source = self.root / '.agents/rules/demo.md'
        source.write_text(source.read_text() + 'New decision.\n')
        sa.sync_pack(self.root)
        folder = self.latest()
        manifest = self.manifest(folder)
        self.assertTrue(any(e['after'] is None for e in manifest['entries']))
        sa.sync_pack(self.root, rollback=folder.name)
        self.assert_before_restored(manifest)
        self.assertIn('New decision.', source.read_text())
        self.assertFalse(command.exists())

    def test_antigravity_outputs_round_trip(self):
        sa.sync_pack(self.root)
        original = (self.root / '.agents/mcp_config.json').read_text()
        (self.root / 'config/agent-pack.json').write_text(json.dumps({
            'mcpServers': {'local': {'command': 'example', 'antigravity': True}}}))
        # An agent file an older pack wrote: this sync deletes it and the rollback brings it back.
        retired = self.root / '.agents/agents/reviewer.md'
        retired.parent.mkdir(parents=True)
        retired.write_text('old agent\n')
        state = json.loads((self.root / sa.STATE).read_text())
        (self.root / sa.STATE).write_text(sa.json_text({**state, '.agents/agents/reviewer.md': sa.digest('old agent\n')}))
        sa.sync_pack(self.root)
        self.assertFalse(retired.exists())
        folder = self.latest()
        paths = {entry['path'] for entry in self.manifest(folder)['entries']}
        self.assertLessEqual({'.agents/mcp_config.json', '.agents/agents/reviewer.md'}, paths)
        sa.sync_pack(self.root, rollback=folder.name)
        self.assertEqual((self.root / '.agents/mcp_config.json').read_text(), original)
        self.assertEqual(retired.read_text(), 'old agent\n')
        for path in ('.agents/agents/a/agent.md', '.agents/settings.json', '.agents/agents/../x.md'):
            with self.assertRaises(ValueError):
                sb.safe_path(self.root, path)

    def test_migration_restores_directory_modes_symlinks_and_legacy_hook(self):
        directory = self.root / '.claude/skills'
        directory.mkdir(parents=True)
        personal = directory / 'personal.bin'
        personal.write_bytes(b'\x00\xff\r\n')
        personal.chmod(0o600)
        (directory / 'pointer').symlink_to('/not-followed')
        hook = self.root / '.codex/hooks.json'
        hook.parent.mkdir()
        hook.write_text(LEGACY_HOOK)
        sa.sync_pack(self.root, migrate=True)
        folder = self.latest()
        manifest = self.manifest(folder)
        self.assertTrue(directory.is_symlink())
        sa.sync_pack(self.root, rollback=folder.name)
        self.assert_before_restored(manifest)
        self.assertFalse(directory.is_symlink())
        self.assertEqual(personal.read_bytes(), b'\x00\xff\r\n')
        self.assertEqual(personal.stat().st_mode & 0o777, 0o600)
        self.assertEqual(str((directory / 'pointer').readlink()), '/not-followed')
        self.assertEqual(hook.read_text(), LEGACY_HOOK)

    def test_subsequent_edit_blocks_entire_rollback(self):
        sa.sync_pack(self.root)
        folder = self.latest()
        path = self.root / 'AGENTS.md'
        path.write_text(path.read_text() + 'Later edit.\n')
        before = sb.fingerprint(self.root)
        with self.assertRaisesRegex(ValueError, 'subsequent edits'):
            sa.sync_pack(self.root, rollback=folder.name)
        self.assertEqual(before, sb.fingerprint(self.root))

    def test_corrupt_payload_blocks_entire_rollback(self):
        sa.sync_pack(self.root)
        folder = self.latest()
        for index, entry in enumerate(self.manifest(folder)['entries']):
            if entry['before'] and entry['before']['kind'] == 'file':
                (folder / 'before' / str(index)).write_text('damaged')
                break
        before = sb.fingerprint(self.root)
        with self.assertRaisesRegex(ValueError, 'payload damaged'):
            sa.sync_pack(self.root, rollback=folder.name)
        self.assertEqual(before, sb.fingerprint(self.root))

    def test_failure_before_backup_complete_does_not_modify_outputs(self):
        path = self.root / 'AGENTS.md'
        with patch.object(sb, 'copy_node', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'):
                sa.sync_pack(self.root)
        self.assertEqual(path.read_text(), '# Project\n')
        self.assertFalse((self.root / '.codex/config.toml').exists())

    def test_partial_sync_can_be_recovered(self):
        install = sb.install_target
        calls = 0
        def fail_second(path, target):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError('injected I/O failure')
            install(path, target)
        with patch.object(sb, 'install_target', side_effect=fail_second):
            with self.assertRaisesRegex(ValueError, 'Synchronization incomplete; backup'):
                sa.sync_pack(self.root)
        folder = self.latest()
        manifest = self.manifest(folder)
        self.assertEqual(manifest['status'], 'pending')
        sa.sync_pack(self.root, rollback=folder.name)
        self.assert_before_restored(manifest)

    def test_damaged_manifest_path_repository_and_id_rejected(self):
        sa.sync_pack(self.root)
        folder = self.latest()
        original = self.manifest(folder)
        for relative in ('../outside', '/tmp/outside', '.git/config'):
            manifest = json.loads(json.dumps(original))
            manifest['entries'][0]['path'] = relative
            (folder / 'manifest.json').write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, 'backup path'):
                sa.sync_pack(self.root, rollback=folder.name)
        manifest = json.loads(json.dumps(original))
        manifest['root'] = '/another/repository'
        (folder / 'manifest.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'different repository'):
            sa.sync_pack(self.root, rollback=folder.name)
        with self.assertRaisesRegex(ValueError, 'Invalid backup ID'):
            sa.sync_pack(self.root, rollback='../escape')

    def test_symlink_parent_refused(self):
        sa.sync_pack(self.root)
        folder = self.latest()
        directory = self.root / '.codex'
        directory.rename(self.root / 'moved-codex')
        directory.symlink_to('moved-codex')
        with self.assertRaisesRegex(ValueError, 'Symlink parent'):
            sa.sync_pack(self.root, rollback=folder.name)

    def test_preview_check_and_noop_sync_do_not_create_backups(self):
        sa.sync_pack(self.root, preview=True)
        sa.sync_pack(self.root, check=True)
        self.assertFalse((self.root / sb.BACKUPS).exists())
        sa.sync_pack(self.root)
        folders = sorted((self.root / sb.BACKUPS).iterdir())
        sa.sync_pack(self.root)
        self.assertEqual(folders, sorted((self.root / sb.BACKUPS).iterdir()))

    def test_unchanged_text_preserves_line_endings_and_permissions(self):
        sa.sync_pack(self.root)
        path = self.root / 'opencode.json'
        path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        path.chmod(0o600)
        before = sb.fingerprint(path)
        folders = list((self.root / sb.BACKUPS).iterdir())
        self.assertEqual(sa.sync_pack(self.root, preview=True), [])
        self.assertEqual(sa.sync_pack(self.root), [])
        self.assertEqual(sb.fingerprint(path), before)
        self.assertEqual(list((self.root / sb.BACKUPS).iterdir()), folders)

    def test_noop_sync_does_not_require_writable_mounts(self):
        sa.sync_pack(self.root)
        with patch.object(sa.os, "statvfs", side_effect=OSError("read-only mount")):
            self.assertEqual(sa.sync_pack(self.root), [])

    def test_rule_change_does_not_need_write_access_to_unchanged_adapters(self):
        import os
        from types import SimpleNamespace
        sa.sync_pack(self.root)
        source = self.root / '.agents/rules/demo.md'
        source.write_text(source.read_text() + 'New rule decision.\n')
        def mount(path):
            relative = str(Path(path).resolve().relative_to(self.root.resolve()))
            return SimpleNamespace(f_flag=os.ST_RDONLY if relative.startswith(('.codex', '.claude')) else 0)
        with patch.object(sa.os, 'statvfs', side_effect=mount):
            sa.sync_pack(self.root)
        self.assertEqual(sa.sync_pack(self.root, check=True), [])
        self.assertIn('New rule decision.', (self.root / 'AGENTS.md').read_text())

    def test_changed_adapter_still_requires_write_access(self):
        import os
        from types import SimpleNamespace
        sa.sync_pack(self.root)
        (self.root / 'config/agent-pack.json').write_text(json.dumps({'mcpServers': {'local': {'command': 'example'}}}))
        before = sb.fingerprint(self.root)
        def mount(path):
            return SimpleNamespace(f_flag=os.ST_RDONLY if Path(path).resolve() == (self.root / '.codex').resolve() else 0)
        with patch.object(sa.os, 'statvfs', side_effect=mount):
            with self.assertRaisesRegex(OSError, 'Read-only destination .codex/config.toml'):
                sa.sync_pack(self.root)
        self.assertEqual(before, sb.fingerprint(self.root))

    def test_rollback_does_not_require_valid_sources_and_cli_modes(self):
        sa.sync_pack(self.root)
        folder = self.latest()
        (self.root / 'config/agent-pack.json').write_text('not json')
        code = "import sys;sys.path.insert(0,sys.argv[1]);import sync_agents as s;from pathlib import Path;s.ROOT=Path(sys.argv[2]);sys.argv=['sync']+sys.argv[3:];raise SystemExit(s.main())"
        command = [sys.executable, '-B', '-c', code, str(sa.ROOT / 'scripts'), str(self.root), '--rollback', folder.name]
        result = subprocess.run(command + ['--migrate'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('restored:', result.stdout)

    def test_interrupted_rollback_can_be_retried(self):
        sa.sync_pack(self.root)
        folder = self.latest()
        manifest = self.manifest(folder)
        real_remove = sb.remove
        calls = 0
        def fail_second(path):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError('interrupted rollback')
            real_remove(path)
        with patch.object(sb, 'remove', side_effect=fail_second):
            with self.assertRaisesRegex(OSError, 'interrupted rollback'):
                sa.sync_pack(self.root, rollback=folder.name)
        self.assertEqual(self.manifest(folder)['status'], 'rolling-back')
        sa.sync_pack(self.root, rollback=folder.name)
        self.assert_before_restored(manifest)

    def test_later_link_change_blocks_rollback(self):
        sa.sync_pack(self.root)
        folder = self.latest()
        path = self.root / '.claude/skills'
        path.unlink()
        path.symlink_to('../personal-skills')
        with self.assertRaisesRegex(ValueError, 'subsequent edits'):
            sa.sync_pack(self.root, rollback=folder.name)
        self.assertEqual(str(path.readlink()), '../personal-skills')

    def test_bootstrap_copies_pack_sources_without_local_files_or_memory(self):
        import bootstrap
        from check_memory import inspect_memory
        source = self.root / 'template'
        import shutil
        for relative in bootstrap.PACK_TREES:
            shutil.copytree(sa.ROOT / relative, source / relative, symlinks=True,
                            ignore=shutil.ignore_patterns('__pycache__'))
        from test_bootstrap import copy_pack_files
        copy_pack_files(sa.ROOT, source)
        private_paths = ['.agents/sync-backups/old/private', '.claude/settings.local.json',
                         '.agents/private-local.txt', 'config/private-local.json', 'docs/private-local.md',
                         '.github/workflows/private-local.yml', 'scripts/.env', 'scripts/helper.local.py']
        for relative in private_paths:
            path = source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('synthetic local marker')
        (source / 'docs/agent-memory/sessions').mkdir(parents=True)
        (source / 'docs/agent-memory/sessions/2026-01-01-pack.md').write_text('pack handoff')
        (source / 'docs/agent-memory/pack-note.md').write_text('pack note')
        (source / 'docs/agent-memory/README.md').write_text('## Index\n\n| Note | Topic | Status | Updated |\n|---|---|---|---|\n'
                                                            '| [Pack note](pack-note.md) | Pack | approved | 2026-01-01 |\n')
        target = self.root / 'new-project'
        with patch.object(bootstrap, 'ROOT', source):
            with contextlib.redirect_stdout(io.StringIO()):
                bootstrap.bootstrap(target)
        for relative in private_paths:
            self.assertFalse((target / relative).exists(), relative)
        self.assertEqual((target / 'README.md').read_text(), (source / 'templates/README.md').read_text())
        self.assertEqual(sorted(p.name for p in (target / 'docs/agent-memory').iterdir()), ['CONTRACT.md', 'README.md'])
        self.assertNotIn('pack-note', (target / 'docs/agent-memory/README.md').read_text())
        self.assertEqual(sa.sync_pack(target, check=True), [])
        self.assertEqual(inspect_memory(target / 'docs/agent-memory')[0], [])
        self.assertTrue((target / '.agents/skills/ap-handoff/SKILL.md').is_file())
        self.assertTrue((target / '.codex/agents/ap-explorer.toml').is_file())

    def test_archives_ignore_themselves_in_git(self):
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        (self.root / '.gitignore').write_text('build/\n')
        sa.sync_pack(self.root)
        status = subprocess.run(['git', '-C', str(self.root), 'status', '--porcelain', '--untracked-files=all'],
                                capture_output=True, text=True, check=True).stdout
        self.assertNotIn(sb.BACKUPS, status)
        self.assertEqual((self.root / sb.BACKUPS / '.gitignore').read_text(), '*\n')
        sa.prune_backups(self.root, 0, 0, apply=True)
        self.assertTrue((self.root / sb.BACKUPS / '.gitignore').is_file())

    def test_rolled_back_id_cannot_be_reused_after_another_sync(self):
        sa.sync_pack(self.root)
        folder = self.latest()
        sa.sync_pack(self.root, rollback=folder.name)
        sa.sync_pack(self.root)
        with self.assertRaisesRegex(ValueError, 'already rolled back'):
            sa.sync_pack(self.root, rollback=folder.name)

    def fake_run(self, stamp, status):
        folder = self.root / sb.BACKUPS / f'{stamp}-{uuid.uuid4().hex[:12]}'
        folder.mkdir(parents=True)
        (folder / 'manifest.json').write_text(json.dumps({'status': status}))
        return folder.name

    def test_prune_respects_both_thresholds_and_dry_run(self):
        old = [self.fake_run(f'2020010{day}T000000Z', 'complete') for day in range(1, 5)]
        recent = self.fake_run(datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ'), 'complete')
        # The two newest runs are kept: the recent one and old[3].
        self.assertEqual(sa.prune_backups(self.root, 2, 30), old[2::-1])
        self.assertTrue((self.root / sb.BACKUPS / old[0]).is_dir())
        self.assertEqual(sa.prune_backups(self.root, 0, 30, apply=True), old[::-1])
        self.assertEqual(sorted(p.name for p in (self.root / sb.BACKUPS).iterdir()), [recent])

    def test_prune_keeps_interrupted_and_unreadable_runs(self):
        pending = self.fake_run('20200101T000000Z', 'pending')
        recovering = self.fake_run('20200102T000000Z', 'rolling-back')
        broken = self.fake_run('20200103T000000Z', 'complete')
        (self.root / sb.BACKUPS / broken / 'manifest.json').write_text('{')
        rolled = self.fake_run('20200104T000000Z', 'rolled-back')
        self.assertEqual(sa.prune_backups(self.root, 0, 0, apply=True), [rolled])
        self.assertEqual(sorted(p.name for p in (self.root / sb.BACKUPS).iterdir()), [pending, recovering, broken])


if __name__ == '__main__':
    unittest.main()
