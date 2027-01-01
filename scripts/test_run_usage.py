"""scripts/run_usage.py: what each client's output gives, the record file, the hook and the settings."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import review_bench
import run_usage as ru
from cross_check_launch import record_runs

ROOT = Path(__file__).resolve().parent.parent


def lines(*events):
    return '\n'.join(json.dumps(event) for event in events) + '\n'


def command(text, output):
    return {'type': 'item.completed', 'item': {'type': 'command_execution', 'command': text, 'aggregated_output': output}}


def assistant(mid, at, usage, *tools):
    return {'type': 'assistant', 'timestamp': at, 'effort': 'medium', 'message': {
        'id': mid, 'model': 'claude-sonnet-5-5', 'usage': usage,
        'content': [{'type': 'tool_use', 'id': i, 'name': name, 'input': given} for i, name, given in tools]}}


def result_of(tool, at, text):
    return {'type': 'user', 'timestamp': at, 'message': {'content': [
        {'type': 'tool_result', 'tool_use_id': tool, 'content': [{'type': 'text', 'text': text}]}]}}


TRANSCRIPT = (
    assistant('m1', '2026-12-18T10:00:00Z', {'input_tokens': 5, 'cache_creation_input_tokens': 100, 'output_tokens': 7},
              ('t1', 'Read', {'file_path': '/r/a.py'})),
    # The same message again, with its second tool call: its usage counts once, its call too.
    assistant('m1', '2026-12-18T10:00:01Z', {'input_tokens': 5, 'cache_creation_input_tokens': 100, 'output_tokens': 7},
              ('t2', 'Bash', {'command': 'git diff main'})),
    result_of('t1', '2026-12-18T10:00:02Z', 'x' * 30), result_of('t2', '2026-12-18T10:00:03Z', 'y' * 50),
    assistant('m2', '2026-12-18T10:01:00Z', {'input_tokens': 2, 'cache_read_input_tokens': 200, 'output_tokens': 3}))


class Attempt:
    def __init__(self, stdout, error=None, model=None):
        self.stdout, self.error, self.model, self.began, self.attempts = stdout, error, model, None, []
        self.argv = ['opencode']


class RunUsageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        (self.root / 'config').mkdir()
        (self.root / 'templates').mkdir()
        self.template = json.loads((ROOT / 'templates/usage.json').read_text())
        (self.root / 'templates/usage.json').write_text(json.dumps(self.template))
        self.config = ru.load_config(self.root)
        (self.root / 'src').mkdir()
        (self.root / 'src/x.py').write_text('')
        subprocess.run(['git', '-C', str(self.root), 'add', 'src/x.py'], check=True)
        self.settings = mock.patch.multiple(ru, SETTLED_SECONDS=0.0, ROOT=self.root)
        self.settings.start()
        self.addCleanup(self.settings.stop)

    def write(self, **values):
        (self.root / 'config/usage.json').write_text(json.dumps(values))

    def test_prices_merge_by_family_and_reject_a_wrong_one(self):
        self.write(prices={'opus': {'input': 9, 'output': 8, 'cache_read': 7}})
        found = ru.load_config(self.root)['prices']
        self.assertEqual((found['opus']['input'], found['sonnet']), (9, ru.PRICES['sonnet']))
        for bad in ([], {'fable': ru.PRICES['opus']}, {'opus': {'input': 1}},
                    {'opus': {'input': -1, 'output': 1, 'cache_read': 1}}):
            self.write(prices=bad)
            with self.assertRaisesRegex(ValueError, 'prices'):
                ru.load_config(self.root)
            self.assertEqual(ru.load_config(self.root, prices=False)['prices'], ru.PRICES)  # records go on

    def test_requests_are_those_the_client_names_or_its_tool_calls_plus_one(self):
        command = {'type': 'item.completed', 'item': {'type': 'command_execution', 'command': 'ls'}}
        step = {'type': 'step_finish', 'part': {'tokens': {'input': 5}}}
        for client, out, expected in (('codex', lines(command, command), 3), ('opencode', lines(step, step), 2),
                                      ('codex', '', 1), ('opencode', lines({'type': 'step_finish', 'part': {'tokens': {'input': 'x'}}}), 1)):
            self.assertEqual(ru.request_count(client, out), expected, out)
        # Claude Code prints only totals: without its saved session the turns it reports are the count.
        self.assertEqual(ru.request_count('claude', '{"num_turns": 5}', steps=5), 5)
        self.assertEqual(ru.request_count('claude', ''), 1)

    def test_a_session_whose_subagent_did_all_the_work_counts_the_subagent(self):
        # A headless /code-review: the session's own file names no model request.
        folder = self.root / 'projects/p'
        (folder / 's-1/subagents').mkdir(parents=True)
        (folder / 's-1.jsonl').write_text(lines({'type': 'user', 'message': {'content': '/code-review'}}))
        (folder / 's-1/subagents/agent-a.jsonl').write_text(lines(*TRANSCRIPT))
        with mock.patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.root)}):
            found = ru.run_details('claude', '{"session_id": "s-1"}', self.config, repo=self.root)
            self.assertEqual(ru.request_count('claude', '{"session_id": "s-1"}'), 2)
        self.assertEqual((found['requests'], found['requests_estimated'], found['max_context']), (2, False, 202))

    def test_codex_has_calls_but_no_contexts(self):
        out = lines({'type': 'thread.started', 'thread_id': 'none-saved'}, command('git diff a..b', 'd' * 25000),
                    command('sed -n 1,9p src/x.py', 'c' * 10), command('cat /tmp/review-1/src/x.py', 'c' * 10))
        with mock.patch.dict(os.environ, {'CODEX_HOME': str(self.root)}):
            found = ru.run_details('codex', out, self.config, repo=self.root)
        self.assertEqual((found['requests'], found['requests_estimated']), (4, True))
        self.assertIsNone(found['first_context'])
        self.assertEqual(found['input_sources'], {'diff': {'calls': 1, 'chars': 25000}, 'code': {'calls': 2, 'chars': 20}})
        self.assertEqual((found['large_outputs'], found['largest_output']), (1, 25000))
        self.assertEqual((found['repeated_reads'], found['repeated_files']), (1, ['src/x.py']))

    def test_a_saved_codex_session_gives_the_contexts_of_this_run_only(self):
        folder = self.root / 'sessions/2026/12/18'
        folder.mkdir(parents=True)
        usage = lambda at, n, total: {'timestamp': at, 'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
            'last_token_usage': {'input_tokens': n}, 'total_token_usage': {'input_tokens': total}}}}
        (folder / 'rollout-2026-abc-1.jsonl').write_text(lines(
            usage('2026-12-18T09:00:00Z', 10, 10), usage('2026-12-18T10:00:00Z', 50, 60),
            usage('2026-12-18T10:00:01Z', 50, 60), usage('2026-12-18T10:01:00Z', 90, 150)))
        with mock.patch.dict(os.environ, {'CODEX_HOME': str(self.root)}):
            found = ru.run_details('codex', lines({'type': 'thread.started', 'thread_id': 'abc-1'}), self.config,
                                   datetime(2026, 12, 18, 9, 30, tzinfo=UTC))
        self.assertEqual((found['requests'], found['requests_estimated'], found['first_context'], found['max_context']),
                         (2, False, 50, 90))

    def test_opencode_reports_each_step(self):
        step = lambda n, read: {'type': 'step_finish', 'part': {'tokens': {'input': n, 'cache': {'read': read}}}}
        found = ru.run_details('opencode', lines(
            {'type': 'tool_use', 'part': {'tool': 'read', 'state': {'input': {'path': '/w/AGENTS.md'}, 'output': 'abc'}}},
            step(5, 10), step(1, 40)), self.config)
        self.assertEqual((found['requests'], found['first_context'], found['max_context']), (2, 15, 41))
        self.assertEqual(found['input_sources'], {'rules': {'calls': 1, 'chars': 3}})

    def test_antigravity_gives_the_size_of_a_read_file(self):
        step = lambda state: {'event': 'step_update', 'step_update': {
            'state': state, 'step_type': 'tool', 'tool_name': 'read_file',
            'tool_info': {'parameters': {'Path': '/w/src/a.py'}, 'output': '509 lines, 85470 bytes'}}}
        found = ru.run_details('antigravity', lines(step('ACTIVE'), step('DONE')), self.config)
        self.assertEqual(found['input_sources'], {'code': {'calls': 1, 'chars': 85470}})

    def test_the_hook_records_a_subagent_and_a_resumed_one_replaces_it(self):
        folder = self.root / 's/subagents'
        folder.mkdir(parents=True)
        path = folder / 'agent-a1.jsonl'
        path.with_suffix('.meta.json').write_text('{"agentType": "ap-reviewer", "description": "review 7"}')
        data = {'agent_id': 'a1', 'transcript_path': str(self.root / 's.jsonl'), 'cwd': '/', 'session_id': 's'}
        for transcript in (TRANSCRIPT[:1], TRANSCRIPT):
            path.write_text(lines(*transcript))
            with mock.patch('sys.stdin', io.StringIO(json.dumps(data))), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(ru.main(['--hook']), 0)
            self.assertEqual(out.getvalue(), '{}\n')
        row, = ru.read_records(self.root)
        self.assertEqual((row['role'], row['task'], row['model'], row['effort'], row['seconds']),
                         ('ap-reviewer', 'review 7', 'claude-sonnet-5-5', 'medium', 60.0))
        self.assertEqual([row[k] for k in ru.TOKENS], [7, 200, 100, 10])
        self.assertEqual((row['requests'], row['first_context'], row['max_context']), (2, 105, 202))
        self.assertEqual(row['input_sources'], {'code': {'calls': 1, 'chars': 30}, 'diff': {'calls': 1, 'chars': 50}})

    def test_what_the_client_does_not_say_is_null(self):
        silent = {'event': 'step_update', 'step_update': {'state': 'DONE', 'step_type': 'tool', 'tool_name': 'read_file',
                                                          'tool_info': {'parameters': {'Path': '/w/a.py'}}}}
        found = ru.run_details('antigravity', lines(silent), self.config)
        self.assertEqual(found['input_sources'], {'code': {'calls': 1, 'chars': None}})
        self.assertEqual((found['large_outputs'], found['largest_output']), (None, None))
        found = ru.run_details('codex', lines(command('cat a', None), command('cat b', 'b')), self.config)
        self.assertEqual((found['input_sources'], found['largest_output']), ({'code': {'calls': 2, 'chars': None}}, None))
        with mock.patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.root)}):
            found = ru.run_details('claude', lines({'session_id': 'gone'}), self.config)
            self.assertEqual((found['requests'], found['requests_estimated']), (None, None))
            found = ru.run_details('claude', lines({'session_id': 'gone'}), self.config, steps=7)
        self.assertEqual((found['requests'], found['requests_estimated']), (7, True))
        self.assertEqual([found[k] for k in ('input_sources', 'repeated_reads', 'largest_output')], [None] * 3)

    def test_code_in_a_claude_worktree_is_code(self):
        for path, kind in (('/p/.claude/worktrees/a/src/x.py', 'code'), ('/p/.claude/settings.json', 'rules')):
            found = ru.input_details([ru.call_of('Read', {'file_path': path}, 1)], self.config, set())
            self.assertEqual(list(found['input_sources']), [kind])

    def test_a_raw_line_separator_inside_json_keeps_the_event(self):
        self.assertEqual(list(ru.events('{"a": "x\u2028y"}\n')), [{'a': 'x\u2028y'}])

    def test_the_hook_survives_bad_input(self):
        for text in ('', '[]', '{"agent_id": "../x"}', '{"agent_id": "gone"}'):
            with self.subTest(text), mock.patch('sys.stdin', io.StringIO(text)), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(ru.main(['--hook']), 0)
        self.assertEqual(ru.read_records(self.root), [])

    def test_a_record_holds_no_command_text_and_is_private(self):
        call = command('PGPASSWORD=hunter2.secret psql -c x', 'hunter2.secret')
        ru.record_external(self.root, 'codex', lines(call, call), {}, status='answered')
        path = ru.records_path(self.root)
        self.assertEqual(path, self.root / '.git' / ru.RECORDS_NAME)
        self.assertNotIn('hunter2', path.read_text())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_switches_turn_records_off(self):
        self.write(records=False)
        self.assertIsNone(ru.record_external(self.root, 'codex', '', {}, status='answered'))
        self.write(subagents=False)
        ru.record_subagent({'agent_id': 'a1', 'cwd': str(self.root)})
        self.assertFalse(ru.records_path(self.root).exists())

    def test_input_sources_of_the_project_replace_the_defaults(self):
        self.write(input_sources={'schema': ['\\.sql$']})
        found = ru.input_details([('cat db/x.sql', 4, None), ('cat y.py', 1, None)], ru.load_config(self.root), set())
        self.assertEqual(found['input_sources'], {'schema': {'calls': 1, 'chars': 4}, 'other': {'calls': 1, 'chars': 1}})

    def test_invalid_settings_are_named(self):
        for values, said in (({'recods': True}, 'unknown key recods'), ({'records': 1}, 'true or false'),
                             ({'large_output_chars': 0}, 'positive integer'), ({'input_sources': {'a': ['(']}}, 'input_sources.a'),
                             ({'input_sources': {'a': 'x'}}, 'list of regular expressions')):
            with self.subTest(values):
                self.write(**values)
                with self.assertRaisesRegex(ValueError, said):
                    ru.load_config(self.root)

    def test_a_failure_to_record_never_reaches_the_review(self):
        self.write(records='x')
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertIsNone(ru.record_external(self.root, 'codex', '', {}, status='answered'))
        self.assertIn('not recorded', err.getvalue())

    def test_each_free_model_that_gave_way_has_its_own_record(self):
        first, last = Attempt('', 'limit', 'free-a'), Attempt('', None, 'free-b')
        last.attempts = [(first, {'input_tokens': 1}), (last, {'input_tokens': 2})]
        run = record_runs(self.root, {'opencode': {'model': 'auto-free'}}, 'opencode', last, {'input_tokens': 3},
                          'cut_off', role='review')
        rows = ru.read_records(self.root)
        self.assertEqual([(r['model'], r['status'], r['fresh']) for r in rows],
                         [('free-a', 'limit', 1), ('free-b', 'cut_off', 2)])
        self.assertEqual(run, rows[1]['run'])

    def test_a_continued_session_records_its_own_tokens(self):
        only = Attempt('', None, 'm')
        only.attempts = [(only, {'input_tokens': 900})]
        record_runs(self.root, {'codex': {}}, 'codex', only, {'input_tokens': 100}, 'answered')
        self.assertEqual(ru.read_records(self.root)[0]['fresh'], 100)

    def test_outcome_and_report(self):
        run = ru.record_external(self.root, 'codex', '', {'input_tokens': 1500000}, status='answered', role='review',
                                 task='T-7', level='2', findings=(1, 0, 2))
        ru.outcome(self.root, run, 1, 2, None)
        text = ru.report(self.root, 7)
        self.assertIn('| 2 | T-7 | 1.5M/-/-/- |', text)
        self.assertIn('1/0/2 | 1/2/-', text)
        self.assertIn('no recorded runs', ru.report(self.root, 7, task='other'))
        with self.assertRaises(SystemExit):
            ru.outcome(self.root, 'missing', 0, 0, None)

    def test_baseline_preserves_missing_fields_and_compares_exact_ranges(self):
        rows = [dict(run='a', role='review', client='codex', model='one', level='2', start='base', sha='head',
                     fresh=100, confirmed=0),
                dict(run='b', role='review', client='claude', model='two', level='2', start='base', sha='head',
                     fresh=200),
                dict(run='c', role='review', model='other', level='2', sha='head')]
        result = ru.baseline(rows)
        self.assertEqual(result['total']['metrics']['fresh'], {'known': 2, 'sum': 300})
        self.assertEqual(result['total']['metrics']['confirmed'], {'known': 1, 'sum': 0})
        self.assertEqual(result['total']['metrics']['seconds'], {'known': 0, 'sum': None})
        self.assertEqual(len(result['same_range_comparisons']), 1)
        self.assertEqual(len(result['same_range_comparisons'][0]['runs']), 2)
        rows[0]['role'] = 'code-review'   # /code-review and the second review of a level read the same range
        self.assertEqual(len(ru.baseline(rows)['same_range_comparisons']), 1)
        rows[0]['role'] = 'fixup'
        self.assertEqual(ru.baseline(rows)['same_range_comparisons'], [])
        rows[0]['role'] = 'review'
        rows[0]['package_chars'] = 0
        rows[1].update(client='codex', model='one', package_chars=1000)
        self.assertEqual(len(ru.baseline(rows)['same_range_comparisons']), 1)

    def test_finding_outcome_requires_evidence_and_updates_a_run(self):
        ru.append(self.root, {'run': 'review-a'})
        finding = {'id': 'F1', 'status': 'fixed', 'reference': 'commit abc'}
        ru.finding_outcome(self.root, 'review-a', [finding])
        self.assertEqual(ru.read_records(self.root)[0]['finding_outcomes'], [finding])
        with self.assertRaises(ValueError):
            ru.finding_outcome(self.root, 'review-a', [finding, finding])
        with self.assertRaises(ValueError):
            ru.finding_outcome(self.root, 'review-a', [{**finding, 'reference': ''}])
        self.assertEqual(ru.baseline(ru.read_records(self.root))['total']['finding_outcomes'], {'fixed': 1})

    @staticmethod
    def finding(name, verdict='REAL', status='open', weight='HIGH', **more):
        return {'id': name, 'status': status, 'reference': 'a.py:1', 'defect': 'x', 'verdict': verdict, 'weight': weight, **more}

    def review(self, run, *findings, client='codex', model='m', effort='high', start='s', sha='h', days=0, **more):
        ru.append(self.root, {'run': run, 'at': (datetime.now(UTC) - timedelta(days=days)).isoformat(), 'role': 'review',
                              'status': 'answered', 'client': client, 'model': model, 'effort': effort, 'start': start,
                              'sha': sha, **more})
        if findings != (None,):
            ru.finding_outcome(self.root, run, list(findings))

    def test_a_finding_with_a_verdict_is_checked(self):
        ru.append(self.root, {'run': 'r'})
        good = self.finding('F1')
        no_weight = {key: value for key, value in good.items() if key != 'weight'}
        for bad, said in (
                ([{**good, 'verdict': ''}], r'finding 1 \(F1\): verdict must be filled'),
                ([{**good, 'status': ' '}], 'status must be filled'), ([{**good, 'defect_id': None}], 'defect_id must be filled'),
                ([{**good, 'verdict': 'MAYBE'}], 'REAL, WRONG, UNSURE'), ([{**good, 'weight': '-'}], 'HIGH, MEDIUM, LOW'),
                ([{**good, 'status': 'done'}], 'status .done. is not'), ([no_weight], 'REAL needs a weight'),
                ([{**good, 'severity': 'x'}], 'unknown key severity'),
                ([{key: value for key, value in good.items() if key != 'defect'}], 'no defect'),
                ([self.finding('F1', 'REAL', 'rejected')], 'REAL contradicts status rejected'),
                *(([self.finding('F1', 'WRONG', status)], f'WRONG contradicts status {status}')
                  for status in ('fixed', 'accepted', 'open', 'escaped')),
                ([good, good], 'unique id'), ([good, 'x'], 'finding 2 must be an object'),
                ([good, {'id': 'F2', 'status': 'fixed', 'reference': 'c'}], 'or none'),
                ([self.finding('F1', defect_id='d'), self.finding('F2', defect_id='d')], 'defect_id d is twice')):
            with self.subTest(said), self.assertRaisesRegex(ValueError, said):
                ru.finding_outcome(self.root, 'r', bad)
        self.assertNotIn('finding_outcomes', ru.read_records(self.root)[0])
        ru.finding_outcome(self.root, 'r', [
            self.finding('F1', defect_id='d'), self.finding('F2', status='duplicate', defect_id='d'),
            {**no_weight, 'id': 'F3', 'verdict': 'WRONG', 'status': 'rejected'}, self.finding('F4', 'UNSURE', 'rejected')])

    def test_the_verdicts_and_weights_are_the_words_of_the_benchmark(self):
        for verdict in ru.VERDICTS:
            for weight in ru.WEIGHTS:
                self.assertTrue(review_bench.LINE.match(f'123456789 | NEW x | {verdict} | {weight} | A | y'))

    def test_outcome_agrees_with_the_recorded_verdicts(self):
        self.review('r', self.finding('F1'), self.finding('F2', 'WRONG', 'rejected'), self.finding('F3', 'UNSURE'),
                    self.finding('F4', status='duplicate'), self.finding('F5', status='escaped'))
        self.assertIn('| 1/1/-', ru.report(self.root, 7))
        self.assertEqual(ru.baseline(ru.read_records(self.root))['total']['metrics']['confirmed'], {'known': 1, 'sum': 1})
        with self.assertRaisesRegex(SystemExit, '--confirmed 2 --rejected 1 disagrees .* of r: 1 confirmed, 1 rejected'):
            ru.outcome(self.root, 'r', 2, 1, None)
        ru.outcome(self.root, 'r', 1, 1, 2)
        self.assertIn('| 1/1/2', ru.report(self.root, 7))
        # The short shape keeps the counts outcome gives, whatever its statuses say.
        self.review('old', None)
        ru.finding_outcome(self.root, 'old', [{'id': 'F1', 'status': 'fixed', 'reference': 'c'}])
        ru.outcome(self.root, 'old', 3, 0, None)
        self.assertEqual([ru.read_records(self.root)[1][key] for key in ('confirmed', 'rejected')], [3, 0])
        self.review('none')   # an empty list: a review without findings
        self.assertEqual([ru.read_records(self.root)[2][key] for key in ('confirmed', 'rejected')], [0, 0])

    def test_a_stored_list_that_findings_would_refuse_counts_as_not_recorded(self):
        self.review('ok', self.finding('F1'))
        good = self.finding('F1')
        stored = ([{'verdict': 'REAL'}], [{**good, 'defect_id': ['x']}], ['x', good], [{**good, 'weight': None}])
        for number, findings in enumerate(stored):
            self.review(f'bad{number}', None)
            ru.append(self.root, {'run': f'bad{number}', 'finding_outcomes': findings})   # as an edit by hand leaves it
        self.assertEqual([row.get('confirmed') for row in ru.read_records(self.root)], [1, None, None, None, None])
        self.assertEqual(self.table()['codex, m, high'][:3], ['1', '4', '1'])
        self.assertIn('| 1/0/-', ru.report(self.root, 7))
        ru.outcome(self.root, 'bad0', 2, 0, None)
        ru.finding_outcome(self.root, 'bad1', [good])   # and the record can be corrected
        self.assertEqual([row.get('confirmed') for row in ru.read_records(self.root)], [1, 2, 1, None, None])

    def test_a_review_older_than_the_window_is_still_the_other_reviewer_of_its_range(self):
        self.review('old', self.finding('F1', defect_id='his'), client='agy', days=40)
        self.review('new', self.finding('F1', defect_id='mine'))
        self.assertEqual(self.table(), {'codex, m, high': ['1', '0', '1', '1', '0', '0', '0', '1']})

    def table(self, days=30):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ru.main(['reviews', '--days', str(days)]), 0)
        return {line.split('  ')[0]: line.split('  ', 1)[1].split() for line in out.getvalue().splitlines()[2:]}

    def test_reviews_counts_per_reviewer_model_and_effort(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            ru.main(['reviews'])
        self.assertIn('no recorded reviews in the last 30 days', out.getvalue())
        self.review('a', self.finding('F1'), self.finding('F2', weight='MEDIUM'), self.finding('F3', weight='LOW'),
                    self.finding('F4', 'WRONG', 'rejected'), self.finding('F5', 'UNSURE'),
                    self.finding('F6', status='duplicate'), self.finding('F7', status='escaped'))
        self.review('b', self.finding('F1'), sha='h2')
        self.review('c', None, sha='h3')
        self.review('d', effort='low')
        self.review('e', self.finding('F1'), model='n')
        self.review('f', self.finding('F1'), client='claude', role='ap-reviewer', start=None, sha=None)
        self.review('g', None, client='claude', role='ap-reviewer', model='z')
        self.review('no', None, client='claude', role='ap-explorer')
        self.review('failed', None, status='limit')
        self.review('round', self.finding('F1'), cross_check='x', round=0)
        self.review('old', self.finding('F1'), days=40)
        rows = self.table()
        self.assertEqual({name: cells[:-1] for name, cells in rows.items()}, {
            'codex, m, high': ['2', '1', '3', '2', '1', '1', '1'], 'codex, m, low': ['1', '0', '0', '0', '0', '0', '0'],
            'codex, n, high': ['1', '0', '1', '1', '0', '0', '0'], 'ap-reviewer, m, high': ['1', '0', '1', '1', '0', '0', '0'],
            'ap-reviewer, z, high': ['0', '1', '-', '-', '-', '-', '-']})
        self.assertEqual(self.table(60)['codex, m, high'][0], '3')

    def test_reviews_counts_what_only_one_reviewer_of_the_same_range_found(self):
        both, real = self.finding('F1', defect_id='both'), self.finding
        self.review('a', both, real('F2', defect_id='mine'), real('F3', weight='LOW', defect_id='low'), real('F4'),
                    real('F5', defect_id='repeat'))
        self.review('again', real('F1', defect_id='mine'))   # the same line on the same range: still one defect
        self.review('b', both, real('F2', defect_id='mine', status='escaped'), real('F3', defect_id='his'),
                    real('F4', status='duplicate', defect_id='repeat'), client='agy')
        self.review('other-range', real('F1', defect_id='mine'), client='claude', sha='h2')
        self.review('no-range', real('F1', defect_id='mine'), client='opencode', start=None)
        self.review('no-range-2', real('F1', defect_id='mine'), client='opencode', start=None, model='n')
        self.review('unknown', None, client='claude', model='n', sha='h2')   # no verdicts: nothing to compare with
        self.assertEqual({name: cells[-1] for name, cells in self.table().items()}, {
            'codex, m, high': '1', 'agy, m, high': '1', 'claude, m, high': '-', 'claude, n, high': '-',
            'opencode, m, high': '-', 'opencode, n, high': '-'})

    def test_marginal_round_outcomes_count_stable_ids_once(self):
        rows = [dict(cross_check='run', round=1, finding_outcomes=[{'id': 'F1', 'status': 'fixed'}]),
                dict(cross_check='run', round=2, finding_outcomes=[{'id': 'F1', 'status': 'accepted'},
                                                                  {'id': 'F2', 'status': 'fixed'}]),
                dict(cross_check='run', round=3)]
        result = ru.round_outcomes(rows)
        self.assertEqual([row['new_confirmed_ids'] for row in result], [1, 1, None])
        self.assertEqual([row['previously_confirmed_ids'] for row in result], [0, 1, None])

    def test_baseline_seeds_round_history_outside_period(self):
        cutoff = datetime(2026, 12, 19, tzinfo=UTC)
        rows = [dict(run='first', cross_check='run', round=1, at='2026-12-18T12:00:00Z',
                     finding_outcomes=[{'id': 'F1', 'status': 'fixed'}]),
                dict(run='second', cross_check='run', round=2, at='2026-12-19T12:00:00Z',
                     finding_outcomes=[{'id': 'F1', 'status': 'accepted'}, {'id': 'F2', 'status': 'fixed'}])]
        result = ru.baseline(rows, cutoff)
        self.assertEqual(result['total']['runs'], 1)
        self.assertEqual(len(result['round_outcomes']), 1)
        self.assertEqual(result['round_outcomes'][0]['new_confirmed_ids'], 1)
        self.assertEqual(result['round_outcomes'][0]['previously_confirmed_ids'], 1)

    def test_baseline_distinguishes_answered_variants_from_failed_attempts(self):
        common = dict(role='review', start='base', sha='head', level='2')
        rows = [dict(common, run='a', model='one', status='limit'),
                dict(common, run='b', model='two', status='answered')]
        comparison = ru.baseline(rows)['same_range_comparisons'][0]
        self.assertEqual(comparison['answered_runs'], 1)
        self.assertEqual(comparison['answered_variants'], 1)
        rows.append(dict(common, run='c', model='one', status='answered'))
        self.assertEqual(ru.baseline(rows)['same_range_comparisons'][0]['answered_variants'], 2)

    def test_old_runs_leave_the_report(self):
        ru.append(self.root, {'run': 'old', 'at': (datetime.now(UTC) - timedelta(days=9)).isoformat()})
        self.assertIn('no recorded runs', ru.report(self.root, 7))

    def test_diff_size(self):
        git = lambda *a: subprocess.run(['git', '-C', str(self.root), '-c', 'user.name=t', '-c', 'user.email=t@t', *a],
                                        check=True, capture_output=True, text=True).stdout.strip()
        (self.root / 'a').write_text('1\n2\n')
        git('add', 'a')
        git('commit', '-qm', 'one')
        start = git('rev-parse', 'HEAD')
        (self.root / 'a').write_text('1\n3\n4\n')
        git('commit', '-qam', 'two')
        self.assertEqual(ru.diff_size(self.root, start, 'HEAD'), {'files': 1, 'added': 2, 'removed': 1})
        self.assertIsNone(ru.diff_size(self.root, None, 'HEAD'))
        git('config', 'core.quotepath', 'false')
        # Construct the invalid UTF-8 name in Git directly: some filesystems (including macOS) reject it.
        command = ['git', '-C', str(self.root)]
        tree = subprocess.check_output([*command, 'ls-tree', '-z', 'HEAD'])
        blob = subprocess.check_output([*command, 'hash-object', '-w', '--stdin'], input=b'1\n').strip()
        tree += b'100644 blob ' + blob + b'\t\xff.txt\0'
        changed_tree = subprocess.check_output([*command, 'mktree', '-z'], input=tree).decode().strip()
        head = git('commit-tree', changed_tree, '-p', 'HEAD', '-m', 'a name that is not UTF-8')
        self.assertEqual(ru.diff_size(self.root, start, head), {'files': 2, 'added': 3, 'removed': 1})
        self.assertIsNone(ru.diff_size(self.root, 'nope', 'HEAD'))


if __name__ == '__main__':
    unittest.main()
