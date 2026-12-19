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
