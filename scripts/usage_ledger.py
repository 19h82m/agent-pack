#!/usr/bin/env python3
"""Token usage of this project: an append-only daily ledger and period reports.

Claude Code deletes transcripts after 30 days (cleanupPeriodDays), so each run adds
the complete days since the ledger's last day to reports/usage/ and never reads
them again. Days are local days of this machine's time zone.

  python3 scripts/usage_ledger.py update            # add complete days up to yesterday
  python3 scripts/usage_ledger.py report A:2026-11-12:2026-11-30 B:2026-11-30:2026-12-07
                                                     # periods: name:first day:day after the last
  python3 scripts/usage_ledger.py detail 2026-12-11 [2026-12-12]
                                                     # live Claude Code transcripts, writes nothing: cost by
                                                     # command, trigger, context size, subagent run, Bash calls,
                                                     # work vs. rework & reviews, and /ap-parallel fleet runs

Counted: sessions started in the project's checkout or one of its Git worktrees
(cross-check runs included), and in a removed worktree next to the checkout
(<checkout>-*), unless a longer-named sibling directory, another repository,
claims it, and cross-check sessions whose id the run's status.json recorded. Claude
Code in dollars (daily.csv, segments.csv, subagents.csv); Codex and OpenCode in
tokens (clients.csv), since their plans have no list price here. Runner records cover external reviews and cross-check
rounds when native usage is unavailable. Interactive Antigravity sessions remain outside the ledger.
The first run takes the last 30 days.

Dollars are list-price equivalents: prices of config/usage.json (per 1M tokens: input,
output, cache read); cache write 5 min 1.25x, 1 h 2x input. A changed price applies to
the days added after it; past rows stay.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import fcntl
import functools
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
from collections import defaultdict
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from run_usage import PRICES, load_config, read_records, records_path
from sessions import claude_folders, in_project
from worktrees import parse_worktrees

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "usage"
CTX_LIMITS = (160_000, 200_000, 250_000, 400_000)
DAY_FIELDS = [
    "date",
    "main_usd",
    "main_read_usd",
    "main_write_usd",
    "main_out_usd",
    "sub_usd",
    "main_req",
    "ctx_sum",
    *[f"req_over_{n // 1000}k" for n in CTX_LIMITS],
    "tokens",
    "out_tokens",
    "pause_rewrite_usd",
    "opus_usd",
    "sonnet_usd",
    "haiku_usd",
]
CLIENT_FIELDS = ["date", "client", "model", "requests", "input", "cached", "write", "output"]
RUN_FIELDS = [
    "end_date",
    "run",
    "kind",
    "done",
    "first_pass",
    "fixup_tasks",
    "reviews",
    "reviews_with_findings",
    "findings",
    "human_stops",
]
REVIEW_USAGE_NAME = "agent-pack-review-usage.jsonl"
REVIEW_USAGE_REL = Path("reports/cross-check/review-usage.jsonl")
RUNNER_ONLY_CLIENTS = ("codex", "opencode", "antigravity")


def git_common_dir(root: Path = ROOT) -> Path | None:
    """Canonical Git common directory for ROOT (shared across main checkout and linked worktrees), or None."""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except OSError:
        return None
    text = res.stdout.strip()
    return Path(text).resolve() if res.returncode == 0 and text else None
KEEP_DAYS = 30  # Claude Code's default cleanupPeriodDays


def local_zone() -> tzinfo:
    """This machine's named time zone (TZ, else /etc/localtime), so days keep their length across DST changes."""
    name = os.environ.get("TZ", "").lstrip(":")
    if not name:
        with contextlib.suppress(OSError, IndexError):
            name = os.readlink("/etc/localtime").split("zoneinfo/", 1)[1]
    if not name:  # /etc/localtime copied, not linked (Debian keeps the name here)
        with contextlib.suppress(OSError):
            name = Path("/etc/timezone").read_text(encoding="utf-8").strip()
    if name:
        with contextlib.suppress(ZoneInfoNotFoundError, ValueError):
            return ZoneInfo(name)
    return datetime.now().astimezone().tzinfo or ZoneInfo("UTC")


TZ = local_zone()


def project_paths(root: Path = ROOT) -> list[Path]:
    """The main checkout first, then every other worktree Git knows of."""
    paths = [Path(str(w["worktree"])) for w in parse_worktrees(root) if w.get("worktree")]
    return paths or [root]


def counted(cwd: object, paths: list[Path]) -> bool:
    """A session started in the checkout or a worktree, or in a removed worktree named <checkout>-* next to it
    that no other repository claims: one named by the top folder (<checkout>-other/x) or by a longer prefix of it
    (<checkout>-other-cross-check/x). A folder without .git, such as <checkout>-cross-check holding runs, claims none."""
    if not isinstance(cwd, str):
        return False
    if any(in_project(cwd, p) for p in paths):
        return True
    main = paths[0]
    path = Path(cwd)
    if path.exists() or main.parent not in path.parents:
        return False
    top = path.relative_to(main.parent).parts[0]
    if not top.startswith(main.name + "-") or (main.parent / top / ".git").exists():
        return False  # another project's name, or a folder removed inside another repository
    with contextlib.suppress(OSError):
        if any(
            len(d.name) > len(main.name) and top.startswith(d.name + "-") and (d / ".git").exists() and d not in paths
            for d in main.parent.iterdir()
        ):
            return False
    return True


def first_cwd(path: Path) -> object:
    """The folder the session started in: the first record that names one."""
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                with contextlib.suppress(ValueError):
                    r = json.loads(line)
                    if isinstance(r, dict) and isinstance(r.get("cwd"), str):
                        return r["cwd"]
    except OSError:
        pass
    return None


def claude_transcripts(paths: list[Path] | None = None) -> Iterator[tuple[Path, bool]]:
    """(main transcript, is a cross-check run) of every counted Claude Code session."""
    paths = paths or project_paths()
    folders = sorted({f for p in paths for f in claude_folders(p)})
    for folder in folders:
        for f in sorted(folder.glob("*.jsonl")):
            cwd = first_cwd(f)
            if counted(cwd, paths):
                yield f, "cross-check" in str(cwd)


def subagent_metas(transcript: Path) -> list[Path]:
    return sorted((transcript.parent / transcript.stem / "subagents").glob("*.meta.json"))


@functools.cache
def prices() -> dict[str, dict[str, float]]:
    """prices of config/usage.json; an invalid file stops the ledger, since its dollars are never rewritten."""
    try:
        return load_config(ROOT)["prices"]
    except ValueError as error:
        raise SystemExit(f"usage_ledger: {error}") from None


def family(model: str) -> str:
    return next((k for k in PRICES if k in model), "opus")


def price(model: str) -> tuple[float, float, float]:
    found = prices()[family(model)]
    return found["input"], found["output"], found["cache_read"]


def parse(path: str) -> list[dict]:
    seen: dict[str, dict] = {}
    try:
        lines = open(path, encoding="utf-8")
    except OSError:
        return []
    for line in lines:
        try:
            x = record(json.loads(line))
        except (ValueError, AttributeError, TypeError, KeyError):
            continue
        if x and x["mid"] not in seen:
            seen[x["mid"]] = x
    lines.close()
    return sorted(seen.values(), key=lambda x: x["t"])


def record(r: object) -> dict | None:
    if not isinstance(r, dict):
        return None
    m = r.get("message") or {}
    u, mid, model = m.get("usage"), m.get("id"), m.get("model") or ""
    if r.get("type") != "assistant" or not r.get("timestamp") or not u or not mid:
        return None
    if model == "<synthetic>":
        return None
    cc = u.get("cache_creation") or {}
    w1 = cc.get("ephemeral_1h_input_tokens") or 0
    w5 = cc.get("ephemeral_5m_input_tokens") or 0
    if w1 + w5 == 0:
        w5 = u.get("cache_creation_input_tokens") or 0
    inp, rd, out = (
        u.get(k) or 0
        for k in ("input_tokens", "cache_read_input_tokens", "output_tokens")
    )
    i, o, cr = price(model)
    x: dict[str, Any] = dict(
        t=datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00")),
        model=model,
        ctx=inp + rd + w5 + w1,
        tok=inp + rd + w5 + w1 + out,
        out_tok=out,
        read=rd * cr / 1e6,
        write=(w5 * i * 1.25 + w1 * i * 2) / 1e6,
        out=out * o / 1e6,
        inp=inp * i / 1e6,
    )
    x["usd"] = x["read"] + x["write"] + x["out"] + x["inp"]
    x["day"] = x["t"].astimezone(TZ).date()
    x["mid"] = mid
    return x


def segments(rs: list[dict]) -> list[list[dict]]:
    """Split a transcript where the context drops by half (/clear, compaction)."""
    out: list[list[dict]] = []
    cur: list[dict] = []
    for x in rs:
        if cur and x["ctx"] < 0.5 * cur[-1]["ctx"]:
            out.append(cur)
            cur = []
        cur.append(x)
    if cur:
        out.append(cur)
    return out


def last_day() -> date | None:
    """The newest day of daily.csv, the one file that marks days as done: update writes it last, with a row for
    every day of its window, so a day with only Codex or OpenCode use is marked too."""
    f = OUT / "daily.csv"
    if not f.exists():
        return None
    with open(f, encoding="utf-8") as fh:
        return max((date.fromisoformat(r["date"]) for r in csv.DictReader(fh)), default=None)


def write_csv(name: str, fields: list[str], key: str, last: date | None, rows: list[dict]) -> None:
    """Rewrite name whole: its rows up to the last marked day, then rows. Rows after that day come from an interrupted
    update, which this run writes again; marked rows are never changed. A temporary file and os.replace() keep a reader
    or an interruption from seeing a half-written file."""
    f = OUT / name
    old: list[dict] = []
    if f.exists():
        with open(f, encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            existing = list(reader.fieldnames or fields)
            fields = existing + [col for col in fields if col not in existing]
            old = list(reader)
    kept = [r for r in old if last and date.fromisoformat(r[key]) <= last]
    if len(kept) < len(old):
        print(f"usage_ledger: {name}: dropped {len(old) - len(kept)} rows of an interrupted update", file=sys.stderr)
    tmp = f.with_name(f".{name}.tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, restval="", lineterminator="\n")
        w.writeheader()
        w.writerows([*kept, *rows])
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, f)
    folder = os.open(f.parent, os.O_RDONLY)  # the rename itself reaches the disk before the next file (daily.csv last)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def day_of(stamp: object) -> date | None:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).astimezone(TZ).date()
    except ValueError:
        return None


def cross_check_runner_rows(paths: list[Path]) -> list[dict]:
    """One usage row per external cross-check attempt, including sessions no longer present in run status."""
    found = {}
    seen_paths = set()
    for root in paths:
        if not root.is_dir():
            continue
        try:
            path = records_path(root).resolve()
            if path in seen_paths:
                continue
            seen_paths.add(path)
            for row in read_records(root):
                # Older telemetry lacks session provenance; importing it could double-count native history.
                if row.get('role') == 'cross-check' and 'session' in row and row.get('client') in RUNNER_ONLY_CLIENTS:
                    found[row['run']] = row
        except OSError:
            continue
    return list(found.values())


def runner_sessions(rows: list[dict], client: str) -> set[str]:
    return {row['session'] for row in rows if row.get('client') == client and isinstance(row.get('session'), str)}


def instant_of(stamp: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(stamp).replace('Z', '+00:00')).astimezone(TZ)
    except (ValueError, OverflowError):
        return None


def native_window(since: datetime, keep: Callable[[date], bool], rows: list[dict], client: str) -> datetime:
    starts = [start for row in rows if row.get('client') == client and (day := day_of(row.get('at'))) is not None and keep(day)
              and (start := instant_of(row.get('started_at'))) is not None]
    return min([since, *starts])


def cross_check_runner_usage(keep: Callable[[date], bool], rows: list[dict], native_seen: set[tuple[str, str, datetime]]) -> dict[tuple, list[int]]:
    """Runner totals fill missing native attempt usage; one-shot reviews have their own ledger source."""
    out: dict[tuple, list[int]] = defaultdict(lambda: [0] * 5)
    timestamps: dict[tuple[Any, Any], list[datetime]] = defaultdict(list)
    for seen_client, seen_session, stamp in native_seen:
        timestamps[(seen_client, seen_session)].append(stamp)
    for row in rows:
        day = day_of(row.get('at'))
        client, session = row.get('client'), row.get('session')
        if day is None or not keep(day):
            continue
        start, end = instant_of(row.get('started_at')), instant_of(row.get('at'))
        actual = timestamps.get((client, session), [])
        # Timestamps of completion are recorded to seconds; include that entire second.
        if start is not None and end is not None:
            if any(start <= stamp < end + timedelta(seconds=1) for stamp in actual):
                continue
        elif any(stamp.date() == day for stamp in actual):
            continue
        counts = [row.get(key) for key in ('fresh', 'cached', 'write', 'output')]
        if any(value is not None and (type(value) is not int or value < 0) for value in counts) or not any(counts):
            continue
        total = out[(day, client, str(row.get('model') or '?'))]
        requests = row.get('requests')
        total[0] += requests if type(requests) is int and requests > 0 else 1
        for index, value in enumerate(counts, 1):
            total[index] += value or 0
    return out


def rollout_thread(f: Path) -> object:
    """The thread id of a Codex rollout's session_meta record, skipping blank or malformed lines before it, as the
    counting loop does; None when it has none. OSError propagates."""
    with open(f, encoding="utf-8", errors="replace") as fh:   # a bad byte becomes U+FFFD: that line fails JSON and is skipped
        for line in fh:
            try:
                r = json.loads(line)
                if r.get("type") == "session_meta":
                    return (r.get("payload") or {}).get("id")
            except (ValueError, AttributeError):
                continue
    return None


def codex_usage(keep: Callable[[date], bool], since: datetime, paths: list[Path], runner_rows: list[dict] | None = None,
                native_seen: set[tuple[str, str, datetime]] | None = None) -> dict[tuple, list[int]]:
    """{(day, model): [requests, input, cached, write, output]} from Codex rollouts. A token_count event carries the
    last request's usage; one whose running total did not change repeats it and is skipped. Codex input includes the
    cached and cache-write parts, which have their own columns; output includes reasoning. Counted: threads started in
    the project and cross-check threads it recorded, with their subagent threads. Left out: the kept session of a one-shot
    review, which review_usage counts."""
    home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    out: dict[tuple, list[int]] = defaultdict(lambda: [0] * 5)
    runner_rows = cross_check_runner_rows(paths) if runner_rows is None else runner_rows
    ids = cross_check_sessions(paths, "codex") | runner_sessions(runner_rows, 'codex')
    since = native_window(since, keep, runner_rows, 'codex')
    reviews = {r["session"] for r in review_rows(paths) if r.get('client') == 'codex' and isinstance(r.get("session"), str)}
    files = [f for d in ("sessions", "archived_sessions") for f in (home / d).rglob("rollout-*.jsonl")]
    # A thread whose rollout is in both sessions/ and archived_sessions/ counts once, from the longer copy.
    best: dict[object, Path] = {}
    for f in sorted(files):
        with contextlib.suppress(OSError):
            sid = rollout_thread(f) or f
            if sid not in best or f.stat().st_size > best[sid].stat().st_size:
                best[sid] = f
    for f in sorted(best.values()):
        with contextlib.suppress(OSError):
            if f.stat().st_mtime < since.timestamp():
                continue
        model, total, matched, session = "?", None, False, None
        try:
            fh = open(f, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                try:
                    r = json.loads(line)
                    t, pl = r.get("type"), r.get("payload") or {}
                except (ValueError, AttributeError):
                    continue
                if t == "session_meta":
                    session = pl.get("id")
                    threads = {session, pl.get("parent_thread_id")}
                    matched = not threads & reviews and (bool(threads & ids) or counted(pl.get("cwd"), paths))
                if not matched:
                    if t != "session_meta":
                        break
                    continue
                if t == "turn_context":
                    model = str(pl.get("model") or model)
                if t != "event_msg" or pl.get("type") != "token_count" or not isinstance(pl.get("info"), dict):
                    continue
                info = pl["info"]
                last, now = info.get("last_token_usage"), info.get("total_token_usage")
                if not isinstance(last, dict) or now == total:
                    continue
                total = now
                stamp = instant_of(r.get("timestamp"))
                if stamp is None:
                    continue
                day = stamp.date()
                n = {k: int(last.get(k) or 0) for k in ("input_tokens", "cached_input_tokens",
                                                       "cache_write_input_tokens", "output_tokens")}
                if native_seen is not None and isinstance(session, str) and any(n.values()):
                    native_seen.add(('codex', session, stamp))
                if not keep(day):
                    continue
                row = out[(day, model)]
                row[0] += 1
                row[1] += max(n["input_tokens"] - n["cached_input_tokens"] - n["cache_write_input_tokens"], 0)
                row[2] += n["cached_input_tokens"]
                row[3] += n["cache_write_input_tokens"]
                row[4] += n["output_tokens"]
    return out


def cross_check_sessions(paths: list[Path], client: str) -> set[str]:
    """Session ids a cross-check run of this project recorded for client (status.json "sessions"): OpenCode reviewers
    start in a temporary folder, so their own folder does not say which project they served."""
    found: set[str] = set()
    for p in paths:
        try:
            folder = json.loads((p / "config/cross-check.json").read_text(encoding="utf-8")).get("reports_dir")
        except (OSError, ValueError, AttributeError):
            folder = None
        for status in (p / str(folder or "reports/cross-check")).glob("*/status.json"):
            with contextlib.suppress(OSError, ValueError, AttributeError):
                sid = (json.loads(status.read_text(encoding="utf-8")).get("sessions") or {}).get(client)
                if isinstance(sid, str):
                    found.add(sid)
    return found


def opencode_usage(keep: Callable[[date], bool], since: datetime, paths: list[Path], runner_rows: list[dict] | None = None,
                   native_seen: set[tuple[str, str, datetime]] | None = None) -> dict[tuple, list[int]]:
    """{(day, model): [requests, input, cached, write, output]} from OpenCode 2's database (assistant messages; output
    includes reasoning): sessions started in the project and cross-check sessions it recorded, with their child
    sessions. OpenCode 1.x databases are not read."""
    db = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "opencode/opencode.db"
    out: dict[tuple, list[int]] = defaultdict(lambda: [0] * 5)
    runner_rows = cross_check_runner_rows(paths) if runner_rows is None else runner_rows
    since = native_window(since, keep, runner_rows, 'opencode')
    if not db.is_file():
        return out
    try:
        with contextlib.closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
            if not con.execute("select 1 from sqlite_master where type = 'table' and name = 'session_v2'").fetchone():
                print(f"usage_ledger: OpenCode not counted: {db} is not an OpenCode 2 database", file=sys.stderr)
                return out
            rows = con.execute(
                "select s.id, s.parent_id, s.directory, m.data, m.time_created from session_v2 s join session_message m"
                " on m.session_id = s.id where m.type = 'assistant' and m.time_created >= ?",
                (int(since.timestamp() * 1000),),
            ).fetchall()
    except sqlite3.Error as error:
        # Skipping would lose these days for good once daily.csv marks them: stop before anything is written.
        raise SystemExit(f"usage_ledger: cannot read {db}: {error}; nothing written, run update again") from error
    ids = cross_check_sessions(paths, "opencode") | runner_sessions(runner_rows, 'opencode')
    reviews = {r['session'] for r in review_rows(paths) if r.get('client') == 'opencode' and isinstance(r.get('session'), str)}
    for sid, parent, directory, data, created in rows:
        if sid in reviews or parent in reviews or not (sid in ids or parent in ids or counted(directory, paths)):
            continue
        try:
            m = json.loads(data)
            tok = m.get("tokens") or {}
            cache = tok.get("cache") or {}
            model = (m.get("model") or {}).get("id") or m.get("modelID") or "?"
            stamp = datetime.fromtimestamp(created / 1000, TZ)
            day = stamp.date()
            n = [int(v or 0) for v in (tok.get("input"), cache.get("read"), cache.get("write"),
                                       tok.get("output"), tok.get("reasoning"))]
        except (ValueError, TypeError, AttributeError, OverflowError):
            continue
        if not any(n):
            continue
        if native_seen is not None and isinstance(sid, str):
            native_seen.add(('opencode', sid, stamp))
        if not keep(day):
            continue
        row = out[(day, str(model))]
        row[0] += 1
        for i, v in enumerate((n[0], n[1], n[2], n[3] + n[4]), 1):
            row[i] += v
    return out


README = """# Usage ledger

Written by the agent pack's `scripts/usage_ledger.py` (shared command `/ap-usage`). Claude Code deletes its
transcripts after 30 days (`cleanupPeriodDays`), so the numbers live here, one row per complete day, and each analysis
only adds the days since the last one.

| File | One row per |
|------|-------------|
| `daily.csv` | day (this machine's time zone): Claude Code list-price dollars of the main sessions (read / write / output) and of subagents, main requests, context sums and requests over 160k / 200k / 250k / 400k, tokens, rewrite after a pause over 1 h, dollars per model |
| `segments.csv` | Claude Code main session part between two context drops (`/clear`, compaction): start and peak context, requests; dated by its last request |
| `subagents.csv` | day and Claude Code agent kind (`type/model`): dollars, runs started that day |
| `clients.csv` | day, client (`codex`, `opencode`, `antigravity` external runs) and model: requests, input (without cache), cached, cache write and output tokens (reasoning included); a day without their use has one `none` row |
| `runs.csv` | finished `/ap-parallel` run quality summary: done tasks, first-pass without fixup, fixups, reviews, reviews with findings, findings, human stops |
| `YYYY-MM-DD-usage-report.md` | one analysis: periods, trends, findings, what to measure next |

```bash
python3 scripts/usage_ledger.py update        # adds the complete days after the ledger's last day (never today)
python3 scripts/usage_ledger.py report "this week:2026-12-14:2026-12-21" "last week:2026-12-07:2026-12-14"
python3 scripts/usage_ledger.py detail 2026-12-11 [2026-12-12]   # FROM..TO, TO exclusive; live Claude Code transcripts, writes nothing
```

Run `update` at least every three weeks, or the oldest days are gone. Never edit or rewrite past rows; a change in the
method starts new columns or a new file and says so in the next report.

Counted: sessions started in this checkout or one of its Git worktrees (cross-check runs included), in a removed
worktree next to the checkout, and cross-check sessions whose id the run's `status.json` recorded. `daily.csv` marks
the days as done: `update` reads every source first, then rewrites each file whole and atomically, `daily.csv` last,
with a zero row on a day without use; `report` reads rows up to its last day and divides by the calendar days the
ledger covers. Dollars are list-price equivalents (`prices` of `config/usage.json`, per 1M tokens; cache write 5 min
1.25x, 1 h 2x input; a changed price applies to the days added after it); a subscription does not bill in dollars,
they show proportions. Codex, OpenCode and external Antigravity runs are counted in tokens only (one-shot
external reviews from `cross_check.py review` are recorded in `<git-common-dir>/agent-pack-review-usage.jsonl`,
covering Codex `--ephemeral`, OpenCode and Antigravity reviews without double-counting Claude transcripts).
External cross-check attempts with session provenance in the run-usage records supply tokens when native usage within the attempt’s time window
is unavailable; native usage takes precedence when present. Interactive Antigravity sessions and older runner
records without session provenance are not added as runner usage.
"""


def review_rows(paths: list[Path], root: Path = ROOT) -> Iterator[dict]:
    """The records of one-shot external reviews: <git-common-dir>/agent-pack-review-usage.jsonl, plus the legacy
    reports/cross-check/review-usage.jsonl if present."""
    candidates: list[Path] = []
    common = git_common_dir(root)
    if common:
        candidates.append(common / REVIEW_USAGE_NAME)
    candidates.append(root / REVIEW_USAGE_REL)
    for p in paths:
        cand = p / REVIEW_USAGE_REL
        if cand not in candidates:
            candidates.append(cand)
    seen_files: set[Path] = set()
    for path in candidates:
        try:
            real = path.resolve()
        except OSError:
            continue
        if real in seen_files or not path.is_file():
            continue
        seen_files.add(real)
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict):
                yield r


def review_usage(keep: Callable[[date], bool], paths: list[Path], root: Path = ROOT) -> dict[tuple[date, str, str], list[int]]:
    """Runner-level token usage of one-shot external reviews (review_rows)."""
    counts: dict[tuple[date, str, str], list[int]] = defaultdict(lambda: [0] * 5)
    for r in review_rows(paths, root):
        client = r.get("client")
        if client not in RUNNER_ONLY_CLIENTS:
            continue
        d = day_of(r.get("at"))
        if not d or not keep(d):
            continue
        model = str(r.get("model") or "?")
        vals = [int(r.get(k) or 0) for k in ("input", "cached", "write", "output")]
        if not any(vals):
            continue
        reqs = r.get("requests")
        req_n = reqs if isinstance(reqs, int) and reqs > 0 else 1
        row = counts[(d, str(client), model)]
        row[0] += req_n
        for i, v in enumerate(vals, 1):
            row[i] += v
    return counts


def update() -> None:
    new = [d for d in (OUT.parent, OUT) if not d.exists()]
    OUT.mkdir(parents=True, exist_ok=True)
    lock = os.open(OUT, os.O_RDONLY)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit(f"usage_ledger: another update is running on {OUT}") from None
        try:
            write_update()
        except BaseException:
            # A failed first update leaves no empty reports/usage/ behind; only folders this run made, still empty.
            for d in reversed(new):
                with contextlib.suppress(OSError):
                    d.rmdir()
            raise
    finally:
        os.close(lock)


def write_update() -> None:
    """Read every source first, then write; daily.csv, which marks the days as done, goes last."""
    last = last_day()
    end = datetime.now(TZ).date()  # today is incomplete: never written
    if last is None:
        first = end - timedelta(days=KEEP_DAYS)
    else:
        first = last + timedelta(days=1)
        if (end - first).days >= KEEP_DAYS - 1:
            print(
                f"usage_ledger: last update {last}; Claude Code may have deleted transcripts of {first} and later "
                "days, so the first of the days added can be incomplete",
                file=sys.stderr,
            )
    since = datetime.combine(first, datetime.min.time(), TZ)
    paths = project_paths()
    keep = lambda d: first <= d < end
    days: dict[date, dict] = defaultdict(lambda: defaultdict(float))
    seg_rows: list[Any] = []
    sub_rows: defaultdict[tuple[Any, str], list[Any]] = defaultdict(lambda: [0.0, 0])
    transcripts = list(claude_transcripts(paths))
    seen_mids: set[str] = set()
    for f, _ in transcripts:
        all_rs = parse(str(f))
        fresh_rs: list[dict] = []
        for prev, x in zip([None, *all_rs], all_rs, strict=False):
            if x["mid"] in seen_mids:
                continue
            seen_mids.add(x["mid"])
            fresh_rs.append(x)
            if not keep(x["day"]):
                continue
            d = days[x["day"]]
            d["main_usd"] += x["usd"]
            d["main_read_usd"] += x["read"]
            d["main_write_usd"] += x["write"]
            d["main_out_usd"] += x["out"] + x["inp"]
            d["main_req"] += 1
            d["ctx_sum"] += x["ctx"]
            for n in CTX_LIMITS:
                d[f"req_over_{n // 1000}k"] += x["ctx"] > n
            d["tokens"] += x["tok"]
            d["out_tokens"] += x["out_tok"]
            d[f"{family(x['model'])}_usd"] += x["usd"]
            if prev and (x["t"] - prev["t"]).total_seconds() > 3600:
                d["pause_rewrite_usd"] += x["write"]
        # A segment counts on the day of its last request; one still running today
        # falls outside the window and is taken by the next run. Only a session
        # resumed on a later day without a context drop is counted twice.
        for s in segments(fresh_rs):
            if len(s) >= 5 and keep(s[-1]["day"]):
                seg_rows.append(
                    dict(
                        end_date=s[-1]["day"],
                        start_ctx=s[0]["ctx"],
                        peak_ctx=max(x["ctx"] for x in s),
                        requests=len(s),
                    )
                )
    metas = (m for f, _ in transcripts for m in subagent_metas(f))
    for meta in map(str, metas):
        try:
            with open(meta, encoding="utf-8") as fh:
                kind = json.load(fh).get("agentType", "?")
        except (OSError, ValueError, AttributeError):
            continue
        every = [x for x in parse(meta[:-10] + ".jsonl") if x["mid"] not in seen_mids]
        seen_mids.update(x["mid"] for x in every)
        rs = [x for x in every if keep(x["day"])]
        if not rs:
            continue
        kind = f"{kind}/{rs[0]['model'].replace('claude-', '').split('-')[0]}"
        for x in rs:
            d = days[x["day"]]
            d["sub_usd"] += x["usd"]
            d["tokens"] += x["tok"]
            d["out_tokens"] += x["out_tok"]
            d[f"{family(x['model'])}_usd"] += x["usd"]
            sub_rows[(x["day"], kind)][0] += x["usd"]
        if keep(every[0]["day"]):  # a run counts once, on its first day
            sub_rows[(every[0]["day"], kind)][1] += 1
    client_acc: dict[tuple[date, str, str], list[int]] = defaultdict(lambda: [0] * 5)
    runner_rows = cross_check_runner_rows(paths)
    native_seen: set[tuple[str, str, datetime]] = set()
    for client, reader in (("codex", codex_usage), ("opencode", opencode_usage)):
        for (usage_day, model), v in reader(keep, since, paths, runner_rows, native_seen).items():
            row = client_acc[(usage_day, client, model)]
            for i, val in enumerate(v):
                row[i] += val
    for (usage_day, client, model), v in review_usage(keep, paths).items():
        row = client_acc[(usage_day, client, model)]
        for i, val in enumerate(v):
            row[i] += val
    for key, values in cross_check_runner_usage(keep, runner_rows, native_seen).items():
        row = client_acc[key]
        for index, value in enumerate(values):
            row[index] += value
    client_rows = [
        dict(date=d, client=client, model=model, **dict(zip(CLIENT_FIELDS[3:], v, strict=True)))
        for (d, client, model), v in client_acc.items()
    ]
    run_rows = fleet_run_rows(keep, paths)
    window = [first + timedelta(days=i) for i in range((end - first).days)]
    day_rows = [{"date": k, **{f: round(days[k][f], 4) for f in DAY_FIELDS[1:]}} for k in window]
    # One row per day without Codex or OpenCode use, so report knows from which day clients.csv covers.
    used = {r["date"] for r in client_rows}
    client_rows += [dict(date=d, client="none", model="-", **dict.fromkeys(CLIENT_FIELDS[3:], 0))
                    for d in window if d not in used]
    if not (OUT / "README.md").exists():
        (OUT / "README.md").write_text(README, encoding="utf-8")
    write_csv("segments.csv", ["end_date", "start_ctx", "peak_ctx", "requests"], "end_date", last,
              sorted(seg_rows, key=lambda r: r["end_date"]))
    write_csv("subagents.csv", ["date", "kind", "usd", "runs"], "date", last,
              [dict(date=d, kind=k, usd=round(v[0], 4), runs=v[1]) for (d, k), v in sorted(sub_rows.items())])
    write_csv("clients.csv", CLIENT_FIELDS, "date", last,
              sorted(client_rows, key=lambda r: (r["date"], r["client"], r["model"])))
    if run_rows or (OUT / "runs.csv").exists():
        write_csv("runs.csv", RUN_FIELDS, "end_date", last,
                  sorted(run_rows, key=lambda r: (r["end_date"], r["run"])))
    write_csv("daily.csv", DAY_FIELDS, "date", last, day_rows)  # last: it marks the days as done
    span = (
        f"{day_rows[0]['date']}..{day_rows[-1]['date']}" if day_rows else "nothing new"
    )
    print(
        f"ledger: {len(day_rows)} days added ({span}), {len(seg_rows)} segments, {len(sub_rows)} subagent rows, "
        f"{len(client_rows) - len(window) + len(used)} client/review rows"
        + (f", {len(run_rows)} parallel runs" if run_rows else "")
    )


def read(f: Path) -> list[dict]:
    with open(f, encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def marked(name: str, key: str, last: str) -> list[dict]:
    """Rows of name up to the last day daily.csv marks: later ones belong to an update not finished yet."""
    f = OUT / name
    return [r for r in read(f) if r[key] <= last] if f.exists() else []


def share(a: float, b: float) -> float:
    return a / b if b else 0.0


def covered_days(a: str, b: str, first: str, last: str) -> int:
    """Calendar days of the period FIRST..AFTER_LAST that the ledger covers (first..last, inclusive): days without
    use count, so every per-day number divides by the same days."""
    lo = max(date.fromisoformat(a), date.fromisoformat(first))
    hi = min(date.fromisoformat(b), date.fromisoformat(last) + timedelta(days=1))
    return max((hi - lo).days, 1)


def report(periods: list[str]) -> None:
    daily = read(OUT / "daily.csv")
    if not daily:
        print("no days in the ledger: run update first")
        return
    last = max(r["date"] for r in daily)
    segs = marked("segments.csv", "end_date", last)
    subs = marked("subagents.csv", "date", last)
    run_hist_raw = marked("runs.csv", "end_date", last)
    # Keep only the latest snapshot per run ID (re-finishing a run appends a newer row).
    latest_runs: dict[str, dict] = {}
    for r in run_hist_raw:
        rid = r.get("run") or ""
        if rid not in latest_runs or r["end_date"] >= latest_runs[rid]["end_date"]:
            latest_runs[rid] = r
    run_hist = list(latest_runs.values())
    for spec in periods:
        name, a, b = spec.rsplit(":", 2)
        inr = lambda s, a=a, b=b: a <= s < b
        ds = [r for r in daily if inr(r["date"])]
        if not ds:
            print(f"\n== {name}: no days in the ledger")
            continue
        n = covered_days(a, b, min(r["date"] for r in daily), max(r["date"] for r in daily))
        S = lambda k, ds=ds: sum(float(r[k]) for r in ds)
        main, sub, req = S("main_usd"), S("sub_usd"), S("main_req")
        total = main + sub
        print(f"\n== {name} ({n} days, {ds[0]['date']}..{ds[-1]['date']})")
        print(
            f"  tokens/day {S('tokens') / n / 1e6:.0f}M, output/day {S('out_tokens') / n / 1e6:.2f}M"
        )
        print(
            f"  $/day {total / n:.0f}: main {main / n:.0f}, subagents {sub / n:.0f} ({share(sub, total):.0%})"
        )
        print(
            f"  main: {req / n:.0f} req/day, {share(main, req) * 100:.1f}c/req, avg ctx {share(S('ctx_sum'), req) / 1e3:.0f}k; "
            + ", ".join(
                f">{x // 1000}k {share(S(f'req_over_{x // 1000}k'), req):.0%}"
                for x in CTX_LIMITS
            )
        )
        print(
            f"  main $: read {share(S('main_read_usd'), main):.0%}, write {share(S('main_write_usd'), main):.0%}, "
            f"output {share(S('main_out_usd'), main):.0%}; rewrite after >1 h pause {S('pause_rewrite_usd') / n:.1f}/day"
        )
        print(
            f"  models: opus {share(S('opus_usd'), total):.0%}, sonnet {share(S('sonnet_usd'), total):.0%}, "
            f"haiku {share(S('haiku_usd'), total):.0%}"
        )
        ss = sorted(int(r["peak_ctx"]) for r in segs if inr(r["end_date"]))
        if ss:
            starts = sorted(int(r["start_ctx"]) for r in segs if inr(r["end_date"]))
            print(
                f"  sessions {len(ss)} ({len(ss) / n:.1f}/day): peak median {ss[len(ss) // 2] / 1e3:.0f}k, "
                f"p75 {ss[int(len(ss) * 0.75)] / 1e3:.0f}k, max {ss[-1] / 1e3:.0f}k; start median {starts[len(starts) // 2] / 1e3:.0f}k"
            )
        kinds: dict[str, list[float]] = defaultdict(lambda: [0.0, 0])
        for r in subs:
            if inr(r["date"]):
                kinds[r["kind"]][0] += float(r["usd"])
                kinds[r["kind"]][1] += int(r["runs"])
        top = sorted(kinds.items(), key=lambda kv: -kv[1][0])[:8]
        print(
            "  subagents: "
            + "; ".join(
                f"{k} ${v[0] / n:.0f}/day ({int(v[1])} runs, ${v[0] / max(v[1], 1):.2f}/run)"
                for k, v in top
            )
        )
        rr = [r for r in run_hist if inr(r["end_date"])]
        if rr:
            done_n = sum(int(r["done"]) for r in rr)
            fp_n = sum(int(r["first_pass"]) for r in rr)
            fx_n = sum(int(r["fixup_tasks"]) for r in rr)
            rv_n = sum(int(r["reviews"]) for r in rr)
            rv_f = sum(int(r.get("reviews_with_findings") or r["reviews"]) for r in rr)
            fn_n = sum(int(r["findings"]) for r in rr)
            st_n = sum(int(r["human_stops"]) for r in rr)
            fp_s = f"{fp_n}/{done_n} ({share(fp_n, done_n):.0%})" if done_n else "0/0"
            avg_f = f", avg {fn_n / rv_f:.1f} findings/review" if rv_f else ""
            print(
                f"  parallel runs {len(rr)}: done {done_n}, first-pass {fp_s}, "
                f"fixups {fx_n}, reviews {rv_n}{avg_f}, human stops {st_n}"
            )
    report_clients(periods, last)


def report_clients(periods: list[str], last: str) -> None:
    """Codex and OpenCode tokens per day of each period, from clients.csv, over the days it covers: from its first row
    (a ledger begun before the pack counted these clients has no earlier rows; a day without use has a `none` row) to
    the ledger's last day."""
    rows = marked("clients.csv", "date", last)
    if not rows:
        return
    start = min(r["date"] for r in rows)
    rows = [r for r in rows if r["client"] != "none"]
    print(f"\n== Codex and OpenCode (tokens; clients.csv starts {start}, per day from then on)")
    for spec in periods:
        name, a, b = spec.rsplit(":", 2)
        if b <= start or a > last:
            print(f"  {name}: not covered")
            continue
        n = covered_days(a, b, start, last)
        by: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0] * 5)
        for r in rows:
            if a <= r["date"] < b:
                for i, k in enumerate(CLIENT_FIELDS[3:]):
                    by[(r["client"], r["model"])][i] += int(r[k])
        print(f"  {name}: " + ("; ".join(
            f"{c} {m} {v[0] / n:.0f} req/day, {sum(v[1:]) / n / 1e6:.1f}M tok/day (cached {v[2] / max(sum(v[1:4]), 1):.0%})"
            for (c, m), v in sorted(by.items(), key=lambda kv: -sum(kv[1][1:]))
        ) or "none"))


CMD = re.compile(r"<command-name>/?([\w:.-]+)</command-name>")
BUCKETS = (
    (100_000, "<100k"),
    (160_000, "100-160k"),
    (200_000, "160-200k"),
    (250_000, "200-250k"),
    (None, ">=250k"),
)


def when(s: str) -> datetime:
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=TZ)


STREAKS = ((1, "1"), (4, "2-4"), (9, "5-9"), (19, "10-19"), (None, "20+"))


def bash_kind(cmd: str) -> str:
    """What a Bash call runs, coarse enough to group: `git status`, `gh pr checks`, `python3 x.py sub`."""
    text = (cmd or "").strip()
    line = text.splitlines()[0] if text else ""
    toks: list[str] = []
    for part in re.split(r"\s*(?:&&|;|\|\|)\s*", line):
        try:
            toks = shlex.split(part)
        except ValueError:
            toks = part.split()
        while toks and (
            re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0]) or toks[0] in ("env", "sudo")
        ):
            toks.pop(0)
        if toks[:1] == ["timeout"]:
            toks = toks[2:]
        if toks and toks[0] not in ("cd", "set", "export"):
            break
    if not toks:
        return "?"
    prog = toks[0].rsplit("/", 1)[-1]
    rest = toks[1:]
    if prog == "git" and rest[:1] == ["-C"]:
        rest = rest[2:]
    words = [w for w in rest if not w.startswith("-")]
    if prog.startswith("python") or prog == "uv":
        if "-" in rest:
            return f"{prog} - (inline script)"
        if "-m" in rest and rest.index("-m") + 1 < len(rest):
            return f"{prog} -m {rest[rest.index('-m') + 1]}"
        for i, w in enumerate(toks[1:], 1):
            if w.endswith(".py"):
                nxt = [
                    x for x in toks[i + 1 : i + 2] if re.fullmatch(r"[a-z][a-z_-]*", x)
                ]
                return " ".join([prog, w.rsplit("/", 1)[-1], *nxt])
        return prog
    if prog == "sed":
        return "sed -i" if any(w.startswith("-i") for w in rest) else "sed"
    if prog == "gh":
        return " ".join(["gh", *words[:2]])
    if prog in ("git", "docker", "bun", "npm", "tmux", "systemctl"):
        return " ".join([prog, *words[:1]])
    return prog


def close_streak(streaks: dict, run: list) -> None:
    """Count a finished run of Bash-triggered requests in a row in its length bucket and reset it."""
    if run[0]:
        k = next(n for lim, n in STREAKS if lim is None or run[0] <= lim)
        streaks[k][0] += 1
        streaks[k][1] += run[0]
        streaks[k][2] += run[1]
        run[0], run[1] = 0, 0.0


def text_of(c: object) -> str:
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(
            b.get("text", "")
            for b in c
            if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


FIXUP_RE = re.compile(
    r"\b(fixup|fix[- ]review|review[- ]fix|review[- ]findings?|rework)\b",
    re.IGNORECASE,
)


def subagent_role(agent_type: str, description: str) -> str:
    """Bucket a subagent run into implement, fixup, review or other (heuristic on agentType and description)."""
    if agent_type in ("ap-reviewer", "ap-security-reviewer", "ap-verifier"):
        return "review"
    if FIXUP_RE.search(description or ""):
        return "fixup"
    if agent_type == "ap-task-implementer":
        return "implement"
    return "other"


PARALLEL_KINDS = ("parallel", "parallel-queue")
FIXUP_SUFFIX_RE = re.compile(r"^(.+?)[a-z]$")


def _matches_fleet_project(
    data: dict, target: str, paths: list[Path] | None, common_dir: Path | None = None
) -> bool:
    """Match a fleet run to this project by exact repo_common_dir or exact project_root match (never
    descendant path containment); fall back to project name only for legacy records lacking both."""
    rec_common = data.get("repo_common_dir")
    if isinstance(rec_common, str) and rec_common:
        if common_dir is not None:
            try:
                return Path(rec_common).resolve() == common_dir.resolve()
            except OSError:
                return False
        return False
    proot = data.get("project_root")
    if isinstance(proot, str) and proot:
        if paths:
            try:
                resolved = Path(proot).resolve()
            except OSError:
                return False
            return any(resolved == p.resolve() for p in paths)
        return False
    return data.get("project") == target


def _iter_fleet_records(folder: Path) -> Iterator[tuple[dict, str]]:
    """Yield (data, default_run_id) from both live runs/*.json and runs-archive.jsonl (saved before sweep)."""
    for p in sorted(folder.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            yield data, p.stem
    archive = folder.parent / "runs-archive.jsonl"
    if archive.is_file():
        try:
            lines = archive.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines:
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict):
                yield data, str(data.get("run") or "")


def _summarize_fleet_run(data: dict) -> dict[str, int]:
    """Compute task/fixup/review/stop counts for a single /ap-parallel fleet run JSON."""
    all_ids: set[str] = set()
    done_ids: set[str] = set()
    fixup_ids: set[str] = set()
    stops_ids: set[str] = set()
    explicit_for: dict[str, list[str]] = {}
    reviews = findings = reviews_with_findings = 0
    for task in data.get("tasks") or []:
        if not isinstance(task, dict) or not task.get("id"):
            continue
        tid = str(task["id"])
        all_ids.add(tid)
        st = task.get("status")
        if st == "done":
            done_ids.add(tid)
        elif st == "fixup":
            fixup_ids.add(tid)
        elif st in ("needs_decision", "blocked"):
            stops_ids.add(tid)
        if isinstance(task.get("for_tasks"), list):
            explicit_for[tid] = [str(x) for x in task["for_tasks"] if x]
    for ev in data.get("events") or []:
        if not isinstance(ev, dict):
            continue
        kind = ev.get("event")
        if kind == "task" and ev.get("task"):
            tid = str(ev["task"])
            all_ids.add(tid)
            st = ev.get("status")
            if st == "done":
                done_ids.add(tid)
            elif st == "fixup":
                fixup_ids.add(tid)
            elif st in ("needs_decision", "blocked"):
                stops_ids.add(tid)
            if isinstance(ev.get("for_tasks"), list):
                explicit_for[tid] = [str(x) for x in ev["for_tasks"] if x]
        elif kind == "review" and ev.get("status") == "done":
            reviews += 1
            f_count = ev.get("findings")
            if isinstance(f_count, int) and not isinstance(f_count, bool):
                findings += f_count
                reviews_with_findings += 1
    separate_fixups: set[str] = set()
    reworked: set[str] = set()
    for fid in fixup_ids:
        targets = explicit_for.get(fid)
        if targets:
            separate_fixups.add(fid)
            reworked.update(targets)
            continue
        m = FIXUP_SUFFIX_RE.match(fid)
        if m and m.group(1) in all_ids:
            separate_fixups.add(fid)
            reworked.add(m.group(1))
        else:
            reworked.add(fid)
    original_done = done_ids - separate_fixups
    return {
        "done": len(original_done),
        "first_pass": len(original_done - reworked),
        "fixup_tasks": len(fixup_ids),
        "reviews": reviews,
        "findings": findings,
        "reviews_with_findings": reviews_with_findings,
        "human_stops": len(stops_ids),
    }


def fleet_run_rows(
    keep: Callable[[date], bool],
    paths: list[Path],
    project: str | None = None,
    runs_dir: Path | None = None,
    common_dir: Path | None = None,
) -> list[dict]:
    """Finished /ap-parallel runs whose end_date falls in KEEP, for append-only persistence in runs.csv."""
    folder = runs_dir or (
        Path(os.environ.get("FLEET_HOME") or Path.home() / ".claude-fleet") / "runs"
    )
    if not folder.is_dir():
        return []
    target = project or ROOT.name
    cdir = common_dir if common_dir is not None else (git_common_dir(paths[0]) if paths else git_common_dir())
    by_run: dict[str, dict] = {}
    for data, stem in _iter_fleet_records(folder):
        if (
            data.get("kind") not in PARALLEL_KINDS
            or data.get("status") not in ("done", "stopped")
            or not _matches_fleet_project(data, target, paths, cdir)
        ):
            continue
        d = day_of(data.get("finished") or data.get("updated") or data.get("created"))
        if not d or not keep(d):
            continue
        rid = str(data.get("run") or stem)
        if not rid:
            continue
        s = _summarize_fleet_run(data)
        row = {
            "end_date": d,
            "run": rid,
            "kind": str(data["kind"]),
            "done": s["done"],
            "first_pass": s["first_pass"],
            "fixup_tasks": s["fixup_tasks"],
            "reviews": s["reviews"],
            "reviews_with_findings": s["reviews_with_findings"],
            "findings": s["findings"],
            "human_stops": s["human_stops"],
        }
        if rid not in by_run or d >= by_run[rid]["end_date"]:
            by_run[rid] = row
    return list(by_run.values())


def fleet_run_metrics(
    start: datetime,
    end: datetime,
    project: str | None = None,
    runs_dir: Path | None = None,
    paths: list[Path] | None = None,
    common_dir: Path | None = None,
) -> dict | None:
    """Aggregate /ap-parallel run outcomes from run_progress JSON files for PROJECT in [start, end), read-only."""
    folder = runs_dir or (
        Path(os.environ.get("FLEET_HOME") or Path.home() / ".claude-fleet") / "runs"
    )
    if not folder.is_dir():
        return None
    target = project or ROOT.name
    proj_paths = paths if paths is not None else (project_paths() if project is None else None)
    cdir = common_dir if common_dir is not None else (git_common_dir(proj_paths[0]) if proj_paths else None)
    totals = {
        "runs": 0,
        "done": 0,
        "first_pass": 0,
        "fixup_tasks": 0,
        "reviews": 0,
        "findings": 0,
        "reviews_with_findings": 0,
        "human_stops": 0,
    }
    seen_runs: set[str] = set()
    for data, stem in _iter_fleet_records(folder):
        if (
            data.get("kind") not in PARALLEL_KINDS
            or not _matches_fleet_project(data, target, proj_paths, cdir)
        ):
            continue
        rid = str(data.get("run") or stem)
        if rid and rid in seen_runs:
            continue
        created = data.get("created")
        if not isinstance(created, str):
            continue
        try:
            t = datetime.fromisoformat(created.replace("Z", "+00:00"))
        except ValueError:
            continue
        if t.tzinfo is None:
            t = t.replace(tzinfo=TZ)
        if not (start <= t < end):
            continue
        if rid:
            seen_runs.add(rid)
        totals["runs"] += 1
        s = _summarize_fleet_run(data)
        for k, v in s.items():
            totals[k] += v
    return totals if totals["runs"] else None


def detail(frm: str, to: str | None) -> None:
    """Cost of the live transcripts from FROM up to, not including, TO (the day after the last) by command, trigger, context, subagent run and Bash call."""
    start = when(frm)
    end = when(to) if to else datetime.now(TZ)
    by_cmd: dict = defaultdict(lambda: [0.0, 0])
    by_trig: dict = defaultdict(lambda: [0.0, 0])
    by_ctx: dict = defaultdict(lambda: [0.0, 0])
    by_sub: dict = defaultdict(lambda: [0.0, 0])
    by_role: dict = defaultdict(lambda: [0.0, 0])
    by_fam: dict = defaultdict(float)
    tools: dict = defaultdict(int)
    bash_cmd: dict = defaultdict(lambda: [0.0, 0])
    bash_kind_of: dict = defaultdict(lambda: [0.0, 0])
    streaks: dict = defaultdict(lambda: [0, 0, 0.0])
    repeat = [0.0, 0]
    sessions: list = []
    runs: list = []
    cross = [0.0, 0, 0]
    main = [0.0, 0]
    seen: set[str] = set()
    for f, is_cross in claude_transcripts():
        counted_ids: set = set()
        tool_of: dict = {}
        cmd_of: dict = {}
        active, trig, bash_now, bash_prev = "(none)", "?", "", ""
        run = [0, 0.0]
        usd = req = peak = 0
        cross_hit = False
        cmds: set = set()
        try:
            fh = open(f, encoding="utf-8")
        except OSError:
            continue
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if not isinstance(r, dict):
                continue
            try:
                m = r.get("message") or {}
                c = m.get("content")
                if r.get("type") == "user" and r.get("timestamp"):
                    res = (
                        [
                            b
                            for b in c
                            if isinstance(b, dict)
                            and b.get("type") == "tool_result"
                        ]
                        if isinstance(c, list)
                        else []
                    )
                    if res:
                        tid0 = res[0].get("tool_use_id")
                        trig = "tool:" + tool_of.get(tid0, "?")
                        bash_now = (
                            cmd_of.get(tid0, "") if trig == "tool:Bash" else ""
                        )
                        continue
                    if r.get("isMeta"):
                        continue
                    bash_now = ""
                    t = text_of(c)
                    mm = CMD.search(t)
                    if mm:
                        active = "/" + mm.group(1)
                        if start <= when(r["timestamp"]) < end:
                            cmds.add(active)
                        trig = "user command"
                    elif "<task-notification>" in t:
                        trig = "background notification"
                    elif t.strip():
                        trig = "user prompt"
                        active = "(none)"
                    continue
                if r.get("type") != "assistant":
                    continue
                x = record(r)
                for b in c if isinstance(c, list) else []:
                    if not (isinstance(b, dict) and b.get("type") == "tool_use"):
                        continue
                    name, tid = b.get("name", "?"), b.get("id")
                    tool_of[tid] = name
                    if name == "Bash":
                        cmd_of[tid] = str((b.get("input") or {}).get("command", ""))
                    if name == "Skill":
                        active = "skill:" + str((b.get("input") or {}).get("skill"))
                        if (
                            r.get("timestamp")
                            and start <= when(r["timestamp"]) < end
                        ):
                            cmds.add(active)
                    ts = r.get("timestamp")
                    if (
                        not is_cross
                        and ts
                        and tid not in counted_ids
                        and start <= when(ts) < end
                    ):
                        counted_ids.add(tid)
                        tools[name] += 1
                if not x or x["mid"] in seen:
                    continue
                seen.add(x["mid"])
                if not start <= x["t"] < end:
                    continue
                u = x["usd"]
                if is_cross:
                    cross[0] += u
                    cross[1] += 1
                    cross_hit = True
                    continue
                usd += u
                req += 1
                peak = max(peak, x["ctx"])
                if trig == "tool:Bash":
                    bash_cmd[active][0] += u
                    bash_cmd[active][1] += 1
                    k = bash_kind(bash_now)
                    bash_kind_of[k][0] += u
                    bash_kind_of[k][1] += 1
                    if bash_now and bash_now == bash_prev:
                        repeat[0] += u
                        repeat[1] += 1
                    bash_prev = bash_now
                    run[0] += 1
                    run[1] += u
                else:
                    close_streak(streaks, run)
                    bash_prev = ""
                for d, k in (
                    (by_cmd, active),
                    (by_trig, trig),
                    (
                        by_ctx,
                        next(
                            n for lim, n in BUCKETS if lim is None or x["ctx"] < lim
                        ),
                    ),
                ):
                    d[k][0] += u
                    d[k][1] += 1
                by_fam[family(x["model"])] += u
            except (ValueError, AttributeError, TypeError, KeyError):
                continue
        fh.close()
        close_streak(streaks, run)
        if cross_hit:
            cross[2] += 1
        if req:
            main[0] += usd
            main[1] += req
            sessions.append((usd, req, peak, f.stem[:8], ",".join(sorted(cmds))))
        for meta in subagent_metas(f):
            try:
                mj = json.loads(meta.read_text())
            except (OSError, ValueError):
                continue
            if not isinstance(mj, dict):
                continue
            rs = [
                x
                for x in parse(str(meta)[: -len(".meta.json")] + ".jsonl")
                if x["mid"] not in seen and start <= x["t"] < end
            ]
            seen.update(x["mid"] for x in rs)
            if not rs:
                continue
            u = sum(x["usd"] for x in rs)
            fam = family(rs[0]["model"])
            if is_cross:
                cross[0] += u
                cross[1] += len(rs)
                cross[2] += 1
                continue
            k = f"{mj.get('agentType', '?')}/{fam}"
            by_sub[k][0] += u
            by_sub[k][1] += 1
            role = subagent_role(str(mj.get("agentType", "")), str(mj.get("description", "")))
            by_role[role][0] += u
            by_role[role][1] += 1
            by_fam[fam] += u
            runs.append(
                (
                    u,
                    len(rs),
                    max(x["ctx"] for x in rs),
                    rs[0]["t"].astimezone(TZ),
                    k,
                    str(mj.get("description", ""))[:70],
                )
            )
    sub = sum(v[0] for v in by_sub.values())
    print(f"detail {start:%Y-%m-%d %H:%M} .. {end:%Y-%m-%d %H:%M} ({TZ})")
    print(
        f"main ${main[0]:.0f} ({main[1]} req), subagents ${sub:.0f} ({sum(v[1] for v in by_sub.values())} runs), "
        f"total ${main[0] + sub + cross[0]:.0f}; cross-check worktrees (separate) ${cross[0]:.0f} ({cross[1]} req)"
    )
    print("\n(a) main cost by command / skill active at the time")
    for k, (u, n) in sorted(by_cmd.items(), key=lambda kv: -kv[1][0])[:30]:
        print(f"  {k:45s} ${u:8.1f} {n:6d} req")
    print("\n(b) main cost by what triggered the request")
    for k, (u, n) in sorted(by_trig.items(), key=lambda kv: -kv[1][0])[:20]:
        print(f"  {k:35s} ${u:8.1f} {n:6d} req {100 * u / n:6.1f} c/req")
    print("\n(c) main cost by context size")
    for _, k in BUCKETS:
        u, n = by_ctx[k]
        if n:
            print(f"  {k:10s} ${u:8.1f} {n:6d} req {100 * u / n:6.1f} c/req")
    print("\n(d) subagents by type/model")
    for k, (u, n) in sorted(by_sub.items(), key=lambda kv: -kv[1][0]):
        print(f"  {k:45s} ${u:8.1f} {n:5d} runs ${u / n:6.2f}/run")
    print("\n(e) 15 most expensive subagent runs")
    for u, n, pk, t, k, d in sorted(runs, reverse=True)[:15]:
        print(f"  ${u:6.2f} {n:4d} req peak {pk // 1000}k {t:%m-%d %H:%M} {k} | {d}")
    print("\n(f) top 10 main sessions")
    for u, n, pk, sid, cm in sorted(sessions, reverse=True)[:10]:
        print(f"  ${u:7.1f} {n:5d} req peak {pk // 1000}k {sid} {cm[:80]}")
    print(f"  sessions: {len(sessions)}")
    print("\n(g) tool calls (main sessions)")
    print(
        "  "
        + ", ".join(
            f"{k} {v}" for k, v in sorted(tools.items(), key=lambda kv: -kv[1])[:20]
        )
    )
    print("\n(h) dollars by model family (cross-check worktrees excluded)")
    for k, v in sorted(by_fam.items(), key=lambda kv: -kv[1]):
        print(f"  {k:8s} ${v:8.1f}")
    nb = sum(v[1] for v in bash_kind_of.values())
    if nb:
        ub = sum(v[0] for v in bash_kind_of.values())
        print(f"\n(i) main requests after a Bash result: ${ub:.1f}, {nb} req")
        print("  by command / skill active at the time")
        for k, (u, n) in sorted(bash_cmd.items(), key=lambda kv: -kv[1][0])[:10]:
            print(f"    {k:43s} ${u:8.1f} {n:6d} req")
        print("  by what the Bash call ran")
        for k, (u, n) in sorted(bash_kind_of.items(), key=lambda kv: -kv[1][0])[:20]:
            print(f"    {k[:43]:43s} ${u:8.1f} {n:6d} req")
        print("  by length of the run of Bash-triggered requests in a row")
        for _, k in STREAKS:
            s, n, u = streaks[k]
            if s:
                print(f"    {k:6s} {s:5d} runs {n:6d} req ${u:8.1f}")
        print(
            f"  same command as the Bash call just before (polling, retries): ${repeat[0]:.1f}, {repeat[1]} req"
        )
    review_usd = by_role["review"][0] + cross[0]
    review_runs = by_role["review"][1] + cross[2]
    work_total = sub + cross[0]
    if work_total > 0:
        print("\n(j) work vs. rework & reviews (subagents + cross-check worktrees)")
        for label, u, n in (
            ("implement", by_role["implement"][0], by_role["implement"][1]),
            ("fixup / rework", by_role["fixup"][0], by_role["fixup"][1]),
            ("review (+ cross-check)", review_usd, review_runs),
            ("other subagents", by_role["other"][0], by_role["other"][1]),
        ):
            if n or u:
                print(
                    f"  {label:24s} ${u:8.1f} ({share(u, work_total):4.0%}) {n:5d} runs"
                )
        imp_fix_runs = by_role["implement"][1] + by_role["fixup"][1]
        imp_fix_usd = by_role["implement"][0] + by_role["fixup"][0]
        if imp_fix_runs:
            print(
                f"  rework share of implement+fixup: "
                f"{share(by_role['fixup'][1], imp_fix_runs):.0%} of runs ({by_role['fixup'][1]}/{imp_fix_runs}), "
                f"{share(by_role['fixup'][0], imp_fix_usd):.0%} of $"
            )
    fm = fleet_run_metrics(start, end)
    if fm:
        print(f"\n(k) /ap-parallel runs ({fm['runs']} runs)")
        fp = (
            f"{fm['first_pass']}/{fm['done']} ({share(fm['first_pass'], fm['done']):.0%})"
            if fm["done"]
            else "0/0"
        )
        avg_f = (
            f", avg {fm['findings'] / fm['reviews_with_findings']:.1f} findings/review"
            if fm["reviews_with_findings"]
            else ""
        )
        print(
            f"  tasks done {fm['done']}, first-pass (no fixup) {fp}, "
            f"fixup tasks {fm['fixup_tasks']}, human stops {fm['human_stops']}"
        )
        print(f"  reviews done {fm['reviews']}{avg_f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("update")
    rp = sp.add_parser("report")
    rp.add_argument("periods", nargs="+", metavar="NAME:FIRST:AFTER_LAST")
    dp = sp.add_parser("detail")
    dp.add_argument("frm", metavar="FROM")
    dp.add_argument(
        "to",
        nargs="?",
        metavar="TO",
        help="day after the last (exclusive), as in report",
    )
    a = ap.parse_args()
    if a.cmd == "update":
        update()
    elif a.cmd == "detail":
        detail(a.frm, a.to)
    else:
        report(a.periods)
