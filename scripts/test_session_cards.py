"""scripts/session_guard.py: what the other live sessions of a repository do now, plan next and have finished."""
import contextlib
import io
import json
import sqlite3
import subprocess
import time
from unittest.mock import patch

import search_index
import session_guard as sg
from test_session_guard import GuardTests as Base


class CardTests(Base):
    def setUp(self):
        super().setUp()
        self.titles = {}
        mock = patch.object(sg, 'issue_titles', lambda common, numbers: {n: self.titles[n] for n in numbers if n in self.titles})
        mock.start()
        self.addCleanup(mock.stop)

    def start(self, who, at=None):
        return self.event(who, 'SessionStart', at)

    def prompt(self, who, at=None):
        return self.event(who, 'UserPromptSubmit', at)

    def event(self, who, name, at=None):
        with patch.object(sg, 'client_pid', lambda: self.procs[who].pid):
            answer = sg.hook({'hook_event_name': name, 'session_id': f'{who * 8}-1', 'cwd': str(at or self.repo)})
        if not answer:
            return None
        self.assertEqual(answer['hookSpecificOutput']['hookEventName'], name)
        return answer['hookSpecificOutput']['additionalContext']

    def cli(self, who, folder, *args):
        out = io.StringIO()
        with patch.object(sg, 'claude_above', lambda: self.procs[who].pid if who else None), \
                patch.object(sg.Path, 'cwd', lambda: folder), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = sg.main(list(args))
        return code, out.getvalue()

    def merge(self, folder, branch, message=None):
        (folder / f'{folder.name}.txt').write_text(branch)
        self.git('add', '-A', at=folder)
        self.git('commit', '-q', '-m', 'work', at=folder)
        self.git('merge', '-q', '--no-ff', '-m', message or f"Merge branch '{branch}'", branch)

    # The card at SessionStart

    def test_the_card_of_another_live_session(self):
        done, one = self.worktree('fix/122-old'), self.worktree('feat/123-title')
        self.start('a', done)
        self.edit('a', done / 'one.py')
        self.merge(done, 'fix/122-old')
        self.edit('a', one / 'one.py')
        self.assertEqual(self.cli('a', one, 'plan', '130', '#131')[0], 0)
        self.titles = {'123': 'A title'}
        text = self.start('b')
        self.assertIn('Other live sessions in this repository:\n- feat/123-title, ', text)
        self.assertIn('last change 0 min ago\n    now:  #123 A title\n    next: #130, #131\n    done: #122\n', text)
        self.assertIn(str(one), text)   # its folder is still refused to others
        self.assertNotIn('Issues that other branches have', text)   # not named a second time
        self.assertRegex(self.start('a', one), r'^Other live sessions in this repository:\n- main, pid \d+, no change yet$')

    def test_the_card_and_status_name_the_manager(self):
        self.start('a')
        common = sg.repository(self.repo)[1]
        pid = self.procs['a'].pid
        with sg.state(common) as data:
            data['manager'] = {'pid': pid, 'start': sg.started(pid), 'name': 'app-Manager'}
        self.assertIn(f'- main, pid {pid}, manager session app-Manager, no change yet', self.start('b'))
        self.assertIn(f'Manager session: app-Manager, pid {pid}', self.cli('b', self.repo, 'status')[1])
        for broken in ({'handed_over': True}, {'name': 5}, {'start': 'x'}, {'pid': '1'}):
            with self.subTest(broken=broken):
                with sg.state(common) as data:
                    data['manager'] = {'pid': pid, 'start': sg.started(pid), 'name': 'app-Manager', **broken}
                self.assertNotIn('app-Manager', self.start('b'))
                self.assertNotIn('app-Manager', self.cli('b', self.repo, 'status')[1])

    def test_no_other_session_gives_no_output(self):
        one = self.worktree('feat/123-title')
        self.start('a', one)
        self.edit('a', one / 'one.py')
        self.assertIsNone(self.start('a', one))
        self.assertIsNone(self.prompt('a', one))

    def test_alive_is_the_process_and_not_a_recent_change(self):
        one = self.worktree('feat/123-title')
        self.edit('a', one / 'one.py')
        self.cli('a', one, 'plan', '130')
        later = time.time() + 6 * 3600
        with patch.object(sg.time, 'time', lambda: later):
            text = self.start('b')
            self.assertIn('last change 6 h ago', text)
            self.assertIn('#123', text)
            self.assertNotIn(str(one), text)   # idle and clean: the folder can be taken over
        self.end('a')
        text = self.start('b')
        self.assertNotIn('live sessions', text)
        self.assertNotIn('#130', text)
        self.assertIn('- #123: branch feat/123-title', text)   # the branch still has the issue

    def test_a_finished_issue_is_known_after_its_branch_was_deleted(self):
        for branch, message in (('fix/5-x', None), ('fix/6-y', 'Merge pull request #9 from someone/fix/6-y')):
            folder = self.worktree(branch)
            self.edit('a', folder / 'one.py')
            self.merge(folder, branch, message)
            self.git('worktree', 'remove', str(folder))
            self.git('branch', '-D', branch)
        gone = self.worktree('fix/7-z')
        self.edit('a', gone / 'one.py')
        self.git('worktree', 'remove', '--force', str(gone))
        self.git('branch', '-D', 'fix/7-z')
        text = self.start('b')
        self.assertRegex(text, r'done: (#6, #5|#5, #6)$')
        self.assertNotIn('#7', text)

    def test_done_names_the_newest_first_and_a_command_marks_it(self):
        one = self.worktree('feat/one')
        for number in ('5', '6'):
            self.cli('a', one, 'claim', number)
            self.assertEqual(self.cli('a', one, 'done', number)[0], 0)
            time.sleep(0.01)
        self.assertIn('done: #6, #5', self.start('b'))
        self.assertEqual(self.cli('b', self.side, 'claim', '5')[0], 0)   # done gives it free
        self.assertEqual(self.cli('a', one, 'done', '5')[0], 1)   # not another session's

    def test_the_text_stays_at_about_ten_lines(self):
        for number in range(6):
            name = f's{number}'
            self.procs[name] = subprocess.Popen(['sleep', '60'])
            one = self.worktree(f'feat/{number + 10}-x')
            self.edit(name, one / 'one.py')
            self.cli(name, one, 'plan', str(number + 50))
        text = self.start('b')
        self.assertLessEqual(len(text.splitlines()), 13)
        self.assertIn('- and 3 more', text)

    def test_one_claim_is_on_one_card(self):
        one = self.worktree('feat/123-title')
        self.edit('a', one / 'one.py')
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        self.start('c', one)   # such as a review that reads the same folder
        self.assertEqual(self.start('b').count('#123'), 1)

    def test_a_second_session_in_the_folder_sees_the_claims_of_its_holder(self):
        one = self.worktree('feat/42-x')
        self.edit('a', one / 'one.py')
        self.assertIn('now:  #42', self.start('b', one))
        self.cli('a', one, 'claim', '43')
        self.assertIn('claimed #43', self.prompt('b', one))
        self.end('a')
        self.assertIsNone(self.start('b', one))   # nobody else holds the branch: the claims are its own

    def test_a_claim_changed_during_the_survey_does_not_stop_the_text(self):
        one, two = self.worktree('fix/5-x'), self.worktree('fix/6-y')
        self.edit('a', one / 'one.py')
        self.edit('a', two / 'one.py')
        self.cli('a', two, 'plan', '7')
        self.merge(one, 'fix/5-x')
        real, changed = sg.claim_ended, []

        def ended(top, item, *rest):
            answer = real(top, item, *rest)
            if item['branch'] == 'fix/6-y' and not changed:
                changed.append(1)
                self.cli('a', two, 'unclaim', '6')
            return answer
        with patch.object(sg, 'claim_ended', ended):
            text = self.start('b')
        self.assertTrue(changed)
        self.assertIn('done: #5', text)
        self.assertNotIn('#6', text)

    def test_every_issue_in_work_is_named_also_beyond_the_limits(self):
        one = self.worktree('feat/one')
        numbers = [str(number) for number in range(20, 27)]
        self.start('a', one)
        self.start('b')
        self.cli('a', one, 'claim', *numbers)
        self.assertIn('claimed ' + ', '.join(f'#{number}' for number in numbers), self.prompt('b'))
        self.assertIn('now:  ' + ', '.join(f'#{number}' for number in numbers), self.start('b'))
        with patch.object(sg, 'CARD_LINES', 1):
            two = self.worktree('feat/two')
            self.procs['c'] = subprocess.Popen(['sleep', '60'])
            self.start('c', two)
            self.cli('c', two, 'claim', '30')
            self.cli('a', one, 'claim', '31')
            self.assertRegex(self.prompt('b'), r'- and 1 more: #3[01]$')
            self.assertRegex(self.start('b'), r'- and 1 more: (#30|#20, .*#31)\n')

    def test_a_record_keeps_the_newest_finished_issues(self):
        numbers = [str(number) for number in range(1, sg.DONE_KEPT + 2)]
        for number in numbers:
            self.cli('a', self.side, 'claim', number)
            self.cli('a', self.side, 'done', number)
        record = next(iter(json.loads((self.repo / '.git' / sg.STATE).read_text())['sessions'].values()))
        self.assertEqual(sorted(record['done'], key=int), numbers[1:])

    # Plans

    def test_a_plan_warns_and_never_locks(self):
        one, two = self.worktree('feat/one'), self.worktree('feat/two')
        self.cli('a', one, 'plan', '130', '131')
        code, text = self.cli('b', two, 'claim', '130')
        self.assertEqual(code, 0)
        self.assertIn('#130 is planned by', text)
        self.assertIn('feat/one', text)
        self.assertIn('claimed for feat/two: #130', text)
        self.assertNotIn('planned by', self.cli('a', one, 'claim', '131')[1])   # its own
        text = self.start('b')
        self.assertIn('now:  #131', text)
        self.assertIn('next: #130', text)   # still its plan, although b has it now

    def test_an_edit_that_claims_a_planned_issue_names_the_planner_once(self):
        two = self.worktree('fix/130-x')
        self.cli('a', self.side, 'plan', '130')
        decision, text = self.edit('b', two / 'one.py')
        self.assertEqual(decision, 'allow')
        self.assertIn('#130 is planned by', text)
        self.assertEqual(self.edit('b', two / 'two.py'), ('allow', None))

    def test_unplan_and_a_plan_of_a_taken_issue(self):
        one, two = self.worktree('feat/one'), self.worktree('feat/two')
        self.cli('a', one, 'claim', '5')
        code, text = self.cli('b', two, 'plan', '5', '6')
        self.assertEqual(code, 0)
        self.assertIn('#5: branch feat/one', text)
        self.assertIn('next: #5, #6', self.start('a'))
        self.assertEqual(self.cli('b', two, 'unplan', '5')[0], 0)
        self.assertIn('next: #6', self.start('a'))
        self.assertIn('#6', self.cli(None, one, 'status')[1])
        self.assertEqual(self.cli('b', two, 'plan')[0], 2)
        self.assertEqual(self.cli('b', two, 'plan', 'x')[0], 2)

    def test_a_plan_needs_a_session_and_the_holder_of_the_folder_is_one(self):
        self.assertEqual(self.cli(None, self.side, 'plan', '5')[0], 1)
        self.opencode('x', 'edit', {'path': str(self.side / 'one.py')})
        self.assertEqual(self.cli(None, self.side, 'plan', '5')[0], 0)
        text = self.start('b')
        self.assertIn('OpenCode session', text)
        self.assertIn('next: #5', text)

    # News

    def test_news_are_shown_once(self):
        one = self.worktree('feat/one')
        self.start('b')
        self.assertIsNone(self.prompt('b'))
        self.cli('a', one, 'claim', '5')
        self.cli('a', one, 'plan', '6')
        self.titles = {'5': 'Five'}
        text = self.prompt('b')
        self.assertIn('feat/one', text)
        self.assertIn('claimed #5 Five', text)
        self.assertIn('planned #6', text)
        self.assertIsNone(self.prompt('b'))
        self.assertIsNone(self.prompt('a', one))   # its own changes are no news
        self.cli('a', one, 'done', '5')
        self.cli('a', one, 'unplan', '6')
        text = self.prompt('b')
        self.assertIn('finished #5', text)
        self.assertIn('gave up #6', text)
        self.assertIsNone(self.prompt('b'))
        self.cli('a', one, 'claim', '7')
        self.start('b')   # the card shows it
        self.assertIsNone(self.prompt('b'))

    def test_a_merge_is_news_and_so_is_a_claim_given_free(self):
        one, two = self.worktree('fix/5-x'), self.worktree('fix/6-y')
        self.edit('a', one / 'one.py')
        self.edit('a', two / 'one.py')
        self.start('b')
        self.merge(one, 'fix/5-x')
        self.cli('a', two, 'unclaim', '6')
        text = self.prompt('b')
        self.assertIn('finished #5', text)
        self.assertIn('gave up #6', text)
        self.assertIsNone(self.prompt('b'))

    def test_what_one_gives_up_is_news_also_when_another_plans_it(self):
        one, two = self.worktree('feat/one'), self.worktree('feat/two')
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        self.cli('a', one, 'claim', '42')
        for number in ('42', '50'):
            self.cli('c', two, 'plan', number)
        self.cli('a', one, 'plan', '50')
        self.start('b')
        self.cli('a', one, 'unclaim', '42')
        self.cli('a', one, 'unplan', '50')
        text = self.prompt('b')
        self.assertRegex(text, r'- feat/one: gave up (#42, #50|#50, #42)$')
        self.assertIsNone(self.prompt('b'))
        self.cli('c', two, 'claim', '42')
        self.assertRegex(self.prompt('b'), r'- feat/two: claimed #42$')   # its plan became work: not given up
        self.cli('a', one, 'plan', '42')
        self.assertIn('feat/one: planned #42', self.prompt('b'))
        self.cli('a', one, 'unplan', '42')
        self.assertRegex(self.prompt('b'), r'- feat/one: gave up #42$')   # that c works on it was known before

    def test_who_claimed_an_issue_sees_that_another_session_holds_its_branch_now(self):
        one = self.worktree('feat/one')
        self.start('a', one)
        self.cli('a', one, 'claim', '42')
        self.edit('b', one / 'one.py')
        self.assertIn('claimed #42', self.prompt('a', one))
        self.assertIn('now:  #42', self.start('a', one))

    def test_the_end_of_a_session_and_its_successor_on_the_branch_are_no_news(self):
        one = self.worktree('fix/5-x')
        self.edit('a', one / 'one.py')
        self.start('b')
        self.end('a')
        self.assertIsNone(self.prompt('b'))
        self.procs['c'] = subprocess.Popen(['sleep', '60'])
        self.edit('c', one / 'one.py')
        self.assertIsNone(self.prompt('b'))

    def test_the_first_prompt_without_a_start_only_remembers(self):
        self.cli('a', self.side, 'claim', '5')
        self.assertIsNone(self.prompt('b'))
        self.cli('a', self.side, 'claim', '6')
        self.assertIn('claimed #6', self.prompt('b'))

    def test_a_slow_git_gives_no_wrong_news(self):
        self.cli('a', self.side, 'claim', '5')
        self.start('b')
        with patch.object(sg, 'GIT_TIME', 0.0):
            self.assertIsNone(self.prompt('b'))
        self.assertIsNone(self.prompt('b'))
        self.assertIn('#5: branch side', self.cli(None, self.repo, 'status')[1])

    def test_broken_session_records_stop_nothing(self):
        self.cli('a', self.side, 'plan', '5')
        path = self.repo / '.git' / sg.STATE
        good = json.loads(path.read_text())
        key = next(iter(good['sessions']))
        for record in (1, {}, {'pid': 'x'}, {**good['sessions'][key], 'plan': 5, 'done': [], 'at': 'x', 'shown': 3},
                       {**good['sessions'][key], 'plan': [{}, '5'], 'done': {'5': 'x', 'y': 1}, 'shown': [[1]]}):
            with self.subTest(record=record):
                path.write_text(json.dumps({**good, 'sessions': {key: record}}))
                self.start('b')
                self.prompt('b')
                self.assertEqual(self.cli('a', self.side, 'plan', '6')[0], 0)

    # A project's own register

    def cards(self, command):
        self.settings['cards_command'] = command

    def test_the_projects_own_cards_replace_those_of_the_pack(self):
        self.cli('a', self.side, 'claim', '5')
        pid = self.procs['a'].pid
        mine = {'session': 'x', 'pid': self.procs['b'].pid, 'now': [99]}
        path = self.repo.with_name('cards.json')
        card = {'session': 's-1', 'client': 'Codex', 'pid': pid, 'start': sg.started(pid), 'branch': 'feat/8',
                'now': [{'number': 8, 'title': 'Eight\nlines'}], 'next': [9], 'done': []}
        path.write_text(json.dumps([card, mine, {'session': 'bbbbbbbb-1', 'now': [98]},
                                    {'session': 'dead', 'pid': pid, 'start': '1', 'now': [97]}]))
        self.cards(f'cat {path}')
        text = self.start('b')
        self.assertIn('- feat/8, Codex', text)
        self.assertIn('now:  #8 Eight lines\n    next: #9\n', text)
        for absent in ('#5', '#97', '#98', '#99', 'done:'):
            self.assertNotIn(absent, text)
        self.assertIsNone(self.prompt('b'))
        path.write_text(json.dumps([{**card, 'now': [9], 'next': [], 'done': [8]}]))
        text = self.prompt('b')
        self.assertIn('claimed #9', text)
        self.assertIn('finished #8', text)
        self.assertIsNone(self.prompt('b'))
        path.write_text('[]')
        self.assertIsNone(self.prompt('b'))
        self.assertIsNone(self.start('b'))

    def test_a_failing_invalid_or_hanging_cards_command_falls_back(self):
        self.edit('a', self.side / 'one.py')
        self.cli('a', self.side, 'claim', '5')
        for command in ('exit 3', 'echo nonsense', 'echo {}', "echo '[5]'", """echo '[{"now": ["x"]}]'""",
                        """echo '[{"session": "s", "now": [true]}]'""", """echo '[{"session": "s", "pid": "7"}]'""",
                        """echo '[{"session": "s", "now": false}]'""", """echo '[{"session": "s", "done": ""}]'""",
                        """echo '[{"session": "s", "now": [{"number": 8, "title": 8}]}]'""",
                        'sleep 30; echo "[]"'):
            with self.subTest(command=command), patch.object(sg, 'CARDS_TIME', 0.5):
                self.cards(command)
                begun = time.monotonic()
                text = self.start('b')
                self.assertLess(time.monotonic() - begun, 5)
                self.assertIn(f'- {self.side}: branch side, pid', text)   # today's text
                self.assertIn('- #5: branch side', text)
                self.assertIsNone(self.prompt('b'))

    def test_a_hanging_cards_command_does_not_slow_every_message(self):
        self.cards('sleep 30; echo "[]"')
        with patch.object(sg, 'CARDS_TIME', 0.5):
            self.start('b')
            begun = time.monotonic()
            self.assertIsNone(self.prompt('b'))
            self.assertLess(time.monotonic() - begun, 0.4)

    def test_the_setting_is_a_string(self):
        self.assertEqual(sg.guard_settings({'sessions': {'cards_command': 'x'}})['cards_command'], 'x')
        for wrong in (5, None, ['x']):
            with self.assertRaisesRegex(ValueError, 'cards_command'):
                sg.guard_settings({'sessions': {'cards_command': wrong}})


class TitleTests(Base):
    def test_titles_come_from_the_local_index_only(self):
        common = sg.repository(self.repo)[1]
        with patch.dict('os.environ', XDG_CACHE_HOME=self.tmp.name):
            self.assertEqual(sg.issue_titles(common, ['5']), {})
            path = search_index.index_path(self.repo)
            self.assertFalse(path.exists())   # reading makes no index
            path.parent.mkdir(parents=True)
            with contextlib.closing(sqlite3.connect(path)) as con:
                con.executescript(search_index.SCHEMA_SQL)
                con.execute(f'pragma user_version = {search_index.SCHEMA}')
                con.execute("insert into issue (ref, number, kind, title) values ('#5', 5, 'issue', ?)", ('Five\n' + 'x' * 200,))
                con.commit()
            found = sg.issue_titles(common, ['5', '6'])
        self.assertEqual(list(found), ['5'])
        self.assertTrue(found['5'].startswith('Five x'))
        self.assertLessEqual(len(found['5']), sg.TITLE_MAX)


for inherited in [name for name in dir(Base) if name.startswith('test_')]:   # only the helpers are wanted here
    for case in (CardTests, TitleTests):
        setattr(case, inherited, None)
del Base
