"""Bootstrap into existing projects: inventory, preview, refusal and migration."""
import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bootstrap
import cli
import doctor
import sync_agents as sa
import sync_backups as sb

PACK_RULES = {'agent-memory.md': '---\ndescription: Memory\nalwaysApply: true\n---\n\n# Agent memory\n',
              'karpathy-guidelines.md': '---\ndescription: Karpathy\nalwaysApply: true\n---\n\n# Karpathy behavioral guidelines\n',
              'linux-cli-modern.md': '---\ndescription: CLI\nalwaysApply: true\n---\n\n# Linux CLI\n',
              'scoped-sample.md': '---\ndescription: Sample\npaths:\n  - sample/**\n---\n\n# Sample\n'}


def snapshot(root):
    return {str(p.relative_to(root)): (p.read_bytes() if p.is_file() and not p.is_symlink() else None)
            for p in sorted(root.rglob('*'))}


def copy_pack_files(root, source):
    """Copy bootstrap.PACK_FILES from root to source."""
    for relative in bootstrap.PACK_FILES:
        (source / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / relative, source / relative)


class ExistingProjectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.source = base / 'pack'
        for relative in bootstrap.PACK_TREES:
            shutil.copytree(sa.ROOT / relative, self.source / relative, symlinks=True,
                            ignore=shutil.ignore_patterns('__pycache__'))
        copy_pack_files(sa.ROOT, self.source)
        # Its CLAUDE.md may import AGENTS.md and its pre-commit config may run formatters; use neutral copies,
        # and fixed pack rules (a project lacks the pack rules it skipped).
        (self.source / 'CLAUDE.md').write_text('# Pack\n')
        (self.source / '.pre-commit-config.yaml').write_text(
            'repos:\n  - repo: local\n    hooks:\n      - id: sync-agent-pack\n        name: sync\n'
            '        entry: python3 scripts/sync_agents.py --fail-on-change\n        language: system\n'
            '        pass_filenames: false\n        always_run: true\n')
        shutil.rmtree(self.source / sa.RULES)
        (self.source / sa.RULES).mkdir()
        for name, text in PACK_RULES.items():
            (self.source / sa.RULES / name).write_text(text)
        self.project = base / 'project'
        (self.project / 'src').mkdir(parents=True)
        (self.project / 'src/app.py').write_text('print("app")\n')
        (self.project / 'README.md').write_text('# Project README\n')
        (self.project / 'AGENTS.md').write_text('# Project\n\nProject instruction.\n')
        (self.project / '.gitignore').write_text('build/\n')
        (self.project / '.claude/skills/legacy').mkdir(parents=True)
        (self.project / '.claude/skills/legacy/SKILL.md').write_text('legacy skill\n')

    def tearDown(self):
        self.tmp.cleanup()

    def run_bootstrap(self, preview=False):
        with patch.object(bootstrap, 'ROOT', self.source), contextlib.redirect_stdout(io.StringIO()) as out:
            code = bootstrap.bootstrap(self.project, preview)
        return code, out.getvalue()

    def test_inventory_classifies_paths(self):
        (self.project / 'scripts').mkdir()
        (self.project / 'scripts/sync_agents.py').write_text('# older copy\n')
        shutil.copy2(self.source / 'scripts/check_memory.py', self.project / 'scripts/check_memory.py')
        (self.project / '.mcp.json').write_text('{"mcpServers": {"own": {"command": "x"}}}\n')
        plan = dict((rel, status) for status, rel in bootstrap.inventory(self.source, self.project))
        self.assertEqual(plan['scripts/bootstrap.py'], 'new')
        self.assertEqual(plan['scripts/check_memory.py'], 'same')
        self.assertEqual(plan['scripts/sync_agents.py'], 'conflict')
        self.assertEqual(plan['AGENTS.md'], 'project-owned')
        self.assertEqual(plan['.mcp.json'], 'conflict')
        self.assertEqual(plan['.claude/skills'], 'replaced')
        self.assertNotIn(('conflict', '.codex/hooks.json'), bootstrap.unmanaged_outputs(self.source, self.project))
        (self.project / '.codex').mkdir()
        (self.project / '.codex/hooks.json').write_text('{"command": "python3 \\"${CLAUDE_PROJECT_DIR}/scripts/notify.py\\" --hook"}')  # Codex's import
        self.assertIn(('legacy-hook', '.codex/hooks.json'), bootstrap.unmanaged_outputs(self.source, self.project))
        self.assertNotIn(('conflict', '.codex/hooks.json'), bootstrap.unmanaged_outputs(self.source, self.project))
        # the project's own hook that only mentions the variable is no legacy hook
        (self.project / '.codex/hooks.json').write_text('{"command": "echo ${CLAUDE_PROJECT_DIR}/tools/lint.py"}')
        self.assertIn(('conflict', '.codex/hooks.json'), bootstrap.unmanaged_outputs(self.source, self.project))
        (self.project / '.codex/hooks.json').write_text('{"hooks": {}}')  # the project's own hooks
        self.assertIn(('conflict', '.codex/hooks.json'), bootstrap.unmanaged_outputs(self.source, self.project))
        self.assertNotIn('README.md', plan)

    def test_preview_writes_nothing_and_conflicts_refuse_apply(self):
        (self.project / '.mcp.json').write_text('{"mcpServers": {"own": {"command": "x"}}}\n')
        before = snapshot(self.project)
        code, out = self.run_bootstrap(preview=True)
        self.assertEqual(code, 1)
        self.assertIn('CONFLICT', out)
        self.assertEqual(snapshot(self.project), before)
        with self.assertRaisesRegex(ValueError, r'\.mcp\.json'):
            self.run_bootstrap()
        self.assertEqual(snapshot(self.project), before)

    def test_migration_keeps_project_files_and_archives_legacy_links(self):
        code, _ = self.run_bootstrap(preview=True)
        self.assertEqual(code, 0)
        self.run_bootstrap()
        self.assertEqual((self.project / 'README.md').read_text(), '# Project README\n')
        self.assertEqual((self.project / '.gitignore').read_text(), 'build/\n')
        self.assertTrue((self.project / 'AGENTS.md').read_text().startswith('# Project\n\nProject instruction.\n'))
        self.assertEqual((self.project / 'src/app.py').read_text(), 'print("app")\n')
        self.assertTrue((self.project / 'scripts/sync_agents.py').is_file())
        self.assertNotRegex((self.project / 'docs/agent-memory/README.md').read_text(), r'(?m)^\| \[')
        self.assertTrue((self.project / '.claude/skills').is_symlink())
        archived = list((self.project / sb.BACKUPS).rglob('legacy/SKILL.md'))
        self.assertEqual([p.read_text() for p in archived], ['legacy skill\n'])
        self.assertEqual(sa.sync_pack(self.project, check=True), [])

    def test_hook_commands_match_the_pack_settings(self):
        settings = json.loads((bootstrap.ROOT / '.claude/settings.json').read_text())['hooks']
        for rel, event, script, wanted in bootstrap.HOOKS:
            self.assertEqual(rel, '.claude/settings.json')
            self.assertIn(script, wanted)
            self.assertIn(wanted, bootstrap.commands(settings[event]))

    def test_session_guard_requires_all_editing_tool_matchers(self):
        path = self.project / '.claude/settings.json'
        settings = json.loads((self.source / '.claude/settings.json').read_text())
        groups = settings['hooks']['PreToolUse']
        guard = next(group for group in groups if 'scripts/session_guard.py' in str(group))
        guard['matcher'] = 'Read'
        path.write_text(json.dumps(settings))
        self.assertTrue(any('session_guard.py' in gap and 'matcher Edit|Write|MultiEdit|NotebookEdit|Bash' in gap
                            for gap in bootstrap.integration_gaps(self.source, self.project)))
        guard['matcher'] = 'Edit|Write|MultiEdit|NotebookEdit'
        path.write_text(json.dumps(settings))
        self.assertTrue(any('session_guard.py' in gap for gap in bootstrap.integration_gaps(self.source, self.project)))
        groups.append({**guard, 'matcher': 'Bash'})
        path.write_text(json.dumps(settings))
        self.assertFalse(any('session_guard.py' in gap for gap in bootstrap.integration_gaps(self.source, self.project)))
        groups.pop()
        guard['matcher'] = '*'
        path.write_text(json.dumps(settings))
        self.assertFalse(any('session_guard.py' in gap for gap in bootstrap.integration_gaps(self.source, self.project)))

    def test_irreversible_guard_requires_the_bash_matcher(self):
        path = self.project / '.claude/settings.json'
        settings = json.loads((self.source / '.claude/settings.json').read_text())
        guard = next(group for group in settings['hooks']['PreToolUse'] if 'scripts/irreversible_guard.py' in str(group))
        gaps = lambda: [gap for gap in bootstrap.integration_gaps(self.source, self.project) if 'irreversible_guard' in gap]
        for matcher, wanted in (('Edit', 1), ('Bash', 0), ('*', 0), ('Bash|Edit', 0)):
            guard['matcher'] = matcher
            path.write_text(json.dumps(settings))
            self.assertEqual(len(gaps()), wanted, matcher)
        guard['matcher'] = 'Edit'
        path.write_text(json.dumps(settings))
        self.assertIn('--hook and matcher Bash', gaps()[0])

    def test_skill_shell_guard_requires_the_bash_and_powershell_matchers(self):
        path = self.project / '.claude/settings.json'
        settings = json.loads((self.source / '.claude/settings.json').read_text())
        guard = settings['hooks']['PreSkillShellCommand'][0]
        gaps = lambda: [gap for gap in bootstrap.integration_gaps(self.source, self.project) if 'skill_shell_guard' in gap]
        for matcher, wanted in (('Bash', 1), ('PowerShell', 1), ('Bash|PowerShell', 0), ('*', 0)):
            guard['matcher'] = matcher
            path.write_text(json.dumps(settings))
            self.assertEqual(len(gaps()), wanted, matcher)
        del settings['hooks']['PreSkillShellCommand']
        path.write_text(json.dumps(settings))
        self.assertEqual(gaps(), ['.claude/settings.json: add a PreSkillShellCommand hook with command python3 '
                                  '"${CLAUDE_PROJECT_DIR}/scripts/skill_shell_guard.py" --hook and matcher Bash|PowerShell'])

    def test_manual_merge_asks_for_the_stop_hook_only_with_auto_clear(self):
        path, config = self.project / '.claude/settings.json', self.project / 'config/agent-pack.json'
        settings = json.loads((self.source / '.claude/settings.json').read_text())
        gaps = lambda: [gap for gap in bootstrap.integration_gaps(self.source, self.project) if 'auto_clear.py' in gap]
        stop = settings['hooks']['Stop'][0]['hooks']
        without = [hook for hook in stop if 'auto_clear.py' not in hook['command']]
        for transition, hooks, wanted in (('clear', without, 0), ('auto_clear', without, 1), ('auto_clear', stop, 0)):
            config.parent.mkdir(exist_ok=True)
            config.write_text(json.dumps({'context': {'transition': transition}}))
            settings['hooks']['Stop'][0]['hooks'] = hooks
            path.write_text(json.dumps(settings))
            self.assertEqual(len(gaps()), wanted, (transition, len(hooks)))
        asynchronous = [{**hook, 'async': True} if 'auto_clear.py' in hook['command'] else hook for hook in stop]
        settings['hooks']['Stop'][0]['hooks'] = asynchronous   # armed handoffs need a synchronous Stop hook
        path.write_text(json.dumps(settings))
        self.assertEqual(len(gaps()), 1)
        self.assertIn('synchronous Stop hook', gaps()[0])

    def test_manual_merge_asks_for_the_staged_scan_in_the_memory_hook(self):
        precommit = self.project / '.pre-commit-config.yaml'
        gaps = lambda: [g for g in bootstrap.integration_gaps(self.source, self.project) if g.startswith('.pre-commit')]
        precommit.write_text('repos:\n  - repo: local\n    hooks:\n      - id: sync-agent-pack\n'
                             '        entry: python3 scripts/sync_agents.py --fail-on-change\n'
                             '      - id: check-agent-memory\n        entry: python3 scripts/check_memory.py\n')
        self.assertEqual(len(gaps()), 1)
        self.assertIn('add --staged to the check-agent-memory hook', gaps()[0])
        precommit.write_text(precommit.read_text().replace('check_memory.py', 'check_memory.py --staged'))
        self.assertEqual(gaps(), [])

    def test_manual_merge_lists_missing_ignores_and_hooks(self):
        (self.project / '.claude/settings.json').write_text('{"hooks": {"PostToolUse": [{"hooks": [{"command": "make lint"}]}]}}')
        (self.project / '.pre-commit-config.yaml').write_text('repos: []\n')
        expected = ['.gitignore: add .env', '.gitignore: add .env.*', '.gitignore: add .claude/worktrees/',
                    '.gitignore: add reports/cross-check/*/* and !reports/cross-check/*/final-result.md (cross-check '
                    'keeps only final-result.md in Git)',
                    # The project has no config of its own, so it gets the pack's, whose transition is new_session:
                    # neither the clear hooks nor the auto_clear Stop hook are asked for.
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
                    '.claude/settings.json: add a UserPromptSubmit hook with command python3 "${CLAUDE_PROJECT_DIR}/scripts/context_watch.py" --hook',
                    '.pre-commit-config.yaml (optional): add the sync-agent-pack and check-agent-memory hooks']
        self.assertEqual(bootstrap.integration_gaps(self.source, self.project), expected)
        _, preview = self.run_bootstrap(preview=True)
        self.assertIn('MANUAL MERGE (22):', preview)
        _, applied = self.run_bootstrap()
        self.assertIn('MANUAL MERGE (22):', applied)
        self.assertFalse((self.project / '.cursor').exists())

    def test_git_patterns_count_and_new_projects_have_no_gaps(self):
        subprocess.run(['git', 'init', '-q', str(self.project)], check=True)
        (self.project / '.gitignore').write_text('.env*\nreports/*\n.claude/worktrees/\n')
        self.assertEqual(bootstrap.integration_gaps(self.source, self.project), [])
        target = self.project.parent / 'fresh'
        with patch.object(bootstrap, 'ROOT', self.source), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()):
            bootstrap.bootstrap(target)
        self.assertNotIn('MANUAL MERGE', out.getvalue())
        self.assertEqual(bootstrap.integration_gaps(self.source, target), [])

    def test_tracked_env_templates_need_no_ignore(self):
        subprocess.run(['git', 'init', '-q', str(self.project)], check=True)
        (self.project / '.gitignore').write_text('.env\n.env.*\n!.env.local\n!.env.*.example\nreports/cross-check/*/*\n.claude/worktrees/\n')
        self.assertEqual(bootstrap.integration_gaps(self.source, self.project), [])

    def test_formatters_must_exclude_pack_files(self):
        hooks = ('repos:\n  - repo: https://github.com/astral-sh/ruff-pre-commit\n    hooks:\n      - id: ruff\n'
                 '      - id: ruff-format\n{exclude}  - repo: local\n    hooks:\n      - id: sync-agent-pack\n'
                 '        entry: python3 scripts/sync_agents.py --fail-on-change\n')
        precommit = self.project / '.pre-commit-config.yaml'

        def gaps(exclude):
            precommit.write_text(hooks.format(exclude=exclude))
            return [g for g in bootstrap.integration_gaps(self.source, self.project) if g.startswith('.pre-commit')]

        self.assertIn('from ruff, ruff-format', gaps('')[0])
        partial = gaps('        exclude: ^scripts/(sync_agents|bootstrap)\\.py$\n')
        self.assertIn('scripts/agent_runners.py', partial[0])
        self.assertNotIn('scripts/sync_agents.py', partial[0])
        self.assertEqual(gaps("        exclude: '^(scripts/|\\.agents/skills/)'\n"), [])
        self.assertEqual(gaps('        exclude: |\n            (?x)^(\n                scripts/.*|\n'
                              '                \\.agents/skills/.*\n            )$\n'), [])

    def test_preview_requires_target(self):
        with self.assertRaisesRegex(ValueError, '--target'):
            bootstrap.bootstrap(None, preview=True)
        with self.assertRaisesRegex(ValueError, '--target'):
            bootstrap.bootstrap(None, upgrade=True)

    def run_upgrade(self, preview=False):
        with patch.object(bootstrap, 'ROOT', self.source), contextlib.redirect_stdout(io.StringIO()) as out:
            code = bootstrap.bootstrap(self.project, preview, upgrade=True)
        return code, out.getvalue()

    def exclude(self, *names):
        config = json.loads((self.project / 'config/agent-pack.json').read_text())
        config['skills'] = {'exclude': list(names)}
        (self.project / 'config/agent-pack.json').write_text(json.dumps(config, indent=2) + '\n')

    def install_with_exclude(self, *names):
        (self.project / 'config').mkdir()
        (self.project / 'config/agent-pack.json').write_text('{}\n')
        self.exclude(*names)
        self.assertEqual(self.run_bootstrap()[0], 0)

    def test_excluded_skills_are_not_copied_or_generated(self):
        # ap-ui-mockup is a plain skill folder, ap-usage a shared command that sync turns into a skill.
        self.install_with_exclude('ap-ui-mockup', 'ap-usage')
        for rel in ('.agents/skills/ap-ui-mockup', '.agents/skills/ap-usage', 'config/commands/ap-usage.md'):
            self.assertFalse((self.project / rel).exists(), rel)
        self.assertTrue((self.project / '.agents/skills/ap-whats-left/SKILL.md').is_file())
        lock = json.loads((self.project / bootstrap.LOCK).read_text())['files']
        self.assertFalse([rel for rel in lock if 'ap-ui-mockup' in rel or 'ap-usage' in rel])
        self.assertNotIn('ap-usage', (self.project / 'opencode.json').read_text())

    def test_upgrade_removes_unchanged_copies_of_a_skill_now_excluded(self):
        self.assertEqual(self.run_bootstrap()[0], 0)
        self.assertTrue((self.project / '.agents/skills/ap-ui-mockup/SKILL.md').is_file())
        self.assertTrue((self.project / '.agents/skills/ap-usage/SKILL.md').is_file())
        self.exclude('ap-ui-mockup', 'ap-usage')
        self.assertEqual(self.run_upgrade()[0], 0)
        for rel in ('.agents/skills/ap-ui-mockup', '.agents/skills/ap-usage', 'config/commands/ap-usage.md'):
            self.assertFalse((self.project / rel).exists(), rel)
        self.assertEqual(self.run_upgrade()[0], 0)  # nothing left to do

    def test_upgrade_keeps_and_reports_an_edited_copy_of_an_excluded_skill(self):
        self.assertEqual(self.run_bootstrap()[0], 0)
        plain = self.project / '.agents/skills/ap-ui-mockup/SKILL.md'
        plain.write_text(plain.read_text() + '\nProject edit.\n')
        generated = self.project / '.agents/skills/ap-usage/SKILL.md'
        generated.write_text(generated.read_text() + '\nProject edit.\n')
        self.exclude('ap-ui-mockup', 'ap-usage')
        code, out = self.run_upgrade(preview=True)
        self.assertEqual(code, 0, out)
        self.assertIn('KEPT (edited copy of a skill left out', out)
        self.assertIn('.agents/skills/ap-ui-mockup/SKILL.md', out)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.run_upgrade()[0], 0)
        self.assertIn('Project edit.', plain.read_text())
        self.assertIn('Project edit.', generated.read_text())
        self.assertIn('skill ap-usage is left out', err.getvalue())
        self.assertFalse((self.project / 'config/commands/ap-usage.md').exists())
        lock = json.loads((self.project / bootstrap.LOCK).read_text())['files']
        self.assertFalse([rel for rel in lock if 'ap-ui-mockup' in rel])

    def test_a_plain_bootstrap_after_an_exclude_keeps_the_lock_entries_so_an_upgrade_removes_them(self):
        self.assertEqual(self.run_bootstrap()[0], 0)
        self.exclude('ap-ui-mockup')
        self.assertEqual(self.run_bootstrap()[0], 0)
        lock = json.loads((self.project / bootstrap.LOCK).read_text())['files']
        self.assertIn('.agents/skills/ap-ui-mockup/SKILL.md', lock)
        self.assertEqual(self.run_upgrade()[0], 0)
        self.assertFalse((self.project / '.agents/skills/ap-ui-mockup').exists())
        lock = json.loads((self.project / bootstrap.LOCK).read_text())['files']
        self.assertFalse([rel for rel in lock if 'ap-ui-mockup' in rel])

    def test_an_upgrade_that_removes_a_command_passes_while_auto_commands_still_names_it(self):
        # #313: the pack removed /ap-preflight, and config/agent-pack.json is the project's: its auto_commands may still
        # name the command. The sync of the upgrade failed on the unknown name and the upgrade was rolled back.
        retired = self.source / 'config/commands/ap-preflight.md'
        shutil.rmtree(self.source / '.agents/skills/ap-preflight', ignore_errors=True)   # generated; gone with the command
        retired.write_text('---\ndescription: Retired\n---\n\nRetired.\n')
        self.assertEqual(self.run_bootstrap()[0], 0)
        path = self.project / 'config/agent-pack.json'
        config = json.loads(path.read_text())
        config.setdefault('invocation', {})['auto_commands'] = ['ap-handoff', 'ap-preflight']
        path.write_text(json.dumps(config, indent=2) + '\n')
        sa.sync_pack(self.project)
        self.assertTrue((self.project / '.agents/skills/ap-preflight/SKILL.md').exists())
        retired.unlink()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, _ = self.run_upgrade()
        self.assertEqual(code, 0)
        self.assertFalse((self.project / 'config/commands/ap-preflight.md').exists())
        self.assertFalse((self.project / '.agents/skills/ap-preflight').exists())
        self.assertIn('invocation.auto_commands names ap-preflight, which the pack removed; delete the name from '
                      'config/agent-pack.json', err.getvalue())
        self.assertEqual(sa.sync_pack(self.project, check=True), [])
        # The project's file stays as it wrote it, and a name that never was a command is still refused.
        self.assertEqual(json.loads(path.read_text())['invocation']['auto_commands'], ['ap-handoff', 'ap-preflight'])
        config['invocation']['auto_commands'] = ['ap-handoff', 'ap-nope']
        path.write_text(json.dumps(config, indent=2) + '\n')
        with self.assertRaisesRegex(ValueError, 'names no command in config/commands: ap-nope'):
            sa.sync_pack(self.project, check=True)

    def test_an_upgrade_passes_while_auto_commands_still_names_removed_commands(self):
        names = ['ap-brainstorm', 'ap-day']
        commands = [self.source / f'config/commands/{name}.md' for name in names]
        for command in commands:
            command.write_text('---\ndescription: Old\n---\n\nOld.\n')
        self.assertEqual(self.run_bootstrap()[0], 0)
        path = self.project / 'config/agent-pack.json'
        config = json.loads(path.read_text())
        config.setdefault('invocation', {})['auto_commands'] = names
        path.write_text(json.dumps(config, indent=2) + '\n')
        sa.sync_pack(self.project)
        for command in commands:
            command.unlink()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, _ = self.run_upgrade()
        self.assertEqual(code, 0)
        for name in names:
            self.assertFalse((self.project / '.agents/skills' / name).exists())
            self.assertIn(name, err.getvalue())
        self.assertIn('which the pack removed', err.getvalue())
        self.assertEqual(sa.sync_pack(self.project, check=True), [])

    def test_a_dropped_skill_is_deleted_and_an_edited_file_of_it_is_a_conflict(self):
        skill = self.source / '.agents/skills/ap-gone'
        skill.mkdir()
        (skill / 'SKILL.md').write_text('---\nname: ap-gone\ndescription: Gone\n---\n\nGone.\n')
        (skill / 'notes.md').write_text('from the pack\n')
        self.assertEqual(self.run_bootstrap()[0], 0)
        shutil.rmtree(skill)
        edited = self.project / '.agents/skills/ap-gone/notes.md'
        edited.write_text('edited in the project\n')
        plan = dict((rel, status) for status, rel in bootstrap.upgrade_plan(self.source, self.project)[0])
        self.assertEqual(plan['.agents/skills/ap-gone/SKILL.md'], 'delete')
        self.assertEqual(plan['.agents/skills/ap-gone/notes.md'], 'conflict')
        with self.assertRaisesRegex(ValueError, 'Resolve conflicts first.*ap-gone/notes.md'):
            self.run_upgrade()
        self.assertEqual(edited.read_text(), 'edited in the project\n')
        edited.unlink()
        self.assertEqual(self.run_upgrade()[0], 0)
        self.assertFalse((self.project / '.agents/skills/ap-gone').exists())

    def test_an_upgrade_passes_while_skills_exclude_still_names_a_dropped_skill(self):
        skill = self.source / '.agents/skills/ap-gone'
        skill.mkdir()
        (skill / 'SKILL.md').write_text('---\nname: ap-gone\ndescription: Gone\n---\n\nGone.\n')
        self.install_with_exclude('ap-gone')
        shutil.rmtree(skill)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.run_upgrade()[0], 0)
        self.assertIn('skills.exclude names ap-gone', err.getvalue())
        self.assertEqual(sa.sync_pack(self.project, check=True), [])
        found = [(level, text) for level, _, text in doctor.excluded_skill_lines(self.project)]
        self.assertEqual([level for level, _ in found], ['WARN'])
        self.assertIn('ap-gone', found[0][1])

    def test_a_command_of_the_project_with_a_removed_name_gets_no_note_to_delete_it(self):
        # #313 review: the note looked only at the pack, so a project with its own config/commands/ap-preflight.md was
        # told to delete a valid auto_commands name, which would leave its command explicit-only.
        self.assertFalse((self.source / 'config/commands/ap-preflight.md').exists())
        self.assertEqual(self.run_bootstrap()[0], 0)
        (self.project / 'config/commands/ap-preflight.md').write_text('---\ndescription: Ours\n---\n\nOurs.\n')
        path = self.project / 'config/agent-pack.json'
        config = json.loads(path.read_text())
        config.setdefault('invocation', {})['auto_commands'] = ['ap-preflight']
        path.write_text(json.dumps(config, indent=2) + '\n')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, _ = self.run_upgrade()
        self.assertEqual(code, 0)
        self.assertNotIn('which the pack removed', err.getvalue())
        skill = (self.project / '.agents/skills/ap-preflight/SKILL.md').read_text()
        self.assertIn('Ours.', skill)
        self.assertNotIn('disable-model-invocation', skill)

    def test_an_edited_command_of_an_excluded_skill_keeps_its_folder(self):
        self.assertEqual(self.run_bootstrap()[0], 0)
        command = self.project / 'config/commands/ap-parallel.md'
        command.write_text(command.read_text() + '\nProject edit.\n')
        folder = [p for p in (self.project / 'config/commands/ap-parallel').rglob('*') if p.is_file()]
        self.assertTrue(folder)
        self.exclude('ap-parallel')
        config = json.loads((self.project / 'config/agent-pack.json').read_text())
        auto = config.get('invocation', {}).get('auto_commands', [])
        if 'ap-parallel' in auto:
            auto.remove('ap-parallel')
            (self.project / 'config/agent-pack.json').write_text(json.dumps(config, indent=2) + '\n')
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.run_upgrade()[0], 0)
        self.assertIn('Project edit.', command.read_text())
        for path in folder:
            self.assertTrue(path.is_file(), path)

    def test_unknown_excluded_name_warns_and_does_not_stop(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.install_with_exclude('ap-no-such-skill')
        self.assertIn('skills.exclude names ap-no-such-skill', err.getvalue())

    def test_pack_tests_stay_in_the_pack_and_an_upgrade_removes_old_copies(self):
        paths = bootstrap.pack_paths(self.source)
        self.assertIn('scripts/bootstrap.py', paths)
        self.assertTrue((self.source / 'scripts/test_bootstrap.py').is_file())
        self.assertEqual([p for p in paths if p.startswith(('scripts/test_', 'scripts/fixtures/'))], [])
        self.run_bootstrap()
        self.assertFalse((self.project / 'scripts/test_bootstrap.py').exists())
        self.assertFalse((self.project / 'scripts/fixtures').exists())
        # A project from an older pack: the unchanged copy of a test goes; an edited one is a conflict, as for any file
        # the pack dropped, so nothing edited is deleted silently.
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        for rel in ('scripts/test_old.py', 'scripts/fixtures/old/output.json'):
            (self.project / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.project / rel).write_text('from the old pack\n')
            lock['files'][rel] = bootstrap.local_hash(self.project / rel)
        (self.project / 'scripts/test_edited.py').write_text('from the old pack\n')
        lock['files']['scripts/test_edited.py'] = bootstrap.local_hash(self.project / 'scripts/test_edited.py')
        (self.project / 'scripts/test_edited.py').write_text('edited in the project\n')
        self.write_lock(lock)
        with patch.object(bootstrap, 'ROOT', self.source):
            plan = dict((rel, status) for status, rel in bootstrap.upgrade_plan(self.source, self.project)[0])
        self.assertEqual((plan['scripts/test_old.py'], plan['scripts/fixtures/old/output.json']), ('delete', 'delete'))
        self.assertEqual(plan['scripts/test_edited.py'], 'conflict')
        (self.project / 'scripts/test_edited.py').unlink()
        code, _ = self.run_upgrade()
        self.assertEqual(code, 0)
        self.assertFalse((self.project / 'scripts/test_old.py').exists())
        self.assertFalse((self.project / 'scripts/fixtures').exists())  # emptied folders go too
        self.assertTrue((self.project / 'scripts/bootstrap.py').is_file())
        self.assertNotIn('scripts/test_old.py', json.loads((self.project / bootstrap.LOCK).read_text())['files'])

    def test_files_git_ignores_in_the_pack_are_not_pack_files(self):
        # A build (setuptools writes scripts/agent_pack.egg-info) or a tool cache (mypy writes its own .gitignore)
        # left in the pack's checkout must not reach the preview, the copy, the lock or the wheel (setup.py).
        for rel, text in (('scripts/agent_pack.egg-info/PKG-INFO', 'Name: agent-pack\n'),
                          ('scripts/.mypy_cache/.gitignore', '*\n'), ('scripts/.mypy_cache/3.11/cache.db', 'x'),
                          ('scripts/new_tool.py', 'print("not committed yet")\n')):
            (self.source / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.source / rel).write_text(text)
        self.assertIn('*.egg-info/', (self.source / '.gitignore').read_text())
        self.assertIn('scripts/agent_pack.egg-info/PKG-INFO', bootstrap.pack_paths(self.source))  # no Git: a wheel
        subprocess.run(['git', 'init', '-q', str(self.source)], check=True)
        paths = bootstrap.pack_paths(self.source)
        self.assertEqual([p for p in paths if 'egg-info' in p or '.mypy_cache' in p], [])
        self.assertIn('scripts/new_tool.py', paths)  # untracked but not ignored: a file still being written
        self.assertIn('scripts/bootstrap.py', paths)
        code, out = self.run_bootstrap(preview=True)
        self.assertEqual(code, 0)
        self.assertNotIn('egg-info', out)
        self.assertNotIn('.mypy_cache', out)

    def test_the_changelog_stays_in_the_pack_and_the_preview_names_it(self):
        self.assertNotIn('docs/agent-pack-changelog.md', bootstrap.pack_paths(self.source))
        self.run_bootstrap()
        self.assertFalse((self.project / 'docs/agent-pack-changelog.md').exists())
        # A copy an older pack installed goes when unchanged, as any file the pack dropped.
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        (self.project / 'docs/agent-pack-changelog.md').write_text('old changelog\n')
        lock['files']['docs/agent-pack-changelog.md'] = bootstrap.local_hash(self.project / 'docs/agent-pack-changelog.md')
        self.write_lock(lock)
        code, out = self.run_upgrade(preview=True)
        self.assertIn(f"Changes: {self.source / 'docs/agent-pack-changelog.md'}", out)
        code, _ = self.run_upgrade()
        self.assertEqual(code, 0)
        self.assertFalse((self.project / 'docs/agent-pack-changelog.md').exists())

    def older_client_files(self):
        """The project as a pack before this one left it: agents, two plugins and the context hook of both clients."""
        self.run_bootstrap()
        plugins = [f'.opencode/plugins/agent-pack-{name}/index.ts' for name in ('context', 'session-guard')]
        agents = ['.opencode/agents/ap-reviewer.md', '.agents/agents/ap-reviewer.md']
        for rel in plugins + agents:
            (self.project / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.project / rel).write_text('old\n')
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        lock['files'].update({rel: bootstrap.local_hash(self.project / rel) for rel in plugins})
        self.write_lock(lock)
        hooks = self.project / '.agents/hooks.json'
        hooks.write_text(sa.json_text({'agent-pack-context': {}, **sa.ANTIGRAVITY_HOOKS}))
        state = json.loads((self.project / sa.STATE).read_text())
        state.update({rel: sa.digest('old\n') for rel in agents})
        state['.agents/hooks.json'] = sa.digest(hooks.read_text())
        (self.project / sa.STATE).write_text(sa.json_text(state))
        return plugins, agents

    def test_upgrade_removes_the_interactive_opencode_and_antigravity_files(self):
        plugins, agents = self.older_client_files()
        self.assertEqual(self.run_upgrade()[0], 0)
        for rel in plugins + agents:
            self.assertFalse((self.project / rel).exists(), rel)
        self.assertEqual(list(json.loads((self.project / '.agents/hooks.json').read_text())), ['agent-pack-irreversible-guard'])
        self.assertTrue((self.project / '.opencode/plugins/agent-pack-irreversible-guard/index.ts').is_file())
        self.assertFalse(set(plugins) & set(json.loads((self.project / bootstrap.LOCK).read_text())['files']))
        self.assertEqual(sa.sync_pack(self.project, check=True), [])

    def test_an_edited_retired_plugin_is_a_conflict_and_stays(self):
        plugins, _ = self.older_client_files()
        (self.project / plugins[0]).write_text('mine\n')
        before = snapshot(self.project)
        code, out = self.run_upgrade(preview=True)
        self.assertEqual(code, 1)
        self.assertRegex(out, r'CONFLICT[^\n]*\n(  [^\n]*\n)*?  ' + plugins[0])
        with self.assertRaisesRegex(ValueError, 'Resolve conflicts first'):
            self.run_upgrade()
        self.assertEqual(snapshot(self.project), before)

    def test_a_failed_upgrade_restores_the_retired_files(self):
        plugins, agents = self.older_client_files()
        with patch.object(bootstrap, 'sync_pack', side_effect=ValueError('sync broke')), \
                self.assertRaisesRegex(ValueError, 'sync broke; restored'):
            self.run_upgrade()
        for rel in plugins + agents:
            self.assertEqual((self.project / rel).read_text(), 'old\n', rel)

    def test_upgrade_three_way_plan_and_apply(self):
        self.run_bootstrap()
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        self.assertIn('scripts/sync_agents.py', lock['files'])
        self.assertNotIn('AGENTS.md', lock['files'])
        # Upstream edits, a local-only edit, an edit on both sides and a project-owned change.
        (self.source / 'docs/shared-agent-context.md').write_text('upstream docs\n')
        (self.source / 'templates/extra.md').write_text('new template\n')
        (self.source / 'templates/project-profile.md').unlink()
        (self.project / 'templates/README.md').write_text('local readme template\n')
        (self.source / 'scripts/sessions.py').write_text('# upstream\n')
        (self.project / 'scripts/sessions.py').write_text('# local\n')
        (self.source / 'CLAUDE.md').write_text('upstream claude\n')
        code, out = self.run_upgrade(preview=True)
        self.assertEqual(code, 1)
        plan, _ = bootstrap.upgrade_plan(self.source, self.project)
        statuses = {rel: status for status, rel in plan if status != 'same'}
        self.assertEqual(statuses, {'docs/shared-agent-context.md': 'update', 'templates/extra.md': 'add',
                                    'templates/project-profile.md': 'delete', 'templates/README.md': 'kept',
                                    'scripts/sessions.py': 'conflict', 'CLAUDE.md': 'review'})
        before = snapshot(self.project)
        with self.assertRaisesRegex(ValueError, 'scripts/sessions.py'):
            self.run_upgrade()
        self.assertEqual(snapshot(self.project), before)
        (self.project / 'scripts/sessions.py').write_text('# upstream\n')
        _, out = self.run_upgrade()
        self.assertIn('CLAUDE.md', out)
        self.assertEqual((self.project / 'docs/shared-agent-context.md').read_text(), 'upstream docs\n')
        self.assertEqual((self.project / 'templates/extra.md').read_text(), 'new template\n')
        self.assertFalse((self.project / 'templates/project-profile.md').exists())
        self.assertEqual((self.project / 'templates/README.md').read_text(), 'local readme template\n')
        self.assertNotEqual((self.project / 'CLAUDE.md').read_text(), 'upstream claude\n')
        self.assertEqual(sa.sync_pack(self.project, check=True), [])
        # The kept file keeps its old base, so a later upstream change is a conflict, not an overwrite.
        (self.source / 'templates/README.md').write_text('upstream readme template\n')
        plan, _ = bootstrap.upgrade_plan(self.source, self.project)
        self.assertIn(('conflict', 'templates/README.md'), plan)

    def test_upgrade_keeps_pending_review_until_merged_or_accepted(self):
        self.run_bootstrap()
        rel = 'config/parallel.json'
        old_hash = json.loads((self.project / bootstrap.LOCK).read_text())['project_owned'][rel]
        updated = json.loads((self.source / rel).read_text())
        updated['max_lines'] = 5
        (self.source / rel).write_text(json.dumps(updated, indent=2) + '\n')
        new_hash = bootstrap.pack_hash(self.source, rel)

        # Not-merged case: REVIEW stays visible across upgrades while the local file differs from the pack.
        _, preview1 = self.run_upgrade(preview=True)
        self.assertIn(rel, preview1)
        self.run_upgrade()
        self.assertEqual(json.loads((self.project / rel).read_text())['max_lines'], 6)
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        self.assertEqual(lock['project_owned'][rel], old_hash)
        self.assertEqual(lock['pending_reviews'][rel], new_hash)
        plan, _ = bootstrap.upgrade_plan(self.source, self.project)
        self.assertIn(('review', rel), plan)

        # Merged case: when the project adopts the pack's copy, REVIEW disappears and the lock updates.
        (self.project / rel).write_text((self.source / rel).read_text())
        plan, _ = bootstrap.upgrade_plan(self.source, self.project)
        self.assertNotIn(('review', rel), plan)
        self.run_upgrade()
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        self.assertEqual(lock['project_owned'][rel], new_hash)
        self.assertNotIn('pending_reviews', lock)

        # Explicit accept case: customised file accepted with --accept-review clears pending_reviews.
        updated['max_lines'] = 4
        (self.source / rel).write_text(json.dumps(updated, indent=2) + '\n')
        accepted_hash = bootstrap.pack_hash(self.source, rel)
        self.run_upgrade()
        self.assertEqual(json.loads((self.project / bootstrap.LOCK).read_text())['pending_reviews'][rel], accepted_hash)
        # Accept from inside the project (without --target), using pending_reviews in the lock.
        with patch.object(bootstrap, 'ROOT', self.project), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(bootstrap.bootstrap(accept_review=[rel]), 0)
        self.assertIn(f'Accepted review: {rel}', out.getvalue())
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        self.assertEqual(lock['project_owned'][rel], accepted_hash)
        self.assertNotIn('pending_reviews', lock)
        self.assertNotIn(('review', rel), bootstrap.upgrade_plan(self.source, self.project)[0])
        with patch.object(bootstrap, 'ROOT', self.project), self.assertRaisesRegex(ValueError, 'no pending review'):
            bootstrap.bootstrap(accept_review=[rel])

        # Accept from the pack with --target and invalid inputs.
        updated['max_lines'] = 3
        (self.source / rel).write_text(json.dumps(updated, indent=2) + '\n')
        self.run_upgrade()
        with patch.object(bootstrap, 'ROOT', self.source), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(bootstrap.bootstrap(self.project, accept_review=[rel]), 0)
        self.assertEqual(json.loads((self.project / bootstrap.LOCK).read_text())['project_owned'][rel],
                         bootstrap.pack_hash(self.source, rel))
        with patch.object(bootstrap, 'ROOT', self.source), self.assertRaisesRegex(ValueError, 'not a project-owned'):
            bootstrap.bootstrap(self.project, accept_review=['scripts/sync_agents.py'])
        with patch.object(bootstrap, 'ROOT', self.source), self.assertRaisesRegex(ValueError, '--preview'):
            bootstrap.bootstrap(self.project, preview=True, accept_review=[rel])

    def test_recover_goes_alone(self):
        self.run_bootstrap()
        for given in ({'upgrade': True}, {'accept_review': ['README.md']}):
            with patch.object(bootstrap, 'ROOT', self.source), self.assertRaisesRegex(ValueError, '--recover runs alone'):
                bootstrap.bootstrap(self.project, recover=True, **given)

    def test_an_interrupted_run_names_the_command_that_recovers(self):
        with patch.object(bootstrap, 'sync_pack', side_effect=KeyboardInterrupt('killed')):
            with self.assertRaises(KeyboardInterrupt):
                self.run_bootstrap()
        self.assertTrue(bootstrap.journal_path(self.project).is_file())
        for given in ({}, {'accept_review': ['README.md']}):   # init and accept-review have no --recover of their own
            with patch.object(bootstrap, 'ROOT', self.source), self.assertRaisesRegex(ValueError, 'agent-pack upgrade --recover'):
                bootstrap.bootstrap(self.project, **given)

    def test_crash_journal_recovers_after_copy_sync_or_before_lock_and_keeps_local_edits(self):
        self.run_bootstrap()
        orig_docs = (self.project / 'docs/shared-agent-context.md').read_text()
        orig_ver = (self.project / 'config/agent-pack.version').read_text()
        (self.source / 'docs/shared-agent-context.md').write_text('new docs\n')
        (self.source / 'config/agent-pack.version').write_text('9.9.9\n')

        # 1. Simulate a hard kill (KeyboardInterrupt bypasses except Exception) right after copying, before sync.
        with patch.object(bootstrap, 'sync_pack', side_effect=KeyboardInterrupt('killed')):
            with self.assertRaises(KeyboardInterrupt):
                self.run_upgrade()
        self.assertTrue(bootstrap.journal_path(self.project).is_file())
        # User edits one file locally after the crash.
        (self.project / 'docs/shared-agent-context.md').write_text('local edit after crash\n')
        code, preview_out = self.run_upgrade(preview=True)
        self.assertEqual(code, 1)
        self.assertIn('Restorable safely: config/agent-pack.version', preview_out)
        self.assertIn('Kept (local edits after interruption): docs/shared-agent-context.md', preview_out)
        with self.assertRaisesRegex(ValueError, '--recover'):
            self.run_upgrade()
        with patch.object(bootstrap, 'ROOT', self.source), contextlib.redirect_stdout(io.StringIO()) as rec_out:
            self.assertEqual(bootstrap.bootstrap(self.project, recover=True), 0)
        self.assertIn('Recovered 1 file(s); kept 1 local edit(s).', rec_out.getvalue())
        self.assertEqual((self.project / 'config/agent-pack.version').read_text(), orig_ver)
        self.assertEqual((self.project / 'docs/shared-agent-context.md').read_text(), 'local edit after crash\n')
        self.assertFalse(bootstrap.journal_path(self.project).is_file())

        # Restore docs to original, then test 2. interrupt after sync (right before write_lock).
        (self.project / 'docs/shared-agent-context.md').write_text(orig_docs)
        with patch.object(bootstrap, 'write_lock', side_effect=KeyboardInterrupt('killed before lock')):
            with self.assertRaises(KeyboardInterrupt):
                self.run_upgrade()
        report = bootstrap.inspect_journal(self.project)
        self.assertEqual(report['stage'], 'writing-lock')
        self.assertIn('config/agent-pack.version', report['restorable'])
        with patch.object(bootstrap, 'ROOT', self.source), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(bootstrap.bootstrap(self.project, recover=True), 0)
        self.assertEqual((self.project / 'config/agent-pack.version').read_text(), orig_ver)
        self.assertEqual((self.project / 'docs/shared-agent-context.md').read_text(), orig_docs)
        self.assertEqual(sa.sync_pack(self.project, check=True), [])

    def recover(self):
        with patch.object(bootstrap, 'ROOT', self.source), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(bootstrap.bootstrap(self.project, recover=True), 0)
        return out.getvalue()

    def kill_before_the_journal_goes(self):
        """Run an upgrade that is killed after write_lock and before the journal is removed."""
        real = Path.unlink
        # bootstrap resolves the target, and the temporary folder of macOS lies behind a link (/var).
        journal = bootstrap.journal_path(self.project.resolve())

        def unlink(path, *args, **kwargs):
            if path == journal:
                raise KeyboardInterrupt('killed')
            return real(path, *args, **kwargs)
        with patch.object(Path, 'unlink', unlink), self.assertRaises(KeyboardInterrupt):
            self.run_upgrade()
        self.assertTrue(bootstrap.journal_path(self.project).is_file())

    def test_recover_after_the_lock_was_written_keeps_the_finished_upgrade(self):
        self.run_bootstrap()
        (self.source / 'config/agent-pack.version').write_text('9.9.9\n')
        self.kill_before_the_journal_goes()
        lock = (self.project / bootstrap.LOCK).read_text()
        self.assertEqual(json.loads(lock)['pack_version'], '9.9.9')
        with patch.object(bootstrap, 'ROOT', self.source), self.assertRaisesRegex(ValueError, '--recover'):
            bootstrap.bootstrap(self.project, accept_review=['config/parallel.json'])  # it would change the lock
        self.assertIn('had finished', self.run_upgrade(preview=True)[1])
        self.assertIn('had finished', self.recover())
        self.assertEqual((self.project / 'config/agent-pack.version').read_text(), '9.9.9\n')
        self.assertEqual((self.project / bootstrap.LOCK).read_text(), lock)
        self.assertFalse(bootstrap.journal_path(self.project).is_file())
        self.assertEqual(sa.sync_pack(self.project, check=True), [])

    def test_recover_classifies_files_after_the_sync_rollback(self):
        (self.project / 'AGENTS.md').unlink()  # the install copies the pack's, then sync writes its block into it
        with patch.object(bootstrap, 'write_lock', side_effect=KeyboardInterrupt('killed')), \
                self.assertRaises(KeyboardInterrupt):
            self.run_bootstrap()
        self.assertTrue((self.project / 'AGENTS.md').is_file())
        out = self.recover()
        self.assertFalse((self.project / 'AGENTS.md').exists())
        self.assertIn('kept 0 local edit(s)', out)

    def customised(self, max_lines):
        """The pack's config/parallel.json changes; the project keeps its own copy."""
        rel = 'config/parallel.json'
        data = json.loads((self.source / rel).read_text())
        (self.source / rel).write_text(json.dumps({**data, 'max_lines': max_lines}, indent=2) + '\n')
        return bootstrap.pack_hash(self.source, rel)

    def lock_reviews(self, rel='config/parallel.json'):
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        return lock['project_owned'][rel], lock.get('pending_reviews', {}).get(rel)

    def test_accepting_a_review_with_a_newer_pack_keeps_the_newer_change_listed(self):
        rel = 'config/parallel.json'
        for upgrade in (False, True):
            with self.subTest(upgrade=upgrade):
                self.tearDown()
                self.setUp()
                self.run_bootstrap()
                second = self.customised(5)
                self.run_upgrade()
                third = self.customised(4)
                with patch.object(bootstrap, 'ROOT', self.source), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(bootstrap.bootstrap(self.project, upgrade=upgrade, accept_review=[rel]), 0)
                self.assertEqual(self.lock_reviews(), (second, third if upgrade else None))
                self.assertIn(('review', rel), bootstrap.upgrade_plan(self.source, self.project)[0])

    def test_accepting_an_older_review_shows_the_review_of_a_pack_that_went_back(self):
        self.run_bootstrap()
        rel = 'config/parallel.json'
        first = (self.source / rel).read_text()
        (self.project / rel).write_text('{"max_lines": 2}\n')
        self.customised(5)
        self.run_upgrade()
        (self.source / rel).write_text(first)
        with patch.object(bootstrap, 'ROOT', self.source), contextlib.redirect_stdout(io.StringIO()) as out:
            bootstrap.bootstrap(self.project, preview=True, upgrade=True, accept_review=[rel])
        self.assertIn(f'merge by hand) (1):\n  {rel}\n', out.getvalue())

    def test_recover_stops_at_an_older_journal_whose_lock_changed(self):
        self.run_bootstrap()
        (self.source / 'config/agent-pack.version').write_text('9.9.9\n')
        self.kill_before_the_journal_goes()
        path = bootstrap.journal_path(self.project)
        journal = json.loads(path.read_text())
        journal['files'][bootstrap.LOCK]['expected_after_sha256'] = None  # as an older pack wrote it
        bootstrap.write_journal(self.project, journal)
        for deleted in (False, True):
            if deleted:
                (self.project / bootstrap.LOCK).unlink()
            before = snapshot(self.project)
            with self.subTest(deleted=deleted), patch.object(bootstrap, 'ROOT', self.source), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    self.assertRaisesRegex(ValueError, 'does not say whether the run finished'):
                bootstrap.bootstrap(self.project, recover=True)
            self.assertEqual(snapshot(self.project), before)

    def test_a_plain_install_over_an_installed_project_keeps_the_pending_review(self):
        self.run_bootstrap()
        self.customised(5)
        self.run_upgrade()
        before = self.lock_reviews()
        self.assertIsNotNone(before[1])
        with patch.object(bootstrap, 'inventory', return_value=[]):
            self.run_bootstrap()
        self.assertEqual(self.lock_reviews(), before)

    def test_a_pack_ignored_by_the_project_around_it_is_whole(self):
        subprocess.run(['git', 'init', '-q', str(self.project)], check=True)
        (self.project / '.gitignore').write_text('.venv/\n')
        inside = self.project / '.venv/pack'
        shutil.copytree(self.source, inside, symlinks=True)
        self.assertEqual(bootstrap.pack_paths(inside), bootstrap.pack_paths(self.source))
        # In the pack's own checkout the ignored files still stay out.
        subprocess.run(['git', 'init', '-q', str(inside)], check=True)
        (inside / '.gitignore').write_text('scripts/doctor.py\n')
        self.assertNotIn('scripts/doctor.py', bootstrap.pack_paths(inside))

    def test_recover_rolls_back_a_sync_killed_after_its_first_generated_file(self):
        self.run_bootstrap()
        rel, agent = 'config/subagents/ap-reviewer.md', '.claude/agents/ap-reviewer.md'
        old_agent = (self.project / agent).read_text()
        (self.source / rel).write_text('Fixed reviewer prompt.\n')
        real, written = sb.install_target, []

        def install_then_die(path, target):
            if written:
                raise KeyboardInterrupt('killed')  # a hard kill skips every except Exception rollback
            written.append(path)
            real(path, target)
        with patch.object(sb, 'install_target', install_then_die), self.assertRaises(KeyboardInterrupt):
            self.run_upgrade()
        self.assertTrue(written)
        self.assertEqual(len(bootstrap.inspect_journal(self.project)['sync_runs']), 1)
        with patch.object(bootstrap, 'ROOT', self.source), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(bootstrap.bootstrap(self.project, recover=True), 0)
        self.assertEqual((self.project / agent).read_text(), old_agent)
        self.assertNotEqual((self.project / rel).read_text(), 'Fixed reviewer prompt.\n')
        self.assertEqual(sa.sync_pack(self.project, check=True), [])
        self.assertFalse(bootstrap.journal_path(self.project).is_file())

    def test_handwritten_antigravity_files_are_conflicts_on_install_and_upgrade(self):
        paths = ['.agents/hooks.json', '.agents/mcp_config.json']
        def write_by_hand():
            for rel in paths:
                (self.project / rel).parent.mkdir(parents=True, exist_ok=True)
                (self.project / rel).write_text('own\n')
        write_by_hand()
        code, out = self.run_bootstrap(preview=True)
        self.assertEqual(code, 1)
        for rel in paths:
            self.assertIn(rel, out)
            (self.project / rel).unlink()
        self.run_bootstrap()
        # A project of a pack without Antigravity: its state does not list these outputs.
        state = self.project / sa.STATE
        state.write_text(sa.json_text({rel: value for rel, value in json.loads(state.read_text()).items()
                                       if rel not in paths}))
        write_by_hand()
        before = snapshot(self.project)
        code, out = self.run_upgrade(preview=True)
        self.assertEqual(code, 1)
        for rel in paths:
            self.assertIn(rel, out)
        with self.assertRaisesRegex(ValueError, r'Resolve conflicts first.*\.agents/hooks\.json'):
            self.run_upgrade()
        self.assertEqual(snapshot(self.project), before)
        # An install over the existing state finds them too.
        conflicts = {rel for status, rel in bootstrap.inventory(self.source, self.project) if status == 'conflict'}
        self.assertLessEqual(set(paths), conflicts)
        # Sync takes over a file with the content it would write.
        for rel in paths:
            (self.project / rel).write_text(sa.desired(self.project)[rel])
        self.assertEqual(self.run_upgrade(preview=True)[0], 0)
        for rel in paths:
            (self.project / rel).unlink()
        self.assertEqual(self.run_upgrade(preview=True)[0], 0)
        self.run_upgrade()
        self.assertIn('agent-pack-irreversible-guard', (self.project / '.agents/hooks.json').read_text())
        self.assertEqual(sa.sync_pack(self.project, check=True), [])

    def test_an_always_on_rule_with_trigger_stops_an_upgrade_preview(self):
        self.run_bootstrap()
        rule = self.project / '.agents/rules/own.md'
        rule.write_text('---\nalwaysApply: true\ntrigger: always_on\n---\nOwn.\n')
        before = snapshot(self.project)
        for preview in (True, False):
            with self.assertRaisesRegex(ValueError, r'own\.md: an alwaysApply rule cannot have trigger'):
                self.run_upgrade(preview=preview)
        self.assertEqual(snapshot(self.project), before)

    def test_lock_records_the_pack_version_and_upgrade_shows_it(self):
        self.run_bootstrap()
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        self.assertEqual(lock['pack_version'], (self.source / 'config/agent-pack.version').read_text().strip())
        (self.source / 'config/agent-pack.version').write_text('9.9.9\n')
        _, out = self.run_upgrade(preview=True)
        self.assertIn(f"Pack version: {lock['pack_version']} -> 9.9.9", out)
        lock['pack_version'] = 1
        (self.project / bootstrap.LOCK).write_text(json.dumps(lock))
        with self.assertRaisesRegex(ValueError, 'pack_version'):
            self.run_upgrade(preview=True)

    def test_upgrade_adds_a_new_project_owned_file_once(self):
        self.run_bootstrap()
        rel = '.pre-commit-config.yaml'
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        del lock['project_owned'][rel]  # a lock from a pack without the file
        (self.project / bootstrap.LOCK).write_text(json.dumps(lock))
        (self.project / rel).unlink()
        self.assertIn(('add', rel), bootstrap.upgrade_plan(self.source, self.project)[0])
        self.run_upgrade()
        self.assertEqual((self.project / rel).read_bytes(), (self.source / rel).read_bytes())
        # Deleted by the project after the lock knows it: not added again.
        (self.project / rel).unlink()
        self.assertNotIn(('add', rel), bootstrap.upgrade_plan(self.source, self.project)[0])

    def test_upgrade_adds_the_parallel_settings_once(self):
        self.run_bootstrap()
        rel = 'config/parallel.json'
        self.assertEqual((self.project / rel).read_bytes(), (self.source / rel).read_bytes())
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        del lock['project_owned'][rel]  # a lock from a pack before 0.91.0
        self.write_lock(lock)
        (self.project / rel).unlink()
        self.assertIn(('add', rel), bootstrap.upgrade_plan(self.source, self.project)[0])
        self.run_upgrade()
        self.assertTrue((self.project / rel).is_file())
        # The project's own settings are kept by a later upgrade.
        (self.project / rel).write_text('{"max_lines": 1}\n')
        self.run_upgrade()
        self.assertEqual((self.project / rel).read_text(), '{"max_lines": 1}\n')

    def test_upgrade_adds_the_agent_settings_only_where_nothing_derives_them(self):
        self.run_bootstrap()
        rel = 'config/agents.json'
        self.assertIn(rel, bootstrap.PACK_FILES)
        self.assertIn(rel, bootstrap.PROJECT_OWNED)
        self.assertEqual((self.project / rel).read_bytes(), (self.source / rel).read_bytes())
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        del lock['project_owned'][rel]  # a lock from a pack before 0.98.0
        self.write_lock(lock)
        (self.project / rel).unlink()
        # The project's config/cross-check.json keeps saying which agents run, as before the file existed.
        self.assertNotIn(('add', rel), bootstrap.upgrade_plan(self.source, self.project)[0])
        self.run_upgrade()
        self.assertFalse((self.project / rel).exists())
        # Without config/cross-check.json nothing derives it: copied as any new project-owned file.
        self.write_lock(lock)
        (self.project / 'config/cross-check.json').unlink()
        self.assertIn(('add', rel), bootstrap.upgrade_plan(self.source, self.project)[0])

    def test_a_project_owned_file_the_project_lacks_gets_no_review(self):
        # #46: a project that derives config/agents.json from config/cross-check.json has no such file, so a later
        # pack change to it has nothing to merge.
        self.run_bootstrap()
        rel = 'config/agents.json'
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        del lock['project_owned'][rel]  # a lock from a pack before 0.98.0
        self.write_lock(lock)
        (self.project / rel).unlink()
        self.run_upgrade()
        self.assertFalse((self.project / rel).exists())
        updated = json.loads((self.source / rel).read_text())
        updated['changed_by_the_pack'] = True
        (self.source / rel).write_text(json.dumps(updated, indent=2) + '\n')
        self.assertNotIn(('review', rel), bootstrap.upgrade_plan(self.source, self.project)[0])
        self.run_upgrade()
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        self.assertNotIn(rel, lock.get('pending_reviews', {}))
        self.assertEqual(lock['project_owned'][rel], bootstrap.pack_hash(self.source, rel))
        self.assertFalse((self.project / rel).exists())
        # A lock that already records such a review (written before the fix) loses it on the next upgrade.
        lock['pending_reviews'] = {rel: lock['project_owned'][rel]}
        lock['project_owned'][rel] = '0' * 64
        self.write_lock(lock)
        self.run_upgrade()
        self.assertNotIn('pending_reviews', json.loads((self.project / bootstrap.LOCK).read_text()))

    def test_upgrade_keeps_a_customised_parallel_settings_file_without_the_new_keys(self):
        self.run_bootstrap()
        rel = 'config/parallel.json'
        old = {'max_lines': 2, 'push': 'backup', 'test_lock': 'flock /tmp/p-tests.lock'}  # a file from before 0.95.0
        (self.project / rel).write_text(json.dumps(old))
        template = json.loads((self.source / rel).read_text())
        template['new_setting'] = True  # the pack's next version adds a key
        (self.source / rel).write_text(json.dumps(template))
        self.assertIn(('review', rel), bootstrap.upgrade_plan(self.source, self.project)[0])
        self.run_upgrade()
        self.assertEqual(json.loads((self.project / rel).read_text()), old)
        check_parallel_config(self, self.project)  # still valid: the missing keys take the command's defaults

    def write_lock(self, lock):
        (self.project / bootstrap.LOCK).write_text(json.dumps(lock))

    def test_subagent_prompts_are_pack_files_and_inline_prompts_still_sync(self):
        self.assertIn('config/subagents', bootstrap.PACK_TREES)
        rel, config = 'config/subagents/ap-reviewer.md', 'config/agent-pack.json'
        self.run_bootstrap()
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        self.assertIn(rel, lock['files'])
        prompt = (self.project / rel).read_text().strip()
        self.assertTrue((self.project / '.claude/agents/ap-reviewer.md').read_text().endswith('\n\n' + prompt + '\n'))
        # A prompt fix in the pack reaches the project on upgrade, though config/agent-pack.json is project-owned.
        (self.source / rel).write_text('Fixed reviewer prompt.\n')
        self.run_upgrade()
        self.assertTrue((self.project / '.claude/agents/ap-reviewer.md').read_text().endswith('\n\nFixed reviewer prompt.\n'))
        # A project from a pack with inline prompts: its config stays as it is (REVIEW) and keeps syncing.
        agents = json.loads((self.project / config).read_text())
        for name, agent in agents['agents'].items():
            agent['prompt'] = f'Old {name} prompt.'
            del agent['prompt_file']
        (self.project / config).write_text(json.dumps(agents, indent=2) + '\n')
        shutil.rmtree(self.project / 'config/subagents')
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        lock['files'] = {path: value for path, value in lock['files'].items() if not path.startswith('config/subagents/')}
        lock['project_owned'][config] = bootstrap.local_hash(self.project / config)
        self.write_lock(lock)
        plan, _ = bootstrap.upgrade_plan(self.source, self.project)
        self.assertIn(('add', rel), plan)
        self.assertIn(('review', config), plan)
        self.run_upgrade()
        self.assertIn('"prompt": "Old ap-reviewer prompt."', (self.project / config).read_text())
        self.assertTrue((self.project / rel).is_file())
        self.assertTrue((self.project / '.claude/agents/ap-reviewer.md').read_text().endswith('\n\nOld ap-reviewer prompt.\n'))
        self.assertEqual(sa.sync_pack(self.project, check=True), [])

    def test_upgrade_accepts_a_prompt_file_that_only_the_new_pack_ships(self):
        # A project already names the pack's next prompt file (renamed agent keys merged by hand before the upgrade).
        self.run_bootstrap()
        rel, config = 'config/subagents/ap-extra.md', 'config/agent-pack.json'
        (self.source / rel).write_text('Extra prompt.\n')
        agents = json.loads((self.project / config).read_text())
        agents['agents']['ap-extra'] = {'description': 'Extra.', 'prompt_file': rel}
        (self.project / config).write_text(json.dumps(agents, indent=2) + '\n')
        self.assertFalse((self.project / rel).exists())
        self.run_upgrade(preview=True)
        self.run_upgrade()
        self.assertTrue((self.project / '.claude/agents/ap-extra.md').read_text().endswith('\n\nExtra prompt.\n'))
        self.assertEqual(sa.sync_pack(self.project, check=True), [])
        # A prompt file that neither the project nor the pack has is still refused before anything is written.
        agents['agents']['ap-missing'] = {'description': 'Missing.', 'prompt_file': 'config/subagents/ap-missing.md'}
        (self.project / config).write_text(json.dumps(agents, indent=2) + '\n')
        before = snapshot(self.project)
        with self.assertRaisesRegex(ValueError, 'ap-missing: prompt_file not found'):
            self.run_upgrade()
        self.assertEqual(snapshot(self.project), before)

    def test_a_symlinked_legacy_hook_is_replaced_as_sync_migrate_does(self):
        rel = '.codex/hooks.json'
        (self.project / '.codex').mkdir()
        # A link to the project's own hook is a conflict.
        (self.project / '.codex/own.json').write_text('{"hooks": {}}')
        (self.project / rel).symlink_to('own.json')
        self.assertIn(('conflict', rel), bootstrap.unmanaged_outputs(self.source, self.project))
        # So is a legacy hook that is not UTF-8, which sync cannot read.
        (self.project / '.codex/own.json').write_bytes(
            b'{"command": "python3 \\"${CLAUDE_PROJECT_DIR}/scripts/notify.py\\" --hook", "x": "\xff"}')
        self.assertIn(('conflict', rel), bootstrap.unmanaged_outputs(self.source, self.project))
        (self.project / rel).unlink()
        (self.project / '.codex/imported.json').write_text(
            '{"command": "python3 \\"${CLAUDE_PROJECT_DIR}/scripts/notify.py\\" --hook"}')
        (self.project / rel).symlink_to('imported.json')
        plan = bootstrap.unmanaged_outputs(self.source, self.project)
        self.assertIn(('legacy-hook', rel), plan)
        self.assertNotIn(('conflict', rel), plan)
        self.assertEqual(self.run_bootstrap()[0], 0)
        self.assertFalse((self.project / rel).is_symlink())
        self.assertEqual((self.project / rel).read_text(), sa.desired(self.project)[rel])

    def test_preview_accepts_equivalent_unlisted_text_and_symlink(self):
        self.run_bootstrap()
        rel = '.claude/agents/ap-explorer.md'
        path = self.project / rel
        text = path.read_text()
        state = self.project / sa.STATE
        known = json.loads(state.read_text())
        del known[rel]
        state.write_text(json.dumps(known))
        path.write_bytes(text.replace('\n', '\r\n').encode())
        self.assertNotIn(('conflict', rel), bootstrap.unmanaged_outputs(self.source, self.project))
        self.assertEqual(self.run_upgrade(preview=True)[0], 0)
        self.run_upgrade()
        state.write_text(json.dumps(known))
        path.unlink()
        target = self.project / 'equivalent.md'
        target.write_text(text)
        path.symlink_to(target)
        self.assertEqual(self.run_upgrade(preview=True)[0], 0)
        self.run_upgrade()
        self.assertEqual(path.read_text(), text)
        self.assertEqual(target.read_text(), text)

    def test_preview_refuses_edited_listed_output_still_generated(self):
        self.run_bootstrap()
        rel = '.claude/agents/ap-explorer.md'
        path = self.project / rel
        path.write_text(path.read_text() + 'Local edit.\n')
        before = snapshot(self.project)
        code, output = self.run_upgrade(preview=True)
        self.assertEqual(code, 1)
        self.assertIn(rel, output)
        with self.assertRaisesRegex(ValueError, 'Resolve conflicts first'):
            self.run_upgrade()
        self.assertEqual(snapshot(self.project), before)

    def test_an_edited_adapter_of_a_removed_agent_is_a_conflict_in_preview(self):
        self.run_bootstrap()
        rel, config = '.claude/agents/ap-explorer.md', 'config/agent-pack.json'
        agents = json.loads((self.project / config).read_text())
        del agents['agents']['ap-explorer']
        (self.project / config).write_text(json.dumps(agents, indent=2) + '\n')
        generated = (self.project / rel).read_text()
        (self.project / rel).write_text(generated + 'Edited.\n')
        before = snapshot(self.project)
        code, out = self.run_upgrade(preview=True)
        self.assertEqual(code, 1)
        self.assertIn(rel, out)
        with self.assertRaisesRegex(ValueError, r'Resolve conflicts first.*ap-explorer\.md'):
            self.run_upgrade()
        self.assertEqual(snapshot(self.project), before)
        # A state file that is a list (sync reads it as a manifest without hashes) does not stop bootstrap.
        state = self.project / sa.STATE
        listed = state.read_text()
        state.write_text('[]\n')
        self.assertEqual(bootstrap.unmanaged_outputs(self.source, self.project), [])
        # A list has no hashes, so a listed file that sync would delete is a conflict.
        (self.project / rel).write_text(generated)
        state.write_text(json.dumps([rel]))
        self.assertIn(('conflict', rel), bootstrap.unmanaged_outputs(self.source, self.project))
        (self.project / rel).write_text(generated + 'Edited.\n')
        state.write_text(listed)
        # An edited skill of a command the project deleted is a conflict too.
        auto = json.loads((self.project / 'config/agent-pack.json').read_text())['invocation']['auto_commands']
        # A deleted command that auto_commands names would fail the sync instead, so take one it does not name.
        skill = next(path for path in json.loads(listed)
                     if path.startswith('.agents/skills/') and path.split('/')[2] not in auto)
        command = 'config/commands/' + skill.split('/')[2] + '.md'
        (self.project / command).rename(self.project / 'command.bak')
        skill_text = (self.project / skill).read_text()
        (self.project / skill).write_text(skill_text + 'Edited.\n')
        self.assertIn(('conflict', skill), bootstrap.unmanaged_outputs(self.source, self.project))
        (self.project / 'command.bak').rename(self.project / command)
        (self.project / skill).write_text(skill_text)
        # Unedited, sync deletes it.
        (self.project / rel).write_text(generated)
        self.assertEqual(self.run_upgrade(preview=True)[0], 0)
        self.run_upgrade()
        self.assertFalse((self.project / rel).exists())

    def test_an_unlisted_agent_file_is_compared_with_the_prompt_the_upgrade_leaves(self):
        self.run_bootstrap()
        rel, prompt = '.claude/agents/ap-reviewer.md', 'config/subagents/ap-reviewer.md'
        old = (self.project / prompt).read_text().strip()
        generated = (self.project / rel).read_text()
        state = self.project / sa.STATE
        unlisted = {path: value for path, value in json.loads(state.read_text()).items() if path != rel}

        def unlist(text):
            state.write_text(sa.json_text(unlisted))
            (self.project / rel).write_text(generated.replace(old, text))
        # The upgrade replaces the shipped prompt; a file that already matches the new output is no conflict.
        (self.source / prompt).write_text('New reviewer prompt.\n')
        unlist('New reviewer prompt.')
        self.assertNotIn(('conflict', rel), bootstrap.upgrade_plan(self.source, self.project)[0])
        unlist(old)
        self.assertIn(('conflict', rel), bootstrap.upgrade_plan(self.source, self.project)[0])
        unlist('New reviewer prompt.')
        self.run_upgrade()
        self.assertEqual(sa.sync_pack(self.project, check=True), [])
        # An edited prompt the pack did not change is KEPT, so the project's prompt decides.
        (self.project / prompt).write_text('Own reviewer prompt.\n')
        old = 'New reviewer prompt.'
        generated = (self.project / rel).read_text()
        unlist('Own reviewer prompt.')
        plan = bootstrap.upgrade_plan(self.source, self.project)[0]
        self.assertIn(('kept', prompt), plan)
        self.assertNotIn(('conflict', rel), plan)
        unlist('New reviewer prompt.')
        self.assertIn(('conflict', rel), bootstrap.upgrade_plan(self.source, self.project)[0])
        # Another spelling of the same prompt_file is kept too.
        config = self.project / 'config/agent-pack.json'
        agents = json.loads(config.read_text())
        agents['agents']['ap-reviewer']['prompt_file'] = 'config/subagents/./ap-reviewer.md'
        config.write_text(json.dumps(agents, indent=2) + '\n')
        unlist('Own reviewer prompt.')
        self.assertNotIn(('conflict', rel), bootstrap.upgrade_plan(self.source, self.project)[0])
        # A spelling through a folder only the project has reads the pack's copy at the normalized path.
        (self.project / 'config/subagents/local').mkdir()
        agents['agents']['ap-reviewer']['prompt_file'] = 'config/subagents/local/../ap-reviewer.md'
        config.write_text(json.dumps(agents, indent=2) + '\n')
        self.assertTrue(sa.desired(self.project, pack=self.source)[rel].endswith('\n\nNew reviewer prompt.\n'))
        # A kept prompt that sync would refuse stops the preview, as before.
        (self.project / prompt).write_text('\n')
        with self.assertRaisesRegex(ValueError, 'ap-reviewer: prompt_file is empty'):
            self.run_upgrade(preview=True)

    def entry_points(self):
        """Every way into bootstrap that reads the project, each run with the test pack as ROOT where it has a target."""
        def cli_upgrade():
            err = io.StringIO()
            with patch.object(bootstrap, 'ROOT', self.source), contextlib.redirect_stderr(err), \
                    contextlib.redirect_stdout(io.StringIO()):
                code = cli.main(['upgrade', str(self.project)])
            if code:
                raise ValueError(err.getvalue())
        def self_bootstrap():
            with patch.object(bootstrap, 'ROOT', self.project), contextlib.redirect_stdout(io.StringIO()):
                bootstrap.bootstrap()
        def accept_review():
            with patch.object(bootstrap, 'ROOT', self.source), contextlib.redirect_stdout(io.StringIO()):
                bootstrap.bootstrap(self.project, accept_review=['config/parallel.json'])
        return {'install preview': lambda: self.run_bootstrap(preview=True), 'install': self.run_bootstrap,
                'upgrade preview': lambda: self.run_upgrade(preview=True), 'upgrade': self.run_upgrade,
                'accept-review': accept_review, 'self-bootstrap': self_bootstrap, 'cli upgrade': cli_upgrade}

    def assert_refused_everywhere(self, pattern):
        before = snapshot(self.project)
        for name, run in self.entry_points().items():
            with self.subTest(name), self.assertRaisesRegex(ValueError, pattern):
                run()
            self.assertEqual(snapshot(self.project), before, name)  # the lock included

    def test_a_lock_from_before_0_97_is_refused_everywhere_with_the_0_99_command(self):
        self.run_bootstrap()
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        self.assertEqual((lock['task_workflow'], lock['pack_version']), (False, (self.source / 'config/agent-pack.version').read_text().strip()))
        self.assertEqual(bootstrap.load_lock(self.project)['files'], lock['files'])  # a lock of 0.97+ reads fine
        no_key = {k: v for k, v in lock.items() if k != 'task_workflow'}
        for old, flag in (({**lock, 'task_workflow': True}, ' --no-task-workflow'), (no_key, ' --no-task-workflow'),
                          ({**lock, 'pack_version': '0.96.0'}, ''), ({**lock, 'pack_version': None}, ''),
                          ('{"version": 1, "files": {', ' --no-task-workflow')):
            (self.project / bootstrap.LOCK).write_text(old if isinstance(old, str) else json.dumps(old))
            self.assert_refused_everywhere(r'agent-pack 0\.99 first \(its scripts/bootstrap\.py --target <project> '
                                           rf'--upgrade{flag} --preview, then without --preview\)')

    def test_the_cli_prints_a_refusal_on_one_line(self):
        self.run_bootstrap()
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        self.write_lock({**lock, 'pack_version': '0.96.0'})
        err = io.StringIO()
        with patch.object(bootstrap, 'ROOT', self.source), contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(['upgrade', str(self.project)]), 1)
        self.assertRegex(err.getvalue(), r'\Aagent-pack: config/agent-pack\.lock\.json is from a pack older than 0\.97\.0 '
                                         r'\(pack_version 0\.96\.0, task_workflow false\).*0\.99 first[^\n]*\n\Z')

    def test_a_cursor_hook_kept_by_0_99_stays_in_the_lock_until_its_hook_goes(self):
        self.run_bootstrap()
        rel, settings = '.cursor/hooks/bootstrap_claude_memory.py', self.project / '.claude/settings.json'
        hook = self.project / rel
        hook.parent.mkdir(parents=True)
        hook.write_text('# old pack\n')
        old_settings = settings.read_text()
        settings.write_text(json.dumps({'hooks': {'SessionStart': [{'hooks': [{'command': f'python3 {rel} --hook'}]}]}}))
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        lock['files'][rel] = bootstrap.local_hash(hook)  # what 0.99 writes for a KEPT hook script
        self.write_lock(lock)
        self.assertIn(('kept', rel), bootstrap.upgrade_plan(self.source, self.project)[0])
        self.assertIn(f'.claude/settings.json: remove the Cursor-era hook python3 {rel} --hook',
                      bootstrap.integration_gaps(self.source, self.project))
        self.run_upgrade()
        self.assertTrue(hook.is_file())
        self.assertEqual(json.loads((self.project / bootstrap.LOCK).read_text())['files'][rel], lock['files'][rel])
        settings.write_text(old_settings)  # the hook is gone: the next upgrade deletes the unchanged script
        self.assertIn(('delete', rel), bootstrap.upgrade_plan(self.source, self.project)[0])
        self.run_upgrade()
        self.assertFalse(hook.exists())
        lock['files']['.cursor/hooks/other.py'] = lock['files'][rel]
        self.write_lock(lock)
        with self.assertRaisesRegex(ValueError, 'Not a pack path: .cursor/hooks/other.py'):
            bootstrap.load_lock(self.project)

    def test_the_journal_is_readable_by_its_owner_only(self):
        path = bootstrap.journal_path(self.project)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(0o755)  # left by an earlier version
        bootstrap.write_journal(self.project, {'version': 1})
        self.assertEqual((path.stat().st_mode & 0o777, path.parent.stat().st_mode & 0o777), (0o600, 0o700))

    def test_recover_restores_a_retired_file_from_a_0_99_journal(self):
        self.run_bootstrap()
        rel, data = '.cursor/hooks/sync_claude_rules.py', b'# old pack\n'
        entry = {'existed': True, 'kind': 'file', 'mode': 0o755, 'before_sha256': bootstrap.hashlib.sha256(data).hexdigest(),
                 'content_b64': bootstrap.base64.b64encode(data).decode(), 'expected_after_sha256': None}
        journal = {'version': 1, 'mode': 'upgrade', 'started_at': '2026-12-06T00:00:00+00:00', 'stage': 'syncing',
                   'sync_runs': [], 'files': {rel: entry}}  # 0.99 deleted the hook, then the run was killed
        bootstrap.write_journal(self.project, journal)
        self.assertEqual(bootstrap.inspect_journal(self.project)['restorable'], [rel])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(bootstrap.bootstrap(self.project, recover=True), 0)
        self.assertEqual(((self.project / rel).read_bytes(), (self.project / rel).stat().st_mode & 0o7777), (data, 0o755))
        bootstrap.write_journal(self.project, {**journal, 'files': {'.cursor/other.py': entry}})
        with self.assertRaisesRegex(ValueError, 'Not a pack path'):
            bootstrap.inspect_journal(self.project)

    def test_upgrade_leaves_generated_command_skills_in_an_old_lock_to_sync(self):
        self.run_bootstrap()
        rel = '.agents/skills/ap-handoff/SKILL.md'
        self.assertIn(rel, json.loads((self.project / sa.STATE).read_text()))
        lock = json.loads((self.project / bootstrap.LOCK).read_text())
        lock['files'][rel] = bootstrap.hashlib.sha256(b'an older generated text\n').hexdigest()
        self.write_lock(lock)
        self.assertNotIn(rel, [path for _, path in bootstrap.upgrade_plan(self.source, self.project)[0]])
        text = (self.project / rel).read_text()
        self.run_upgrade()
        self.assertEqual((self.project / rel).read_text(), text)

    def test_upgrade_needs_lock(self):
        with self.assertRaisesRegex(ValueError, 'lock'):
            self.run_upgrade(preview=True)

    def test_lock_entries_must_stay_inside_the_pack(self):
        self.run_bootstrap()
        victim = self.project.parent / 'victim.txt'
        victim.write_text('outside\n')
        good = (self.project / bootstrap.LOCK).read_text()
        digest = bootstrap.local_hash(victim)
        for files, owned, version, message in [({'../victim.txt': digest}, {}, 1, 'Invalid pack path'),
                                               ({str(victim): digest}, {}, 1, 'Invalid pack path'),
                                               ({'src/app.py': digest}, {}, 1, 'Not a pack path'),
                                               ({'AGENTS.md': digest}, {}, 1, 'invalid entry'),
                                               ({'scripts/bootstrap.py': 'x'}, {}, 1, 'invalid entry'),
                                               ({}, {'src/app.py': digest}, 1, 'project_owned'),
                                               ({}, {}, 2, 'version')]:
            lock = json.loads(good)
            lock['files'].update(files)
            lock['project_owned'].update(owned)
            lock['version'] = version
            (self.project / bootstrap.LOCK).write_text(json.dumps(lock))
            for preview in (True, False):
                with self.assertRaisesRegex(ValueError, message):
                    self.run_upgrade(preview=preview)
        self.assertEqual(victim.read_text(), 'outside\n')
        self.assertEqual((self.project / 'src/app.py').read_text(), 'print("app")\n')

    def test_symlinked_parent_is_refused(self):
        outside = self.project.parent / 'outside'
        outside.mkdir()
        (self.project / 'scripts').symlink_to(outside)
        for preview in (True, False):
            with self.assertRaisesRegex(ValueError, 'Symlink parent'):
                self.run_bootstrap(preview=preview)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((self.project / 'templates').exists())

    def test_invalid_config_fails_before_any_write(self):
        self.run_bootstrap()
        (self.source / 'templates/extra.md').write_text('new template\n')
        config = self.project / 'config/agent-pack.json'
        config.write_text(json.dumps({**json.loads(config.read_text()), 'unknown': {}}))
        before = snapshot(self.project)
        for preview in (True, False):
            with self.assertRaisesRegex(ValueError, 'Unknown agent-pack configuration keys'):
                self.run_upgrade(preview=preview)
        self.assertEqual(snapshot(self.project), before)

    def test_failed_sync_restores_files_and_lock(self):
        self.run_bootstrap()
        lock = (self.project / bootstrap.LOCK).read_text()
        (self.source / 'templates/extra.md').write_text('new template\n')
        (self.source / 'docs/shared-agent-context.md').write_text('upstream docs\n')
        (self.source / 'templates/project-profile.md').unlink()
        before = snapshot(self.project)
        with patch.object(bootstrap, 'sync_pack', side_effect=ValueError('sync broke')):
            with self.assertRaisesRegex(ValueError, 'sync broke; restored'):
                self.run_upgrade()
        self.assertEqual(snapshot(self.project), before)
        self.assertEqual((self.project / bootstrap.LOCK).read_text(), lock)

    def files(self):
        """Every file and link outside the sync archives, with its contents or target."""
        return {str(p.relative_to(self.project)): (str(p.readlink()) if p.is_symlink() else p.read_bytes())
                for p in sorted(self.project.rglob('*'))
                if (p.is_file() or p.is_symlink()) and sb.BACKUPS not in str(p.relative_to(self.project))}

    def test_failure_after_sync_rolls_back_generated_files(self):
        self.run_bootstrap()
        rule = '.agents/rules/karpathy-guidelines.md'
        (self.source / rule).write_text((self.source / rule).read_text() + 'Upstream line.\n')
        before = self.files()
        real = bootstrap.sync_pack
        for failure in ('write_lock', 'check'):
            with self.subTest(failure=failure):
                def check_fails(root, **options):
                    if options.get('check'):
                        return ['AGENTS.md']
                    return real(root, **options)
                broken = (patch.object(bootstrap, 'write_lock', side_effect=OSError('disk full')) if failure == 'write_lock'
                          else patch.object(bootstrap, 'sync_pack', side_effect=check_fails))
                with broken, self.assertRaisesRegex(ValueError, 'rolled back sync'):
                    self.run_upgrade()
                self.assertEqual(self.files(), before)
                self.assertEqual(sa.sync_pack(self.project, check=True), [])

    def test_failed_migration_restores_legacy_link_directory(self):
        with patch.object(bootstrap, 'write_lock', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(ValueError, 'rolled back sync'):
                self.run_bootstrap()
        skills = self.project / '.claude/skills'
        self.assertFalse(skills.is_symlink())
        self.assertEqual((skills / 'legacy/SKILL.md').read_text(), 'legacy skill\n')
        # Restore removes copied files; empty new directories may remain.
        self.assertEqual([p for p in (self.project / 'scripts').rglob('*') if not p.is_dir()], [])

    def test_restore_failure_is_reported(self):
        real, calls = bootstrap.restore, []
        def restore(saved):
            calls.append(saved)
            raise OSError('busy')
        with patch.object(bootstrap, 'write_lock', side_effect=OSError('disk full')), \
                patch.object(bootstrap, 'restore', side_effect=restore):
            with self.assertRaisesRegex(ValueError, 'pack files not fully restored \\(busy\\)'):
                self.run_bootstrap()
        self.assertEqual(len(calls), 1)
        real(calls[0])

    def test_the_license_notice_of_a_shadowed_rule_is_not_installed(self):
        rule, notice = '.agents/rules/karpathy-guidelines.md', '.agents/rules/karpathy-guidelines.LICENSE'
        (self.source / notice).write_text('MIT\n')
        self.assertEqual(bootstrap.shadowed(self.source, self.project), {})
        own = self.project / '.agents/rules/general/karpathy-guidelines.md'
        own.parent.mkdir(parents=True)
        own.write_text('# Own\n')
        found = bootstrap.shadowed(self.source, self.project)
        self.assertEqual(found, dict.fromkeys((rule, notice), '.agents/rules/general/karpathy-guidelines.md'))

    def test_project_paths_cannot_leave_the_project(self):
        with self.assertRaisesRegex(ValueError, 'Invalid project path'):
            bootstrap.node(self.project, '../victim.txt')

    def cursor_project(self):
        """A project laid out for Cursor: .mdc rules with .claude copies, skills behind links, a Cursor agent."""
        shutil.rmtree(self.project / '.claude')
        rules = {'general/style.mdc': '---\ndescription: Style\nalwaysApply: true\n---\nStyle rule.\n',
                 'backend/api.mdc': '---\ndescription: API\nglobs: backend/**/*.py\nalwaysApply: false\n---\nAPI rule.\n',
                 'general/review.mdc': '---\ndescription: Review\nglobs: []\nalwaysApply: false\n---\nOn demand.\n',
                 'general/karpathy-guidelines.mdc': '---\nalwaysApply: true\n---\nProject karpathy.\n'}
        for rel, text in rules.items():
            (self.project / '.cursor/rules' / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.project / '.cursor/rules' / rel).write_text(text)
            if 'review' not in rel:
                copy = self.project / '.claude/rules' / rel.replace('.mdc', '.md')
                copy.parent.mkdir(parents=True, exist_ok=True)
                copy.write_text(text)
        (self.project / '.cursor/skills/own').mkdir(parents=True)
        (self.project / '.cursor/skills/own/SKILL.md').write_text('---\nname: own\n---\nOwn skill.\n')
        (self.project / '.cursor/agents').mkdir()
        (self.project / '.cursor/agents/own.md').write_text('---\nname: own\nmodel: composer-2.5\n---\nOwn agent.\n')
        (self.project / '.agents').mkdir()
        for rel, link in (('.agents/skills', '../.cursor/skills'), ('.claude/skills', '../.cursor/skills'),
                          ('.claude/agents', '../.cursor/agents')):
            (self.project / rel).symlink_to(link)

    def test_a_cursor_era_project_is_refused_everywhere_with_the_0_99_command(self):
        self.cursor_project()
        self.assert_refused_everywhere(r'Cursor-era layout.*agent-pack 0\.99 first \(its scripts/bootstrap\.py '
                                       r'--target <project> --preview, then')
        (self.project / 'config').mkdir()
        base = {'version': 1, 'pack_version': '0.99.0', 'task_workflow': False, 'files': {}, 'project_owned': {}}
        for lock, flag in ((base, ''), ({**base, 'task_workflow': True}, ' --no-task-workflow')):
            self.write_lock(lock)
            self.assert_refused_everywhere(rf'Cursor-era layout.*0\.99 first \(its scripts/bootstrap\.py --target <project> '
                                           rf'--upgrade{flag} --preview, then')

    def test_old_command_sources_and_links_are_cursor_era_markers(self):
        for rel, link in (('.cursor/commands/review.md', None), ('.claude/commands', '../.cursor/commands'),
                          ('.opencode/commands', '../.cursor/commands')):
            path = self.project / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(link) if link else path.write_text('Review.\n')
            with self.subTest(rel):
                self.assert_refused_everywhere(rf'Cursor-era layout \({rel.rsplit("/", 1)[0] if not link else rel}\)'
                                               r'.*agent-pack 0\.99 first')
            path.unlink()
        (self.project / '.claude/commands').mkdir()  # a native command directory is the project's own
        (self.project / '.opencode').mkdir(exist_ok=True)
        (self.project / '.opencode/commands').symlink_to('../shared-commands')
        self.assertEqual(sa.legacy_layout(self.project), [])

    def test_a_cursor_rule_in_a_current_project_is_named_not_sent_to_0_99(self):
        self.run_bootstrap()
        (self.project / '.cursor/rules').mkdir(parents=True)
        (self.project / '.cursor/rules/new.mdc').write_text('---\nalwaysApply: true\n---\nNew.\n')
        for run in (lambda: sa.sync_pack(self.project, check=True), lambda: self.run_upgrade(preview=True)):
            with self.assertRaisesRegex(ValueError, r'^Cursor files the pack does not read: \.cursor/rules/\*\.mdc '
                                                    r'\(move each into \.agents/rules'):
                run()

    def test_self_bootstrap_refuses_a_cursor_layout_before_the_sync_lock(self):
        self.cursor_project()
        temp = self.project.parent / 'temp'
        temp.mkdir()
        with patch.object(bootstrap, 'ROOT', self.project), patch.object(sa.tempfile, 'gettempdir', return_value=str(temp)):
            with self.assertRaisesRegex(ValueError, 'agent-pack 0.99 first'):
                bootstrap.bootstrap()
            with self.assertRaisesRegex(ValueError, 'agent-pack 0.99 first'):
                sa.sync_pack(self.project, check=True)
        self.assertEqual(list(temp.iterdir()), [])

    def test_a_fresh_install_killed_in_its_sync_is_finished_by_the_same_command(self):
        target = self.project.parent / 'fresh'
        with patch.object(bootstrap, 'ROOT', self.source), contextlib.redirect_stdout(io.StringIO()):
            with patch.object(bootstrap, 'sync_pack', side_effect=KeyboardInterrupt('killed')), self.assertRaises(KeyboardInterrupt):
                bootstrap.bootstrap(target)
            self.assertFalse((target / bootstrap.LOCK).exists())
            self.assertEqual(bootstrap.bootstrap(target), 0)
        self.assertTrue((target / bootstrap.LOCK).is_file())
        self.assertTrue((target / 'README.md').is_file())

    def test_failed_fresh_install_leaves_no_pack_files(self):
        target = self.project.parent / 'fresh'
        with patch.object(bootstrap, 'ROOT', self.source), patch.object(bootstrap, 'sync_pack', side_effect=ValueError('sync broke')):
            with self.assertRaisesRegex(ValueError, 'restored'):
                bootstrap.bootstrap(target)
        self.assertEqual([p for p in target.rglob('*') if not p.is_dir()], [])


if __name__ == '__main__':
    unittest.main()


def check_parallel_config(case, root):
    """config/parallel.json against templates/parallel.json: equal in the pack itself; in a project (bootstrap left
    config/agent-pack.lock.json there) the file is project-owned, so it only has to parse, and a key it sets has the
    template's JSON type (a null default takes any value). A key it lacks takes the command's default, so a file an
    older pack copied stays valid after an upgrade that adds keys."""
    template = json.loads((root / 'templates/parallel.json').read_text())
    path = root / 'config/parallel.json'
    if (root / 'config/agent-pack.lock.json').is_file():
        if path.is_file():
            config = json.loads(path.read_text())
            case.assertIsInstance(config, dict)
            for key, default in template.items():
                if default is not None and config.get(key) is not None:
                    case.assertIsInstance(config[key], type(default), key)
    else:
        case.assertEqual(template, json.loads(path.read_text()))
    return template


class ParallelSettingsTests(unittest.TestCase):
    """The queue mode of /ap-parallel reads config/parallel.json; the pack keeps its defaults in templates/."""

    def test_template_parses_and_matches_the_pack_config(self):
        template = check_parallel_config(self, sa.ROOT)
        self.assertEqual(template['push'], 'hold')
        self.assertTrue(template['review_each_task'])
        self.assertIn('{branch}', template['cross_check_command'])
        self.assertEqual(set(template['risky']), {'paths', 'keywords'})

    def test_a_project_may_customise_its_copy_but_the_pack_may_not(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'templates').mkdir()
            (root / 'config').mkdir()
            shutil.copy(sa.ROOT / 'templates/parallel.json', root / 'templates/parallel.json')
            custom = json.loads((sa.ROOT / 'templates/parallel.json').read_text())
            custom.update(max_lines=5, push='backup', pr_base='staging')
            (root / 'config/parallel.json').write_text(json.dumps(custom))
            with self.assertRaises(AssertionError):
                check_parallel_config(self, root)  # the pack itself: its copy equals the template
            (root / 'config/agent-pack.lock.json').write_text('{}')
            check_parallel_config(self, root)  # a project: customised is fine
            del custom['risky'], custom['autostart']
            (root / 'config/parallel.json').write_text(json.dumps(custom))
            check_parallel_config(self, root)  # a key left out takes the command's default
            custom['max_lines'] = 'six'
            (root / 'config/parallel.json').write_text(json.dumps(custom))
            with self.assertRaises(AssertionError):
                check_parallel_config(self, root)  # but a key it sets has the template's type

    def test_settings_are_pack_and_project_owned_files(self):
        self.assertIn('config/parallel.json', bootstrap.PACK_FILES)
        self.assertIn('config/parallel.json', bootstrap.PROJECT_OWNED)
        self.assertIn('templates/parallel.json', bootstrap.pack_paths(bootstrap.ROOT))

    def test_command_documents_every_key(self):
        command = ((sa.ROOT / 'config/commands/ap-parallel.md').read_text()
                   + (sa.ROOT / 'config/commands/ap-parallel/queue.md').read_text())
        template = json.loads((sa.ROOT / 'templates/parallel.json').read_text())
        for key in [*template, *(f'risky.{k}' for k in template['risky'])]:
            self.assertIn(f'`{key}`', command)
        self.assertIn('--queue', command)
        settings = command[command.index('### 7.1 Settings'):command.index('### 7.2')]
        self.assertIn('a missing file or key takes the default', settings)
        for key in template:
            if key != 'risky':
                self.assertRegex(settings, rf'`{key}`[^\n]*\(default', f'{key} states its default')
        for field in ('paths', 'keywords', 'agent', 'command', 'timeout_seconds', 'note'):
            self.assertIn(f'`{field}`', settings, f'prechecks entry field {field}')
        for placeholder in ('{line}', '{line_id}', '{worktree}', '{project}', '{run}'):
            self.assertIn(f'`{placeholder}`', settings)
        for value in ('`off`', '`clear`', '`clear-and-held`'):
            self.assertIn(value, settings)
        self.assertEqual((template['max_lines'], template['autostart'], template['fill_slots'], template['review_routing'],
                          template['wait_poll_minutes'], template['keep_days_done'], template['keep_days_stale']),
                         (6, 'clear-and-held', True, True, 3, 7, 30))
        self.assertEqual(template['max_groups_per_wave'], 3)
        self.assertIn('at most `max_groups_per_wave` groups of a wave run at once', command)
        self.assertEqual((template['line_setup'], template['line_teardown'], template['line_env'], template['prechecks']),
                         (None, None, {}, []), 'per-line resources and prechecks are off by default')

    def test_generated_skill_follows_auto_commands_and_queue_mode_waits_for_the_user(self):
        files = sa.desired(sa.ROOT)
        skill = files['.agents/skills/ap-parallel/SKILL.md']
        auto = 'ap-parallel' in json.loads((sa.ROOT / 'config/agent-pack.json').read_text())['invocation'].get(
            'auto_commands', [])
        self.assertEqual('disable-model-invocation: true' not in skill, auto)
        self.assertIn(f'allow_implicit_invocation: {str(auto).lower()}',
                      files['.agents/skills/ap-parallel/agents/openai.yaml'])
        self.assertIn('--queue', skill)
        self.assertIn('the queue mode waits for the user', (sa.ROOT / 'config/commands/ap-parallel/queue.md').read_text())
        # Queue mode lives in a reference file the skill names; it is copied into projects and is no command itself.
        self.assertIn('config/commands/ap-parallel/queue.md', skill)
        self.assertIn('config/commands/ap-parallel/queue.md', bootstrap.pack_paths(bootstrap.ROOT))
        self.assertNotIn('.agents/skills/queue/SKILL.md', files)
