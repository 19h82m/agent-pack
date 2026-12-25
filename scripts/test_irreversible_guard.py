"""The irreversible-action gate holds pushes to the default branch, force pushes, publish, deploy, outbound messages and
destructive SQL for a person, in each client's event shape, and lets read-only commands pass."""
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import irreversible_guard as guard
import sync_agents

PACK = Path(guard.__file__).resolve().parents[1]
VECTORS = Path(__file__).with_name('test_guard_vectors.json')


def git(folder, *args):
    subprocess.run(['git', '-C', str(folder), *args], check=True, capture_output=True)


class GuardVectorTests(unittest.TestCase):
    """Every probe that earlier reviews of the guard used, from scripts/test_guard_vectors.json: the classes it must get
    (an empty list: it passes), checked on a feature branch against the shipped defaults."""

    def test_vectors(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        git(folder.name, 'init', '-q', '-b', 'feature-x')
        git(folder.name, '-c', 'user.name=t', '-c', 'user.email=t@e', 'commit', '-q', '--allow-empty', '-m', 'x')
        found = guard.load(None)
        vectors = json.loads(VECTORS.read_text(encoding='utf-8'))
        self.assertGreater(len(vectors), 50)
        for vector in vectors:
            with self.subTest(command=vector['command'], source=vector['source']):
                self.assertEqual(guard.classes_of(vector['command'], Path(folder.name), found), vector['classes'])


class IrreversibleGuardTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('AGENT_PACK_IRREVERSIBLE_GUARD', None)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        git(self.repo, 'init', '-q', '-b', 'feature-x')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@e', 'commit', '-q', '--allow-empty', '-m', 'x')

    def held(self, command, cwd=None):
        event = {'tool_name': 'Bash', 'tool_input': {'command': command}, 'cwd': str(cwd or self.repo)}
        return guard.reason(event, self.root)

    def assert_held(self, command, name, cwd=None):
        text = self.held(command, cwd)
        self.assertIsNotNone(text, command)
        self.assertIn(f'({name}', text, command)

    def run_hook(self, event, *client):
        stdin = event if isinstance(event, str) else json.dumps(event)
        with patch('sys.stdin', io.StringIO(stdin)), patch('sys.stdout', new_callable=io.StringIO) as out, \
                patch('sys.stderr', new_callable=io.StringIO) as err, patch.object(guard, 'ROOT', self.root):
            self.assertEqual(guard.main(['--hook', *(['--client', *client] if client else [])]), 0)
        return json.loads(out.getvalue()), err.getvalue()

    def test_push_to_the_default_branch_is_held(self):
        for command in ('git push origin main', 'git push origin HEAD:master', 'git push -u origin refs/heads/main',
                        'git push --all origin', 'cd /tmp && git -C {repo} push origin main',
                        'git push --force-with-lease origin main', 'git push --delete origin main'):
            self.assert_held(command.format(repo=self.repo), 'push to the default branch')

    def test_the_remote_head_and_the_current_branch_count(self):
        git(self.repo, 'update-ref', 'refs/remotes/origin/trunk', 'HEAD')
        git(self.repo, 'symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/trunk')
        self.assert_held('git push origin trunk', 'push to the default branch')
        self.assertIsNone(self.held('git push'))   # on feature-x
        git(self.repo, 'switch', '-q', '-c', 'main')
        self.assert_held('git push', 'push to the default branch')
        self.assert_held('git push origin HEAD', 'push to the default branch')

    def test_force_push_is_held_but_a_lease_to_a_feature_branch_passes(self):
        for command in ('git push --force origin feature-x', 'git push -f origin feature-x', 'git push -uf origin feature-x',
                        'git push origin +feature-x'):
            self.assert_held(command, 'force push')
        self.assertIsNone(self.held('git push --force-with-lease origin feature-x'))
        self.assertIsNone(self.held('git push --force-with-lease=feature-x:abc --force-if-includes origin feature-x'))

    def test_publish_deploy_and_outbound_commands_are_held(self):
        for command, name in (('npm publish', 'publish'), ('cd pkg && pnpm publish --access public', 'publish'),
                              ('twine upload dist/*', 'publish'), ('uv publish', 'publish'), ('cargo publish', 'publish'),
                              ('gh release create v1.0.0 --notes x', 'publish'), ('bash -c "npm publish"', 'publish'),
                              ('kubectl --context prod apply -f deploy.yaml', 'deploy'), ('kubectl delete pod x', 'deploy'),
                              ('terraform apply -auto-approve', 'deploy'), ('terraform destroy', 'deploy'),
                              ('helm upgrade --install app ./chart', 'deploy'), ('FOO=1 sudo helm install app ./chart', 'deploy'),
                              ('/usr/sbin/sendmail ops@example.org < note.txt', 'outbound message')):
            self.assert_held(command, name)

    def test_destructive_sql_in_a_command_line_is_held(self):
        for command in ('psql -c "DROP TABLE users"', 'mysql -e "truncate orders"', 'psql -c "delete from users"',
                        "sqlite3 app.db 'DELETE FROM users; SELECT 1 WHERE 1'", 'echo "DROP DATABASE app" | psql',
                        'docker exec db psql -c "ALTER TABLE t DROP COLUMN c"',
                        'psql <<EOF\nDELETE FROM users;\nEOF'):
            self.assert_held(command, 'destructive SQL')

    def test_read_only_commands_pass(self):
        for command in ('git push origin feature-x', 'git push origin feature-x:feature-x', 'git push --tags', 'git log',
                        'git status && git diff main', 'git fetch origin main', 'git pull origin main',
                        'psql -c "SELECT * FROM drop_log"', 'psql -c "DELETE FROM users WHERE id = 1"',
                        'psql <<EOF\nDELETE FROM users\nWHERE id = 1;\nEOF', 'git commit -m "DROP TABLE support"',
                        'npm publish --dry-run', 'kubectl apply --dry-run=client -f x.yaml', 'kubectl get pods',
                        'terraform plan', 'helm list', 'gh release view v1', 'npm test', 'echo "git push origin main"'):
            self.assertIsNone(self.held(command), command)

    def test_push_destinations_in_other_forms_are_held(self):
        for command, name in (('git push --repo=origin main', 'push to the default branch'),
                              ('git push --repo origin main', 'push to the default branch'),
                              ('git push --repo=origin +feature', 'force push'),
                              ('git push origin :', 'push to the default branch'),
                              ('git push origin "refs/heads/*:refs/heads/*"', 'push to the default branch'),
                              (f'git -C{self.repo} push origin main', 'push to the default branch')):
            self.assert_held(command, name)

    def test_redirections_do_not_hide_a_command(self):
        for command, name in (('git push 2>&1 origin main', 'push to the default branch'),
                              ('</dev/null git push origin main', 'push to the default branch'),
                              ('git 2>/dev/null push -f origin x', 'force push'),
                              ('npm publish &>/dev/null', 'publish'), ('git push origin main >>log', 'push to the default branch'),
                              ('psql <<< "DROP TABLE users"', 'destructive SQL')):
            self.assert_held(command, name)
        self.assertIsNone(self.held('git push origin feature-x 2>&1 | tee log'))

    def test_wrapper_options_and_shell_flags_are_skipped(self):
        for command, name in (('env -i git push origin main', 'push to the default branch'),
                              ('env -u FOO git push origin main', 'push to the default branch'),
                              ('sudo -u deploy npm publish', 'publish'), ('sudo -E npm publish', 'publish'),
                              ('nice -n 10 npm publish', 'publish'), ('command -- git push -f origin x', 'force push'),
                              ('bash -Ec "npm publish"', 'publish'), ('bash -c -- "npm publish"', 'publish')):
            self.assert_held(command, name)

    def test_only_a_real_dry_run_option_passes(self):
        for command, name in (('kubectl apply --dry-run=none -f m.yaml', 'deploy'),
                              ('npm publish --dry-run=false', 'publish'),
                              ('gh release create v1 --notes "--dry-run"', 'publish'),
                              ('npm publish -- --dry-run', 'publish')):
            self.assert_held(command, name)
        for command in ('npm publish --dry-run', 'kubectl apply --dry-run=server -f m.yaml', 'helm upgrade app ./c --dry-run'):
            self.assertIsNone(self.held(command), command)

    def test_sql_tricks_are_held(self):
        for command in ('psql -c "DELETE FROM users /* WHERE */"', 'psql -c "DELETE FROM users -- WHERE id = 1"',
                        'docker exec db /usr/bin/psql -c "DROP TABLE users"', 'kubectl exec db -- psql -c "TRUNCATE t"',
                        'psql <<EOF\nDELETE FROM users\nEOF\necho WHERE', 'psql --command="DROP TABLE users"',
                        'sudo -u postgres psql -c "DROP TABLE users"', 'echo DELETE FROM users | psql'):
            self.assert_held(command, 'destructive SQL')

    def test_review_round_two_forms_are_held(self):
        sql = 'destructive SQL'
        for command, name in (("psql -c'DROP TABLE users'", sql), ("mysql -e'TRUNCATE t'", sql),
                              ('psql -c"DELETE FROM users"', sql), ('psql -c \'DELETE FROM "WHERE"\'', sql),
                              ('psql -c \'DELETE FROM `WHERE`\'', sql),
                              ('docker --context prod exec db psql -c "DROP TABLE users"', sql),
                              ('docker -H ssh://prod exec db psql -c "DROP TABLE users"', sql),
                              ('podman --remote exec db psql -c "DROP TABLE users"', sql),
                              ('mysql -e "DROP TABLE users\n# cleanup"', sql),
                              ('bash -c "npm publish\n# done"', 'publish'),
                              ('kubectl apply --dry-run=server --dry-run=none -f m.yaml', 'deploy'),
                              ('kubectl --context prod apply -f m.yaml', 'deploy'),
                              ('sudo -Eu deploy npm publish', 'publish'), ('env -iu FOO npm publish', 'publish'),
                              ('/usr/bin/sudo npm publish', 'publish'),
                              ('/usr/bin/env git push origin main', 'push to the default branch')):
            self.assert_held(command, name)

    def test_a_number_word_before_a_redirection_is_no_fd(self):
        (self.root / 'config').mkdir()
        (self.root / 'config/guard.json').write_text('{"default_branches": ["123"]}', encoding='utf-8')
        self.assert_held('git push origin 123 >log', 'push to the default branch')
        self.assertIsNone(self.held('git push origin feature-x 3>log'))

    def test_review_round_two_read_only_forms_pass(self):
        for command in ('kubectl apply --dry-run=none --dry-run=client -f m.yaml',
                        'git push origin feature-x 2>&1', 'git push origin feature-x 2>log'):
            self.assertIsNone(self.held(command), command)

    def test_review_round_three_forms_are_held(self):
        sql = 'destructive SQL'
        for command, name in (('npm -s publish', 'publish'), ('kubectl --context apply get pods', 'deploy'),
                              ('psql -c \'DO $$ BEGIN DROP TABLE users; END $$;\'', sql),
                              ("psql -c 'SELECT $$DROP TABLE users$$'", sql),
                              ('kubectl apply --dry-run=client --validate=false --dry-run=none -f m.yaml', 'deploy'),
                              ('npm publish --dry-run --quiet --dry-run=false', 'publish'),
                              ('docker exec -iu postgres db psql -c "DROP TABLE users"', sql),
                              ('docker exec -itw /app db npm publish', 'publish'),
                              ("mysql -NBe'DROP TABLE users'", sql), ("psql -c'DROP TABLE users'", sql),
                              ('env - git push origin main', 'push to the default branch')):
            self.assert_held(command, name)
        for command in ('npm --prefix x help', 'kubectl --context prod get pods', 'psql -c "SELECT 1"',
                        'docker exec -iu postgres db ls'):
            self.assertIsNone(self.held(command), command)

    def test_gh_release_changes_are_held_but_comments_pass(self):
        for command in ('gh release upload v1 dist/app.tgz', 'gh release edit v1 --draft=false', 'gh release delete v1 -y'):
            self.assert_held(command, 'publish')
        for command in ('gh pr comment 1 --body x', 'gh issue comment 2 --body x'):
            self.assertIsNone(self.held(command), command)

    def test_subcommand_words_elsewhere_and_sql_outside_a_client_pass(self):
        for command in ('cargo test publish', 'uv run pytest -k publish', 'npm help publish', 'kubectl get pods delete',
                        'helm template upgrade ./chart', 'psql -c "SELECT \'DROP TABLE users\'"', 'rg "DROP TABLE" psql',
                        'psql -c \'DELETE FROM "users" WHERE id = 1\'', '# psql -c "DROP TABLE users"\ngit status',
                        'git log --grep push', 'echo "npm publish"', 'git push origin HEAD:feature-x'):
            self.assertIsNone(self.held(command), command)
        for command, name in (('kubectl --context prod apply -f m.yaml', 'deploy'), ('kubectl -n x apply -f m.yaml', 'deploy'),
                              ('gh --repo o/r release create v1', 'publish')):
            self.assert_held(command, name)

    def test_the_project_config_changes_the_classes(self):
        (self.root / 'config').mkdir()
        (self.root / 'config/guard.json').write_text(json.dumps(
            {'outbound': ['slack-send'], 'force_push': False, 'default_branches': ['release']}))
        self.assert_held('slack-send "#ops" hello', 'outbound message')
        self.assertIsNone(self.held('sendmail x@example.org'))
        self.assertIsNone(self.held('git push -f origin feature-x'))
        self.assertIsNone(self.held('git push origin main'))
        self.assert_held('git push origin release', 'push to the default branch')
        self.assert_held('npm publish', 'publish')   # a key the file leaves out keeps the template's value

    def test_an_entry_s_option_must_be_given_anywhere_also_cut_short(self):
        (self.root / 'config').mkdir()
        (self.root / 'config/guard.json').write_text(json.dumps({'deploy': [
            'tool rm --force', '--force', 'tool wipe -f', 'tool apply -force', 'tool drop -mode=prod', 'tool --env=prod sync']}))
        for command in ('tool rm x --force', 'tool --force rm x', 'tool rm x --for', 'tool rm x --f', 'tool rm x --force=yes',
                        'tool rm -- x --force', 'tool wipe -f x', 'tool apply -force', 'tool apply x -force=1',
                        # An entry's option with a value is that word alone, as before options could stand anywhere.
                        'tool drop -mode=prod', 'tool drop x -mode=prod', 'tool --env=prod sync'):
            self.assert_held(command, 'deploy')
        # Without the option, with another one, under another subcommand; an entry that is only an option holds nothing.
        # Only a long option is cut short, a short one is not read inside a cluster, a value in the entry must be the same.
        for command in ('tool rm x', 'tool rm x --forceful', 'tool rm x --', 'tool rm x -f', 'tool ls --force',
                        'tool wipe -x', 'other --force', 'tool apply -for', 'tool wipe -rf x', 'tool drop -mode=dev',
                        'tool drop -mode', 'tool --env=dev sync', 'tool --env sync'):
            self.assertIsNone(self.held(command), command)

    def test_a_dry_run_option_does_not_free_a_program_of_no_dry_run(self):
        for command in ('cdk deploy --dry-run', 'npx cdk deploy --dry-run', 'pulumi up --dry-run=true',
                        'aws s3 rb s3://bucket --dry-run'):
            self.assert_held(command, 'deploy')
        self.assertIsNone(self.held('helm upgrade app ./c --dry-run'))
        (self.root / 'config').mkdir()
        (self.root / 'config/guard.json').write_text(json.dumps({'no_dry_run': ['helm']}))
        self.assert_held('helm upgrade app ./c --dry-run', 'deploy')
        self.assertIsNone(self.held('cdk deploy --dry-run'))

    def test_the_env_turns_it_off(self):
        os.environ['AGENT_PACK_IRREVERSIBLE_GUARD'] = '0'
        self.assertIsNone(self.held('git push origin main'))
        self.assertEqual(self.run_hook({'tool_name': 'Bash', 'tool_input': {'command': 'npm publish'}})[0], {})

    def test_a_broken_config_falls_back_to_the_template_with_one_stderr_line(self):
        (self.root / 'config').mkdir()
        event = {'tool_name': 'Bash', 'tool_input': {'command': 'npm publish'}, 'cwd': str(self.repo)}
        for text in ('{not json', '[]', '{"unknown": 1}', '{"publish": "npm publish"}', '{"force_push": "yes"}',
                     '{"destructive_sql": ["("]}', '{"outbound": [""]}', '{"no_dry_run": "cdk"}'):
            with self.subTest(config=text):
                (self.root / 'config/guard.json').write_text(text)
                output, err = self.run_hook(event)
                self.assertEqual(output['hookSpecificOutput']['permissionDecision'], 'ask')
                self.assertEqual(len(err.splitlines()), 1, err)
                self.assertIn('config/guard.json', err)

    def test_claude_code_gets_ask_with_the_class(self):
        output, err = self.run_hook({'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
                                     'tool_input': {'command': 'git push origin main'}, 'cwd': str(self.repo)})
        self.assertEqual(err, '')
        self.assertEqual(output['hookSpecificOutput']['hookEventName'], 'PreToolUse')
        self.assertEqual(output['hookSpecificOutput']['permissionDecision'], 'ask')
        self.assertIn('push to the default branch', output['hookSpecificOutput']['permissionDecisionReason'])

    def test_claude_code_in_auto_mode_gets_a_deny_that_hands_the_command_to_the_user(self):
        # A hook's ask goes to the auto mode classifier there, not to a person (Claude Code 2.1.352, 2026-12-22).
        event = {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'permission_mode': 'auto',
                 'tool_input': {'command': 'git push --dry-run origin HEAD:main'}, 'cwd': str(self.repo)}
        git(self.repo, 'switch', '-q', '-c', 'feature')
        said = self.run_hook(event)[0]['hookSpecificOutput']
        self.assertEqual(said['permissionDecision'], 'deny')
        self.assertIn('push to the default branch', said['permissionDecisionReason'])
        self.assertIn('let them run it', said['permissionDecisionReason'])
        for mode in ('default', 'acceptEdits', 'plan', 'bypassPermissions', None):
            with self.subTest(mode=mode):
                other = {**event, 'permission_mode': mode} if mode else {k: v for k, v in event.items()
                                                                        if k != 'permission_mode'}
                self.assertEqual(self.run_hook(other)[0]['hookSpecificOutput']['permissionDecision'], 'ask')
        self.assertEqual(self.run_hook({**event, 'tool_input': {'command': 'git status'}})[0], {})

    def test_codex_and_opencode_get_a_deny_that_hands_the_command_to_the_user(self):
        codex = {'hook_event_name': 'PreToolUse', 'session_id': 's', 'tool_name': 'Bash',
                 'tool_input': {'command': 'twine upload dist/*'}, 'cwd': str(self.repo)}
        opencode = {'tool': 'shell', 'input': {'command': 'git push', 'workdir': 'repo'}, 'directory': str(self.root)}
        git(self.repo, 'switch', '-q', '-c', 'main')
        for event, client, name in ((codex, 'codex', 'publish'), (opencode, 'opencode', 'push to the default branch')):
            with self.subTest(client=client):
                said = self.run_hook(event, client)[0]['hookSpecificOutput']
                self.assertEqual(said['permissionDecision'], 'deny')
                self.assertIn(name, said['permissionDecisionReason'])
                self.assertIn('let them run it', said['permissionDecisionReason'])
        self.assertEqual(self.run_hook({**opencode, 'tool': 'edit'}, 'opencode')[0], {})

    def test_antigravity_gets_force_ask_and_nothing_else(self):
        event = {'conversationId': 'c', 'hookEventName': 'PreToolUse', 'cwd': str(self.repo), 'stepIdx': 3,
                 'toolCall': {'id': 't', 'name': 'run_command', 'args': {'CommandLine': 'terraform destroy'}}}
        self.assertEqual(self.run_hook(event, 'antigravity')[0], {'decision': 'force_ask', 'reason': self.held('terraform destroy')})
        moved = {**event, 'toolCall': {**event['toolCall'], 'args': {'CommandLine': 'git push', 'Cwd': str(self.repo)}},
                 'cwd': str(self.root)}
        git(self.repo, 'switch', '-q', '-c', 'main')
        self.assertEqual(self.run_hook(moved, 'antigravity')[0]['decision'], 'force_ask')
        self.assertEqual(self.run_hook({**event, 'toolCall': {'name': 'view_file', 'args': {}}}, 'antigravity')[0], {})

    def test_other_events_get_no_decision(self):
        for event in ({'tool_name': 'Edit', 'tool_input': {'file_path': 'x', 'new_string': 'npm publish'}},
                      {'tool_name': 'Read', 'tool_input': {'command': 'git push origin main'}},
                      {'hook_event_name': 'SessionStart'}, {'tool_name': 'Bash', 'tool_input': {'command': ''}},
                      {'tool_name': 'Bash', 'tool_input': 'npm publish'}):
            self.assertEqual(self.run_hook(event), ({}, ''))

    def test_an_unreadable_event_passes_with_one_stderr_line(self):
        output, err = self.run_hook('not json')
        self.assertEqual(output, {})
        self.assertEqual(len(err.splitlines()), 1)
        self.assertEqual(self.run_hook('[]'), ({}, ''))

    def test_it_needs_hook(self):
        with patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(guard.main([]), 2)
            self.assertEqual(guard.main(['--hook', '--client', 'cursor']), 2)

    def test_every_client_runs_it_before_shell_commands(self):
        settings = json.loads((PACK / '.claude/settings.json').read_text(encoding='utf-8'))
        found = {(event, entry.get('matcher')) for event, entries in settings['hooks'].items() for entry in entries
                 if any('scripts/irreversible_guard.py' in hook['command'] for hook in entry['hooks'])}
        self.assertEqual(found, {('PreToolUse', 'Bash')})
        codex = [entry for entry in sync_agents.CODEX_HOOKS['hooks']['PreToolUse']
                 if 'irreversible_guard.py" --hook --client codex' in entry['hooks'][0]['command']]
        self.assertEqual([entry['matcher'] for entry in codex], ['^Bash$'])
        agy = sync_agents.ANTIGRAVITY_HOOKS['agent-pack-irreversible-guard']['PreToolUse']
        self.assertEqual(agy[0]['matcher'], 'run_command')
        self.assertIn('irreversible_guard.py --hook --client antigravity', agy[0]['hooks'][0]['command'])
        plugin = (PACK / '.opencode/plugins/agent-pack-irreversible-guard/index.ts').read_text(encoding='utf-8')
        self.assertIn('"--hook", "--client", "opencode"', plugin)
        self.assertEqual(json.loads((PACK / 'config/guard.json').read_text()), json.loads(guard.TEMPLATE.read_text()))


if __name__ == '__main__':
    unittest.main()
