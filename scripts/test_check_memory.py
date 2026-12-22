"""Memory schema failures, index consistency, and read-only CLI behavior."""
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

from check_memory import check_memory, inspect_memory, matches, scoped_notes, staged_secrets

INDEX = '# Memory\n\n## Index\n\n| Note | Topic | Status | Updated |\n|------|-------|--------|---------|\n'
NOTE = '''# Deployment decision

Status: approved
Created: 2026-10-20
Updated: 2026-10-26
Source: User decision on 2026-10-20, deploy discussion

## Validation

- 2026-10-26: Confirmed with the user in the deploy discussion.

## Decisions (why)

- Keep deployments manual.
'''
ROW = '| [Deployment](deploy.md) | Deployment | approved | 2026-10-26 |\n'


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.index = self.directory / 'README.md'
        self.note = self.directory / 'deploy.md'
        self.index.write_text(INDEX + ROW)
        self.note.write_text(NOTE)

    def tearDown(self):
        self.temp.cleanup()

    def errors(self):
        return '\n'.join(check_memory(self.directory))

    def test_valid_statuses_and_empty_index(self):
        for status in ('candidate', 'approved', 'deprecated'):
            with self.subTest(status=status):
                self.note.write_text(NOTE.replace('approved', status))
                self.index.write_text(INDEX + ROW.replace('approved', status))
                self.assertEqual(check_memory(self.directory), [])
        self.note.unlink()
        self.index.write_text(INDEX)
        self.assertEqual(check_memory(self.directory), [])

    def test_missing_or_placeholder_metadata(self):
        for field, value in [('Source', ''), ('Source', '<reference>'), ('Status', 'TBD')]:
            with self.subTest(field=field, value=value):
                lines = [f'{field}: {value}' if line.startswith(field + ':') else line for line in NOTE.splitlines()]
                self.note.write_text('\n'.join(lines))
                self.assertIn(f'{field} is required', self.errors())
        self.note.write_text(NOTE.replace('Source: User decision on 2026-10-20, deploy discussion\n', ''))
        self.assertIn('Source is required', self.errors())

    def test_bad_dates_and_order(self):
        for value in ('2026-02-30', '2026-1-20', 'yesterday'):
            with self.subTest(value=value):
                self.note.write_text(NOTE.replace('Created: 2026-10-20', 'Created: ' + value))
                self.assertIn('Created must be a real date', self.errors())
        self.note.write_text(NOTE.replace('Created: 2026-10-20', 'Created: 2026-10-27'))
        self.assertIn('Created must not be later', self.errors())

    def test_unknown_status_and_duplicate_metadata(self):
        self.note.write_text(NOTE.replace('Status: approved', 'Status: active'))
        self.assertIn('Status must be', self.errors())
        self.note.write_text(NOTE.replace('Status: approved', 'Status: approved\nStatus: candidate'))
        self.assertIn('duplicate Status', self.errors())

    def test_validation_required_for_approved_and_other_statuses(self):
        entry = '- 2026-10-26: Confirmed with the user in the deploy discussion.'
        for replacement in ('', '- 2026-02-30: Checked source.', '- 2026-10-26: <evidence>', '- 2026-10-26: '):
            with self.subTest(replacement=replacement):
                self.note.write_text(NOTE.replace(entry, replacement))
                self.assertIn('Validation', self.errors())
        self.note.write_text(NOTE.replace('## Validation', '## Other'))
        self.assertIn('Validation needs', self.errors())

    def test_validation_date_within_metadata_range(self):
        for value in ('2026-10-19', '2026-10-27'):
            with self.subTest(value=value):
                self.note.write_text(NOTE.replace('- 2026-10-26:', '- ' + value + ':'))
                self.assertIn('Validation date must be between', self.errors())

    def test_approved_note_changed_after_its_last_validation_warns(self):
        old = NOTE.replace('- 2026-10-26:', '- 2026-10-20:')
        self.note.write_text(old)
        errors, warnings = inspect_memory(self.directory)
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn('deploy.md:1: approved note changed after its last validation', warnings[0])
        self.assertIn('2026-10-20 is before Updated 2026-10-26', warnings[0])
        self.note.write_text(NOTE)
        self.assertEqual(inspect_memory(self.directory), ([], []))
        self.note.write_text(old.replace('## Decisions', '- 2026-10-26: Rechecked; the change was not material.\n\n## Decisions'))
        self.assertEqual(inspect_memory(self.directory), ([], []))
        for status in ('candidate', 'deprecated'):
            with self.subTest(status=status):
                self.note.write_text(old.replace('approved', status))
                self.index.write_text(INDEX + ROW.replace('approved', status))
                self.assertEqual(inspect_memory(self.directory), ([], []))

    def test_fenced_examples_cannot_supply_validation(self):
        entry = '- 2026-10-26: Confirmed with the user in the deploy discussion.'
        self.note.write_text(NOTE.replace(entry, '~~~markdown\n' + entry + '\n~~~'))
        self.assertIn('Validation needs', self.errors())

    def test_index_mismatches_and_duplicates(self):
        for row in (ROW.replace('approved', 'candidate'), ROW.replace('2026-10-26', '2026-10-25')):
            with self.subTest(row=row):
                self.index.write_text(INDEX + row)
                self.assertIn('does not match note; copy it from the note into this row', self.errors())
        self.index.write_text(INDEX + ROW + ROW)
        self.assertIn('duplicate index entry', self.errors())

    def test_index_membership_and_invalid_links(self):
        self.index.write_text(INDEX)
        self.assertIn('note missing from index; add its row to the Index table in README.md', self.errors())
        self.index.write_text(INDEX + ROW.replace('deploy.md', 'missing.md'))
        self.assertIn('indexed note does not exist: missing.md; remove the row or restore the note', self.errors())
        for target in ('../deploy.md', 'https://example.com/deploy.md', 'README.md', 'CONTRACT.md'):
            self.index.write_text(INDEX + ROW.replace('deploy.md', target))
            self.assertIn('Note must link', self.errors())

    def test_contract_beside_the_notes_is_not_a_note(self):
        (self.directory / 'CONTRACT.md').write_text('# Agent memory contract\n\n## Conventions\n')
        self.assertEqual(self.errors(), '')

    def test_missing_index_and_malformed_table(self):
        self.index.unlink()
        self.assertIn('README.md:1:', self.errors())
        self.index.write_text(INDEX + '| bad | row |\n')
        self.assertIn('expected Note', self.errors())

    def test_cli_exit_codes_and_no_writes(self):
        command = [sys.executable, '-B', str(Path(__file__).with_name('check_memory.py')), '--directory', str(self.directory)]
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.directory.iterdir()}
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(before, {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.directory.iterdir()})
        self.note.write_text(NOTE.replace('Status: approved', 'Status: invalid'))
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('deploy.md:1:', result.stderr)

    def test_paths_metadata_is_validated(self):
        for value in ('`scripts/task_*.py`, config/task-workflow.json', 'docs/**'):
            with self.subTest(value=value):
                self.note.write_text(NOTE.replace('Source:', f'Paths: {value}\nSource:'))
                self.assertEqual(self.errors(), '')
        for value in ('', '../outside.py', '/etc/passwd', 'src/{a,b}.py', 'a//b', './a', 'a,', '`a'):
            with self.subTest(value=value):
                self.note.write_text(NOTE.replace('Source:', f'Paths: {value}\nSource:'))
                self.assertIn('Paths needs repository-relative globs', self.errors())

    def test_glob_semantics(self):
        self.assertTrue(matches(['scripts/*.py'], 'scripts/a.py'))
        self.assertFalse(matches(['scripts/*.py'], 'scripts/sub/a.py'))
        self.assertTrue(matches(['scripts/**'], 'scripts/sub/a.py'))
        self.assertTrue(matches(['**/*.md'], 'README.md'))
        self.assertTrue(matches(['**/*.md'], 'docs/x/y.md'))
        self.assertTrue(matches(['a?c.txt'], 'abc.txt'))
        self.assertFalse(matches(['a.py'], 'a_py'))

    def test_paths_that_match_no_file_warn_only_inside_a_repository(self):
        repo = self.directory / 'repo'
        (repo / 'src').mkdir(parents=True)
        (repo / 'src/app.py').write_text('x\n')
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        self.note.write_text(NOTE.replace('Source:', 'Paths: src/*.py, gone/*.py\nSource:'))
        errors, warnings = inspect_memory(self.directory, root=repo)
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn('matches no file: gone/*.py', warnings[0])
        self.assertEqual(inspect_memory(self.directory)[1], [])
        self.note.write_text(NOTE.replace('Source:', 'Paths: gone/*.py\nSource:').replace('approved', 'deprecated'))
        self.index.write_text(INDEX + ROW.replace('approved', 'deprecated'))
        self.assertEqual(inspect_memory(self.directory, root=repo), ([], []))

    def test_credentials_fail_in_notes_and_handoffs_without_being_printed(self):
        secret = 'ghp_' + 'a' * 36
        self.note.write_text(NOTE + f'\n```\ntoken {secret}\n```\n')
        self.assertIn('deploy.md:17: looks like a credential', self.errors())
        self.assertNotIn(secret, self.errors())
        self.note.write_text(NOTE)
        (self.directory / 'sessions').mkdir()
        (self.directory / 'sessions/2026-10-26-x.md').write_text('# Handoff\n\nDB_PASSWORD=hunter22\n')
        self.assertIn('2026-10-26-x.md:3: looks like a credential', self.errors())
        (self.directory / 'sessions/2026-10-26-x.md').write_text('Authorization: Bearer <user-token>\npassword: <secret>\n')
        self.assertEqual(self.errors(), '')

    def handoff_warnings(self, text, name='2026-12-22-x.md', tracker=None, since=None, folder='sessions'):
        root = self.directory / 'repo'
        (root / 'config').mkdir(parents=True, exist_ok=True)
        (root / 'config/tracker.json').write_text(tracker or '{"kind": "github"}')
        target = self.directory / folder
        target.mkdir(parents=True, exist_ok=True)
        (target / name).write_text(text)
        _, warnings = inspect_memory(self.directory, today=date(2026, 12, 22), root=root, handoff_since=since)
        return [w for w in warnings if name in w]

    def test_new_handoff_warns_about_open_without_issue_missing_resume_and_length(self):
        good = '# H\n\n## Open\n\n- Fix it -> #12\n- Other, see #7\n- None.\n\n## Resume\n\nGo on.\n'
        self.assertEqual(self.handoff_warnings(good), [])
        bad = self.handoff_warnings('# H\n\n## Open\n\n- Fix it\n  more\n\n## Unverified\n\n- Not open\n')
        self.assertEqual(len(bad), 2)
        self.assertIn('x.md:5: Open item without an issue', bad[0])
        self.assertIn('missing or empty ## Resume', bad[1])
        self.assertEqual(len(self.handoff_warnings('# H\n\n## Resume\n\n\n## Open\n\nNone.\n')), 1)
        long = good + 'line\n' * 100
        self.assertIn('lines; keep a handoff under about 100', ''.join(self.handoff_warnings(long)))
        data = long.replace('## Resume', '## Data changes\n\nNone.\n\n## Resume')
        self.assertEqual(self.handoff_warnings(good + 'line\n' * 105 + '## Data state\n\nNone.\n'), [])
        self.assertIn('about 120', ''.join(self.handoff_warnings(data + 'line\n' * 20)))

    def test_handoff_checks_skip_old_archived_tracker_none_and_fenced_text(self):
        bad = '# H\n\n## Open\n\n- Fix it\n'
        self.assertEqual(self.handoff_warnings(bad, name='2026-12-21-x.md'), [])  # older than the cut-off
        self.assertEqual(len(self.handoff_warnings(bad, name='2026-12-21-x.md', since=date(2026, 12, 21))), 2)
        self.assertEqual(self.handoff_warnings(bad, folder='sessions/archive'), [])
        self.assertEqual(len(self.handoff_warnings(bad, tracker='{"kind": "none"}')), 1)  # only the Resume
        # a fragment of a path or URL is no issue number; auto kind needs a GitHub or GitLab origin
        self.assertEqual(len(self.handoff_warnings('# H\n\n## Open\n\n- see file.md#12\n\n## Resume\n\nGo.\n')), 1)
        auto = self.handoff_warnings(bad, tracker='{"kind": "auto"}')
        self.assertEqual(len(auto), 1)  # the repo has no origin: only the Resume
        subprocess.run(['git', 'init', '-q', str(self.directory / 'repo')], check=True)
        subprocess.run(['git', '-C', str(self.directory / 'repo'), 'remote', 'add', 'origin', 'git@github.com:me/r.git'], check=True)
        self.assertEqual(len(self.handoff_warnings(bad, tracker='{"kind": "auto"}')), 2)
        fenced = '# H\n\n## Resume\n\nGo.\n\n```\n## Open\n\n- in a fence\n```\n'
        self.assertEqual(self.handoff_warnings(fenced), [])

    def test_staged_scan_reports_only_added_lines_with_a_private_key_or_a_known_token(self):
        repo = self.directory / 'repo'
        repo.mkdir()
        git = lambda *args: subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                                            *args], check=True, capture_output=True)
        token = 'ghp_' + 'a' * 36
        git('init', '-q')
        (repo / 'old.py').write_text(f'KEY = "{token}"\n')
        git('add', '.')
        git('commit', '-qm', 'committed before the hook')
        self.assertEqual(staged_secrets(repo), [])
        (repo / 'old.py').write_text(f'KEY = "{token}"\nx = 1\n')
        (repo / 'app.py').write_text('token = marker[1]\npassword = os.environ["PASSWORD"]\n'
                                     f'url = "x"\nKEY = "{token}"\nAUTH = "Bearer <user-token>"\n'
                                     f'FAKE = "{token}"  # allow-secret\n')
        (repo / 'id_rsa').write_text('-----BEGIN OPENSSH ' + 'PRIVATE KEY-----\nabc\n')
        git('add', '.')
        self.assertEqual(staged_secrets(repo), [('app.py', 4), ('id_rsa', 1)])
        script = Path(__file__).with_name('check_memory.py')
        memory = self.directory
        result = subprocess.run([sys.executable, '-B', str(script), '--directory', str(memory), '--root', str(repo),
                                 '--staged'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('app.py:4: staged line looks like a credential', result.stderr)
        self.assertNotIn(token, result.stderr)
        git('reset', '-q')
        result = subprocess.run([sys.executable, '-B', str(script), '--directory', str(memory), '--root', str(repo),
                                 '--staged'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(staged_secrets(self.directory / 'not-a-repo'))

    def test_scoped_notes_lists_current_notes_with_paths(self):
        self.assertEqual(scoped_notes(self.directory), [])
        self.note.write_text(NOTE.replace('Source:', 'Paths: `deploy/**`\nSource:'))
        self.assertEqual(scoped_notes(self.directory), [('deploy.md', 'Deployment decision', 'approved', ['deploy/**'])])
        self.note.write_text(NOTE.replace('Source:', 'Paths: deploy/**\nSource:').replace('approved', 'deprecated'))
        self.assertEqual(scoped_notes(self.directory), [])
        self.assertEqual(scoped_notes(self.directory / 'absent'), [])

    def test_changes_to_paths_after_the_validating_commit_are_review_signals(self):
        repo = self.directory / 'repo'
        memory = repo / 'docs/agent-memory'
        memory.mkdir(parents=True)
        (repo / 'src').mkdir()
        (repo / 'src/app.py').write_text('x\n')
        (repo / 'src/old.py').write_text('x\n')
        (memory / 'README.md').write_text(INDEX + ROW)
        note = memory / 'deploy.md'
        note.write_text(NOTE.replace('Source:', 'Paths: src/*.py\nSource:'))
        git = lambda *args: subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                                            *args], check=True, capture_output=True)
        git('init', '-q')
        git('add', '.')
        git('commit', '-qm', 'validated')
        signals = lambda: [w for w in inspect_memory(memory, root=repo)[1] if 'check the note again' in w]
        self.assertEqual(signals(), [])
        note.write_text(note.read_text() + '\nMore context.\n')
        git('commit', '-qam', 'note edit without a new Updated')
        self.assertEqual(signals(), [])
        (repo / 'src/app.py').write_text('y\n')
        git('commit', '-qam', 'code change')
        (repo / 'src/old.py').unlink()
        git('commit', '-qam', 'delete')
        (repo / 'README.md').write_text('unrelated\n')
        git('add', 'README.md')
        git('commit', '-qm', 'unrelated')
        self.assertEqual(len(signals()), 1)
        self.assertIn('2 commits since', signals()[0])
        self.assertIn('changed src/app.py, src/old.py', signals()[0])
        (repo / 'src/new.py').write_text('z\n')
        self.assertIn('uncommitted changes in src/new.py', signals()[0])
        (repo / 'src/new.py').unlink()
        validated = note.read_text().replace('Updated: 2026-10-26', 'Updated: 2026-10-28').replace(
            '- 2026-10-26:', '- 2026-10-28: Checked again after the code change.\n- 2026-10-26:')
        note.write_text(validated)
        (memory / 'README.md').write_text(INDEX + ROW.replace('2026-10-26', '2026-10-28'))
        self.assertEqual(signals(), [], 'an uncommitted new Updated means the note is being validated now')
        git('commit', '-qam', 'revalidated')
        self.assertEqual(signals(), [])
        (repo / 'src/app.py').write_text('z\n')
        git('commit', '-qam', 'same-day code change')
        self.assertEqual(len(signals()), 1)
        note.write_text(note.read_text().replace('- 2026-10-28:', '- 2026-10-28: Checked the same-day change too.\n- 2026-10-28:', 1))
        git('commit', '-qam', 'second validation on the same day')
        self.assertEqual(signals(), [], 'a new Validation entry with the Updated date is a validation')


if __name__ == '__main__':
    unittest.main()
