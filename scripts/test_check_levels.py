"""config/check-levels.json: the levels 0-5, the project's file over the template, and what is refused."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import bootstrap
import check_levels as cl


class CheckLevelsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'config').mkdir()

    def load(self, **values):
        (self.root / cl.CONFIG).write_text(json.dumps(values))
        return cl.load_levels(self.root)

    def test_the_pack_s_own_file_is_the_template_and_projects_get_it(self):
        self.assertEqual(json.loads((cl.ROOT / cl.CONFIG).read_text()), json.loads(cl.TEMPLATE.read_text()))
        self.assertIn(cl.CONFIG, bootstrap.PACK_FILES)
        self.assertIn(cl.CONFIG, bootstrap.PROJECT_OWNED)

    def test_the_default_levels_are_the_agreed_ones(self):
        found = cl.load_levels(self.root)  # a project without the file
        levels = found['levels']
        self.assertEqual([levels[n]['check'] for n in cl.LEVELS],
                         ['none', 'review', 'review', 'review', 'review', 'cross-check'])
        self.assertEqual([len(levels[n]['steps']) for n in '123'], [1, 1, 2])
        self.assertEqual(levels['4']['steps'], ['parallel.review-deep', 'parallel.review-2'])
        self.assertEqual([levels[n]['verifier'] for n in cl.LEVELS], [None] * 4 + ['ap-verifier', None])
        self.assertEqual(levels['5']['rounds'], 2)
        self.assertEqual([n for n in cl.LEVELS if levels[n]['needs_reason']], ['4'])
        self.assertEqual([n for n in cl.LEVELS if levels[n]['guard_mutation']], ['3', '4', '5'])
        self.assertEqual([n for n in cl.LEVELS if 'user' in (levels[n]['decides'], levels[n]['merge'])], ['5'])
        self.assertEqual((found['wait_minutes'], found['fixup']['max_rounds']), (30, 2))
        self.assertIs(found['fixup']['same_reviewer'], False)

    def test_a_project_changes_single_keys(self):
        found = self.load(wait_minutes=5, levels={'2': {'subagent_model': 'haiku'}}, fixup={'max_rounds': 1})
        self.assertEqual((found['wait_minutes'], found['fixup']['max_rounds']), (5, 1))
        self.assertEqual(found['fixup']['step'], 'parallel.review-fixup')
        self.assertEqual((found['levels']['2']['subagent_model'], found['levels']['2']['steps']),
                         ('haiku', ['queue.task-review']))

    def test_a_file_without_guard_mutation_takes_the_templates(self):
        levels = self.load(levels={'3': {'for': 'own'}, '1': {'guard_mutation': True}})['levels']
        self.assertEqual((levels['3']['guard_mutation'], levels['2']['guard_mutation'], levels['1']['guard_mutation']),
                         (True, False, True))

    def test_another_check_takes_no_steps_or_rounds_from_the_template(self):
        with self.assertRaisesRegex(ValueError, r'levels\.5: a review needs steps'):
            self.load(levels={'5': {'check': 'review'}})
        level = self.load(levels={'4': {'check': 'cross-check', 'steps': ['cross-check.second']}})['levels']['4']
        self.assertEqual((level['steps'], level['needs_reason'], level['verifier']), (['cross-check.second'], False, None))

    def test_invalid_settings_are_refused(self):
        for values, message in (
                ({'wait_minutes': -1}, 'wait_minutes'), ({'wait_minutes': True}, 'wait_minutes'),
                ({'wait': 3}, 'unknown key wait'), ({'levels': {'6': {}}}, 'unknown key 6 in levels'),
                ({'levels': []}, 'levels must be a JSON object'), ({'levels': {'1': {'model': 'x'}}}, 'unknown key model'),
                ({'levels': {'1': {'check': 'all'}}}, 'check must be one of'),
                ({'levels': {'1': {'steps': 'parallel.review'}}}, 'steps must be a list'),
                ({'levels': {'5': {'steps': ['a', 'b']}}}, 'exactly one step'),
                ({'levels': {'4': {'rounds': '0'}}}, 'rounds must be'),
                ({'levels': {'4': {'needs_reason': 1}}}, 'needs_reason must be'),
                ({'levels': {'3': {'guard_mutation': 'yes'}}}, 'guard_mutation must be'),
                ({'levels': {'4': {'verifier': ''}}}, r'levels\.4: verifier must be'), ({'levels': {'4': {'verifier': 1}}}, 'verifier must'),
                ({'levels': {'5': {'verifier': 'ap-verifier'}}}, r'levels\.5: verifier must be'),
                ({'levels': {'5': {'decides': 'nobody'}}}, 'decides must be'),
                ({'levels': {'5': {'merge': 'never'}}}, 'merge must be'),
                ({'levels': {'1': {'for': ''}}}, 'for must say'),
                ({'levels': {'1': {'subagent_model': ''}}}, r'levels\.1: subagent_model'),
                ({'levels': {'2': {'effort': 'extreme'}}}, r'levels\.2: effort must be one of low, medium, high, xhigh'),
                ({'levels': {'2': {'effort': 'max'}}}, r'levels\.2: effort'), ({'levels': {'2': {'effort': ['low']}}}, 'effort must'),
                ({'fixup': {'effort': 'extreme'}}, r'fixup\.effort must be one of'),
                ({'fixup': {'step': None}}, r'fixup\.step'), ({'fixup': {'rounds': 1}}, 'unknown key rounds in fixup'),
                ({'fixup': {'subagent_model': 1}}, r'fixup\.subagent_model'),
                ({'fixup': {'max_rounds': 1.5}}, r'fixup\.max_rounds'),
                ({'fixup': {'same_reviewer': 'yes'}}, r'fixup\.same_reviewer')):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, message):
                self.load(**values)
        (self.root / cl.CONFIG).write_text('{')
        with self.assertRaisesRegex(ValueError, cl.CONFIG):
            cl.load_levels(self.root)

    def test_no_default_level_sets_an_effort_and_a_project_may(self):
        found = cl.load_levels(self.root)
        self.assertEqual([level['effort'] for level in (*found['levels'].values(), found['fixup'])], [None] * 7)
        found = self.load(levels={'3': {'effort': 'xhigh'}}, fixup={'effort': 'low'})
        self.assertEqual((found['levels']['3']['effort'], found['levels']['2']['effort'], found['fixup']['effort']),
                         ('xhigh', None, 'low'))

    def tiers(self, **values):
        (self.root / cl.PARALLEL_CONFIG).write_text(json.dumps({'review_tiers': values}))
        return cl.load_tiers(self.root)

    def test_the_default_review_tiers_are_the_ones_the_parallel_texts_named(self):
        self.assertEqual(json.loads((cl.ROOT / cl.PARALLEL_CONFIG).read_text())['review_tiers'],
                         json.loads(cl.PARALLEL_TEMPLATE.read_text())['review_tiers'])
        tiers = cl.load_tiers(self.root)   # a project without config/parallel.json
        self.assertEqual({tier: (row['level'], row['group'], row['queue'], row['subagent_model']) for tier, row in tiers.items()},
                         {'low': ('1', ['parallel.review-low'], ['parallel.review-low'], 'sonnet'),
                          'normal': ('2', ['parallel.review'], ['queue.task-review'], 'sonnet'),
                          'high': ('3', ['parallel.review', 'parallel.review-2'], ['queue.task-review', 'parallel.review-2'],
                                   None)})
        # Every default step is one of the template's config/agents.json, and every level a review.
        steps = json.loads((cl.ROOT / 'templates/agents.json').read_text())['steps']
        levels = cl.load_levels(self.root)['levels']
        for row in tiers.values():
            self.assertLessEqual({*row['group'], *row['queue']}, set(steps))
            self.assertEqual(levels[row['level']]['check'], 'review')

    def test_a_project_changes_single_keys_of_a_review_tier(self):
        tiers = self.tiers(normal={'level': 3, 'queue': ['parallel.review']}, high={'subagent_model': 'sonnet'})
        self.assertEqual((tiers['normal']['level'], tiers['normal']['queue'], tiers['normal']['group']),
                         ('3', ['parallel.review'], ['parallel.review']))
        self.assertEqual((tiers['high']['subagent_model'], tiers['high']['level']), ('sonnet', '3'))
        self.assertEqual(tiers['low'], cl.load_tiers(Path(self.tmp.name) / 'none')['low'])
        (self.root / cl.PARALLEL_CONFIG).write_text(json.dumps({'max_lines': 2}))   # a file without the key
        self.assertEqual(cl.load_tiers(self.root)['normal']['queue'], ['queue.task-review'])

    def test_invalid_review_tiers_are_refused(self):
        (self.root / cl.PARALLEL_CONFIG).write_text('[]')
        with self.assertRaisesRegex(ValueError, 'config/parallel.json must be an object'):
            cl.load_tiers(self.root)
        for values, said in (({'huge': {}}, "unknown key 'review_tiers.huge' in config/parallel.json"),
                             ({'low': 'sonnet'}, "'review_tiers.low' must be an object"),
                             ({'low': {'model': 'sonnet'}}, "unknown key 'review_tiers.low.model' in config/parallel.json"),
                             ({'low': {'level': 7}}, "'review_tiers.low.level' must be a check level"),
                             ({'low': {'level': True}}, "'review_tiers.low.level' must be a check level"),
                             ({'high': {'group': []}}, "'review_tiers.high.group' must be a list of step names"),
                             ({'high': {'queue': 'parallel.review'}}, "'review_tiers.high.queue' must be a list of step names"),
                             ({'high': {'subagent_model': ''}}, "'review_tiers.high.subagent_model' must be a model name")):
            with self.subTest(values=values):
                with self.assertRaises(ValueError) as caught:
                    self.tiers(**values)
                self.assertIn(said, str(caught.exception))
                self.assertTrue(str(caught.exception).startswith('config/parallel.json: '))
        self.assertEqual(cl.tier_errors([]), ["'review_tiers' must be an object"])
        (self.root / cl.PARALLEL_CONFIG).write_text('{')
        with self.assertRaises(ValueError):
            cl.load_tiers(self.root)

    def test_the_table_shows_the_effort(self):
        rows = [line.split(' | ') for line in cl.table(self.load(levels={'3': {'effort': 'xhigh'}})).splitlines()]
        self.assertEqual(rows[0][2], 'Effort')
        self.assertEqual([row[2] for row in rows[2:8]], ['-', *['as configured'] * 2, 'xhigh', *['as configured'] * 2])
        self.assertNotIn('at effort', cl.table(cl.load_levels(self.root)))
        self.assertIn('(subagent with model sonnet) at effort low, at most', cl.table(self.load(fixup={'effort': 'low'})))

    def test_the_command_prints_the_table(self):
        done = subprocess.run([sys.executable, '-B', cl.__file__], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sum(line.startswith(f'| {n} |') for n in cl.LEVELS for line in done.stdout.splitlines()), 6)
        self.assertIn('at most 2 per change', done.stdout)


if __name__ == '__main__':
    unittest.main()
