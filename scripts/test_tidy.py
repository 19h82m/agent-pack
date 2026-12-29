"""Tests for scripts/tidy.py: the plan it shows, the user's choices, and that nothing changes without a choice."""
import contextlib
import fcntl
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import session_guard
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
        self.assertEqual(sorted((Path(p).name, why) for p, why in plan['kept']),
                         [('demo-fresh', 'no commits of its own'), ('demo-wt', 'locked')])

    def test_without_a_terminal_it_only_shows(self):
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
        self.assertIn('kept branch wt-done: checked out in', out)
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

    def test_yes_to_every_question_applies_everything(self):
        code, _ = self.run_tidy(answers=['y', 'y', 'y'])
        self.assertEqual(code, 0)
        self.assertFalse(self.worktree.exists())
        self.assertEqual(self.branches(), {'main', 'wip', 'fresh'})
        self.assertEqual(_git(self.repo, 'rev-parse', 'main'), _git(self.repo, 'rev-parse', 'origin/main'))

    def test_there_is_no_option_to_delete_without_asking(self):
        for option in ('--yes', '--dry-run'):
            with self.subTest(option), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                tidy.main(['--root', str(self.repo), option])

    def test_without_origin_nothing_is_planned(self):
        # Before, the base fell back to HEAD and every clean worktree looked merged.
        _git(self.repo, 'remote', 'remove', 'origin')
        code, out = self.run_tidy(answers=['y', 'y', 'y'])
        self.assertEqual(code, 1)
        self.assertIn('no origin default branch', out)
        self.assertTrue(self.worktree.exists())
        self.assertIn('done', self.branches())

    def test_a_failed_fetch_warns_and_uses_the_last_fetched_state(self):
        tidy.make_plan(self.repo)  # fetch the merge once
        _git(self.repo, 'remote', 'set-url', 'origin', str(Path(self.tmp.name) / 'gone.git'))
        _, out = self.run_tidy()
        self.assertIn('WARN fetch failed', out)
        self.assertIn('demo-wt', out)

    def test_a_branch_whose_upstream_was_pruned_is_still_deleted(self):
        # GitHub deletes the head branch after the merge; fetch --prune then removes origin/done.
        _git(self.repo, 'push', '-q', 'origin', '--delete', 'done')
        code, out = self.run_tidy(answers=['n', '1', 'n'])  # main stays behind, so `git branch -d` would refuse
        self.assertEqual(code, 0, out)
        self.assertNotIn('done', self.branches())

    def test_a_branch_that_moved_after_the_plan_is_kept(self):
        plan = tidy.make_plan(self.repo)
        _git(self.repo, 'switch', '-q', 'done')
        _commit(self.repo, 'late.txt')
        _git(self.repo, 'switch', '-q', 'main')
        self.assertEqual(tidy.delete_branch(plan, plan['branches'][0]), 'it moved since the plan')
        self.assertIn('done', self.branches())

    def test_main_not_checked_out_is_fast_forwarded_only_if_it_did_not_move(self):
        _git(self.repo, 'switch', '-q', '--detach')
        plan = tidy.make_plan(self.repo)
        self.assertEqual(plan['main']['action'], 'ff')
        old = _git(self.repo, 'rev-parse', 'main')
        _git(self.repo, 'switch', '-q', 'main')
        _commit(self.repo, 'late.txt')  # another session commits on main after the plan
        self.assertEqual(tidy.fast_forward(plan), 'main moved since the plan')
        _git(self.repo, 'reset', '-q', '--hard', old)
        _git(self.repo, 'switch', '-q', '--detach')
        self.assertEqual(tidy.fast_forward(plan), '')  # through update-ref, with the planned old value
        self.assertEqual(_git(self.repo, 'rev-parse', 'main'), _git(self.repo, 'rev-parse', 'origin/main'))

    def test_a_main_with_commits_of_its_own_is_not_fast_forwarded(self):
        _commit(self.repo, 'local.txt')
        plan = tidy.make_plan(self.repo)
        self.assertIsNone(plan['main']['action'])
        self.assertIn('not in origin/main', plan['main']['reason'])

    def test_run_from_a_linked_worktree_keeps_it_and_works_from_the_main_checkout(self):
        plan = tidy.make_plan(self.worktree)
        self.assertEqual(plan['root'], self.repo.resolve())
        self.assertEqual(plan['worktrees'], [])
        self.assertEqual(plan['kept'], [(str(self.worktree.resolve()), 'you are in it')])

    @unittest.skipUnless(Path('/proc/self/cwd').exists() or shutil.which('lsof'), 'needs /proc or lsof')
    def test_a_worktree_a_process_works_in_is_kept(self):
        agent = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], cwd=self.worktree)
        try:
            plan = tidy.make_plan(self.repo)
        finally:
            agent.kill()
            agent.wait()
        self.assertEqual(plan['worktrees'], [])
        self.assertIn(f'(pid {agent.pid})', plan['kept'][0][1])

    def test_a_worktree_only_its_live_holder_keeps_is_listed_as_kept_with_the_holder(self):
        """Clean, merged and pushed, so nothing but the session guard's record keeps it: the plan says so instead of
        `Worktrees to remove: none` alone (#323)."""
        records = self.repo / '.git' / session_guard.STATE
        mine = {'pid': os.getpid(), 'start': session_guard.started(os.getpid()), 'session': 's1', 'branch': 'wt-done'}

        def plan_with(at):
            records.write_text(json.dumps({'folders': {str(self.worktree.resolve()): {**mine, 'at': at}}, 'files': {}}))
            return tidy.make_plan(self.repo)

        plan = plan_with(time.time())
        self.assertEqual(plan['worktrees'], [])
        self.assertEqual(plan['kept'], [(str(self.worktree.resolve()), f'held by a live session (pid {os.getpid()}, '
                                         'last change 0 min ago; free after 30 min without a change)')])
        _, out = self.run_tidy()
        self.assertIn(f'kept: {self.worktree.resolve()} (held by a live session (pid {os.getpid()}, ', out)
        plan = plan_with(time.time() - 31 * 60)   # idle past sessions.idle_minutes: free, as for the session guard
        self.assertEqual([Path(w['path']).name for w in plan['worktrees']], ['demo-wt'])
        self.assertEqual(plan['kept'], [])
        records.write_text('{not json')
        plan = tidy.make_plan(self.repo)
        self.assertEqual(plan['worktrees'], [])
        self.assertEqual(plan['kept'], [(str(self.worktree.resolve()), 'the session records cannot be read')])

    def test_a_holder_that_came_back_after_the_plan_keeps_its_worktree(self):
        """The user answers a plan that is minutes old; the guard writes the holder's record before its edit, so the
        folder can still be clean when tidy looks."""
        records = self.repo / '.git' / session_guard.STATE
        mine = {'pid': os.getpid(), 'start': session_guard.started(os.getpid()), 'session': 's1', 'branch': 'wt-done'}

        def record(at):
            records.write_text(json.dumps({'folders': {str(self.worktree.resolve()): {**mine, 'at': at}}, 'files': {}}))

        record(time.time() - 31 * 60)
        plan = tidy.make_plan(self.repo)
        w = plan['worktrees'][0]
        record(time.time())
        self.assertEqual(tidy.remove_worktree(plan, w), f'held by a live session (pid {os.getpid()}, last change 0 min ago; '
                                                         'free after 30 min without a change)')
        records.write_text('{not json')
        self.assertEqual(tidy.remove_worktree(plan, w), 'the session records cannot be read')
        self.assertTrue(self.worktree.exists())
        record(time.time() - 31 * 60)
        self.assertEqual(tidy.remove_worktree(plan, w), '')
        self.assertFalse(self.worktree.exists())

    def test_a_holder_that_comes_back_during_the_removal_is_refused_and_told(self):
        """Its record would be written between the last read of the records and `git worktree remove` (#326)."""
        holder = subprocess.Popen(['sleep', '60'])
        self.addCleanup(lambda: (holder.kill(), holder.wait()))
        path, records = str(self.worktree.resolve()), self.repo / '.git' / session_guard.STATE
        records.write_text(json.dumps({'folders': {path: {
            'pid': holder.pid, 'start': session_guard.started(holder.pid), 'session': 's1', 'at': 0}}, 'files': {}}))
        plan = tidy.make_plan(self.repo)
        real, answers = tidy.git, []

        def meanwhile(cwd, *args):
            if args[:2] == ('worktree', 'remove'):
                for mode in ('block', 'warn'):
                    with patch.object(session_guard, 'client_pid', lambda: holder.pid), \
                            patch.object(session_guard, 'settings',
                                         lambda root=None, mode=mode: {**session_guard.DEFAULTS, 'same_folder': mode}):
                        answers.append(session_guard.hook({
                            'hook_event_name': 'PreToolUse', 'session_id': 's1', 'cwd': str(self.repo),
                            'tool_name': 'Edit',
                            'tool_input': {'file_path': f'{path}/a.txt'}}).get('hookSpecificOutput', {}))
            return real(cwd, *args)

        with patch.object(tidy, 'git', meanwhile):
            self.assertEqual(tidy.remove_worktree(plan, plan['worktrees'][0]), '')
        self.assertFalse(self.worktree.exists())
        self.assertEqual([answer.get('permissionDecision') for answer in answers], ['deny', 'deny'])
        for answer in answers:
            self.assertIn(f'{path} is being removed', answer['permissionDecisionReason'])
            self.assertIn('worktree add', answer['permissionDecisionReason'])
        self.assertEqual(json.loads(records.read_text())['folders'], {})

    def test_busy_session_records_keep_the_worktree(self):
        gone = Path(self.tmp.name) / 'demo-gone'
        _git(self.repo, 'worktree', 'add', '-q', '--detach', str(gone), _git(self.repo, 'rev-parse', 'origin/done'))
        shutil.rmtree(gone)
        plan = tidy.make_plan(self.repo)
        self.assertEqual({w['kind'] for w in plan['worktrees']}, {'worktree', 'prunable'})
        with open(self.repo / '.git' / f'{session_guard.STATE}.lock', 'a') as lock, \
                patch.object(session_guard, 'LOCK_WAIT', 0.05):
            fcntl.flock(lock, fcntl.LOCK_EX)
            for w in plan['worktrees']:
                self.assertEqual(tidy.remove_worktree(plan, w),
                                 'the session records are locked by another process; try again')
        listed = _git(self.repo, 'worktree', 'list', '--porcelain')
        self.assertTrue(self.worktree.exists())
        self.assertIn(str(gone.resolve()), listed)

    def test_a_removal_that_git_refuses_gives_the_folder_back_to_its_holder(self):
        path, records = str(self.worktree.resolve()), self.repo / '.git' / session_guard.STATE
        mine = {'pid': os.getpid(), 'start': session_guard.started(os.getpid()), 'session': 's1', 'at': 0}
        records.write_text(json.dumps({'folders': {path: mine}, 'files': {}}))
        plan = tidy.make_plan(self.repo)
        _git(self.repo, 'worktree', 'lock', path)
        self.assertIn('FAILED', tidy.remove_worktree(plan, plan['worktrees'][0]))
        self.assertEqual(json.loads(records.read_text())['folders'], {path: mine})

    def test_a_missing_worktree_whose_holder_appeared_after_the_plan_is_not_pruned(self):
        shutil.rmtree(self.worktree)
        plan = tidy.make_plan(self.repo)
        w = plan['worktrees'][0]
        self.assertEqual(w['kind'], 'prunable')
        (self.repo / '.git' / session_guard.STATE).write_text(json.dumps({'folders': {str(self.worktree.resolve()): {
            'pid': os.getpid(), 'start': session_guard.started(os.getpid()), 'at': 0}}, 'files': {}}))
        self.assertIn('held by a live session', tidy.remove_worktree(plan, w))
        self.assertIn(str(self.worktree.resolve()), _git(self.repo, 'worktree', 'list', '--porcelain'))

    def test_a_reason_that_outlasts_the_holder_is_named_instead_of_it(self):
        """`free after 30 min` would promise a worktree that stays anyway: new work, the folder tidy runs in."""
        fresh = Path(self.tmp.name) / 'demo-fresh'
        _git(self.repo, 'worktree', 'add', '-q', '-b', 'fresh-wt', str(fresh), 'main')
        mine = {'pid': os.getpid(), 'start': session_guard.started(os.getpid()), 'at': time.time()}
        (self.repo / '.git' / session_guard.STATE).write_text(json.dumps(
            {'folders': {str(fresh.resolve()): mine, str(self.worktree.resolve()): mine}, 'files': {}}))
        plan = tidy.make_plan(self.repo)
        self.assertEqual(sorted((Path(p).name, why.split(' (')[0]) for p, why in plan['kept']),
                         [('demo-fresh', 'no commits of its own'), ('demo-wt', 'held by a live session')])
        plan = tidy.make_plan(self.worktree)
        self.assertIn((str(self.worktree.resolve()), 'you are in it'), plan['kept'])

    def test_a_held_worktree_with_work_of_its_own_gets_no_kept_line(self):
        records = self.repo / '.git' / session_guard.STATE
        records.write_text(json.dumps({'folders': {str(self.worktree.resolve()): {
            'pid': os.getpid(), 'start': session_guard.started(os.getpid()), 'at': time.time()}}, 'files': {}}))
        (self.worktree / 'left.txt').write_text('not committed\n')
        plan = tidy.make_plan(self.repo)
        self.assertEqual((plan['worktrees'], plan['kept']), ([], []))

    def test_ignored_files_are_shown_before_removal(self):
        (Path(self.tmp.name) / 'ignore').write_text('.env\n')
        _git(self.repo, 'config', 'core.excludesFile', str(Path(self.tmp.name) / 'ignore'))
        (self.worktree / '.env').write_text('X=1\n')
        _, out = self.run_tidy()
        self.assertIn('ignored files go with it: .env', out)

    def test_choosing_one_missing_worktree_prunes_only_that_one(self):
        sha = _git(self.repo, 'rev-parse', 'origin/done')
        gone = [Path(self.tmp.name) / name for name in ('demo-gone1', 'demo-gone2')]
        for path in gone:
            _git(self.repo, 'worktree', 'add', '-q', '--detach', str(path), sha)
            shutil.rmtree(path)
        plan = tidy.make_plan(self.repo)
        missing = [w for w in plan['worktrees'] if w['kind'] == 'prunable']
        self.assertEqual(len(missing), 2)
        self.assertEqual(tidy.remove_worktree(plan, missing[0]), '')
        listed = _git(self.repo, 'worktree', 'list', '--porcelain')
        self.assertEqual(listed.count('prunable'), 1)

    def test_a_missing_detached_worktree_with_unmerged_commits_is_kept(self):
        path = Path(self.tmp.name) / 'demo-lost'
        _git(self.repo, 'worktree', 'add', '-q', '--detach', str(path), 'wip')
        shutil.rmtree(path)
        plan = tidy.make_plan(self.repo)
        self.assertIn((str(path.resolve()), 'folder missing, commits not merged'), plan['kept'])

    def test_a_lock_or_new_ignored_files_after_the_plan_keep_the_worktree(self):
        plan = tidy.make_plan(self.repo)
        w = plan['worktrees'][0]
        (Path(self.tmp.name) / 'ignore').write_text('.env\n')
        _git(self.repo, 'config', 'core.excludesFile', str(Path(self.tmp.name) / 'ignore'))
        (self.worktree / '.env').write_text('X=1\n')
        self.assertEqual(tidy.remove_worktree(plan, w), 'new ignored files: .env')
        sha = _git(self.repo, 'rev-parse', 'origin/done')
        gone = Path(self.tmp.name) / 'demo-gone'
        _git(self.repo, 'worktree', 'add', '-q', '--detach', str(gone), sha)
        shutil.rmtree(gone)
        plan = tidy.make_plan(self.repo)
        missing = next(w for w in plan['worktrees'] if w['kind'] == 'prunable')
        _git(self.repo, 'worktree', 'lock', str(gone))
        self.assertEqual(tidy.remove_worktree(plan, missing), 'locked')

    def test_main_being_rebased_in_a_worktree_is_not_fast_forwarded(self):
        _git(self.repo, 'switch', '-q', '--detach')
        rebasing = Path(self.tmp.name) / 'demo-rebase'
        _git(self.repo, 'worktree', 'add', '-q', str(rebasing), 'main')
        (rebasing / 'a.txt').write_text('edit\n')
        _git(rebasing, 'commit', '-qam', 'edit')
        # A failing --exec stops the rebase after its pick: HEAD is detached, the tree clean (portable, no editor).
        subprocess.run(['git', '-C', str(rebasing), 'rebase', '-q', '--exec', 'false', 'HEAD~1'], capture_output=True)
        self.assertTrue((Path(_git(rebasing, 'rev-parse', '--absolute-git-dir')) / 'rebase-merge').is_dir())
        _git(rebasing, 'reset', '-q', '--hard', 'HEAD~1')  # main itself has no commits of its own
        _git(self.repo, 'update-ref', 'refs/heads/main', _git(rebasing, 'rev-parse', 'HEAD'))
        plan = tidy.make_plan(self.repo)
        self.assertIsNone(plan['main']['action'])
        self.assertIn('being rebased', plan['main']['reason'])


if __name__ == '__main__':
    unittest.main()
