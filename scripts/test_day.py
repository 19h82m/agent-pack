"""Tests for scripts/day.py: the step lists, one status line per step, destructive steps and config validation."""
import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import day
import search_index
import worktrees


class Fake:
    """A runner that answers by the script name and arguments in the argv, and records every call."""

    def __init__(self, answers=None):
        self.answers = answers or {}
        self.calls = []
        self.argvs = []

    def __call__(self, argv, cwd, timeout, stdin=None):
        self.argvs.append(list(argv))
        argv = list(argv)
        if '--root' in argv:  # day.py names the project root for every script; the key leaves it out
            del argv[argv.index('--root'):argv.index('--root') + 2]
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


def real_block(title, lines, full=False):
    """What search_index.block prints (the whats-left blocks), not a copy of its format."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        search_index.block(title, lines, full)
    return out.getvalue()


def stale_row(number, status='In progress'):
    return {'ref': f'#{number}', 'fields': [{'field': 'Status', 'value': status}], 'labels': ['bug'],
            'updated': '2026-11-01T10:00:00Z', 'title': f'Task {number}'}


def worktree_line(path, branch, **state):
    """What worktrees.py prints for one worktree (its describe())."""
    item = {'path': path, 'kind': 'worktree', 'branch': branch, 'clean': True, 'merged': False, 'pushed': True,
            'owner': 'user', 'gone': False, 'held': False, **state}
    return worktrees.describe(item)


def held_rows(*rows):
    """The held lines of sessions.py outbox send for rows (ref, action, note), from search_index's own printer."""
    con = sqlite3.connect(':memory:')
    con.row_factory = sqlite3.Row
    con.execute(search_index.OUTBOX_SQL)
    for ref, action, note in rows:
        con.execute("insert into outbox (ref, action, queued_at, status, note) values (?, ?, 'now', 'held', ?)",
                    (ref, action, note))
    return '\n'.join(search_index.held_lines(con)) + '\n'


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

    def test_a_lookup_without_the_pinned_family_is_a_skip(self):
        for page, env in (('<html>moved</html>', {}), (json.dumps({'data': []}), {'ANTHROPIC_API_KEY': 'k'})):
            code, out, _ = run_day(['start', '--only', 'models'], Fake(), files={'agent-pack.json': pack('claude-opus-5-5')},
                                   fetch=lambda url, headers, page=page: page, env=env)
            self.assertEqual(code, 0)
            self.assertTrue(out.startswith('SKIP models: newest Claude models not read (ValueError: no model ID'), out)
        files = {'agent-pack.json': pack('claude-opus-5-5'), 'agents.json': {'clients': {'claude': {'model': 'claude-sonnet-5-5'}}}}
        for newest, code_wanted, start in (('claude-sonnet-5-5', 0, 'SKIP models: no newest model found for 1 of 2 pinned'),
                                           ('claude-sonnet-5-6', 1, 'WARN models: 1 pinned model(s) behind:')):
            code, out, _ = run_day(['start', '--only', 'models'], Fake(), files=files, fetch=lambda url, headers, newest=newest: newest)
            self.assertEqual(code, code_wanted, out)
            self.assertTrue(out.startswith(start), out)
            self.assertIn('  config/agent-pack.json ap-reviewer claude-opus-5-5: no claude-opus model in the list', out)
            self.assertIn('  codex: gpt-6.2-sol', out)

    def test_client_listing_is_compared_when_it_exists(self):
        fake = Fake({'codex debug models': (0, json.dumps({'models': [{'slug': 'gpt-6.3-astra'}]}), '')})
        _, out, _ = run_day(['start', '--only', 'models'], fake, files={'agent-pack.json': pack('opus')},
                            fetch=lambda url, headers: '')
        self.assertIn("  codex: gpt-6.2-sol (not in the client's model list)", out)


    def test_a_date_suffix_is_not_a_minor_version(self):
        page = lambda url, headers: 'claude-sonnet-4-5'  # noqa: E731
        code, out, _ = run_day(['start', '--only', 'models'], Fake(), files={'agent-pack.json': pack('claude-sonnet-4-20250514')},
                               fetch=page)
        self.assertEqual(code, 1)  # 4 (no minor) is behind 4-5; read as 4-20 it would look newer
        self.assertIn('claude-sonnet-4-20250514 -> claude-sonnet-4-5', out)
        code, out, _ = run_day(['start', '--only', 'models'], Fake(), files={'agent-pack.json': pack('claude-sonnet-4-5-20250929')},
                               fetch=page)
        self.assertEqual(code, 0, out)

    def test_the_models_api_paging_is_capped_and_stops_on_a_repeated_cursor(self):
        seen = []

        def endless(url, headers):
            seen.append(url)
            return json.dumps({'data': [], 'has_more': True, 'last_id': f'id-{len(seen)}'})
        run_day(['start', '--only', 'models'], Fake(), files={'agent-pack.json': pack('claude-opus-5-5')}, fetch=endless,
                env={'ANTHROPIC_API_KEY': 'k'})
        self.assertEqual(len(seen), day.PAGES)
        seen.clear()
        run_day(['start', '--only', 'models'], Fake(), files={'agent-pack.json': pack('claude-opus-5-5')},
                fetch=lambda url, headers: seen.append(url) or json.dumps({'data': [], 'has_more': True, 'last_id': 'same'}),
                env={'ANTHROPIC_API_KEY': 'k'})
        self.assertEqual(len(seen), 2)

    def test_a_models_page_without_a_cursor_ends_the_paging(self):
        seen = []
        _, out, _ = run_day(['start', '--only', 'models'], Fake(), files={'agent-pack.json': pack('claude-opus-5-5')},
                            fetch=lambda url, headers: seen.append(url) or json.dumps({'data': [], 'has_more': True}),
                            env={'ANTHROPIC_API_KEY': 'test-key'})
        self.assertEqual(len(seen), 1)
        self.assertNotIn('crashed', out)  # it ends the paging, it does not fail on the missing cursor

    def test_the_opencode_sentinel_is_not_compared_with_the_model_list(self):
        fake = Fake({'opencode models': (0, 'opencode/free-one\n', '')})
        files = {'agents.json': {'clients': {'opencode': {'model': 'auto-free'}}}, 'agent-pack.json': pack('opus')}
        _, out, _ = run_day(['start', '--only', 'models'], fake, files=files, fetch=lambda url, headers: '')
        self.assertNotIn('auto-free', out)
        self.assertNotIn('opencode models', [c[0] for c in fake.calls])


class DayTests(unittest.TestCase):
    def test_default_lists(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual([s['name'] for s in day.parse_config(Path(tmp), 'start')],
                             ['sync', 'whats-left', 'dupes', 'stale-claims', 'worktrees', 'models'])
            self.assertEqual([s['name'] for s in day.parse_config(Path(tmp), 'end')],
                             ['outbox', 'worktrees --clean', 'archive-handoffs', 'handoff'])

    def test_one_line_per_step_with_status(self):
        fake = Fake({'search_index.py index': (0, '# Synced: sessions 3 read again.\n# Index: /i/index.db (9 documents).\n'
                                                  '# Tracker: github, synced now (3 updated items).\n', ''),
                     'search_index.py whats-left': (0, real_block('Waiting on you', [search_index.task_line(stale_row(1))]), '')})
        code, out, _ = run_day(['start', '--only', 'sync,whats-left'], fake)
        lines = status_lines(out)
        self.assertEqual(lines[0], 'OK  sync: Tracker: github, synced now (3 updated items).')
        self.assertTrue(lines[1].startswith('OK  whats-left: 1 block'))
        self.assertIn('  ## Waiting on you (1)', out)
        self.assertIn('--no-save', ' '.join(fake.argvs[1]))  # the snapshot of a later /ap-whats-left stays
        self.assertTrue(all('--root' in argv for argv in fake.argvs))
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

    def gc_fake(self, *paths):
        dry = f'gc dry-run: {len(paths)} removable worktree(s); pass --yes to remove:\n' + ''.join(f'  {p}\n' for p in paths)
        return Fake({'worktrees.py --gc --yes': (0, ''.join(f'removed: {p}\n' for p in paths), ''),
                     'worktrees.py --gc': (0, dry, '')})

    def test_worktrees_clean_needs_the_id_of_the_list_the_user_saw(self):
        fake = self.gc_fake('/a', '/b')
        code, out, _ = run_day(['end', '--only', 'worktrees --clean'], fake)
        first = status_lines(out)[0]
        self.assertTrue(first.startswith('SKIP worktrees --clean: would remove 2 (list ID '), first)
        self.assertIn('--only "worktrees --clean" --yes --expect ', first)
        shown = first.split('--expect ')[1].rstrip(')')
        self.assertRegex(shown, r'^[0-9a-f]{8}$')
        self.assertIn('  /a', out)
        self.assertEqual((code, [c[0] for c in fake.calls]), (0, ['worktrees.py --gc']))
        for args in (['--yes'], ['--yes', '--expect', 'deadbeef']):  # no ID, or the ID of another list: nothing changes
            fake.calls.clear()
            code, out, _ = run_day(['end', '--only', 'worktrees --clean', *args], fake)
            self.assertTrue(status_lines(out)[0].startswith('SKIP worktrees --clean: would remove 2'), out)
            self.assertIn(shown, out)  # the list as it is now, with its ID
            self.assertEqual([c[0] for c in fake.calls], ['worktrees.py --gc'])
        fake.calls.clear()
        code, out, _ = run_day(['end', '--only', 'worktrees --clean', '--yes', '--expect', shown], fake)
        self.assertEqual(status_lines(out), ['OK  worktrees --clean: removed 2'])
        self.assertEqual([c[0] for c in fake.calls], ['worktrees.py --gc', 'worktrees.py --gc --yes --expect ' + shown])
        self.assertEqual(fake.argvs[-1][-2:], ['--expect', shown])  # the applying command validates the list itself

    def test_a_worktree_that_gc_keeps_is_named_with_its_reason(self):
        dry = self.gc_fake('/a', '/b').answers['worktrees.py --gc']
        shown = status_lines(run_day(['end', '--only', 'worktrees --clean'], self.gc_fake('/a', '/b'))[1])[0]
        shown = shown.split('--expect ')[1].rstrip(')')
        fake = Fake({'worktrees.py --gc --yes': (0, 'removed: /a\nkept: /b (held)\n', ''), 'worktrees.py --gc': dry})
        code, out, _ = run_day(['end', '--only', 'worktrees --clean', '--yes', '--expect', shown], fake)
        self.assertEqual((code, status_lines(out)), (0, ['OK  worktrees --clean: removed 1, kept 1']))
        self.assertIn('  kept: /b (held)', out)

    def test_a_failed_dry_run_or_apply_of_a_destructive_step_is_a_warn(self):
        shown = status_lines(run_day(['end', '--only', 'worktrees --clean'], self.gc_fake('/a'))[1])[0].split('--expect ')[1].rstrip(')')
        fake = Fake({'worktrees.py --gc --yes': (1, '', 'boom\n'), 'worktrees.py --gc': (0, self.gc_fake('/a').answers['worktrees.py --gc'][1], '')})
        code, out, _ = run_day(['end', '--only', 'worktrees --clean', '--yes', '--expect', shown], fake)
        self.assertEqual((code, status_lines(out)[0][:5]), (1, 'WARN '))
        fake = Fake({'worktrees.py --gc --yes': (1, 'kept: /b (held)\n', 'boom\n'), 'worktrees.py --gc': fake.answers['worktrees.py --gc']})
        code, out, _ = run_day(['end', '--only', 'worktrees --clean', '--yes', '--expect', shown], fake)
        self.assertEqual((code, status_lines(out)[0][:5]), (1, 'WARN '))
        self.assertIn('  kept: /b (held)', out)   # a later failure does not hide what was kept and why
        fake = Fake({'worktrees.py --gc': (1, '', 'boom\n')})
        code, out, _ = run_day(['end', '--only', 'worktrees --clean', '--yes', '--expect', shown], fake)
        self.assertEqual((code, status_lines(out)[0][:5], [c[0] for c in fake.calls]), (1, 'WARN ', ['worktrees.py --gc']))

    def test_a_list_that_changed_since_the_user_saw_it_is_not_removed(self):
        shown = status_lines(run_day(['end', '--only', 'worktrees --clean'], self.gc_fake('/a'))[1])[0].split('--expect ')[1].rstrip(')')
        fake = self.gc_fake('/a', '/new')
        code, out, _ = run_day(['end', '--only', 'worktrees --clean', '--yes', '--expect', shown], fake)
        self.assertIn('the list changed', out)
        self.assertIn('  /new', out)
        self.assertEqual([c[0] for c in fake.calls], ['worktrees.py --gc'])

    def test_yes_needs_one_named_step_and_expect_goes_with_it(self):
        for args in (['--yes'], ['--yes', '--only', 'worktrees --clean,archive-handoffs'],
                     ['--yes', '--only', 'outbox'], ['--yes', '--only', 'outbox,worktrees --clean'],
                     ['--yes', '--expect', 'abcd1234', '--only', 'outbox'],
                     ['--expect', 'abcd1234', '--only', 'outbox'], ['--expect', 'abcd1234']):
            fake = Fake()
            code, out, err = run_day(['end', *args], fake)
            self.assertEqual((code, out, fake.calls), (2, '', []), args)
            self.assertIn('day:', err)

    def archive_dry_run(self, *files):
        """What `sessions.py archive` prints, from sessions.print_archive itself."""
        moves = [({'file': name}, 'finished') for name in files]
        out = io.StringIO()
        with patch('sessions.archivable', return_value=(moves, [({'file': 'kept.md'}, 'open items')])), \
                contextlib.redirect_stdout(out):
            day.sessions.print_archive(Path('/nonexistent'), False, '2026-12-22')
        return out.getvalue()

    def test_archive_shows_every_would_move_line_and_needs_the_id(self):
        dry = self.archive_dry_run('a.md', 'b.md')
        fake = Fake({'sessions.py archive --apply': (0, 'moved a.md: finished\nmoved b.md: finished\n# 2 handoff(s) moved.\n', ''),
                     'sessions.py archive': (0, dry, '')})
        code, out, _ = run_day(['end', '--only', 'archive-handoffs'], fake)
        self.assertTrue(out.startswith('SKIP archive-handoffs: would move 2 handoff(s)'))
        self.assertIn('  would move a.md: finished', out)  # the first line is not dropped
        self.assertIn('  would move b.md: finished', out)
        self.assertNotIn('# 2 handoff(s) to move', out.split('\n', 1)[1])  # nor is the footer listed
        shown = status_lines(out)[0].split('--expect ')[1].rstrip(')')
        self.assertEqual([c[0] for c in fake.calls], ['sessions.py archive'])
        fake.calls.clear()
        code, out, _ = run_day(['end', '--only', 'archive-handoffs', '--yes'], fake)
        self.assertTrue(out.startswith('SKIP archive-handoffs'))
        self.assertEqual([c[0] for c in fake.calls], ['sessions.py archive'])
        fake.calls.clear()
        code, out, _ = run_day(['end', '--only', 'archive-handoffs', '--yes', '--expect', shown], fake)
        self.assertTrue(out.startswith('OK  archive-handoffs: # 2 handoff(s) moved.'))
        self.assertEqual([c[0] for c in fake.calls], ['sessions.py archive', 'sessions.py archive --apply --expect ' + shown])
        for failing in ({'sessions.py archive --apply': (1, '', 'boom\n'), 'sessions.py archive': (0, dry, '')},
                        {'sessions.py archive': (1, '', 'boom\n')}):
            fake = Fake(failing)
            code, out, _ = run_day(['end', '--only', 'archive-handoffs', '--yes', '--expect', shown], fake)
            self.assertEqual((code, status_lines(out)[0][:5]), (1, 'WARN '))
        self.assertEqual([c[0] for c in fake.calls], ['sessions.py archive'])  # a failed dry run: no applying call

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
        code, out, _ = run_day(['end', '--only', 'outbox'], Fake({'sessions.py outbox send': (0, 'sent 2: #7 comment\n', '')}))
        self.assertEqual(status_lines(out), ['OK  outbox: sent 2: #7 comment'])

    def test_outbox_with_held_rows_warns_and_shows_every_line(self):
        held = held_rows(('#7', 'comment', '#7 changed on the tracker since it was queued'), ('#9', 'close', 'x'))
        code, out, _ = run_day(['end', '--only', 'outbox'], Fake({'sessions.py outbox send': (0, held, '')}))
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith('WARN outbox: 2 write(s) held for the user'), out)
        self.assertIn('  held 1: #7 comment: #7 changed on the tracker', out)
        self.assertIn('  held 2: #9 close: x', out)

    def test_outbox_without_a_tracker_is_a_skip(self):
        out_text = '# Outbox: no tracker in this project; nothing to send.\n'
        code, out, _ = run_day(['end', '--only', 'outbox'], Fake({'sessions.py outbox send': (0, out_text, '')}))
        self.assertEqual((code, status_lines(out)), (0, ['SKIP outbox: no tracker in this project, nothing to send']))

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
        # whats-left's own format: lines of a block start with the ref, no "- ", and block() ends with "… N more".
        stale = [search_index.task_line(stale_row(n), f'{n} days') for n in range(1, 13)]
        report = (real_block('Waiting on you', [search_index.task_line(stale_row(9))])
                  + real_block('Stale work: in progress, no live claim, no update for 14 days or more', stale)
                  + real_block('Stale work: Unverified in two or more handoffs', ['- 2 handoffs (newest a.md): x'])
                  + '## Since last time (2026-12-01)\n#3 c\n')
        fake = Fake({'search_index.py whats-left': (0, report, '')})
        code, out, _ = run_day(['start', '--only', 'whats-left,stale-claims'], fake)
        self.assertIn('WARN stale-claims: 11 stale item(s)', out)  # 10 shown + 1 handoff line; "… 2 more" is not an item
        self.assertEqual(len([c for c in fake.calls if c[0].startswith('search_index.py whats-left')]), 1)
        self.assertEqual(code, 1)
        report = real_block('Waiting on you', [search_index.task_line(stale_row(9))])
        code, out, _ = run_day(['start', '--only', 'stale-claims'], Fake({'search_index.py whats-left': (0, report, '')}))
        self.assertIn('OK  stale-claims: no stale work', out)

    def test_worktrees_report_counts_merged_gone_and_dirty_by_field(self):
        text = '\n'.join([worktree_line('/a', 'x'), worktree_line('/b', 'y', merged=True),
                          worktree_line('/c', 'z', clean=False), worktree_line('/d', 'w', gone=True),
                          worktree_line('/e', 'fix-merged-x'), worktree_line('/f', 'dirty-branch', held=True)]) + '\n'
        code, out, _ = run_day(['start', '--only', 'worktrees'], Fake({'worktrees.py': (0, text, '')}))
        self.assertIn('WARN worktrees: 3 worktree(s)', out)  # not /e (a branch named merged) and not /f (a branch named dirty)
        self.assertIn('  /d  [w]  (worktree, clean, unmerged, pushed, owner=user, upstream-gone)', out)
        self.assertNotIn('/e', out)
        code, out, _ = run_day(['start', '--only', 'worktrees'],
                               Fake({'worktrees.py': (0, worktree_line('/e', 'fix-merged-x') + '\n', '')}))
        self.assertEqual(status_lines(out)[0][:3], 'OK ')

    def test_handoff_warns_on_open_work(self):
        fake = Fake({'git status': (0, ' M a\n', '')})
        code, out, _ = run_day(['end', '--only', 'handoff'], fake)
        self.assertTrue(out.startswith('WARN handoff: work is open (uncommitted changes)'))
        code, out, _ = run_day(['end', '--only', 'handoff'], Fake())
        self.assertEqual(status_lines(out), ['OK  handoff: no open work'])

    def test_handoff_names_a_git_command_that_failed(self):
        for command in ('git status', 'git rev-list'):
            code, out, _ = run_day(['end', '--only', 'handoff'], Fake({command: (128, '', 'fatal: bad index\n')}))
            self.assertEqual(code, 1)
            self.assertEqual(status_lines(out), [f'WARN handoff: open work not known: {command} failed (exit 128): fatal: bad index'])
        fake = Fake({'git status': (0, ' M a\n', ''), 'git rev-list': (128, '', 'fatal: x\n')})
        _, out, _ = run_day(['end', '--only', 'handoff'], fake)
        self.assertTrue(out.startswith('WARN handoff: work is open (uncommitted changes, git rev-list failed (exit 128): fatal: x)'), out)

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
