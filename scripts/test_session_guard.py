"""scripts/session_guard.py: one folder for one live session, and the same file changed in two worktrees."""
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import session_guard as sg


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name).resolve() / 'app'
        self.repo.mkdir()
        self.git('init', '-q', '-b', 'main')
        for rel in ('one.py', 'two.py'):
            (self.repo / rel).write_text('1\n')
        (self.repo / '.gitignore').write_text('reports/\n')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'x')
        self.side = self.repo.with_name('app-side')
        self.git('worktree', 'add', '-q', '-b', 'side', str(self.side))
        # Two sessions: real processes, so that one can end.
        self.procs = {name: subprocess.Popen(['sleep', '60']) for name in ('a', 'b')}
        self.addCleanup(lambda: [self.end(name) for name in self.procs])
        self.settings = dict(sg.DEFAULTS)
        mock = patch.object(sg, 'settings', lambda root=None: self.settings)
        mock.start()
        self.addCleanup(mock.stop)

    def end(self, name):
        self.procs[name].kill()
        self.procs[name].wait()

    def git(self, *args, at=None):
        return subprocess.run(['git', '-C', str(at or self.repo), '-c', 'user.name=T', '-c', 'user.email=t@example.com', *args],
                              check=True, capture_output=True, text=True).stdout

    def call(self, who, tool, given, session=None, event='PreToolUse'):
        with patch.object(sg, 'client_pid', lambda: self.procs[who].pid):
            answer = sg.hook({'hook_event_name': event, 'session_id': session or f'{who * 8}-1', 'cwd': str(self.repo),
                              'tool_name': tool, 'tool_input': given}).get('hookSpecificOutput', {})
        return answer.get('permissionDecision', 'allow'), answer.get('permissionDecisionReason') or answer.get('additionalContext')

    def edit(self, who, path, **more):
        return self.call(who, 'Edit', {'file_path': str(path)}, **more)

    def bash(self, who, command):
        return self.call(who, 'Bash', {'command': command})

    def test_the_second_session_is_sent_to_a_worktree_that_works(self):
        self.assertEqual(self.edit('a', self.repo / 'one.py'), ('allow', None))
        decision, text = self.edit('b', self.repo / 'two.py')
        self.assertEqual(decision, 'deny')
        self.assertIn('branch main', text)
        command = next(line for line in text.splitlines() if line.startswith('git '))
        subprocess.run(command, shell=True, check=True, capture_output=True)
        self.assertEqual(self.edit('b', self.repo.with_name('app-bbbbbbbb') / 'two.py'), ('allow', None))
        self.assertIn('app-bbbbbbbb-2', self.edit('b', self.repo / 'two.py')[1])   # a free name each time
        self.assertEqual(self.edit('a', self.repo / 'two.py')[0], 'allow')

    def test_the_folder_of_the_file_counts_and_not_the_folder_of_the_session(self):
        self.edit('a', self.side / 'one.py')
        self.assertEqual(self.edit('b', self.repo / 'two.py')[0], 'allow')
        self.assertEqual(self.edit('b', self.side / 'new/deep.py')[0], 'deny')
        self.assertEqual(self.edit('b', self.side / '..notes')[0], 'deny')
        self.assertEqual(self.edit('b', Path(self.tmp.name) / 'outside.txt'), ('allow', None))

    def test_one_process_is_one_session_after_clear(self):
        self.edit('a', self.repo / 'one.py')
        self.assertEqual(self.edit('a', self.repo / 'one.py', session='after-clear')[0], 'allow')
        self.assertEqual(self.edit('b', self.repo / 'one.py', session='after-clear')[0], 'deny')   # resumed while a lives
        (self.repo / 'one.py').write_text('a\n')
        self.end('a')
        self.assertEqual(self.edit('b', self.repo / 'one.py', session='after-clear'), ('allow', None))   # its own changes

    def test_an_ended_session_frees_the_folder_and_its_changes_are_named(self):
        self.edit('a', self.repo / 'one.py')
        (self.repo / 'one.py').write_text('a\n')
        self.end('a')
        decision, text = self.edit('b', self.repo / 'two.py')
        self.assertEqual(decision, 'allow')
        self.assertIn('uncommitted changes of a session that ended: one.py', text)
        self.assertEqual(self.edit('b', self.repo / 'two.py'), ('allow', None))   # said once

    def test_an_idle_session_keeps_only_a_folder_with_uncommitted_changes(self):
        self.edit('a', self.repo / 'one.py')
        (self.repo / 'one.py').write_text('a\n')
        later = time.time() + self.settings['idle_minutes'] * 60 + 5
        with patch.object(sg.time, 'time', lambda: later):
            self.assertEqual(self.edit('b', self.repo / 'two.py')[0], 'deny')
            self.git('commit', '-qam', 'done')
            self.assertEqual(self.edit('b', self.repo / 'two.py'), ('allow', None))
            self.assertEqual(self.edit('a', self.repo / 'one.py')[0], 'deny')   # now it is the other way round

    def test_git_commands_that_change_the_folder_count(self):
        self.edit('a', self.side / 'one.py')
        side = self.side
        for command in (f'cd {side} && git commit -qam x', f'git -C {side} reset --hard', f'cd {side}\ngit stash',
                        f'cd {side.parent}; cd {side.name} && X=1 git -c a=b checkout -q main',
                        f"cat > f <<'E'\nit's\nE\ncd {side} && git add -A", f'git -C {side} checkout-index -f -a',
                        f'git --git-dir={side}/.git --work-tree={side} add -A', f'git --work-tree {side} add -A',
                        f'if true; then git -C {side} add -A; fi', f'cd {side}; (cd {self.repo}); git add -A',
                        f'git -C {side} commit -n -m x', f'git -C {side} commit -am --dry-run', f'git -C {side} add -- -n'):
            with self.subTest(command=command):
                self.assertEqual(self.bash('b', command)[0], 'deny')
        for command in (f'cd {side} && git status', f'git -C {side} log', f'git -C {side} stash list', f'cd {side} && ls',
                        f"cat <<'E'\ncd {side}\ngit reset --hard\nE", f'cd {side}; cd "$X" && git commit',
                        f'echo "git -C {side} reset"', f'cd {side} && git push', f"git -C {side} log 'open",
                        f'(cd {side}); git add -A', f'(cd {side} && ls) && git add -A', f'git -C {side} clean -nd',
                        f'git -C {side} add --dry-run .', f'git -C {side} commit -m -m --dry-run', f'git -C {side} apply --check p'):
            with self.subTest(command=command):
                self.assertEqual(self.bash('b', command), ('allow', None))

    def test_a_refused_call_takes_none_of_its_folders(self):
        self.edit('a', self.repo / 'one.py')
        self.assertEqual(self.bash('b', f'git -C {self.side} add -A && git add -A')[0], 'deny')
        self.assertEqual(self.edit('a', self.side / 'one.py'), ('allow', None))

    def test_a_call_refused_at_the_last_moment_gives_back_the_other_repository(self):
        new = self.repo.with_name('new')
        new.mkdir()
        self.git('init', '-q', '-b', 'main', at=new)
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        real, first = sg.take, [True]

        def race(common, *args):
            if common == self.repo / '.git' and first:
                first.pop()
                self.edit('c', self.repo / 'one.py')   # after b looked at the folder, before b takes it
            return real(common, *args)
        with patch.object(sg, 'take', race):
            self.assertEqual(self.bash('b', f'git -C {new} add -A && git add -A')[0], 'deny')
        self.assertEqual(self.edit('a', new / 'one.py'), ('allow', None))
        self.end('a')
        sg.main(['release', str(self.repo)])
        first.append(True)

        def race_with_own(common, *args):
            if common == self.repo / '.git' and first:
                self.edit('b', new / 'two.py')   # a parallel call of b itself, which goes on
            return race(common, *args)
        with patch.object(sg, 'take', race_with_own):
            self.assertEqual(self.bash('b', f'git -C {new} add -A && git add -A')[0], 'deny')
        self.assertEqual(self.edit('c', new / 'one.py')[0], 'deny')

    def test_a_holder_whose_process_cannot_be_looked_up_keeps_its_folder(self):
        with patch.object(sg, 'PROC', Path('/nonexistent')):
            self.edit('a', self.repo / 'one.py')
            holder = json.loads((self.repo / '.git' / sg.STATE).read_text())['folders'][str(self.repo)]
            with patch.object(sg.subprocess, 'run', side_effect=subprocess.TimeoutExpired('ps', 1)):
                self.assertTrue(sg.alive(holder))
            self.end('a')
            self.assertFalse(sg.alive(holder))

    def test_git_never_runs_under_the_lock(self):
        real, ran = sg.git, []

        def unlocked(folder, *args):
            with open(self.repo / '.git' / f'{sg.STATE}.lock', 'a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)   # BlockingIOError when the hook holds it
            ran.append(args[0])
            return real(folder, *args)
        (self.side / 'one.py').write_text('side\n')
        self.edit('a', self.repo / 'one.py')
        (self.repo / 'one.py').write_text('a\n')
        with patch.object(sg, 'git', unlocked):
            self.assertEqual(self.edit('b', self.repo / 'two.py')[0], 'deny')
            self.end('a')
            self.assertIn('session that ended', self.edit('b', self.repo / 'one.py')[1])
        self.assertIn('status', ran)

    def test_a_folder_taken_while_it_was_looked_at_is_refused(self):
        self.edit('a', self.repo / 'one.py')
        self.end('a')
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        real, first = sg.uncommitted, [True]

        def meanwhile(top):
            if first.pop() if first else False:
                self.edit('c', self.repo / 'one.py')
            return real(top)
        with patch.object(sg, 'uncommitted', meanwhile):
            self.assertEqual(self.edit('b', self.repo / 'two.py')[0], 'deny')

    def test_a_slow_git_does_not_outlast_the_hook(self):
        self.edit('a', self.repo / 'one.py')
        with patch.object(sg, 'deadline', time.monotonic() - 1):
            self.assertIsNone(sg.git(self.repo, 'status'))
        (self.side / 'two.py').write_text('side\n')
        real = sg.elsewhere

        def late(*args):
            with patch.object(sg, 'deadline', time.monotonic() - 1):
                return real(*args)
        with patch.object(sg, 'elsewhere', late):
            self.assertEqual(self.edit('a', self.repo / 'two.py'), ('allow', None))
        self.assertIn('two.py: side', self.edit('a', self.repo / 'two.py')[1])   # not noted as looked up
        run = subprocess.run

        def slow(command, **more):
            if 'merge-base' in command or '--porcelain' in command and 'worktree' in command:
                raise subprocess.TimeoutExpired(command, 4)
            return run(command, **more)
        (self.side / 'new.py').write_text('side\n')
        with patch.object(sg.subprocess, 'run', slow):
            self.assertEqual(self.edit('a', self.repo / 'new.py'), ('allow', None))
        self.assertIn('new.py: side', self.edit('a', self.repo / 'new.py')[1])
        with patch.object(sg, 'own_worktree', lambda *args: sg.git(self.repo, 'merge-base')), \
                patch.object(sg.subprocess, 'run', slow):
            self.assertIn('too slowly', self.edit('b', self.repo / 'one.py')[1])

    def test_a_repository_without_a_commit_gets_no_worktree_command(self):
        new = self.repo.with_name('new')
        new.mkdir()
        self.git('init', '-q', '-b', 'main', at=new)
        self.edit('a', new / 'one.py')
        decision, text = self.edit('b', new / 'two.py')
        self.assertEqual(decision, 'deny')
        self.assertIn('no commit yet', text)
        self.assertNotIn('worktree add', text)

    def test_the_client_is_found_above_a_shell_with_and_without_proc(self):
        client = Path(self.tmp.name) / 'claude'
        client.write_text('import os, subprocess, sys\nprint(os.getpid(), flush=True)\n'
                          'subprocess.run(["sh", "-c", \'"$0" -B -c "$1"; true\', sys.executable, sys.argv[1]])\n')
        for proc in ('/proc', '/nonexistent'):
            with self.subTest(proc=proc):
                code = (f'import sys; sys.path.insert(0, {str(Path(sg.__file__).parent)!r}); import session_guard as s; '
                        f's.PROC = s.Path({proc!r}); print(s.client_pid())')
                pids = subprocess.run([sys.executable, str(client), code], capture_output=True, text=True).stdout.split()
                self.assertEqual(len(pids), 2)
                self.assertEqual(pids[0], pids[1])

    def test_ignored_files_and_git_internals_hold_nothing(self):
        self.edit('a', self.repo / 'reports/a.md')
        self.edit('a', self.repo / '.git/info/exclude')
        self.assertEqual(self.edit('b', self.repo / 'one.py'), ('allow', None))
        self.assertEqual(self.edit('a', self.repo / 'reports/a.md'), ('allow', None))

    def test_a_file_changed_in_another_worktree_is_named_once(self):
        (self.side / 'one.py').write_text('side\n')
        decision, text = self.edit('a', self.repo / 'one.py')
        self.assertEqual(decision, 'allow')
        self.assertIn(f'- one.py: side ({self.side})', text)
        self.assertEqual(self.edit('a', self.repo / 'one.py'), ('allow', None))
        self.assertEqual(self.edit('a', self.repo / 'two.py'), ('allow', None))
        self.git('commit', '-qam', 'side', at=self.side)   # committed there counts as well, and so does a new file
        (self.side / 'new.py').write_text('1\n')
        self.end('a')
        self.assertIn('- one.py: side', self.edit('b', self.repo / 'one.py')[1])
        self.assertIn('- new.py: side', self.edit('b', self.repo / 'new.py')[1])

    def test_old_and_ignored_paths_are_not_named(self):
        (self.side / 'one.py').write_text('side\n')
        old = time.time() - (self.settings['recent_days'] * 86400 + 60)
        os.utime(self.side / 'one.py', (old, old))
        self.assertEqual(self.edit('a', self.repo / 'one.py'), ('allow', None))
        (self.side / 'two.py').write_text('side\n')
        self.settings['ignore_paths'] = ['two.*']
        self.assertEqual(self.edit('a', self.repo / 'two.py'), ('allow', None))

    def test_a_commit_names_files_changed_through_the_shell(self):
        (self.side / 'one.py').write_text('side\n')
        (self.repo / 'one.py').write_text('main\n')
        self.assertIsNone(self.bash('a', 'git add one.py')[1])
        self.assertIn('- one.py: side', self.bash('a', 'git commit -m x')[1])

    def test_a_staged_change_undone_on_disk_still_counts(self):
        for at in (self.repo, self.side):
            (at / 'one.py').write_text('staged\n')
            self.git('add', 'one.py', at=at)
            (at / 'one.py').write_text('1\n')
        self.assertIn('- one.py: side', self.bash('a', 'git commit -m x')[1])

    def test_modes(self):
        self.edit('a', self.repo / 'one.py')
        self.settings['same_folder'] = 'warn'
        decision, text = self.edit('b', self.repo / 'two.py')
        self.assertEqual(decision, 'allow')
        self.assertIn('in use by another live session', text)
        self.settings.update(same_folder='off', same_file='off')
        (self.side / 'two.py').write_text('side\n')
        self.assertEqual(self.edit('b', self.repo / 'two.py'), ('allow', None))
        self.settings = dict(sg.DEFAULTS)
        with patch.dict(os.environ, AGENT_PACK_SESSION_GUARD='0'):
            self.assertEqual(self.edit('b', self.repo / 'two.py'), ('allow', None))

    def test_session_start_names_the_folders_of_the_others(self):
        self.edit('a', self.side / 'one.py')
        self.assertEqual(self.call('a', None, {}, event='SessionStart')[1], None)
        text = self.call('b', None, {}, event='SessionStart')[1]
        self.assertIn(f'- {self.side}: branch side, pid {self.procs["a"].pid}', text)
        later = time.time() + self.settings['idle_minutes'] * 60 + 5
        with patch.object(sg.time, 'time', lambda: later):   # free to take over, so not named
            self.assertEqual(self.call('b', None, {}, event='SessionStart')[1], None)
        self.end('a')
        self.assertEqual(self.call('b', None, {}, event='SessionStart')[1], None)

    def test_release_and_status(self):
        self.edit('a', self.repo / 'one.py')
        script = [sys.executable, '-B', str(Path(sg.__file__))]
        run = lambda *args: subprocess.run([*script, *args], cwd=self.repo, capture_output=True, text=True)
        self.assertIn(f'- {self.repo}: branch main', run('status').stdout)
        self.assertIn('released', run('release').stdout)
        self.assertIn('nobody held it', run('release', str(self.repo)).stdout)
        self.assertEqual(self.edit('b', self.repo / 'one.py'), ('allow', None))
        self.assertEqual(run('nonsense').returncode, 2)

    def test_a_broken_state_file_or_input_stops_nothing(self):
        state = self.repo / '.git' / sg.STATE
        for text in ('not json', '[]', '{"folders": {"x": 1}, "files": {}}'):
            with self.subTest(text=text):
                state.write_text(text)
                self.assertEqual(self.edit('a', self.repo / 'one.py'), ('allow', None))
        for stdin in ('not json', '[]', '', '{"tool_name": "Edit", "tool_input": {"file_path": 5}}'):
            with self.subTest(stdin=stdin):
                done = subprocess.run([sys.executable, '-B', sg.__file__, '--hook'], input=stdin, capture_output=True, text=True)
                self.assertEqual((done.returncode, json.loads(done.stdout)), (0, {}))

    def test_invalid_settings_are_named(self):
        self.assertEqual(sg.guard_settings({}), sg.DEFAULTS)
        for own in (1, {'on': True}, {'same_folder': 'yes'}, {'same_file': 'block'}, {'idle_minutes': 0},
                    {'recent_days': True}, {'ignore_paths': 'a'}):
            with self.subTest(own=own), self.assertRaisesRegex(ValueError, 'sessions'):
                sg.guard_settings({'sessions': own})


if __name__ == '__main__':
    unittest.main()
