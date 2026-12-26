"""End-to-end deterministic task and line evidence checks with a real repository."""
import contextlib
import io
import json
from pathlib import Path

import queue_state as qs
import queue_workflow as qw
import review_coverage as rc
from test_queue_state import GitRepoCase


class QueueWorkflowTests(GitRepoCase):
    def setUp(self):
        super().setUp()
        self.git('switch', '-q', 'main')
        (self.repo / 'config').mkdir()
        (self.repo / 'config/parallel.json').write_text(json.dumps({'push': 'pr', 'checks': ['echo checked'],
            'prechecks': [{'paths': ['a.py'], 'command': 'echo precheck'}]}))
        (self.repo / 'config/ci-checks.json').write_text(json.dumps({'review_before_merge': 'all'}))
        self.commit('project policy')
        self.base = self.git('rev-parse', 'HEAD')
        self.git('update-ref', 'refs/remotes/origin/main', self.base)
        self.git('switch', '-q', 'work')
        self.git('reset', '--hard', 'main')
        self.queue = Path(self._tmp.name) / 'queue.json'
        self.evidence = Path(self._tmp.name) / 'review.json'
        qs.init_queue(self.queue, [{'id': 'T1', 'line': 'L', 'tier': 'normal', 'writes': ['a.py']}],
                      policy=qw.publication_policy(self.repo, 'main'))
        qs.claim_task(self.queue, 'T1')
        (self.repo / 'a.py').write_text('changed')
        self.commit('task')
        self.head = self.git('rev-parse', 'HEAD')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            code = qs.main(['verify', '--repo', str(self.repo), '--base', self.base, '--branch', self.head,
                            '--file', str(self.queue), '--task', 'T1', '--one-commit', '--worktree', str(self.repo), '--record'])
        self.assertEqual(code, 0, output.getvalue())
        result = json.loads(output.getvalue())
        self.assertTrue(result['ok'])
        self.assertEqual(result['head'], self.head)
        self.assertEqual(result['files'], ['a.py'])
        self.assertEqual(result['prechecks'][0]['index'], 0)
        qs.record_review(self.queue, 'T1', reviewers=['codex'])

    def test_the_policy_counts_the_reviews_of_each_tier_and_publication_asks_for_them(self):
        self.assertEqual(qs.read_queue(self.queue)['policy']['review_counts'], {'low': 1, 'normal': 1, 'high': 2})
        qw.update_check_evidence(self.queue, 'T1', self.head, 'worker log')
        qw.update_check_evidence(self.queue, 'T1', self.head, 'precheck log', 0, 'GO')
        rc.record(self.repo, self.evidence, rc.scope(self.repo, 'main', 'work'), 'review', 'review.md', 'codex', True)
        self.assertTrue(self.gate()['eligible'], self.gate())
        # The project asks for two reviews of a normal task: the one recorded is not enough.
        config = json.loads((self.repo / 'config/parallel.json').read_text())
        config['review_tiers'] = {'normal': {'queue': ['queue.task-review', 'parallel.review-2']}, 'high': {'queue': ['a', 'b', 'c']}}
        (self.repo / 'config/parallel.json').write_text(json.dumps(config))
        policy = qw.publication_policy(self.repo, 'main')
        self.assertEqual(policy['review_counts'], {'low': 1, 'normal': 2, 'high': 3})
        data = qs.read_queue(self.queue)
        data['policy'] = policy
        qs.write_queue(self.queue, data)
        self.assertIn('T1: required task review evidence is incomplete', self.gate()['reasons'])
        (self.repo / 'config/parallel.json').write_text(json.dumps({'review_tiers': {'normal': {'queue': []}}}))
        with self.assertRaisesRegex(ValueError, "'review_tiers.normal.queue' must be a list of step names"):
            qw.publication_policy(self.repo, 'main')

    def test_publication_accepts_fewer_reviewers_when_ap_reviewer_is_one_of_them_with_a_reason(self):
        qw.update_check_evidence(self.queue, 'T1', self.head, 'worker log')
        qw.update_check_evidence(self.queue, 'T1', self.head, 'precheck log', 0, 'GO')
        rc.record(self.repo, self.evidence, rc.scope(self.repo, 'main', 'work'), 'review', 'review.md', 'codex', True)
        for need, reviewers in ((2, ['ap-reviewer']), (3, ['codex', 'ap-reviewer'])):
            with self.subTest(need=need, reviewers=reviewers):
                data = qs.read_queue(self.queue)
                data['policy']['review_counts'] = {'low': 1, 'normal': need, 'high': need}
                data['tasks'][0]['status'] = qs.REVIEWING
                qs.write_queue(self.queue, data)
                qs.record_review(self.queue, 'T1', reviewers=reviewers, single_fallback=True, note='opencode gave no answer')
                self.assertTrue(self.gate()['eligible'], self.gate())
                # The exception is the recorded flag, ap-reviewer among the reviewers and the reason, all three.
                for change in ({'note': ''}, {'reviewers': ['codex']}, {'single_fallback': False}):
                    data = qs.read_queue(self.queue)
                    data['tasks'][0]['reviews'][-1].update(change)
                    reasons = qw.publication(data, self.repo, 'L', 'work', 'main', self.repo,
                                             rc.read_evidence(self.evidence))['reasons']
                    self.assertIn('T1: required task review evidence is incomplete', reasons, change)

    def gate(self):
        return qw.publication(qs.read_queue(self.queue), self.repo, 'L', 'work', 'main', self.repo,
                              rc.read_evidence(self.evidence))

    def test_publication_requires_task_checks_prechecks_review_and_no_questions(self):
        reasons = self.gate()['reasons']
        self.assertTrue(any('worker check evidence' in reason for reason in reasons))
        self.assertTrue(any('precheck 0' in reason for reason in reasons))
        self.assertIn('review coverage incomplete', reasons)
        qw.update_check_evidence(self.queue, 'T1', self.head, 'worker log')
        qw.update_check_evidence(self.queue, 'T1', self.head, 'precheck log', 0, 'GO')
        rc.record(self.repo, self.evidence, rc.scope(self.repo, 'main', 'work'), 'review', 'review.md', 'codex', True)
        self.assertTrue(self.gate()['eligible'], self.gate())
        qw.record_question(self.queue, 'T1', 'Open requirement?')
        self.assertFalse(self.gate()['eligible'])
        report = qw.queue_report(qs.read_queue(self.queue))
        self.assertEqual(report['questions'][0]['task'], 'T1')
        self.assertEqual(report['line_states']['L']['status'], 'waiting')
        qw.record_question(self.queue, 'T1', 'Open requirement?', 'User answered')
        self.assertTrue(self.gate()['eligible'])
        (self.repo / 'a.py').write_text('later commit')
        self.commit('unverified')
        self.assertFalse(self.gate()['eligible'])

    def test_rewritten_task_reopens_review_and_discards_stale_verification(self):
        old = self.head
        qw.update_check_evidence(self.queue, 'T1', old, 'old worker log')
        qw.update_check_evidence(self.queue, 'T1', old, 'old precheck', 0, 'GO')
        rc.record(self.repo, self.evidence, rc.scope(self.repo, 'main', 'work'), 'review', 'old.md', 'codex', True)
        self.git('commit', '--amend', '-q', '-m', 'rewritten task')
        new = self.git('rev-parse', 'HEAD')
        self.assertNotEqual(old, new)
        self.assertFalse(self.gate()['eligible'])
        with contextlib.redirect_stdout(io.StringIO()) as output:
            code = qs.main(['verify', '--repo', str(self.repo), '--base', self.base, '--branch', new,
                            '--file', str(self.queue), '--task', 'T1', '--one-commit', '--worktree', str(self.repo),
                            '--record', '--replace', old])
        self.assertEqual(code, 0, output.getvalue())
        task = qs.read_queue(self.queue)['tasks'][0]
        self.assertEqual(task['status'], 'reviewing')
        self.assertEqual(task['verifications'][0]['superseded_by'], new)
        self.assertFalse(self.gate()['eligible'])
        qw.update_check_evidence(self.queue, 'T1', new, 'new checks')
        qw.update_check_evidence(self.queue, 'T1', new, 'new precheck', 0, 'GO')
        qs.record_review(self.queue, 'T1', reviewers=['codex'])
        rc.record(self.repo, self.evidence, rc.scope(self.repo, 'main', 'work'), 'review', 'new.md', 'codex', True)
        self.assertTrue(self.gate()['eligible'], self.gate())

    def test_rewritten_task_cannot_reuse_old_review_after_returning_to_done(self):
        old = self.head
        data = qs.read_queue(self.queue)
        qs.set_status(data['tasks'][0], 'reviewing')
        qs.write_queue(self.queue, data)
        qs.record_review(self.queue, 'T1', blocking=1, reviewers=['codex'])
        qs.claim_task(self.queue, 'T1')
        self.git('commit', '--amend', '-q', '-m', 'rewritten task')
        new = self.git('rev-parse', 'HEAD')
        with contextlib.redirect_stdout(io.StringIO()):
            code = qs.main(['verify', '--repo', str(self.repo), '--base', self.base, '--branch', new,
                            '--file', str(self.queue), '--task', 'T1', '--one-commit', '--worktree', str(self.repo),
                            '--record', '--replace', old])
        self.assertEqual(code, 0)
        task = qs.read_queue(self.queue)['tasks'][0]
        self.assertEqual(task['reviews'][0]['superseded_by'], new)
        qw.update_check_evidence(self.queue, 'T1', new, 'new checks')
        qw.update_check_evidence(self.queue, 'T1', new, 'new precheck', 0, 'GO')
        qs.release_task(self.queue, 'T1', 'needs_decision')
        qs.release_task(self.queue, 'T1', 'running')
        qs.release_task(self.queue, 'T1', 'done')
        rc.record(self.repo, self.evidence, rc.scope(self.repo, 'main', 'work'), 'review', 'new.md', 'codex', True)
        self.assertEqual(self.gate()['reasons'], ['T1: required task review evidence is incomplete'])

    def test_pure_base_merge_requires_coverage_but_no_extra_task_verification(self):
        qw.update_check_evidence(self.queue, 'T1', self.head, 'worker log')
        qw.update_check_evidence(self.queue, 'T1', self.head, 'precheck log', 0, 'GO')
        rc.record(self.repo, self.evidence, rc.scope(self.repo, 'main', 'work'), 'review', 'task.md', 'codex', True)
        self.git('switch', '-q', 'main')
        (self.repo / 'new-base.py').write_text('upstream')
        self.commit('base change')
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        self.git('switch', '-q', 'work')
        self.git('merge', '--no-edit', 'main')
        self.assertEqual(self.gate()['reasons'], ['review coverage incomplete'])
        rc.record(self.repo, self.evidence, rc.scope(self.repo, 'main', 'work'), 'review', 'merge.md', 'codex', True, start=self.head)
        self.assertTrue(self.gate()['eligible'], self.gate())

    def test_actual_risky_paths_hold_even_a_clear_line(self):
        data = qs.read_queue(self.queue)
        data['policy']['risky'] = {'paths': ['a.py'], 'keywords': []}
        qs.write_queue(self.queue, data)
        self.assertTrue(any('approved risky policy' in reason for reason in self.gate()['reasons']))

    def test_policy_snapshot_prevents_publication_on_a_different_base_or_hold(self):
        data = qs.read_queue(self.queue)
        data['policy']['push'] = 'hold'
        qs.write_queue(self.queue, data)
        self.assertIn('push policy holds publication', self.gate()['reasons'])
        data['policy']['push'] = 'pr'
        data['policy']['pr_base'] = 'other'
        qs.write_queue(self.queue, data)
        self.assertIn('target base differs from the approved run base', self.gate()['reasons'])
