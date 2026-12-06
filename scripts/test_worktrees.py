"""Tests for scripts/worktrees.py: inspection, safe gc, dirty/unpushed protection and root-owned hint."""
import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import worktrees


def _git(cwd: Path, *args: str):
    subprocess.run(['git', '-C', str(cwd), *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class WorktreesTests(unittest.TestCase):
    def test_gc_removes_only_merged_clean_worktrees_and_keeps_dirty_or_unpushed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / 'demo'
            repo.mkdir()
            _git(repo, 'init', '-b', 'main')
            _git(repo, 'config', 'user.email', 'ci@example.com')
            _git(repo, 'config', 'user.name', 'CI')
            (repo / 'a.txt').write_text('one\n')
            _git(repo, 'add', 'a.txt')
            _git(repo, 'commit', '-m', 'init')

            # 1. Clean & merged worktree -> removable
            wt_clean = base / 'demo-clean'
            _git(repo, 'worktree', 'add', '-b', 'merged-clean', str(wt_clean), 'main')

            # 2. Dirty worktree -> NOT removable
            wt_dirty = base / 'demo-dirty'
            _git(repo, 'worktree', 'add', '-b', 'merged-dirty', str(wt_dirty), 'main')
            (wt_dirty / 'a.txt').write_text('dirty\n')

            # 3. Unmerged/unpushed commit -> NOT removable
            wt_unmerged = base / 'demo-unmerged'
            _git(repo, 'worktree', 'add', '-b', 'unmerged', str(wt_unmerged), 'main')
            (wt_unmerged / 'b.txt').write_text('new\n')
            _git(wt_unmerged, 'add', 'b.txt')
            _git(wt_unmerged, 'commit', '-m', 'unmerged commit')

            items = {Path(i['path']).name: i for i in worktrees.inspect_worktrees(repo)}
            self.assertTrue(items['demo-clean']['removable'])
            self.assertFalse(items['demo-dirty']['removable'])
            self.assertFalse(items['demo-unmerged']['removable'])

            # Dry-run removes nothing
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(worktrees.main(['--root', str(repo), '--gc']), 0)
            self.assertTrue(wt_clean.exists())
            self.assertIn('dry-run', buf.getvalue())

            # --gc --yes removes only demo-clean
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(worktrees.main(['--root', str(repo), '--gc', '--yes']), 0)
            self.assertFalse(wt_clean.exists())
            self.assertTrue(wt_dirty.exists())
            self.assertTrue(wt_unmerged.exists())

    def test_root_owned_worktree_prints_container_delete_hint_and_is_not_removed(self):
        fake = [{
            'path': '/work/demo-root', 'kind': 'worktree', 'branch': 'done',
            'clean': True, 'merged': True, 'pushed': True, 'owner': 'root',
            'root_owned': True, 'removable': False,
        }]
        buf = io.StringIO()
        with patch.object(worktrees, 'inspect_worktrees', return_value=fake), contextlib.redirect_stdout(buf):
            self.assertEqual(worktrees.main(['--root', '.', '--gc', '--yes']), 0)
        out = buf.getvalue()
        self.assertIn('docker run --rm', out)
        self.assertIn('no eligible', out)


if __name__ == '__main__':
    unittest.main()
