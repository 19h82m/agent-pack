#!/usr/bin/env python3
"""How full the usage windows of Claude Code, Codex and Antigravity are and when each resets, as the clients report it
themselves. No model runs, so asking costs no quota.

  usage_windows.py [CLIENT ...] [--json] [--max PERCENT]

CLIENT is claude, codex or antigravity (default: all three). Every number is the USED percent; the reset is local time.
Exit 0; 1 when --max is given and a window is used to PERCENT or more; 2 when a client's windows could not be read (it
is never taken as free). Sources: `claude -p /usage`, `account/rateLimits/read` of `codex app-server`,
`agy usage --json`. Standard library only."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

TIMEOUT = 45
CLAUDE_LINE = re.compile(r'^Current (session|week)(?: \(([^)]*)\))?: (\d+(?:\.\d+)?)% used(.*)$', re.M)
CLAUDE_RESET = re.compile(r'resets (?:([A-Z][a-z]{2}) (\d{1,2}),? (?:at )?)?(\d{1,2})(?::(\d{2}))?([ap]m) \(([\w/+-]+)\)')
MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
MINUTES = {300: '5h', 10080: '7d'}


def window(name: str, scope: str, used: float, resets: datetime | None) -> dict[str, Any]:
    """scope: the models the window counts, '' for all of the client. resets_at is null when the client names none."""
    return {'window': name, 'scope': scope, 'used_percent': used,
            'resets_at': resets.astimezone().isoformat(timespec='seconds') if resets else None}


def claude_reset(text: str, now: datetime) -> datetime | None:
    """The time of "resets Dec 31, 12pm (Europe/Sofia)" or "resets 7:30pm (Europe/Sofia)": the next one after now."""
    found = CLAUDE_RESET.search(text)
    if not found:
        return None
    month, day, hour, minute, half, zone = found.groups()
    local = now.astimezone(ZoneInfo(zone))
    at = local.replace(hour=int(hour) % 12 + (12 if half == 'pm' else 0), minute=int(minute or 0), second=0, microsecond=0)
    if not month:
        return at if at > local else at + timedelta(days=1)
    at = at.replace(month=MONTHS.index(month) + 1, day=int(day))
    # No year is given: a date long past is one of the next year. One just past is a window that has reset.
    return at if at > local - timedelta(days=30) else at.replace(year=at.year + 1)


def parse_claude(text: str, now: datetime) -> list[dict[str, Any]]:
    lines = [line for line in text.splitlines() if line.startswith('Current ')]
    if unread := [line for line in lines if not CLAUDE_LINE.match(line)]:   # the window left out may be the full one
        raise ValueError(f'a window that cannot be read: {unread[0][:100]}')
    return [window('5h' if kind == 'session' else '7d', '' if scope in ('', 'all models') else scope, float(used),
                   claude_reset(rest, now)) for kind, scope, used, rest in CLAUDE_LINE.findall(text)]


def parse_codex(result: dict[str, Any]) -> list[dict[str, Any]]:
    limits = result.get('rateLimitsByLimitId') or {'codex': result['rateLimits']}
    return [window(MINUTES.get(part['windowDurationMins'], f"{part['windowDurationMins']}m"),
                   '' if name == 'codex' else limit.get('limitName') or name, part['usedPercent'],
                   datetime.fromtimestamp(part['resetsAt'], UTC) if part.get('resetsAt') else None)
            for name, limit in limits.items() for part in (limit.get('primary'), limit.get('secondary')) if part]


def parse_antigravity(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [window({'weekly': '7d'}.get(bucket['window'], bucket['window']), group['name'],
                   100 * (1 - bucket['remaining_fraction']),
                   datetime.fromisoformat(bucket['reset_time']) if bucket.get('reset_time') else None)
            for group in data['command']['data']['groups'] for bucket in group['buckets']]


def environment() -> dict[str, str]:
    """Without SSH_*: agy looks for its login elsewhere in an SSH session."""
    return {name: value for name, value in os.environ.items() if not name.startswith('SSH_')}


def output(argv: list[str], cwd: str) -> str:
    done = subprocess.run(argv, cwd=cwd, env=environment(), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=TIMEOUT)
    if done.returncode:
        raise ValueError(f'exit {done.returncode}: {(done.stderr or done.stdout).strip()[:200]}')
    return done.stdout


def read_claude(cwd: str) -> list[dict[str, Any]]:
    return parse_claude(output(['claude', '-p', '/usage'], cwd), datetime.now(UTC))


def read_antigravity(cwd: str) -> list[dict[str, Any]]:
    return parse_antigravity(json.loads(output(['agy', 'usage', '--json'], cwd)))


def read_codex(cwd: str) -> list[dict[str, Any]]:
    requests = ({'id': 1, 'method': 'initialize', 'params': {'clientInfo': {'name': 'usage_windows', 'version': '1'}}},
                {'method': 'initialized'}, {'id': 2, 'method': 'account/rateLimits/read'})
    with subprocess.Popen(['codex', 'app-server'], cwd=cwd, env=environment(), stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as process:
        timer = threading.Timer(TIMEOUT, process.kill)
        timer.start()
        try:
            assert process.stdin and process.stdout
            process.stdin.write(''.join(json.dumps(request) + '\n' for request in requests))
            process.stdin.flush()   # stays open: the server ends with its input
            for line in process.stdout:
                answer = json.loads(line)
                if answer.get('id') == 2:
                    if 'result' not in answer:
                        raise ValueError(str(answer.get('error'))[:200])
                    return parse_codex(answer['result'])
            raise ValueError('codex app-server gave no answer')
        finally:
            timer.cancel()
            process.kill()


READERS: dict[str, Callable[[str], list[dict[str, Any]]]] = {
    'claude': read_claude, 'codex': read_codex, 'antigravity': read_antigravity}


def read(client: str) -> dict[str, Any]:
    """{'client', 'windows', 'error'}: error is null, or why the windows are unknown (windows is then empty)."""
    try:
        with tempfile.TemporaryDirectory() as empty:   # no project settings, hooks or MCP servers
            windows = READERS[client](empty)
        if not windows:
            raise ValueError('the answer names no window (another format?)')
        return {'client': client, 'windows': windows, 'error': None}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired) as error:
        return {'client': client, 'windows': [], 'error': f'{type(error).__name__}: {error}'}


def refusal(found: dict[str, Any], cap: float) -> str | None:
    """Why no new work may start on this client, None when it may."""
    if found['error']:
        return f"{found['client']}: usage windows unknown ({found['error']})"
    for row in found['windows']:
        if row['used_percent'] >= cap:
            return (f"{found['client']}: {label(row)} is {row['used_percent']:.4g}% used, the cap is {cap:g}%; "
                    f"resets {row['resets_at'] or 'at an unknown time'}")
    return None


def label(row: dict[str, Any]) -> str:
    return row['window'] + (f" ({row['scope']})" if row['scope'] else '')


def percent(text: str) -> float:
    value = float(text)
    if not 0 < value <= 100:
        raise argparse.ArgumentTypeError('a number above 0, up to 100')
    return value


def main(argv: list[str] | None = None) -> int:
    top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    top.add_argument('clients', nargs='*', metavar='CLIENT')
    top.add_argument('--json', action='store_true')
    top.add_argument('--max', type=percent, metavar='PERCENT')
    args = top.parse_args(argv)
    if unknown := sorted(set(args.clients) - set(READERS)):
        top.error(f"unknown client {', '.join(unknown)}: {', '.join(READERS)}")
    with ThreadPoolExecutor() as pool:
        found = list(pool.map(read, args.clients or READERS))
    if args.json:
        print(json.dumps(found, indent=1))
    else:
        print(f"{'client':12} {'window':28} {'used':>6}  resets")
        for one in found:
            for row in one['windows']:
                print(f"{one['client']:12} {label(row):28} {round(row['used_percent'], 1):5g}%  {row['resets_at'] or '-'}")
            if one['error']:
                print(f"{one['client']:12} unknown: {one['error']}")
    if args.max is not None:
        for one in found:
            if why := refusal(one, args.max):
                print(f'usage_windows: {why}', file=sys.stderr)
    if any(one['error'] for one in found):
        return 2
    return int(args.max is not None and any(refusal(one, args.max) for one in found))


if __name__ == '__main__':
    sys.exit(main())
