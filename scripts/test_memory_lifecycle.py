"""Review warnings and explicit cross-note relationships, without mutation."""
from datetime import date
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from check_memory import inspect_memory
from test_check_memory import INDEX, NOTE

TODAY = date(2026, 10, 26)


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        (self.directory / 'README.md').write_text(INDEX)

    def tearDown(self):
        self.temp.cleanup()

    def note(self, name, status='approved', metadata=''):
        path = self.directory / name
        text = NOTE.replace('Status: approved', 'Status: ' + status)
        if metadata:
            text = text.replace('\n\n## Validation', '\n' + metadata + '\n\n## Validation')
        path.write_text(text)
        index = self.directory / 'README.md'
        index.write_text(index.read_text() + f'| [{name}]({name}) | Topic | {status} | 2026-10-26 |\n')
        return path

    def inspect(self):
        return inspect_memory(self.directory, today=TODAY)

    def test_review_deadline_boundary_and_unchanged_status(self):
        path = self.note('a.md', metadata='Review after: 2026-10-25')
        errors, warnings = self.inspect()
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn('review overdue since 2026-10-25', warnings[0])
        self.assertIn('Status: approved', path.read_text())
        for value in ('2026-10-26', '2026-10-27'):
            path.write_text(path.read_text().replace('Review after: 2026-10-25', 'Review after: ' + value))
            self.assertEqual(self.inspect(), ([], []))
            path.write_text(path.read_text().replace('Review after: ' + value, 'Review after: 2026-10-25'))

    def test_no_deadline_and_deprecated_deadline_are_quiet(self):
        self.note('a.md')
        self.note('b.md', status='deprecated', metadata='Review after: 2026-10-20')
        self.assertEqual(self.inspect(), ([], []))

    def test_candidate_can_be_overdue(self):
        self.note('a.md', status='candidate', metadata='Review after: 2026-10-20')
        self.assertEqual(len(self.inspect()[1]), 1)

    def test_bad_review_dates_are_errors(self):
        path = self.note('a.md', metadata='Review after: 2026-10-25')
        for value in ('2026-02-30', '2026-1-20', '', 'YYYY-MM-DD', '2026-10-19'):
            with self.subTest(value=value):
                path.write_text(NOTE.replace('\n\n## Validation', '\nReview after: ' + value + '\n\n## Validation'))
                self.assertTrue(any('Review after' in error for error in self.inspect()[0]))

    def test_duplicate_review_date_is_error(self):
        self.note('a.md', metadata='Review after: 2026-10-25\nReview after: 2026-10-27')
        self.assertTrue(any('duplicate Review after' in error for error in self.inspect()[0]))

    def test_replacement_chain_and_merge_are_valid(self):
        self.note('a.md', status='deprecated', metadata='Replaced by: [B](b.md)')
        self.note('b.md', status='deprecated', metadata='Replaces: [A](a.md)\nReplaced by: [C](c.md)')
        self.note('d.md', status='deprecated', metadata='Replaced by: [C](c.md)')
        self.note('c.md', metadata='Replaces: [B](b.md), [D](d.md)')
        self.assertEqual(self.inspect(), ([], []))

    def test_missing_reciprocal_link_and_target_are_errors(self):
        self.note('a.md', status='deprecated', metadata='Replaced by: [B](b.md)')
        self.note('b.md')
        self.note('c.md', metadata='Conflicts with: [Missing](missing.md)')
        errors, _ = self.inspect()
        self.assertTrue(any('must link back with Replaces' in error for error in errors))
        self.assertTrue(any('target does not exist: missing.md' in error for error in errors))

    def test_bad_self_external_duplicate_and_multiple_successor_links(self):
        path = self.note('a.md')
        cases = [('Conflicts with', '[A](a.md)', 'same note'),
                 ('Replaced by', '[Outside](../a.md)', 'this directory'),
                 ('Replaces', '[URL](https://example.com/a.md)', 'this directory'),
                 ('Replaces', '[Index](README.md)', 'this directory'),
                 ('Replaces', '[B](b.md), [B](b.md)', 'duplicate Replaces'),
                 ('Replaced by', '[B](b.md), [C](c.md)', 'exactly one successor'),
                 ('Conflicts with', 'b.md', 'requires [Title]')]
        for field, value, expected in cases:
            with self.subTest(value=value):
                path.write_text(NOTE.replace('\n\n## Validation', '\n' + field + ': ' + value + '\n\n## Validation'))
                self.assertTrue(any(expected in error for error in self.inspect()[0]))

    def test_cycle_reported_once_with_valid_reciprocal_links(self):
        self.note('a.md', status='deprecated', metadata='Replaced by: [B](b.md)\nReplaces: [C](c.md)')
        self.note('b.md', status='deprecated', metadata='Replaced by: [C](c.md)\nReplaces: [A](a.md)')
        self.note('c.md', status='deprecated', metadata='Replaced by: [A](a.md)\nReplaces: [B](b.md)')
        errors, warnings = self.inspect()
        self.assertEqual(len(errors), 1)
        self.assertIn('replacement cycle:', errors[0])
        self.assertEqual(warnings, [])

    def test_active_note_with_successor_needs_review(self):
        self.note('a.md', metadata='Replaced by: [B](b.md)')
        self.note('b.md', metadata='Replaces: [A](a.md)')
        errors, warnings = self.inspect()
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn('not deprecated', warnings[0])

    def test_declared_conflict_warns_once_even_if_reciprocal(self):
        self.note('a.md', metadata='Conflicts with: [B](b.md)')
        self.note('b.md', status='candidate', metadata='Conflicts with: [A](a.md)')
        errors, warnings = self.inspect()
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn('unresolved declared conflict: a.md <-> b.md', warnings[0])

    def test_historical_conflict_is_quiet_and_one_sided_conflict_is_allowed(self):
        self.note('a.md', metadata='Conflicts with: [B](b.md)')
        path = self.note('b.md', status='deprecated')
        self.assertEqual(self.inspect(), ([], []))
        path.write_text(path.read_text().replace('Status: deprecated', 'Status: approved'))
        index = self.directory / 'README.md'
        index.write_text(index.read_text().replace('| deprecated |', '| approved |'))
        self.assertEqual(len(self.inspect()[1]), 1)

    def test_fenced_links_do_not_create_relationships(self):
        path = self.note('a.md')
        path.write_text(path.read_text() + '\n~~~markdown\nConflicts with: [Missing](missing.md)\n~~~\n')
        self.assertEqual(self.inspect(), ([], []))

    def test_cli_warnings_strict_mode_dates_and_no_writes(self):
        self.note('a.md', metadata='Review after: 2026-10-25')
        command = [sys.executable, '-B', str(Path(__file__).with_name('check_memory.py')),
                   '--directory', str(self.directory), '--today', '2026-10-26']
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.directory.iterdir()}
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('warning:', result.stderr)
        self.assertIn('1 warning', result.stdout)
        result = subprocess.run(command + ['--warnings-as-errors'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('passed', result.stdout)
        result = subprocess.run(command[:-1] + ['bad-date'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(before, {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.directory.iterdir()})


if __name__ == '__main__':
    unittest.main()
