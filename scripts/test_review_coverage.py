"""Deterministic review coverage with actual Git ancestry and mixed commit ranges."""
import json
from pathlib import Path

import review_coverage as rc
from test_queue_state import GitRepoCase


class CoverageTests(GitRepoCase):
    def setUp(self):
        super().setUp()
        self.git('switch', '-q', 'main')
        (self.repo / 'config').mkdir()
        (self.repo / 'config/ci-checks.json').write_text(json.dumps({'review_before_merge': 'all'}))
        (self.repo / 'config/parallel.json').write_text(json.dumps({'risky': {'paths': ['**/*.sql'], 'keywords': ['secret']}}))
        self.commit('policy')
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        self.git('switch', '-q', 'work')
        self.git('reset', '--hard', 'main')
        self.file = Path(self._tmp.name) / 'evidence.json'

    def change(self, value):
        (self.repo / 'a.py').write_text(value)
        self.commit(value)
        return self.git('rev-parse', 'HEAD')

    def scope(self):
        return rc.scope(self.repo, 'main', 'HEAD')

    def report(self):
        return rc.coverage(self.repo, self.scope(), rc.read_evidence(self.file))

    def test_mixed_coverage_and_fixup_exemption_and_retarget(self):
        first = self.change('first')
        second = self.change('second')
        rc.record(self.repo, self.file, self.scope(), 'review', 'first.md', 'codex', True, selected=[first])
        self.assertEqual(self.report()['uncovered'], [second])
        rc.record(self.repo, self.file, self.scope(), 'review', 'second.md', 'codex', True, selected=[second])
        self.assertTrue(self.report()['ready'])
        third = self.change('small fixup')
        rc.record(self.repo, self.file, self.scope(), 'fixup-exemption', 'tests passed', 'coordinator', True, start=second)
        self.assertEqual(self.report()['covered'], [first, second, third])
        self.assertTrue(self.report()['ready'])
        self.git('update-ref', 'refs/remotes/origin/other', 'main')
        other = rc.scope(self.repo, 'other', 'HEAD')
        self.assertFalse(rc.coverage(self.repo, other, rc.read_evidence(self.file))['ready'])

    def test_level_zero_cannot_satisfy_required_review(self):
        head = self.change('ordinary')
        current = self.scope()
        with self.assertRaisesRegex(ValueError, 'required review'):
            rc.record(self.repo, self.file, current, 'level-zero', 'decision', 'coordinator', True, level=0)
        legacy = {**current, 'kind': 'level-zero', 'accepted': True, 'reviewers': ['coordinator'],
                  'reference': 'decision', 'level': 0}
        result = rc.coverage(self.repo, current, [legacy])
        self.assertFalse(result['ready'])
        self.assertEqual(result['uncovered'], [head])
        self.assertEqual(result['rejected_records'], [0])
        for level in (0, '0'):
            disguised = {**legacy, 'kind': 'review', 'level': level}
            self.assertFalse(rc.coverage(self.repo, current, [disguised])['ready'])

    def test_level_zero_cannot_anchor_a_fixup_exemption(self):
        first = self.change('ordinary')
        current = self.scope()
        self.file.write_text(json.dumps([{**current, 'kind': 'review', 'accepted': True,
                                          'reviewers': ['coordinator'], 'reference': 'decision', 'level': '0'}]))
        self.change('fixup')
        with self.assertRaisesRegex(ValueError, 'already covered'):
            rc.record(self.repo, self.file, self.scope(), 'fixup-exemption', 'test', 'coordinator', True, start=first)

    def test_multistep_review_requires_distinct_reviewers(self):
        self.change('first')
        with self.assertRaisesRegex(ValueError, 'distinct reviewers'):
            rc.record(self.repo, self.file, self.scope(), 'review', 'report.md', 'codex', True, level=3)
        rc.record(self.repo, self.file, self.scope(), 'review', 'two reports', ['codex', 'opencode'], True, level=3)
        self.assertTrue(self.report()['ready'])

    def test_a_weak_fallback_review_counts(self):
        self.change('first')
        row = rc.record(self.repo, self.file, self.scope(), 'review', 'weak.md', 'opencode, weak fallback', True)
        self.assertEqual(row['reviewers'], ['opencode, weak fallback'])
        self.assertTrue(self.report()['ready'])

    def test_rewritten_branch_and_unaccepted_records_do_not_cover(self):
        first = self.change('first')
        rc.record(self.repo, self.file, self.scope(), 'review', 'pending.md', 'codex', False)
        self.assertFalse(self.report()['ready'])
        rc.record(self.repo, self.file, self.scope(), 'review', 'accepted.md', 'codex', True)
        self.assertTrue(self.report()['ready'])
        self.git('reset', '--hard', 'main')
        new = self.change('replacement')
        self.assertNotEqual(first, new)
        self.assertEqual(self.report()['uncovered'], [new])

    def test_a_base_merge_keeps_earlier_coverage_but_new_commits_are_uncovered(self):
        first = self.change('first')
        rc.record(self.repo, self.file, self.scope(), 'review', 'first.md', 'codex', True)
        self.git('switch', '-q', 'main')
        (self.repo / 'b.py').write_text('upstream')
        self.commit('upstream')
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        self.git('switch', '-q', 'work')
        self.git('merge', '--no-edit', 'main')
        merged = self.git('rev-parse', 'HEAD')
        report = self.report()
        self.assertEqual(report['covered'], [first])
        self.assertEqual(report['uncovered'], [merged])

    def test_risk_floor_uses_the_project_patterns_and_real_files(self):
        self.change('ordinary')
        self.assertEqual(rc.suggest(self.repo, self.scope())['suggested_level'], 2)
        self.assertEqual(rc.suggest(self.repo, self.scope(), 'secret rotation')['suggested_level'], 3)
        (self.repo / 'schema.sql').write_text('select 1')
        self.commit('SQL')
        suggestion = rc.suggest(self.repo, self.scope())
        self.assertEqual(suggestion['suggested_level'], 3)
        self.assertEqual(suggestion['risky_paths'], ['schema.sql'])
