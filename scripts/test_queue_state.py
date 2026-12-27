"""Tests for scripts/queue_state.py: parallel config validation and queue state machine."""
import contextlib
import io
import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import preflight
import queue_state
import queue_workflow


class QueueStateTests(unittest.TestCase):
    def test_parallel_errors_catches_misspelled_keys_and_bad_types(self):
        self.assertEqual(queue_state.parallel_errors({'max_lines': 4, 'autostart': 'clear'}), [])
        errs = queue_state.parallel_errors({'max_line': 4, 'autostart': 'always', 'fill_slots': 'yes',
                                            'risky': {'path': []}})
        joined = '\n'.join(errs)
        self.assertIn("unknown key 'max_line'", joined)
        self.assertIn("'autostart'", joined)
        self.assertIn("'fill_slots'", joined)
        self.assertIn("risky.path", joined)

    def test_next_actions_is_read_only_and_marks_retry_budget_and_reviews(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'queue.json'
            tasks = [{'id': 'exhausted', 'line': 'A'}, {'id': 'ready', 'line': 'A'},
                     {'id': 'review', 'line': 'B', 'status': 'reviewing'},
                     {'id': 'fix', 'line': 'C', 'status': 'fixup'},
                     {'id': 'held', 'line': 'D', 'status': 'held', 'held': True}]
            data = queue_state.init_queue(path, [{**task, 'tier': 'normal'} for task in tasks],
                                          max_lines=2, max_task_starts=1,
                                          policy={'autostart': 'clear-and-held', 'fill_slots': True})
            data['tasks'][0]['starts'] = 1
            queue_state.write_queue(path, data)
            before = path.read_bytes()
            report = queue_state.next_actions(queue_state.read_queue(path))
            by_id = {row['id']: row for row in report['tasks']}
            self.assertEqual(by_id['exhausted']['action'], 'decision')
            self.assertEqual(by_id['exhausted']['starts_remaining'], 0)
            self.assertEqual(by_id['fix']['action'], 'claim-fixup')
            self.assertEqual(by_id['ready']['action'], 'claim')
            self.assertEqual(by_id['review']['action'], 'review')
            self.assertEqual(by_id['held']['action'], 'held-review')
            self.assertEqual(queue_state.next_actions(queue_state.read_queue(path)), report)
            self.assertEqual(path.read_bytes(), before)

    def test_wait_resolution_and_review_evidence_are_enforced_before_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'queue.json'
            queue_state.init_queue(path, [{'id': 'T1', 'line': 'A', 'tier': 'high',
                                          'waits_for': {'branch': 'feature', 'event': 'merged'}}],
                                   policy={'review_each_task': True})
            self.assertEqual(queue_state.next_actions(queue_state.read_queue(path))['tasks'][0]['action'], 'wait')
            queue_state.resolve_wait(path, 'T1', 'merged', 'verified upstream ancestry')
            self.assertEqual(queue_state.next_actions(queue_state.read_queue(path))['tasks'][0]['action'], 'claim')
            queue_state.claim_task(path, 'T1')
            with self.assertRaisesRegex(ValueError, 'required task review evidence'):
                queue_state.record_review(path, 'T1', reviewers=['codex'])
            self.assertEqual(queue_state.read_queue(path)['tasks'][0]['status'], 'running')
            self.assertEqual(queue_state.record_review(path, 'T1', reviewers=['codex', 'opencode'])['status'], 'done')

    def test_init_refuses_a_task_without_a_tier_when_every_task_is_reviewed(self):
        # Such a task could never finish: record_review refuses it whatever the reviewers (#310).
        message = 'task T2: a review tier is needed when every task is reviewed'
        tasks = [{'id': 'T1', 'tier': 'low'}, {'id': 'T2'}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'queue.json'
            for policy in ({'review_each_task': True}, {}):  # a policy without the key reviews every task
                with self.subTest(policy=policy), self.assertRaisesRegex(ValueError, message):
                    queue_state.init_queue(path, tasks, policy=policy)
                self.assertFalse(path.exists())
            # Also one that does not start now: a blocked task can be queued later, and nothing sets its tier then.
            with self.assertRaisesRegex(ValueError, 'task T3: a review tier is needed'):
                queue_state.init_queue(path, [{'id': 'T3', 'status': 'blocked'}], policy={'review_each_task': True})
            self.assertFalse(path.exists())
            for policy in ({'review_each_task': False}, None):
                with self.subTest(policy=policy):
                    data = queue_state.init_queue(path, tasks, policy=policy)
                    self.assertIsNone(data['tasks'][1]['tier'])

    def test_a_task_needs_as_many_reviewers_as_its_tier_has_queue_steps(self):
        # review_counts: the queue steps per tier of review_tiers, snapshotted with the queue's policy (#306).
        for counts, tier, few, enough in (({'high': 1}, 'high', [], ['codex']),
                                          ({'high': 3}, 'high', ['codex', 'antigravity'], ['codex', 'antigravity', 'opencode']),
                                          ({'normal': 2}, 'normal', ['codex', 'codex'], ['codex', 'ap-reviewer']),
                                          ({'normal': 2}, 'high', ['codex'], ['codex', 'antigravity']),   # a tier left out
                                          (None, 'normal', [], ['codex'])):                               # an older queue
            with self.subTest(counts=counts, tier=tier), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'queue.json'
                policy = {'review_each_task': True, **({'review_counts': counts} if counts else {})}
                queue_state.init_queue(path, [{'id': 'T1', 'line': 'A', 'tier': tier}], policy=policy)
                queue_state.claim_task(path, 'T1')
                with self.assertRaisesRegex(ValueError, 'required task review evidence'):
                    queue_state.record_review(path, 'T1', reviewers=few)
                self.assertEqual(queue_state.record_review(path, 'T1', reviewers=enough)['status'], 'done')

    def test_fewer_reviewers_than_the_tier_asks_for_need_ap_reviewer_among_them_and_a_reason(self):
        # `review --tier` ends a review as `no review:` once ap-reviewer stands in for an earlier one, so a tier of
        # N steps can end with fewer than N reviewers: ap-reviewer alone, or an external agent and ap-reviewer.
        for need, reviewers in ((2, ['ap-reviewer']), (3, ['codex', 'ap-reviewer']), (3, ['ap-reviewer'])):
            with self.subTest(need=need, reviewers=reviewers), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'queue.json'
                queue_state.init_queue(path, [{'id': 'T1', 'line': 'A', 'tier': 'high'}],
                                       policy={'review_each_task': True, 'review_counts': {'high': need}})
                queue_state.claim_task(path, 'T1')
                with self.assertRaisesRegex(ValueError, 'required task review evidence'):
                    queue_state.record_review(path, 'T1', reviewers=reviewers)
                with self.assertRaisesRegex(ValueError, 'ap-reviewer among the reviewers and a reason'):
                    queue_state.record_review(path, 'T1', reviewers=reviewers, single_fallback=True, note=' ')
                with self.assertRaisesRegex(ValueError, 'ap-reviewer among the reviewers and a reason'):
                    queue_state.record_review(path, 'T1', reviewers=['codex'], single_fallback=True, note='no answer')
                self.assertEqual(queue_state.read_queue(path)['tasks'][0]['status'], 'running')
                task = queue_state.record_review(path, 'T1', reviewers=reviewers, single_fallback=True,
                                                 note='opencode gave no answer')
                self.assertEqual(task['status'], 'done')
                self.assertEqual(task['reviews'][-1]['reviewers'], reviewers)
                self.assertTrue(task['reviews'][-1]['single_fallback'])

    def test_queue_lifecycle_init_next_claim_review_release_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = Path(tmp) / 'queue.json'
            tasks_file = Path(tmp) / 'tasks.json'
            tasks_file.write_text(json.dumps([
                {'id': 'T-1', 'line': 'A', 'title': 'First', 'writes': ['a.py']},
                {'id': 'T-2', 'line': 'A', 'title': 'Second on A', 'needs': ['T-1'], 'writes': ['a.py']},
                {'id': 'T-3', 'line': 'B', 'title': 'Overlaps a.py', 'writes': ['a.py']},
                {'id': 'T-4', 'line': 'C', 'title': 'Independent held', 'held': True, 'writes': ['c.py']},
            ]))
            self.assertEqual(queue_state.main(['init', '--file', str(q), '--tasks', str(tasks_file), '--max-lines', '2']), 0)

            # T-1 and T-4 are runnable (T-2 needs T-1; T-3 overlaps T-1's write set a.py)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                queue_state.main(['next-runnable', '--file', str(q)])
            self.assertEqual(buf.getvalue().splitlines(), ['T-1', 'T-4'])

            # Claim T-1 -> T-4 still runnable, T-3 still blocked by write overlap
            queue_state.claim_task(q, 'T-1', 'A')
            self.assertEqual([t['id'] for t in queue_state.next_runnable(queue_state.read_queue(q))], ['T-4'])

            # Review with blocking finding -> routes to fixup
            reviewed = queue_state.record_review(q, 'T-1', blocking=1, note='missing check')
            self.assertEqual(reviewed['status'], 'fixup')

            # Re-claim and pass review -> done; now T-2 and T-3 become runnable (up to max_lines=2)
            queue_state.claim_task(q, 'T-1')
            reviewed = queue_state.record_review(q, 'T-1', blocking=0, fix_before_deploy=0)
            self.assertEqual(reviewed['status'], 'done')
            self.assertEqual([t['id'] for t in queue_state.next_runnable(queue_state.read_queue(q))], ['T-2', 'T-4'])

            # Held task passes review -> status held
            queue_state.claim_task(q, 'T-4', 'C')
            self.assertEqual(queue_state.record_review(q, 'T-4')['status'], 'held')

            # Release with blocked -> appears in summary
            queue_state.release_task(q, 'T-3', 'blocked', note='lock busy')
            summary = queue_state.format_summary(queue_state.read_queue(q))
            self.assertIn('done=1', summary)
            self.assertIn('held=1', summary)
            self.assertIn('T-3 [blocked]', summary)


    def test_init_refuses_a_dependency_graph_that_can_never_run(self):
        # Before, these queues were written and next-runnable then listed nothing, with no error.
        cases = {
            'duplicate task id T-1': [{'id': 'T-1'}, {'id': 'T-1'}],
            'T-1 needs unknown task T-9': [{'id': 'T-1', 'needs': ['T-9']}],
            'T-1 needs itself': [{'id': 'T-1', 'needs': ['T-1']}],
            'dependency cycle: T-1 -> T-2 -> T-3 -> T-1': [{'id': 'T-1', 'needs': ['T-2']},
                                                           {'id': 'T-2', 'needs': ['T-3']},
                                                           {'id': 'T-3', 'needs': ['T-1']}],
        }
        for message, tasks in cases.items():
            with self.subTest(message), tempfile.TemporaryDirectory() as tmp:
                q = Path(tmp) / 'queue.json'
                with self.assertRaisesRegex(ValueError, message):
                    queue_state.init_queue(q, tasks)
                self.assertFalse(q.exists())
        with tempfile.TemporaryDirectory() as tmp:  # a diamond is no cycle
            self.make_queue(tmp, [{'id': 'A'}, {'id': 'B', 'needs': ['A']}, {'id': 'C', 'needs': ['A']},
                                  {'id': 'D', 'needs': ['B', 'C']}])

    def test_init_rejects_malformed_ai_task_input_without_replacing_queue(self):
        cases = [
            ({'id': 'T-1'}, 'tasks must be a list'),
            ([None], 'task 1 must be an object'),
            ([{}], 'id must be a non-empty string'),
            ([{'id': 42}], 'id must be a non-empty string'),
            ([{'id': 'T-1', 'status': 'invented'}], 'unknown status'),
            ([{'id': 'T-1', 'held': 'false'}], 'held must be a boolean'),
            ([{'id': 'T-1', 'writes': 'foo.py'}], 'writes must be a list'),
            ([{'id': 'T-1', 'needs': [None]}], 'needs must be a list'),
            ([{'id': 'T-1', 'line': 1}], 'line must be a string'),
            ([{'id': 'T-1', 'waits_for': {}}], 'waits_for must name a branch'),
            ([{'id': 'T-1', 'waits_for': {'branch': 'feature', 'event': 'merged', 'pr': True}}],
             'waits_for must name a branch'),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            q = self.make_queue(tmp, [{'id': 'valid'}])
            before = q.read_bytes()
            for tasks, message in cases:
                with self.subTest(tasks=tasks), self.assertRaisesRegex(ValueError, message):
                    queue_state.init_queue(q, tasks)
                self.assertEqual(q.read_bytes(), before)
            queue_state.init_queue(q, [{'id': 'T-1', 'held': False, 'writes': ['foo.py'],
                                        'waits_for': {'branch': 'feature', 'event': 'merged', 'pr': 12}}])
            self.assertEqual(queue_state.next_runnable(queue_state.read_queue(q)), [])

    def test_invalid_review_counts_do_not_complete_or_mutate_a_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = self.make_queue(tmp, [{'id': 'T-1'}])
            queue_state.claim_task(q, 'T-1')
            before = q.read_bytes()
            for field in ('blocking', 'fix_before_deploy', 'low'):
                for count in (-1, True, 1.5, '0'):
                    with self.subTest(field=field, count=count), self.assertRaisesRegex(ValueError, field):
                        queue_state.record_review(q, 'T-1', **{field: count})
                    self.assertEqual(q.read_bytes(), before)
            self.assertEqual(queue_state.main(['record-review', '--file', str(q), 'T-1', '--blocking', '-1']), 1)
            self.assertEqual(q.read_bytes(), before)
            self.assertEqual(queue_state.record_review(q, 'T-1')['status'], 'done')

    def make_queue(self, tmp, tasks, max_lines=6):
        q = Path(tmp) / 'queue.json'
        queue_state.init_queue(q, tasks, max_lines)
        return q

    def test_claim_rechecks_slots_needs_and_write_overlap_under_the_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = self.make_queue(tmp, [
                {'id': 'T-1', 'line': 'A', 'writes': ['app/auth.py']},
                {'id': 'T-2', 'line': 'B', 'writes': ['app/auth.py']},
                {'id': 'T-3', 'line': 'C', 'needs': ['T-1'], 'writes': ['c.py']},
                {'id': 'T-4', 'line': 'D', 'writes': ['d.py']},
                {'id': 'T-5', 'line': 'E', 'writes': ['e.py']},
            ], max_lines=2)
            # Two coordinators both saw T-1 and T-2 as runnable before either claimed.
            queue_state.claim_task(q, 'T-1')
            with self.assertRaisesRegex(ValueError, 'overlaps a running task'):
                queue_state.claim_task(q, 'T-2')
            with self.assertRaisesRegex(ValueError, r'needs T-1 \(running\)'):
                queue_state.claim_task(q, 'T-3')
            queue_state.claim_task(q, 'T-4')
            with self.assertRaisesRegex(ValueError, 'no free slot'):
                queue_state.claim_task(q, 'T-5')
            self.assertEqual([t['status'] for t in queue_state.read_queue(q)['tasks']],
                             ['running', 'queued', 'queued', 'running', 'queued'])

    def test_write_sets_with_globs_and_folders_overlap(self):
        overlap = queue_state.writes_overlap
        self.assertTrue(overlap('app/auth/**', 'app/auth/login.py'))
        self.assertTrue(overlap('backend/**', 'backend/models.py'))
        self.assertTrue(overlap('**/*.py', 'app/main.py'))
        self.assertTrue(overlap('app/auth', 'app/auth/login.py'))
        self.assertTrue(overlap('app/*.py', 'app/**/*.py'))
        self.assertFalse(overlap('app/auth/**', 'app/billing/x.py'))
        self.assertFalse(overlap('app/*.py', 'app/sub/x.py'))
        self.assertFalse(overlap('docs/a.md', 'docs/b.md'))
        with tempfile.TemporaryDirectory() as tmp:
            q = self.make_queue(tmp, [
                {'id': 'T-1', 'line': 'A', 'writes': ['app/auth/**']},
                {'id': 'T-2', 'line': 'B', 'writes': ['app/auth/login.py']},
                {'id': 'T-3', 'line': 'C', 'writes': ['docs/x.md']},
            ])
            queue_state.claim_task(q, 'T-1')
            self.assertEqual([t['id'] for t in queue_state.next_runnable(queue_state.read_queue(q))], ['T-3'])

    def test_a_glob_overlaps_a_folder_it_reaches_into(self):
        overlap = queue_state.writes_overlap
        for glob, folder in (('src/**/*.py', 'src/sub'), ('src/*/x.py', 'src/sub'), ('**/*.py', 'src'), ('src/a**', 'src/ab/c')):
            self.assertTrue(overlap(glob, folder), (glob, folder))
            self.assertTrue(overlap(folder, glob), (folder, glob))
        self.assertFalse(overlap('src/*.py', 'src/sub'))
        self.assertFalse(overlap('src/*/x.py', 'src/sub/y.py'))
        self.assertFalse(overlap('src/**/*.py', 'docs'))

    def test_resuming_after_a_decision_repeats_the_claim_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = self.make_queue(tmp, [
                {'id': 'T-1', 'line': 'A', 'writes': ['a.py']},
                {'id': 'T-2', 'line': 'A', 'writes': ['a.py']},
                {'id': 'T-3', 'line': 'B', 'writes': ['b.py']},
            ], max_lines=1)
            queue_state.claim_task(q, 'T-1')
            queue_state.release_task(q, 'T-1', 'needs_decision')
            queue_state.claim_task(q, 'T-2')
            with self.assertRaisesRegex(ValueError, 'no free slot.*line A is busy.*overlaps a running task'):
                queue_state.release_task(q, 'T-1', 'running')
            self.assertEqual(queue_state.read_queue(q)['tasks'][0]['status'], 'needs_decision')
            queue_state.release_task(q, 'T-2', 'done')
            queue_state.claim_task(q, 'T-3')
            with self.assertRaisesRegex(ValueError, 'no free slot'):
                queue_state.release_task(q, 'T-1', 'running')
            queue_state.release_task(q, 'T-3', 'done')
            self.assertEqual(queue_state.release_task(q, 'T-1', 'running')['status'], 'running')

    def test_review_and_release_refuse_impossible_transitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = self.make_queue(tmp, [{'id': 'T-1', 'line': 'A'}, {'id': 'T-2', 'line': 'B'}])
            with self.assertRaisesRegex(ValueError, 'no commit to review'):
                queue_state.record_review(q, 'T-1')
            with self.assertRaisesRegex(ValueError, "cannot go from 'queued' to 'done'"):
                queue_state.release_task(q, 'T-1', 'done')
            with self.assertRaisesRegex(ValueError, "unknown status 'finished'"):
                queue_state.release_task(q, 'T-1', 'finished')
            queue_state.release_task(q, 'T-2', 'skipped')
            with self.assertRaisesRegex(ValueError, "cannot go from 'skipped' to 'queued'"):
                queue_state.release_task(q, 'T-2', 'queued')
            self.assertEqual(queue_state.main(['release', '--file', str(q), 'T-1', '--status', 'done']), 1)

    def test_held_or_skipped_dependency_does_not_start_the_dependent_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = self.make_queue(tmp, [
                {'id': 'T-1', 'line': 'H', 'held': True, 'writes': ['db/migration.sql']},
                {'id': 'T-2', 'line': 'A', 'needs': ['T-1'], 'writes': ['app/model.py']},
                {'id': 'T-3', 'line': 'B', 'writes': ['x.py']},
                {'id': 'T-4', 'line': 'C', 'needs': ['T-3'], 'writes': ['y.py']},
            ])
            queue_state.claim_task(q, 'T-1')
            self.assertEqual(queue_state.record_review(q, 'T-1')['status'], 'held')
            queue_state.release_task(q, 'T-3', 'skipped')
            self.assertEqual([t['id'] for t in queue_state.next_runnable(queue_state.read_queue(q))], [])
            summary = queue_state.format_summary(queue_state.read_queue(q))
            self.assertIn('T-2 [waits]', summary)
            self.assertIn('T-1 (held)', summary)
            self.assertIn('T-3 (skipped)', summary)
            queue_state.release_task(q, 'T-1', 'done')      # the user's cross-check merged the held branch
            self.assertEqual([t['id'] for t in queue_state.next_runnable(queue_state.read_queue(q))], ['T-2'])

    def test_line_goes_on_while_its_previous_task_is_reviewed(self):
        # #49 item 1: the line's next task starts at once; the review reads committed history only.
        with tempfile.TemporaryDirectory() as tmp:
            q = self.make_queue(tmp, [
                {'id': 'T-1', 'line': 'A', 'writes': ['a.py']},
                {'id': 'T-2', 'line': 'A', 'needs': ['T-1'], 'writes': ['a.py']},
                {'id': 'T-3', 'line': 'A', 'needs': ['T-2'], 'writes': ['a.py']},
                {'id': 'T-4', 'line': 'B', 'writes': ['a.py']},
                {'id': 'T-5', 'line': 'C', 'needs': ['T-1'], 'writes': ['c.py']},
                {'id': 'T-6', 'line': 'D', 'writes': ['d.py']},
            ], max_lines=2)
            runnable = lambda: [t['id'] for t in queue_state.next_runnable(queue_state.read_queue(q))]  # noqa: E731
            queue_state.claim_task(q, 'T-1')
            self.assertEqual(queue_state.main(['release', '--file', str(q), 'T-1', '--status', 'reviewing']), 0)
            # Same line: T-2 builds on the commit. Other lines: T-4 overlaps the write set under review, T-5's
            # dependency is not on the integration line yet; T-6 waits for the slot T-2 takes.
            self.assertEqual(runnable(), ['T-2', 'T-6'])
            queue_state.claim_task(q, 'T-2')
            self.assertEqual(queue_state.record_review(q, 'T-1', blocking=1)['status'], 'fixup')
            # The fixup waits for the line, and T-2 and the fixup on one line take one slot of two.
            with self.assertRaisesRegex(ValueError, 'line A is busy'):
                queue_state.claim_task(q, 'T-1')
            self.assertEqual(runnable(), ['T-6'])
            queue_state.release_task(q, 'T-2', 'reviewing')
            # The fixup goes before the line's next task.
            self.assertNotIn('T-3', runnable())
            queue_state.claim_task(q, 'T-1')
            self.assertEqual(queue_state.record_review(q, 'T-1')['status'], 'done')
            self.assertEqual(runnable(), ['T-3', 'T-5'])
            self.assertNotIn('[waits]', queue_state.format_summary(queue_state.read_queue(q)))
            self.assertEqual(queue_state.record_review(q, 'T-2')['status'], 'done')
            queue_state.claim_task(q, 'T-3')
            queue_state.release_task(q, 'T-3', 'reviewing')
            # A review ends only through record-review.
            with self.assertRaisesRegex(ValueError, "cannot go from 'reviewing' to 'done'"):
                queue_state.release_task(q, 'T-3', 'done')

    def test_task_under_review_blocks_an_overlapping_task_of_another_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = self.make_queue(tmp, [
                {'id': 'T-1', 'line': 'A', 'writes': ['a.py']},
                {'id': 'T-2', 'line': 'B', 'writes': ['a.py']},
            ])
            queue_state.claim_task(q, 'T-1')
            queue_state.release_task(q, 'T-1', 'reviewing')
            self.assertEqual(queue_state.next_runnable(queue_state.read_queue(q)), [])
            with self.assertRaisesRegex(ValueError, 'its write set overlaps a running task'):
                queue_state.claim_task(q, 'T-2')

    def test_two_pending_fixups_of_one_line_run_one_after_the_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = self.make_queue(tmp, [
                {'id': 'T-1', 'line': 'A', 'writes': ['a.py']},
                {'id': 'T-2', 'line': 'A', 'writes': ['a.py']},
                {'id': 'T-3', 'line': 'A', 'writes': ['a.py']},
            ])
            for task_id in ('T-1', 'T-2'):
                queue_state.claim_task(q, task_id)
                queue_state.release_task(q, task_id, 'reviewing')
            # Both reviews ask for a fixup; a batched low fixup is added on the same line too.
            queue_state.record_review(q, 'T-1', blocking=1)
            queue_state.record_review(q, 'T-2', fix_before_deploy=1, low=1)
            queue_state.add_fixup(q, 'T-2b', ['T-1'])
            queue_state.claim_task(q, 'T-2')
            for task_id in ('T-1', 'T-2b'):
                with self.assertRaisesRegex(ValueError, 'line A is busy'):
                    queue_state.claim_task(q, task_id)
            queue_state.record_review(q, 'T-2')
            queue_state.claim_task(q, 'T-1')
            queue_state.record_review(q, 'T-1')
            self.assertEqual(queue_state.next_runnable(queue_state.read_queue(q)), [])   # T-3 waits for T-2b
            queue_state.claim_task(q, 'T-2b')
            self.assertEqual(queue_state.record_review(q, 'T-2b')['status'], 'done')
            self.assertEqual([t['id'] for t in queue_state.next_runnable(queue_state.read_queue(q))], ['T-3'])

    def test_review_stopped_for_a_decision_resumes_without_a_second_running_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = self.make_queue(tmp, [
                {'id': 'T-1', 'line': 'A', 'writes': ['a.py']},
                {'id': 'T-2', 'line': 'A', 'needs': ['T-1'], 'writes': ['a.py']},
                {'id': 'T-3', 'line': 'B', 'writes': ['b.py']},
            ])
            queue_state.claim_task(q, 'T-1')
            queue_state.release_task(q, 'T-1', 'reviewing')
            queue_state.claim_task(q, 'T-2')
            queue_state.release_task(q, 'T-1', 'needs_decision', note='precheck BLOCKED')
            queue_state.release_task(q, 'T-1', 'reviewing')          # the user decided
            self.assertEqual(queue_state.record_review(q, 'T-1')['status'], 'done')
            statuses = [t['status'] for t in queue_state.read_queue(q)['tasks']]
            self.assertEqual(statuses.count('running'), 1)
            queue_state.release_task(q, 'T-3', 'needs_decision')
            with self.assertRaisesRegex(ValueError, 'no commit under review'):
                queue_state.release_task(q, 'T-3', 'reviewing')

    def test_a_line_is_held_or_not_as_a_whole(self):
        # A not-held task after a held one on its branch would end done and free other lines' dependents.
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, 'line x mixes held and not held'):
                self.make_queue(tmp, [{'id': 'H-1', 'line': 'x', 'held': True}, {'id': 'H-2', 'line': 'x'}])
            q = self.make_queue(tmp, [
                {'id': 'H-1', 'line': 'x', 'held': True},
                {'id': 'B-1', 'line': 'b', 'needs': ['H-1']},
                {'id': 'C-1'},
            ])
            with self.assertRaisesRegex(ValueError, 'B-1 is on line b, not x'):
                queue_state.claim_task(q, 'B-1', 'x')
            with self.assertRaisesRegex(ValueError, 'cannot join line x'):
                queue_state.claim_task(q, 'C-1', 'x')
            self.assertEqual(queue_state.claim_task(q, 'C-1', 'c')['line'], 'c')

    def test_add_takes_only_committed_tasks_and_a_real_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = self.make_queue(tmp, [{'id': '1', 'line': 'a'}, {'id': '2', 'line': 'a'}])
            with self.assertRaisesRegex(ValueError, 'not yet: 1'):
                queue_state.add_fixup(q, '1b', ['1'])
            queue_state.claim_task(q, '1')
            queue_state.release_task(q, '1', 'done')
            with self.assertRaisesRegex(ValueError, 'needs an ID'):
                queue_state.add_fixup(q, ' ', ['1'])
            self.assertEqual(queue_state.add_fixup(q, '1b', ['1', '1'])['fixes'], ['1'])

    def test_held_dependency_is_met_on_its_own_line_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = self.make_queue(tmp, [
                {'id': 'H-1', 'line': 'held-x', 'held': True, 'writes': ['a.py']},
                {'id': 'H-2', 'line': 'held-x', 'held': True, 'needs': ['H-1'], 'writes': ['b.py']},
                {'id': 'A-1', 'line': 'clear', 'needs': ['H-1'], 'writes': ['c.py']},
            ])
            queue_state.claim_task(q, 'H-1')
            self.assertEqual(queue_state.record_review(q, 'H-1')['status'], 'held')
            # H-2 builds on H-1 on the held branch; A-1 would start without H-1's change, which is never pushed.
            self.assertEqual([t['id'] for t in queue_state.next_runnable(queue_state.read_queue(q))], ['H-2'])
            summary = queue_state.format_summary(queue_state.read_queue(q))
            self.assertIn('A-1 [waits]', summary)
            self.assertNotIn('H-2 [waits]', summary)

    def test_batched_low_findings_get_a_fixup_task_also_on_a_held_line(self):
        # #49 item 2: record-review with only low findings ends the task, and a done or held task cannot be claimed.
        with tempfile.TemporaryDirectory() as tmp:
            q = self.make_queue(tmp, [
                {'id': '1', 'line': 'held-x', 'held': True, 'writes': ['a.py']},
                {'id': '2', 'line': 'held-x', 'held': True, 'needs': ['1'], 'writes': ['b.py']},
                {'id': '3', 'line': 'clear', 'writes': ['c.py']},
            ])
            for task_id in ('1', '2'):
                queue_state.claim_task(q, task_id)
                self.assertEqual(queue_state.record_review(q, task_id, low=1)['status'], 'held')
            self.assertEqual(queue_state.main(['add', '--file', str(q), '2b', '--for', '1,2', '--title', 'low']), 0)
            added = queue_state._find(queue_state.read_queue(q), '2b')
            self.assertEqual((added['status'], added['line'], added['held'], added['writes'], added['fixes']),
                             ('fixup', 'held-x', True, ['a.py', 'b.py'], ['1', '2']))
            queue_state.claim_task(q, '2b')
            self.assertEqual(queue_state.record_review(q, '2b')['status'], 'held')
            with self.assertRaisesRegex(ValueError, 'already exists'):
                queue_state.add_fixup(q, '2b', ['1'])
            with self.assertRaisesRegex(ValueError, 'share one line'):
                queue_state.add_fixup(q, '4b', ['1', '3'])
            with self.assertRaisesRegex(ValueError, 'unknown task id: 9'):
                queue_state.add_fixup(q, '9b', ['9'])
            queue_state.claim_task(q, '3')
            queue_state.release_task(q, '3', 'done')
            self.assertEqual(queue_state.add_fixup(q, '3b', ['3'], writes=['c_test.py'])['writes'], ['c_test.py'])
            self.assertFalse(queue_state._find(queue_state.read_queue(q), '3b')['held'])



class AttemptLimitTests(unittest.TestCase):
    """A task stops for the user's decision after max_task_starts claims from queued or max_fixup_rounds fixups."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Path(self.tmp.name) / 'queue.json'
        tasks = Path(self.tmp.name) / 'tasks.json'
        tasks.write_text(json.dumps([{'id': 'T-1', 'line': 'A', 'title': 'First', 'writes': ['a.py']}]))
        self.assertEqual(queue_state.main(['init', '--file', str(self.q), '--tasks', str(tasks)]), 0)

    def tearDown(self):
        self.tmp.cleanup()

    def task(self):
        return queue_state.read_queue(self.q)['tasks'][0]

    def test_defaults_are_three_starts_and_two_fixup_rounds(self):
        data = queue_state.read_queue(self.q)
        self.assertEqual((data['max_task_starts'], data['max_fixup_rounds']), (3, 2))

    def test_the_fourth_start_waits_for_a_decision_which_gives_a_new_budget(self):
        for _ in range(3):
            queue_state.claim_task(self.q, 'T-1', 'A')
            queue_state.release_task(self.q, 'T-1', 'failed')
            queue_state.release_task(self.q, 'T-1', 'queued')
        with self.assertRaisesRegex(ValueError, r'T-1 has started 3 times \(max_task_starts\); it waits for your decision'):
            queue_state.claim_task(self.q, 'T-1', 'A')
        self.assertEqual(self.task()['status'], 'needs_decision')
        self.assertIn('max_task_starts', self.task()['note'])
        # The user decides to go on: the task gets a new budget.
        queue_state.release_task(self.q, 'T-1', 'queued')
        self.assertEqual(queue_state.claim_task(self.q, 'T-1', 'A')['starts'], 1)

    def test_a_third_fixup_round_waits_for_a_decision(self):
        queue_state.claim_task(self.q, 'T-1', 'A')
        for _ in range(2):
            self.assertEqual(queue_state.record_review(self.q, 'T-1', blocking=1)['status'], 'fixup')
            queue_state.claim_task(self.q, 'T-1')  # a fixup claim is not a new start
        task = queue_state.record_review(self.q, 'T-1', blocking=1)
        self.assertEqual(task['status'], 'needs_decision')
        self.assertIn('max_fixup_rounds (2)', task['note'])
        self.assertEqual(task['starts'], 1)
        # Findings that need no fixup still end the task.
        queue_state.release_task(self.q, 'T-1', 'queued')
        queue_state.claim_task(self.q, 'T-1', 'A')
        self.assertEqual(queue_state.record_review(self.q, 'T-1', low=2)['status'], 'done')

    def test_zero_turns_a_limit_off_and_older_queues_get_the_defaults(self):
        data = queue_state.read_queue(self.q)
        data['max_task_starts'] = 0
        del data['max_fixup_rounds']  # a queue made before the limits
        queue_state.write_queue(self.q, data)
        for _ in range(5):
            queue_state.claim_task(self.q, 'T-1', 'A')
            queue_state.release_task(self.q, 'T-1', 'queued')
        queue_state.claim_task(self.q, 'T-1', 'A')
        for _ in range(2):
            queue_state.record_review(self.q, 'T-1', blocking=1)
            queue_state.claim_task(self.q, 'T-1')
        self.assertEqual(queue_state.record_review(self.q, 'T-1', blocking=1)['status'], 'needs_decision')

    def test_init_takes_the_limits_from_the_command_line(self):
        tasks = Path(self.tmp.name) / 'tasks.json'
        self.assertEqual(queue_state.main(['init', '--file', str(self.q), '--tasks', str(tasks),
                                           '--max-task-starts', '5', '--max-fixup-rounds', '0']), 0)
        data = queue_state.read_queue(self.q)
        self.assertEqual((data['max_task_starts'], data['max_fixup_rounds']), (5, 0))


class AntiSpinTests(unittest.TestCase):
    """A task that fails the same way twice, or reaches a token budget, stops for the user's decision."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Path(self.tmp.name) / 'queue.json'
        tasks = Path(self.tmp.name) / 'tasks.json'
        tasks.write_text(json.dumps([{'id': 'T-1', 'line': 'A', 'title': 'First', 'writes': ['a.py']}]))
        self.assertEqual(queue_state.main(['init', '--file', str(self.q), '--tasks', str(tasks)]), 0)

    def tearDown(self):
        self.tmp.cleanup()

    def task(self):
        return queue_state.read_queue(self.q)['tasks'][0]

    def attempt(self, signature):
        queue_state.claim_task(self.q, 'T-1', 'A')
        return queue_state.release_task(self.q, 'T-1', 'queued', signature=signature)

    def test_the_same_signature_twice_stops_the_task(self):
        self.assertEqual(self.attempt('boom')['status'], 'queued')
        task = self.attempt('boom')
        self.assertEqual(task['status'], 'needs_decision')
        self.assertIn('same failure twice: boom', task['note'])
        # The user decides to go on: a new budget of attempts.
        queue_state.release_task(self.q, 'T-1', 'queued')
        self.assertEqual(self.attempt('boom')['status'], 'queued')

    def test_a_failed_then_queued_task_with_a_repeated_signature_is_not_claimable(self):
        queue_state.claim_task(self.q, 'T-1', 'A')
        queue_state.release_task(self.q, 'T-1', 'failed', signature='boom')
        queue_state.release_task(self.q, 'T-1', 'queued')
        queue_state.claim_task(self.q, 'T-1', 'A')
        queue_state.release_task(self.q, 'T-1', 'failed', signature='boom')
        self.assertEqual(self.task()['status'], 'needs_decision')
        queue_state.release_task(self.q, 'T-1', 'queued')
        self.assertEqual(self.task()['status'], 'queued')

    def test_two_identical_failed_releases_need_a_decision_at_once(self):
        for _ in range(2):
            queue_state.claim_task(self.q, 'T-1', 'A')
            queue_state.release_task(self.q, 'T-1', 'failed', signature='boom')
            if _ == 0:
                self.assertEqual(self.task()['status'], 'failed')
                queue_state.release_task(self.q, 'T-1', 'queued')
        self.assertEqual(self.task()['status'], 'needs_decision')
        self.assertIn('same failure twice: boom', self.task()['note'])

    def test_signature_keeps_the_file_name_of_a_temp_path(self):
        sig = queue_state.failure_signature
        self.assertEqual(sig('PermissionError: /tmp/pytest-12/settings.json'), sig('PermissionError: /tmp/pytest-13/settings.json'))
        self.assertNotEqual(sig('PermissionError: /tmp/pytest-12/settings.json'), sig('PermissionError: /tmp/pytest-13/database.sqlite'))

    def test_signature_ignores_generated_temp_names(self):
        sig = queue_state.failure_signature
        self.assertEqual(sig("PermissionError: '/tmp/tmpzq3xkrtc'"), sig("PermissionError: '/tmp/tmpwjns_gkv'"))
        self.assertEqual(sig('error: /tmp/pytest-of-bob/pytest-3/test_a0/tmpab12_cd9.json'),
                         sig('error: /tmp/pytest-of-bob/pytest-4/test_b0/tmpxy98_zz1.json'))
        self.assertNotEqual(sig('PermissionError: /tmp/tmpzqmxkrtc/settings.json'), sig('PermissionError: /tmp/tmpzqmxkrtc/database.sqlite'))
        for a, b in (('tmpconfig.json', 'tmpbackup.json'), ('tmpmanifest.json', 'tmpmetadata.json'), ('tmpmanifest.json', 'tmpreleases.json')):
            with self.subTest(a=a, b=b):  # ordinary names that start with tmp are kept
                self.assertNotEqual(sig(f'PermissionError: /tmp/{a}'), sig(f'PermissionError: /tmp/{b}'))

    def test_signature_hex_ids(self):
        sig = queue_state.failure_signature
        self.assertEqual(sig('bad DEADBEEF'), sig('bad cafebabe'))
        self.assertEqual(sig('bad ABC1234'), sig('bad 1234abc'))
        self.assertEqual(sig('added facade'), 'added facade')

    def test_negative_token_counts_are_ignored(self):
        self.assertEqual(queue_state._tokens([{'fresh': -50, 'output': 7}, {'write': 3}]), 10)
        self.assertEqual(queue_state._budget_note({'run_tokens': 5}, [{'fresh': -1}, {'task': 'x'}]),
                         'token budget set but no usage recorded; not enforced')
        self.assertIsNone(queue_state._budget_note({'run_tokens': 5}, [{'fresh': 1}]))

    def test_different_signatures_stay_claimable_within_the_start_limit(self):
        self.assertEqual(self.attempt('boom')['status'], 'queued')
        self.assertEqual(self.attempt('bang')['status'], 'queued')
        self.assertEqual(self.attempt('boom')['status'], 'queued')
        self.assertEqual(queue_state.next_actions(queue_state.read_queue(self.q))['tasks'][0]['action'], 'decision')

    def test_next_actions_shows_the_repeated_failure(self):
        self.attempt('boom')
        data = queue_state.read_queue(self.q)
        data['tasks'][0]['failures'].append({'at': 'x', 'status': 'queued', 'signature': 'boom'})
        entry = queue_state.next_actions(data)['tasks'][0]
        self.assertEqual(entry['action'], 'decision')
        self.assertIn('same failure twice: boom', entry['blockers'][0])
        queue_state.write_queue(self.q, data)
        with self.assertRaisesRegex(ValueError, 'same failure twice'):
            queue_state.claim_task(self.q, 'T-1', 'A')
        self.assertEqual(self.task()['status'], 'needs_decision')

    def test_signature_normalization(self):
        sig = queue_state.failure_signature
        self.assertEqual(sig('FAILED at 2026-12-21T10:11:12Z in /tmp/pytest-of-u/pytest-12/x.py line 41 id 0xdeadbeef'),
                         sig('FAILED at 2026-12-22 01:02:03.5+02:00 in /tmp/pytest-of-u/pytest-99/x.py line 7 id 0xabc123'))
        self.assertEqual(sig('\n  Error: abc1234def took 12:00:01\nsecond line'), sig('Error: 99aaaa1 took 03:04:05'))
        self.assertNotEqual(sig('AssertionError: a'), sig('AssertionError: b'))
        self.assertEqual(sig('whatever', ['test_b', 'test_a', 'test_a']), 'tests: test_a, test_b')
        self.assertEqual(sig('other text', ['test_a', 'test_b']), sig('x', ['test_b', 'test_a']))

    def test_release_records_the_signature_from_the_command_line(self):
        queue_state.claim_task(self.q, 'T-1', 'A')
        args = ['release', '--file', str(self.q), 'T-1', '--status', 'queued']
        self.assertEqual(queue_state.main(args + ['--error', 'Fail 12 at 10:00:00']), 0)
        self.assertEqual(self.task()['failures'][0]['signature'], 'Fail <n> at <time>')
        queue_state.claim_task(self.q, 'T-1', 'A')
        self.assertEqual(queue_state.main(args + ['--failing-test', 'b', '--failing-test', 'a']), 0)
        self.assertEqual(self.task()['failures'][1]['signature'], 'tests: a, b')

    def run_with(self, budget, rows, func):
        root = Path(self.tmp.name) / 'root'
        (root / 'config').mkdir(parents=True, exist_ok=True)
        (root / 'config/parallel.json').write_text(json.dumps({} if budget is None else {'budget': budget}))
        with patch.object(queue_state, 'ROOT', root), patch.object(queue_state, 'usage_rows', return_value=rows):
            return func()

    def test_a_reached_task_budget_refuses_the_claim_and_shows_a_decision(self):
        rows = [{'task': 'A: T-1', 'fresh': 600, 'write': 300, 'output': 100, 'cached': 99999},
                {'task': 'A: T-2', 'fresh': 5000}]
        actions = self.run_with({'task_tokens': 1000, 'run_tokens': None},
                                rows, lambda: queue_state.next_actions(queue_state.read_queue(self.q)))
        entry = actions['tasks'][0]
        self.assertEqual(entry['action'], 'decision')
        self.assertIn('task token budget reached: 1000 of 1000', entry['blockers'][0])
        with self.assertRaisesRegex(ValueError, 'task token budget reached: 1000 of 1000'):
            self.run_with({'task_tokens': 1000}, rows, lambda: queue_state.claim_task(self.q, 'T-1', 'A'))
        self.assertEqual(self.task()['status'], 'needs_decision')

    def test_resuming_a_decision_checks_the_budget_but_not_old_failures(self):
        queue_state.claim_task(self.q, 'T-1', 'A')
        queue_state.release_task(self.q, 'T-1', 'needs_decision')
        rows = [{'task': 'A: T-1', 'fresh': 1000}]
        resume = lambda: queue_state.release_task(self.q, 'T-1', 'running')  # noqa: E731
        with self.assertRaisesRegex(ValueError, 'task token budget reached: 1000 of 1000'):
            self.run_with({'task_tokens': 1000}, rows, resume)
        self.assertEqual(self.task()['status'], 'needs_decision')
        data = queue_state.read_queue(self.q)
        data['tasks'][0]['failures'] = [{'signature': 'x'}, {'signature': 'x'}]
        queue_state.write_queue(self.q, data)
        self.assertEqual(self.run_with({'task_tokens': 1001}, rows, resume)['status'], 'running')

    def test_a_reached_run_budget_counts_every_run(self):
        rows = [{'task': 'A: T-1', 'fresh': 400}, {'task': 'B: T-2', 'output': 700}]
        with self.assertRaisesRegex(ValueError, 'run token budget reached: 1100 of 1100'):
            self.run_with({'run_tokens': 1100}, rows, lambda: queue_state.claim_task(self.q, 'T-1', 'A'))

    def test_below_the_budget_null_and_an_old_config_do_not_stop(self):
        rows = [{'task': 'A: T-1', 'fresh': 999}]
        for budget in ({'task_tokens': 1000}, {'task_tokens': None, 'run_tokens': None}, {}, None):
            self.assertEqual(self.run_with(budget, rows, lambda: queue_state.claim_task(self.q, 'T-1', 'A'))['status'],
                             'running')
            data = queue_state.read_queue(self.q)
            data['tasks'][0].update(status='queued', starts=0)
            queue_state.write_queue(self.q, data)

    def test_the_id_must_match_whole_so_t_1_does_not_count_t_10(self):
        rows = [{'task': 'A: T-10', 'fresh': 5000}]
        self.run_with({'task_tokens': 1000}, rows, lambda: queue_state.claim_task(self.q, 'T-1', 'A'))

    def test_missing_usage_is_not_enforced_and_says_so(self):
        notes = []
        task = self.run_with({'task_tokens': 1, 'run_tokens': 1}, [],
                             lambda: queue_state.claim_task(self.q, 'T-1', 'A', notes))
        self.assertEqual(task['status'], 'running')
        self.assertEqual(len(notes), 1)
        self.assertIn('not enforced', notes[0])
        queue_state.release_task(self.q, 'T-1', 'queued')
        actions = self.run_with({'task_tokens': 1}, [], lambda: queue_state.next_actions(queue_state.read_queue(self.q)))
        self.assertEqual(actions['tasks'][0]['action'], 'claim')
        self.assertIn('not enforced', actions['notes'][0])

    def test_budget_values_are_validated(self):
        template = json.loads((queue_state.ROOT / 'templates/parallel.json').read_text())
        self.assertEqual(queue_state.parallel_errors({'budget': {'task_tokens': 5, 'run_tokens': None}}, template), [])
        self.assertEqual(len(queue_state.parallel_errors({'budget': {'task_tokens': -1, 'runs': 1}}, template)), 2)


class DoneWhenTests(unittest.TestCase):
    """A task keeps its acceptance criteria (done_when) in the queue, so a later session finds them there."""
    def test_done_when_is_kept_shown_on_claim_and_optional(self):
        with tempfile.TemporaryDirectory() as tmp:
            q, tasks = Path(tmp) / 'queue.json', Path(tmp) / 'tasks.json'
            tasks.write_text(json.dumps([
                {'id': 'T-1', 'line': 'A', 'title': 'First', 'writes': ['a.py'], 'done_when': 'test_a passes'},
                {'id': 'T-2', 'line': 'B', 'title': 'Second', 'writes': ['b.py']},
            ]))
            self.assertEqual(queue_state.main(['init', '--file', str(q), '--tasks', str(tasks)]), 0)
            self.assertEqual([t['done_when'] for t in queue_state.read_queue(q)['tasks']], ['test_a passes', ''])
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(queue_state.main(['claim', '--file', str(q), 'T-1']), 0)
            self.assertEqual(out.getvalue(), 'claimed T-1 (running)\ndone when: test_a passes\n')
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(queue_state.main(['claim', '--file', str(q), 'T-2']), 0)
            self.assertEqual(out.getvalue(), 'claimed T-2 (running)\n')
            queue_state.release_task(q, 'T-1', 'reviewing')
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(queue_state.main(['add', '--file', str(q), '1b', '--for', 'T-1',
                                                   '--done-when', 'the review finds nothing blocking']), 0)
            self.assertEqual(queue_state.read_queue(q)['tasks'][-1]['done_when'], 'the review finds nothing blocking')



class StaleTests(unittest.TestCase):
    """A task a dead session left running or reviewing shows as stale, so it is not held forever unnoticed."""
    def test_summary_names_running_and_reviewing_tasks_unchanged_for_hours(self):
        with tempfile.TemporaryDirectory() as tmp:
            q, tasks = Path(tmp) / 'queue.json', Path(tmp) / 'tasks.json'
            tasks.write_text(json.dumps([{'id': f'T-{n}', 'line': n, 'writes': [f'{n}.py']} for n in 'ABCD']))
            queue_state.main(['init', '--file', str(q), '--tasks', str(tasks)])
            for task_id in ('T-A', 'T-B', 'T-C'):
                queue_state.claim_task(q, task_id)
            queue_state.release_task(q, 'T-B', 'reviewing')
            data = queue_state.read_queue(q)
            self.assertTrue(all(t.get('changed_at') for t in data['tasks'][:3]))
            data['tasks'][0]['changed_at'] = data['tasks'][1]['changed_at'] = '2026-01-01T00:00:00+00:00'
            q.write_text(json.dumps(data))
            summary = queue_state.format_summary(queue_state.read_queue(q))
            self.assertIn('T-A [stale] running', summary)
            self.assertIn('T-B [stale] reviewing', summary)
            self.assertNotIn('T-C [stale]', summary)          # changed just now
            self.assertNotIn('T-D [stale]', summary)          # queued, held by no session
            self.assertNotIn('[stale]', queue_state.format_summary(queue_state.read_queue(q), stale_hours=0))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                queue_state.main(['summary', '--file', str(q), '--stale-hours', '100000'])
            self.assertNotIn('[stale]', out.getvalue())

    def test_a_queue_without_changed_at_falls_back_to_its_update_time(self):
        data = {'updated': '2026-01-01T00:00:00+00:00',
                'tasks': [{'id': 'T-1', 'status': 'running', 'title': 'old', 'needs': []}]}
        self.assertIn('T-1 [stale] running', queue_state.format_summary(data))

    def test_summary_takes_stale_hours_from_the_settings(self):
        with tempfile.TemporaryDirectory() as folder, patch('run_progress.ROOT', Path(folder)):
            root = Path(folder)
            (root / 'config').mkdir()
            q = root / 'queue.json'
            changed = (datetime.now(UTC) - timedelta(hours=3)).isoformat()
            q.write_text(json.dumps({'tasks': [{'id': 'T-1', 'status': 'running', 'changed_at': changed, 'needs': []}]}))
            for value, stale in ((2, True), (5, False), (0, False), ('x', True)):  # invalid: the default, 2
                (root / 'config/parallel.json').write_text(json.dumps({'stale_hours': value}))
                with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(queue_state.main(['summary', '--file', str(q)]), 0)
                self.assertEqual('[stale]' in out.getvalue(), stale, value)
                self.assertEqual('stale_hours' in err.getvalue(), value == 'x')

    def test_tier_models_are_checked(self):
        self.assertEqual(queue_state.parallel_errors({'tier_models': {'high': 'sonnet'}}), [])
        self.assertEqual(queue_state.parallel_errors({'tier_models': {'huge': 'opus', 'low': 1}}),
                         ["unknown key 'tier_models.huge' in config/parallel.json",
                          "'tier_models.low' must be a model name"])

    def test_review_tiers_are_checked(self):
        self.assertEqual(queue_state.parallel_errors({'review_tiers': {'high': {'subagent_model': 'sonnet', 'level': 3}}}), [])
        self.assertEqual(queue_state.parallel_errors({'review_tiers': {'huge': {}, 'low': {'queue': []}}}),
                         ["unknown key 'review_tiers.huge' in config/parallel.json",
                          "'review_tiers.low.queue' must be a list of step names of config/agents.json, the review's first, "
                          'then one per further review'])

    def test_an_age_under_an_hour_shows_in_minutes(self):
        changed = (datetime.now(UTC) - timedelta(minutes=25)).isoformat()
        data = {'tasks': [{'id': 'T-1', 'status': 'running', 'changed_at': changed, 'needs': []}]}
        summary = queue_state.format_summary(data, stale_hours=0.1)
        self.assertIn('with no change for 25 min:', summary)
        self.assertNotIn('0 h', summary)
        data['tasks'][0]['changed_at'] = (datetime.now(UTC) - timedelta(hours=3)).isoformat()
        self.assertIn('with no change for 3 h:', queue_state.format_summary(data))
class GitRepoCase(unittest.TestCase):
    """A temporary repository: main with a.py and docs/x.md, and the branch work checked out at the same commit."""
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name) / 'repo'
        self.repo.mkdir()
        self.git('init', '-q', '-b', 'main')
        (self.repo / 'a.py').write_text('a\n')
        (self.repo / 'docs').mkdir()
        (self.repo / 'docs/x.md').write_text('x\n')
        self.commit('base')
        self.base = self.git('rev-parse', 'HEAD')
        self.git('switch', '-q', '-c', 'work')

    def tearDown(self):
        self._tmp.cleanup()

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message):
        self.git('add', '-A')
        self.git('commit', '-q', '-m', message)


class ClassifyTests(GitRepoCase):
    def setUp(self):
        super().setUp()
        for name in ('db/migrations/0001.py', 'db/models.py', 'config/parallel.json'):
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text('x\n')
        (self.repo / 'config/parallel.json').write_text(json.dumps(
            {'risky': {'paths': ['**/migrations/**', '**/*.sql'], 'keywords': ['schema']}}))
        self.commit('risky areas')

    def rows(self, tasks):
        path = Path(self._tmp.name) / 'tasks.json'
        path.write_text(json.dumps(tasks))
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(queue_state.main(['classify', '--tasks', str(path), '--policy-root', str(self.repo)]), 0)
        return {row['id']: row for row in json.loads(output.getvalue())}

    def test_a_task_is_risky_by_its_write_set_or_a_keyword_of_its_text(self):
        rows = self.rows([
            {'id': 'clear', 'title': 'Fix a', 'done_when': 'the schemas page loads', 'writes': ['a.py', 'docs']},
            {'id': 'path', 'title': 'Add a table', 'writes': ['db/migrations/0002.py', 'a.py']},
            {'id': 'glob', 'writes': ['db/migrations/**']},
            {'id': 'folder', 'writes': ['db/migrations']},
            {'id': 'title', 'title': 'Change the Schema', 'writes': ['a.py']},
            {'id': 'done-when', 'done_when': 'the schema loads', 'writes': ['a.py']},
            {'id': 'text', 'text': 'Rename a column.\nIt changes the schema.', 'writes': ['a.py']},
        ])
        self.assertEqual(rows['clear'], {'id': 'clear', 'risky': False, 'paths': [], 'keywords': [], 'reaches': []})
        self.assertEqual(rows['path'], {'id': 'path', 'risky': True, 'paths': ['db/migrations/0002.py'], 'keywords': [],
                                        'reaches': []})
        self.assertEqual((rows['glob']['risky'], rows['glob']['paths']), (True, ['db/migrations/**']))
        self.assertEqual((rows['folder']['risky'], rows['folder']['paths'], rows['folder']['reaches']),
                         (True, ['db/migrations'], []))
        for name in ('title', 'done-when', 'text'):
            self.assertEqual((rows[name]['risky'], rows[name]['keywords']), (True, ['schema']), name)

    def test_a_folder_or_glob_of_the_write_set_names_the_risky_files_it_reaches(self):
        # Not risky by the script: the session judges whether the task touches them.
        rows = self.rows([{'id': 'folder', 'writes': ['db']}, {'id': 'glob', 'writes': ['db/**/*.py']},
                          {'id': 'beside', 'writes': ['db/models.py']}])
        for name in ('folder', 'glob'):
            self.assertEqual((rows[name]['risky'], rows[name]['reaches']), (False, ['db/migrations/0001.py']), name)
        self.assertEqual(rows['beside']['reaches'], [])
        for number in range(2, 9):
            (self.repo / f'db/migrations/000{number}.py').write_text('x\n')
        self.commit('more migrations')
        row = self.rows([{'id': 'folder', 'writes': ['db/']}])['folder']
        self.assertEqual((len(row['reaches']), row['reaches_total']), (5, 8))

    def test_a_tasks_file_that_is_no_list_of_tasks_with_an_id_is_refused(self):
        for tasks in ({'id': 'T1'}, ['T1'], [{'title': 'no id'}], [{'id': 'T1', 'writes': 'a.py'}]):
            path = Path(self._tmp.name) / 'tasks.json'
            path.write_text(json.dumps(tasks))
            with self.subTest(tasks=tasks), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(queue_state.main(['classify', '--tasks', str(path), '--policy-root', str(self.repo)]), 1)


class BriefTests(GitRepoCase):
    def test_brief_uses_task_and_git_facts(self):
        rules = self.repo / '.agents/rules'
        rules.mkdir(parents=True)
        (rules / 'code.md').write_text('---\npaths:\n  - "*.py"\n---\nCode rule.\n')
        data = {'tasks': [{'id': 'T1', 'title': 'Fix a', 'done_when': 'passes', 'writes': ['a.py']}]}
        facts = queue_state.brief_facts(data, 'T1', self.repo)
        self.assertEqual(facts['head'], self.base)
        self.assertEqual(facts['branch'], 'work')
        self.assertEqual(facts['task']['done_when'], 'passes')
        self.assertEqual(facts['candidate_scoped_rules'], ['.agents/rules/code.md'])


class VerifyTests(GitRepoCase):
    """verify checks a worker's branch instead of trusting its report: base, commits, write set, clean tree."""
    def verify(self, *extra):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = queue_state.main(['verify', '--repo', str(self.repo), '--base', self.base, '--branch', 'work',
                                     *extra])
        return code, out.getvalue()

    def test_one_commit_inside_the_write_set_on_a_clean_tree_passes(self):
        (self.repo / 'a.py').write_text('a2\n')
        (self.repo / 'docs/y.md').write_text('y\n')
        self.commit('change')
        code, out = self.verify('--write', 'a.py', '--write', 'docs/*.md', '--one-commit', '--worktree', str(self.repo))
        self.assertEqual((code, out), (0, f'OK: work has 1 commit(s) on {self.base[:12]}, 2 file(s) in the write set\n'))
        self.assertEqual(self.verify('--write', 'docs', '--write', 'a.py')[0], 0)   # a folder holds its files

    def test_applicable_preflight_evidence_accepts_only_matching_fresh_checks(self):
        self.git('switch', '-q', 'main')
        (self.repo / 'config').mkdir()
        (self.repo / 'config/ci-checks.json').write_text(json.dumps({'checks': [
            {'name': 'code', 'paths': ['a.py'], 'command': 'true'},
            {'name': 'docs', 'paths': ['docs/**'], 'command': 'true'}]}))
        self.commit('checks')
        base = self.git('rev-parse', 'HEAD')
        self.git('switch', '-q', 'work')
        self.git('reset', '--hard', 'main')
        (self.repo / 'a.py').write_text('new content')
        self.commit('task')
        with contextlib.redirect_stdout(io.StringIO()):
            preflight.run_preflight(self.repo, ['a.py'])
        report = queue_workflow.task_verification(self.repo, base, 'HEAD', ['a.py'], self.repo, True)
        self.assertTrue(report['checks']['passed'])
        self.assertEqual(report['checks']['declared'], ['code'])
        with contextlib.redirect_stdout(io.StringIO()):
            preflight.run_preflight(self.repo, ['docs/x.md'])
        report = queue_workflow.task_verification(self.repo, base, 'HEAD', ['a.py'], self.repo, True)
        self.assertFalse(report['checks']['passed'])
        self.assertIn('does not cover', report['checks']['status'])

    def test_verify_rejects_a_clean_worktree_checked_out_at_the_wrong_head(self):
        (self.repo / 'a.py').write_text('a2\n')
        self.commit('change')
        self.git('switch', '-q', 'main')
        code, out = self.verify('--write', 'a.py', '--one-commit', '--worktree', str(self.repo))
        self.assertEqual(code, 1)
        self.assertIn('worktree HEAD does not match', out)

    def test_each_failed_check_is_named(self):
        (self.repo / 'a.py').write_text('a2\n')
        self.commit('one')
        (self.repo / 'b.py').write_text('b\n')
        self.git('mv', 'docs/x.md', 'docs/z.md')
        self.commit('two')
        (self.repo / 'stray.txt').write_text('s\n')
        code, out = self.verify('--write', 'a.py', '--write', 'docs/z.md', '--one-commit', '--worktree', str(self.repo))
        self.assertEqual(code, 1)
        self.assertIn('2 commits on the base, expected one', out)
        self.assertIn('outside the write set: b.py, docs/x.md', out)   # a rename also removes its old path
        self.assertIn('uncommitted changes in the worktree: ?? stray.txt', out)

    def test_branch_not_on_the_base_or_without_commits_fails(self):
        code, out = self.verify('--write', 'a.py')
        self.assertEqual(code, 1)
        self.assertIn('no commit on the base', out)
        self.git('switch', '-q', 'main')
        (self.repo / 'a.py').write_text('moved\n')
        self.commit('main moves on')
        self.base = self.git('rev-parse', 'HEAD')
        code, out = self.verify('--write', 'a.py')
        self.assertEqual(code, 1)
        self.assertIn(f'base {self.base[:12]} is not an ancestor of work', out)

    def test_write_set_comes_from_the_queue_task(self):
        (self.repo / 'a.py').write_text('a2\n')
        self.commit('change')
        q, tasks = Path(self._tmp.name) / 'queue.json', Path(self._tmp.name) / 'tasks.json'
        tasks.write_text(json.dumps([{'id': 'T-1', 'line': 'A', 'writes': ['docs/**']}]))
        queue_state.main(['init', '--file', str(q), '--tasks', str(tasks)])
        code, out = self.verify('--file', str(q), '--task', 'T-1')
        self.assertEqual(code, 1)
        self.assertIn('outside the write set: a.py', out)



class RedGreenTests(GitRepoCase):
    """verify runs the changed test files: they must fail on the base and pass on the head."""
    def configure(self, command=None, **settings):
        command = f'{shlex.quote(sys.executable)} -B {{tests}}' if command is None else command or None
        (self.repo / 'config').mkdir(exist_ok=True)
        (self.repo / 'config/parallel.json').write_text(json.dumps({'red_green': {'command': command, **settings}}))
        self.commit('config')
        self.base = self.git('rev-parse', 'HEAD')

    def change(self, test, name='test_a.py'):
        (self.repo / 'a.py').write_text('a2\n')
        (self.repo / name).write_text(test)
        self.commit('change')

    def verify(self, *extra):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = queue_state.main(['verify', '--repo', str(self.repo), '--base', self.base, '--branch', 'work',
                                     '--write', '**', *extra])
        return code, out.getvalue()

    def report(self, *extra):
        code, out = self.verify('--json', *extra)
        return code, json.loads(out)

    def assert_no_worktree_left(self):
        self.assertEqual(self.git('worktree', 'list', '--porcelain').count('worktree '), 1)
        self.assertEqual(self.git('status', '--porcelain'), '')

    NEEDS_CHANGE = "assert open('a.py').read() == 'a2\\n'\n"

    def test_red_green(self):
        self.configure()
        self.change(self.NEEDS_CHANGE, 'test_a b.py')   # the path is quoted
        code, result = self.report()
        self.assertEqual((code, result['ok']), (0, True))
        self.assertEqual(result['red_green'],
                         {'status': 'red_green', 'tests': ['test_a b.py'], 'base_exit': 1, 'head_exit': 0})
        code, out = self.verify()
        self.assertEqual(code, 0)
        self.assertIn('OK: work has 1 commit(s)', out)
        self.assertIn('red-green red_green: failed on the base (exit 1), passed on the head', out)
        self.assert_no_worktree_left()

    def test_not_green_is_a_problem(self):
        self.configure()
        self.change('raise SystemExit(3)\n')
        code, result = self.report()
        self.assertEqual((code, result['ok'], result['red_green']['status']), (1, False, 'not_green'))
        self.assertEqual(result['red_green']['head_exit'], 3)
        self.assertIn('red-green not_green', result['problems'][0])
        code, out = self.verify()
        self.assertEqual(code, 1)
        self.assertNotIn('OK:', out)
        self.assert_no_worktree_left()

    def test_not_red_is_a_problem_only_with_require_red(self):
        self.configure()
        self.change('assert True\n')   # passes on the base only because the branch's test file is checked out there
        code, result = self.report()
        self.assertEqual((code, result['problems']), (0, []))
        self.assertEqual(result['red_green'],
                         {'status': 'not_red', 'tests': ['test_a.py'], 'base_exit': 0, 'head_exit': 0})
        self.assertIn('red-green not_red', self.verify()[1])
        config = self.repo / 'config/parallel.json'
        data = json.loads(config.read_text())
        data['red_green']['require_red'] = True
        config.write_text(json.dumps(data))
        code, result = self.report()
        self.assertEqual((code, result['ok']), (1, False))
        self.assertIn('red-green not_red', result['problems'][0])

    def test_no_tests_and_a_deleted_test_file_is_ignored(self):
        (self.repo / 'test_old.py').write_text('assert True\n')
        self.configure(command='exit 1 # {tests}')
        (self.repo / 'test_old.py').unlink()
        self.commit('delete')
        code, result = self.report()
        self.assertEqual(code, 0)
        self.assertEqual(result['red_green'],
                         {'status': 'no_tests', 'tests': [], 'base_exit': None, 'head_exit': None})
        self.change(self.NEEDS_CHANGE)
        self.assertEqual(self.report()[1]['red_green']['tests'], ['test_a.py'])

    def test_a_timeout_is_unknown_and_leaves_no_worktree(self):
        self.configure(command='sleep 30 # {tests}', timeout_seconds=0.2)
        self.change(self.NEEDS_CHANGE)
        code, result = self.report()
        self.assertEqual((code, result['ok'], result['red_green']['status']), (0, True, 'unknown'))
        self.assertIsNone(result['red_green']['head_exit'])
        self.assertIn('not a pass', self.verify()[1])
        self.assert_no_worktree_left()

    def test_a_command_that_cannot_run_is_unknown(self):
        self.change(self.NEEDS_CHANGE)
        for command in ('no-such-runner-288 {tests}', 'exit 75 # {tests}'):
            self.configure(command=command)
            (self.repo / 'test_a.py').write_text(f'{self.NEEDS_CHANGE}# {command}\n')
            self.commit('change')
            self.assertEqual(self.report()[1]['red_green']['status'], 'unknown', command)
        with patch.object(queue_state.preflight, 'run_shell', side_effect=OSError('no shell')):
            code, out = self.verify()
        self.assertEqual(code, 0)
        self.assertIn('red-green unknown: not checked, not a pass: no shell', out)
        self.assert_no_worktree_left()

    def test_a_command_that_removes_its_git_file_still_leaves_no_worktree(self):
        self.configure(command='rm .git # {tests}')
        self.change(self.NEEDS_CHANGE)
        self.verify()
        self.assert_no_worktree_left()

    def test_command_null_runs_nothing(self):
        self.configure(command='')
        self.change(self.NEEDS_CHANGE)
        with patch.object(queue_state.preflight, 'run_shell', side_effect=AssertionError('ran')):
            self.assertEqual(self.verify(), (0, f'OK: work has 1 commit(s) on {self.base[:12]}, 2 file(s) in the write '
                                                'set\n'))
            self.assertNotIn('red_green', self.report()[1])

    def test_record_carries_the_result(self):
        self.configure()
        self.change(self.NEEDS_CHANGE)
        queue, tasks = Path(self._tmp.name) / 'queue.json', Path(self._tmp.name) / 'tasks.json'
        tasks.write_text(json.dumps([{'id': 'T-1', 'line': 'A', 'writes': ['**']}]))
        with contextlib.redirect_stdout(io.StringIO()):
            queue_state.main(['init', '--file', str(queue), '--tasks', str(tasks)])
            queue_state.claim_task(queue, 'T-1', 'A')
            code = queue_state.main(['verify', '--repo', str(self.repo), '--base', self.base, '--branch', 'work',
                                     '--file', str(queue), '--task', 'T-1', '--one-commit', '--worktree',
                                     str(self.repo), '--record'])
        self.assertEqual(code, 0)
        recorded = json.loads(queue.read_text())['tasks'][0]['verifications'][0]
        self.assertEqual(recorded['red_green']['status'], 'red_green')
        # A second verify of the same head refreshes the result; one with the check off keeps the recorded one.
        again = ['verify', '--repo', str(self.repo), '--base', self.base, '--branch', 'work', '--file', str(queue),
                 '--task', 'T-1', '--one-commit', '--worktree', str(self.repo), '--record']
        later = {'status': 'not_red', 'tests': ['test_a.py'], 'base_exit': 0, 'head_exit': 0}
        for result in ((later, 'red-green not_red', False), None):
            with patch.object(queue_state, 'red_green', return_value=result), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(queue_state.main(again), 0)
            recorded = json.loads(queue.read_text())['tasks'][0]['verifications']
            self.assertEqual([entry['red_green'] for entry in recorded], [later])

    def test_output_that_is_not_utf8_keeps_the_exit_code(self):
        self.configure()
        self.change("import sys\nsys.stdout.buffer.write(b'\\xff')\nsys.exit(3)\n")
        code, result = self.report()
        self.assertEqual((code, result['red_green']['status'], result['red_green']['head_exit']), (1, 'not_green', 3))

    def test_an_unreadable_config_names_its_file(self):
        self.configure()
        self.change(self.NEEDS_CHANGE)
        (self.repo / 'config/parallel.json').write_text('{bad')
        with self.assertRaisesRegex(ValueError, r'^config/parallel\.json: '):
            queue_state.red_green(self.repo, self.base, 'work')

    def test_a_command_without_the_tests_placeholder_is_refused(self):
        self.configure(command='exit 0')   # would report a result for test files it never got
        self.change(self.NEEDS_CHANGE)
        with patch.object(queue_state.preflight, 'run_shell', side_effect=AssertionError('ran')), \
                self.assertRaisesRegex(ValueError, r"'red_green\.command' must contain \{tests\}"):
            queue_state.red_green(self.repo, self.base, 'work')
        self.assert_no_worktree_left()

    def test_validate_config_rejects_a_wrong_shape(self):
        self.assertEqual(queue_state.parallel_errors({'red_green': {'command': 'pytest {tests}'}}), [])
        self.assertEqual(queue_state.parallel_errors({'red_green': {'command': None}}), [])
        self.assertEqual(len(queue_state.parallel_errors({'red_green': {'command': 'pytest test_a.py'}})), 1)
        for value in ('pytest', {'cmd': 'x'}, {'command': 1}, {'command': ' '}, {'tests': '**/*.py'},
                      {'tests': ['']}, {'timeout_seconds': 0}, {'timeout_seconds': True}, {'require_red': 'yes'}):
            self.assertTrue(queue_state.parallel_errors({'red_green': value}), value)


class WaveCheckTests(GitRepoCase):
    """wave-check: after a wave's merges every group branch is in HEAD, the tree is committed and the checks pass."""
    def wave_check(self, *extra):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = queue_state.main(['wave-check', '--repo', str(self.repo), *extra])
        return code, out.getvalue()

    def test_merged_branches_a_clean_tree_and_passing_checks_pass(self):
        (self.repo / 'a.py').write_text('a2\n')
        self.commit('group work')
        self.git('switch', '-q', 'main')
        self.git('merge', '-q', '--no-ff', '-m', 'merge work', 'work')
        code, out = self.wave_check('--branch', 'work', '--check', 'test -f a.py')
        self.assertEqual(code, 0, out)
        self.assertIn('PASS test -f a.py', out)
        self.assertTrue(out.rstrip().endswith('OK: 1 branch(es) in HEAD, 1 check(s) passed'))

    def test_each_problem_is_named_and_checks_from_ci_checks_json_run(self):
        (self.repo / 'b.py').write_text('b\n')
        self.commit('not merged')
        self.git('switch', '-q', 'main')
        (self.repo / 'config').mkdir()
        (self.repo / 'config/ci-checks.json').write_text(json.dumps({'checks': [
            {'name': 'declared', 'command': 'echo declared-ran; exit 3'}]}))
        self.commit('declare checks')
        (self.repo / 'a.py').write_text('uncommitted\n')
        code, out = self.wave_check('--branch', 'work', '--check', 'true')
        self.assertEqual(code, 1)
        self.assertIn('work is not merged into HEAD', out)
        self.assertIn('uncommitted changes of tracked files:  M a.py', out)
        self.assertIn('FAIL declared', out)
        self.assertIn('declared-ran', out)
        self.assertIn('PASS true', out)

    def test_no_checks_at_all_is_a_problem(self):
        code, out = self.wave_check('--branch', 'main')
        self.assertEqual(code, 1)
        self.assertIn('no checks: declare them in config/ci-checks.json or give --check', out)


class MergeCheckTests(GitRepoCase):
    """merge-check: dry-run git merge-tree against the target ref and pairwise between branches without touching the tree."""
    def merge_check(self, *extra):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = queue_state.main(['merge-check', '--repo', str(self.repo), *extra])
        return code, out.getvalue()

    def test_independent_branches_merge_cleanly_without_touching_tree(self):
        (self.repo / 'b1.py').write_text('one\n')
        self.commit('branch one')
        self.git('switch', '-q', '-c', 'work2', 'main')
        (self.repo / 'b2.py').write_text('two\n')
        self.commit('branch two')
        self.git('switch', '-q', 'main')
        head_before = self.git('rev-parse', 'HEAD')
        code, out = self.merge_check('--into', 'main', '--branch', 'work', '--branch', 'work2')
        self.assertEqual(code, 0, out)
        self.assertIn('OK: 2 branch(es) merge cleanly into main and with each other', out)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head_before)
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_pairwise_and_target_conflicts_are_reported_without_touching_tree(self):
        (self.repo / 'a.py').write_text('from work\n')
        self.commit('work edits a.py')
        self.git('switch', '-q', '-c', 'work2', 'main')
        (self.repo / 'a.py').write_text('from work2\n')
        self.commit('work2 edits a.py')
        self.git('switch', '-q', 'main')
        # Against main alone both would fast-forward, yet work vs work2 conflicts.
        code, out = self.merge_check('--into', 'main', '--branch', 'work', '--branch', 'work2')
        self.assertEqual(code, 1)
        self.assertIn('merge conflict: work vs work2: a.py', out)
        self.assertEqual(self.git('status', '--porcelain'), '')
        # Structural modify/delete conflict against main is caught too.
        self.git('rm', '-q', 'a.py')
        self.commit('main deletes a.py')
        code, out = self.merge_check('--into', 'main', '--branch', 'work')
        self.assertEqual(code, 1)
        self.assertIn('merge conflict: work into main: a.py', out)
        self.assertEqual(self.git('status', '--porcelain'), '')
        # NUL-delimited parsing keeps a filename containing U+2028 as one path, not two.
        weird = 'line\u2028sep.txt'
        self.git('switch', '-q', '-c', 'u1', 'main')
        (self.repo / weird).write_text('one\n')
        self.commit('u1 adds weird')
        self.git('switch', '-q', '-c', 'u2', 'main')
        (self.repo / weird).write_text('two\n')
        self.commit('u2 adds weird')
        self.git('switch', '-q', 'main')
        code, out = self.merge_check('--into', 'main', '--branch', 'u1', '--branch', 'u2')
        self.assertEqual(code, 1)
        self.assertEqual(out.strip(), f'merge conflict: u1 vs u2: {weird}')

if __name__ == '__main__':
    unittest.main()
