"""The rounds of a cross-check run: Runner runs both sides of a round, waits for usage limits, passes a side to its
next fallback and keeps status.json current; rounds() runs the rounds left in a new worktree and removes it at the
end."""
import os
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import agent_runners as ar
from cross_check_common import CONFIG, CUMULATIVE, INVALID, LIMIT_WAITS, MAX_LIMIT_WAIT, TRIGGER_OF, RunError
from cross_check_config import (
    agents_of,
    antigravity_version,
    chain_of,
    client_problems,
    members,
    run_agents,
    switches,
    triggers_of,
    worktrees_dir,
)
from cross_check_launch import START_PREFIX, changed_text, launch, over_budget, record_runs
from cross_check_prompts import prompt
from cross_check_status import combine, duration, parse_block, process_started, result_name, write_status
from cross_check_worktree import add_worktree, discard_worktree
from redact import redact
from sync_backups import atomic_bytes


def made_again(home: str | Path) -> Path | Literal[False]:
    """The folder an OpenCode session began in, made again empty and private, since OpenCode continues a session only from
    there; False when it cannot be made: it exists, or is no start folder of this script, so it is not this run's to use."""
    path = Path(home)
    if os.path.realpath(path.parent) != os.path.realpath(tempfile.gettempdir()) or not path.name.startswith(START_PREFIX):
        return False
    try:
        path.mkdir(mode=0o700)
    except OSError:
        return False
    return path


class Runner:
    """Runs the agents of one cross-check run: their processes, waits for a usage limit and the status updates."""

    def __init__(self, repo: Path, folder: Path, config: dict[str, Any], status: dict[str, Any],
                 sleep: Callable[[float], Any] | None = None, now: Callable[[], datetime] = datetime.now) -> None:
        self.repo, self.folder, self.config, self.status = repo, folder, config, status
        self.stopping = threading.Event()
        # stop() also ends the wait for a usage limit.
        self.sleep, self.now = sleep or self.stopping.wait, now
        self.lock = threading.Lock()
        self.pids: set[int] = set()
        # Per agent, its OpenCode session and the folder it began in (OpenCode continues it only while that folder
        # exists): from the lookup before a round, or from the run that started the session.
        self.homes: dict[str, tuple[Any, Any]] = {}

    def save(self, **changes: Any) -> None:
        with self.lock:
            self.status.update(changes)
            write_status(self.folder, self.status)

    def started(self, pid: int) -> None:
        with self.lock:
            self.pids.add(pid)

    def stop(self) -> None:
        """Stop the agents still running and those that wait for a limit (on an interruption)."""
        self.stopping.set()
        with self.lock:
            pids = list(self.pids)
        for pid in pids:
            try:
                os.killpg(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass

    def take_over(self, side: int, agent: str, round_no: int, result: Any, trigger: str) -> str | None:
        """The next ready fallback after agent in its side's chain, in place of agent whose run ended on trigger,
        recorded in the status; None for a trigger not in fallback_on, or when no fallback is left or ready (then a
        limit waits and another error fails the run, as without one). An agent never comes back and never takes the
        other side's place: one that took part in the run, on either side, is skipped."""
        chain = chain_of(self.status, side)
        if trigger not in triggers_of(self.status) or agent not in chain:
            return None
        used = members(self.status)
        skipped: list[str] = []
        for candidate in chain[chain.index(agent) + 1:]:
            if candidate in used:
                continue
            problems = client_problems(self.repo, candidate)
            version = None
            if not problems and candidate == 'antigravity':
                try:
                    version = antigravity_version(self.repo, (candidate,))
                except RunError as error:
                    problems = [str(error)]
            if problems:
                skipped.append('; '.join(problems))
                continue
            with self.lock:
                # The other side's run may have taken this agent while its readiness was checked: both sides fail
                # in the same round at once, each in its own thread.
                taken = candidate in members(self.status)
                if not taken:
                    agents = list(agents_of(self.status))
                    agents[side] = candidate
                    self.status.update(agents=agents, switch=[*switches(self.status), {
                        'from': agent, 'to': candidate, 'round': round_no, 'on': trigger, 'why': result.summary(),
                        'side': side}])
                    if skipped:
                        self.status['fallback_skipped'] = f'round {round_no}: ' + '; '.join(skipped)
                    if version and version not in (known := self.status.get('agy_versions') or []):
                        self.status['agy_versions'] = [*known, version]
                    write_status(self.folder, self.status)
            if taken:
                continue
            return candidate
        if skipped:
            self.save(fallback_skipped=f'round {round_no}: ' + '; '.join(skipped))
        return None

    def session_of(self, agent: str, round_no: int, worktree: Path) -> str | None:
        """The session agent continues in this round, or None for a new one: with reuse_sessions, from round 1 on, the
        one it recorded in an earlier round of this run. A fallback that just took over has none. OpenCode makes a new,
        empty session under an id it does not know, so its session is looked up first, with the folder it began in."""
        session = (self.status.get('sessions') or {}).get(agent) if self.status.get('reuse_sessions') and round_no else None
        if session and agent == 'opencode':
            found = ar.opencode_session(session, worktree, self.config['env_allowlist'])
            if found == ar.MISSING:
                self.fresh(agent, round_no, f'opencode has no session {session} any more')
                return None
            if found or self.homes.get(agent, (None, None))[0] != session:
                # An inconclusive lookup keeps the folder an earlier run of this session recorded.
                self.homes[agent] = session, found
        return session

    def home_of(self, agent: str, session: str | None) -> Path | Literal[False] | None:
        """The folder a continued OpenCode session began in, made again empty and private for its run; None when it is
        not known (the run then finds out). False when it cannot be made: it exists, so it is not this run's to use."""
        known, home = self.homes.get(agent, (None, None))
        if not session or agent != 'opencode' or known != session or not home:
            return None
        return made_again(home)

    def free_model(self, round_no: int, result: Any) -> None:
        """Record which free model an OpenCode run with auto-free answered with (None when none did) and the ones it
        skipped, with why."""
        with self.lock:
            self.status.setdefault('free_models', []).append({
                'round': round_no, 'model': None if result.error else result.model,
                'skipped': [dict(entry) for entry in result.skipped]})
            write_status(self.folder, self.status)

    def fresh(self, agent: str, round_no: int, why: str) -> None:
        """Record that agent's session could not be continued in this round, which then starts a new one."""
        with self.lock:
            self.status.setdefault('session_fallback', []).append({'agent': agent, 'round': round_no, 'why': why})
            self.status.get('sessions', {}).pop(agent, None)
            self.status.get('session_usage', {}).pop(agent, None)
            write_status(self.folder, self.status)

    def baseline(self, agent: str, session: str | None) -> dict[str, Any] | None:
        """The session totals the last answered run of agent's session reported, which a run that continues it takes
        off its own (CUMULATIVE); None for a new session."""
        return ((self.status.get('session_usage') or {}).get(agent) or None) if session else None

    @staticmethod
    def own_usage(agent: str, spent: dict[str, Any] | None, baseline: dict[str, Any] | None,
                  answered: bool) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """What one run used by itself, and the session totals the next run of its session takes off (or None). The
        counts of CUMULATIVE are the session's totals so far: a run that answered in a continued session gets its
        baseline taken off. A failed run counts what it reported as it is, never takes anything off and leaves the
        baseline alone: agy reports a failed turn with zero usage and its conversation id."""
        counted = CUMULATIVE.get(agent, ())
        if not answered:
            return spent, None
        assert spent is not None   # a run that answered reported its usage
        totals = {key: spent[key] for key in counted if spent.get(key) is not None} or None
        return {**spent, **{key: round(spent[key] - baseline[key], 6) for key in counted if baseline
                            and isinstance(spent.get(key), (int, float)) and isinstance(baseline.get(key), (int, float))}
                }, totals

    def run(self, side: int, round_no: int, worktree: Path) -> tuple[str, str, dict[str, Any], dict[str, Any],
                                                                      dict[str, Any]]:
        """One side's run of a round: returns the agent that answered, its answer and block, and the usage of each
        agent that ran (the side's agent and, after it failed on a trigger, each fallback that took over). With
        reuse_sessions an agent continues its own session of the earlier rounds and gets only the round's instructions
        and the other agent's answer; a session that cannot be continued gives way to a new one with the full prompt."""
        agent = agents_of(self.status)[side]
        session = self.session_of(agent, round_no, worktree)
        baseline = self.baseline(agent, session)
        text = prompt(self.folder, self.status, self.config, side, agent, round_no, worktree, resumed=bool(session))
        keep = bool(self.status.get('reuse_sessions'))
        waits = retried = limit_waited = restarts = 0
        retried_why = ''
        used: dict[str, Any] = {}
        # OpenCode's auto-free within this round: the free models that refused theirs, the one a limit wait is for.
        free_state: dict[str, Any] = {}
        logs = self.folder / 'logs'
        while True:
            if self.stopping.is_set():
                raise RunError(f'{agent}: stopped')
            attempt = waits + retried + restarts
            log = logs / f"{round_no:02d}-{agent}{f'-{attempt}' if attempt else ''}.log"
            start = self.home_of(agent, session)
            if start is False:
                self.fresh(agent, round_no, f'the folder its session began in ({self.homes[agent][1]}) cannot be made '
                                            'again')
                session, baseline = None, None
                text = prompt(self.folder, self.status, self.config, side, agent, round_no, worktree, resumed=False)
                text += INVALID.format(why=retried_why) if retried else ''
                start = None
            # launch removes start, the folder made again, on every path.
            about = {'role': 'cross-check', 'step': self.status.get('step'), 'cross_check': self.status['run'],
                     'round': round_no, 'side': side, 'resumed': bool(session), 'sha': self.status['sha'],
                     **(self.status.get('check') or {})}
            try:
                result, answer, spent, changed = launch(self.repo, self.config, agent, worktree, text, log, self.started,
                                                        session, keep, free_state, self.stopping.is_set, start)
            except RunError as error:
                record_runs(self.repo, self.config, agent, error, None, None, **about)
                raise
            # The log of the attempt that gave this result (a later free model's own log).
            log = Path(result.log or log)
            if agent == 'opencode' and self.config['opencode']['model'] == ar.AUTO_FREE:
                self.free_model(round_no, result)
            found = ar.session_id(result.argv[0], result.stdout) if keep else None
            if found and found != session and agent == 'opencode':
                # This run started the session, in its own folder.
                self.homes[agent] = found, getattr(result, 'home', None)
            spent, totals = self.own_usage(agent, spent, baseline, not result.error and not changed)
            assert spent is not None   # launch gives the usage of a run that answered
            if found and totals:
                # The next run of this session (a repeated answer in this round) counts from here.
                baseline = totals
            used[agent] = combine(used.get(agent), spent)
            # Each attempt leaves its record at once, also one whose answer is then not used.
            status = 'changed_worktree' if changed else result.error or (
                'answered' if parse_block(answer)[0] is not None else 'invalid')
            record_runs(self.repo, self.config, agent, result, spent, status, **about)
            if changed:
                raise RunError(f'{agent}, round {round_no}: the worktree changed during its run ({changed_text(changed)}); '
                               f'its answer is not used (log {log})')
            if result.error and agent == 'claude' and over_budget(result.stdout):
                # Over budget fails the run: no fallback takes over.
                raise RunError(f"claude, round {round_no}: reached max_budget_usd (${self.config['max_budget_usd']}) "
                               f'of {CONFIG}; raise it there before resume (log {log})')
            trigger = TRIGGER_OF.get(result.error)
            if trigger and not self.stopping.is_set() and (fallback := self.take_over(side, agent, round_no, result, trigger)):
                # At once, without waiting: the same round again with the fallback, which keeps the side from now on.
                agent, free_state = fallback, {}
                session = self.session_of(agent, round_no, worktree)
                baseline = self.baseline(agent, session)
                text = prompt(self.folder, self.status, self.config, side, agent, round_no, worktree,
                              resumed=bool(session))
                waits = retried = limit_waited = restarts = 0
                continue
            if (result.error == 'limit' and waits < self.config.get('limit_waits', LIMIT_WAITS)
                    and not self.stopping.is_set()):
                waits += 1
                seconds = (result.wait if result.wait is not None else result.reset if result.reset is not None
                           else self.config.get('limit_wait_seconds', ar.LIMIT_WAIT)) + 60
                until = (self.now() + timedelta(seconds=seconds)).isoformat(timespec='seconds')
                cap = self.config.get('max_limit_wait_seconds', MAX_LIMIT_WAIT)
                if limit_waited + seconds > cap:
                    raise RunError(f'{agent}, round {round_no}: its usage limit resets at {until}, a wait of '
                                   f'{duration(seconds)} that would pass max_limit_wait_seconds ({cap}) of {CONFIG}; '
                                   f"run resume {self.status['run']} after the reset (log {log})")
                limit_waited += seconds
                with self.lock:
                    self.status.setdefault('waiting', {})[agent] = until
                    waited = self.status.setdefault('waited_seconds', {})
                    waited[agent] = waited.get(agent, 0) + seconds
                    write_status(self.folder, self.status)
                self.sleep(seconds)
                with self.lock:
                    self.status.get('waiting', {}).pop(agent, None)
                    write_status(self.folder, self.status)
                continue
            if session and ar.session_lost(result):
                # The client no longer has the session (expired or removed): the round goes on in a new session with
                # the full prompt.
                self.fresh(agent, round_no, f'{result.summary()} (log {log})')
                session, baseline = None, None
                # A log of its own: the one the note cites keeps the failed attempt.
                restarts += 1
                text = prompt(self.folder, self.status, self.config, side, agent, round_no, worktree)
                text += INVALID.format(why=retried_why) if retried else ''
                continue
            if result.error:
                raise RunError(f'{agent}, round {round_no}: {result.summary()} (log {log})')
            block, block_why = parse_block(answer)
            why = block_why or ''
            if block is None and agent == 'antigravity' and isinstance(
                    denied := ar.antigravity_result(result.stdout).get('denied_actions'), list) and denied:
                names = ', '.join(sorted({str(d.get('action')) for d in denied if isinstance(d, dict)}))
                why += f'; a refused action ({names}) ended the answer'
            if block is None and not retried:
                retried, retried_why = 1, why
                if found:
                    # The session holds the prompt and the answer: only the reason goes to it.
                    session, text = found, INVALID.format(why=why).lstrip()
                else:
                    text += INVALID.format(why=why)
                continue
            if block is None:
                raise RunError(f'{agent}, round {round_no}: {why} twice (log {log})')
            if session:
                # The answer came from a continued session (not from a new one after a lost session or an unavailable start folder).
                used[agent] = {**used[agent], 'resumed': 1}
            # The session and its totals are saved with the round's usage (rounds), so an interrupted round leaves
            # both as they were and resume counts the round again from the same baseline; only a session found lost
            # (fresh) is dropped at once.
            return agent, answer, block, used, {'session': found, 'totals': baseline if found else None}


def header(status: dict[str, Any], config: dict[str, Any], agent: str, round_no: int,
           used: dict[str, Any] | None = None) -> str:
    section = config[agent]
    return (f"<!-- cross-check {status['run']}: round {round_no}, {agent}, model {section['model']}, reported "
            f"{ar.reported_text(used)}, effort "
            f"{section.get('effort') or 'default'}, commit {status['sha']}"
            f"{', with uncommitted changes' if status['with_changes'] else ''} -->\n\n")


def rounds(repo: Path, folder: Path, config: dict[str, Any], status: dict[str, Any],
           sleep: Callable[[float], Any] | None = None) -> dict[str, Any]:
    """Run the rounds left in a run, in a worktree removed at the end; returns the status."""
    # The run keeps its agents and their models and effort, also on resume after the settings changed.
    config = {**config, **{agent: status[agent] for agent in run_agents(status) if agent in status}}
    base = worktrees_dir(repo, config)
    runner = Runner(repo, folder, config, status, sleep=sleep)
    patch = folder / 'changes.patch' if status['with_changes'] else None
    worktree: Path | None = None
    previous = signal.getsignal(signal.SIGTERM) if threading.current_thread() is threading.main_thread() else None

    def terminated(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    if previous is not None:
        signal.signal(signal.SIGTERM, terminated)
    begun = time.monotonic()
    status.pop('waiting', None)  # of a run that was killed while it waited for a limit
    try:
        worktree = add_worktree(repo, base, status['run'], status['sha'], patch)
        runner.save(status='running', error=None, worktree=str(worktree), pid=os.getpid(),
                    pid_started=process_started(os.getpid()))
        for round_no in range(status['completed_round'] + 1, status['rounds'] + 1):
            runner.save(current_round=round_no)
            # Each side's agent of this round: after a fallback took over, that fallback.
            sides = range(len(agents_of(status)))
            with ThreadPoolExecutor(max_workers=len(sides)) as pool:
                futures = [pool.submit(runner.run, side, round_no, worktree) for side in sides]
                try:
                    # A side that failed fails the round: the other is stopped, not paid for to its end.
                    done = wait(futures, return_when=FIRST_EXCEPTION).done
                    answers = [future.result() for future in futures if future in done]
                except BaseException:
                    runner.stop()
                    raise
            warnings: list[str] = []
            for agent, answer, _, by_agent, _ in answers:
                reported = (by_agent.get(agent) or {}).get('model')
                atomic_bytes(folder / result_name(round_no, agent),
                             (header(status, config, agent, round_no, by_agent.get(agent)) + redact(answer.strip()) + '\n'
                              ).encode(), 0o644)
                if (why := ar.model_mismatch(config[agent]['model'], reported)):
                    warnings.append(f'{agent}, round {round_no}: {why}')
            blocks = {agent: block for agent, _, block, _, _ in answers}
            used: dict[str, Any] = {}
            for _, _, _, by_agent, _ in answers:
                for agent, value in by_agent.items():
                    used[agent] = combine(used.get(agent), value)
            # Each session with the totals its last answer reported, in one write with the round's usage.
            sessions = {agent: found['session'] for agent, _, _, _, found in answers if found['session']}
            totals = {agent: found['totals'] for agent, _, _, _, found in answers if found['totals']}
            runner.save(completed_round=round_no, current_round=None,
                        blocks={**status.get('blocks', {}), str(round_no): blocks},
                        usage={**status.get('usage', {}), str(round_no): used},
                        **({'warnings': [*status.get('warnings', []), *warnings]} if warnings else {}),
                        **({'sessions': {**status.get('sessions', {}), **sessions}} if sessions else {}),
                        **({'session_usage': {**status.get('session_usage', {}), **totals}} if totals else {}))
            if round_no >= 1 and all(b['open'] == 0 and b['new'] == 0 for b in blocks.values()):
                runner.save(status='done', stop_reason=f'no dispute after round {round_no}')
                break
        else:
            runner.save(status='done', stop_reason=f"all {status['rounds']} cross rounds" if status['rounds'] else
                        'round 0 only')
    except KeyboardInterrupt:
        runner.stop()
        runner.save(status='interrupted', current_round=None, error='interrupted; resume continues from the last '
                                                                    'finished round')
    except RunError as error:
        runner.save(status='failed', current_round=None, error=str(error))
    except Exception as error:
        runner.save(status='failed', current_round=None, error=f'{type(error).__name__}: {error}')
        if not isinstance(error, (OSError, subprocess.SubprocessError)):
            raise
    finally:
        left = None
        try:
            left = discard_worktree(repo, base, worktree) if worktree is not None else None
        finally:
            if previous is not None:
                signal.signal(signal.SIGTERM, previous)
            # A resumed run adds its own time; the pause between the two is not counted.
            runner.save(worktree=None, pid=None, pid_started=None,
                        **({'warnings': [*status.get('warnings', []), left]} if left else {}),
                        elapsed_seconds=round((status.get('elapsed_seconds') or 0) + time.monotonic() - begun, 1))
    return status
