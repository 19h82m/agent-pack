"""Tests for scripts/day.py: the step lists, one status line per step, destructive steps and config validation."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import day


class Fake:
    """A runner that answers by the script name and arguments in the argv, and records every call."""

    def __init__(self, answers=None):
        self.answers = answers or {}
        self.calls = []

    def __call__(self, argv, cwd, timeout, stdin=None):
        key = ' '.join(Path(part).name if part.endswith('.py') else part for part in argv if part not in ('-B',))
        key = key.split(' ', 1)[1] if key.startswith(Path(day.sys.executable).name) or key.startswith('/') else key
        self.calls.append((key, timeout, stdin))
        for prefix, answer in self.answers.items():
            if key.startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        return 0, '', ''


def run_day(args, fake, config=None, files=None, fetch=None, env=None):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / 'config').mkdir()
        if config is not None:
            (root / 'config/tracker.json').write_text(json.dumps(config), encoding='utf-8')
        for name, data in (files or {}).items():
            (root / 'config' / name).write_text(json.dumps(data), encoding='utf-8')
        out, err = io.StringIO(), io.StringIO()
        extra = {'fetch': fetch, 'env': env or {}} if fetch else {}
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = day.main([*args, '--root', str(root)], runner=fake, **extra)
    return code, out.getvalue(), err.getvalue()


def status_lines(text):
    return [line for line in text.splitlines() if not line.startswith('  ')]


def pack(claude, codex='gpt-6.2-sol'):
    return {'agents': {'ap-reviewer': {'models': {'claude': {'model': claude}, 'codex': {'model': codex}}}}}


class ModelsTests(unittest.TestCase):
    def test_the_real_fetch_names_a_user_agent(self):
        # The public page answers 403 to urllib's default User-Agent.
        with patch('day.urllib.request.urlopen') as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b'page'
            self.assertEqual(day.fetch_text(day.MODELS_PAGE, {}), 'page')
        self.assertEqual(urlopen.call_args[0][0].get_header('User-agent'), 'agent-pack')

    def test_aliases_are_ok_without_a_fetch(self):
        def no_fetch(url, headers):
            raise AssertionError('no pinned Claude ID, nothing to fetch')
        code, out, _ = run_day(['start', '--only', 'models'], Fake(), files={'agent-pack.json': pack('opus')},
                               fetch=no_fetch)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith('OK  models: Claude aliases follow Claude Code; 0 pinned up to date'))
        self.assertIn('  codex: gpt-6.2-sol (no model list to compare with)', out)

    def test_pinned_behind_from_the_overview_page_without_a_key(self):
        seen = []

        def fetch(url, headers):
            seen.append((url, headers))
            return '| Claude API ID | `claude-opus-5-5` | `claude-opus-5-6` | `claude-sonnet-5-5` |'
        code, out, _ = run_day(['start', '--only', 'models'], Fake(), files={'agent-pack.json': pack('claude-opus-5-5')},
                               fetch=fetch)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('WARN models: 1 pinned model(s) behind:'))
        self.assertIn('  config/agent-pack.json ap-reviewer claude-opus-5-5 -> claude-opus-5-6', out)
        self.assertEqual(seen, [(day.MODELS_PAGE, {})])

    def test_pinned_behind_from_the_api_with_a_key(self):
        seen = []

        def fetch(url, headers):
            seen.append((url, headers))
            if 'after_id' not in url:
                return json.dumps({'data': [{'id': 'claude-opus-5-5', 'created_at': '2026-01-01T00:00:00Z'}],
                                   'has_more': True, 'last_id': 'claude-opus-5-5'})
            return json.dumps({'data': [{'id': 'claude-opus-5-6', 'created_at': '2026-03-01T00:00:00Z'}],
                               'has_more': False})
        code, out, _ = run_day(['start', '--only', 'models'], Fake(), files={'agent-pack.json': pack('claude-opus-5-5')},
                               fetch=fetch, env={'ANTHROPIC_API_KEY': 'k'})
        self.assertEqual(code, 1)
        self.assertIn('claude-opus-5-5 -> claude-opus-5-6', out)
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(h == {'x-api-key': 'k', 'anthropic-version': '2023-06-01'} for _, h in seen))

    def test_up_to_date_pin_is_ok(self):
        code, out, _ = run_day(['start', '--only', 'models'], Fake(), files={'agent-pack.json': pack('claude-opus-5-6')},
                               fetch=lambda url, headers: 'claude-opus-5-6 claude-opus-5-5')
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith('OK  models: Claude aliases follow Claude Code; 1 pinned up to date'))

    def test_fetch_failure_is_a_skip(self):
        def fetch(url, headers):
            raise OSError('offline')
        code, out, _ = run_day(['start', '--only', 'models'], Fake(), files={'agent-pack.json': pack('claude-opus-5-5')},
                               fetch=fetch)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith('SKIP models: newest Claude models not read (OSError: offline)'))

    def test_client_listing_is_compared_when_it_exists(self):
        fake = Fake({'codex debug models': (0, json.dumps({'models': [{'slug': 'gpt-6.3-astra'}]}), '')})
        _, out, _ = run_day(['start', '--only', 'models'], fake, files={'agent-pack.json': pack('opus')},
                            fetch=lambda url, headers: '')
        self.assertIn("  codex: gpt-6.2-sol (not in the client's model list)", out)


class DayTests(unittest.TestCase):
    def test_default_lists(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual([s['name'] for s in day.parse_config(Path(tmp), 'start')],
                             ['sync', 'whats-left', 'dupes', 'stale-claims', 'worktrees', 'models'])
            self.assertEqual([s['name'] for s in day.parse_config(Path(tmp), 'end')],
                             ['outbox', 'worktrees --clean', 'archive-handoffs', 'handoff'])

    def test_one_line_per_step_with_status(self):
        fake = Fake({'search_index.py index': (0, '# synced 3 issues\n', ''),
                     'search_index.py whats-left': (0, '## Waiting on you\n- #1 x\n', '')})
        code, out, _ = run_day(['start', '--only', 'sync,whats-left'], fake)
        lines = status_lines(out)
        self.assertEqual(lines[0], 'OK  sync: synced 3 issues')
        self.assertTrue(lines[1].startswith('OK  whats-left: 1 block'))
        self.assertIn('  ## Waiting on you', out)
        self.assertEqual(code, 0)

    def test_only_keeps_list_order_and_rejects_unknown(self):
        code, out, _ = run_day(['start', '--only', 'worktrees,sync'], Fake())
        self.assertEqual([line.split(':')[0] for line in status_lines(out)], ['OK  sync', 'OK  worktrees'])
        code, out, err = run_day(['start', '--only', 'sync,nope'], Fake())
        self.assertEqual((code, out), (2, ''))
        self.assertIn('nope', err)

    def test_a_crash_does_not_stop_the_rest_and_exits_1(self):
        fake = Fake({'search_index.py index': RuntimeError('boom')})
        code, out, _ = run_day(['start', '--only', 'sync,worktrees'], fake)
        lines = status_lines(out)
        self.assertTrue(lines[0].startswith('WARN sync: crashed: RuntimeError: boom'))
        self.assertTrue(lines[1].startswith('OK  worktrees'))
        self.assertEqual(code, 1)

    def test_timeout_is_a_warn_and_sync_gets_a_longer_one(self):
        fake = Fake({'search_index.py index': day.Timeout('no answer in 600 s')})
        code, out, _ = run_day(['start', '--only', 'sync'], fake)
        self.assertTrue(out.startswith('WARN sync: timeout'))
        self.assertEqual(code, 1)
        self.assertEqual(fake.calls[0][1], day.SYNC_TIMEOUT)
        self.assertGreater(day.SYNC_TIMEOUT, day.TIMEOUT)

    def test_config_errors_exit_2(self):
        for config in ({'day': 3}, {'day': {'start': 'sync'}}, {'day': {'start': ['nope']}},
                       {'day': {'middle': []}}, {'day': {'start': [{'name': 'x'}]}},
                       {'day': {'start': [{'name': 'x', 'command': 'ls'}]}},
                       {'day': {'start': ['sync', 'sync']}}, {'day': {'start': [4]}}):
            code, out, err = run_day(['start'], Fake(), config)
            self.assertEqual((code, out), (2, ''), config)
            self.assertIn('day', err)

    def test_project_command_object(self):
        config = {'day': {'start': [{'name': 'lint', 'command': ['make', 'lint']}, {'name': 'bad', 'command': ['x']}]}}
        fake = Fake({'make lint': (0, 'a\nall clean\n', ''), 'x': (3, '', 'broke\n')})
        code, out, _ = run_day(['start'], fake, config)
        self.assertEqual(status_lines(out), ['OK  lint: all clean', 'WARN bad: exit 3: broke'])
        self.assertEqual(code, 1)

    def test_worktrees_clean_dry_run_skips_and_yes_applies(self):
        dry = 'gc dry-run: 2 removable worktree(s); pass --yes to remove:\n  /a\n  /b\n'
        fake = Fake({'worktrees.py --gc --yes': (0, 'removed: /a\nremoved: /b\n', ''), 'worktrees.py --gc': (0, dry, '')})
        code, out, _ = run_day(['end', '--only', 'worktrees --clean'], fake)
        self.assertEqual(status_lines(out)[0], 'SKIP worktrees --clean: would remove 2 (rerun with --only '
                         '"worktrees --clean" --yes after the user\'s yes)')
        self.assertIn('  /a', out)
        self.assertEqual((code, [c[0] for c in fake.calls]), (0, ['worktrees.py --gc']))
        fake.calls.clear()
        code, out, _ = run_day(['end', '--only', 'worktrees --clean', '--yes'], fake)
        self.assertEqual(status_lines(out), ['OK  worktrees --clean: removed 2'])
        self.assertEqual([c[0] for c in fake.calls], ['worktrees.py --gc --yes'])

    def test_archive_dry_run_skips_and_yes_applies(self):
        fake = Fake({'sessions.py archive --apply': (0, 'moved a.md\n# 1 handoff(s) moved.\n', ''),
                     'sessions.py archive': (0, '# 1 handoff(s) to move (dry run; --apply moves them).\nold.md\n', '')})
        code, out, _ = run_day(['end', '--only', 'archive-handoffs'], fake)
        self.assertTrue(out.startswith('SKIP archive-handoffs: would move 1 handoff(s)'))
        self.assertEqual([c[0] for c in fake.calls], ['sessions.py archive'])
        fake.calls.clear()
        code, out, _ = run_day(['end', '--only', 'archive-handoffs', '--yes'], fake)
        self.assertTrue(out.startswith('OK  archive-handoffs'))
        self.assertEqual([c[0] for c in fake.calls], ['sessions.py archive --apply'])

    def test_nothing_to_remove_is_ok(self):
        fake = Fake({'worktrees.py --gc': (0, 'gc: no eligible merged, clean worktrees to remove.\n', ''),
                     'sessions.py archive': (0, '# 0 handoff(s) to move (dry run; --apply moves them).\n', '')})
        code, out, _ = run_day(['end', '--only', 'worktrees --clean,archive-handoffs'], fake)
        self.assertEqual(code, 0)
        self.assertEqual([line[:3] for line in status_lines(out)], ['OK ', 'OK '])

    def test_outbox_exit_3_warns_and_missing_subcommand_skips(self):
        fake = Fake({'sessions.py outbox send': (3, 'held 1 row\n', 'tracker unreachable\n')})
        code, out, _ = run_day(['end', '--only', 'outbox'], fake)
        self.assertTrue(out.startswith('WARN outbox: tracker unreachable, writes kept'))
        self.assertEqual(code, 1)
        fake = Fake({'sessions.py outbox send': (2, '', "argument command: invalid choice: 'outbox'\n")})
        code, out, _ = run_day(['end', '--only', 'outbox'], fake)
        self.assertTrue(out.startswith('SKIP outbox'))
        self.assertEqual(code, 0)
        code, out, _ = run_day(['end', '--only', 'outbox'], Fake({'sessions.py outbox send': (0, 'sent 2\n', '')}))
        self.assertEqual(status_lines(out), ['OK  outbox: sent 2'])

    def test_dupes_pairs_ignore_an_issue_matching_itself(self):
        issues = [{'ref': '#1', 'title': 'Fix the login'}, {'ref': '#2', 'title': 'Login fix'},
                  {'ref': '#3', 'title': 'Other thing'}]
        found = [{'title': 'Fix the login', 'matches': [{'ref': '#1', 'title': 'Fix the login'},
                                                         {'ref': '#2', 'title': 'Login fix'}]},
                 {'title': 'Login fix', 'matches': [{'ref': '#2', 'title': 'Login fix'},
                                                    {'ref': '#1', 'title': 'Fix the login'}]},
                 {'title': 'Other thing', 'matches': [{'ref': '#3', 'title': 'Other thing'}]}]
        fake = Fake({'search_index.py tasks': (0, json.dumps(issues), ''), 'search_index.py dupes': (0, json.dumps(found), '')})
        code, out, _ = run_day(['start', '--only', 'dupes'], fake)
        self.assertTrue(out.startswith('WARN dupes: 1 pair(s)'), out)
        self.assertIn('#1 and #2', out)
        self.assertEqual(fake.calls[1][2], 'Fix the login\nLogin fix\nOther thing\n')
        found = [{'title': t['title'], 'matches': [{'ref': t['ref'], 'title': t['title']}]} for t in issues]
        fake = Fake({'search_index.py tasks': (0, json.dumps(issues), ''), 'search_index.py dupes': (0, json.dumps(found), '')})
        self.assertEqual(run_day(['start', '--only', 'dupes'], fake)[0], 0)

    def test_stale_claims_counts_the_stale_blocks_only(self):
        report = ('## Waiting on you\n- #9 w\n## Stale work: in progress, no live claim\n- #1 a\n- #2 b\n'
                  '## Since last time\n- #3 c\n')
        fake = Fake({'search_index.py whats-left': (0, report, '')})
        code, out, _ = run_day(['start', '--only', 'whats-left,stale-claims'], fake)
        self.assertIn('WARN stale-claims: 2 stale item(s)', out)
        self.assertEqual(len([c for c in fake.calls if c[0].startswith('search_index.py whats-left')]), 1)
        self.assertEqual(code, 1)

    def test_worktrees_report_counts_merged_and_dirty(self):
        text = ('/a  [x]  (worktree, clean, unmerged, pushed, owner=user)\n'
                '/b  [y]  (worktree, clean, merged, pushed, owner=user)\n'
                '/c  [z]  (worktree, dirty, unmerged, pushed, owner=user)\n')
        code, out, _ = run_day(['start', '--only', 'worktrees'], Fake({'worktrees.py': (0, text, '')}))
        self.assertIn('WARN worktrees: 2 worktree(s)', out)

    def test_handoff_warns_on_open_work(self):
        fake = Fake({'git status': (0, ' M a\n', '')})
        code, out, _ = run_day(['end', '--only', 'handoff'], fake)
        self.assertTrue(out.startswith('WARN handoff: work is open (uncommitted changes)'))
        code, out, _ = run_day(['end', '--only', 'handoff'], Fake())
        self.assertEqual(status_lines(out), ['OK  handoff: no open work'])

    def test_todays_open_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'docs/agent-memory/sessions'
            folder.mkdir(parents=True)
            today = day.datetime.now().strftime('%Y-%m-%d')
            (folder / f'{today}-a.md').write_text('## Open\n- one\n- two -> #5\n\n## Done\n- x\n', encoding='utf-8')
            (folder / f'{today}-b.md').write_text('## Open\n- None\n', encoding='utf-8')
            (folder / '2020-01-01-c.md').write_text('## Open\n- old\n', encoding='utf-8')
            self.assertEqual(day.todays_open_items(Path(tmp)), 1)


if __name__ == '__main__':
    unittest.main()
