"""The usage ledger: session discovery, the Codex and OpenCode readers and the detail breakdown's helpers. Client
homes are temporary folders; no real transcripts are read."""

import contextlib
import io
import json
import os
import sqlite3
import stat
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import usage_ledger
from usage_ledger import (
    STREAKS,
    bash_kind,
    close_streak,
    counted,
    fleet_run_metrics,
    fleet_run_rows,
    review_usage,
    subagent_role,
)


class Prices(unittest.TestCase):
    def test_the_ledger_counts_with_the_configured_prices_and_refuses_wrong_ones(self):
        usage_ledger.prices.cache_clear()
        self.addCleanup(usage_ledger.prices.cache_clear)
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(usage_ledger, "ROOT", Path(folder)):
            (Path(folder) / "config").mkdir()
            config = Path(folder) / "config/usage.json"
            config.write_text(json.dumps({"prices": {"opus": {"input": 9, "output": 8, "cache_read": 7}}}))
            self.assertEqual(usage_ledger.price("claude-opus-5-5"), (9, 8, 7))
            self.assertEqual(usage_ledger.price("claude-haiku-5-5"), (0.5, 2.5, 0.05))
            usage_ledger.prices.cache_clear()
            config.write_text(json.dumps({"prices": {"opus": 9}}))
            with self.assertRaisesRegex(SystemExit, "prices.opus"):
                usage_ledger.price("claude-opus-5-5")


class PriceFamily(unittest.TestCase):
    def test_a_family_alias_prices_as_its_own_family(self):
        for alias in ("opus", "sonnet", "haiku"):
            self.assertEqual(usage_ledger.family(alias), alias)
            self.assertEqual(usage_ledger.family(f"claude-{alias}-5-5"), alias)


class BashKind(unittest.TestCase):
    def test_groups_git_and_gh_by_subcommand(self):
        self.assertEqual(bash_kind("git status --short"), "git status")
        self.assertEqual(bash_kind("gh pr checks 12 --watch"), "gh pr checks")

    def test_skips_cd_prefix_env_and_timeout(self):
        self.assertEqual(bash_kind("cd /repo && FOO=1 git -C x log -1"), "git log")
        self.assertEqual(
            bash_kind("timeout 60 python3 -B scripts/preflight.py --check-pr 5"),
            "python3 preflight.py",
        )

    def test_python_script_with_subcommand_and_module(self):
        self.assertEqual(
            bash_kind("python3 -B scripts/queue_state.py claim --run 1"),
            "python3 queue_state.py claim",
        )
        self.assertEqual(bash_kind("python3 -m pytest -q"), "python3 -m pytest")

    def test_first_line_only_and_empty(self):
        self.assertEqual(bash_kind("rg -n foo\nsed -n 1p x"), "rg")
        self.assertEqual(bash_kind(""), "?")
        self.assertEqual(bash_kind("cd /repo"), "cd")

    def test_leading_assignments_inline_scripts_and_sed(self):
        self.assertEqual(
            bash_kind("D=/tmp/x; python3 -B scripts/cross_check.py review --step a"),
            "python3 cross_check.py review",
        )
        self.assertEqual(
            bash_kind("cd /repo && python3 - <<'EOF'\nprint(1)\nEOF"),
            "python3 - (inline script)",
        )
        self.assertEqual(bash_kind("sed -i 's/a/b/' f"), "sed -i")
        self.assertEqual(bash_kind("sed -n 1,20p f"), "sed")
        self.assertEqual(
            bash_kind('P="python3 -B scripts/run_progress.py"; $P task --run 1'), "$P"
        )


class Streaks(unittest.TestCase):
    def test_buckets_and_reset(self):
        streaks = {k: [0, 0, 0.0] for _, k in STREAKS}
        for n in (1, 3, 12, 25):
            run = [n, n * 0.05]
            close_streak(streaks, run)
            self.assertEqual(run, [0, 0.0])
        close_streak(streaks, [0, 0.0])
        self.assertEqual([streaks[k][0] for _, k in STREAKS], [1, 1, 0, 1, 1])
        self.assertEqual(streaks["20+"][1], 25)


class Counted(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.base)
        self.main = self.base / "proj"
        self.wt = self.base / "elsewhere/proj-wt"
        for d in (self.main, self.wt, self.base / "proj-other/.git", self.base / "proj-cross-check/run-2"):
            d.mkdir(parents=True)
        self.paths = [self.main, self.wt]

    def test_checkout_worktrees_and_subfolders(self):
        self.assertTrue(counted(str(self.main), self.paths))
        self.assertTrue(counted(str(self.main / ".claude/worktrees/x"), self.paths))
        self.assertTrue(counted(str(self.wt / "sub"), self.paths))

    def test_removed_sibling_worktree_counts_unless_another_repository_claims_it(self):
        self.assertTrue(counted(str(self.base / "proj-q-line"), self.paths))
        self.assertTrue(counted(str(self.base / "proj-cross-check/run-1"), self.paths))  # parent holds other runs
        self.assertTrue(counted(str(self.base / "proj-gone/x"), self.paths))
        self.assertFalse(counted(str(self.base / "proj-other"), self.paths))  # exists: another repository
        self.assertFalse(counted(str(self.base / "proj-other-cross-check/run"), self.paths))
        self.assertFalse(counted(str(self.base / "proj-other/removed-dir"), self.paths))
        self.assertFalse(counted(str(self.base / "project2"), self.paths))
        self.assertFalse(counted("/tmp/cross-check-abc/start", self.paths))
        self.assertFalse(counted(None, self.paths))


class Clients(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.home)
        self.proj = self.home / "proj"
        (self.proj / "reports/cross-check/run1").mkdir(parents=True)
        (self.proj / "reports/cross-check/run1/status.json").write_text(
            json.dumps({"sessions": {"opencode": "ses_cc", "codex": "cx-cc"}}))
        env = mock.patch.dict(os.environ, {"CODEX_HOME": str(self.home / "codex"),
                                           "XDG_DATA_HOME": str(self.home / "data")})
        env.start()
        self.addCleanup(env.stop)
        zone = mock.patch.object(usage_ledger, "TZ", ZoneInfo("UTC"))
        zone.start()
        self.addCleanup(zone.stop)
        self.since = datetime(2026, 12, 1, tzinfo=ZoneInfo("UTC"))
        self.keep = lambda d: date(2026, 12, 1) <= d < date(2026, 12, 15)

    def rollout(self, name, sid, cwd, events):
        f = self.home / "codex/sessions/2026/12/10" / f"rollout-{name}.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        lines = [{"type": "session_meta", "payload": {"id": sid, "cwd": cwd}},
                 {"type": "turn_context", "payload": {"model": "gpt-x"}}, *events]
        f.write_text("".join(json.dumps(x) + "\n" for x in lines))

    @staticmethod
    def token(ts, total, inp, cached, out):
        last = {"input_tokens": inp, "cached_input_tokens": cached, "output_tokens": out}
        return {"timestamp": ts, "type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": {"total_tokens": total}, "last_token_usage": last}}}

    def test_codex_counts_each_request_once_and_splits_cached_input(self):
        ev = [self.token("2026-12-10T10:00:00Z", 100, 100, 40, 5),
              self.token("2026-12-10T10:00:01Z", 100, 100, 40, 5),  # repeated event, same total
              self.token("2026-12-11T10:00:00Z", 250, 150, 100, 7),
              self.token("2026-11-20T10:00:00Z", 300, 50, 0, 1)]  # outside the window
        self.rollout("a", "cx-1", str(self.proj / "sub"), ev)
        self.rollout("b", "cx-cc", "/tmp/cross-check-1/start", ev[:1])  # recorded by a cross-check run
        self.rollout("c", "cx-2", "/elsewhere", ev)
        got = usage_ledger.codex_usage(self.keep, self.since, [self.proj])
        self.assertEqual(got[(date(2026, 12, 10), "gpt-x")], [2, 120, 80, 0, 10])
        self.assertEqual(got[(date(2026, 12, 11), "gpt-x")], [1, 50, 100, 0, 7])
        self.assertEqual(len(got), 2)

    def test_a_kept_review_session_counts_from_its_review_record_only(self):
        ev = [self.token("2026-12-10T10:00:00Z", 100, 100, 40, 5)]
        self.rollout("a", "cx-1", str(self.proj), ev)
        self.rollout("b", "cx-review", str(self.proj), ev)
        log = self.proj / "reports/cross-check/review-usage.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(json.dumps({"at": "2026-12-10T10:00:00Z", "client": "codex", "session": "cx-review"}) + "\n"
                       + json.dumps({"at": "2026-12-10T10:00:00Z", "client": "codex"}) + "\n")
        got = usage_ledger.codex_usage(self.keep, self.since, [self.proj])
        self.assertEqual(got[(date(2026, 12, 10), "gpt-x")], [1, 60, 40, 0, 5])

    def record_attempts(self, rows):
        path = usage_ledger.records_path(self.proj)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps({'run': str(index), 'role': 'cross-check',
                                           'at': '2026-12-10T12:00:00Z', 'model': 'gpt-x', **row}) + '\n'
                                for index, row in enumerate(rows)))

    def test_cross_check_codex_runner_fills_only_missing_native_session_days(self):
        self.record_attempts([
            {'client': 'codex', 'session': 'old-native', 'fresh': 60, 'cached': 40, 'output': 5},
            {'client': 'codex', 'session': 'ephemeral', 'fresh': 20, 'cached': 10, 'write': 3, 'output': 4},
            {'client': 'codex', 'session': None, 'fresh': 7, 'output': 1},
            {'client': 'codex', 'session': 'old-native', 'fresh': 8, 'output': 2,
             'at': '2026-12-11T12:00:00Z'},
            {'client': 'codex', 'fresh': 999},  # legacy record without provenance is ambiguous
            {'client': 'codex', 'session': 'review', 'role': 'review', 'fresh': 999},
        ])
        self.rollout('native', 'old-native', '/tmp/removed-worktree', [self.token('2026-12-10T11:00:00Z', 100, 100, 40, 5)])
        rows = usage_ledger.cross_check_runner_rows([self.proj, self.proj])
        self.assertEqual(len(rows), 4)
        seen = set()
        native = usage_ledger.codex_usage(self.keep, self.since, [self.proj], rows, seen)
        fallback = usage_ledger.cross_check_runner_usage(self.keep, rows, seen)
        self.assertEqual(native[(date(2026, 12, 10), 'gpt-x')], [1, 60, 40, 0, 5])
        self.assertEqual(fallback[(date(2026, 12, 10), 'codex', 'gpt-x')], [2, 27, 10, 3, 5])
        self.assertEqual(fallback[(date(2026, 12, 11), 'codex', 'gpt-x')], [1, 8, 0, 0, 2])

    def test_native_attempt_interval_avoids_midnight_duplicates_and_keeps_other_attempts(self):
        self.record_attempts([
            {'client': 'codex', 'session': 'same', 'fresh': 60, 'cached': 40, 'output': 5,
             'started_at': '2026-12-10T23:59:00Z', 'at': '2026-12-11T00:01:00Z'},
            {'client': 'codex', 'session': 'same', 'fresh': 7, 'output': 1,
             'started_at': '2026-12-10T20:00:00Z', 'at': '2026-12-10T20:01:00Z'},
        ])
        self.rollout('native', 'same', '/tmp/removed-worktree', [self.token('2026-12-10T23:59:30Z', 100, 100, 40, 5)])
        rows = usage_ledger.cross_check_runner_rows([self.proj])
        seen = set()
        usage_ledger.codex_usage(self.keep, self.since, [self.proj], rows, seen)
        fallback = usage_ledger.cross_check_runner_usage(self.keep, rows, seen)
        self.assertEqual(dict(fallback), {(date(2026, 12, 10), 'codex', 'gpt-x'): [1, 7, 0, 0, 1]})
        # The day before the ledger window has already been persisted: native tokens there still suppress the
        # runner's end-of-attempt row on the new day, without appending the older native tokens again.
        after_midnight = lambda day: day == date(2026, 12, 11)
        seen = set()
        native = usage_ledger.codex_usage(after_midnight, datetime(2026, 12, 11, tzinfo=ZoneInfo('UTC')),
                                          [self.proj], rows, seen)
        self.assertEqual(dict(native), {})
        self.assertEqual(dict(usage_ledger.cross_check_runner_usage(after_midnight, rows, seen)), {})

    def test_opencode_uses_prior_session_ids_and_excludes_kept_reviews(self):
        self.record_attempts([
            {'client': 'opencode', 'session': 'ses_previous', 'model': 'm1', 'fresh': 10, 'output': 5},
            {'client': 'opencode', 'session': 'ses_missing', 'model': 'm1', 'fresh': 7, 'output': 2},
        ])
        log = self.proj / 'reports/cross-check/review-usage.jsonl'
        log.write_text(json.dumps({'client': 'opencode', 'session': 'ses_review', 'at': '2026-12-10T12:00:00Z',
                                   'model': 'm1', 'input': 10, 'output': 5}) + '\n')
        db = self.home / 'data/opencode/opencode.db'
        db.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(db)) as con:
            con.execute('create table session_v2 (id text, parent_id text, directory text)')
            con.execute('create table session_message (session_id text, type text, data text, time_created int)')
            con.executemany('insert into session_v2 values (?, ?, ?)', [
                ('ses_previous', None, '/tmp/old-opencode-start'), ('ses_review', None, str(self.proj))])
            msg = json.dumps({'model': {'id': 'm1'}, 'tokens': {'input': 10, 'output': 5}})
            ms = int(datetime(2026, 12, 10, 12, tzinfo=ZoneInfo('UTC')).timestamp() * 1000)
            con.executemany('insert into session_message values (?, ?, ?, ?)', [
                (sid, 'assistant', msg, ms) for sid in ('ses_previous', 'ses_review')])
            con.commit()
        rows = usage_ledger.cross_check_runner_rows([self.proj])
        seen = set()
        native = usage_ledger.opencode_usage(self.keep, self.since, [self.proj], rows, seen)
        fallback = usage_ledger.cross_check_runner_usage(self.keep, rows, seen)
        self.assertEqual(native[(date(2026, 12, 10), 'm1')], [1, 10, 0, 0, 5])
        self.assertEqual(fallback[(date(2026, 12, 10), 'opencode', 'm1')], [1, 7, 0, 0, 2])
        self.assertEqual(usage_ledger.review_usage(self.keep, [self.proj], root=self.proj)[
            (date(2026, 12, 10), 'opencode', 'm1')], [1, 10, 0, 0, 5])

    def test_codex_input_leaves_out_the_cache_write_part(self):
        ev = self.token("2026-12-10T10:00:00Z", 110, 100, 40, 10)
        ev["payload"]["info"]["last_token_usage"]["cache_write_input_tokens"] = 30
        self.rollout("a", "cx-1", str(self.proj), [ev])
        got = usage_ledger.codex_usage(self.keep, self.since, [self.proj])
        self.assertEqual(got[(date(2026, 12, 10), "gpt-x")], [1, 30, 40, 30, 10])

    def test_codex_thread_in_both_history_trees_counts_once_from_the_longer_copy(self):
        ev = [self.token("2026-12-10T10:00:00Z", 100, 100, 40, 5), self.token("2026-12-10T11:00:00Z", 200, 100, 40, 5)]
        self.rollout("a", "cx-1", str(self.proj), ev[:1])
        stale = (self.home / "codex/sessions/2026/12/10/rollout-a.jsonl").read_text()
        archived = self.home / "codex/archived_sessions/rollout-a.jsonl"
        archived.parent.mkdir(parents=True)
        archived.write_text(stale)  # sorts first, shorter
        self.rollout("a", "cx-1", str(self.proj), ev)
        got = usage_ledger.codex_usage(self.keep, self.since, [self.proj])
        self.assertEqual(got[(date(2026, 12, 10), "gpt-x")][0], 2)

    def test_codex_rollout_with_a_blank_or_broken_first_line_still_counts(self):
        ev = [self.token("2026-12-10T10:00:00Z", 100, 100, 40, 5)]
        for name, first in (("a", "\n"), ("b", "{not json\n")):
            self.rollout(name, f"cx-{name}", str(self.proj), ev)
            f = self.home / f"codex/sessions/2026/12/10/rollout-{name}.jsonl"
            f.write_text(first + f.read_text())
        got = usage_ledger.codex_usage(self.keep, self.since, [self.proj])
        self.assertEqual(got[(date(2026, 12, 10), "gpt-x")][0], 2)

    def test_codex_rollout_with_bytes_that_are_no_utf8_still_counts(self):
        self.rollout("a", "cx-1", str(self.proj), [self.token("2026-12-10T10:00:00Z", 100, 100, 40, 5)])
        f = self.home / "codex/sessions/2026/12/10/rollout-a.jsonl"
        lines = f.read_bytes().splitlines(keepends=True)
        f.write_bytes(lines[0] + b"\xff\xfe\n" + b"".join(lines[1:]))   # a damaged line between session_meta and the event
        got = usage_ledger.codex_usage(self.keep, self.since, [self.proj])
        self.assertEqual(got[(date(2026, 12, 10), "gpt-x")][0], 1)

    def test_opencode_unreadable_database_stops_update_and_old_schema_is_skipped(self):
        db = self.home / "data/opencode/opencode.db"
        db.parent.mkdir(parents=True)
        db.write_bytes(b"not a database" * 100)
        with self.assertRaises(SystemExit):
            usage_ledger.opencode_usage(self.keep, self.since, [self.proj])
        db.unlink()
        sqlite3.connect(db).execute("create table message (id text)").connection.close()
        with mock.patch("sys.stderr"):
            self.assertEqual(dict(usage_ledger.opencode_usage(self.keep, self.since, [self.proj])), {})

    def test_opencode_counts_project_and_cross_check_sessions_with_children(self):
        db = self.home / "data/opencode/opencode.db"
        db.parent.mkdir(parents=True)
        con = sqlite3.connect(db)
        con.execute("create table session_v2 (id text, parent_id text, directory text)")
        con.execute("create table session_message (session_id text, type text, data text, time_created int)")
        con.executemany("insert into session_v2 values (?, ?, ?)", [
            ("ses_p", None, str(self.proj)), ("ses_cc", None, "/tmp/cross-check-x/start"),
            ("ses_child", "ses_cc", "/tmp/cross-check-x/start"), ("ses_other", None, "/elsewhere")])
        msg = json.dumps({"model": {"id": "m1"}, "tokens": {"input": 10, "output": 3, "reasoning": 2,
                                                            "cache": {"read": 50, "write": 1}}})
        ms = int(datetime(2026, 12, 10, 12, tzinfo=ZoneInfo("UTC")).timestamp() * 1000)
        con.executemany("insert into session_message values (?, ?, ?, ?)", [
            (sid, "assistant", msg, ms) for sid in ("ses_p", "ses_cc", "ses_child", "ses_other")
        ] + [("ses_p", "user", msg, ms)])
        con.commit()
        con.close()
        got = usage_ledger.opencode_usage(self.keep, self.since, [self.proj])
        self.assertEqual(dict(got), {(date(2026, 12, 10), "m1"): [3, 30, 150, 3, 15]})


class Update(unittest.TestCase):
    def setUp(self):
        self.out = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.out)
        self.patches = [mock.patch.object(usage_ledger, "OUT", self.out),
                        mock.patch.object(usage_ledger, "project_paths", lambda: [self.out]),
                        mock.patch.object(usage_ledger, "claude_transcripts", lambda paths: iter(())),
                        mock.patch.object(usage_ledger, "codex_usage", lambda *a: {}),
                        mock.patch.object(usage_ledger, "opencode_usage", lambda *a: {}),
                        mock.patch.object(usage_ledger, "review_usage", lambda *a, **k: {})]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_rows_of_an_interrupted_update_are_dropped_and_every_day_is_marked(self):
        today = datetime.now(usage_ledger.TZ).date()
        last, left = today - timedelta(days=3), today - timedelta(days=2)
        header = ",".join(usage_ledger.DAY_FIELDS)
        (self.out / "daily.csv").write_text(f"{header}\n{last}" + ",0" * (len(usage_ledger.DAY_FIELDS) - 1) + "\n")
        (self.out / "clients.csv").write_text(f"date,client,model,requests,input,cached,write,output\n"
                                              f"{last},codex,m,1,1,1,0,1\n{left},codex,m,1,1,1,0,1\n")
        (self.out / "segments.csv").write_text(f"end_date,start_ctx,peak_ctx,requests\n{left},1,2,5\n")
        with mock.patch("sys.stderr"), mock.patch("sys.stdout"):
            usage_ledger.update()
        clients = usage_ledger.read(self.out / "clients.csv")
        self.assertEqual([(r["date"], r["client"]) for r in clients],  # the marked row, then a none row per new day
                         [(str(last), "codex"), (str(left), "none"), (str(today - timedelta(days=1)), "none")])
        self.assertEqual(len((self.out / "segments.csv").read_text().splitlines()), 1)
        self.assertEqual(list(self.out.glob(".*.tmp")), [])
        days = [r["date"] for r in usage_ledger.read(self.out / "daily.csv")]
        self.assertEqual(days, [str(last + timedelta(days=i)) for i in range(3)])  # days without use included
        self.assertEqual(usage_ledger.last_day(), today - timedelta(days=1))
        self.assertTrue((self.out / "README.md").exists())

    def test_a_failing_reader_leaves_the_ledger_unchanged(self):
        (self.out / "segments.csv").write_text("end_date,start_ctx,peak_ctx,requests\n2000-01-01,1,2,5\n")
        before = {f.name: f.read_text() for f in self.out.iterdir()}
        with mock.patch.object(usage_ledger, "opencode_usage", side_effect=SystemExit("cannot read")), \
                self.assertRaises(SystemExit):
            usage_ledger.update()
        self.assertEqual({f.name: f.read_text() for f in self.out.iterdir()}, before)

    def test_report_of_a_period_without_main_requests(self):
        header = ",".join(usage_ledger.DAY_FIELDS)
        zero = ",0" * (len(usage_ledger.DAY_FIELDS) - 1)
        (self.out / "daily.csv").write_text(f"{header}\n2026-12-10{zero}\n2026-12-11{zero}\n")
        (self.out / "segments.csv").write_text("end_date,start_ctx,peak_ctx,requests\n")
        (self.out / "subagents.csv").write_text("date,kind,usd,runs\n")
        (self.out / "clients.csv").write_text("date,client,model,requests,input,cached,write,output\n"
                                              "2026-12-10,none,-,0,0,0,0,0\n2026-12-11,codex,m,4,10,30,0,2\n"
                                              "2026-12-12,codex,m,99,1,1,0,1\n")  # after the marker: unfinished
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            usage_ledger.report(["A:2026-12-10:2026-12-17"])
        self.assertIn("A (2 days", out.getvalue())
        self.assertIn("codex m 2 req/day", out.getvalue())  # two covered days, not seven; 2026-12-12 not marked


class LocalZone(unittest.TestCase):
    def test_named_zone_from_tz(self):
        with mock.patch.dict(os.environ, {"TZ": ":Europe/Sofia"}):
            self.assertEqual(str(usage_ledger.local_zone()), "Europe/Sofia")


class ReworkAndFleetMetrics(unittest.TestCase):
    def test_subagent_role_classification(self):
        self.assertEqual(subagent_role("ap-reviewer", "Review PR 42"), "review")
        self.assertEqual(subagent_role("ap-security-reviewer", "Audit auth"), "review")
        self.assertEqual(subagent_role("ap-verifier", "Check the review findings"), "review")
        self.assertEqual(subagent_role("ap-task-implementer", "Implement T-1"), "implement")
        self.assertEqual(subagent_role("ap-task-implementer", "Fixup review findings for T-1"), "fixup")
        self.assertEqual(subagent_role("general-purpose", "Review-fix for branch"), "fixup")
        self.assertEqual(subagent_role("ap-explorer", "Find callers"), "other")

    def test_fleet_run_metrics_filters_project_window_and_counts_first_pass(self):
        runs_dir = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, runs_dir)
        utc = ZoneInfo("UTC")
        start = datetime(2026, 12, 10, tzinfo=utc)
        end = datetime(2026, 12, 15, tzinfo=utc)

        # In-window parallel-queue run 1:
        # T-1 first-pass done; T-2 had separate fixup T-2b (must count as 1 done original, 0 first-pass);
        # T-3 needs_decision
        (runs_dir / "r1.json").write_text(json.dumps({
            "run": "r1",
            "kind": "parallel-queue",
            "project": "demo",
            "created": "2026-12-10T00:00:00Z",
            "tasks": [
                {"id": "T-1", "status": "done"},
                {"id": "T-2", "status": "done"},
                {"id": "T-2b", "status": "done"},
                {"id": "T-3", "status": "needs_decision"},
            ],
            "events": [
                {"at": "2026-12-10T01:00:00Z", "event": "task", "task": "T-1", "status": "done"},
                {"at": "2026-12-10T01:05:00Z", "event": "review", "task": "T-1", "status": "done", "findings": 0},
                {"at": "2026-12-10T01:10:00Z", "event": "task", "task": "T-2", "status": "done"},
                {"at": "2026-12-10T01:15:00Z", "event": "task", "task": "T-2b", "status": "fixup"},
                {"at": "2026-12-10T01:20:00Z", "event": "task", "task": "T-2b", "status": "done"},
                {"at": "2026-12-10T01:25:00Z", "event": "review", "task": "T-2", "status": "done", "findings": 3},
                {"at": "2026-12-10T01:30:00Z", "event": "task", "task": "T-3", "status": "needs_decision"},
            ],
        }))
        # In-window parallel run 2: batched fixup T-1b covers BOTH T-1 and T-2 via for_tasks -> 0 first-pass
        (runs_dir / "r2.json").write_text(json.dumps({
            "run": "r2",
            "kind": "parallel",
            "project": "demo",
            "created": "2026-12-14T23:59:59Z",
            "tasks": [
                {"id": "T-1", "status": "done"},
                {"id": "T-2", "status": "done"},
                {"id": "T-1b", "status": "done", "for_tasks": ["T-1", "T-2"]},
            ],
            "events": [
                {"at": "2026-12-14T23:59:59Z", "event": "task", "task": "T-1b", "status": "fixup", "for_tasks": ["T-1", "T-2"]},
                {"at": "2026-12-14T23:59:59Z", "event": "task", "task": "T-1b", "status": "done"},
                {"at": "2026-12-14T23:59:59Z", "event": "review", "task": "T-1", "status": "done", "findings": 1},
            ],
        }))
        # Unrelated kinds in same directory: one-by-one and cross-check (no kind) must be excluded
        (runs_dir / "one_by_one.json").write_text(json.dumps({
            "run": "obo1", "kind": "one-by-one", "project": "demo",
            "created": "2026-12-12T10:00:00Z",
            "tasks": [{"id": "O-1", "status": "done"}], "events": [],
        }))
        (runs_dir / "cross_check.json").write_text(json.dumps({
            "run": "cc1", "project": "demo", "created": "2026-12-12T11:00:00Z",
            "tasks": [], "events": [],
        }))
        # Boundary: exactly at end (excluded), wrong project (excluded), broken JSON (ignored)
        (runs_dir / "at_end.json").write_text(json.dumps({
            "run": "r3", "kind": "parallel", "project": "demo", "created": "2026-12-15T00:00:00Z",
            "tasks": [{"id": "T-9", "status": "done"}], "events": [],
        }))
        (runs_dir / "other.json").write_text(json.dumps({
            "run": "r4", "kind": "parallel", "project": "other", "created": "2026-12-12T00:00:00Z",
            "tasks": [{"id": "T-9", "status": "done"}], "events": [],
        }))
        (runs_dir / "broken.json").write_text("{not json")

        m = fleet_run_metrics(start, end, project="demo", runs_dir=runs_dir)
        self.assertEqual(m, {
            "runs": 2,
            "done": 4,
            "first_pass": 1,
            "fixup_tasks": 2,
            "reviews": 3,
            "findings": 4,
            "reviews_with_findings": 3,
            "human_stops": 1,
        })
        self.assertIsNone(fleet_run_metrics(start, end, project="absent", runs_dir=runs_dir))

    def test_fleet_run_rows_persists_finished_runs_and_respects_project_root(self):
        fleet_tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, fleet_tmp)
        runs_dir = fleet_tmp / "runs"
        runs_dir.mkdir()
        proj = Path(tempfile.mkdtemp()) / "demo"
        other_same_name = Path(tempfile.mkdtemp()) / "demo"
        proj.mkdir(parents=True)
        other_same_name.mkdir(parents=True)
        self.addCleanup(__import__("shutil").rmtree, proj.parent)
        self.addCleanup(__import__("shutil").rmtree, other_same_name.parent)

        (runs_dir / "ok.json").write_text(json.dumps({
            "run": "r-ok", "kind": "parallel", "project": "demo", "project_root": str(proj),
            "status": "done", "created": "2026-12-10T01:00:00Z", "finished": "2026-12-11T02:00:00Z",
            "tasks": [{"id": "T-1", "status": "done"}],
            "events": [{"at": "2026-12-11T01:00:00Z", "event": "review", "task": "T-1", "status": "done", "findings": 2}],
        }))
        # Same project basename, different canonical project_root -> must be excluded
        (runs_dir / "other_path.json").write_text(json.dumps({
            "run": "r-other", "kind": "parallel", "project": "demo", "project_root": str(other_same_name),
            "status": "done", "created": "2026-12-10T01:00:00Z", "finished": "2026-12-11T02:00:00Z",
            "tasks": [{"id": "T-9", "status": "done"}], "events": [],
        }))
        # Nested vendor repo under proj with same basename must NOT match proj
        nested_vendor = proj / "vendor" / "demo"
        nested_vendor.mkdir(parents=True)
        (runs_dir / "nested.json").write_text(json.dumps({
            "run": "r-nested", "kind": "parallel", "project": "demo", "project_root": str(nested_vendor),
            "status": "done", "created": "2026-12-10T01:00:00Z", "finished": "2026-12-11T02:00:00Z",
            "tasks": [{"id": "T-8", "status": "done"}], "events": [],
        }))
        # Archived run (saved by run_progress sweep before deleting JSON) IS still captured
        (runs_dir.parent / "runs-archive.jsonl").write_text(json.dumps({
            "run": "r-arch", "kind": "parallel-queue", "project": "demo", "project_root": str(proj),
            "status": "done", "created": "2026-12-10T01:00:00Z", "finished": "2026-12-11T03:00:00Z",
            "tasks": [{"id": "T-2", "status": "done"}], "events": [],
        }) + "\n")
        # Still running -> not persisted to runs.csv yet
        (runs_dir / "running.json").write_text(json.dumps({
            "run": "r-live", "kind": "parallel", "project": "demo", "project_root": str(proj),
            "status": "running", "created": "2026-12-11T01:00:00Z", "tasks": [], "events": [],
        }))

        with mock.patch.object(usage_ledger, "TZ", ZoneInfo("UTC")):
            rows = fleet_run_rows(lambda d: d == date(2026, 12, 11), [proj], project="demo", runs_dir=runs_dir)
        by_id = {r["run"]: r for r in rows}
        self.assertEqual(set(by_id), {"r-ok", "r-arch"})
        self.assertEqual(by_id["r-ok"]["done"], 1)
        self.assertEqual(by_id["r-ok"]["first_pass"], 1)
        self.assertEqual(by_id["r-ok"]["reviews_with_findings"], 1)
        self.assertEqual(by_id["r-ok"]["findings"], 2)

    def test_review_usage_reads_runner_jsonl_without_double_counting_claude(self):
        repo = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, repo)
        log = repo / "reports/cross-check/review-usage.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text("\n".join([
            json.dumps({"at": "2026-12-11T10:00:00Z", "client": "codex", "model": "gpt-6.2-sol",
                        "requests": 3, "input": 100, "cached": 50, "write": 0, "output": 20}),
            json.dumps({"at": "2026-12-11T11:00:00Z", "client": "antigravity", "model": "gemini-4",
                        "input": 200, "cached": 0, "write": 0, "output": 30}),
            # Claude is already counted from transcripts -> ignored here
            json.dumps({"at": "2026-12-11T12:00:00Z", "client": "claude", "model": "claude-opus-5-5",
                        "input": 999, "cached": 0, "write": 0, "output": 99}),
        ]) + "\n")
        with mock.patch.object(usage_ledger, "TZ", ZoneInfo("UTC")):
            res = review_usage(lambda d: d == date(2026, 12, 11), [repo], root=repo)
        self.assertEqual(res[(date(2026, 12, 11), "codex", "gpt-6.2-sol")], [3, 100, 50, 0, 20])
        self.assertEqual(res[(date(2026, 12, 11), "antigravity", "gemini-4")], [1, 200, 0, 0, 30])
        self.assertNotIn((date(2026, 12, 11), "claude", "claude-opus-5-5"), res)

    def test_forked_claude_transcripts_deduplicate_shared_message_ids(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, tmp)
        out = tmp / "usage"
        out.mkdir()
        yday = (datetime.now(ZoneInfo("UTC")).date() - timedelta(days=1)).isoformat()
        shared = json.dumps({
            "type": "assistant", "timestamp": f"{yday}T10:00:00Z",
            "message": {"id": "msg_shared", "model": "claude-sonnet-5-5",
                        "usage": {"input_tokens": 1000, "cache_read_input_tokens": 0, "output_tokens": 100}},
        })
        branch_a = json.dumps({
            "type": "assistant", "timestamp": f"{yday}T10:01:00Z",
            "message": {"id": "msg_a", "model": "claude-sonnet-5-5",
                        "usage": {"input_tokens": 500, "cache_read_input_tokens": 0, "output_tokens": 50}},
        })
        # Forked branch_b happens > 1 hour after shared -> pause_rewrite_usd must still be recorded
        branch_b = json.dumps({
            "type": "assistant", "timestamp": f"{yday}T11:02:00Z",
            "message": {"id": "msg_b", "model": "claude-sonnet-5-5",
                        "usage": {"input_tokens": 500, "cache_creation_input_tokens": 100_000,
                                  "cache_read_input_tokens": 0, "output_tokens": 50}},
        })
        f1, f2 = tmp / "s1.jsonl", tmp / "s2.jsonl"
        f1.write_text(shared + "\n" + branch_a + "\n")
        f2.write_text(shared + "\n" + branch_b + "\n")
        with (
            mock.patch.object(usage_ledger, "OUT", out),
            mock.patch.object(usage_ledger, "TZ", ZoneInfo("UTC")),
            mock.patch.object(usage_ledger, "project_paths", return_value=[tmp]),
            mock.patch.object(usage_ledger, "claude_transcripts", return_value=[(f1, False), (f2, False)]),
            mock.patch.object(usage_ledger, "codex_usage", return_value={}),
            mock.patch.object(usage_ledger, "opencode_usage", return_value={}),
            mock.patch.object(usage_ledger, "review_usage", return_value={}),
            mock.patch.object(usage_ledger, "fleet_run_rows", return_value=[]),
            mock.patch("sys.stdout", io.StringIO()),
        ):
            usage_ledger.update()
        rows = [r for r in usage_ledger.read(out / "daily.csv") if r["date"] == yday]
        self.assertEqual(len(rows), 1)
        # 3 unique requests (msg_shared counted once, plus msg_a and msg_b), not 4
        self.assertEqual(float(rows[0]["main_req"]), 3.0)
        # Pause rewrite after >1h from msg_shared to msg_b is preserved ($0.25 for 100k sonnet 5m cache write)
        self.assertAlmostEqual(float(rows[0]["pause_rewrite_usd"]), 0.25, places=4)

    def test_write_csv_merges_new_columns_into_existing_schema(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, tmp)
        # Old runs.csv header without reviews_with_findings
        old_header = "end_date,run,kind,done,first_pass,fixup_tasks,reviews,findings,human_stops\n"
        (tmp / "runs.csv").write_text(old_header + "2026-12-10,r-old,parallel,2,2,0,2,0,0\n", encoding="utf-8")
        new_row = {
            "end_date": date(2026, 12, 11), "run": "r-new", "kind": "parallel",
            "done": 1, "first_pass": 1, "fixup_tasks": 0, "reviews": 1,
            "reviews_with_findings": 1, "findings": 2, "human_stops": 0,
        }
        with mock.patch.object(usage_ledger, "OUT", tmp):
            usage_ledger.write_csv("runs.csv", usage_ledger.RUN_FIELDS, "end_date", date(2026, 12, 10), [new_row])
            rows = usage_ledger.read(tmp / "runs.csv")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["reviews_with_findings"], "")
        self.assertEqual(rows[1]["reviews_with_findings"], "1")


    def test_a_failed_first_update_leaves_no_empty_report_folder(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, tmp)
        out = tmp / "reports" / "usage"
        with mock.patch.object(usage_ledger, "OUT", out), \
                mock.patch.object(usage_ledger, "write_update", side_effect=SystemExit("unreadable")):
            with self.assertRaises(SystemExit):
                usage_ledger.update()
        self.assertFalse((tmp / "reports").exists())
        out.mkdir(parents=True)
        with mock.patch.object(usage_ledger, "OUT", out), \
                mock.patch.object(usage_ledger, "write_update", side_effect=SystemExit("unreadable")):
            with self.assertRaises(SystemExit):
                usage_ledger.update()
        self.assertTrue(out.is_dir())  # an existing folder stays

    def test_write_csv_syncs_the_folder_after_the_rename(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, tmp)
        synced = []
        real = os.fsync

        def fsync(fd):
            synced.append(stat.S_ISDIR(os.fstat(fd).st_mode) and (tmp / "runs.csv").exists())
            real(fd)
        with mock.patch.object(usage_ledger, "OUT", tmp), mock.patch.object(usage_ledger.os, "fsync", fsync):
            usage_ledger.write_csv("runs.csv", usage_ledger.RUN_FIELDS, "end_date", None, [])
        self.assertEqual(synced, [False, True])  # the file, then its folder once runs.csv is in place

if __name__ == "__main__":
    unittest.main()
