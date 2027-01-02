"""Run Claude Code, Codex, Antigravity and OpenCode for /ap-cross-check (scripts/cross_check.py): argument lists only (never a shell), a filtered
environment, a timeout that kills the whole process group, and private logs with likely secrets masked."""
import codecs
import contextlib
import json
import os
import re
import selectors
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from redact import redact
from sync_backups import atomic_bytes

AUTH = re.compile(r'(?i)not logged in|please (?:run )?\S*\s*login|log in to|unauthori[sz]ed|authentication (?:failed|required)'
                  r'|invalid api key|\b401\b')
# A model the account or provider does not offer, such as Codex's default model with a ChatGPT account.
# OpenCode says ProviderModelNotFoundError, "Model not found" or (2.3.2, provider.no-route) "Model unavailable";
# Claude Code 2.1 "There's an issue with the selected model" and [claude-code:unrecognized_model].
# scripts/fixtures/client-output/ has the real texts.
MODEL = re.compile(r'(?i)model_not_found|model ?not ?found|invalid model selection|model is not supported'
                   r'|(?:unknown|unsupported|invalid|unrecognized)[ _]model|model unavailable'
                   r'|issue with the selected model')
# A session to continue that the client no longer has: Claude Code 2.1 "No conversation found with session ID", Codex
# 0.172 "no rollout found for thread id", agy 1.5 'conversation "ID" not found' (scripts/fixtures/client-output/).
NO_SESSION = re.compile(r'(?i)no conversation found|no rollout found|conversation "[^"\n]*" not found')
# OpenCode 2.5.1 continues a session only while the folder it started in exists: "Location not found: <folder>".
OPENCODE_NO_LOCATION = re.compile(r'(?i)location not found: /')
# The length of one step's text, and the colour codes to leave out.
ACTION_TEXT = 300
ANSI = re.compile(r'\x1b\[[0-9;]*m')
# The reasoning effort each client takes: Claude Code's and agy's --effort and Codex's model_reasoning_effort. OpenCode's
# effort is a variant of its model (provider/model#variant), which depends on the model, so only its form is checked.
EFFORTS = {'claude': ('low', 'medium', 'high', 'xhigh', 'max'), 'codex': ('minimal', 'low', 'medium', 'high', 'xhigh'),
           'antigravity': ('low', 'medium', 'high', 'xhigh', 'max')}
VARIANT = re.compile(r'[a-z0-9][a-z0-9-]{0,19}')
# A usage or rate limit of the account: the run can work after the limit resets, so the run waits for that instead of
# failing. Only the end of the output is searched, where a client reports why it stopped (for Codex its error events),
# so an agent's own text about rate limiting does not count.
LIMIT = re.compile(r'(?i)usage limit|hit your (?:usage )?limit|limit reached|usage_limit_reached|rate_limit_error'
                   r'|rate limit (?:reached|exceeded)|429 too many requests|insufficient_quota|quota exceeded'
                   r'|exhausted your quota|quota reached|resource_exhausted')
# How long a run waits when a client reports a limit without saying when it resets and the settings do not
# say (limit_wait_seconds of config/cross-check.json).
LIMIT_WAIT = 1800
UNITS = {'d': 86400, 'h': 3600, 'm': 60, 's': 1}


def effort_error(name: str, model: str | None, effort: object) -> str | None:
    """Why a run of that client and model cannot take that effort, or None."""
    if effort is None:
        return None
    if not isinstance(effort, str):
        return 'an effort is a name such as "high", or null for the client\'s default'
    if name == 'opencode':
        if not model or model == AUTO_FREE:
            return 'OpenCode takes an effort only with a named model (it becomes provider/model#effort)'
        if '#' in model:
            return f'{model} already names a variant after #'
        return None if VARIANT.fullmatch(effort) else 'an OpenCode variant is lowercase letters, digits and -'
    return None if effort in EFFORTS.get(name, ()) else f'{name} takes {", ".join(EFFORTS.get(name, ()))}'


def dict_of(value: object) -> dict[str, Any]:
    """value when it is an object, else {}."""
    return value if isinstance(value, dict) else {}


def json_event(line: str) -> dict[str, Any]:
    """A line of a client's JSON output as an object, {} for any other line."""
    try:
        event = json.loads(line)
    except ValueError:
        return {}
    return event if isinstance(event, dict) else {}


def limit_reset(text: str, now: datetime | None = None) -> int | None:
    """Seconds until the limit a client reported resets, or None when its message does not say. Reads the forms Claude
    Code, Codex and agy print: an epoch after "|", resets_in_seconds or resets_at, "try again in 2 hours 13 minutes",
    agy's "Resets in 11h51m56s" and
    "resets 3pm (Europe/Sofia)" or "try again at 3:07 PM" (the next such time, in the named zone or the local one)."""
    now = now or datetime.now(UTC)
    found = re.search(r'\|(\d{10})\b|"?resets?_at"?\s*[:=]\s*(\d{10})', text)
    if found:
        return max(0, int(found.group(1) or found.group(2)) - int(now.timestamp()))
    found = re.search(r'"?resets?_in_seconds"?\s*[:=]\s*(\d+)', text)
    if found:
        return int(found.group(1))
    found = re.search(r'(?i)(?:try again|resets?) in ((?:[\s,]*(?:and\s+)?\d+\s*(?:days?|d|hours?|hrs?|h|minutes?|mins?|m'
                      r'|seconds?|secs?|s)(?![a-z]))+)', text)
    if found:
        return sum(int(n) * UNITS[unit[0].lower()]
                   for n, unit in re.findall(r'(\d+)\s*([a-zA-Z]+)', found.group(1)))
    found = re.search(r'(?i)(?:resets?|try again)(?: at)? (\d{1,2})(?::(\d{2}))?\s*([ap]\.?m\.?)?(?:\s*\(([\w/+-]+)\))?',
                      text)
    if found and (found.group(2) or found.group(3)):
        hour, minute = int(found.group(1)) % 12 if found.group(3) else int(found.group(1)), int(found.group(2) or 0)
        hour += 12 if (found.group(3) or '').lower().startswith('p') else 0
        try:
            from zoneinfo import ZoneInfo
            zone = ZoneInfo(found.group(4)) if found.group(4) else None
        except (ImportError, ValueError, KeyError):
            zone = None
        local = now.astimezone(zone) if zone else now.astimezone()
        if hour > 23 or minute > 59:
            return None
        reset = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if reset <= local:
            reset += timedelta(days=1)
        return int((reset - local).total_seconds())
    return None


@dataclass
class Result:
    argv: list
    code: int | None
    error: str | None  # None, missing_cli, auth, model, limit, timeout, stdin or nonzero
    stdout: str
    stderr: str
    # With error "limit": seconds until the limit resets, when the client said.
    reset: int | None = None
    # Seconds from now until the run may try again, when launch() took the time of later attempts off (auto-free).
    wait: int | None = None
    # OpenCode with auto-free: the free model of the last attempt, and each one skipped before it with why.
    model: str | None = None
    skipped: list = field(default_factory=list)
    # The log of this attempt (run() sets it).
    log: str | None = None
    # When this attempt began, and (from cross_check_launch.launch) every attempt of the run with what each one used.
    began: datetime | None = None
    attempts: list = field(default_factory=list)

    def summary(self) -> str:
        if self.error == 'missing_cli':
            return f'{self.argv[0]} is not installed or not on PATH'
        if self.argv[1:] == ['models']:
            said = (self.stderr.strip() or self.stdout.strip()).splitlines()[-1:] or ['no output']
            how = '' if self.error != 'nonzero' else ' could not start' if self.code is None else f' exited {self.code}'
            return f'opencode models{how}: {said[0][:300]}'
        if self.error == 'timeout':
            return f'{self.argv[0]} timed out'
        if self.error == 'stdin':
            return f'{self.argv[0]} closed stdin before receiving the full prompt'
        if self.error == 'limit':
            when = (f'; it resets in about {self.reset // 3600} h {self.reset % 3600 // 60} min'
                    if self.reset is not None else '; it did not say when it resets')
            return f'{self.argv[0]} hit a usage or rate limit{when}'
        if self.argv[0] == 'agy' and (why := antigravity_result(self.stdout).get('error')):
            return f'agy exited {self.code}: {str(why)[:300]}'
        if self.argv[0] == 'opencode' and (found := opencode_errors(self.stdout)):
            return f'opencode exited {self.code}: {found[-1][:300]}'
        tail = (self.stderr.strip() or self.stdout.strip()).splitlines()[-1:] or ['no output']
        # The last line of a client's JSON output says it as a step.
        return f"{self.argv[0]} exited {self.code}: {(activity(self.argv[0], 'stdout', tail[0]) or tail[0])[:300]}"


# The token counts of a Claude Code result: their names in `usage` and in each model of `modelUsage`.
CLAUDE_MODEL_USAGE = {'input_tokens': 'inputTokens', 'output_tokens': 'outputTokens',
                      'cache_read_input_tokens': 'cacheReadInputTokens',
                      'cache_creation_input_tokens': 'cacheCreationInputTokens'}


def claude_result(stdout: str) -> dict[str, Any] | None:
    """Claude Code's result object: its whole JSON output, or with stream-json the last line of type "result"."""
    try:
        data = json.loads(stdout)
        return data if isinstance(data, dict) else None
    except ValueError:
        pass
    for line in reversed(stdout.splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get('type') == 'result':
            return data
    return None


def claude_usage(data: dict[str, Any]) -> dict[str, int]:
    """The tokens of a Claude Code result by the names of its `usage`. A headless /code-review works in a subagent and
    reports zeros there (and no turns): its counts are then the sums of modelUsage."""
    usage = dict_of(data.get('usage'))
    found = {key: usage[key] for key in CLAUDE_MODEL_USAGE if isinstance(usage.get(key), int)}
    if any(found.values()):
        return found
    models = [dict_of(model) for model in dict_of(data.get('modelUsage')).values()]
    summed = {key: sum(model.get(name) or 0 for model in models) for key, name in CLAUDE_MODEL_USAGE.items()}
    return summed if any(summed.values()) else found


def session_id(cli: str, stdout: str) -> str | None:
    """The id of the session a run worked in, from its JSON output, to continue that session in the next round; None
    when the output does not name one. Claude Code's result has session_id, Codex's --json starts with thread.started
    (thread_id), OpenCode's events carry sessionID and agy's result conversation_id (scripts/fixtures/client-output/
    *-session.json)."""
    if cli == 'claude':
        found = (claude_result(stdout) or {}).get('session_id')
    elif cli == 'agy':
        found = antigravity_result(stdout).get('conversation_id')
    else:
        key = 'thread_id' if cli == 'codex' else 'sessionID'
        found = next((event[key] for event in map(json_event, stdout.splitlines()) if event.get(key)), None)
    return found if isinstance(found, str) and found else None


def reported_model(result: Result) -> str | None:
    """The model a run really used, where its client says so, else None: Claude Code's JSON result names each model in
    modelUsage, agy's init event its model, and Codex writes turn_context events with the model to the rollout file of
    its thread under $CODEX_HOME/sessions (default ~/.codex); OpenCode's events name none
    (scripts/fixtures/client-output/*-session.json)."""
    cli, out = result.argv[0], result.stdout
    if cli == 'claude':
        found = (claude_result(out) or {}).get('modelUsage')
        return ', '.join(sorted(found)) if isinstance(found, dict) and found else None
    if cli == 'agy':
        found = next((event.get('init') for event in map(json_event, out.splitlines()) if event.get('event') == 'init'),
                     None)
        model = found.get('model') if isinstance(found, dict) else None
        return model if isinstance(model, str) and model else None
    if cli == 'codex' and (thread := session_id('codex', out)) and re.fullmatch(r'[\w-]+', thread):
        home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
        model = None
        for path in sorted((home / 'sessions').glob(f'*/*/*/rollout-*-{thread}.jsonl'))[-1:]:
            with contextlib.suppress(OSError):
                for event in map(json_event, path.read_text(encoding='utf-8', errors='replace').splitlines()):
                    payload = event.get('payload')
                    if event.get('type') == 'turn_context' and isinstance(payload, dict) and payload.get('model'):
                        model = str(payload['model'])
        return model
    return None


def unreported_why(result: Result) -> str | None:
    """Why a run cannot name its model, else None: Codex with --ephemeral writes no rollout file, the only place it
    names the model (its --json events do not; checked with codex-cli 0.174.0)."""
    return 'ephemeral Codex run' if result.argv[:1] == ['codex'] and '--ephemeral' in result.argv else None


def reported_text(used: dict[str, Any] | None) -> str:
    """The reported model for a result header: the model, 'unknown (why)' when the run could not name it, else
    'unknown'."""
    used = used or {}
    why = used.get('model_unknown')
    return used.get('model') or (f'unknown ({why})' if why else 'unknown')


def model_mismatch(requested: str | None, reported: str | None) -> str | None:
    """A warning when the reported model does not name the requested one (an alias such as opus names part of it), else
    None; nothing to compare without a report or with OpenCode's auto-free."""
    if not reported or not requested or requested == AUTO_FREE or requested.lower() in reported.lower():
        return None
    return f'reported model {reported}, not {requested}'


def session_lost(result: Result) -> bool:
    """Whether a run that continued a session failed because the client no longer has it: from stderr and the client's
    own error events or result, never from the agent's work in the stream (a file it read may quote these words)."""
    cli, out = result.argv[0], result.stdout
    said = ('\n'.join(codex_errors(out)) if cli == 'codex' else str(antigravity_result(out).get('error') or '')
            if cli == 'agy' else '\n'.join(opencode_errors(out)) if cli == 'opencode' else '')
    found = result.stderr[-2000:] + '\n' + said
    return result.error == 'nonzero' and bool(NO_SESSION.search(found)
                                              or cli == 'opencode' and OPENCODE_NO_LOCATION.search(said))


def antigravity_result(stdout: str) -> dict[str, Any]:
    """The result object of agy's stream-json output, {} without one."""
    for line in reversed(stdout.splitlines()):
        event = json_event(line)
        if event.get('event') == 'result' and isinstance(event.get('result'), dict):
            return event['result']
    return {}


def action_time(value: object) -> str | None:
    """When an event happened; Claude Code gives an ISO time."""
    return f'{value[:19]}Z' if isinstance(value, str) and value else None


def short_text(value: object) -> str:
    return ' '.join(str(value).split())[:ACTION_TEXT]


def tool_target(given: dict[str, Any]) -> str:
    """The file, command or pattern a tool call works on."""
    return short_text(given.get('file_path') or given.get('filePath') or given.get('command') or given.get('pattern')
                      or given.get('path') or '')


def claude_actions(event: dict[str, Any]) -> list[dict[str, str]]:
    """The steps in one line of Claude Code's stream-json: the tools it calls, what it says, a tool that failed, the end."""
    if event.get('type') == 'result':
        return [{'kind': 'finished', 'text': short_text(event.get('subtype') or '')}]
    found = []
    content = (event.get('message') or {}).get('content') if event.get('type') in ('assistant', 'user') else None
    for item in content if isinstance(content, list) else []:
        if not isinstance(item, dict):
            continue
        if item.get('type') == 'tool_use':
            found.append({'kind': 'tool', 'tool': str(item.get('name')), 'target': tool_target(item.get('input') or {})})
        elif item.get('type') == 'text' and str(item.get('text', '')).strip():
            found.append({'kind': 'says', 'text': short_text(item['text'])})
        elif item.get('type') == 'tool_result' and item.get('is_error'):
            found.append({'kind': 'failed', 'text': short_text(item.get('content') or '')})
    return found


def codex_actions(event: dict[str, Any]) -> list[dict[str, str]]:
    """The steps in one line of Codex's --json: a command when it starts and if it fails, the files it changed, what it
    says, the end of its turn or an error."""
    kind = event.get('type')
    item: dict[str, Any] = dict_of(event.get('item'))
    if kind == 'turn.completed':
        return [{'kind': 'finished', 'text': 'completed'}]
    if kind in ('turn.failed', 'error'):
        error: dict[str, Any] = dict_of(event.get('error'))
        return [{'kind': 'failed', 'text': short_text(event.get('message') or error.get('message') or '')}]
    if kind == 'item.started' and item.get('type') == 'command_execution':
        return [{'kind': 'tool', 'tool': 'shell', 'target': short_text(item.get('command') or '')}]
    if kind != 'item.completed':
        return []
    if item.get('type') == 'agent_message':
        return [{'kind': 'says', 'text': short_text(item.get('text') or '')}]
    if item.get('type') == 'command_execution' and item.get('status') == 'failed':
        return [{'kind': 'failed', 'text': short_text(f"exit {item.get('exit_code')}: {item.get('aggregated_output') or ''}")}]
    if item.get('type') == 'file_change':
        return [{'kind': 'tool', 'tool': str(change.get('kind')), 'target': short_text(change.get('path') or '')}
                for change in item.get('changes') or [] if isinstance(change, dict)]
    return []


def error_message(error: object) -> str:
    """The message of an OpenCode error: a string, or an object with "message" or "data.message"."""
    if isinstance(error, dict):
        data: dict[str, Any] = dict_of(error.get('data'))
        return str(error.get('message') or data.get('message') or error.get('name') or '')
    return str(error or '')


def opencode_actions(event: dict[str, Any]) -> list[dict[str, str]]:
    """The steps in one line of OpenCode's --format json: its tool calls, what it says, an error."""
    part: dict[str, Any] = dict_of(event.get('part'))
    kind = event.get('type')
    if kind == 'error':
        return [{'kind': 'failed', 'text': short_text(error_message(event.get('error')))}]
    if kind == 'text' and str(part.get('text', '')).strip():
        return [{'kind': 'says', 'text': short_text(part['text'])}]
    if kind != 'tool_use':
        return []
    state: dict[str, Any] = dict_of(part.get('state'))
    found = [{'kind': 'tool', 'tool': str(part.get('tool')), 'target': tool_target(state.get('input') or {})}]
    if state.get('status') == 'error':
        found.append({'kind': 'failed', 'text': short_text(state.get('error') or '')})
    return found


def actions(client: str, line: str) -> list[dict[str, str]]:
    """One line of an agent's output as its steps: {"kind": "tool" (with "tool", "target"), "says", "failed", "finished"
    or "line" (with "text")}, each with "at" where the client gives a time. Lines that are not a client's JSON events,
    such as the progress of Codex's read-only runs, are "line" as they are."""
    line = ANSI.sub('', line).strip()
    if not line:
        return []
    parse = {'claude': claude_actions, 'codex': codex_actions, 'opencode': opencode_actions}.get(client)
    if parse is None:
        return [{'kind': 'line', 'text': line[:ACTION_TEXT]}]
    try:
        event = json.loads(line)
    except ValueError:
        return [{'kind': 'line', 'text': line[:ACTION_TEXT]}]
    if not isinstance(event, dict):
        return []
    at = action_time(event.get('timestamp'))
    return [{**found, 'at': at} if at else found for found in parse(event)]


def codex_errors(stdout: str) -> list[str]:
    """The messages of the "error" and "turn.failed" events of Codex's --json output, in order."""
    found = []
    for event in map(json_event, stdout.splitlines()):
        if event.get('type') in ('turn.failed', 'error'):
            error: dict[str, Any] = dict_of(event.get('error'))
            message = event.get('message') or error.get('message')
            if message:
                found.append(str(message))
    return found


def opencode_errors(stdout: str) -> list[str]:
    """The messages of the "error" events of OpenCode's --format json output, in order."""
    return [message for event in map(json_event, stdout.splitlines()) if event.get('type') == 'error'
            and (message := error_message(event.get('error')))]


def opencode_text(stdout: str) -> str:
    """OpenCode's final message: the text of its last step that said something (a step starts with "step_start"), without
    tools and reasoning. Earlier steps' text, such as "let me read the file", is left out."""
    steps: list[list[str]] = []
    current: list[str] = []
    for event in map(json_event, stdout.splitlines()):
        part: dict[str, Any] = dict_of(event.get('part'))
        if event.get('type') == 'step_start':
            current = []
            steps.append(current)
        elif event.get('type') == 'text' and isinstance(part.get('text'), str):
            if not steps:
                steps.append(current)
            current.append(part['text'])
    said = [''.join(step) for step in steps if ''.join(step).strip()]
    return said[-1] if said else ''


def action_text(action: dict[str, str]) -> str:
    if action['kind'] == 'tool':
        return f"{action['tool']}: {action['target']}".rstrip(': ')
    label = {'says': 'says: ', 'failed': 'failed: ', 'finished': 'finished: '}.get(action['kind'], '')
    return f"{label}{action['text']}".strip()


def activity(client: str, stream: str, line: str) -> str | None:
    """One line of a running agent's output as a person reads it, or None for noise."""
    return '; '.join(action_text(action) for action in actions(client, line)) or None


def opencode_steps(stdout: str) -> list[dict[str, Any]]:
    """The "step_finish" parts of OpenCode's --format json output: each has the step's tokens and its cost."""
    return [event['part'] for event in map(json_event, stdout.splitlines())
            if event.get('type') == 'step_finish' and isinstance(event.get('part'), dict)]


def usage(result: Result) -> dict[str, Any] | None:
    """What a run used, where its client says so: Claude's JSON result gives the cost in USD and the tokens; OpenCode's
    --format json both per step, in "step_finish"; Codex gives tokens, in "turn.completed" with --json and otherwise as
    "tokens used" and a count on stderr. None when it says nothing."""
    if result.argv[0] == 'claude':
        data = claude_result(result.stdout)
        if not isinstance(data, dict) or not isinstance(data.get('usage'), dict):
            return None
        return {'cost_usd': data.get('total_cost_usd'), 'tokens': sum(claude_usage(data).values())}
    if result.argv[0] == 'agy':
        counts = antigravity_result(result.stdout).get('usage')
        # total_tokens leaves out what was read from the cache (seen in a real run).
        return {'cost_usd': None, 'tokens': (counts.get('total_tokens') or 0) + (counts.get('cache_read_tokens') or 0)
                } if isinstance(counts, dict) else None
    if result.argv[0] == 'opencode':
        steps = opencode_steps(result.stdout)
        if not steps:
            return None
        used = [dict_of(step.get('tokens')) for step in steps]
        return {'cost_usd': round(sum(step.get('cost') or 0 for step in steps), 6),
                'tokens': sum((t.get('input') or 0) + (t.get('output') or 0) + (t.get('reasoning') or 0)
                              + ((t.get('cache') or {}).get('read') or 0) + ((t.get('cache') or {}).get('write') or 0)
                              for t in used)}
    if result.argv[0] == 'codex':
        turns = [event.get('usage') or {} for event in map(json_event, result.stdout.splitlines())
                 if event.get('type') == 'turn.completed']
        if turns:
            return {'cost_usd': None, 'tokens': sum((t.get('input_tokens') or 0) + (t.get('output_tokens') or 0) for t in turns)}
        found = re.findall(r'^tokens used\s*\n\s*([\d,]+)\s*$', result.stderr, re.M)
        return {'cost_usd': None, 'tokens': int(found[-1].replace(',', ''))} if found else None
    return None


def environment(allowlist: Iterable[str]) -> dict[str, str]:
    """Only the listed variables; tokens, cloud credentials and database URLs stay out unless listed."""
    return {name: os.environ[name] for name in allowlist if name in os.environ}


def stream(process: subprocess.Popen[bytes], stdin_text: str | None, timeout: float) -> tuple[str, str, bool, bool]:
    """communicate() with a timeout that kills the process group. Returns (stdout, stderr, timed out, stdin failed)."""
    assert process.stdout and process.stderr  # started with both piped
    stdin_failed = False
    feeder: threading.Thread | None = None
    if stdin_text is not None:
        def feed() -> None:
            nonlocal stdin_failed
            try:
                assert process.stdin  # started with stdin piped when there is text
                process.stdin.write(stdin_text.encode())
                process.stdin.flush()
                process.stdin.close()
            except (BrokenPipeError, OSError):
                stdin_failed = True
            finally:
                with contextlib.suppress(BrokenPipeError, OSError):
                    assert process.stdin
                    process.stdin.close()
        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
    selector = selectors.DefaultSelector()
    names = {process.stdout.fileno(): 'stdout', process.stderr.fileno(): 'stderr'}
    for pipe in (process.stdout, process.stderr):
        selector.register(pipe, selectors.EVENT_READ)
    decoders = {name: codecs.getincrementaldecoder('utf-8')(errors='replace') for name in names.values()}
    chunks: dict[str, list[str]] = {'stdout': [], 'stderr': []}
    deadline, timed_out = time.monotonic() + timeout, False
    while selector.get_map():
        left = deadline - time.monotonic()
        if left <= 0 and not timed_out:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            timed_out, deadline = True, time.monotonic() + 10
            continue
        if left <= 0:
            break
        for key, _ in selector.select(min(left, 1)):
            data = os.read(key.fd, 65536)
            name = names[key.fd]
            if not data:
                selector.unregister(key.fileobj)
                chunks[name].append(decoders[name].decode(b'', final=True))
                continue
            chunks[name].append(decoders[name].decode(data))
    try:
        process.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        if not timed_out:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            timed_out = True
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=10)
    if feeder is not None:
        feeder.join(timeout=max(0.0, deadline - time.monotonic()))
        if feeder.is_alive():
            if not timed_out:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                timed_out = True
            feeder.join(timeout=1)
    selector.close()
    for pipe in (process.stdout, process.stderr):
        pipe.close()
    return ''.join(chunks['stdout']), ''.join(chunks['stderr']), timed_out, stdin_failed


@contextlib.contextmanager
def stopped_by_sigterm() -> Iterator[None]:
    """SIGTERM or SIGHUP ends the block as Ctrl-C does, so that its client is stopped and its copy removed. A SIGHUP
    already ignored (such as under nohup) stays ignored, and after the first signal SIGINT, SIGTERM and SIGHUP are
    ignored so a second one cannot cut the clean-up short."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    candidates: list[signal.Signals] = [signal.SIGINT, signal.SIGTERM]
    if hasattr(signal, 'SIGHUP'):
        candidates.append(signal.SIGHUP)
    previous: dict[signal.Signals, Any] = {}
    for sig in candidates:
        handler = signal.getsignal(sig)
        if handler != signal.SIG_IGN:
            previous[sig] = handler
    handled = tuple(previous)
    previous_sigint = previous.get(signal.SIGINT)

    def ignore_interrupts() -> None:
        for sig in handled:
            signal.signal(sig, signal.SIG_IGN)

    def interrupted(signum: int, frame: Any) -> None:
        ignore_interrupts()   # a second signal must not cut the clean-up short
        raise KeyboardInterrupt

    def sigint(signum: int, frame: Any) -> None:
        if callable(previous_sigint):
            # Ignore interrupts while unwinding if the previous handler raises; restore them if it returns normally.
            ignore_interrupts()
            previous_sigint(signum, frame)
            for sig in handled:
                signal.signal(sig, sigint if sig is signal.SIGINT else interrupted)
            return
        ignore_interrupts()
        raise KeyboardInterrupt

    try:
        for sig in handled:
            signal.signal(sig, sigint if sig is signal.SIGINT else interrupted)
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def run(argv: Sequence[str], *, cwd: str | Path, env_allowlist: Iterable[str], timeout: float, log_path: str | Path,
        stdin_text: str | None = None, on_start: Callable[[int], object] | None = None,
        env_extra: dict[str, str] | None = None) -> Result:
    """Run argv to completion; on_start(pid) gets the process ID, which is also its process group. env_extra sets
    variables of the run itself (such as OpenCode's settings), over the allowlisted ones."""
    env = {**environment(env_allowlist), **(env_extra or {}), 'AGENT_PACK_CONTEXT_HEADLESS': '1'}
    executable = shutil.which(argv[0], path=env.get('PATH'))
    if executable is None:
        result = Result(list(argv), None, 'missing_cli', '', '')
    else:
        command = [executable, *argv[1:]]
        process = subprocess.Popen(command, cwd=cwd, env=env, start_new_session=True,
                                   stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            if on_start:
                on_start(process.pid)
            out, err, timed_out, stdin_failed = stream(process, stdin_text, timeout)
        except BaseException:   # Ctrl-C, SIGTERM or SIGHUP of the caller: a session of its own would work on without it
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            raise
        error, reset = classify(argv[0], process.returncode, out, err, timed_out, stdin_failed)
        result = Result(list(argv), process.returncode, error, out, err, reset)
    result.log = str(log_path)
    log = (f'$ {shlex.join(result.argv)}\ncwd: {cwd}\n'
           f'exit: {result.code}  error: {result.error}\n'
           f'--- stdout ---\n{redact(result.stdout)}\n--- stderr ---\n{redact(result.stderr)}\n')
    atomic_bytes(Path(log_path), log.encode(), 0o600)
    return result


def classify(cli: str, code: int | None, out: str, err: str, timed_out: bool = False,
             stdin_error: bool = False) -> tuple[str | None, int | None]:
    """Why a client run failed, from its exit code and output: (error, reset seconds). error is None, timeout, stdin,
    auth, model, limit or nonzero; reset is set only for a limit whose reset time the client gave. scripts/fixtures/
    client-output/ holds real outputs of each client to test this against."""
    said, failed = out, code != 0
    if cli == 'agy':
        # agy exits 0 after an error it reports in its result; the rest of its stream is the agent's work.
        answer = antigravity_result(out)
        said, failed = str(answer.get('error') or ''), failed or answer.get('status') != 'SUCCESS'
    elif cli == 'codex':
        # Codex's --json stream carries the agent's own work too (command output such as a line numbered 401),
        # so only its error events say why it stopped; without one, the end of the stream.
        said = '\n'.join(codex_errors(out)) or out[-2000:]
    elif cli == 'opencode':
        # Its stream carries the agent's work too; an "error" event says why it stopped, also when it exits 0.
        errors = opencode_errors(out)
        said, failed = '\n'.join(errors), failed or bool(errors)
    tail = (said[-2000:] + '\n' + err[-2000:])
    error = ('timeout' if timed_out else 'stdin' if not failed and stdin_error else None if not failed
             else 'auth' if AUTH.search(err + '\n' + said)
             else 'model' if MODEL.search(err + '\n' + said)
             else 'limit' if LIMIT.search(tail) else 'nonzero')
    return error, (limit_reset(tail) if error == 'limit' else None)


def claude_intake(model: str | None = None, effort: str | None = None, output: str = 'text',
                  session: str | None = None) -> list[str]:
    """Headless Claude Code that may only read the repository; its final message is on
    stdout. output 'json': that message is the "result" of one JSON object, which also gives the usage and the turns.
    session: continue that session (--resume, in the same folder) with the same tools and permission mode."""
    return ['claude', '-p', *(['--resume', session] if session else []), '--permission-mode', 'dontAsk',
            '--output-format', output, *(['--model', model] if model else []), *(['--effort', effort] if effort else []),
            '--allowedTools', 'Read', 'Glob', 'Grep']


# The agent an Antigravity run uses. Its only tool for files is read_file: no shell, no writing, no web, no MCP calls, no
# delegation. Its file is written into the folder agy starts in.
ANTIGRAVITY_AGENT = 'cross-check-reader'
ANTIGRAVITY_AGENT_FILE = f"""---
name: {ANTIGRAVITY_AGENT}
description: Reads the files of one folder and answers
mainAgent: true
subagent: false
inheritMcp: false
tools: [read_file]
---

You read files and answer. You never change anything.
"""
# Refused also when a tool for it were there. agy runs the hooks and starts the MCP servers of the folder it starts in,
# trusted or not and despite these rules, so it must never start in the checked worktree.
ANTIGRAVITY_DENY = ('write_file(*)', 'command(*)', 'mcp(*)', 'read_url(*)', 'execute_url(*)', 'unsandboxed(*)')


def antigravity_exec(worktree: str | Path, model: str | None = None, effort: str | None = None,
                     session: str | None = None) -> list[str]:
    """Antigravity's CLI as a reader of worktree, to be started in an empty folder that holds only ANTIGRAVITY_AGENT_FILE;
    the prompt comes on stdin as antigravity_message(). Reads outside worktree are refused: request-review cannot ask
    without a person, and the mode is not auto, which would allow them. session: continue that conversation
    (--conversation) with the same agent and settings; agy 1.5.25 then reports the same agent, permission mode and
    tools as a new one."""
    settings = {'agentMode': 'accept-edits', 'toolPermission': 'request-review',
                'permissions': {'allow': [f'read_file({worktree})'], 'deny': list(ANTIGRAVITY_DENY)}}
    return ['agy', *(['--conversation', session] if session else []), '--agent', ANTIGRAVITY_AGENT, '--print=', '--input-format', 'stream-json', '--output-format', 'stream-json',
            '--settings', json.dumps(settings), *(['--model', model] if model else []),
            *(['--effort', effort] if effort else [])]


def antigravity_message(text: str) -> str:
    return json.dumps({'event': 'user', 'message': {'role': 'user', 'content': text}}) + '\n'


def codex_effort(effort: str | None) -> list[str]:
    """Codex's reasoning effort as a configuration override; none for its default."""
    return ['-c', f'model_reasoning_effort={effort}'] if effort else []


def codex_exec(cwd: str | Path, output: str | Path, schema: str | Path | None = None, model: str | None = None,
               effort: str | None = None, session: str | None = None, keep: bool = False) -> list[str]:
    """Codex in its read-only sandbox; the final message is written to output, the prompt comes on stdin. --ignore-rules
    keeps execpolicy .rules files out: an "allow" rule, the user's in ~/.codex/rules or one the repository carries in
    .codex/rules, runs its command outside the sandbox. MCP servers also run outside the sandbox, so none may start:
    --ignore-user-config leaves out those of ~/.codex/config.toml (and the rest of that file; the login stays) and
    features.apps=false the built-in codex_apps server. `-c mcp_servers={}` does not do it: Codex 0.172 merges an empty
    table into the user's. --json prints each step and the usage by kind, cached input included (the "tokens used" line
    without it leaves the cache out). keep: save the session (no --ephemeral), so a later run can continue it;
    session: continue that one (`exec resume`), with the options of `exec` given before `resume`, so its sandbox
    stays read-only (Codex 0.172 records read-only for each turn of the resumed session)."""
    argv = ['codex', 'exec', '-C', str(cwd), '-s', 'read-only', '--ignore-rules', '--ignore-user-config',
            '-c', 'features.apps=false', *([] if keep or session else ['--ephemeral']), '--color', 'never', '--json',
            '-o', str(output)]
    return (argv + (['-m', model] if model else []) + codex_effort(effort)
            + (['--output-schema', str(schema)] if schema else []) + (['resume', session] if session else []) + ['-'])


# The agent an OpenCode run uses, defined in its settings. OpenCode starts in an empty folder, outside the worktree, so the
# worktree's opencode.json, plugins and MCP servers never load (the prompt tells it to read the worktree's AGENTS.md, as
# for Antigravity). XDG_CONFIG_HOME points to an empty folder, so ~/.config/opencode (settings, AGENTS.md, agents,
# plugins, MCP servers, providers) stays out; the login, kept under XDG_DATA_HOME, stays.
OPENCODE_AGENT = 'cross-check-reader'
# Variables of every OpenCode run, as OpenCode 2.3.2 reads them (names found in its binary): DISABLE_CLAUDE_CODE keeps
# ~/.claude/CLAUDE.md, other CLAUDE.md files and the Claude Code skills out (it covers DISABLE_CLAUDE_CODE_PROMPT and
# _SKILLS); DISABLE_PROJECT_CONFIG the settings and the instruction files (AGENTS.md) of the empty start folder and of
# the folders above it, up to the home folder, but not the worktree's AGENTS.md, which the prompt has it read;
# DISABLE_AUTOUPDATE its self-update. Sharing is off in opencode_settings(). HOME, the login and the model cache under XDG_DATA_HOME and
# XDG_CACHE_HOME still apply.
OPENCODE_ISOLATION = {'OPENCODE_DISABLE_CLAUDE_CODE': '1', 'OPENCODE_DISABLE_PROJECT_CONFIG': '1',
                      'OPENCODE_DISABLE_AUTOUPDATE': '1'}
# OpenCode's model "auto-free": each run takes the free models `opencode models` lists, in its order, and goes on to
# the next one when a model is refused or hits its limit (free_models()).
AUTO_FREE = 'auto-free'
# Free models of OpenCode Zen whose id does not end in -free.
KNOWN_FREE = ('opencode/big-pickle',)


def opencode_settings(worktree: str | Path) -> str:
    """OPENCODE_CONFIG_CONTENT for a reader of worktree: every tool refused but read, glob, grep and list, a folder outside
    the one it starts in only under worktree, no MCP servers or plugins. The last matching rule wins, and these come after
    the agent's own defaults (checked with `opencode debug agents` of OpenCode 2.3.2)."""
    rules = {'*': 'deny', 'read': 'allow', 'glob': 'allow', 'grep': 'allow', 'list': 'allow',
             'external_directory': {'*': 'deny', str(worktree): 'allow', f'{worktree}/**': 'allow'}}
    return json.dumps({'permission': rules, 'mcp': {}, 'plugin': [], 'share': 'disabled', 'autoupdate': False,
                       'agent': {OPENCODE_AGENT: {'mode': 'primary', 'description': 'Reads the files of one folder and answers',
                                                  'permission': rules}}})


def opencode_env(worktree: str | Path, config_home: str | Path) -> dict[str, str]:
    """The variables of an OpenCode run on worktree over the allowlisted ones: opencode_settings(), an empty
    XDG_CONFIG_HOME and OPENCODE_ISOLATION."""
    return {'OPENCODE_CONFIG_CONTENT': opencode_settings(worktree), 'XDG_CONFIG_HOME': str(config_home),
            **OPENCODE_ISOLATION}


def opencode_exec(prompt_file: str | Path, model: str | None = None, effort: str | None = None,
                  session: str | None = None) -> list[str]:
    """OpenCode as a reader, started in the folder that holds prompt_file (attached; the message only points to it),
    with opencode_settings() in its environment. --standalone: a private server per run, not the shared background
    service; --archived keeps the run out of the session lists; --format json prints each step, the final text and the
    usage. session: continue that session (--session) with the same agent and settings, which come from the
    environment of each run. OpenCode 2.3.2 makes a new, empty session under an id it does not know, so check
    opencode_session() first."""
    model = f'{model}#{effort}' if model and effort else model
    return ['opencode', 'run', *(['--session', session] if session else []), '--standalone', '--archived', '--agent',
            OPENCODE_AGENT, '--format', 'json',
            *(['-m', model] if model else []), '--file', str(prompt_file),
            'Follow the attached instructions. Return only the requested final answer.']


def free_models(listing: str) -> list[str]:
    """The free models in the output of `opencode models` (one provider/model per line), in its order. OpenCode 2.3.2
    lists no cost there and has no JSON or verbose form, so a free model is one whose id ends in -free, or one of
    KNOWN_FREE (scripts/fixtures/client-output/opencode-models.json)."""
    return [line for line in (line.strip() for line in listing.splitlines())
            if re.fullmatch(r'[\w.-]+/\S+', line) and (line.endswith('-free') or line in KNOWN_FREE)]


def opencode_models(env_allowlist: Iterable[str], timeout: float = 60) -> tuple[list[str], Result | None]:
    """The free models OpenCode offers here (free_models() of `opencode models`, run as isolated as a reader, in an
    empty folder; it calls no model) and None, or [] and a Result (argv opencode models) saying why it could not list
    them: missing_cli, timeout or nonzero. ([], None): it listed no free model."""
    scratch = Path(tempfile.mkdtemp(prefix='cross-check-models-'))
    argv = ['opencode', 'models']
    try:
        (scratch / 'config').mkdir()
        env = {**environment(env_allowlist), **opencode_env(scratch, scratch / 'config')}
        executable = shutil.which('opencode', path=env.get('PATH'))
        if executable is None:
            return [], Result(argv, None, 'missing_cli', '', '')
        done = subprocess.run([executable, 'models', '--standalone'], cwd=scratch, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors='replace', timeout=timeout)
        if done.returncode:
            return [], Result(argv, done.returncode, 'nonzero', done.stdout, done.stderr)
        return free_models(done.stdout), None
    except subprocess.TimeoutExpired:
        return [], Result(argv, None, 'timeout', '', f'opencode models did not answer in {timeout} s')
    except OSError as error:
        return [], Result(argv, None, 'nonzero', '', str(error))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


MISSING = 'missing'


def opencode_session(session: str, worktree: str | Path, env_allowlist: Iterable[str], timeout: float = 60) -> str | None:
    """What `opencode session export` says about that session, run as isolated as a reader of worktree, in an empty
    folder: MISSING when OpenCode no longer has it (exit 1 with "Session not found: ID", OpenCode 2.3.2), else the
    folder the session started in (info.location.directory, OpenCode 2.5.1), which must exist for the session to go on.
    None when it says nothing (another error, a timeout, no opencode, no folder): the run itself finds out."""
    scratch = Path(tempfile.mkdtemp(prefix='cross-check-session-'))
    try:
        (scratch / 'config').mkdir()
        env = {**environment(env_allowlist), **opencode_env(worktree, scratch / 'config')}
        executable = shutil.which('opencode', path=env.get('PATH'))
        if executable is None:
            return None
        done = subprocess.run([executable, 'session', 'export', '--standalone', session], cwd=scratch, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, errors='replace',
                              timeout=timeout)
        if done.returncode:
            return MISSING if re.search(r'(?i)session not found', done.stderr) else None
        info = json_event(done.stdout).get('info')
        location = info.get('location') if isinstance(info, dict) else None
        directory = location.get('directory') if isinstance(location, dict) else None
        return directory if isinstance(directory, str) and os.path.isabs(directory) else None
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
