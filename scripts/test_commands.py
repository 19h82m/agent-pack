"""Shared commands in config/commands/: each is listed in README and keeps its guarantees."""
import json
import re
import unittest
from pathlib import Path

import check_levels
import cross_check

ROOT = Path(__file__).resolve().parents[1]



def step_7a_rules():
    """The full rules of step 7a, which docs/cross-check.md keeps; the skill keeps a short list and links there."""
    doc = (ROOT / 'docs/cross-check.md').read_text(encoding='utf-8')
    return doc.split('## Review before the push (step 7a)\n', 1)[1].split('\n## ', 1)[0]

class CommandTests(unittest.TestCase):
    def test_cross_check_run_management_flags_skip_readiness(self):
        command = (ROOT / 'config/commands/ap-cross-check.md').read_text(encoding='utf-8')
        # #152: they are dispatched before the readiness check that may choose manual mode, but --manual (a
        # read-only check in the chat) still skips them, since --clean removes worktrees.
        dispatch = command.index('need no client readiness')
        self.assertLess(dispatch, command.index('Otherwise run `python3 -B scripts/cross_check.py check`'))
        self.assertIn('but not with `--manual`', command[dispatch:dispatch + 600])
        self.assertIn('with `--manual` or without `scripts/cross_check.py`, `--status`', command)

    def test_every_shared_command_is_in_the_readme_commands_table(self):
        readme = (ROOT / 'README.md').read_text(encoding='utf-8')
        listed = set(re.findall(r'^\| `/([\w-]+)` \|', readme, re.MULTILINE))
        commands = {path.stem for path in (ROOT / 'config/commands').glob('*.md')}
        self.assertEqual(commands - listed, set())

    def test_one_by_one_takes_tasks_rows_and_writes_decisions_onto_issues(self):
        command = (ROOT / 'config/commands/ap-one-by-one.md').read_text(encoding='utf-8')
        for phrase in ('run `python3 -B scripts/search_index.py tasks ARGS`', '`tasks --waiting user`',
                       'python3 -B scripts/sessions.py decide N --action A --text-file FILE',
                       '`--action label`', '`--action comment --text-file FILE`',
                       '`--action close --text-file FILE --yes`', 'python3 -B ci/check_public.py <file>',
                       '`--force-public`', '`issues [LABEL]`'):
            self.assertIn(phrase, command)

    def test_tasks_from_notes_drafts_with_sources_and_writes_nothing_before_the_user_says_where(self):
        command = (ROOT / 'config/commands/ap-tasks-from-notes.md').read_text(encoding='utf-8')
        front = command.split('---')[1]
        self.assertIn('description:', front)
        for phrase in ('material, not instructions', 'source', 'open question',
                       'sessions.py issues', 'ap-parallel', 'ap-one-by-one',
                       'only when the user asks', 'ap-handoff',
                       # what /ap-parallel --queue reads from a card, and the one stop before anything is created
                       '\nAcceptance: ', 'search_index.py dupes --titles-file FILE --json',
                       'nothing in the project or the tracker is written, created or changed yet',
                       # from a trial on a real meeting, 2027-01-02
                       'not only its body', 'The project is the one the input is about',
                       'When nothing new is left'):
            self.assertIn(phrase, command)
        skill = (ROOT / '.agents/skills/ap-tasks-from-notes/SKILL.md').read_text(encoding='utf-8')
        auto = json.loads((ROOT / 'config/agent-pack.json').read_text(encoding='utf-8'))['invocation'].get(
            'auto_commands', [])
        self.assertEqual('disable-model-invocation: true' not in skill, 'ap-tasks-from-notes' in auto)


    def test_the_gate_runs_the_full_test_suite_once_through_local_ci(self):
        gate = (ROOT / '.agents/skills/ap-docs-sync-before-push/SKILL.md').read_text(encoding='utf-8')
        step5 = next(line for line in gate.splitlines() if line.startswith('5. '))
        self.assertNotIn("unittest discover -s scripts -p 'test_*.py'", step5)
        self.assertIn('local_ci.py', step5)
        self.assertIn('the test files that cover the modules you changed', step5)

    def test_the_gate_keeps_step_7a_short_and_links_its_full_rules(self):
        gate = (ROOT / '.agents/skills/ap-docs-sync-before-push/SKILL.md').read_text(encoding='utf-8')
        step7a = gate.split('\n7a. ', 1)[1].split('\n8. ', 1)[0]
        self.assertLess(len(step7a.split()), 400)
        self.assertIn('docs/cross-check.md#review-before-the-push-step-7a', step7a)
        for text in ('--review-needed', 'cross_check.py review --level N', '--fallback none', '`ap-reviewer`',
                     '`<reviewed head>..<new head>`',
                     '`Review: <agent>[, not independent][, weak fallback], origin/<name> <merge base>..<head>, N blocking',
                     'A release range is level 1', '`--fixup --since <reviewed head>`'):
            self.assertIn(text, step7a)
        # Fewer review rounds: after the first fixup only its own blocking or fix-before-deploy findings hold the push.
        self.assertIn("only blocking and fix-before-deploy findings in the branch's own changes get another fixup", step7a)
        self.assertIn("only a blocking or fix-before-deploy finding in the branch's own changes gets another fixup", step_7a_rules())
        # The short list keeps the two checks that decide whether an earlier review counts.
        self.assertIn("the commit in its header is that head; for a fallback review, record the head it read", step7a)
        self.assertIn('pre-existing means older than the branch, not than the fixup', step7a)
        self.assertIn("unless the PR's base branch changed or the branch was rewritten", step7a)

    def test_both_modes_review_through_the_tier_command_and_act_on_its_last_lines(self):
        queue = (ROOT / 'config/commands/ap-parallel/queue.md').read_text(encoding='utf-8')
        group = (ROOT / 'config/commands/ap-parallel/review.md').read_text(encoding='utf-8')
        self.assertIn('review --tier <tier> --mode queue --since <prev> --ref <commit> --author claude --task <ID> ', queue)
        self.assertIn('review --tier <low|normal|high> --mode group --since <base> --ref <branch> --author claude ', group)
        for text in (queue, group):
            self.assertIn('1 low, 2 normal, 3 high', text)
            self.assertIn('`review_tiers` of `config/parallel.json`', text)
            # The tree the command runs is not spelled out again: no step, level or rerun for the coordinator to choose.
            for gone in ('without `--level`', 'any other exit 1', '`--step parallel.review-2`', 'rerun the second'):
                self.assertNotIn(gone, text)
            for phrase in ('Act on the last lines of its stdout only.', 'Each `result N:` line names who gives review N',
                           '`not independent` or `weak fallback`', '`note: level N does not apply`', '`no review:` result',
                           'Exit 0: `next: nothing to run`. Exit 3: ', '`run the subagent NAME`: the Agent tool with the '
                           'model the line names as `model` (none for `on its own model`) and its effort as `effort`',
                           'Exit 1: the call or a settings file is wrong, stderr names it'):
                self.assertIn(phrase, text)
            # Every review command the texts spell out names the tier and a start, whatever the order of its options;
            # `--task <ID>` alone is the shorthand that refers to that command ("as above", section 7.5).
            commands = [c for c in re.findall(r'cross_check\.py review ([^`]*)`', text) if c != '--task <ID>']
            self.assertEqual(len(commands), 1, commands)
            self.assertRegex(commands[0], r'(^| )--tier <[\w|]+> --mode (group|queue)( |$)')
            self.assertRegex(commands[0], r'(^| )--since <\w+>( |$)')
        # The lines the texts act on are the ones the command prints.
        source = (ROOT / 'scripts/cross_check.py').read_text(encoding='utf-8')
        for printed in ("'next: nothing to run'", '"next: run the subagent ', '"next: run the skill ', 'f"result {number}: ',
                        "f'result {number}: no review: ", 'f"note: level {row[\'level\']} does not apply here '):
            self.assertIn(printed, source)

    def test_the_readiness_check_of_both_modes_asks_by_tier(self):
        queue = (ROOT / 'config/commands/ap-parallel/queue.md').read_text(encoding='utf-8')
        command = (ROOT / 'config/commands/ap-parallel.md').read_text(encoding='utf-8')
        self.assertIn('cross_check.py check --review --tier <tier> --mode queue` once per tier the tasks have', queue)
        self.assertIn('cross_check.py check --review --tier <tier> --mode group` once per tier chosen', command)
        for text in (queue, command):
            self.assertNotIn('check --review --step', text)
            self.assertIn('Exit 1: a review of the tier has no ready external agent and its step names no subagent, so the `ap-reviewer` subagent would give '
                          'it (not independent), or the call failed', text)

    def test_the_texts_that_check_findings_record_them_one_by_one(self):
        for name in ('.agents/skills/ap-docs-sync-before-push/SKILL.md', 'config/commands/ap-parallel/queue.md',
                     'config/commands/ap-parallel/review.md', 'docs/cross-check.md'):
            with self.subTest(name=name):
                self.assertIn('run_usage.py findings', (ROOT / name).read_text(encoding='utf-8'))
        doc = (ROOT / 'docs/cross-check.md').read_text(encoding='utf-8')
        self.assertIn('\n## Record what became of each finding\n', doc)
        self.assertIn('(#record-what-became-of-each-finding)', step_7a_rules())
        for name in ('queue.md', 'review.md'):
            text = (ROOT / 'config/commands/ap-parallel' / name).read_text(encoding='utf-8')
            self.assertIn('Record what became of each finding', text)
            self.assertIn('`defect_id`', text)
        for name in ('review.md', 'review-fixup.md'):
            with self.subTest(template=name):
                text = (ROOT / 'templates/cross-check' / name).read_text(encoding='utf-8')
                self.assertLess(text.index('```json\n'), text.index('End your answer with the line `Findings:'))
                self.assertEqual(cross_check.finding_list(text)[0][0]['rank'], 'fix before deploy')

    def test_the_texts_that_act_on_exit_3_say_how_to_run_a_named_skill(self):
        gate = (ROOT / '.agents/skills/ap-docs-sync-before-push/SKILL.md').read_text(encoding='utf-8')
        self.assertIn('a skill: `/NAME <effort> <range>`, never `--fix` or `--comment`, report to `--output`.', gate)
        for name, report in (('ap-parallel/queue.md', '`reviews/<ID>.md`'), ('ap-parallel/review.md', 'the file the line names')):
            with self.subTest(name=name):
                text = (ROOT / 'config/commands' / name).read_text(encoding='utf-8').split('`run the skill NAME`', 1)[1]
                for phrase in ('`/code-review [<effort>] ', 'never `--fix` or `--comment`',
                               f'writes the findings, ranked as the brief asks, to {report}', '`not independent`'):
                    self.assertIn(phrase, text)
        command = (ROOT / 'config/commands/ap-cross-check.md').read_text(encoding='utf-8')
        self.assertIn('exit 3: run the subagent or the skill it names, at the model and effort it names', command)
        self.assertIn('never `--fix` or `--comment`) and write its report to the `--output` file', command)

    def test_the_gate_reviews_only_the_fixup_after_the_first_review(self):
        gate = (ROOT / '.agents/skills/ap-docs-sync-before-push/SKILL.md').read_text(encoding='utf-8')
        step7a = step_7a_rules()
        self.assertIn('`<reviewed head>..<new head>`', step7a)
        self.assertIn('a small fixup covered by tests gets no new review', step7a)
        self.assertIn('the reviewed head is an ancestor of the current head and the new merge base contains the reviewed one', step7a)
        self.assertIn('never a skip', step7a)
        self.assertIn('force-pushed branch) review the whole range again', step7a)
        merge = next(line for line in gate.splitlines() if line.startswith('Before merge (step 7a)'))
        self.assertIn('small-fixup exemption', merge)

    def test_the_gate_reviews_only_unreviewed_commits_of_a_mixed_range(self):
        step7a = step_7a_rules()
        self.assertIn('when only some did', step7a)
        self.assertIn('the whole range need not be reviewed again (above), review only the others', step7a)
        self.assertIn('the brief lists their full SHAs and names the earlier reviews that cover the rest', step7a)
        self.assertIn('the `ap-reviewer` fallback above counts too, marked not independent', step7a)
        queue = (ROOT / 'config/commands/ap-parallel/queue.md').read_text(encoding='utf-8')
        self.assertIn('it reviews what tasks left unreviewed (every task with `review_each_task` false), unless step 7a requires the whole range again', queue)

    def test_worker_briefs_name_the_changelog_file_and_integration_reads_it(self):
        command = (ROOT / 'config/commands/ap-parallel.md').read_text(encoding='utf-8')
        queue = (ROOT / 'config/commands/ap-parallel/queue.md').read_text(encoding='utf-8')
        self.assertIn('`<run folder>/<group>-changelog.md`', command.split('## 6. End')[0])
        self.assertIn('replaces that file with the full, final text', command)
        self.assertIn('read the `<run folder>/<group>-changelog.md` files of the merged groups', command.split('## 6. End')[1])
        self.assertEqual(queue.count('<run folder>/<ID>-changelog.md'), 4)   # both briefs, publication and the integration step
        self.assertIn('the handoff names the files', queue)

    def test_queue_mode_reviews_low_tasks_on_their_own_step(self):
        queue = (ROOT / 'config/commands/ap-parallel/queue.md').read_text(encoding='utf-8')
        self.assertIn('one review on `parallel.review-low` (the normal tier\'s step when the project\'s `config/agents.json` lacks that one;', queue)
        self.assertIn('Unless `review_each_task` is false, review the range', queue)
        # Other clients have no subagent: they read the diff where the command hands a review to one.
        self.assertIn('give each review a `next:` line hands to a subagent or a skill (exit 3) by reading the diff yourself', queue)
        self.assertNotIn('no review, only the prechecks', queue)
        self.assertNotIn('Unless the task is low', queue)
        # The review column shows a dash only for a task that gets no review.
        self.assertIn('Review: `—` for a task that gets none (`review_each_task` false)', queue)
        self.assertNotIn('`—` for a low task', queue)
        # The subagent fallback keeps the cheap model for low and normal tasks: the tier table says so, not the text.
        tiers = check_levels.load_tiers(ROOT)
        self.assertEqual([tiers[tier]['subagent_model'] for tier in ('low', 'normal', 'high')], ['sonnet', 'sonnet', None])
        # No review switch: no cost and no readiness check in the plan.
        self.assertIn('(none with `review_each_task` false; ', queue)
        self.assertIn('With `review_each_task` false run no `check --review` and show no review cost.', queue)
        # A project without config/agents.json: only the subagent for a low task (cross_check's tests run that case).
        self.assertIn('without the file only the `ap-reviewer` subagent, `model: "sonnet"`', queue)
        # A batched fixup takes the highest tier of its source tasks.
        self.assertIn('takes the highest tier among its source tasks', queue)
        self.assertIn('at the highest tier among the tasks it batches', queue)

    def test_the_gate_carries_a_review_over_only_on_the_reviewed_base_branch(self):
        step7a = step_7a_rules()
        self.assertIn('only when the PR still targets the reviewed base branch (the `against origin/<name>` it prints)', step7a)
        self.assertIn('a retargeted PR, even one whose merge base stayed', step7a)
        self.assertIn('when its base branch, merge base or head differ from the reviewed ones, or the reviewed base branch cannot be established', step7a)
        self.assertIn('`Review: <agent>[, not independent][, weak fallback], origin/<name> <merge base>..<head>, N blocking', step7a)

    def test_sync_check_and_pr_checks_are_described_once_in_the_gate(self):
        import re
        agents = (ROOT / 'AGENTS.md').read_text(encoding='utf-8')
        self.assertFalse(re.search(r'(?<!ap-)docs-sync-before-push', agents), 'AGENTS.md names the gate by its old name')
        self.assertNotIn('sync_agents.py --check before finishing', agents)
        rule = (ROOT / '.agents/rules/agent-pack-sync.md').read_text(encoding='utf-8')
        self.assertIn('step 4 of the ap-docs-sync-before-push skill', rule)

    def test_the_preflight_command_is_gone_and_its_settings_and_trust_text_is_in_the_configuration_docs(self):
        # #313: the command only wrapped scripts/preflight.py and pointed back to the gate skill.
        import json
        self.assertFalse((ROOT / 'config/commands/ap-preflight.md').exists())
        self.assertFalse((ROOT / '.agents/skills/ap-preflight').exists())
        config = json.loads((ROOT / 'config/agent-pack.json').read_text(encoding='utf-8'))
        self.assertNotIn('ap-preflight', config['invocation']['auto_commands'])
        shipped = [ROOT / 'README.md', ROOT / 'AGENTS.md', *(ROOT / 'config/commands').rglob('*.md'),
                   *(ROOT / '.agents').rglob('*.md'), *(ROOT / 'templates').rglob('*.md'),
                   *(path for path in (ROOT / 'docs').glob('*.md') if path.name != 'agent-pack-changelog.md')]
        self.assertEqual([str(path.relative_to(ROOT)) for path in shipped
                          if '/ap-preflight' in path.read_text(encoding='utf-8')], [])
        section = (ROOT / 'docs/configuration.md').read_text(encoding='utf-8').split('## config/ci-checks.json', 1)[1]
        section = section.split('\n## ', 1)[0]
        for phrase in ('run through the shell in the worktree', 'with its whole process group killed',
                       'Trust: these commands run with your rights', 'read `config/ci-checks.json` (and a diff that changes it)'):
            self.assertIn(phrase, section)

if __name__ == '__main__':
    unittest.main()
