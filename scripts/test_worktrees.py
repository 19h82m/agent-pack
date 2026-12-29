"""Tests for scripts/worktrees.py: inspection, safe gc, dirty/unpushed protection and root-owned hint."""
import contextlib
import fcntl
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import session_guard
import worktrees


def _git(cwd: Path, *args: str):
    subprocess.run(['git', '-C', str(cwd), *args], check=True, capture_output=True)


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

    def repo_with_worktrees(self, base: Path, *names: str) -> tuple[Path, dict[str, Path]]:
        repo = base / 'demo'
        repo.mkdir()
        _git(repo, 'init', '-b', 'main')
        _git(repo, 'config', 'user.email', 'ci@example.com')
        _git(repo, 'config', 'user.name', 'CI')
        (repo / 'a.txt').write_text('one\n')
        _git(repo, 'add', 'a.txt')
        _git(repo, 'commit', '-m', 'init')
        paths = {}
        for name in names:
            paths[name] = base / f'demo-{name}'
            _git(repo, 'worktree', 'add', '-b', name, str(paths[name]), 'main')
        return repo, paths

    def test_a_worktree_a_live_session_holds_is_not_removable(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, paths = self.repo_with_worktrees(Path(tmp), 'busy', 'free')
            state = {'folders': {str(paths['busy']): {'pid': os.getpid(), 'start': session_guard.started(os.getpid()),
                                                      'at': time.time(), 'session': 's1', 'branch': 'busy'},
                                 str(paths['free']): {'pid': 2 ** 22 + 12345, 'start': 'long gone', 'at': time.time()}},
                     'files': {}}
            (repo / '.git' / session_guard.STATE).write_text(json.dumps(state))
            items = {Path(i['path']).name: i for i in worktrees.inspect_worktrees(repo)}
            self.assertFalse(items['demo-busy']['removable'])  # clean and merged, but a live session holds it
            self.assertTrue(items['demo-free']['removable'])  # its holder ended
            self.assertIn('held)', worktrees.describe(items['demo-busy']))
            self.assertNotIn('held', worktrees.describe(items['demo-free']))
            self.assertEqual(items['demo-busy']['holder'],
                             f'pid {os.getpid()}, last change 0 min ago; free after 30 min without a change')
            self.assertEqual(items['demo-free']['holder'], '')

    def test_a_live_holder_that_changed_nothing_for_idle_minutes_loses_a_clean_worktree(self):
        """The session guard's own rule (hold): one Claude Code process is one holder across /clear, so without it
        every worktree the process ever edited stays held until it exits (#323)."""
        with tempfile.TemporaryDirectory() as tmp:
            repo, paths = self.repo_with_worktrees(Path(tmp), 'idle', 'recent', 'dirty')
            (paths['dirty'] / 'left.txt').write_text('not committed\n')
            mine = {'pid': os.getpid(), 'start': session_guard.started(os.getpid()), 'session': 's1'}
            ages = {'idle': 31, 'recent': 29, 'dirty': 31}   # minutes since the holder's last change; idle_minutes is 30

            def inspect():
                state = {'folders': {str(paths[name]): {**mine, 'at': time.time() - minutes * 60, 'branch': name}
                                     for name, minutes in ages.items()}, 'files': {}}
                (repo / '.git' / session_guard.STATE).write_text(json.dumps(state))
                return {Path(i['path']).name: i for i in worktrees.inspect_worktrees(repo)}

            items = inspect()
            self.assertEqual({name: (i['held'], i['removable']) for name, i in items.items()},
                             {'demo-idle': (False, True), 'demo-recent': (True, False), 'demo-dirty': (True, False)})
            self.assertNotIn('held', worktrees.describe(items['demo-idle']))
            self.assertIn('held)', worktrees.describe(items['demo-dirty']))
            (repo / 'config').mkdir()   # the project's own limit counts
            (repo / 'config/agent-pack.json').write_text(json.dumps({'sessions': {'idle_minutes': 45}}))
            item = inspect()['demo-idle']
            self.assertEqual((item['held'], item['removable']), (True, False))
            self.assertIn('free after 45 min without a change', item['holder'])

    def test_unreadable_session_records_remove_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, paths = self.repo_with_worktrees(Path(tmp), 'one')
            (repo / '.git' / session_guard.STATE).write_text('{not json')
            item = worktrees.inspect_worktrees(repo)[0]
            self.assertFalse(item['removable'])
            self.assertIn('holders-unknown', worktrees.describe(item))
            (repo / '.git' / session_guard.STATE).unlink()  # no records at all: nobody holds it
            self.assertTrue(worktrees.inspect_worktrees(repo)[0]['removable'])

    def test_gc_yes_with_expect_removes_nothing_when_the_list_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, paths = self.repo_with_worktrees(Path(tmp), 'one', 'two')
            eligible = [i for i in worktrees.inspect_worktrees(repo) if i['removable']]
            key = worktrees.list_id(eligible[:1])  # the user approved the first one only
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                self.assertEqual(worktrees.main(['--root', str(repo), '--gc', '--yes', '--expect', key]), 2)
            self.assertIn('nothing removed', err.getvalue())
            self.assertTrue(all(p.exists() for p in paths.values()))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(worktrees.main(['--root', str(repo), '--gc', '--yes', '--expect', worktrees.list_id(eligible)]), 0)
            self.assertFalse(any(p.exists() for p in paths.values()))

    def test_gc_keeps_a_worktree_whose_holder_came_back_or_whose_records_are_busy(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, paths = self.repo_with_worktrees(Path(tmp).resolve(), 'back', 'free')
            records = repo / '.git' / session_guard.STATE
            real = worktrees.inspect_worktrees

            def gc():
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(worktrees.main(['--root', str(repo), '--gc', '--yes']), 0)
                return out.getvalue()

            with open(f'{records}.lock', 'a') as lock, patch.object(session_guard, 'LOCK_WAIT', 0.05):
                fcntl.flock(lock, fcntl.LOCK_EX)
                out = gc()
            for path in paths.values():
                self.assertIn(f'kept: {path} (the session records are locked by another process; try again)', out)
                self.assertTrue(path.exists())

            def then_back(root):
                items = real(root)
                records.write_text(json.dumps({'folders': {str(paths['back']): {
                    'pid': os.getpid(), 'start': session_guard.started(os.getpid()), 'at': time.time()}}, 'files': {}}))
                return items

            with patch.object(worktrees, 'inspect_worktrees', then_back):
                out = gc()
            self.assertIn(f"kept: {paths['back']} (held by a live session (pid {os.getpid()}, ", out)
            self.assertIn(f"removed: {paths['free']}", out)
            self.assertEqual([p.exists() for p in paths.values()], [True, False])

    def test_gc_reserves_the_folder_while_git_removes_it(self):
        """A holder that comes back between the last read of the records and the removal is refused (#326)."""
        with tempfile.TemporaryDirectory() as tmp:
            repo, paths = self.repo_with_worktrees(Path(tmp).resolve(), 'one')
            holder = subprocess.Popen(['sleep', '60'])
            self.addCleanup(lambda: (holder.kill(), holder.wait()))
            real, answers = worktrees.git, []

            def meanwhile(cwd, *args):
                if args[:2] == ('worktree', 'remove'):
                    with patch.object(session_guard, 'client_pid', lambda: holder.pid):
                        answers.append(session_guard.hook({
                            'hook_event_name': 'PreToolUse', 'session_id': 's1', 'cwd': str(repo), 'tool_name': 'Edit',
                            'tool_input': {'file_path': str(paths['one'] / 'a.txt')}}).get('hookSpecificOutput', {}))
                return real(cwd, *args)

            with patch.object(worktrees, 'git', meanwhile), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(worktrees.main(['--root', str(repo), '--gc', '--yes']), 0)
            self.assertFalse(paths['one'].exists())
            self.assertEqual([answer.get('permissionDecision') for answer in answers], ['deny'])
            self.assertIn(f"{paths['one']} is being removed", answers[0]['permissionDecisionReason'])

    def test_a_removal_that_runs_longer_than_the_idle_time_keeps_its_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, paths = self.repo_with_worktrees(Path(tmp).resolve(), 'one')
            item = next(i for i in worktrees.inspect_worktrees(repo) if i['path'] == str(paths['one']))
            record = {'pid': os.getpid(), 'start': session_guard.started(os.getpid()), 'at': 0, 'session': '', 'branch': 'one'}
            records = repo / '.git' / session_guard.STATE
            records.write_text(json.dumps({'folders': {str(paths['one']): {**record, 'removing': True}}, 'files': {}}))
            with self.assertRaises(worktrees.Kept) as kept, worktrees.removing(repo, item):
                self.fail('a second removal took the folder of a running one')
            self.assertIn('held by a live session', str(kept.exception))
            self.assertFalse(next(i for i in worktrees.inspect_worktrees(repo) if i['path'] == str(paths['one']))['removable'])
            records.write_text(json.dumps({'folders': {str(paths['one']): record}, 'files': {}}))   # an idle session
            with worktrees.removing(repo, item):
                pass

    def test_gc_prunes_only_the_approved_missing_worktree_not_a_held_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, paths = self.repo_with_worktrees(Path(tmp), 'free', 'busy')
            state = {'folders': {str(paths['busy'].resolve()): {'pid': os.getpid(),
                                                                'start': session_guard.started(os.getpid()),
                                                                'at': 0, 'session': 's1', 'branch': 'busy'}},
                     'files': {}}
            (repo / '.git' / session_guard.STATE).write_text(json.dumps(state))
            for p in paths.values():
                subprocess.run(['rm', '-rf', str(p)], check=True)
            items = {Path(i['path']).name: i for i in worktrees.inspect_worktrees(repo)}
            self.assertTrue(items['demo-free']['removable'])
            self.assertFalse(items['demo-busy']['removable'])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(worktrees.main(['--root', str(repo), '--gc', '--yes']), 0)
            listed = subprocess.run(['git', '-C', str(repo), 'worktree', 'list', '--porcelain'], check=True,
                                    capture_output=True, text=True).stdout
            self.assertNotIn(str(paths['free'].resolve()), listed)
            self.assertIn(str(paths['busy'].resolve()), listed)  # the held registration survives

    def test_a_locked_worktree_is_never_removable_missing_or_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, paths = self.repo_with_worktrees(Path(tmp), 'free', 'kept', 'gonekept')
            _git(repo, 'worktree', 'lock', str(paths['kept']))
            _git(repo, 'worktree', 'lock', str(paths['gonekept']), '--reason', 'usb disk')
            subprocess.run(['rm', '-rf', str(paths['gonekept'])], check=True)
            items = {Path(i['path']).name: i for i in worktrees.inspect_worktrees(repo)}
            self.assertTrue(items['demo-free']['removable'])
            self.assertFalse(items['demo-kept']['removable'])
            self.assertFalse(items['demo-gonekept']['removable'])
            self.assertIn('locked', worktrees.describe(items['demo-gonekept']))
            eligible = [i for i in items.values() if i['removable']]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(worktrees.main(['--root', str(repo), '--gc', '--yes', '--expect', worktrees.list_id(eligible)]), 0)
            listed = subprocess.run(['git', '-C', str(repo), 'worktree', 'list', '--porcelain'], check=True,
                                    capture_output=True, text=True).stdout
            self.assertNotIn(str(paths['free'].resolve()), listed)
            self.assertIn(str(paths['kept'].resolve()), listed)
            self.assertIn(str(paths['gonekept'].resolve()), listed)

    def test_a_prunable_worktree_is_kept_when_the_holder_records_are_unreadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, paths = self.repo_with_worktrees(Path(tmp), 'gone')
            (repo / '.git' / session_guard.STATE).write_text('{not json')
            subprocess.run(['rm', '-rf', str(paths['gone'])], check=True)
            item = worktrees.inspect_worktrees(repo)[0]
            self.assertEqual(item['kind'], 'prunable')
            self.assertFalse(item['removable'])
            (repo / '.git' / session_guard.STATE).unlink()
            self.assertTrue(worktrees.inspect_worktrees(repo)[0]['removable'])

    def test_a_branch_whose_upstream_is_gone_is_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            remote = base / 'remote.git'
            subprocess.run(['git', 'init', '--bare', '-b', 'main', str(remote)], check=True, capture_output=True)
            repo, paths = self.repo_with_worktrees(base, 'topic')
            _git(repo, 'remote', 'add', 'origin', str(remote))
            _git(paths['topic'], 'push', '-u', 'origin', 'topic')
            self.assertFalse(worktrees.inspect_worktrees(repo)[0]['gone'])
            _git(remote, 'branch', '-D', 'topic')
            _git(repo, 'fetch', '--prune', 'origin')
            item = worktrees.inspect_worktrees(repo)[0]
            self.assertTrue(item['gone'])
            self.assertIn('upstream-gone', worktrees.describe(item))


if __name__ == '__main__':
    unittest.main()
