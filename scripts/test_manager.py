"""scripts/manager.py: one manager session per repository, free slots and usage marks, and what keeps a session open.
No test reads the client's real records or talks to the real tmux: the records are files of the test, tmux is a stub."""
import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import manager
import session_guard as sg
from test_session_guard import GuardTests as Base

# close reads the processes and the environment of the other session; without /proc (macOS) it always refuses.
needs_proc = unittest.skipUnless(sg.PROC.is_dir(), 'manager.py close needs /proc')


class ManagerTests(Base):
    def setUp(self):
        super().setUp()
        self.home = Path(self.tmp.name).resolve() / 'client'
        (self.home / 'sessions').mkdir(parents=True)
        self.record = self.home / 'launched.json'
        fake = self.home / 'launch.py'
        fake.write_text('import json, os, sys\n'
                        f"json.dump({{'argv': sys.argv[1:], 'cwd': os.getcwd()}}, open({str(self.record)!r}, 'w'))\n"
                        "sys.exit(int(os.environ.get('FAKE_EXIT', '0')))\n")
        env = {'CLAUDE_CONFIG_DIR': str(self.home),
               'AGENT_PACK_NEW_SESSION': f'{shlex.quote(sys.executable)} {shlex.quote(str(fake))} -n {{name}} --'}
        self.own = dict(sg.MANAGER)
        self.used = {'5h': 10, '7d': 10}
        self.scoped = []
        self.panes = {}     # pane id: (tmux session id, pid of the pane, tmux name)
        self.killed = []
        self.work = ([], None)
        self.caller = 'a'
        # A remote that has everything, so that a clean folder counts as pushed.
        self.remote = self.home / 'remote.git'
        subprocess.run(['git', 'init', '-q', '--bare', str(self.remote)], check=True)
        self.git('remote', 'add', 'origin', str(self.remote))
        self.push()
        for mock in (patch.dict(os.environ, env),
                     patch.object(sg, 'claude_above', lambda: self.procs[self.caller].pid if self.caller else None),
                     patch.object(manager, 'VISIBLE_WAIT', 0), patch.object(manager, 'LOCK_WAIT', 0.2),
                     patch.object(manager, 'session_mode', lambda root: 'auto'),
                     patch.object(manager, 'settings', lambda: self.own),
                     patch.object(manager.usage_windows, 'read', lambda client: self.usage()),
                     patch.object(manager, 'tmux', self.tmux),
                     patch.object(manager, 'tmux_panes', lambda ident: [pid for one, pid, _ in self.panes.values() if one == ident] or None),
                     patch.object(manager, 'in_flight_work', lambda env, panes, own_pid: self.work),
                     patch.object(manager, 'issue_titles', lambda common, numbers: {})):
            mock.start()
            self.addCleanup(mock.stop)
        os.environ.pop('FAKE_EXIT', None)
        self.client('a', self.repo, status='busy', name='app-10-00')
        self.common = sg.repository(self.repo)[1]

    def push(self):
        self.git('push', '-q', 'origin', 'main', 'side')
        self.git('fetch', '-q', 'origin')

    def usage(self):
        if self.used is None:
            return {'client': 'claude', 'windows': [], 'error': 'no answer'}
        rows = [{'window': name, 'scope': '', 'used_percent': used, 'resets_at': None} for name, used in self.used.items()]
        return {'client': 'claude', 'windows': rows + self.scoped, 'error': None}

    def tmux(self, *args):
        if args[0] == 'kill-session':
            self.killed.append(args[-1])
            return ''
        self.assertEqual(args[0], 'display-message')
        found = self.panes.get(args[args.index('-t') + 1])
        return f'{found[0]} {found[1]} {found[2]}\n' if found else None

    def client(self, who, folder, *, status='idle', name=None, pane=None, **more):
        """The client's own record of a session, in a tmux session of its own unless pane is ''."""
        pid = self.procs[who].pid
        name = name or f'app-{who}'
        pane = f'%{pid}' if pane is None else pane
        if pane:
            self.panes[pane] = (f'${pid}', pid, name)
        (self.home / f'sessions/{pid}.json').write_text(json.dumps({
            'pid': pid, 'procStart': sg.started(pid), 'sessionId': f'{who * 8}-1', 'cwd': str(folder), 'kind': 'interactive',
            'name': more.pop('title', name), 'status': status, 'tmux': f'{name}:@1.{pane}' if pane else None,
            'startedAt': (time.time() - 3600) * 1000, **more}))

    def run_main(self, *args, caller='a', at=None):
        self.caller = caller
        out, err = io.StringIO(), io.StringIO()
        with patch.object(manager.Path, 'cwd', lambda: at or self.repo), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = manager.main([str(arg) for arg in args])
        return code, out.getvalue() + err.getvalue()

    def take(self):
        code, text = self.run_main('take')
        self.assertEqual(code, 0, text)
        return text

    def second(self, branch='feat/7-thing', **more):
        """Session b with a clean, pushed worktree and issue 7."""
        folder = self.repo.with_name(branch.replace('/', '-'))
        self.git('worktree', 'add', '-q', '-b', branch, str(folder))
        self.git('push', '-q', 'origin', branch)
        self.git('fetch', '-q', 'origin')
        self.client('b', folder, **more)
        with patch.object(sg, 'client_pid', lambda: self.procs['b'].pid):
            sg.hook({'hook_event_name': 'SessionStart', 'session_id': 'bbbbbbbb-1', 'cwd': str(folder)})
        return folder

    def claim(self, who, folder, number='7'):
        self.caller = who
        with patch.object(manager.Path, 'cwd', lambda: folder), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(sg.main(['claim', number]), 0)

    # The role

    def test_the_first_manager_and_its_successors_are_counted(self):
        self.assertIn('remote-Manager', self.take())   # named after the repository of origin
        code, text = self.run_main('hand-over')
        self.assertEqual(code, 0)
        self.assertIn('--name remote-Manager-1', text)
        self.client('b', self.repo)
        code, text = self.run_main('take', caller='b')
        self.assertEqual(code, 0)
        self.assertIn('remote-Manager-1', text)
        self.run_main('hand-over', caller='b')
        self.end('b')
        self.assertIn('remote-Manager-2', self.take())

    def test_a_session_that_has_a_managers_name_keeps_its_number(self):
        self.client('a', self.repo, status='busy', name='app-Manager-4--0123abc')
        self.assertIn('app-Manager-4', self.take())
        self.assertIn('--name app-Manager-5', self.run_main('hand-over')[1])

    @needs_proc
    def test_the_launchers_name_counts_when_the_client_has_one_of_its_own(self):
        self.client('a', self.repo, status='busy', name='app-Manager-2', title='some topic')
        self.assertIn('app-Manager-2', self.take())
        self.second(name='app-7-thing', title='other-topic')
        for given in ('app-7-thing', 'other-topic'):
            self.assertEqual(self.run_main('close', given, '--dry-run')[0], 0)

    def test_a_second_manager_is_refused_until_the_first_handed_over_or_ended(self):
        self.take()
        self.client('b', self.repo)
        code, text = self.run_main('take', caller='b')
        self.assertEqual(code, 1)
        self.assertIn('remote-Manager', text)
        self.assertEqual(sg.live_manager(sg.read_state(self.common)[1])['pid'], self.procs['a'].pid)
        self.end('a')
        self.assertEqual(self.run_main('take', caller='b')[0], 0)

    def test_the_same_session_may_take_the_role_again(self):
        self.take()
        self.run_main('hand-over')
        self.assertIsNone(sg.live_manager(sg.read_state(self.common)[1]))
        text = self.take()   # the successor did not start
        self.assertNotIn('Manager-1', text)
        self.assertTrue(sg.live_manager(sg.read_state(self.common)[1]))

    def test_the_role_needs_claude_code(self):
        code, text = self.run_main('take', caller=None)
        self.assertEqual(code, 1)
        self.assertIn('Claude Code', text)

    def test_only_the_manager_starts_closes_and_hands_over(self):
        self.second()
        prompt = self.home / 'prompt.md'
        prompt.write_text('Do it.')
        for caller in ('a', 'b'):   # nobody is the manager, then another session is
            for args in (['hand-over'], ['close', self.procs['b'].pid], ['start', '--name', 'x', '--folder', self.side, '--prompt-file', prompt]):
                code, text = self.run_main(*args, caller=caller)
                self.assertEqual(code, 1)
                self.assertIn('not the manager', text)
            self.take()
        self.assertFalse(self.record.exists())
        self.assertEqual(self.killed, [])

    def test_no_successor_past_the_last_usage_mark(self):
        self.take()
        self.used = {'5h': 95, '7d': 10}
        code, text = self.run_main('hand-over')
        self.assertEqual(code, 1)
        self.assertIn('5h is 95% used', text)
        self.assertTrue(sg.live_manager(sg.read_state(self.common)[1]))
        self.used = {'5h': 90, '7d': 10}
        self.assertEqual(self.run_main('hand-over')[0], 0)

    # Status

    def test_status_names_sessions_slots_and_usage(self):
        self.take()
        self.second()
        with patch.object(manager.Path, 'cwd', lambda: self.repo.with_name('feat-7-thing')):
            self.caller = 'b'
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(sg.main(['claim', '7']), 0)
        code, text = self.run_main('status')
        self.assertEqual(code, 0)
        self.assertIn('app-b', text)
        self.assertIn('#7', text)
        self.assertIn('feat/7-thing', text)
        self.assertIn('1 of 3 working sessions, 2 free', text)
        self.assertIn('usage: new work may start', text)
        found = json.loads(self.run_main('status', '--json')[1])
        self.assertEqual((found['free'], found['usage']['verdict']), (2, 'go'))
        by_pid = {item['pid']: item for item in found['sessions']}
        self.assertTrue(by_pid[self.procs['a'].pid]['manager'])
        self.assertEqual(by_pid[self.procs['b'].pid]['issues'], ['7'])

    def test_an_issue_whose_session_stopped_is_named(self):
        self.take()
        folder = self.second()
        self.caller = 'b'
        with patch.object(manager.Path, 'cwd', lambda: folder), contextlib.redirect_stdout(io.StringIO()):
            sg.main(['claim', '7'])
        self.end('b')
        text = self.run_main('status')[1]
        self.assertIn('no live session: #7 (feat/7-thing)', text)
        self.assertIn('0 of 3', text)

    def test_sessions_of_other_repositories_ended_ones_and_print_runs_are_left_out(self):
        self.client('b', self.home)
        self.assertEqual([item['name'] for item in json.loads(self.run_main('status', '--json')[1])['sessions']], ['app-10-00'])
        self.client('b', self.repo, kind='print')
        self.assertEqual(len(json.loads(self.run_main('status', '--json')[1])['sessions']), 1)
        if sg.PROC.is_dir():   # without /proc a start in another notation is not compared
            self.client('b', self.repo, procStart='1')
            self.assertEqual(len(json.loads(self.run_main('status', '--json')[1])['sessions']), 1)
        (self.home / 'sessions/x.json').write_text('not json')
        (self.home / 'sessions/y.json').write_text('[]')
        self.assertEqual(self.run_main('status')[0], 0)

    def test_an_idle_session_without_an_issue_takes_no_slot(self):
        self.take()
        self.client('b', self.side)
        self.assertIn('0 of 3', self.run_main('status')[1])
        for status in ('busy', 'shell', None, 'new'):
            self.client('b', self.side, status=status)
            self.assertIn('1 of 3', self.run_main('status')[1], status)

    def test_usage_verdicts(self):
        for used, verdict in (({'5h': 84, '7d': 94}, 'go'), ({'5h': 85, '7d': 1}, 'stop'), ({'5h': 1, '7d': 95}, 'stop'),
                              ({'5h': 95, '7d': 1}, 'hand over'), ({'5h': 1, '7d': 98}, 'hand over'), (None, 'unknown'),
                              ({'5h': 1}, 'unknown')):
            with self.subTest(used=used):
                self.used = used
                self.assertEqual(manager.usage_verdict(self.own)['verdict'], verdict)

    def test_a_window_of_one_model_is_named_and_decides_nothing(self):
        self.scoped = [{'window': '7d', 'scope': 'Opus', 'used_percent': 100, 'resets_at': None}]
        found = manager.usage_verdict(self.own)
        self.assertEqual(found['verdict'], 'go')
        self.assertIn('7d (Opus) is 100% used', ' '.join(found['notes']))

    # Start

    def start(self, *more, name='app-7-thing', folder=None):
        prompt = self.home / 'prompt.md'
        prompt.write_text('Do issue 7.\n')
        return self.run_main('start', '--name', name, '--folder', folder or self.side, '--prompt-file', prompt, *more)

    def test_start_gives_the_launcher_name_folder_and_prompt(self):
        self.take()
        code, text = self.start('--dry-run')
        self.assertEqual(code, 0, text)
        self.assertFalse(self.record.exists())
        code, text = self.start()
        self.assertEqual(code, 0, text)
        seen = json.loads(self.record.read_text())
        self.assertEqual(seen['argv'], ['-n', 'app-7-thing', '--', 'Do issue 7.'])
        self.assertEqual(Path(seen['cwd']).resolve(), self.side)

    def test_start_refuses_without_a_slot_and_counts_the_replaced_session_out(self):
        self.own = {**self.own, 'max_sessions': 1}
        self.take()
        self.client('b', self.side, status='busy')
        code, text = self.start()
        self.assertEqual(code, 1)
        self.assertIn('no free slot', text)
        self.assertFalse(self.record.exists())
        self.assertEqual(self.start('--replaces', self.procs['b'].pid)[0], 0)
        self.assertEqual(self.start('--replaces', 'nobody')[0], 1)

    def test_start_refuses_past_a_usage_mark_or_when_usage_is_unknown(self):
        self.take()
        for used in ({'5h': 85, '7d': 1}, {'5h': 1, '7d': 99}, None):
            self.used = used
            self.assertEqual(self.start()[0], 1, used)
        self.assertFalse(self.record.exists())

    def test_start_refuses_an_incomplete_picture(self):
        self.take()
        path = self.home / f"sessions/{self.procs['b'].pid}.json"
        for text in ('not json', '{}'):
            path.write_text(text)
            code, said = self.start()
            self.assertEqual(code, 1)
            self.assertIn(path.name, said)
            self.assertIn('incomplete', self.run_main('status')[1])
        path.unlink()
        self.settings['cards_command'] = 'x'
        with patch.object(sg, 'project_cards', side_effect=ValueError('no list')):
            self.assertIn('cards_command', self.start()[1])
        self.assertFalse(self.record.exists())

    def test_a_session_just_started_takes_a_slot_before_it_works(self):
        self.own = {**self.own, 'max_sessions': 1}
        self.take()
        self.client('b', self.side, startedAt=(time.time() - 10) * 1000)
        self.assertIn('no free slot', self.start()[1])
        for unknown in (None, 'yesterday', True):
            self.client('b', self.side, startedAt=unknown)
            self.assertIn('no free slot', self.start()[1], unknown)
        self.client('b', self.side, startedAt=(time.time() - manager.YOUNG + 60) * 1000)
        self.assertIn('no free slot', self.start()[1])
        self.assertFalse(self.record.exists())
        self.client('b', self.side, startedAt=(time.time() - manager.YOUNG - 1) * 1000)
        self.assertEqual(self.start()[0], 0)

    def test_start_says_when_the_new_session_does_not_show(self):
        self.take()
        self.assertIn('does not show in the client records', self.start()[1])

        def launched(*args):
            self.client('b', self.side)
        with patch.object(manager, 'launch', launched):
            code, text = self.start()
        self.assertEqual(code, 0, text)
        self.assertNotIn('does not show', text)

    def test_the_successors_start_follows_the_projects_mode(self):
        self.take()
        for mode, said, unsaid in (('auto', '--name remote-Manager-1\n', '--confirmed'), ('propose', '--confirmed', 'manual'),
                                   ('manual', 'the user starts remote-Manager-1', 'new_session.py')):
            with patch.object(manager, 'session_mode', lambda root, mode=mode: mode):
                text = self.run_main('hand-over')[1]
            self.assertIn(said, text)
            self.assertNotIn(unsaid, text)
            self.take()

    def test_start_refuses_when_the_client_records_cannot_be_read(self):
        self.take()
        (self.home / f"sessions/{self.procs['a'].pid}.json").unlink()   # not even this session is found
        code, text = self.start()
        self.assertEqual(code, 1)
        self.assertIn('session records', text)

    def test_start_refuses_a_wrong_folder_prompt_name_or_launcher(self):
        self.take()
        self.assertEqual(self.start(folder=self.home)[0], 1)
        self.assertEqual(self.start(folder=self.home / 'missing')[0], 1)
        self.assertIn('cannot be read', self.run_main('start', '--name', 'x', '--folder', self.side, '--prompt-file', self.home / 'no.md')[1])
        self.assertIn('not a Git checkout', self.run_main('status', at=self.home)[1])
        empty = self.home / 'empty.md'
        empty.write_text(' \n')
        self.assertEqual(self.run_main('start', '--name', 'x', '--folder', self.side, '--prompt-file', empty)[0], 1)
        with self.assertRaises(SystemExit):
            self.start(name='a b')
        os.environ['FAKE_EXIT'] = '3'
        code, text = self.start()
        self.assertEqual(code, 1)
        self.assertIn('exited 3', text)
        os.environ['AGENT_PACK_NEW_SESSION'] = ''
        self.assertEqual(self.start()[0], 1)

    # Close

    def close(self, *more, who='b'):
        return self.run_main('close', self.procs[who].pid, *more)

    def refused(self, reason, **more):
        code, text = self.close(**more)
        self.assertEqual(code, 1, text)
        self.assertIn(reason, text)
        self.assertEqual(self.killed, [])

    @needs_proc
    def test_close_ends_a_finished_session(self):
        self.take()
        self.second()
        code, text = self.close('--dry-run')
        self.assertEqual((code, self.killed), (0, []))
        self.assertIn('would close', text)
        self.assertEqual(self.close()[0], 0)
        self.assertEqual(self.killed, [f"${self.procs['b'].pid}"])

    def test_close_refuses_without_proc(self):
        self.take()
        self.second()
        with patch.object(manager, 'parent_map', lambda: None):   # as on macOS
            self.refused('only the user can close it')

    @needs_proc
    def test_close_finds_a_session_by_name(self):
        self.take()
        self.second(name='app-7-thing--0123abc')
        self.assertEqual(self.run_main('close', 'app-7')[0], 1)
        self.assertEqual(self.run_main('close', 'app-7-thing')[0], 0)
        self.assertEqual(len(self.killed), 1)

    def test_close_refuses_any_state_but_idle(self):
        self.take()
        folder = self.second()
        for status in ('busy', 'shell', 'waiting', None, 5):
            self.client('b', folder, status=status)
            self.refused('not idle')

    @needs_proc
    def test_close_refuses_running_work(self):
        self.take()
        self.second()
        self.work = (['Claude Code background agent a1'], None)
        self.refused('background agent a1')
        self.work = ([], "the claude session's records were not found")
        self.refused('records were not found')

    @needs_proc
    def test_close_refuses_uncommitted_and_unpushed_work(self):
        self.take()
        folder = self.second()
        (folder / 'new.py').write_text('1\n')
        self.refused('uncommitted')
        self.git('add', '-A', at=folder)
        self.git('commit', '-q', '-m', 'x', at=folder)
        self.refused('not pushed')
        self.git('push', '-q', 'origin', 'feat/7-thing', at=folder)
        self.git('fetch', '-q', 'origin')
        self.assertEqual(self.close()[0], 0)

    def test_close_looks_into_every_folder_the_session_holds(self):
        self.take()
        self.second()
        self.edit('b', self.side / 'one.py')
        (self.side / 'one.py').write_text('2\n')
        self.refused(str(self.side))

    def test_close_refuses_when_git_does_not_answer(self):
        self.take()
        self.second()
        with patch.object(manager, 'uncommitted', lambda top: None):
            self.refused('cannot be read')

    def test_close_refuses_when_git_was_late_anywhere(self):
        self.take()
        self.second()
        real = sg.survey

        def late(*args):
            found = real(*args)
            sg.gave_up = True
            return found
        with patch.object(sg, 'survey', late):
            self.refused('Git did not answer in time')
            self.assertEqual(self.start()[0], 1)
        self.assertFalse(self.record.exists())

    def test_close_refuses_when_git_was_late_after_the_survey(self):
        self.take()
        self.second()

        def late(top):
            sg.gave_up = True
            return []
        with patch.object(manager, 'uncommitted', late):
            self.refused('Git did not answer in time')

    def test_close_refuses_when_the_environment_cannot_be_read(self):
        self.take()
        self.second()
        real = Path.read_bytes

        def closed(path):
            if path.name == 'environ':
                raise PermissionError(path)
            return real(path)
        with patch.object(Path, 'read_bytes', closed):
            self.refused('environment cannot be read')

    @needs_proc
    def test_close_refuses_another_id_or_tmux_between_the_two_looks(self):
        self.take()
        folder = self.second()
        pane = f"%{self.procs['b'].pid}"
        place = self.panes[pane]
        real = sg.survey
        for change in (lambda: self.client('b', folder, sessionId='another'),
                       lambda: self.panes.update({pane: ('$999', *place[1:])})):
            calls: list[int] = []
            self.client('b', folder)

            def second_look(*args, change=change, calls=calls):
                calls.append(1)
                if len(calls) == 2:
                    change()
                return real(*args)
            with patch.object(sg, 'survey', second_look):
                self.refused('changed')

    @needs_proc
    def test_close_refuses_when_the_id_or_tmux_changed_and_reports_a_failed_kill(self):
        self.take()
        folder = self.second()
        pane = f"%{self.procs['b'].pid}"
        place = self.panes[pane]
        for change in (lambda: self.client('b', folder, sessionId='another'),
                       lambda: self.panes.update({pane: ('$999', *place[1:])})):
            calls: list[int] = []
            self.client('b', folder)

            def later(env, panes, own_pid, change=change, calls=calls):
                calls.append(1)
                if len(calls) == 2:
                    change()
                return [], None
            with patch.object(manager, 'in_flight_work', later):
                self.refused('changed')
        self.client('b', folder)
        with patch.object(manager, 'tmux', lambda *args: None if args[0] == 'kill-session' else self.tmux(*args)):
            self.refused('could not end')

    @needs_proc
    def test_close_waits_until_a_successor_has_the_issue(self):
        self.take()
        folder = self.second()
        self.caller = 'b'
        with patch.object(manager.Path, 'cwd', lambda: folder), contextlib.redirect_stdout(io.StringIO()):
            sg.main(['claim', '7'])
        self.refused('#7')
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        self.client('c', folder, status='busy')
        self.refused('#7')   # on the same branch, but it has not claimed the issue
        self.claim('c', folder)
        self.assertEqual(self.close()[0], 0)

    def test_close_checks_a_folder_that_another_session_holds(self):
        self.take()
        folder = self.second()
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        self.client('c', folder, status='busy')
        self.edit('c', folder / 'one.py')
        (folder / 'new.py').write_text('1\n')
        self.refused('uncommitted')

    @needs_proc
    def test_close_looks_again_right_before_the_end(self):
        self.take()
        folder = self.second()
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        self.client('c', folder, status='busy')
        self.claim('b', folder)
        self.claim('c', folder)
        ident = f"${self.procs['b'].pid}"
        for change, reason in ((lambda: self.panes.update({'%9': (ident, 1, 'x')}), 'other panes'),
                               (lambda: self.end('c'), '#7')):
            calls: list[int] = []
            self.panes.pop('%9', None)

            def later(env, panes, own_pid, change=change, calls=calls):
                calls.append(1)
                if len(calls) == 1:
                    change()
                return [], None
            with patch.object(manager, 'in_flight_work', later):
                self.refused(reason)

    @needs_proc
    def test_close_reads_the_temporary_folder_of_the_session_itself(self):
        self.take()
        folder = self.second()
        self.end('b')
        self.procs['b'] = subprocess.Popen(['sleep', '60'], env={**os.environ, 'CLAUDE_CODE_TMPDIR': '/its/own'})
        self.client('b', folder)
        with patch.object(manager, 'in_flight_work',
                          lambda env, panes, own_pid: (['a shell'] if env['CLAUDE_CODE_TMPDIR'] == '/its/own' else [], None)):
            self.refused('a shell')

    def test_close_refuses_a_name_that_two_sessions_have(self):
        self.take()
        folder = self.second(name='same')
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        self.client('c', folder, name='same')
        self.assertIn('2 live sessions', self.run_main('close', 'same')[1])
        self.assertEqual(self.killed, [])

    def test_one_command_at_a_time(self):
        self.take()
        self.second()
        with manager.alone(self.common):
            for args in (['take'], ['hand-over'], ['close', self.procs['b'].pid]):
                code, text = self.run_main(*args)
                self.assertEqual(code, 1)
                self.assertIn('still runs', text)
            self.assertEqual(self.start()[0], 1)
            self.assertEqual(self.run_main('status')[0], 0)
        self.assertEqual(self.killed, [])
        self.assertFalse(self.record.exists())

    @needs_proc
    def test_close_refuses_itself_and_a_session_it_cannot_end(self):
        self.take()
        self.refused('hand-over', who='a')
        folder = self.second()
        self.client('b', folder, pane='')
        self.refused('tmux')
        self.client('b', folder)
        pane = f"%{self.procs['b'].pid}"
        ident, pid, name = self.panes[pane]
        self.panes[pane] = (ident, self.procs['a'].pid, name)   # a restarted tmux server gave the pane to another process
        self.refused('tmux')
        self.panes[pane] = (ident, pid, name)
        self.panes['%9'] = (ident, 1, name)
        self.refused('other panes')

    @needs_proc
    def test_close_refuses_a_session_that_woke_up_during_the_checks(self):
        self.take()
        folder = self.second()

        for nth, reason in ((1, 'not idle'), (2, 'changed')):   # during the first look and during the second
            calls: list[int] = []
            self.client('b', folder)

            def woke(env, panes, own_pid, nth=nth, calls=calls):
                calls.append(1)
                if len(calls) == nth:
                    self.client('b', folder, status='busy')
                return [], None
            with patch.object(manager, 'in_flight_work', woke):
                self.refused(reason)

    def test_a_projects_own_register_counts_too(self):
        self.take()
        self.second()
        self.settings['cards_command'] = 'x'
        pid = self.procs['b'].pid
        with patch.object(sg, 'command_output', lambda command, folder: json.dumps([{'pid': pid, 'now': [31]}])):
            self.refused('#31')
        with patch.object(sg, 'project_cards', side_effect=ValueError('no list')):
            self.refused('cards_command')

    # A register of the project's own (#366)

    def cards(self, *given):
        """sessions.cards_command prints these: (who or None, fields); who gives the pid."""
        self.settings['cards_command'] = 'x'
        listed = [{'client': 'Claude Code', **({'pid': self.procs[who].pid} if who else {}), **more} for who, more in given]
        mock = patch.object(sg, 'command_output', lambda command, folder: json.dumps(listed))
        mock.start()
        self.addCleanup(mock.stop)

    def listed(self, who='b'):
        found = json.loads(self.run_main('status', '--json')[1])
        return next((item for item in found['sessions'] if item['pid'] == self.procs[who].pid), None), found

    @needs_proc
    def test_close_waits_for_a_successor_in_the_projects_register(self):
        self.take()
        folder = self.second()
        self.cards(('b', {'now': [31]}))
        self.refused("#31 in the project's own register")
        for text in ('session_guard.py done', 'only its branch'):
            self.assertNotIn(text, self.close()[1])
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        self.client('c', folder, status='busy')
        self.refused('#31')
        self.cards(('b', {'now': [31]}), ('c', {'now': [31]}))
        self.assertEqual(self.close()[0], 0)

    @needs_proc
    def test_a_card_whose_session_id_changed_stays_with_the_session_on_its_branch(self):
        self.take()
        folder = self.second()
        old = {'session': 'before-the-clear', 'now': [31], 'branch': 'feat/7-thing'}
        self.cards((None, old))
        self.assertEqual(self.listed()[0]['issues'], ['31'])
        self.assertIn('1 of 3', self.run_main('status')[1])
        self.refused('only its branch or a shared')
        self.assertNotIn('is not among these', self.run_main('status')[1])
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        self.client('c', folder, status='busy')
        self.refused('#31')   # the same card is no proof that c took the issue
        self.cards((None, {**old, 'branch': 'feat/other'}))
        self.assertEqual(self.listed()[0]['issues'], [])
        self.assertIn('before-the-clear is not among these sessions and has #31 (feat/other)', self.run_main('status')[1])

    @needs_proc
    def test_one_card_is_never_its_own_successor(self):
        self.take()
        folder = self.second()
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        self.client('c', folder, status='busy', sessionId='bbbbbbbb-1')   # one session resumed in two processes
        self.cards(('b', {'session': 'bbbbbbbb-1', 'now': [31]}))
        self.assertEqual(self.listed('c')[0]['issues'], [])
        self.refused('#31')
        self.cards((None, {'session': 'bbbbbbbb-1', 'now': [31]}))   # the id names neither of them
        self.refused('#31')

    @needs_proc
    def test_a_card_with_only_the_session_id_proves_the_take_over(self):
        self.take()
        folder = self.second()
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        self.client('c', folder, status='busy')
        self.cards((None, {'session': 'bbbbbbbb-1', 'now': [31]}), (None, {'session': 'cccccccc-1', 'now': [31]}))
        self.assertEqual(self.close()[0], 0)

    @needs_proc
    def test_a_claim_of_the_pack_does_not_take_an_issue_over_from_the_register(self):
        self.take()
        folder = self.second()
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        self.client('c', folder, status='busy')
        self.claim('c', folder, '31')
        self.cards(('b', {'now': [31]}))
        self.refused('#31')

    def test_a_card_belongs_to_its_pid_its_session_or_its_exact_branch(self):
        self.take()
        self.second(branch='feat/7,x')
        for card, issues in (({'pid': os.getpid(), 'branch': 'feat/7,x'}, []),   # another client on the branch
                             ({'session': 'bbbbbbbb-1', 'branch': 'main'}, ['31']),
                             ({'session': f"x pid {self.procs['b'].pid}"}, []),
                             ({'session': 'old', 'branch': 'feat/7,x'}, ['31']),
                             ({'session': 'old', 'branch': 'feat/7'}, []),
                             ({'session': 'old'}, [])):
            with self.subTest(card=card):
                self.cards((None, {**card, 'now': [31], 'next': [33]}))
                item = self.listed()[0]
                self.assertEqual((item['issues'], item['next']), (issues, ['33'] if issues else []))

    @needs_proc
    def test_close_refuses_a_wrong_config(self):
        self.take()
        self.second()
        with patch.object(manager, 'settings', side_effect=manager.Refused('unknown sessions key')):
            self.refused('unknown sessions key')

    def test_status_shows_the_plans_of_the_register_and_its_limits(self):
        self.take()
        self.second()
        self.assertEqual(self.listed()[1]['notes'], [])
        self.cards(('b', {'now': [31], 'next': [31, 32, 32]}))
        self.assertEqual(self.listed()[0]['next'], ['32'])
        text = self.run_main('status')[1]
        self.assertIn('#32', text)
        self.assertIn('note: sessions.cards_command shows live sessions only', text)

    def test_a_session_whose_folder_was_removed_is_counted_or_stops_the_start(self):
        self.own = {**self.own, 'max_sessions': 1}
        self.take()
        folder = self.second(status='busy')
        self.git('worktree', 'remove', '--force', str(folder))
        away = self.home.with_name(self.home.name + '-gone')   # no repository above it
        self.assertIsNone(sg.repository(away))
        for place in (folder, away):
            self.client('b', place, status='busy')
            self.assertIn('no free slot', self.start()[1])
            self.assertIn(f'{place} (removed)', self.run_main('status')[1])
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        self.end('b')
        self.client('c', away)   # no hook of this repository has seen it
        self.assertIn('its repository is not known', self.start()[1])
        self.assertIn('incomplete', self.run_main('status')[1])
        self.assertFalse(self.record.exists())

    @needs_proc
    def test_close_ends_a_session_whose_folder_was_removed(self):
        self.take()
        folder = self.second()
        self.edit('b', self.side / 'one.py')
        with sg.state(self.common) as data:
            next(item for item in data['sessions'].values() if item['pid'] == self.procs['b'].pid)['branch'] = 'feat/7-thing'
        (self.side / 'one.py').write_text('2\n')
        self.git('worktree', 'remove', str(folder))
        self.refused(str(self.side))   # another folder it holds
        self.git('checkout', '-q', '--', 'one.py', at=self.side)
        self.cards((None, {'session': 'old', 'branch': 'feat/7-thing', 'now': [31]}))
        self.refused('#31')   # its branch is known from its last change
        self.cards()
        self.assertEqual(self.close()[0], 0)

    @needs_proc
    def test_the_branch_of_a_removed_folder_is_known_with_a_register_too(self):
        self.take()
        self.cards((None, {'session': 'old', 'branch': 'feat/7-thing', 'now': [31]}))
        folder = self.second()   # its SessionStart hook runs with cards_command
        self.git('worktree', 'remove', str(folder))
        self.refused('#31')

    def child(self, who, *outer, folder=None, pane=None, **more):
        """A record of a claude process below those of outer (from the inside out), in the tmux pane of the last."""
        self.procs[who] = subprocess.Popen(['sleep', '60'])
        self.client(who, folder or self.side, status='busy', pane=f"%{self.procs[outer[-1]].pid}" if pane is None else pane, **more)
        place = self.panes[f"%{self.procs[outer[-1]].pid}"]
        self.panes[f"%{self.procs[outer[-1]].pid}"] = (f"${self.procs[outer[-1]].pid}", self.procs[outer[-1]].pid, place[2])
        self.below = {**getattr(self, 'below', {}), self.procs[who].pid: self.procs[outer[0]].pid}
        for name, value in (('parent_map', lambda: {**{proc.pid: 1 for proc in self.procs.values()}, **self.below}),
                            ('argv_of', lambda pid: ['/bin/claude', '-p', 'x'] if pid in self.below else ['claude'])):
            mock = patch.object(manager, name, value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_a_headless_run_of_a_session_is_its_work(self):
        self.own = {**self.own, 'max_sessions': 2}
        self.take()
        folder = self.second()
        self.child('c', 'b')
        self.child('d', 'c', 'b')   # a run inside the run
        item, found = self.listed()
        self.assertEqual((found['working'], len(found['sessions'])), (1, 2))
        self.assertEqual(item['runs'], sorted(self.procs[who].pid for who in 'cd'))
        self.assertIsNone(self.listed('c')[0])
        self.assertEqual(self.start()[0], 0)
        self.refused('a claude process of its own runs')
        self.claim('d', folder, '9')
        self.edit('d', self.side / 'one.py')
        self.assertEqual(self.listed()[0]['issues'], ['9'])
        self.assertIn(str(self.side), self.listed()[0]['folders'])
        with sg.state(self.common) as data:
            sg.register(data, sg.me({'session_id': 'dddddddd-1'}) | {'pid': self.procs['d'].pid, 'start': sg.started(self.procs['d'].pid)})['plan'] = ['12']
        self.assertEqual(self.listed()[0]['next'], ['12'])
        self.cards(('c', {'now': [31]}), (None, {'session': 'dddddddd-1', 'now': [32]}))
        self.assertEqual(self.listed()[0]['register'], ['31', '32'])
        self.end('d')
        self.end('c')
        self.cards()
        self.assertEqual((self.listed()[0]['runs'], self.listed()[0]['issues']), ([], ['9']))   # claimed for the branch
        with patch.object(manager.Path, 'cwd', lambda: folder), contextlib.redirect_stdout(io.StringIO()):
            sg.main(['unclaim', '9'])
        self.assertEqual(self.listed()[1]['working'], 0)

    def test_the_folder_and_branch_of_a_run_belong_to_its_session(self):
        self.take()
        folder = self.second()
        self.child('c', 'b')   # in the worktree of the branch side, without an edit
        self.cards((None, {'session': 'old', 'branch': 'side', 'now': [31]}))
        item = self.listed()[0]
        self.assertEqual((item['folders'], item['unsure']), (sorted([str(folder), str(self.side)]), ['31']))
        # A folder that is no part of this repository, or gone, adds nothing; a card without a branch fits no detached HEAD.
        other = self.home / 'other'
        subprocess.run(['git', 'init', '-q', str(other)], check=True)
        for place in (self.home, other, self.side / 'gone'):
            self.client('c', place, status='busy', pane=f"%{self.procs['b'].pid}")
            self.assertEqual(self.listed()[0]['folders'], [str(folder)], place)
        self.git('checkout', '-q', '--detach', at=folder)
        self.cards((None, {'session': 'old', 'now': [31]}))
        self.assertEqual(self.listed()[0]['issues'], [])
        self.git('checkout', '-q', 'feat/7-thing', at=folder)
        self.cards(('a', {}), (None, {'session': 'aaaaaaaa-1', 'now': [32]}))
        self.assertEqual((self.listed()[0]['issues'], self.listed('a')[0]['issues']), ([], ['32']))
        self.child('d', 'b', sessionId='cccccccc-1')   # one session id in two runs names neither
        self.cards((None, {'session': 'cccccccc-1', 'now': [33]}))
        self.assertEqual(self.listed()[0]['unsure'], ['33'])

    @needs_proc
    def test_a_session_or_a_run_without_its_shell_in_the_same_pane_is_a_session(self):
        self.take()
        self.second()
        self.child('c', 'b')
        with patch.object(manager, 'argv_of', lambda pid: ['claude']):   # not headless
            self.assertEqual(self.listed('c')[1]['working'], 1)
            self.refused('names the same tmux pane')
        self.below.clear()   # nohup claude -p &, whose shell ended
        self.assertIsNotNone(self.listed('c')[0])
        self.refused('names the same tmux pane')

    def test_a_run_belongs_to_the_nearest_session_above_it(self):
        self.take()
        self.second()
        self.child('c', 'b')
        self.child('d', 'c', 'b')
        self.child('e', 'd', 'c', 'b')
        pid = {who: self.procs[who].pid for who in 'bcde'}
        records = [{'pid': one, 'tmux': 'x:@1.%7'} for one in pid.values()]
        for headless, expected in (('de', {'d': 'c', 'e': 'c'}), ('cde', {'c': 'b', 'd': 'b', 'e': 'b'}),
                                   ('bcde', {'c': 'b', 'd': 'b', 'e': 'b'})):
            with patch.object(manager, 'argv_of', lambda one, names=headless: ['claude', *(['-p'] if one in [pid[n] for n in names] else [])]):
                self.assertEqual(manager.nested(records), {pid[run]: pid[owner] for run, owner in expected.items()}, headless)
        with patch.object(manager, 'parent_map', lambda: {pid['d']: pid['e'], pid['e']: pid['d']}):   # a pid reused meanwhile
            self.assertEqual(manager.nested(records), {})

    @needs_proc
    def test_sessions_outside_tmux_share_no_pane(self):
        self.take()
        folder = self.second()
        for who, place in (('b', folder), ('a', self.repo)):
            self.client(who, place, pane='')
        item, data = self.listed()
        self.assertEqual(item['pane'], '')
        self.assertNotIn('same tmux pane', ' '.join(manager.obstacles(item, data['sessions'], None, {})))

    def test_no_run_is_known_outside_tmux_or_without_proc(self):
        self.own = {**self.own, 'max_sessions': 1}
        self.take()
        self.child('c', 'a')
        self.assertIsNone(self.listed('c')[0])
        with patch.object(manager, 'parent_map', lambda: None):
            self.assertEqual(self.listed('c')[1]['working'], 1)
        for who, folder in (('a', self.repo), ('c', self.side)):
            self.client(who, folder, status='busy', pane='')
        self.assertEqual(self.listed('c')[1]['working'], 1)
        self.assertIn('no free slot', self.start()[1])

    def test_a_run_of_a_session_elsewhere_or_in_another_pane_is_a_session(self):
        self.take()
        self.client('b', self.home, status='busy')   # a session of no repository
        self.child('c', 'b')
        self.assertEqual(self.listed('c')[1]['working'], 1)
        self.second()
        self.assertIsNone(self.listed('c')[0])
        self.panes['%77'] = ('$77', self.procs['c'].pid, 'own')
        self.client('c', self.side, status='busy', pane='%77')
        self.assertEqual(self.listed('c')[0]['runs'], [])

    def test_status_says_when_running_work_was_not_checked(self):
        self.take()
        self.second()
        self.assertNotIn('not checked', self.run_main('status')[1] if sg.PROC.is_dir() else '')
        with patch.object(manager, 'work_of', lambda item, panes: ([], 'no records found')):
            self.assertIn('running work not checked: no records found', self.run_main('status')[1])


class SettingsTests(unittest.TestCase):
    def test_a_missing_or_wrong_config_is_refused(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(sg, 'ROOT', Path(folder)):
            (Path(folder) / 'config').mkdir()
            for text in (None, 'no json', '[]', '{"manager": {"max_sessions": 0}}', '{"sessions": {"card_command": "x"}}'):
                if text is not None:
                    (Path(folder) / 'config/agent-pack.json').write_text(text)
                with self.subTest(text=text), self.assertRaises(manager.Refused):
                    manager.settings()
            (Path(folder) / 'config/agent-pack.json').write_text('{}')
            self.assertEqual(manager.settings(), sg.MANAGER)


for inherited in [name for name in dir(Base) if name.startswith('test_')]:   # only the helpers are wanted here
    setattr(ManagerTests, inherited, None)
del Base
