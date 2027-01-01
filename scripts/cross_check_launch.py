"""One read-only run of one agent (Claude Code, Codex, Antigravity or OpenCode) on a worktree: its argument list, the
free models OpenCode's auto-free tries, the worktree's state before and after, the answer and what the run used."""
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import agent_runners as ar
from cross_check_common import (
    APART,
    CLAUDE_TOOLS,
    CODE_REVIEW,
    NO_FREE_MODEL,
    TOKEN_KINDS,
    TRIGGER_OF,
    RunError,
    client_of,
)
from cross_check_status import combine
from redact import redact
from review_bench import claude_argv
from run_usage import record_external
from sync_backups import atomic_bytes

# The start folder of an agent of APART, one level below the temp directory, so the runner can make it again.
START_PREFIX = 'cross-check-start-'


def command(repo: Path, config: dict[str, Any], agent: str, worktree: Path, output: Path, prompt_file: Path | None = None,
            session: str | None = None, keep: bool = False, model: str | None = None) -> list[str]:
    """The argument list of one read-only run of agent on worktree; session: continue that session of the agent, with
    the same restrictions; keep: save a new session, so later rounds can continue it (Codex's --ephemeral otherwise);
    model: in place of the settings' one (the free model OpenCode's auto-free tries). /code-review runs as review_bench.py
    measures it, on the range from `start` of its section to HEAD of worktree, a copy of its own (add_copy)."""
    section = {**config[agent], **({'model': model} if model else {})}
    budget = config.get('max_budget_usd')
    capped = ['--max-budget-usd', str(budget)] if budget is not None else []
    if agent == CODE_REVIEW:
        return (claude_argv('code-review', '', section['effort'], section['start'], section['model'])
                + ['--strict-mcp-config'] + capped)
    if agent == 'claude':
        extra: list[str] = []
        for item in config.get('extra_read_dirs') or []:
            path = Path(item).expanduser()
            path = path if path.is_absolute() else repo / path
            if path.is_dir():
                extra += ['--add-dir', str(path.resolve())]
        return (ar.claude_intake(section['model'], section.get('effort'), output='json', session=session) + extra
                + ['--tools', CLAUDE_TOOLS, '--strict-mcp-config'] + capped)
    if agent == 'antigravity':
        return ar.antigravity_exec(worktree, model=section['model'], effort=section.get('effort'), session=session)
    if agent == 'opencode':
        assert prompt_file is not None  # launch() always writes it for OpenCode
        return ar.opencode_exec(prompt_file, model=section['model'], effort=section.get('effort'), session=session)
    return ar.codex_exec(worktree, output, model=section['model'], effort=section.get('effort'), session=session,
                         keep=keep)


def free_order(models: list[str], state: dict[str, Any] | None) -> list[str]:
    """The free models an OpenCode run tries, in order: without a state all of them; with a round's state (free_state of
    launch) those that did not refuse their model earlier in the round, from the one whose limit the round waited for."""
    left = [model for model in models if model not in (state or {}).get('refused', ())]
    start = left.index(state['next']) if state and state.get('next') in left else 0
    return left[start:] + left[:start]


def launch(repo: Path, config: dict[str, Any], agent: str, worktree: Path, text: str, log: str | Path,
           on_start: Callable[..., Any] | None = None, session: str | None = None, keep: bool = False,
           free_state: dict[str, Any] | None = None, stopped: Callable[[], bool] | None = None,
           start: str | Path | None = None) -> tuple[Any, str, dict[str, Any] | None, list[str]]:
    """One read-only run of agent on worktree with the prompt text: (result, answer, usage, files the run changed). An
    agent of APART starts in a new empty folder, never in the worktree; the worktree's files are compared before and
    after its run, since it is not sandboxed. OpenCode with auto-free tries the free models (free_order(), free_state
    kept by the caller across one round's runs), continuing the session an earlier model of the run started; when
    every one failed and some hit a limit, the result is the limit that resets first. stopped(): checked before each
    start; RunError when it says so. An agent of APART starts in a folder of its own in the temp directory (OpenCode
    continues a session only while that folder exists), or in start, the folder a continued session began in, which
    the caller made again; launch removes it exactly once, also when it fails before the agent runs."""
    home = Path(start) if start else None
    scratch: Path | None = None
    result: Any = None
    try:
        before = tree_state(worktree) if agent in APART else None
        head = head_of(worktree) if agent in APART else None
        scratch = Path(tempfile.mkdtemp(prefix='cross-check-'))
        output = scratch / 'final.md'
        cwd, extra, prompt_file = worktree, None, None
        stdin: str | None = None if agent == CODE_REVIEW else text   # its command line has the whole request
        used: dict[str, Any] | None = None
        if agent in APART:
            cwd = home = home or Path(tempfile.mkdtemp(prefix=START_PREFIX))
        if agent == 'antigravity':
            stdin = ar.antigravity_message(text)
            (cwd / '.agents/agents').mkdir(parents=True)
            (cwd / f'.agents/agents/{ar.ANTIGRAVITY_AGENT}.md').write_text(ar.ANTIGRAVITY_AGENT_FILE)
        elif agent == 'opencode':
            prompt_file, stdin = cwd / 'prompt.md', None
            prompt_file.write_text(text)
            (scratch / 'config').mkdir()
            extra = ar.opencode_env(worktree, scratch / 'config')
        # OpenCode's auto-free: the free models in their order, the next one after a refused model or a limit.
        free = agent == 'opencode' and config[agent]['model'] == ar.AUTO_FREE
        models: Sequence[str | None] = [None]
        skipped: list[dict[str, Any]] = []
        limited: list[tuple[float, ar.Result]] = []  # with the time its limit resets
        attempts: list[tuple[ar.Result, dict[str, Any]]] = []
        result = None
        if free:
            listed, result = ar.opencode_models(config['env_allowlist'])
            models = free_order(listed, free_state)
            if result is None and not models:
                result = ar.Result(['opencode', 'models'], None, 'model', '', NO_FREE_MODEL if not listed else
                                   'no free model left: each one refused its model in this round')
            if result is not None:
                result.skipped, result.log = skipped, str(log)
                atomic_bytes(Path(log), (f'$ opencode models --standalone\nexit: {result.code}  error: {result.error}\n'
                                         f'--- stdout ---\n{redact(result.stdout)}\n--- stderr ---\n'
                                         f'{redact(result.stderr)}\n').encode(), 0o600)
                used = run_usage(result, 0)
        for index, model in enumerate(models):
            if stopped and stopped():
                error = RunError(f'{agent}: stopped')
                error.attempts = attempts  # what already ran keeps its usage record
                raise error
            argv = command(repo, config, agent, worktree, output, prompt_file, session, keep, model)
            begun, began = time.monotonic(), datetime.now(UTC)
            result = ar.run(argv, cwd=cwd, env_allowlist=config['env_allowlist'], timeout=config['timeout_seconds'],
                            log_path=Path(log).with_name(f'{Path(log).stem}-free{index}.log') if index else log,
                            stdin_text=stdin, on_start=on_start, env_extra=extra)
            ended = time.monotonic()
            own = run_usage(result, ended - begun)
            result.began = began
            result.session_id = ar.session_id(result.argv[0], result.stdout) or session
            attempts.append((result, own))
            used = combine(used, own)
            if not free or TRIGGER_OF.get(result.error) not in ('limit', 'model'):
                result.model, result.skipped = model, skipped
                break
            result.model, result.skipped = model, skipped
            skipped.append({'model': model, 'why': result.summary()})
            if result.error == 'limit':
                unknown = config.get('limit_wait_seconds', ar.LIMIT_WAIT)
                limited.append((ended + (unknown if result.reset is None else result.reset), result))
            elif free_state is not None:
                free_state.setdefault('refused', []).append(model)
            if keep and not session:
                # The next free model continues the session this one started, so the round keeps one session.
                session = ar.session_id('opencode', result.stdout)
        else:
            if limited:
                # Every free model failed: the run waits for the earliest reset of a limited one and starts there.
                deadline, result = min(limited, key=lambda found: found[0])
                # From now on, not from the end of its own attempt: the later models took time too.
                result.wait = max(0, math.ceil(deadline - time.monotonic()))
                if result.reset is not None:
                    result.reset = result.wait
                if free_state is not None:
                    free_state['next'] = result.model
        # The folder the run began in: a session it started continues only from there (OpenCode 2.5.1).
        result.home = str(home) if home else None
        result.attempts = attempts
        answer = (output.read_text() if agent == 'codex' and output.is_file() else
                  str(ar.antigravity_result(result.stdout).get('response') or '') if agent == 'antigravity' else
                  ar.opencode_text(result.stdout) if agent == 'opencode' else claude_answer(result.stdout))
        if used is not None:
            # The model the run really used where the client says so; with auto-free, the free model that ran.
            used['model'] = result.model or ar.reported_model(result)
            if not used['model'] and (why := ar.unreported_why(result)):
                used['model_unknown'] = why
    finally:
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)
        if home:
            try:
                shutil.rmtree(home)
            except FileNotFoundError:
                pass
            except OSError as error:
                print(f'warning: could not remove cross-check start folder {home}: {error}', file=sys.stderr)
    after = tree_state(worktree) if before is not None else None
    changed = sorted(name for name in {*before, *after} if before.get(name) != after.get(name)) if before is not None and after is not None and after != before else []
    if before is not None and head_of(worktree) != head:
        changed.insert(0, 'HEAD')  # a commit leaves the tree clean, so tree_state alone misses it
    return result, answer, used, changed


def record_runs(repo: Path, config: dict[str, Any], agent: str, result: ar.Result | RunError, spent: dict[str, Any] | None,
                status: str | None,
                **fields: Any) -> str | None:
    """Write the usage record (run_usage.py) of each attempt of one launch(): the last one with status, an earlier one
    (a free model that gave way) with its own error. spent: what a single attempt used by itself, the totals of a
    continued session taken off. result may be the RunError of a stopped launch, whose attempts count as they ended. Returns the record id of the attempt that gave result, or None."""
    found, attempts = None, getattr(result, 'attempts', None) or []
    for index, (attempt, used) in enumerate(attempts):
        used = spent if len(attempts) == 1 and attempt is result else used
        session_id = getattr(attempt, 'session_id', None) or ar.session_id(attempt.argv[0], attempt.stdout)
        run = record_external(repo, client_of(agent), attempt.stdout, used,
                              status=cast(str, status) if attempt is result else attempt.error or 'answered', since=attempt.began,
                              model=attempt.model or ar.reported_model(attempt) or config[agent].get('model'),
                              effort=config[agent].get('effort'), session=session_id, retry_attempt=int(index > 0), **fields)
        found = run if attempt is result else found
    return found


def changed_text(changed: list[str]) -> str:
    return ', '.join(changed[:10]) + (f' and {len(changed) - 10} more' if len(changed) > 10 else '')


def head_of(worktree: Path) -> str:
    return subprocess.run(['git', '-C', str(worktree), 'rev-parse', 'HEAD'], capture_output=True, text=True,
                          check=True).stdout.strip()


def tree_state(worktree: Path) -> dict[str, Any]:
    """The files of a worktree that differ from its commit, with their status, mode and content, to see whether an agent
    changed any."""
    listed = subprocess.run(['git', '-C', str(worktree), 'status', '--porcelain', '-z', '--no-renames', '--untracked-files=all',
                             '--ignored'], capture_output=True, check=True).stdout
    state: dict[str, Any] = {}
    for entry in filter(None, listed.split(b'\0')):
        path = worktree / os.fsdecode(entry[3:])
        found = (path.lstat().st_mode, os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else None
                 ) if os.path.lexists(path) else None
        state[entry[3:].decode(errors='replace')] = entry[:2], found
    return state


def claude_answer(stdout: str) -> str:
    """Claude Code's final message: the "result" of its JSON output (the whole output when it is not JSON)."""
    data = ar.claude_result(stdout)
    return data['result'] if isinstance(data, dict) and isinstance(data.get('result'), str) else stdout


def over_budget(stdout: str) -> bool:
    """Whether Claude Code stopped at --max-budget-usd."""
    data = ar.claude_result(stdout)
    return isinstance(data, dict) and data.get('subtype') == 'error_max_budget_usd'


def run_usage(result: ar.Result, seconds: float) -> dict[str, Any]:
    """What one agent run used: its time, and what its client reports. steps: Claude Code's turns, the commands Codex
    ran (from its --json events) or the tools Antigravity or OpenCode called. tokens are None when the client says nothing;
    only Claude Code and OpenCode give a cost. Tokens by
    kind as Claude Code counts them: input without the cached part, cache read, cache write, output (Codex's
    input_tokens include cached_input_tokens and cache_write_input_tokens, which Codex 0.171 reports)."""
    used = ar.usage(result) or {}
    kinds: dict[str, int] = {}
    if result.argv[0] == 'claude':
        data: Any = ar.claude_result(result.stdout) or {}
        steps = data.get('num_turns') or None   # 0: the work was a subagent's (/code-review), whose turns it does not count
        counts = ar.claude_usage(data)
        kinds = {kind: counts[key] for kind, key in TOKEN_KINDS.items() if isinstance(counts.get(key), int)}
    elif result.argv[0] == 'agy':
        updates = [ar.json_event(line).get('step_update') for line in result.stdout.splitlines()]
        steps = len({u.get('step_index') for u in updates if isinstance(u, dict) and u.get('step_type') == 'tool'})
        counts = ar.antigravity_result(result.stdout).get('usage')
        counts = counts if isinstance(counts, dict) else {}
        kinds = {kind: counts[kind] for kind in ('input_tokens', 'cache_read_tokens', 'output_tokens')
                 if isinstance(counts.get(kind), int)}
    elif result.argv[0] == 'opencode':
        steps = sum(ar.json_event(line).get('type') == 'tool_use' for line in result.stdout.splitlines())
        found = [step['tokens'] for step in ar.opencode_steps(result.stdout) if isinstance(step.get('tokens'), dict)]
        if found:
            total = lambda key: sum(tokens.get(key) or 0 for tokens in found)
            cache = lambda key: sum((tokens.get('cache') if isinstance(tokens.get('cache'), dict) else {}).get(key) or 0
                                    for tokens in found)
            # Reasoning is output the model is billed for.
            kinds = {'input_tokens': total('input'), 'cache_read_tokens': cache('read'), 'cache_write_tokens': cache('write'),
                     'output_tokens': total('output') + total('reasoning')}
    else:
        events = [ar.json_event(line) for line in result.stdout.splitlines()]
        steps = sum(action.get('tool') == 'shell' for event in events for action in ar.codex_actions(event))
        turns = [event['usage'] for event in events
                 if event.get('type') == 'turn.completed' and isinstance(event.get('usage'), dict)]
        if turns:
            total = lambda key: sum(turn.get(key) or 0 for turn in turns)
            written = any('cache_write_input_tokens' in turn for turn in turns)
            kinds = {'input_tokens': total('input_tokens') - total('cached_input_tokens')
                     - total('cache_write_input_tokens'),
                     'cache_read_tokens': total('cached_input_tokens'),
                     **({'cache_write_tokens': total('cache_write_input_tokens')} if written else {}),
                     'output_tokens': total('output_tokens')}
    return {'runs': 1, 'seconds': round(seconds, 1), 'tokens': used.get('tokens'), 'cost_usd': used.get('cost_usd'),
            'steps': steps if isinstance(steps, int) else None, **kinds}
