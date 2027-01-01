#!/usr/bin/env python3
"""One usage record per agent run, written by a script right after the run from what the client itself reported.

  python3 scripts/run_usage.py report [--days N] [--task TEXT]   # the recorded runs, newest last
  python3 scripts/run_usage.py baseline [--days N]               # observational measurements as JSON
  python3 scripts/run_usage.py reviews [--days N]                # what each reviewer, model and effort found
  python3 scripts/run_usage.py findings RUN --file FILE          # a review's adjudicated findings, one by one
  python3 scripts/run_usage.py outcome RUN --confirmed N --rejected N [--fixups N]
                                                                 # what became of a review's findings
  python3 scripts/run_usage.py --hook                            # Claude Code SubagentStop, JSON on stdin

Records are JSON lines in <git-common-dir>/agent-pack-run-usage.jsonl: private to the machine, shared by the worktrees,
never committed. scripts/cross_check.py writes one for each external review and each agent run of a cross-check round,
the hook one for each Claude Code subagent. Lines are only appended; a later line with the same `run` adds to or
replaces the fields of the earlier one (outcome; a subagent that was resumed and stops again).

A record holds sizes, kinds and file paths, never the text of a command or of its output. A number the client does not
report is null, not a guess: Codex with --ephemeral, Antigravity and `claude -p` without a transcript say nothing about
single requests, so first_context and max_context are null there and requests is the tool calls plus one, with
requests_estimated true.

The totals of these records overlap with scripts/usage_ledger.py, which counts the same runs its own way and does not
read this file. Settings: config/usage.json (docs/configuration.md).
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONFIG = 'config/usage.json'
RECORDS_NAME = 'agent-pack-run-usage.jsonl'
RECORDS_FALLBACK = 'reports/usage/run-usage.jsonl'
# List prices in dollars per 1M tokens, which usage_ledger.py counts with.
PRICES = {'opus': {'input': 4, 'output': 20, 'cache_read': 0.2}, 'sonnet': {'input': 2, 'output': 10, 'cache_read': 0.1},
          'haiku': {'input': 0.5, 'output': 2.5, 'cache_read': 0.05}}
DEFAULTS: dict[str, Any] = {'records': True, 'subagents': True, 'large_output_chars': 20000, 'input_sources': {},
                            'prices': PRICES}
TOKENS = {'fresh': 'input_tokens', 'cached': 'cache_read_tokens', 'write': 'cache_write_tokens',
          'output': 'output_tokens'}
FILE = re.compile(r'[\w@./+-]*[\w-]\.[A-Za-z]\w{0,5}\b')
# Claude Code writes the transcript asynchronously, so the hook waits until the file stops growing, within a deadline.
SETTLED_SECONDS, SETTLE_DEADLINE = 1.0, 15.0
# Sources whose calls name files without reading them whole, so they are no repeated reads (docs/configuration.md).
NOT_READS = ('diff', 'search', 'tests')
MOST_REPEATED = 5  # how many of the files read again a record names
# What became of a finding, and the words review_bench.py's judges use (its LINE) for what the finding is.
STATUSES = ('fixed', 'accepted', 'rejected', 'duplicate', 'open', 'escaped')
VERDICTS, WEIGHTS = ('REAL', 'WRONG', 'UNSURE'), ('HIGH', 'MEDIUM', 'LOW')
NOT_FOUND = ('duplicate', 'escaped')  # a repeat inside one review, a defect the review missed: no finds of it
SHORT_FINDING = {'id', 'status', 'reference'}  # the shape without a verdict
JUDGED_FINDING = SHORT_FINDING | {'defect', 'verdict'}  # weight and defect_id are optional

# One tool call of a run: what it ran ("read PATH", a shell command), how many characters came back (None: unknown) and
# the file a file tool named (None for a shell command).
Call = tuple[str, int | None, str | None]


def load_config(root: Path = ROOT, prices: bool = True) -> dict[str, Any]:
    """config/usage.json over the defaults (input_sources from templates/usage.json when the file names none); raises
    ValueError when it is invalid. Without prices a wrong price does not count: the records do not use them."""
    path, found = root / CONFIG, dict(DEFAULTS)
    template = root / 'templates/usage.json'
    for source in (template, path):
        if not source.is_file():
            continue
        try:
            data = json.loads(source.read_text(encoding='utf-8'))
        except (OSError, ValueError) as error:
            raise ValueError(f'{CONFIG}: {error}') from None
        if not isinstance(data, dict):
            raise ValueError(f'{CONFIG}: must be a JSON object')
        if isinstance(data.get('prices'), dict):  # a file may name only the families it changes
            data['prices'] = {**found['prices'], **data['prices']}
        found.update(data)
    if unknown := sorted(set(found) - set(DEFAULTS)):
        raise ValueError(f"{CONFIG}: unknown key {', '.join(unknown)}")
    for key in ('records', 'subagents'):
        if not isinstance(found[key], bool):
            raise ValueError(f'{CONFIG}: {key} must be true or false')
    size = found['large_output_chars']
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ValueError(f'{CONFIG}: large_output_chars must be a positive integer')
    if not prices:
        found['prices'] = PRICES
    by_family = found['prices']
    if not isinstance(by_family, dict) or set(by_family) != set(PRICES):
        raise ValueError(f"{CONFIG}: prices must map {', '.join(PRICES)} to their prices")
    for family, price in by_family.items():
        if not isinstance(price, dict) or set(price) != {'input', 'output', 'cache_read'} or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in price.values()):
            raise ValueError(f'{CONFIG}: prices.{family} needs input, output and cache_read, numbers from 0')
    sources = found['input_sources']
    if not isinstance(sources, dict) or not all(
            isinstance(patterns, list) and all(isinstance(p, str) for p in patterns) for patterns in sources.values()):
        raise ValueError(f'{CONFIG}: input_sources must map each name to a list of regular expressions')
    for name, patterns in sources.items():
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as error:
                raise ValueError(f'{CONFIG}: input_sources.{name}: {pattern!r}: {error}') from None
    return found


def records_path(repo: Path) -> Path:
    """The records of a repository: in its common Git directory, so they outlive a worktree and never dirty one."""
    done = subprocess.run(['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'], cwd=repo,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    text = done.stdout.strip()
    return Path(text) / RECORDS_NAME if done.returncode == 0 and text else Path(repo) / RECORDS_FALLBACK


def events(text: str) -> Iterator[dict[str, Any]]:
    for line in text.split('\n'):  # not splitlines(): JSON may hold a raw U+2028
        if line.startswith('{'):
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(event, dict):
                yield event


def inner(value: object, *keys: str) -> dict[str, Any]:
    """The nested object at keys, or an empty one."""
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, dict) else {}


def size_of(content: object) -> int | None:
    """Characters of a tool result: a string or Claude Code's list of text parts; None when the client gave neither."""
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(str(part.get('text') or '')) for part in content if isinstance(part, dict))
    return None


def call_of(tool: str, arguments: object, size: int | None = None) -> Call:
    """A tool call in the words input_sources matches: a shell command as it is, else the tool and its file."""
    values = arguments if isinstance(arguments, dict) else {}
    command = values.get('command')
    if isinstance(command, str):
        return command, size, None
    path = next((values[key] for key in ('file_path', 'filePath', 'path', 'Path') if isinstance(values.get(key), str)), '')
    return f"{tool.lower().removesuffix('_file')} {path}".strip(), size, path or None


def codex_stream(text: str) -> tuple[list[int], list[Call]]:
    """(contexts, calls) of Codex's --json stream, which reports usage only for the whole turn."""
    calls: list[Call] = []
    for event in events(text):
        item = inner(event, 'item')
        if event.get('type') == 'item.completed' and item.get('type') == 'command_execution':
            calls.append((str(item.get('command') or ''), size_of(item.get('aggregated_output')), None))
    return [], calls


def codex_rollout(path: Path, since: datetime | None) -> list[int]:
    """The context of each request in a saved Codex session, from since on."""
    contexts, total = [], None
    for event in events(path.read_text(encoding='utf-8', errors='replace')):
        info = inner(event, 'payload', 'info')
        last, now = info.get('last_token_usage'), info.get('total_token_usage')
        if not isinstance(last, dict) or now == total:
            continue  # an event whose total did not move repeats the last request
        total = now
        if recent(event.get('timestamp'), since):
            contexts.append(int(last.get('input_tokens') or 0))
    return contexts


def opencode_stream(text: str) -> tuple[list[int], list[Call]]:
    contexts: list[int] = []
    calls: list[Call] = []
    for event in events(text):
        part = inner(event, 'part')
        if event.get('type') == 'tool_use':
            state = inner(part, 'state')
            calls.append(call_of(str(part.get('tool') or ''), state.get('input'), size_of(state.get('output'))))
        elif event.get('type') == 'step_finish':
            tokens, cache = inner(part, 'tokens'), inner(part, 'tokens', 'cache')
            contexts.append(sum(int(n or 0) for n in (tokens.get('input'), cache.get('read'), cache.get('write'))))
    return contexts, calls


def antigravity_stream(text: str) -> tuple[list[int], list[Call]]:
    """agy names each tool call but not its size ("509 lines, 85470 bytes" for a file it read)."""
    calls: list[Call] = []
    for event in events(text):
        step = inner(event, 'step_update')
        if step.get('step_type') == 'tool' and step.get('state') == 'DONE':
            tool = inner(step, 'tool_info')
            size = re.search(r'(\d+) bytes', str(tool.get('output') or ''))
            calls.append(call_of(str(step.get('tool_name') or ''), tool.get('parameters'),
                                 int(size[1]) if size else None))
    return [], calls


def recent(stamp: object, since: datetime | None) -> bool:
    if since is None:
        return True
    try:
        return datetime.fromisoformat(str(stamp).replace('Z', '+00:00')) >= since
    except (ValueError, TypeError):
        return False


def claude_transcript(path: Path, since: datetime | None = None) -> dict[str, Any]:
    """Usage, contexts and tool calls of a Claude Code transcript, each message id once."""
    used: Counter[str] = Counter()
    contexts: list[int] = []
    calls: list[Call] = []
    names: dict[str, Call] = {}
    seen: set[str] = set()
    model = effort = None
    stamps: list[str] = []
    for entry in events(path.read_text(encoding='utf-8', errors='replace')):
        if not recent(entry.get('timestamp'), since):
            continue
        message = inner(entry, 'message')
        content = message.get('content')
        parts = [part for part in content if isinstance(part, dict)] if isinstance(content, list) else []
        if entry.get('timestamp'):
            stamps.append(str(entry['timestamp']))
        if entry.get('type') == 'user':
            calls += [(names[part['tool_use_id']][0], size_of(part.get('content')), names[part['tool_use_id']][2])
                      for part in parts
                      if part.get('type') == 'tool_result' and part.get('tool_use_id') in names]
            continue
        if entry.get('type') != 'assistant':
            continue
        for part in parts:
            if part.get('type') == 'tool_use':
                names[str(part.get('id'))] = call_of(str(part.get('name') or ''), part.get('input'))
        usage, mid = inner(message, 'usage'), str(message.get('id') or '')
        if not usage or not mid or message.get('model') == '<synthetic>':
            continue
        counts = {name: int(usage.get(key) or 0) for name, key in (
            ('fresh', 'input_tokens'), ('cached', 'cache_read_input_tokens'),
            ('write', 'cache_creation_input_tokens'), ('output', 'output_tokens'))}
        model, effort = message.get('model') or model, entry.get('effort') or effort
        if mid in seen:
            continue
        seen.add(mid)
        used.update(counts)
        contexts.append(counts['fresh'] + counts['cached'] + counts['write'])
    seconds = None
    if len(stamps) > 1:
        first, last = (datetime.fromisoformat(s.replace('Z', '+00:00')) for s in (min(stamps), max(stamps)))
        seconds = round((last - first).total_seconds(), 1)
    return {'model': model, 'effort': effort if isinstance(effort, str) else None, 'seconds': seconds,
            **{name: used[name] for name in TOKENS}, 'contexts': contexts, 'calls': calls}


def saved_session(client: str, session: str) -> Path | None:
    """The file in which Claude Code or Codex saved a session, or None (an ephemeral run has none)."""
    if not re.fullmatch(r'[\w-]+', session):
        return None
    if client == 'claude':
        home = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude') / 'projects'
        return next(iter(home.glob(f'*/{session}.jsonl')), None)
    if client == 'codex':
        home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'sessions'
        return next(iter(home.glob(f'**/rollout-*{session}.jsonl')), None)
    return None


def session_in(client: str, stdout: str) -> str | None:
    for event in events(stdout):
        found = event.get('session_id') if client == 'claude' else event.get('thread_id')
        if isinstance(found, str):
            return found
    return None


def tracked_files(repo: Path) -> set[str]:
    done = subprocess.run(['git', 'ls-files', '-z'], cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return set(done.stdout.decode(errors='replace').split('\0')) - {''}


def files_in(call: Call, tracked: set[str]) -> set[str]:
    """The files one call names: a file tool's own argument, or the words of a shell command that are tracked files
    (by their longest tracked ending, since a review reads a worktree). Any other word may be a secret."""
    text, _, path = call
    found = set()
    for word in [path] if path else FILE.findall(text):
        parts = word.split('/')
        known = next((tail for n in range(len(parts)) if (tail := '/'.join(parts[n:])) in tracked), None)
        if known or path:
            found.add(known or word)
    return found


def input_details(calls: Iterable[Call] | None, config: dict[str, Any], tracked: set[str]) -> dict[str, Any]:
    """Where the input came from: calls and characters per source, files read more than once, large outputs. Null where
    the client did not say: every field without calls (None), the sizes when one of them is unknown."""
    if calls is None:
        return dict.fromkeys(('input_sources', 'repeated_reads', 'repeated_files', 'large_outputs', 'largest_output'))
    sources = {name: [re.compile(p) for p in patterns] for name, patterns in config['input_sources'].items()}
    found: dict[str, dict[str, int | None]] = {}
    reads: Counter[str] = Counter()
    sizes: list[int | None] = []
    for call in calls:
        text, size, _ = call
        kind = next((name for name, patterns in sources.items() if any(p.search(text) for p in patterns)), 'other')
        entry = found.setdefault(kind, {'calls': 0, 'chars': 0})
        entry['calls'] = (entry['calls'] or 0) + 1
        entry['chars'] = None if size is None or entry['chars'] is None else entry['chars'] + size
        sizes.append(size)
        if kind not in NOT_READS:
            reads.update(files_in(call, tracked))
    again = [(path, count) for path, count in reads.most_common() if count > 1]
    known = [size for size in sizes if size is not None]
    whole = len(known) == len(sizes)
    return {'input_sources': found, 'repeated_reads': sum(count - 1 for _, count in again),
            'repeated_files': [path for path, _ in again[:MOST_REPEATED]],
            'large_outputs': sum(size > config['large_output_chars'] for size in known) if whole else None,
            'largest_output': max(known, default=0) if whole else None}


def streamed(client: str, stdout: str, since: datetime | None) -> tuple[list[int], list[Call] | None]:
    """The context of each model request of one external run, [] when the client names none, and its tool calls (None:
    not known), from its stream and the session it saved."""
    contexts: list[int] = []
    calls: list[Call] | None = []
    if client == 'codex':
        contexts, calls = codex_stream(stdout)
    elif client == 'opencode':
        contexts, calls = opencode_stream(stdout)
    elif client == 'antigravity':
        contexts, calls = antigravity_stream(stdout)
    else:
        calls = None  # `claude -p --output-format json` prints only the totals
    session = session_in(client, stdout) if client in ('claude', 'codex') else None
    saved = saved_session(client, session) if session else None
    if saved and client == 'codex':
        contexts = codex_rollout(saved, since)
    elif saved:
        transcript = claude_transcript(saved, since)
        contexts, calls = transcript['contexts'], transcript['calls']
        if not contexts:   # a headless /code-review: the session itself asks no model, its subagents do all the work
            for path in sorted((saved.with_suffix('') / 'subagents').glob('agent-*.jsonl')):
                transcript = claude_transcript(path, since)
                contexts, calls = contexts + transcript['contexts'], calls + transcript['calls']
    return contexts, calls


def request_count(client: str, stdout: str, since: datetime | None = None, steps: object = None) -> int:
    """The model requests of one external run, at least 1: those the client names, else its tool calls plus one, else
    steps, the turns the client reported (as in run_details)."""
    try:
        contexts, calls = streamed(client, stdout, since)
    except Exception:  # noqa: BLE001 - client formats are undocumented; a count never fails the run it describes
        return 1
    return len(contexts) or (len(calls) + 1 if calls is not None else steps if isinstance(steps, int) and steps > 0 else 1)


def run_details(client: str, stdout: str, config: dict[str, Any], since: datetime | None = None,
                repo: Path = ROOT, steps: object = None) -> dict[str, Any]:
    """What the stream of one external run, and the session the client saved for it, say beyond the token totals. steps:
    the turns the client reported, the only count of a Claude Code run whose transcript is not found."""
    contexts, calls = streamed(client, stdout, since)
    requests = len(calls) + 1 if calls is not None else steps if isinstance(steps, int) else None
    return {**context_fields(contexts, requests), **input_details(calls, config, tracked_files(repo))}


def context_fields(contexts: list[int], estimate: int | None) -> dict[str, Any]:
    requests = len(contexts) or estimate
    return {'requests': requests, 'requests_estimated': None if requests is None else not contexts,
            'first_context': contexts[0] if contexts else None, 'max_context': max(contexts, default=None)}


def diff_size(repo: Path, start: str | None, head: str) -> dict[str, int] | None:
    """Files and lines the reviewed range changes; None without a start or when Git cannot say."""
    if not start:
        return None
    done = subprocess.run(['git', 'diff', '--numstat', start, head], cwd=repo, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, errors='replace')
    if done.returncode:
        return None
    rows = [line.split('\t') for line in done.stdout.splitlines()]
    number = lambda text: int(text) if text.isdigit() else 0  # noqa: E731 - "-" for a binary file
    return {'files': len(rows), 'added': sum(number(r[0]) for r in rows), 'removed': sum(number(r[1]) for r in rows)}


def append(repo: Path, row: dict[str, Any]) -> None:
    path = records_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), 'a', encoding='utf-8') as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        stream.write(json.dumps(row, sort_keys=True) + '\n')


def stamp() -> str:
    return datetime.now(UTC).isoformat(timespec='seconds')


def record_external(repo: Path, client: str, stdout: str, used: dict[str, Any] | None, *, status: str,
                    since: datetime | None = None, start: str | None = None, **fields: Any) -> str | None:
    """Record one run of an external client: its id, or None when records are off or it could not be written. A record
    never fails the run it describes: a problem is a line on stderr. start: where the reviewed range up to the field sha
    begins, for the size of its diff."""
    try:
        config = load_config(Path(repo), prices=False)
        if not config['records']:
            return None
        used = used or {}
        run = uuid.uuid4().hex[:12]
        fields['diff'] = diff_size(Path(repo), start, str(fields.get('sha')))
        fields['start'] = start
        if since is not None:
            fields['started_at'] = since.isoformat()
        append(repo, {'run': run, 'at': stamp(), 'client': client, 'status': status, **fields,
                      **{name: used.get(key) for name, key in TOKENS.items()}, 'seconds': used.get('seconds'),
                      **run_details(client, stdout, config, since, Path(repo), used.get('steps'))})
        return run
    except Exception as error:  # noqa: BLE001 - client formats are undocumented; the paid answer matters more
        print(f'run_usage: {client} run not recorded: {type(error).__name__}: {error}', file=sys.stderr)
        return None


def settle(path: Path) -> None:
    """Wait until path has not grown for SETTLED_SECONDS, at most SETTLE_DEADLINE."""
    deadline, size = time.monotonic() + SETTLE_DEADLINE, -1
    while time.monotonic() < deadline and (now := path.stat().st_size if path.is_file() else -2) != size:
        size = now
        time.sleep(SETTLED_SECONDS)


def record_subagent(data: dict[str, Any]) -> None:
    """One record per Claude Code subagent from its SubagentStop input; a resumed one is recorded again, whole."""
    agent = str(data.get('agent_id') or '')
    config = load_config(ROOT, prices=False)
    if not (config['records'] and config['subagents']) or not re.fullmatch(r'[\w-]+', agent):
        return
    path = Path(str(data.get('agent_transcript_path') or
                    Path(str(data.get('transcript_path') or '')).with_suffix('') / f'subagents/agent-{agent}.jsonl'))
    settle(path)
    if not path.is_file():
        return
    found = claude_transcript(path)
    contexts, calls = found.pop('contexts'), found.pop('calls')
    if not contexts:
        return
    try:
        meta = json.loads(path.with_suffix('.meta.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        meta = {}
    append(ROOT, {  # the project whose hook ran, not the folder the session happens to be in
        'run': agent, 'at': stamp(), 'client': 'claude', 'status': 'answered',
        'role': str(data.get('agent_type') or inner({'meta': meta}, 'meta').get('agentType') or 'subagent'),
        'task': inner({'meta': meta}, 'meta').get('description'), 'session': data.get('session_id'),
        **found, **context_fields(contexts, None), **input_details(calls, config, tracked_files(ROOT))})


def read_records(repo: Path) -> list[dict[str, Any]]:
    """The records in the order they began, later lines of a run merged into its first. The confirmed and rejected
    counts of a run whose findings have verdicts come from them."""
    try:
        text = records_path(repo).read_text(encoding='utf-8')
    except OSError:
        return []
    runs: dict[str, dict[str, Any]] = {}
    for row in events(text):
        if isinstance(row.get('run'), str):
            runs.setdefault(row['run'], {}).update(row)
    for row in runs.values():
        if (counts := verdict_counts(row)) is not None:
            row['confirmed'], row['rejected'] = counts
    return list(runs.values())


def judged(row: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The findings of a run when each has a verdict (an empty list: a review that found nothing), else None. A stored
    list that `findings` would refuse (the usage file edited by hand) is None too, so it stops no reader."""
    found = row.get('finding_outcomes')
    if not isinstance(found, list) or not all(isinstance(finding, dict) for finding in found):
        return None
    try:
        for finding in found:
            check_judged(finding, 'stored')
    except ValueError:
        return None
    return found


def verdict_counts(row: dict[str, Any]) -> tuple[int, int] | None:
    """(confirmed, rejected) of a run by its findings' verdicts: REAL and WRONG ones; None without verdicts."""
    if (findings := judged(row)) is None:
        return None
    verdicts = [f['verdict'] for f in findings if f['status'] not in NOT_FOUND]
    return verdicts.count('REAL'), verdicts.count('WRONG')


def outcome(repo: Path, run: str, confirmed: int, rejected: int, fixups: int | None) -> None:
    row = next((row for row in read_records(repo) if row['run'] == run), None)
    if row is None:
        raise SystemExit(f'run_usage: no recorded run {run}')
    counts = verdict_counts(row)
    if counts not in (None, (confirmed, rejected)):
        raise SystemExit(f'run_usage: --confirmed {confirmed} --rejected {rejected} disagrees with the recorded findings '
                         f'of {run}: {counts[0]} confirmed, {counts[1]} rejected; correct one of them')
    append(repo, {'run': run, 'confirmed': confirmed, 'rejected': rejected,
                  **({'fixups': fixups} if fixups is not None else {})})


def check_judged(finding: dict[str, Any], name: str) -> None:
    """Raise ValueError unless finding is a whole one with a verdict that its status does not contradict."""
    if missing := sorted(JUDGED_FINDING - set(finding)):
        raise ValueError(f"{name}: no {', '.join(missing)}")
    if unknown := sorted(set(finding) - JUDGED_FINDING - {'weight', 'defect_id'}):
        raise ValueError(f"{name}: unknown key {', '.join(unknown)}")
    if empty := sorted(key for key, value in finding.items() if not isinstance(value, str) or not value.strip()):
        raise ValueError(f"{name}: {', '.join(empty)} must be filled with text")
    for key, allowed in (('status', STATUSES), ('verdict', VERDICTS), ('weight', WEIGHTS)):
        if key in finding and finding[key] not in allowed:
            raise ValueError(f"{name}: {key} {finding[key]!r} is not one of {', '.join(allowed)}")
    status, verdict = finding['status'], finding['verdict']
    if verdict == 'REAL' and 'weight' not in finding:
        raise ValueError(f'{name}: REAL needs a weight')
    if verdict == 'REAL' and status == 'rejected' or verdict == 'WRONG' and status not in ('rejected', 'duplicate'):
        raise ValueError(f'{name}: verdict {verdict} contradicts status {status}')


def finding_outcome(repo: Path, run: str, findings: object) -> None:
    """Record coordinator-adjudicated stable finding IDs and references, never infer them from prose."""
    if run not in {row['run'] for row in read_records(repo)}:
        raise ValueError(f'no recorded run {run}')
    if not isinstance(findings, list):
        raise ValueError('findings must be a list')
    seen: set[str] = set()
    defects: set[str] = set()
    short = [isinstance(finding, dict) and set(finding) == SHORT_FINDING for finding in findings]
    if any(short) and not all(short):
        raise ValueError('either every finding of a file has a verdict and a defect, or none')
    for number, finding in enumerate(findings, 1):
        if not isinstance(finding, dict):
            raise ValueError(f'finding {number} must be an object')
        if not short[number - 1]:
            check_judged(finding, f"finding {number} ({finding.get('id')})")
        if (not all(isinstance(value, str) and value.strip() for value in finding.values())
                or finding['status'] not in STATUSES or finding['id'] in seen):
            raise ValueError('each finding needs a unique id, status and evidence reference')
        seen.add(finding['id'])
        if (defect := finding.get('defect_id')) and finding['status'] != 'duplicate':
            if defect in defects:
                raise ValueError(f'defect_id {defect} is twice in one review: the repeat has status duplicate')
            defects.add(defect)
    append(repo, {'run': run, 'finding_outcomes': findings})


def measurement(values: Iterable[object]) -> dict[str, Any]:
    """Known subtotal and sample coverage; a wholly unknown field stays null."""
    numbers = [value for value in values if type(value) in (int, float)]
    return {'known': len(numbers), 'sum': sum(numbers) if numbers else None}


def round_outcomes(rows: list[dict[str, Any]], since: datetime | None = None) -> list[dict[str, Any]]:
    """Marginal confirmed IDs within each cross-check, in round order, from explicit adjudications only."""
    groups: dict[str, dict[int, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if isinstance(row.get('cross_check'), str) and type(row.get('round')) is int:
            groups[row['cross_check']][row['round']].append(row)
    results = []
    for run, rounds in groups.items():
        seen: set[str] = set()
        for number, attempts in sorted(rounds.items()):
            sample = [row for row in attempts if since is None or recent(row.get('at'), since)]
            adjudicated = [row for row in sample if isinstance(row.get('finding_outcomes'), list)]
            confirmed = {item['id'] for row in adjudicated for item in row['finding_outcomes']
                         if item['status'] in ('fixed', 'accepted')}
            if sample:
                results.append({'cross_check': run, 'round': number, 'runs': len(sample),
                                'adjudicated_runs': len(adjudicated),
                                'new_confirmed_ids': len(confirmed - seen) if adjudicated else None,
                                'previously_confirmed_ids': len(confirmed & seen) if adjudicated else None})
            seen.update(item['id'] for row in attempts for item in row.get('finding_outcomes', [])
                        if item['status'] in ('fixed', 'accepted'))
    return results


def baseline(rows: list[dict[str, Any]], since: datetime | None = None) -> dict[str, Any]:
    """Observational measurements, grouped without combining unlike models or check levels."""
    history = rows
    rows = [row for row in history if since is None or recent(row.get('at'), since)]
    keys = ('role', 'client', 'model', 'level')
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    comparisons: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[tuple(row.get(key) for key in keys)].append(row)
        if row.get('start') and row.get('sha') and row.get('level') is not None:
            role = 'review' if row.get('role') == 'code-review' else row.get('role')   # both review the range once
            comparisons[(row['start'], row['sha'], row['level'], role)].append(row)

    def metrics(sample: list[dict[str, Any]]) -> dict[str, Any]:
        sources = sorted({name for row in sample for name in (row.get('input_sources') or {})})
        return {'runs': len(sample), 'statuses': dict(Counter(str(row.get('status') or 'unknown') for row in sample)),
                'metrics': {key: measurement(row.get(key) for row in sample) for key in
                            (*TOKENS, 'seconds', 'requests', 'first_context', 'max_context', 'repeated_reads',
                             'confirmed', 'rejected', 'fixups', 'package_chars')},
                'retry_attempts': measurement(row.get('retry_attempt') for row in sample),
                'input_chars': {name: measurement((row.get('input_sources') or {}).get(name, {}).get('chars')
                                                  for row in sample) for name in sources},
                'input_calls': {name: measurement((row.get('input_sources') or {}).get(name, {}).get('calls')
                                                  for row in sample) for name in sources},
                'recorded_fixups': {'known': sum(type(row.get('fixups')) is int for row in sample),
                               'without_fixups': sum(row.get('fixups') == 0 for row in sample)},
                'adjudicated_runs': sum(isinstance(row.get('finding_outcomes'), list) for row in sample),
                'finding_outcomes': dict(Counter(finding['status'] for row in sample
                                                for finding in row.get('finding_outcomes', [])))}

    return {'total': metrics(rows), 'groups': [{**dict(zip(keys, key, strict=True)), **metrics(sample)}
                                              for key, sample in groups.items()],
            'same_range_comparisons': [{'start': key[0], 'sha': key[1], 'level': key[2], 'role': key[3],
                                        'answered_runs': sum(row.get('status') == 'answered' for row in sample),
                                        'answered_variants': len({(row.get('client'), row.get('model'),
                                                                   row.get('package_chars'), row.get('resumed'))
                                                                  for row in sample if row.get('status') == 'answered'}),
                                        'runs': [{field: row.get(field) for field in
                                                  ('run', 'client', 'model', 'effort', 'step', 'resumed', 'status', 'seconds', *TOKENS,
                                                   'confirmed', 'rejected', 'finding_outcomes', 'package_chars')}
                                                 for row in sample]}
                                       for key, sample in comparisons.items()
                                       if len({(row.get('client'), row.get('model'), row.get('package_chars'), row.get('resumed'))
                                               for row in sample}) > 1],
            'round_outcomes': round_outcomes(history, since),
            'rounds': [{'cross_check': row['cross_check'], 'round': row.get('round'), 'side': row.get('side'),
                        'run': row['run'], 'status': row.get('status'), 'findings': row.get('finding_outcomes')}
                       for row in rows if row.get('cross_check')]}


def short(number: object) -> str:
    if not isinstance(number, (int, float)):
        return '-'
    return f'{number / 1e6:.1f}M' if number >= 1e6 else f'{number / 1e3:.0f}k' if number >= 1e3 else str(number)


def report(repo: Path, days: int, task: str | None = None) -> str:
    since = datetime.now(UTC) - timedelta(days=days)
    rows = [row for row in read_records(repo) if recent(row.get('at'), since)
            and (not task or task in str(row.get('task') or ''))]
    if not rows:
        return f'no recorded runs in the last {days} days ({records_path(repo)})'
    lines = ['run | at | role | client, model, effort | level | task | fresh/cached/write/output | requests | '
             'context first/max | input by source | findings | confirmed/rejected/fixups']
    for row in rows:
        chars = {name: entry.get('chars') or 0 for name, entry in (row.get('input_sources') or {}).items()}
        whole = sum(chars.values()) or 1
        sources = ' '.join(f'{name} {100 * n // whole}%' for name, n in sorted(chars.items(), key=lambda x: -x[1]))
        counts = '/'.join(str(n) for n in row.get('findings') or []) or '-'
        after = '/'.join(str(row.get(key, '-')) for key in ('confirmed', 'rejected', 'fixups'))
        client = ', '.join(str(row.get(key) or '-') for key in ('client', 'model', 'effort'))
        failed = '' if row.get('status') == 'answered' else f" ({row.get('status')})"
        lines.append(' | '.join([
            row['run'], str(row.get('at'))[:16], f"{row.get('role')}{failed}", client,
            str(row['level'] if row.get('level') is not None else '-'), str(row.get('task') or '-')[:40],
            '/'.join(short(row.get(name)) for name in TOKENS),
            f"{'~' if row.get('requests_estimated') else ''}{short(row.get('requests'))}",
            f"{short(row.get('first_context'))}/{short(row.get('max_context'))}", sources or '-', counts, after]))
    return '\n'.join(lines)


def reviews(repo: Path, days: int) -> str:
    """The columns of review_bench.py show over the answered reviews of the last days, a line per reviewer, model and
    effort. only: real high or medium defects (by defect_id) no other line found, over the ranges (start and sha) two
    lines reviewed. The rounds of a cross-check are no reviews."""
    since = datetime.now(UTC) - timedelta(days=days)
    history = [row for row in read_records(repo) if row.get('status') == 'answered' and not row.get('cross_check')
               and (str(row.get('role')).endswith(('review', 'reviewer')) or judged(row) is not None)]
    rows = [row for row in history if recent(row.get('at'), since)]
    if not rows:
        return f'no recorded reviews in the last {days} days ({records_path(repo)})'

    def line_of(row: dict[str, Any]) -> str:
        who = row.get('client') if row.get('role') == 'review' else row.get('role')
        return ', '.join(str(value or '-') for value in (who, row.get('model'), row.get('effort')))

    def found(row: dict[str, Any]) -> list[dict[str, Any]]:
        return [f for f in judged(row) or [] if f['status'] not in NOT_FOUND]

    def serious(finding: dict[str, Any]) -> bool:
        return finding['verdict'] == 'REAL' and finding['weight'] in ('HIGH', 'MEDIUM')

    # Who reviewed each range, and who named each defect there: a repeat counts, a missed defect does not.
    reviewers: dict[tuple[Any, Any], set[str]] = defaultdict(set)
    finders: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for row in history:
        if row.get('start') and row.get('sha') and (findings := judged(row)) is not None:
            reviewers[row['start'], row['sha']].add(line_of(row))
            for finding in findings:
                if finding.get('defect_id') and finding['status'] != 'escaped':
                    finders[row['start'], row['sha'], finding['defect_id']].add(line_of(row))
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[line_of(row)].append(row)
    width = max(40, *(len(name) + 1 for name in groups))
    lines = [f'reviews of the last {days} days; unrecorded: without a verdict per finding, so not in the counts',
             f"{'review':{width}}reviews unrecorded found high  low wrong unsure only"]
    for name, sample in sorted(groups.items()):
        known = [row for row in sample if judged(row) is not None]
        mine = [finding for row in known for finding in found(row)]
        compared = [row for row in known if len(reviewers.get((row.get('start'), row.get('sha')), ())) > 1]
        alone = {(row['start'], row['sha'], finding['defect_id']) for row in compared for finding in found(row)
                 if serious(finding) and finding.get('defect_id')
                 and finders[row['start'], row['sha'], finding['defect_id']] == {name}}
        real = Counter(finding['weight'] for finding in mine if finding['verdict'] == 'REAL')
        verdicts = Counter(finding['verdict'] for finding in mine)
        counts = [real['HIGH'] + real['MEDIUM'], real['HIGH'], real['LOW'], verdicts['WRONG'], verdicts['UNSURE']]
        cells = [*(counts if known else ['-'] * len(counts)), len(alone) if compared else '-']
        lines.append(f'{name:{width}}{len(known):7}{len(sample) - len(known):11}'
                     + ''.join(f'{cell:>{size}}' for cell, size in zip(cells, (6, 5, 5, 6, 7, 5), strict=True)))
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or '').split('\n\n')[0])
    parser.add_argument('--hook', action='store_true', help='Claude Code SubagentStop: JSON on stdin; always exits 0')
    sub = parser.add_subparsers(dest='command')
    show = sub.add_parser('report', help='the recorded runs')
    show.add_argument('--days', type=int, default=7)
    show.add_argument('--task', help='only runs whose task contains this text')
    base = sub.add_parser('baseline', help='observational usage and outcome measurements as JSON')
    base.add_argument('--days', type=int, default=30)
    table = sub.add_parser('reviews', help='what the daily reviews found, per reviewer, model and effort')
    table.add_argument('--days', type=int, default=30)
    evidence = sub.add_parser('findings', help='record adjudicated findings from a JSON file')
    evidence.add_argument('run')
    evidence.add_argument('--file', type=Path, required=True)
    after = sub.add_parser('outcome', help="what became of a review's findings")
    after.add_argument('run')
    after.add_argument('--confirmed', type=int, required=True)
    after.add_argument('--rejected', type=int, required=True)
    after.add_argument('--fixups', type=int)
    args = parser.parse_args(argv)
    if args.hook:
        try:
            record_subagent(json.load(sys.stdin))
        except Exception as error:  # noqa: BLE001 - a hook must never disturb the session
            print(f'run_usage: subagent not recorded: {type(error).__name__}: {error}', file=sys.stderr)
        print('{}')
        return 0
    if args.command == 'report':
        print(report(ROOT, args.days, args.task))
        return 0
    if args.command == 'reviews':
        print(reviews(ROOT, args.days))
        return 0
    if args.command == 'baseline':
        since = datetime.now(UTC) - timedelta(days=args.days)
        print(json.dumps(baseline(read_records(ROOT), since), indent=2))
        return 0
    if args.command == 'findings':
        try:
            finding_outcome(ROOT, args.run, json.loads(args.file.read_text(encoding='utf-8')))
        except (ValueError, OSError) as error:
            parser.error(str(error))
        return 0
    if args.command == 'outcome':
        outcome(ROOT, args.run, args.confirmed, args.rejected, args.fixups)
        return 0
    parser.print_help()
    return 2


if __name__ == '__main__':
    sys.exit(main())
