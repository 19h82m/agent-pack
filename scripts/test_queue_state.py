"""Tests for scripts/queue_state.py: parallel config validation and queue state machine."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import queue_state


class QueueStateTests(unittest.TestCase):
    def test_parallel_errors_catches_misspelled_keys_and_bad_types(self):
        self.assertEqual(queue_state.parallel_errors({'max_lines': 4, 'autostart': 'clear'}), [])
        errs = queue_state.parallel_errors({'max_line': 4, 'autostart': 'always', 'fill_slots': 'yes',
                                            'risky': {'path': []}})
        joined = '\n'.join(errs)
        self.assertIn("unknown key 'max_line'", joined)
        self.assertIn("'autostart'", joined)
        self.assertIn("'fill_slots'", joined)
        self.assertIn("risky.path", joined)

    def test_queue_lifecycle_init_next_claim_review_release_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = Path(tmp) / 'queue.json'
            tasks_file = Path(tmp) / 'tasks.json'
            tasks_file.write_text(json.dumps([
                {'id': 'T-1', 'line': 'A', 'title': 'First', 'writes': ['a.py']},
                {'id': 'T-2', 'line': 'A', 'title': 'Second on A', 'needs': ['T-1'], 'writes': ['a.py']},
                {'id': 'T-3', 'line': 'B', 'title': 'Overlaps a.py', 'writes': ['a.py']},
                {'id': 'T-4', 'line': 'C', 'title': 'Independent held', 'held': True, 'writes': ['c.py']},
            ]))
            self.assertEqual(queue_state.main(['init', '--file', str(q), '--tasks', str(tasks_file), '--max-lines', '2']), 0)

            # T-1 and T-4 are runnable (T-2 needs T-1; T-3 overlaps T-1's write set a.py)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                queue_state.main(['next-runnable', '--file', str(q)])
            self.assertEqual(buf.getvalue().splitlines(), ['T-1', 'T-4'])

            # Claim T-1 -> T-4 still runnable, T-3 still blocked by write overlap
            queue_state.claim_task(q, 'T-1', 'A')
            self.assertEqual([t['id'] for t in queue_state.next_runnable(queue_state.read_queue(q))], ['T-4'])

            # Review with blocking finding -> routes to fixup
            reviewed = queue_state.record_review(q, 'T-1', blocking=1, note='missing check')
            self.assertEqual(reviewed['status'], 'fixup')

            # Re-claim and pass review -> done; now T-2 and T-3 become runnable (up to max_lines=2)
            queue_state.claim_task(q, 'T-1')
            reviewed = queue_state.record_review(q, 'T-1', blocking=0, fix_before_deploy=0)
            self.assertEqual(reviewed['status'], 'done')
            self.assertEqual([t['id'] for t in queue_state.next_runnable(queue_state.read_queue(q))], ['T-2', 'T-4'])

            # Held task passes review -> status held
            queue_state.claim_task(q, 'T-4', 'C')
            self.assertEqual(queue_state.record_review(q, 'T-4')['status'], 'held')

            # Release with blocked -> appears in summary
            queue_state.release_task(q, 'T-3', 'blocked', note='lock busy')
            summary = queue_state.format_summary(queue_state.read_queue(q))
            self.assertIn('done=1', summary)
            self.assertIn('held=1', summary)
            self.assertIn('T-3 [blocked]', summary)


if __name__ == '__main__':
    unittest.main()
