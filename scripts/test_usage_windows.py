"""scripts/usage_windows.py: what each client says about its usage windows, and when new work may start."""
import contextlib
import io
import json
import unittest
from datetime import UTC, datetime
from unittest import mock

import usage_windows as uw

NOW = datetime(2026, 12, 29, 13, 0, tzinfo=UTC)
# Real answers of Claude Code 2.1.358, codex-cli 0.180.0 and agy 1.6.5, cut to the parts that are read.
CLAUDE = """You are currently using your subscription to power your Claude Code usage

Current session: 11% used · 51m of 5h · resets Dec 29, 7:30pm (Europe/Sofia)
Current week (all models): 58% used · day 6 of 7 · resets Dec 31, 12pm (Europe/Sofia)
Current week (Fable): 34% used · resets Dec 31, 12pm (Europe/Sofia)

Last 24h · 4094 requests · 78 sessions
  50%  Start fresh when you switch tasks · run /clear
"""
CODEX = {'rateLimits': {}, 'rateLimitsByLimitId': {'codex': {
    'limitId': 'codex', 'limitName': None,
    'primary': {'usedPercent': 55, 'windowDurationMins': 300, 'resetsAt': 1798555953},
    'secondary': {'usedPercent': 9, 'windowDurationMins': 10080, 'resetsAt': 1799142753}}}}
AGY = {'command': {'name': 'usage', 'data': {'groups': [
    {'name': 'Gemini Models', 'buckets': [
        {'id': 'gemini-weekly', 'window': 'weekly', 'remaining_fraction': 0.7512, 'reset_time': '2027-01-03T01:21:03Z'},
        {'id': 'gemini-5h', 'window': '5h', 'remaining_fraction': 0.005, 'reset_time': '2026-12-29T15:41:20Z'}]},
    {'name': 'Claude and GPT models', 'buckets': [{'id': 'other-5h', 'window': '5h', 'remaining_fraction': 1}]}]}}}


def rows(windows):
    """As (window, scope, used, reset in UTC): the zone of the machine does not matter."""
    return [(row['window'], row['scope'], round(row['used_percent'], 4),
             row['resets_at'] and datetime.fromisoformat(row['resets_at']).astimezone(UTC).strftime('%m-%d %H:%M'))
            for row in windows]


class ParseTests(unittest.TestCase):
    def test_claude(self):
        self.assertEqual(rows(uw.parse_claude(CLAUDE, NOW)), [
            ('5h', '', 11, '12-29 17:30'), ('7d', '', 58, '12-31 10:00'), ('7d', 'Fable', 34, '12-31 10:00')])

    def test_claude_resets(self):
        for text, expected in (('resets 7:30pm (Europe/Sofia)', '2026-12-29T17:30'),
                               ('resets 2am (Europe/Sofia)', '2026-12-30T00:00'),        # passed today: tomorrow
                               ('resets Jan 2, 12am (Europe/Sofia)', '2027-01-01T22:00'),  # the next year
                               ('resets Dec 29, 2pm (Europe/Sofia)', '2026-12-29T12:00'),  # an hour ago, not in a year
                               ('resets soon', None)):
            with self.subTest(text=text):
                at = uw.claude_reset(text, NOW)
                self.assertEqual(at and at.astimezone(UTC).strftime('%Y-%m-%dT%H:%M'), expected)

    def test_codex(self):
        expected = [('5h', '', 55, '12-29 14:52'), ('7d', '', 9, '01-05 09:52')]
        self.assertEqual(rows(uw.parse_codex(CODEX)), expected)
        old = {'rateLimits': CODEX['rateLimitsByLimitId']['codex'], 'rateLimitsByLimitId': None}
        self.assertEqual(rows(uw.parse_codex(old)), expected)

    def test_antigravity_reports_what_remains(self):
        self.assertEqual(rows(uw.parse_antigravity(AGY)), [
            ('7d', 'Gemini Models', 24.88, '01-03 01:21'), ('5h', 'Gemini Models', 99.5, '12-29 15:41'),
            ('5h', 'Claude and GPT models', 0, None)])


class MainTests(unittest.TestCase):
    def main(self, *args, **readers):
        found = {'claude': lambda _: uw.parse_claude(CLAUDE, NOW), 'codex': lambda _: uw.parse_codex(CODEX),
                 'antigravity': lambda _: uw.parse_antigravity(AGY), **readers}
        out, err = io.StringIO(), io.StringIO()
        with (mock.patch.dict(uw.READERS, found), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            return uw.main(list(args)), out.getvalue(), err.getvalue()

    def test_the_cap(self):
        self.assertEqual(self.main()[0], 0)
        code, _, said = self.main('--max', '80')
        self.assertEqual(code, 1)
        self.assertIn('antigravity: 5h (Gemini Models) is 99.5% used, the cap is 80%; resets 2026-12-', said)
        self.assertNotIn('codex', said)
        self.assertEqual(self.main('codex', '--max', '56')[0], 0)
        self.assertEqual(self.main('codex', '--max', '55')[0], 1)

    def test_the_cap_is_compared_unrounded(self):
        for used, cap, code in ((79.96, '80', 0), (80, '80', 1), (80.041, '80.04', 1), (80.03, '80.04', 0)):
            with self.subTest(used=used, cap=cap):
                self.assertEqual(self.main('codex', '--max', cap, codex=lambda _, used=used: [uw.window('5h', '', used, None)])[0], code)

    def test_unknown_is_never_free(self):
        def missing(_):
            raise FileNotFoundError('codex')
        partly = CLAUDE.replace('58% used', 'unknown')   # one window is read, the other may be full
        for reader in (missing, lambda _: [], lambda _: uw.parse_claude(partly, NOW), lambda _: uw.parse_codex({}), lambda _: uw.parse_antigravity({'a': 1})):
            with self.subTest(reader=reader):
                code, out, said = self.main('codex', 'claude', '--max', '90', codex=reader)
                self.assertEqual(code, 2)
                self.assertIn('codex        unknown: ', out)
                self.assertIn('codex: usage windows unknown', said)
                self.assertIn('claude       5h', out)

    def test_json_and_arguments(self):
        found = json.loads(self.main('codex', '--json')[1])
        self.assertEqual((found[0]['client'], found[0]['error'], found[0]['windows'][0]['used_percent']), ('codex', None, 55))
        for args in (('gemini',), ('--max', '0'), ('--max', '101')):
            with self.subTest(args=args), self.assertRaises(SystemExit) as stopped:
                self.main(*args)
            self.assertEqual(stopped.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
