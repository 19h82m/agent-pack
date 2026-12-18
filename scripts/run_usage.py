#!/usr/bin/env python3
"""One usage record per agent run, written by a script right after the run from what the client itself reported.

  python3 scripts/run_usage.py report [--days N] [--task TEXT]   # the recorded runs, newest last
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
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONFIG = 'config/usage.json'
RECORDS_NAME = 'agent-pack-run-usage.jsonl'
RECORDS_FALLBACK = 'reports/usage/run-usage.jsonl'
DEFAULTS: dict[str, Any] = {'records': True, 'subagents': True, 'large_output_chars': 20000, 'input_sources': {}}
TOKENS = {'fresh': 'input_tokens', 'cached': 'cache_read_tokens', 'write': 'cache_write_tokens',
          'output': 'output_tokens'}
FILE = re.compile(r'[\w@./+-]*[\w-]\.[A-Za-z]\w{0,5}\b')
# Claude Code writes the transcript asynchronously, so the hook waits until the file stops growing, within a deadline.
SETTLED_SECONDS, SETTLE_DEADLINE = 1.0, 15.0
MOST_REPEATED = 5  # how many of the files read again a record names

# One tool call of a run: what it ran ("read PATH", a shell command) and how many characters came back (None: unknown).
Call = tuple[str, int | None]


def load_config(root: Path = ROOT) -> dict[str, Any]:
    """config/usage.json over the defaults (input_sources from templates/usage.json when the file names none); raises
    ValueError when it is invalid."""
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
        found.update(data)
    if unknown := sorted(set(found) - set(DEFAULTS)):
        raise ValueError(f"{CONFIG}: unknown key {', '.join(unknown)}")
    for key in ('records', 'subagents'):
        if not isinstance(found[key], bool):
            raise ValueError(f'{CONFIG}: {key} must be true or false')
    size = found['large_output_chars']
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ValueError(f'{CONFIG}: large_output_chars must be a positive integer')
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
    for line in text.splitlines():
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


def size_of(content: object) -> int:
    """Characters of a tool result: a string or Claude Code's list of text parts."""
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(str(part.get('text') or '')) for part in content if isinstance(part, dict))
    return 0


def call_text(tool: str, arguments: object) -> str:
    """What a tool call ran, in the words input_sources matches: a shell command as it is, else the tool and its file."""
    values = arguments if isinstance(arguments, dict) else {}
    command = values.get('command')
    if isinstance(command, str):
        return command
    path = next((values[key] for key in ('file_path', 'filePath', 'path', 'Path') if isinstance(values.get(key), str)), '')
    return f"{tool.lower().removesuffix('_file')} {path}".strip()


def codex_stream(text: str) -> tuple[list[int], list[Call]]:
    """(contexts, calls) of Codex's --json stream, which reports usage only for the whole turn."""
    calls: list[Call] = []
    for event in events(text):
        item = inner(event, 'item')
        if event.get('type') == 'item.completed' and item.get('type') == 'command_execution':
            calls.append((str(item.get('command') or ''), size_of(item.get('aggregated_output'))))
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
            calls.append((call_text(str(part.get('tool') or ''), state.get('input')), size_of(state.get('output'))))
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
            calls.append((call_text(str(step.get('tool_name') or ''), tool.get('parameters')),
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
    names: dict[str, str] = {}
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
            calls += [(names[part['tool_use_id']], size_of(part.get('content'))) for part in parts
                      if part.get('type') == 'tool_result' and part.get('tool_use_id') in names]
            continue
        if entry.get('type') != 'assistant':
            continue
        for part in parts:
            if part.get('type') == 'tool_use':
                names[str(part.get('id'))] = call_text(str(part.get('name') or ''), part.get('input'))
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


def input_details(calls: Iterable[Call], config: dict[str, Any]) -> dict[str, Any]:
    """Where the input came from: calls and characters per source, files read more than once, large outputs."""
    sources = {name: [re.compile(p) for p in patterns] for name, patterns in config['input_sources'].items()}
    found: dict[str, dict[str, int]] = {}
    reads: Counter[str] = Counter()
    large = largest = 0
    for text, size in calls:
        kind = next((name for name, patterns in sources.items() if any(p.search(text) for p in patterns)), 'other')
        entry = found.setdefault(kind, {'calls': 0, 'chars': 0})
        entry['calls'] += 1
        entry['chars'] += size or 0
        largest = max(largest, size or 0)
        large += (size or 0) > config['large_output_chars']
        if kind not in ('diff', 'search', 'tests'):
            reads.update(set(FILE.findall(text)))
    again = [(path, count) for path, count in reads.most_common() if count > 1]
    return {'input_sources': found, 'repeated_reads': sum(count - 1 for _, count in again),
            'repeated_files': [path for path, _ in again[:MOST_REPEATED]], 'large_outputs': large,
            'largest_output': largest}


def run_details(client: str, stdout: str, config: dict[str, Any], since: datetime | None = None) -> dict[str, Any]:
    """What the stream of one external run, and the session the client saved for it, say beyond the token totals."""
    contexts: list[int] = []
    calls: list[Call] = []
    if client == 'codex':
        contexts, calls = codex_stream(stdout)
    elif client == 'opencode':
        contexts, calls = opencode_stream(stdout)
    elif client == 'antigravity':
        contexts, calls = antigravity_stream(stdout)
    session = session_in(client, stdout) if client in ('claude', 'codex') else None
    saved = saved_session(client, session) if session else None
    if saved and client == 'codex':
        contexts = codex_rollout(saved, since)
    elif saved:
        transcript = claude_transcript(saved, since)
        contexts, calls = transcript['contexts'], transcript['calls']
    return {**context_fields(contexts, len(calls)), **input_details(calls, config)}


def context_fields(contexts: list[int], calls: int) -> dict[str, Any]:
    return {'requests': len(contexts) or calls + 1, 'requests_estimated': not contexts,
            'first_context': contexts[0] if contexts else None, 'max_context': max(contexts, default=None)}


def diff_size(repo: Path, start: str | None, head: str) -> dict[str, int] | None:
    """Files and lines the reviewed range changes; None without a start or when Git cannot say."""
    if not start:
        return None
    done = subprocess.run(['git', 'diff', '--numstat', start, head], cwd=repo, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True)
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
                    since: datetime | None = None, **fields: Any) -> str | None:
    """Record one run of an external client: its id, or None when records are off or it could not be written. A record
    never fails the run it describes: a problem is a line on stderr."""
    try:
        config = load_config(Path(repo))
        if not config['records']:
            return None
        used = used or {}
        run = uuid.uuid4().hex[:12]
        append(repo, {'run': run, 'at': stamp(), 'client': client, 'status': status, **fields,
                      **{name: used.get(key) for name, key in TOKENS.items()}, 'seconds': used.get('seconds'),
                      **run_details(client, stdout, config, since)})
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
    agent, cwd = str(data.get('agent_id') or ''), Path(str(data.get('cwd') or ROOT))
    config = load_config(ROOT)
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
    append(cwd if cwd.is_dir() else ROOT, {
        'run': agent, 'at': stamp(), 'client': 'claude', 'status': 'answered',
        'role': str(data.get('agent_type') or inner({'meta': meta}, 'meta').get('agentType') or 'subagent'),
        'task': inner({'meta': meta}, 'meta').get('description'), 'session': data.get('session_id'),
        **found, **context_fields(contexts, len(calls)), **input_details(calls, config)})


def read_records(repo: Path) -> list[dict[str, Any]]:
    """The records in the order they began, later lines of a run merged into its first."""
    try:
        text = records_path(repo).read_text(encoding='utf-8')
    except OSError:
        return []
    runs: dict[str, dict[str, Any]] = {}
    for row in events(text):
        if isinstance(row.get('run'), str):
            runs.setdefault(row['run'], {}).update(row)
    return list(runs.values())


def outcome(repo: Path, run: str, confirmed: int, rejected: int, fixups: int | None) -> None:
    if run not in {row['run'] for row in read_records(repo)}:
        raise SystemExit(f'run_usage: no recorded run {run}')
    append(repo, {'run': run, 'confirmed': confirmed, 'rejected': rejected,
                  **({'fixups': fixups} if fixups is not None else {})})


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
            f"{'~' if row.get('requests_estimated') else ''}{row.get('requests', '-')}",
            f"{short(row.get('first_context'))}/{short(row.get('max_context'))}", sources or '-', counts, after]))
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or '').split('\n\n')[0])
    parser.add_argument('--hook', action='store_true', help='Claude Code SubagentStop: JSON on stdin; always exits 0')
    sub = parser.add_subparsers(dest='command')
    show = sub.add_parser('report', help='the recorded runs')
    show.add_argument('--days', type=int, default=7)
    show.add_argument('--task', help='only runs whose task contains this text')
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
    if args.command == 'outcome':
        outcome(ROOT, args.run, args.confirmed, args.rejected, args.fixups)
        return 0
    parser.print_help()
    return 2


if __name__ == '__main__':
    sys.exit(main())
