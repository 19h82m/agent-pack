"""run_progress.py keeps one progress file per run in FLEET_HOME/runs/ for the Fleet panel, atomically, and never
stops the command that calls it."""
import contextlib
import io
import json
import os
import shutil
import stat
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import run_progress


class RunProgressTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        env = patch.dict(os.environ, {'FLEET_HOME': str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = run_progress.main(list(argv))
        return code, out.getvalue().strip(), err.getvalue().strip()

    def start(self, kind='parallel-queue', total=5, **extra):
        argv = ['start', '--kind', kind, '--project', 'myapp', '--session', 'sess-1', '--title', 'Refactoring queue',
                '--total', str(total)]
        for key, value in extra.items():
            argv += [f'--{key}', value]
        code, run, _ = self.call(*argv)
        self.assertEqual(code, 0)
        return run

    def data(self, run):
        return json.loads((self.home / 'runs' / f'{run}.json').read_text())

    def test_start_writes_a_progress_run_the_panel_tells_from_a_cross_check_run(self):
        run = self.start()
        self.assertRegex(run, r'^myapp-parallel-queue-\d{8}-\d{6}$')
        data = self.data(run)
        self.assertEqual(data['kind'], 'parallel-queue')
        self.assertEqual((data['project'], data['session'], data['title'], data['total']), ('myapp', 'sess-1', 'Refactoring queue', 5))
        self.assertEqual((data['status'], data['tasks'], data['lines'], data['reviews']), ('running', [], [], []))
        self.assertTrue(data['created'] and data['updated'])
        self.assertEqual([p.name for p in (self.home / 'runs').glob('*.tmp')], [])

    def test_a_second_start_with_the_same_id_gets_its_own_run(self):
        """Two runs of one project and kind started in the same second had one id; the second overwrote the first."""
        first = self.start(run='myapp-q1')
        self.call('task', '--run', first, 'T1', '--status', 'running')
        second, third = self.start(run='myapp-q1'), self.start(run='myapp-q1')
        self.assertEqual((first, second, third), ('myapp-q1', 'myapp-q1-2', 'myapp-q1-3'))
        self.assertEqual([t['id'] for t in self.data(first)['tasks']], ['T1'])
        self.assertEqual(self.data(second)['tasks'], [])

    def test_tasks_lines_reviews_and_finish(self):
        run = self.start(run='myapp-q1')
        self.assertEqual(run, 'myapp-q1')
        self.call('line', '--run', run, 'A', '--title', 'optimizer')
        self.call('task', '--run', run, 'AT-6', '--status', 'running', '--line', 'A', '--title', 'Split the solver')
        first = self.data(run)['tasks'][0]
        self.call('task', '--run', run, 'AT-6', '--status', 'running')
        self.assertEqual(self.data(run)['tasks'][0]['since'], first['since'], 'the same status keeps its since')
        self.call('task', '--run', run, 'AT-6', '--status', 'done')
        self.call('task', '--run', run, 'B-1', '--status', 'held', '--line', 'held-migrations')
        self.call('review', '--run', run, 'AT-6', 'running')
        self.call('review', '--run', run, 'AT-6', 'done', '--findings', '2')
        self.call('review', '--run', run, 'B-1', 'done')
        data = self.data(run)
        self.assertEqual([(t['id'], t['line'], t['status'], t['title']) for t in data['tasks']],
                         [('AT-6', 'A', 'done', 'Split the solver'), ('B-1', 'held-migrations', 'held', '')])
        self.assertEqual(data['lines'], [{'name': 'A', 'title': 'optimizer'}, {'name': 'held-migrations', 'title': ''}])
        self.assertEqual([(r['task'], r['status'], r['findings']) for r in data['reviews']],
                         [('AT-6', 'done', 2), ('B-1', 'done', 0)])
        # A second review of the same task (after a fixup) is a new review.
        self.call('review', '--run', run, 'AT-6', 'running')
        self.assertEqual(len(self.data(run)['reviews']), 3)
        self.call('finish', '--run', run)
        data = self.data(run)
        self.assertEqual((data['status'], data['current']), ('done', None))
        self.assertTrue(data['finished'])

    def test_one_by_one_current_and_outcomes(self):
        run = self.start(kind='one-by-one', total=12, run='ai-router-obo')
        self.call('current', '--run', run, '5', '--title', 'Rate limit на /v1/chat')
        data = self.data(run)
        self.assertEqual(data['current'], '5')
        self.assertEqual(data['tasks'], [{**data['tasks'][0], 'id': '5', 'status': 'running', 'title': 'Rate limit на /v1/chat'}])
        for task, status in (('1', 'done'), ('2', 'later'), ('3', 'skipped'), ('4', 'closed')):
            self.call('task', '--run', run, task, '--status', status)
        self.assertEqual([t['status'] for t in self.data(run)['tasks']], ['running', 'done', 'later', 'skipped', 'closed'])

    def test_never_stops_the_caller(self):
        code, _, err = self.call('task', '--run', 'nope', 'T1', '--status', 'done')
        self.assertEqual(code, 0)
        self.assertIn('no run file', err)
        self.assertFalse((self.home / 'runs' / 'nope.json').exists())
        self.assertFalse((self.home / 'runs' / '.nope.lock').exists())
        # A cross-check run (no kind) is never touched.
        (self.home / 'runs').mkdir(parents=True)
        (self.home / 'runs' / 'myapp-review.json').write_text(json.dumps({'run': 'review', 'status': 'running'}))
        code, _, err = self.call('task', '--run', 'myapp-review', 'T1', '--status', 'done')
        self.assertEqual((code, 'not a progress run' in err), (0, True))
        self.assertEqual(json.loads((self.home / 'runs' / 'myapp-review.json').read_text()), {'run': 'review', 'status': 'running'})
        (self.home / 'runs' / 'broken.json').write_text('{')
        self.assertEqual(self.call('finish', '--run', 'broken')[0], 0)

    def test_missing_fields_are_tolerated_and_placeholders_dropped(self):
        (self.home / 'runs').mkdir(parents=True)
        (self.home / 'runs' / 'old.json').write_text(json.dumps({'kind': 'parallel', 'tasks': None, 'lines': [3]}))
        self.call('task', '--run', 'old', 'g1', '--status', 'running', '--line', 'g1')
        data = self.data('old')
        self.assertEqual([t['id'] for t in data['tasks']], ['g1'])
        self.assertEqual(data['lines'], [{'name': 'g1', 'title': ''}])
        run = self.start(session='${CLAUDE_SESSION_ID}', run='x')
        self.assertEqual(self.data(run)['session'], '')

    def test_task_for_records_batched_fixup_targets(self):
        run = self.start(run='fixup-targets')
        self.call('task', '--run', run, 'T-1b', '--status', 'fixup', '--for', 'T-1,T-2', 'T-3')
        data = self.data(run)
        self.assertTrue(Path(data['project_root']).is_absolute())
        self.assertEqual(data['tasks'][0]['for_tasks'], ['T-1', 'T-2', 'T-3'])
        self.assertEqual(data['events'][-1]['for_tasks'], ['T-1', 'T-2', 'T-3'])

    def test_sweep_keeps_a_run_resumed_before_it_got_the_lock(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'FLEET_HOME': tmp}):
            folder, path = Path(tmp) / 'runs/r1', Path(tmp) / 'runs/r1.json'
            folder.mkdir(parents=True)
            data = {'kind': 'parallel', 'run': 'r1', 'status': 'done', 'finished': '2026-01-01T00:00:00+00:00'}
            path.write_text(json.dumps(data))
            for one in (folder, path):
                os.utime(one, (1, 1))
            real = run_progress.try_lock

            @contextlib.contextmanager
            def resumed_first(run):
                path.write_text(json.dumps({**data, 'status': 'running', 'finished': None}))
                with real(run) as free:
                    yield free
            with patch.object(run_progress, 'try_lock', resumed_first):
                self.assertEqual(run_progress.sweep(days=7, stale_days=14), [])
            self.assertTrue(folder.is_dir() and path.is_file())

    def test_start_avoids_reusing_archived_run_id_and_sweep_skips_on_archive_error(self):
        # Archived ID forces a -2 suffix on a later start --run with the same name
        (self.home / 'runs-archive.jsonl').write_text(json.dumps({'run': 'dup-run'}) + '\n')
        allocated = self.start(run='dup-run')
        self.assertEqual(allocated, 'dup-run-2')
        # If archive write fails during sweep, the run folder and JSON are preserved
        run = self.start(run='keep-me')
        self.call('path', '--run', run)
        self.call('finish', '--run', run)
        self.age(run, days=10, finished_days=10)
        with unittest.mock.patch.object(run_progress, 'archive_run', side_effect=OSError('disk full')):
            lines = run_progress.sweep(days=7, stale_days=14)
        self.assertTrue(any('archive failed' in line for line in lines), lines)
        self.assertTrue((self.home / 'runs' / run).is_dir())
        self.assertTrue((self.home / 'runs' / f'{run}.json').is_file())

    def test_clean_and_finish_read_the_kept_days_from_the_settings(self):
        root = self.home / 'project'
        (root / 'config').mkdir(parents=True)
        (root / 'config/parallel.json').write_text(json.dumps({'keep_days_done': 20, 'keep_days_stale': 50}))
        with patch.object(run_progress.Path, 'cwd', return_value=root):
            done, idle = self.start(run='done-run'), self.start(run='idle-run')
            for run in (done, idle):
                self.call('path', '--run', run)
            self.assertIn('(20 days after the finish)', self.call('finish', '--run', done)[1])
            self.age(done, days=10, finished_days=10)
            self.age(idle, days=40)
            self.call('clean')
            self.assertTrue((self.home / 'runs' / done).is_dir() and (self.home / 'runs' / idle).is_dir())
            self.call('clean', '--days', '7', '--stale-days', '30')  # an option still wins
            self.assertFalse((self.home / 'runs' / done).exists() or (self.home / 'runs' / idle).exists())

    def test_clean_respects_each_project_retention_and_explicit_overrides(self):
        roots = [self.home / name for name in ('short', 'long')]
        for root, done, stale in ((roots[0], 3, 5), (roots[1], 20, 50)):
            (root / 'config').mkdir(parents=True)
            (root / 'config/parallel.json').write_text(json.dumps({'keep_days_done': done, 'keep_days_stale': stale}))
            with patch.object(run_progress.Path, 'cwd', return_value=root):
                finished, idle = self.start(run=root.name + '-done'), self.start(run=root.name + '-idle')
                for run in (finished, idle):
                    self.call('path', '--run', run)
                self.call('finish', '--run', finished)
                self.age(finished, days=10, finished_days=10)
                self.age(idle, days=10)
        with patch.object(run_progress, 'ROOT', roots[0]):
            self.call('clean')
        for suffix in ('done', 'idle'):
            self.assertFalse((self.home / 'runs' / ('short-' + suffix)).exists())
            self.assertTrue((self.home / 'runs' / ('long-' + suffix)).exists())
        self.call('clean', '--days', '7')
        self.assertFalse((self.home / 'runs/long-done').exists())
        self.assertTrue((self.home / 'runs/long-idle').exists())

    def test_removed_worktree_keeps_its_recorded_retention(self):
        root = self.home / 'worktree'
        (root / 'config').mkdir(parents=True)
        (root / 'config/parallel.json').write_text(json.dumps({'keep_days_done': 20, 'keep_days_stale': 50}))
        with patch.object(run_progress.Path, 'cwd', return_value=root):
            finished, idle = self.start(run='gone-done'), self.start(run='gone-idle')
            for run in (finished, idle):
                self.call('path', '--run', run)
            self.call('finish', '--run', finished)
        self.age(finished, days=10, finished_days=10)
        self.age(idle, days=40)
        shutil.rmtree(root)
        self.call('clean')
        self.assertTrue((self.home / 'runs/gone-done').exists())
        self.assertTrue((self.home / 'runs/gone-idle').exists())

    def test_an_absurd_number_of_kept_days_never_stops_the_caller(self):
        run = self.start(run='far')
        code, _, err = self.call('finish', '--run', run, '--keep-days', '99999999')
        self.assertEqual(code, 0)
        self.assertIn('run_progress:', err)

    def test_run_ids_cannot_leave_the_folder(self):
        run = self.start(run='../../etc/passwd')
        self.assertNotIn('/', run)
        self.assertTrue((self.home / 'runs' / f'{run}.json').is_file())

    def test_wrong_arguments_exit_2(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            run_progress.main(['task', '--run', 'x', 'T1', '--status', 'maybe'])
        self.assertEqual(raised.exception.code, 2)

    def age(self, run, days, finished_days=None):
        """Set the run's file, folder and contents back by days; with finished_days, the run finished that long ago."""
        runs = self.home / 'runs'
        path = runs / f'{run}.json'
        if finished_days is not None:
            data = json.loads(path.read_text())
            stamp = datetime.now().astimezone() - timedelta(days=finished_days)
            data.update(status='done', finished=stamp.isoformat(timespec='seconds'))
            path.write_text(json.dumps(data))
        when = time.time() - days * 86400
        for item in [path, runs / run, *(runs / run).rglob('*')]:
            if item.exists():
                os.utime(item, (when, when))

    def test_path_creates_the_run_folder_and_finish_names_it(self):
        run = self.start(run='myapp-q2')
        code, folder, _ = self.call('path', '--run', run)
        self.assertEqual((code, folder), (0, str(self.home / 'runs' / 'myapp-q2')))
        self.assertTrue(Path(folder).is_dir())
        self.assertEqual(self.call('path', '--run', run)[1], folder, 'a second call keeps the folder')
        (Path(folder) / 'queue.md').write_text('| line | ID |\n')
        code, out, _ = self.call('finish', '--run', run, '--keep-days', '3')
        self.assertIn(f'run folder {folder}; clean removes it after', out)
        self.assertIn('(3 days after the finish)', out)
        self.assertTrue((Path(folder) / 'queue.md').is_file(), 'finish keeps the folder')
        # The folder stays out of the panel's way: a path outside runs/ is impossible.
        self.assertNotIn('..', self.call('path', '--run', '../x')[1])

    def test_clean_removes_old_finished_and_stale_runs_only(self):
        runs = self.home / 'runs'
        for run in ('done-old', 'done-new', 'stale', 'idle-short', 'running'):
            self.start(run=run)
            self.call('path', '--run', run)
            (runs / run / 'brief.md').write_text('brief')
        self.age('done-old', 8, finished_days=8)    # finished 8 days ago: removed
        self.age('done-new', 6, finished_days=6)    # finished 6 days ago: kept
        self.age('stale', 31)                       # unfinished, idle 31 days: removed
        self.age('idle-short', 29)                  # unfinished, idle 29 days: kept
        (runs / 'orphan').mkdir()                   # a folder without a run file, idle 40 days: removed
        os.utime(runs / 'orphan', (time.time() - 40 * 86400,) * 2)
        (runs / 'MyApp-cross.json').write_text(json.dumps({'run': 'cross', 'status': 'done'}))
        (runs / 'MyApp-cross').mkdir()                # a folder beside a cross-check run: never ours
        os.utime(runs / 'MyApp-cross', (time.time() - 90 * 86400,) * 2)
        code, out, err = self.call('clean')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(sorted(p.name for p in runs.iterdir() if p.is_dir()),
                         ['MyApp-cross', 'done-new', 'idle-short', 'running'])
        self.assertFalse((runs / 'done-old.json').exists())
        self.assertFalse((runs / '.done-old.lock').exists())
        self.assertTrue((runs / 'running.json').is_file())
        self.assertEqual(len(out.splitlines()), 3)
        self.assertIn('finished', out)
        self.assertIn('unfinished, idle since', out)
        # Shorter limits from the settings, but never a run that changed in the last day.
        self.age('done-new', 3, finished_days=3)
        self.call('clean', '--days', '2', '--stale-days', '0')
        self.assertFalse((runs / 'done-new').exists())
        self.assertTrue((runs / 'running').is_dir(), 'a run that just changed is never removed')
        self.assertFalse((runs / 'idle-short').exists())

    def test_clean_never_removes_a_run_being_written(self):
        run = self.start(run='busy-old')
        self.call('path', '--run', run)
        self.age(run, 60)
        with run_progress.locked(run):
            self.assertEqual(self.call('clean')[1], '')
        self.assertTrue((self.home / 'runs' / run).is_dir())
        self.assertIn('busy-old', self.call('clean')[1])

    def test_a_missing_fleet_folder_and_its_parents_are_created_private(self):
        home = self.home / 'nested' / 'fleet'
        old = os.umask(0o022)
        try:
            with patch.dict(os.environ, {'FLEET_HOME': str(home)}):
                run = self.start()
                code, folder, _ = self.call('path', '--run', run)
        finally:
            os.umask(old)
        self.assertEqual(code, 0)
        for path in (self.home / 'nested', home, home / 'runs', Path(folder)):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700, path)

    def test_an_existing_fleet_folder_keeps_its_mode(self):
        self.home.chmod(0o755)
        (self.home / 'runs').mkdir(0o775)
        (self.home / 'runs').chmod(0o775)
        self.start()
        self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE((self.home / 'runs').stat().st_mode), 0o775)

    def test_task_note(self):
        run = self.start(run='notes')
        self.call('task', '--run', run, 'M-1', '--status', 'done', '--note', 'precheck GO: migration check')
        self.assertEqual(self.data(run)['tasks'][0]['note'], 'precheck GO: migration check')

    def test_parallel_updates_are_not_lost(self):
        run = self.start(run='busy')
        threads = [threading.Thread(target=run_progress.main, args=(['task', '--run', run, f'T{i}', '--status', 'done'],))
                   for i in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(t['id'] for t in self.data(run)['tasks']), sorted(f'T{i}' for i in range(20)))

    def test_save_copies_artifact_into_durable_run_folder(self):
        run = self.start(run='durable')
        src = self.home / 'scratch-plan.md'
        src.write_text('# Plan\nstep 1\n', encoding='utf-8')
        code, out, err = self.call('save', '--run', run, '--name', 'plan.md', '--from', str(src))
        self.assertEqual((code, err), (0, ''))
        dest = Path(out.strip())
        self.assertEqual(dest, self.home / 'runs' / run / 'plan.md')
        self.assertEqual(dest.read_text(encoding='utf-8'), '# Plan\nstep 1\n')

    def test_every_change_is_kept_as_a_timed_event(self):
        run = self.start(run='history')
        self.call('current', '--run', run, 'T1')
        self.call('task', '--run', run, 'T1', '--status', 'running')  # no change: no event
        self.call('review', '--run', run, 'T1', 'running')
        self.call('review', '--run', run, 'T1', 'done', '--findings', '2')
        self.call('task', '--run', run, 'T1', '--status', 'failed', '--note', 'tests red')
        self.call('finish', '--run', run, '--status', 'stopped')
        events = self.data(run)['events']
        self.assertTrue(all(event['at'] for event in events))
        self.assertEqual([{k: v for k, v in event.items() if k != 'at'} for event in events], [
            {'event': 'start'},
            {'event': 'task', 'task': 'T1', 'status': 'running'},
            {'event': 'review', 'task': 'T1', 'status': 'running'},
            {'event': 'review', 'task': 'T1', 'status': 'done', 'findings': 2},
            {'event': 'task', 'task': 'T1', 'status': 'failed', 'note': 'tests red'},
            {'event': 'finish', 'status': 'stopped'},
        ])

    def test_show_prints_the_timeline_in_order(self):
        run = self.start(run='shown')
        self.call('task', '--run', run, 'T1', '--status', 'running', '--line', 'g1')
        self.call('task', '--run', run, 'T1', '--status', 'done')
        self.call('finish', '--run', run)
        code, out, err = self.call('show', '--run', run)
        self.assertEqual((code, err), (0, ''))
        lines = out.splitlines()
        self.assertIn('shown', lines[0])
        self.assertIn('done', lines[0])
        body = [line.split(' ', 1)[1] for line in lines[1:]]
        self.assertEqual(body, ['start', 'task T1 running', 'task T1 done', 'finish done'])
        self.assertNotIn('interrupted', out)

    def test_show_flags_a_running_run_without_changes_for_long(self):
        run = self.start(run='idle')
        self.call('task', '--run', run, 'T1', '--status', 'running')
        path = self.home / 'runs' / f'{run}.json'
        data = json.loads(path.read_text())
        data['updated'] = (datetime.now().astimezone() - timedelta(hours=3)).isoformat(timespec='seconds')
        path.write_text(json.dumps(data))
        _, out, _ = self.call('show', '--run', run)
        self.assertIn('probably interrupted', out)
        self.assertIn(f'finish --run {run} --status stopped', out)

    def test_show_lists_the_tasks_of_a_run_written_before_events(self):
        run = self.start(run='older')
        self.call('task', '--run', run, 'T1', '--status', 'done')
        path = self.home / 'runs' / f'{run}.json'
        data = json.loads(path.read_text())
        del data['events']
        path.write_text(json.dumps(data))
        code, out, err = self.call('show', '--run', run)
        self.assertEqual((code, err), (0, ''))
        self.assertIn('no events', out)
        self.assertIn('task T1 done', out)


if __name__ == '__main__':
    unittest.main()
