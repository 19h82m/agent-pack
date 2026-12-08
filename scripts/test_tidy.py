"""Tests for scripts/tidy.py: the plan it shows, the user's choices, and that nothing changes without a choice."""
import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import tidy


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def _commit(cwd: Path, name: str):
    (cwd / name).write_text(name + '\n')
    _git(cwd, 'add', name)
    _git(cwd, 'commit', '-qm', name)


class TidyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        origin = base / 'origin.git'
        _git(base, 'init', '-q', '--bare', '-b', 'main', str(origin))
        self.repo = base / 'demo'
        _git(base, 'clone', '-q', str(origin), str(self.repo))
        for repo in (self.repo,):
            _git(repo, 'config', 'user.email', 'ci@example.com')
            _git(repo, 'config', 'user.name', 'CI')
        _commit(self.repo, 'a.txt')
        _git(self.repo, 'push', '-q', '-u', 'origin', 'main')
        # done and wt-done are pushed and then merged on the remote (by another clone); wip stays local.
        for branch in ('done', 'wt-done', 'wip'):
            _git(self.repo, 'switch', '-q', '-c', branch, 'main')
            _commit(self.repo, f'{branch}.txt')
            if branch != 'wip':
                _git(self.repo, 'push', '-q', '-u', 'origin', branch)
        _git(self.repo, 'switch', '-q', 'main')
        _git(self.repo, 'branch', 'fresh', 'main')  # new work, no commits of its own yet
        self.worktree = base / 'demo-wt'
        _git(self.repo, 'worktree', 'add', '-q', str(self.worktree), 'wt-done')
        other = base / 'other'
        _git(base, 'clone', '-q', str(origin), str(other))
        _git(other, 'config', 'user.email', 'ci@example.com')
        _git(other, 'config', 'user.name', 'CI')
        _git(other, 'merge', '-q', '--no-ff', '-m', 'merge', 'origin/done', 'origin/wt-done')
        _git(other, 'push', '-q', 'origin', 'main')
        self.origin = origin

    def tearDown(self):
        self.tmp.cleanup()

    def run_tidy(self, *args, answers=None):
        replies = iter(answers or [])
        ask = (lambda prompt: next(replies)) if answers is not None else None
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch('sys.stdin', io.StringIO()):  # no terminal
            code = tidy.main(['--root', str(self.repo), *args], ask=ask)
        return code, out.getvalue()

    def branches(self):
        return set(_git(self.repo, 'for-each-ref', '--format=%(refname:short)', 'refs/heads').split())

    def test_plan_shows_merged_worktrees_branches_main_and_remote_branches(self):
        plan = tidy.make_plan(self.repo)
        self.assertEqual(plan['base'], 'origin/main')
        self.assertEqual([Path(w['path']).name for w in plan['worktrees']], ['demo-wt'])
        self.assertEqual([b['name'] for b in plan['branches']], ['done', 'wt-done'])  # not main, wip or fresh
        self.assertEqual([b['worktree'] for b in plan['branches']], [None, str(self.worktree.resolve())])
        self.assertEqual(plan['main']['action'], 'ff')
        self.assertEqual(plan['main']['behind'], 3)
        self.assertEqual(plan['remote'], ['origin/done', 'origin/wt-done'])

    def test_a_locked_worktree_and_a_fresh_worktree_are_kept(self):
        _git(self.repo, 'worktree', 'lock', '--reason', 'claude session', str(self.worktree))
        fresh = Path(self.tmp.name) / 'demo-fresh'
        _git(self.repo, 'worktree', 'add', '-q', '-b', 'fresh-wt', str(fresh), 'main')
        plan = tidy.make_plan(self.repo)
        self.assertEqual(plan['worktrees'], [])
        self.assertEqual(sorted(Path(p).name for p in plan['kept']), ['demo-fresh', 'demo-wt'])

    def test_without_a_terminal_or_yes_it_only_shows(self):
        before = (self.branches(), _git(self.repo, 'rev-parse', 'main'))
        code, out = self.run_tidy()
        self.assertEqual(code, 0)
        self.assertIn('demo-wt', out)
        self.assertIn('nothing changed', out)
        self.assertEqual((self.branches(), _git(self.repo, 'rev-parse', 'main')), before)
        self.assertTrue(self.worktree.exists())

    def test_the_user_chooses_each_group_and_a_held_branch_is_skipped(self):
        code, out = self.run_tidy(answers=['n', 'y', 'y'])
        self.assertEqual(code, 0)
        self.assertTrue(self.worktree.exists())
        self.assertEqual(self.branches(), {'main', 'wip', 'fresh', 'wt-done'})  # wt-done is checked out in demo-wt
        self.assertIn('wt-done: checked out in', out)
        self.assertEqual(_git(self.repo, 'rev-parse', 'main'), _git(self.repo, 'rev-parse', 'origin/main'))
        remote = _git(self.repo, 'ls-remote', '--heads', str(self.origin))
        self.assertIn('refs/heads/done', remote)  # remote branches are only listed, never deleted

    def test_removing_the_worktree_frees_its_branch_and_numbers_pick_items(self):
        code, _ = self.run_tidy(answers=['y', '2', 'n'])
        self.assertEqual(code, 0)
        self.assertFalse(self.worktree.exists())
        self.assertEqual(self.branches(), {'main', 'wip', 'fresh', 'done'})
        self.assertNotEqual(_git(self.repo, 'rev-parse', 'main'), _git(self.repo, 'rev-parse', 'origin/main'))

    def test_a_dirty_main_checkout_is_not_fast_forwarded(self):
        (self.repo / 'a.txt').write_text('changed\n')
        plan = tidy.make_plan(self.repo)
        self.assertNotEqual(plan['main']['action'], 'ff')
        self.assertIn('uncommitted', plan['main']['reason'])

    def test_yes_applies_everything(self):
        code, _ = self.run_tidy('--yes')
        self.assertEqual(code, 0)
        self.assertFalse(self.worktree.exists())
        self.assertEqual(self.branches(), {'main', 'wip', 'fresh'})
        self.assertEqual(_git(self.repo, 'rev-parse', 'main'), _git(self.repo, 'rev-parse', 'origin/main'))


if __name__ == '__main__':
    unittest.main()
