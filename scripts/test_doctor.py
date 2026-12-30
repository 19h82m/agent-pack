"""doctor.py reports sync, memory, lock and client problems without writing."""
import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bootstrap
import doctor
import sync_agents as sa


class DoctorTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for rel in ['.agents/rules', 'config/commands', 'docs/agent-memory']:
            (self.root / rel).mkdir(parents=True)
        shutil.copy2(sa.ROOT / 'docs/agent-memory/CONTRACT.md', self.root / 'docs/agent-memory/CONTRACT.md')
        (self.root / 'docs/agent-memory/README.md').write_bytes(bootstrap.pack_content(sa.ROOT, 'docs/agent-memory/README.md'))
        (self.root / 'config/agent-pack.json').write_text('{}')
        (self.root / 'config/agent-pack.version').write_text('1.2.0\n')
        (self.root / 'AGENTS.md').write_text('# Project\n')
        (self.root / '.agents/rules/demo.md').write_text('---\nalwaysApply: true\n---\nDemo.\n')
        sa.sync_pack(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def levels(self, area):
        with patch.object(shutil, 'which', return_value=None):
            return [(level, detail) for level, name, detail in doctor.checks(self.root) if name == area]



class DoctorTests(DoctorTestCase):
    def test_clean_project_passes_and_missing_clients_warn(self):
        with patch.object(shutil, 'which', return_value=None), contextlib.redirect_stdout(io.StringIO()) as out:
            code = doctor.main(['--root', str(self.root)])
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn('OK   sync: generated files match', out.getvalue())
        self.assertIn('WARN codex: not installed', out.getvalue())
        self.assertIn('WARN antigravity: not installed', out.getvalue())

    def test_an_installed_antigravity_has_an_unknown_login(self):
        found = {'installed': True, 'version': '1.5.17', 'logged_in': None}
        with patch.object(doctor, 'readiness', return_value=found):
            self.assertIn(('OK', 'antigravity', '1.5.17; login unknown'), doctor.checks(self.root))

    def test_versions_below_the_minimum_warn(self):
        def level(client, version):
            found = {'installed': True, 'version': version, 'logged_in': True}
            with patch.object(doctor, 'readiness', return_value=found):
                return [(level, detail) for level, name, detail in doctor.checks(self.root) if name == client]
        self.assertEqual(level('antigravity', '1.5.16'), [('WARN', '1.5.16; logged in; agy 1.5.17 or newer is needed')])
        self.assertEqual(level('opencode', 'opencode v2.3.1'),
                         [('WARN', 'opencode v2.3.1; logged in; OpenCode 2.3.2 or newer is needed')])
        for client, version in (('antigravity', '1.6.0'), ('opencode', 'opencode v2.10.0'), ('claude', '0.0.1'), ('codex', '0.0.1')):
            self.assertEqual(level(client, version)[0][0], 'OK', client)

    def test_antigravity_hooks_in_the_project_warn(self):
        self.assertEqual([detail for _, detail in self.levels('antigravity')], ['not installed or --version failed'])
        hooks = self.root / '.agents/hooks.json'
        hooks.write_text(doctor.json_text(doctor.ANTIGRAVITY_HOOKS))  # the pack's generated file: no warning
        self.assertEqual([detail for _, detail in self.levels('antigravity')], ['not installed or --version failed'])
        hooks.write_text('{}\n')
        self.assertIn('.agents/hooks.json differs from the pack', self.levels('antigravity')[1][1])
        hooks.chmod(0)
        try:  # unreadable (a root user still reads it): a warning, not a crash
            self.assertIn('.agents/hooks.json differs from the pack', self.levels('antigravity')[1][1])
        finally:
            hooks.chmod(0o644)
        hooks.unlink()
        hooks.symlink_to('missing.json')
        self.assertIn('agy runs its commands', self.levels('antigravity')[1][1])

    def test_candidate_notes_are_listed_for_review(self):
        self.assertFalse([detail for _, detail in self.levels('memory') if 'candidate' in detail])
        memory = self.root / 'docs/agent-memory'
        (memory / 'deploy.md').write_text('# Deploy\n\nStatus: candidate\nCreated: 2026-10-20\nUpdated: 2026-10-20\n'
                                          'Source: a guess\n\n## Validation\n\n- 2026-10-20: not checked yet.\n')
        with (memory / 'README.md').open('a') as index:
            index.write('\n## Index\n\n| Note | Topic | Status | Updated |\n|---|---|---|---|\n'
                        '| [Deploy](deploy.md) | Deploy | candidate | 2026-10-20 |\n')
        self.assertIn(('OK', '1 candidate notes to confirm or deprecate with a checked source or your decision: deploy.md'),
                      self.levels('memory'))

    def test_drift_and_legacy_codex_hook_fail(self):
        (self.root / 'AGENTS.md').write_text('# Project\n')
        level, detail = self.levels('sync')[0]
        self.assertEqual(level, 'FAIL')
        self.assertTrue(detail.endswith('; run python3 scripts/sync_agents.py'), detail)
        sa.sync_pack(self.root)
        (self.root / '.codex').mkdir(exist_ok=True)
        (self.root / '.codex/hooks.json').write_text('{"command": "python3 \\"${CLAUDE_PROJECT_DIR}/scripts/notify.py\\" --hook"}')
        level, detail = self.levels('sync')[0]
        self.assertEqual(level, 'FAIL')
        self.assertIn('.codex/hooks.json', detail)

    def test_codex_rules_in_the_repository_fail_and_the_users_allow_rules_warn(self):
        rules = self.root / '.codex/rules'
        rules.mkdir(parents=True)
        (rules / 'project.rules').write_text('prefix_rule(pattern=["curl"])\n')
        level, detail = self.levels('sync')[0]
        self.assertEqual(level, 'FAIL')
        self.assertIn('.codex/rules/project.rules', detail)
        with self.assertRaisesRegex(ValueError, 'outside Codex.s sandbox'):
            sa.sync_pack(self.root)
        (rules / 'project.rules').unlink()
        self.assertEqual(self.levels('sync')[0][0], 'OK')
        home = self.root / 'codex-home'
        (home / 'rules').mkdir(parents=True)
        with patch.dict(doctor.os.environ, {'CODEX_HOME': str(home)}):
            self.assertFalse([detail for level, detail in self.levels('codex') if level == 'WARN' and 'rules' in detail])
            (home / 'rules/default.rules').write_text(
                'prefix_rule(pattern=["git", "status"], decision="forbidden")\n'
                'prefix_rule(pattern=["curl", "-L"], decision="allow")\n'
                'prefix_rule(\n  pattern = ["wget"],\n)\n'
                'prefix_rule(pattern=["rm", "-rf"], decision="prompt")\n'
                f'prefix_rule(pattern=["python3", "-c", "{"x" * 60}"], decision="allow")\n')
            [warning] = [detail for level, detail in self.levels('codex') if level == 'WARN' and 'rules' in detail]
        self.assertIn('3 rules in ~/.codex/rules allow a command', warning)
        self.assertIn('curl -L; wget; python3 -c xxx', warning)
        self.assertNotIn('git status', warning)
        self.assertNotIn('rm -rf', warning)

    def test_missing_claude_hooks_warn_instead_of_crashing(self):
        # A project's own settings are both source and target here, so the wanted command must not come from them.
        (self.root / '.claude').mkdir(exist_ok=True)
        (self.root / '.claude/settings.json').write_text('{"hooks": {"PostToolUse": [{"hooks": [{"command": "make lint"}]}]}}')
        gaps = [detail for level, detail in self.levels('integration') if level == 'WARN']
        self.assertEqual(gaps, [
            '.claude/settings.json: add a PostToolUse hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/sync_agents.py" --hook claude',
            '.claude/settings.json: add a SessionStart hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/bootstrap_claude_memory.py" --hook',
            '.claude/settings.json: add a PreToolUse hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/note_context.py" --hook',
            '.claude/settings.json: add a PreToolUse hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/session_guard.py" --hook and matcher Edit|Write|MultiEdit|NotebookEdit|Bash',
            '.claude/settings.json: add a SessionStart hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/session_guard.py" --hook',
            '.claude/settings.json: add a UserPromptSubmit hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/session_guard.py" --hook',
            '.claude/settings.json: add a PreToolUse hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/agent_model_guard.py" --hook',
            '.claude/settings.json: add a PreToolUse hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/irreversible_guard.py" --hook and matcher Bash',
            '.claude/settings.json: add a PreSkillShellCommand hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/skill_shell_guard.py" --hook and matcher Bash|PowerShell',
            '.claude/settings.json: add a PostToolUse hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/output_redact.py" --hook and matcher Bash',
            '.claude/settings.json: add a PreToolUse hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/output_redact.py" --hook and matcher Edit|Write|MultiEdit|NotebookEdit',
            '.claude/settings.json: add a SubagentStop hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/run_usage.py" --hook and "async": true',
            '.claude/settings.json: add a PreToolUse hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/notify.py" --hook',
            '.claude/settings.json: add a Notification hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/notify.py" --hook',
            '.claude/settings.json: add a Stop hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/notify.py" --hook',
            '.claude/settings.json: add a PostToolUse hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/context_watch.py" --hook',
            '.claude/settings.json: add a UserPromptSubmit hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/context_watch.py" --hook'])

    def test_clear_transition_reports_missing_or_async_clear_hooks(self):
        path = self.root / '.claude/settings.json'
        path.parent.mkdir(exist_ok=True)
        (self.root / 'config/agent-pack.json').write_text('{"context": {"transition": "clear"}}')
        command = {'type': 'command', 'command': 'python3 scripts/clear_handoff.py --hook'}
        settings = {'hooks': {'SessionStart': [{'matcher': 'startup|clear', 'hooks': [command]}],
                              'SessionEnd': [{'matcher': 'clear', 'hooks': [{**command, 'async': True}]}]}}
        path.write_text(json.dumps(settings))
        warnings = [detail for level, detail in self.levels('integration') if 'clear_handoff.py' in detail]
        self.assertEqual(len(warnings), 1)
        self.assertIn('synchronous SessionEnd hook', warnings[0])

    def test_incomplete_session_guard_matcher_warns(self):
        path = self.root / '.claude/settings.json'
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({'hooks': {'PreToolUse': [{'matcher': 'Read', 'hooks': [{
            'type': 'command', 'command': 'python3 scripts/session_guard.py --hook'}]}]}}))
        gaps = [detail for level, detail in self.levels('integration') if level == 'WARN']
        self.assertTrue(any('session_guard.py' in gap and 'matcher Edit|Write|MultiEdit|NotebookEdit|Bash' in gap
                            for gap in gaps))

    def test_a_left_task_workflow_config_warns(self):
        self.assertEqual(self.levels('task workflow'), [])
        (self.root / 'config/task-workflow.json').write_text('{"enabled": true}')
        [(level, detail)] = self.levels('task workflow')
        self.assertEqual(level, 'WARN')
        self.assertIn('delete it', detail)

    def test_always_on_context_is_reported_and_warns_over_the_configured_share(self):
        (self.root / 'CLAUDE.md').write_text('c' * 400)
        with patch.dict('os.environ', {'AGENT_PACK_CONTEXT_WINDOW': '10000'}):
            [(level, detail)] = self.levels('context')
            self.assertEqual(level, 'OK')
            # Claude Code: CLAUDE.md and the linked always-on rule; Codex, OpenCode and Antigravity: AGENTS.md.
            claude = (400 + len((self.root / '.agents/rules/demo.md').read_text())) // 4
            agents = len((self.root / 'AGENTS.md').read_text()) // 4
            self.assertIn(f'Claude Code ~{claude} tokens ({claude / 100:.1f} % of 10000)', detail)
            self.assertIn(f'AGENTS.md ~{agents} tokens', detail)
            (self.root / 'CLAUDE.md').write_text('c' * 2400)
            [(level, detail)] = self.levels('context')
            self.assertEqual(level, 'WARN')
            self.assertIn('above 5 %', detail)
            self.assertIn('scoped or on-demand', detail)
            (self.root / 'config/agent-pack.json').write_text('{"context": {"always_on_warn_percent": 20}}')
            self.assertEqual(self.levels('context')[0][0], 'OK')
            # CLAUDE.md that imports AGENTS.md: the rules come once, inside AGENTS.md.
            (self.root / 'CLAUDE.md').write_text('@AGENTS.md\n')
            sa.sync_pack(self.root)
            claude = (len('@AGENTS.md\n') + len((self.root / 'AGENTS.md').read_text())) // 4
            self.assertIn(f'Claude Code ~{claude} tokens', self.levels('context')[0][1])

    def test_a_bad_context_threshold_fails_sync(self):
        for value in ('0', '100', '"5"', 'true'):
            with self.subTest(value=value):
                (self.root / 'config/agent-pack.json').write_text(f'{{"context": {{"always_on_warn_percent": {value}}}}}')
                with self.assertRaisesRegex(ValueError, 'always_on_warn_percent'):
                    sa.sync_pack(self.root, check=True)
        (self.root / 'config/agent-pack.json').write_text('{"context": {"other": 1}}')
        with self.assertRaisesRegex(ValueError, 'unknown context key other'):
            sa.sync_pack(self.root, check=True)

    def test_lock_version_mismatch_warns_and_bad_lock_fails(self):
        lock = self.root / 'config/agent-pack.lock.json'
        lock.write_text(json.dumps({'version': 1, 'task_workflow': False, 'pack_version': '1.1.0', 'files': {}, 'project_owned': {}}))
        self.assertEqual(self.levels('lock'), [('WARN', 'lock records pack 1.1.0, config/agent-pack.version is 1.2.0; '
                                                         'run bootstrap.py --upgrade from the pack checkout')])
        lock.write_text(json.dumps({'version': 1, 'task_workflow': False, 'pack_version': '1.1.0', 'source': '/opt/pack',
                                    'files': {}, 'project_owned': {}}))
        self.assertEqual(self.levels('lock'), [('WARN', 'lock records pack 1.1.0, config/agent-pack.version is 1.2.0; '
                                                         f'run python3 /opt/pack/scripts/bootstrap.py --target {self.root} '
                                                         '--upgrade --preview, then without --preview')])
        lock.write_text(json.dumps({'version': 2, 'files': {}}))
        self.assertEqual(self.levels('lock')[0][0], 'FAIL')
        lock.write_text(json.dumps({'version': 1, 'pack_version': '0.96.0', 'files': {}}))  # before 0.97.0
        self.assertEqual(self.levels('lock')[0][0], 'FAIL')
        self.assertIn('agent-pack 0.99 first', self.levels('lock')[0][1])

    def test_a_newer_pack_source_warns_and_names_its_security_releases(self):
        source = Path(self.tmp.name) / 'pack-source'
        (source / 'config').mkdir(parents=True)
        (source / 'docs').mkdir()
        (source / 'docs/agent-pack-changelog.md').write_text(
            '# Changelog\n\n## [Unreleased]\n\n### Security\n\n- not released\n\n'
            '## [1.10.0] - 2026-11-16\n\n### Security\n\n- a\n\n## [1.3.0] - 2026-11-15\n\n### Added\n\n- b\n\n'
            '## [1.2.1] - 2026-11-14\n\n### Security\n\n- c\n\n## [1.2.0] - 2026-11-13\n\n### Security\n\n- d\n')
        lock = self.root / 'config/agent-pack.lock.json'
        def warnings(latest):
            (source / 'config/agent-pack.version').write_text(latest + '\n')
            lock.write_text(json.dumps({'version': 1, 'task_workflow': False, 'pack_version': '1.2.0', 'source': str(source), 'files': {},
                                        'project_owned': {}}))
            return [detail for level, detail in self.levels('lock') if level == 'WARN']
        # 1.10.0 is newer than 1.3.0 by number, not by text; the installed 1.2.0's own fix is not named again.
        self.assertEqual(warnings('1.10.0'), [
            f'pack 1.2.0; the source {source} has 1.10.0 with security fixes (1.2.1, 1.10.0); preview the upgrade with '
            f'python3 {source}/scripts/bootstrap.py --target {self.root} --upgrade --preview'])
        self.assertIn(f'the source {source} has 1.3.0 with security fixes (1.2.1);', warnings('1.3.0')[0])
        self.assertEqual(warnings('1.2.0'), [])
        # The lock still names the source, but it is gone (another machine): nothing to compare with.
        shutil.rmtree(source)
        self.assertEqual([detail for level, detail in self.levels('lock') if level == 'WARN'], [])

    def test_pending_review_warns_until_merged_or_accepted(self):
        rel = 'config/parallel.json'
        (self.root / rel).write_text('{"max_lines": 6}\n')
        upstream = bootstrap.hashlib.sha256(b'{"max_lines": 5}\n').hexdigest()
        old = bootstrap.hashlib.sha256(b'{"max_lines": 6}\n').hexdigest()
        lock = self.root / 'config/agent-pack.lock.json'
        lock.write_text(json.dumps({'version': 1, 'task_workflow': False, 'pack_version': '1.2.0', 'files': {},
                                    'project_owned': {rel: old}, 'pending_reviews': {rel: upstream}}))
        warnings = [detail for level, detail in self.levels('lock') if level == 'WARN']
        self.assertEqual(len(warnings), 1)
        self.assertIn(f'pending review: {rel}', warnings[0])
        self.assertIn(f'--accept-review {rel}', warnings[0])
        # Once the local file matches the upstream pack copy, doctor stops warning.
        (self.root / rel).write_text('{"max_lines": 5}\n')
        self.assertEqual([detail for level, detail in self.levels('lock') if level == 'WARN'], [])
        # A file the project does not have (#46: derived from another, or deleted) has nothing to merge.
        (self.root / rel).unlink()
        self.assertEqual([detail for level, detail in self.levels('lock') if level == 'WARN'], [])


    def test_an_invalid_tracker_config_warns(self):
        self.assertEqual(self.levels('tracker'), [])
        (self.root / 'config').mkdir(exist_ok=True)
        (self.root / 'config/tracker.json').write_text('{"kind": "github", "create": "always"}')
        self.assertEqual(self.levels('tracker'),
                         [('WARN', "config/tracker.json: create must be one of ask, never, not 'always'")])

    def test_an_invalid_ci_checks_config_warns(self):
        (self.root / 'config').mkdir(exist_ok=True)
        (self.root / 'config/ci-checks.json').write_text('{"timeout_seconds": "900"}')
        self.assertEqual(self.levels('ci-checks'),
                         [('WARN', 'config/ci-checks.json: timeout_seconds must be a positive number')])

    def test_an_invalid_usage_config_warns(self):
        self.assertEqual(self.levels('usage'), [])  # neither the file nor its template: the defaults
        (self.root / 'config').mkdir(exist_ok=True)
        (self.root / 'config/usage.json').write_text('{"large_output_chars": 0}')
        self.assertEqual(self.levels('usage'),
                         [('WARN', 'config/usage.json: large_output_chars must be a positive integer')])

    def test_an_invalid_review_benchmark_config_warns(self):
        self.assertEqual(self.levels('review benchmark'), [])
        (self.root / 'config').mkdir(exist_ok=True)
        (self.root / 'config/review-benchmark.json').write_text('{"timeout_seconds": 0}')
        self.assertEqual(self.levels('review benchmark'),
                         [('WARN', 'config/review-benchmark.json: timeout_seconds must be a positive integer')])

    def test_an_excluded_skill_is_named_once_and_a_left_copy_warns(self):
        (self.root / 'config/agent-pack.json').write_text('{"skills": {"exclude": ["ap-ui-mockup", "ap-usage"]}}')
        (self.root / '.agents/skills/ap-usage').mkdir(parents=True)
        (self.root / '.agents/skills/ap-usage/SKILL.md').write_text('---\nname: ap-usage\ndescription: x\n---\n')
        found = self.levels('skills')
        self.assertEqual(found[0], ('OK', 'ap-ui-mockup is excluded (skills.exclude)'))
        self.assertEqual(found[1][0], 'WARN')
        self.assertIn('ap-usage is excluded but a copy is still', found[1][1])
        self.assertEqual(len(found), 2)

    def test_an_excluded_name_no_skill_has_warns_and_a_command_folder_counts_as_a_copy(self):
        (self.root / 'config/agent-pack.json').write_text(
            '{"skills": {"exclude": ["ap-ui-mockup", "ap-no-such-skill", "ap-handoff"]}}')
        (self.root / bootstrap.LOCK).write_text(json.dumps({'source': str(sa.ROOT)}))
        (self.root / 'config/commands/ap-handoff').mkdir(parents=True)
        (self.root / 'config/commands/ap-handoff/data.md').write_text('Data.\n')
        found = self.levels('skills')
        self.assertEqual(found[0], ('OK', 'ap-ui-mockup is excluded (skills.exclude)'))
        self.assertEqual(found[1][0], 'WARN')
        self.assertIn('ap-no-such-skill, which neither the pack nor the project has', found[1][1])
        self.assertEqual(found[2][0], 'WARN')
        self.assertIn('ap-handoff is excluded but a copy is still', found[2][1])

    def test_invalid_check_levels_warn(self):
        self.assertEqual(self.levels('check levels'), [])
        (self.root / 'config').mkdir(exist_ok=True)
        (self.root / 'config/check-levels.json').write_text('{"wait_minutes": "30"}')
        self.assertEqual(self.levels('check levels'),
                         [('WARN', 'config/check-levels.json: wait_minutes must be a whole number from 0')])

    def test_an_invalid_guard_config_warns(self):
        self.assertEqual(self.levels('irreversible guard'), [])
        (self.root / 'config').mkdir(exist_ok=True)
        (self.root / 'config/guard.json').write_text('{"force_push": "yes"}')
        self.assertEqual(self.levels('irreversible guard'),
                         [('WARN', 'config/guard.json: force_push must be true or false; the guard uses templates/guard.json')])

    def test_skill_metadata_tokens_and_unpinned_mcp_servers_are_reported(self):
        skill = self.root / '.agents/skills/demo-skill'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('---\nname: demo-skill\ndescription: Short demo skill description.\n---\nBody.\n')
        [(level, detail)] = self.levels('context')
        self.assertEqual(level, 'OK')
        self.assertIn('1 skill(s) (~', detail)
        self.assertEqual(self.levels('mcp'), [])
        (self.root / 'config/agent-pack.json').write_text(json.dumps({
            'mcpServers': {
                'pg': {'command': 'npx', 'args': ['-y', '@modelcontextprotocol/server-postgres']},
                'npx-float': {'command': 'npx', 'args': ['-y', '@scope/pkg@1.2']},
                'pinned-npx': {'command': 'npx', 'args': ['-y', '@modelcontextprotocol/server-fetch@1.2.3']},
                'npx-multi': {'command': '/usr/local/bin/npx', 'args': ['-p', '@scope/a@1.0.0', '--package', '@scope/b', 'tool']},
                'py-unpinned': {'command': 'uvx', 'args': ['--python', '3.12', 'mcp-server-sqlite']},
                'py-float': {'command': 'uvx', 'args': ['demo-pkg==1.2.*']},
                'py-pinned-eq': {'command': 'uvx', 'args': ['mcp-server-sqlite==0.4.1']},
                'py-pinned-at': {'command': 'uvx', 'args': ['demo-tool@0.6.0']},
                'py-from-pinned': {'command': 'uvx', 'args': ['--from=demo-pkg==1.2.3', 'demo-cli', '--with', 'tool-arg-ignored']},
                'py-extra-unpinned': {'command': '/opt/bin/uvx', 'args': ['--with', 'extra-unpinned', '-w', 'extra-short', '-w=extra-eq', 'demo-tool==1.0.0']},
                'py-attached-w': {'command': 'uvx', 'args': ['--from', 'tool==1.2.3', '-wdep', 'tool']},
                'py-tool-attached-w': {'command': 'uvx', 'args': ['tool==1.2.3', '-wdep']},
                'bad-args': {'command': 'npx', 'args': 1},
            }
        }))
        mcp = self.levels('mcp')
        self.assertEqual(mcp[0][0], 'OK')
        self.assertIn('13 server(s) configured:', mcp[0][1])
        warns = [detail for level, detail in mcp if level == 'WARN']
        self.assertEqual(len(warns), 9, warns)
        self.assertIn("npx-float: unpinned npx package '@scope/pkg@1.2'", warns[0])
        self.assertIn("npx-multi: unpinned npx package '@scope/b'", warns[1])
        self.assertIn("pg: unpinned npx package '@modelcontextprotocol/server-postgres'", warns[2])
        self.assertIn("py-attached-w: unpinned uvx package 'dep'", warns[3])
        self.assertIn("py-extra-unpinned: unpinned uvx package 'extra-unpinned'", warns[4])
        self.assertIn("py-extra-unpinned: unpinned uvx package 'extra-short'", warns[5])
        self.assertIn("py-extra-unpinned: unpinned uvx package 'extra-eq'", warns[6])
        self.assertIn("py-float: unpinned uvx package 'demo-pkg==1.2.*'", warns[7])
        self.assertIn("py-unpinned: unpinned uvx package 'mcp-server-sqlite'", warns[8])

    def test_exact_pep_440_pins_of_uvx_packages_are_pinned(self):
        exact = ('a==0.6', 'a==7', 'a==1.2.3rc1', 'a==1.2.3.post1', 'a==1!2.0', 'a==1.0.dev3', 'a==1.2.3a1.post2.dev3', 'a==1.0+cu121',
                 'a==1.2.3-1', 'a[extra]==0.6', 'a===0.6', 'a == 0.6', 'a==v1.0', 'a==1.0RC1', 'a==1.0-beta.2', 'a@0.6', 'a@1.2.3rc1')
        loose = ('a', 'a==1.*', 'a==1.2.*', 'a>=0.6', 'a~=0.6', 'a<=0.6', 'a@latest', 'a==', 'a!=0.6', 'a>=1,<2', 'a==1.2.x')
        servers = {f's{n:02}': {'command': 'uvx', 'args': [spec]} for n, spec in enumerate(exact + loose)}
        (self.root / 'config').mkdir(exist_ok=True)
        (self.root / 'config/agent-pack.json').write_text(json.dumps({'mcpServers': servers}))
        warned = [detail.split("package '")[1].split("'")[0] for level, detail in self.levels('mcp') if level == 'WARN']
        self.assertEqual(warned, list(loose))


if __name__ == '__main__':
    unittest.main()
