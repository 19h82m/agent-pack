#!/usr/bin/env python3
"""Cross-check between Claude Code and a second agent, Codex or Antigravity, in rounds (the shared command /ap-cross-check).

start: the task comes on stdin; a run folder <reports_dir>/<YYYY-MM-DD-HHMM-name>/ gets task.md and status.json, a
detached worktree of the checked commit is made in <worktrees_dir>/<run> (by default ../<project>-cross-check), both
agents check the task there independently (round 0), then each checks the other's last result (rounds 1..N). The
rounds stop early when both answers of a round leave nothing open. The agents only read: Claude Code with Read, Glob and
Grep, Codex in its read-only sandbox, Antigravity with read_file only, started outside the worktree; this script writes
their final messages as NN-AGENT-result.md, in English unless `language` says otherwise. The worktree is removed at the end, also after an
error or an interruption. The session that started the command writes final-result.md from the last results.

Several runs may go at once, from one session or several: each has its own folder and worktree, status.json keeps the
pid of the process that runs it (with its start time, so a reused pid does not count), and clean and resume leave a run alone while that process lives.

With a fallback (`fallback` in the settings or --fallback), a second agent that hits its usage limit is replaced at once
by the fallback, which reruns that round and keeps the second role to the end of the run; without one, or when the
fallback hits its limit too, the run waits for the reset.

resume RUN continues from the last finished round, status [RUN] shows where a run is, clean removes leftover worktrees
and check says whether the full mode can run here (exit 0) or why not."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import agent_runners as ar
from sync_backups import atomic_bytes

ROOT = Path(__file__).resolve().parents[1]
CONFIG = 'config/cross-check.json'
TEMPLATES = ROOT / 'templates/cross-check'
AGENTS = ('claude', 'codex', 'antigravity')
# Who may be the second agent of a run; Claude Code is always the first.
SECONDS = AGENTS[1:]
PREFIX = {'claude': 'C', 'codex': 'X', 'antigravity': 'A'}
NAMES = {'claude': 'Claude Code', 'codex': 'Codex', 'antigravity': 'Antigravity'}
# How much of the file list Antigravity gets, which can neither search nor list.
FILES_LIMIT = 60_000
# The kinds of tokens Claude Code reports, by the key in its JSON usage; Codex's are counted alike in run_usage.
TOKEN_KINDS = {'input_tokens': 'input_tokens', 'cache_read_tokens': 'cache_read_input_tokens',
               'cache_write_tokens': 'cache_creation_input_tokens', 'output_tokens': 'output_tokens'}
# The only tools Claude Code is given (and no MCP servers: --strict-mcp-config without --mcp-config): it reads the
# worktree and answers.
CLAUDE_TOOLS = 'Read,Glob,Grep'
# How often one agent run may wait for its client's usage limit before the run fails.
LIMIT_WAITS = 5
# How long one agent run may wait for usage limits in all, when the settings do not say (max_limit_wait_seconds): a
# limit that resets later fails the run, to be resumed after the reset.
MAX_LIMIT_WAIT = 7200
# How long a run waits for another run of the same repository to finish adding or removing its worktree.
WORKTREE_LOCK_WAIT = 300
STATUS_BLOCK = re.compile(r'```cross-check-status\s*\n(.*?)\n```', re.S)
TRANSLIT = {'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ж': 'zh', 'з': 'z', 'и': 'i', 'й': 'y',
            'к': 'k', 'л': 'l', 'м': 'm', 'н': 'n', 'о': 'o', 'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'у': 'u',
            'ф': 'f', 'х': 'h', 'ц': 'ts', 'ч': 'ch', 'ш': 'sh', 'щ': 'sht', 'ъ': 'a', 'ь': 'y', 'ю': 'yu', 'я': 'ya'}
INVALID = ('\n\nYour previous answer ended without a valid cross-check-status block: {why}. Answer again in full and end '
           'with exactly one such block.\n')


class RunError(Exception):
    pass


def git(repo, *args, check=True):
    result = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True)
    if check and result.returncode:
        raise RunError(f"git {' '.join(args)}: {(result.stderr or result.stdout).strip()}")
    return result.stdout.strip()


# Names


def slug(text, limit=40):
    """A Latin folder name from the first line of a task: Bulgarian transliterated by the official system (2009),
    lowercase, [a-z0-9-], at most limit characters."""
    line = next((s.strip().lstrip('#').strip() for s in text.splitlines() if s.strip()), '').lower()
    line = re.sub(r'ия\b', 'ia', line)
    line = ''.join(TRANSLIT.get(char, char) for char in line)
    name = re.sub(r'[^a-z0-9]+', '-', line).strip('-')
    return name[:limit].rstrip('-') or 'task'


def run_id(reports, name, now=None):
    """A new run's name; its folder is made here, so two runs started in the same minute never share one."""
    stamp = (now or datetime.now()).strftime('%Y-%m-%d-%H%M')
    run, number = f'{stamp}-{name}', 1
    reports.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            (reports / run).mkdir()
            return run
        except FileExistsError:
            number += 1
            run = f'{stamp}-{name}-{number}'


# Settings


def pair(config):
    """The two agents of a run with these settings."""
    return 'claude', config.get('second') or 'codex'


def agents_of(status):
    """The two agents of a run now; a run from before the choice had Claude Code and Codex. After the fallback took
    over, the second is the fallback."""
    return tuple(status.get('agents') or ('claude', 'codex'))


def members(status):
    """Every agent that took part in a run: Claude Code, the second agent and, after a switch, the agent it replaced."""
    switch = status.get('switch') or {}
    return tuple(dict.fromkeys(('claude', *([switch['from']] if switch else []), *agents_of(status)[1:])))


def second_at(status, round_no):
    """The agent in the second role in a round: the one that took part before the fallback took over, else the second
    agent of the run now."""
    switch = status.get('switch') or {}
    return switch['from'] if switch and round_no < switch['round'] else agents_of(status)[1]


def writer(status, round_no, agent):
    """The agent whose result of that round stands for agent's side (Claude Code or the second role)."""
    return 'claude' if agent == 'claude' else second_at(status, round_no)


def load_config(repo, second=None, fallback=None):
    """The project's settings, with second and fallback in place of theirs when given; fallback 'none' turns it off. A
    --second that is the settings' fallback leaves the run without one."""
    path = repo / CONFIG
    if not path.is_file():
        raise RunError(f'{CONFIG} is missing; copy templates/cross-check.json there')
    try:
        config = json.loads(path.read_text())
    except ValueError as error:
        raise RunError(f'{CONFIG}: {error}') from error
    if second and isinstance(config, dict):
        config['second'] = second
        if fallback is None and config.get('fallback') == second:
            config['fallback'] = None
    if fallback and isinstance(config, dict):
        config['fallback'] = None if fallback == 'none' else fallback
    errors = config_errors(config)
    if errors:
        raise RunError(f'{CONFIG}: ' + '; '.join(errors))
    return config


def config_errors(config):
    errors = []
    rounds = config.get('rounds')
    if not isinstance(rounds, int) or isinstance(rounds, bool) or rounds < 0:
        errors.append('rounds is a whole number from 0')
    if config.get('second') not in (None, *SECONDS):
        errors.append(f'second is {" or ".join(SECONDS)}')
    if config.get('fallback') is not None and (config['fallback'] not in SECONDS or config['fallback'] == pair(config)[1]):
        errors.append(f'fallback is {" or ".join(SECONDS)} other than the second agent, or null')
    for name in (n for n in (*pair(config), fallback_of(config)) if n in AGENTS):
        section = config.get(name)
        if not isinstance(section, dict) or not isinstance(section.get('model'), str) or not section['model'].strip():
            errors.append(f'{name}.model must name one model (no list, no default)')
            continue
        if (why := ar.effort_error(name, section['model'], section.get('effort'))):
            errors.append(f'{name}.effort: {why}')
    if not isinstance(config.get('reports_dir'), str) or not config['reports_dir'].strip():
        errors.append('reports_dir is a folder of the project')
    if config.get('worktrees_dir') is not None and not isinstance(config.get('worktrees_dir'), str):
        errors.append('worktrees_dir is a folder or null')
    if config.get('language') is not None and not re.fullmatch(r'[A-Za-z][A-Za-z -]{1,30}', str(config['language'])):
        errors.append('language is a language name such as "Bulgarian", or null')
    if not isinstance(config.get('timeout_seconds'), int) or config['timeout_seconds'] < 60:
        errors.append('timeout_seconds is at least 60')
    cap = config.get('max_limit_wait_seconds', MAX_LIMIT_WAIT)
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 0:
        errors.append('max_limit_wait_seconds is a whole number of seconds from 0')
    budget = config.get('max_budget_usd')
    if budget is not None and (isinstance(budget, bool) or not isinstance(budget, (int, float)) or budget <= 0):
        errors.append('max_budget_usd is a dollar amount above 0, or null')
    if not isinstance(config.get('extra_read_dirs', []), list):
        errors.append('extra_read_dirs is a list of folders')
    if not isinstance(config.get('env_allowlist'), list):
        errors.append('env_allowlist is a list of variable names')
    return errors


def fallback_of(config):
    """The fallback second agent of these settings, or None."""
    return config.get('fallback') if config.get('fallback') in SECONDS else None


def client_problems(repo, name):
    """Why a client cannot run here (not installed, not logged in, too old), or [] when it can; what check asks."""
    import check_clients
    found = check_clients.readiness(name, repo)
    if not found['installed']:
        return [f'{name} is not installed or not on PATH']
    if found['logged_in'] is False:
        return [f'{name} is not logged in']
    if name == 'antigravity' and (why := check_clients.too_old(name, found['version'])):
        return [why]
    return []


def reports_dir(repo, config):
    return (repo / config['reports_dir']).resolve()


def worktrees_dir(repo, config):
    if config.get('worktrees_dir'):
        path = Path(config['worktrees_dir']).expanduser()
        return (path if path.is_absolute() else repo / path).resolve()
    return repo.resolve().parent / f'{repo.resolve().name}-cross-check'


# Worktrees


def listed_worktrees(repo):
    return [Path(line[len('worktree '):]) for line in git(repo, 'worktree', 'list', '--porcelain').splitlines()
            if line.startswith('worktree ')]


@contextlib.contextmanager
def worktree_lock(repo):
    """One run at a time adds or removes its worktree. Two runs of one repository at once (threads or processes) raced:
    one run's `git worktree prune` or `rmdir` of the shared folders removed what the other's `git worktree add` had just
    made (`.git/worktrees/<run>` before its `locked` file, or `.git/worktrees` itself), and that run failed."""
    path = (Path(repo) / git(repo, 'rev-parse', '--git-common-dir')).resolve() / 'cross-check-worktrees.lock'
    with open(path, 'a') as handle:
        deadline = time.monotonic() + WORKTREE_LOCK_WAIT
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise RunError(f'{path} stayed locked for {WORKTREE_LOCK_WAIT} s by another cross-check run') from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def remove_worktree(repo, base, path):
    """Remove a worktree this script made; never one outside base."""
    with worktree_lock(repo):
        unlocked_remove_worktree(repo, base, path)


def unlocked_remove_worktree(repo, base, path):
    if path.parent.resolve() != base.resolve():
        raise RunError(f'refusing to remove a worktree outside {base}: {path}')
    # Also a listed worktree whose folder is gone. No `git worktree prune`: it would remove the half made entry of a
    # worktree that anything else adds in this repository at that moment.
    if path.resolve() in [p.resolve() for p in listed_worktrees(repo)]:
        git(repo, 'worktree', 'remove', '--force', str(path))
    try:
        base.rmdir()
    except OSError:
        pass  # missing, or another run's worktree is in it


def add_worktree(repo, base, run, sha, patch=None):
    with worktree_lock(repo):
        return unlocked_add_worktree(repo, base, run, sha, patch)


def unlocked_add_worktree(repo, base, run, sha, patch):
    path = base / run
    unlocked_remove_worktree(repo, base, path)
    if path.exists():
        raise RunError(f'{path} exists and is not a worktree of this repository; move it away')
    base.mkdir(parents=True, exist_ok=True)
    try:
        git(repo, 'worktree', 'add', '-q', '--detach', str(path), sha)
        if patch is not None and patch.is_file() and patch.stat().st_size:
            git(path, 'apply', '--binary', str(patch))
            # New files of the patch count as tracked, also for Antigravity's file list and tree_state.
            git(path, 'add', '--intent-to-add', '.')
    except BaseException:
        unlocked_remove_worktree(repo, base, path)
        raise
    return path


def clean(repo, config):
    """Remove the worktrees of runs that no process runs any more; a live run's worktree stays."""
    base, reports = worktrees_dir(repo, config), reports_dir(repo, config)
    removed = []
    for path in listed_worktrees(repo):
        if path.parent.resolve() == base.resolve():
            status_file = reports / path.name / 'status.json'
            if status_file.is_file() and alive(read_status(status_file.parent)):
                continue
            remove_worktree(repo, base, path)
            removed.append(path)
    return removed


# Status


def write_status(folder, status):
    atomic_bytes(folder / 'status.json', (json.dumps(status, indent=2, ensure_ascii=False) + '\n').encode(), 0o644)
    fleet_mirror(folder, status)


def fleet_mirror(folder, status):
    """Copy the run's state to ~/.claude-fleet/runs/ (FLEET_HOME moves it), where the Fleet panel of the fleet-board
    plugin shows Codex and Antigravity runs. Best effort: a failure never stops the run."""
    try:
        runs = Path(os.environ.get('FLEET_HOME') or Path.home() / '.claude-fleet') / 'runs'
        runs.mkdir(parents=True, exist_ok=True)
        try:
            task = next((line.strip() for line in (folder / 'task.md').read_text().splitlines() if line.strip()), '')
        except OSError:
            task = ''
        repo = Path(status.get('repo') or folder)
        row = {key: status.get(key) for key in ('run', 'folder', 'repo', 'status', 'current_round', 'rounds',
                                                 'completed_round', 'created', 'pid', 'pid_started', 'error', 'waiting',
                                                 'stop_reason', 'switch')}
        row.update(project=repo.name, agents=list(agents_of(status)), task=task[:200],
                   updated=datetime.now().astimezone().isoformat(timespec='seconds'))
        atomic_bytes(runs / f"{repo.name}-{status.get('run') or folder.name}.json",
                     (json.dumps(row, ensure_ascii=False) + '\n').encode(), 0o644)
    except Exception:  # noqa: BLE001 - the panel's copy must never fail a run
        pass


def read_status(folder):
    return json.loads((folder / 'status.json').read_text())


def process_started(pid):
    """When a process started, in clock ticks since boot (field 22 of /proc/PID/stat), or None where that cannot be read.
    A pid alone can name another process once the run's process is gone, for example after a reboot."""
    try:
        # The command name (field 2) may hold spaces and parentheses, so the fields after it start at its last ")".
        return int(Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return None


def alive(status):
    """Whether a process still runs this run (its pid in status.json, on this machine, started when status.json says)."""
    pid = status.get('pid')
    if status.get('status') not in ('starting', 'running') or not isinstance(pid, int):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    started = status.get('pid_started')
    return started is None or process_started(pid) in (None, started)


def parse_block(text):
    """The counts of an answer's last cross-check-status block, or (None, why). Each of "open", "new" and "decisions"
    is a list of IDs (as the prompts ask) or a count; the IDs are kept under "ids"."""
    found = STATUS_BLOCK.findall(text or '')
    if not found:
        return None, 'no cross-check-status block'
    try:
        block = json.loads(found[-1])
    except ValueError as error:
        return None, f'the block is not JSON ({error})'
    if not isinstance(block, dict):
        return None, 'the block is not a JSON object'
    counts, ids = {}, {}
    for key in ('open', 'new', 'decisions'):
        value = block.get(key)
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            counts[key], ids[key] = len(value), value
        elif isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            counts[key] = value
        else:
            return None, f'"{key}" must be a list of IDs such as ["C-01"] (or a count)'
    return {**counts, 'ids': ids} if ids else counts, None


def result_name(round_no, agent):
    return f'{round_no:02d}-{agent}-result.md'


# Prompts


def access(worktree):
    """What Antigravity must know to read the worktree: it starts elsewhere and has only read_file."""
    listed = subprocess.run(['git', '-C', str(worktree), 'ls-files', '-z'], capture_output=True).stdout
    files = '\n'.join(name for name in listed.decode(errors='replace').split('\0')
                      if name and os.path.lexists(worktree / name))
    if len(files) > FILES_LIMIT:
        files = files[:FILES_LIMIT].rpartition('\n')[0] + '\n(the list is cut here)'
    return (f'\n\nYou can neither search nor list folders: you read one file at a time by its absolute path under {worktree}. '
            'A read outside it is refused and ends your answer, so never try one. Cite paths relative to it. Read its '
            f'AGENTS.md first. Its tracked files:\n\n<files>\n{files}\n</files>')


def tree_state(worktree):
    """The files of a worktree that differ from its commit, with their status, mode and content, to see whether an agent
    changed any."""
    listed = subprocess.run(['git', '-C', str(worktree), 'status', '--porcelain', '-z', '--no-renames', '--untracked-files=all',
                             '--ignored'], capture_output=True, check=True).stdout
    state = {}
    for entry in filter(None, listed.split(b'\0')):
        path = worktree / os.fsdecode(entry[3:])
        found = (path.lstat().st_mode, os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else None
                 ) if os.path.lexists(path) else None
        state[entry[3:].decode(errors='replace')] = entry[:2], found
    return state


def takeover(status, agent, round_no):
    """What a cross round's prompt says after the fallback took over the second role in an earlier round's place, or ''.
    The IDs stay as they were given: the replaced agent's keep their prefix, the fallback numbers its own with its own."""
    switch = status.get('switch') or {}
    if not switch or round_no < 1 or switch['round'] < 1:
        return ''
    old, new = switch['from'], switch['to']
    text = (f"\n\nIn round {switch['round']} {NAMES[new]} took over the second role from {NAMES[old]}, which hit its usage "
            f"limit. {NAMES[old]}'s points keep their IDs ({PREFIX[old]}-NN) and {NAMES[new]}'s own are "
            f'{PREFIX[new]}-NN; refer to every point by the ID it was given.')
    if agent == new:
        text += (f' The answer under <your-previous-answer> is your side\'s previous answer, written by {NAMES[old]}: '
                 f'check it like your own, keep its IDs as given and number points you add {PREFIX[new]}-NN, from '
                 f'{PREFIX[new]}-01 unless you used that prefix already.')
    return text


def prompt(folder, status, config, agent, round_no, worktree):
    agents = agents_of(status)
    # Claude Code checks the previous answer of the second role, whichever agent wrote it.
    other = 'claude' if agent != 'claude' else second_at(status, round_no - 1) if round_no else agents[1]
    apart = agent == 'antigravity'
    language = config.get('language') or 'English'
    values = {
        'AGENT': NAMES[agent], 'OTHER': NAMES[other], 'PAIR': ' and '.join(NAMES[a] for a in agents),
        'FOLDER': f'The folder {worktree}' if apart else 'Your working folder', 'ACCESS': access(worktree) if apart else '',
        'PREFIX': PREFIX[agent], 'OTHER_PREFIX': PREFIX[other], 'SHA': status['sha'],
        'CHANGES': ('with the uncommitted changes of tracked files applied' if status['with_changes'] else
                    'as committed'),
        'LANGUAGE': language, 'ROUND': str(round_no), 'ROUNDS': str(status['rounds']),
        'LAST': 'yes' if round_no == status['rounds'] else 'no',
        'TASK': (folder / 'task.md').read_text(),
    }
    if round_no == 0:
        template = (TEMPLATES / 'round-0.md').read_text()
    else:
        template = (TEMPLATES / 'round-n.md').read_text()
        values['OWN'] = (folder / result_name(round_no - 1, writer(status, round_no - 1, agent))).read_text()
        values['OTHER_RESULT'] = (folder / result_name(round_no - 1, writer(status, round_no - 1, other))).read_text()
        values['TAKEOVER'] = takeover(status, agent, round_no)
    for key, value in values.items():
        template = template.replace('{{' + key + '}}', value)
    return template


# Agent runs


class Runner:
    """Runs the agents of one cross-check run: their processes, waits for a usage limit and the status updates."""

    def __init__(self, repo, folder, config, status, sleep=time.sleep, now=datetime.now):
        self.repo, self.folder, self.config, self.status = repo, folder, config, status
        self.sleep, self.now = sleep, now
        self.lock = threading.Lock()
        self.pids = set()
        self.stopping = False

    def save(self, **changes):
        with self.lock:
            self.status.update(changes)
            write_status(self.folder, self.status)

    def command(self, agent, worktree, output):
        section = self.config[agent]
        if agent == 'claude':
            extra = []
            for item in self.config.get('extra_read_dirs') or []:
                path = Path(item).expanduser()
                path = path if path.is_absolute() else self.repo / path
                if path.is_dir():
                    extra += ['--add-dir', str(path.resolve())]
            budget = self.config.get('max_budget_usd')
            return (ar.claude_intake(section['model'], section.get('effort'), output='json') + extra
                    + ['--tools', CLAUDE_TOOLS, '--strict-mcp-config'] + (['--max-budget-usd', str(budget)] if budget is not None else []))
        if agent == 'antigravity':
            return ar.antigravity_exec(worktree, model=section['model'], effort=section.get('effort'))
        return ar.codex_exec(worktree, output, model=section['model'], effort=section.get('effort'))

    def started(self, pid):
        with self.lock:
            self.pids.add(pid)

    def stop(self):
        """Stop the agents still running (on an interruption)."""
        self.stopping = True
        with self.lock:
            pids = list(self.pids)
        for pid in pids:
            try:
                os.killpg(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass

    def take_over(self, agent, round_no, result):
        """The fallback in place of the second agent that hit a usage limit, recorded in the status; None when there is
        none, it already took over or its client is not ready (then the run waits as before)."""
        fallback = self.status.get('fallback')
        if agent == 'claude' or not fallback or fallback == agent or self.status.get('switch'):
            return None
        problems = client_problems(self.repo, fallback)
        version = None
        if not problems and fallback == 'antigravity':
            try:
                version = antigravity_version(self.repo, (fallback,))
            except RunError as error:
                problems = [str(error)]
        with self.lock:
            if problems:
                self.status['fallback_skipped'] = f'round {round_no}: ' + '; '.join(problems)
            else:
                self.status.update(agents=['claude', fallback], switch={
                    'from': agent, 'to': fallback, 'round': round_no, 'why': result.summary()})
                if version and version not in (known := self.status.get('agy_versions') or []):
                    self.status['agy_versions'] = [*known, version]
            write_status(self.folder, self.status)
        return None if problems else fallback

    def run(self, agent, round_no, worktree):
        """One side's run of a round: returns the agent that answered, its answer and block, and the usage of each
        agent that ran (the second agent and, after it hit a limit, the fallback)."""
        text = prompt(self.folder, self.status, self.config, agent, round_no, worktree)
        before = tree_state(worktree) if agent == 'antigravity' else None
        waits = retried = limit_waited = 0
        used = {}
        logs = self.folder / 'logs'
        while True:
            if self.stopping:
                raise RunError(f'{agent}: stopped')
            scratch = Path(tempfile.mkdtemp(prefix='cross-check-'))
            output = scratch / 'final.md'
            cwd, stdin = worktree, text
            try:
                if agent == 'antigravity':
                    cwd, stdin = scratch / 'start', ar.antigravity_message(text)
                    (cwd / '.agents/agents').mkdir(parents=True)
                    (cwd / f'.agents/agents/{ar.ANTIGRAVITY_AGENT}.md').write_text(ar.ANTIGRAVITY_AGENT_FILE)
                argv = self.command(agent, worktree, output)
                attempt = waits + retried
                log = logs / f"{round_no:02d}-{agent}{f'-{attempt}' if attempt else ''}.log"
                begun = time.monotonic()
                result = ar.run(argv, cwd=cwd, env_allowlist=self.config['env_allowlist'],
                                timeout=self.config['timeout_seconds'], log_path=log, stdin_text=stdin,
                                on_start=self.started)
                used[agent] = combine(used.get(agent), run_usage(result, time.monotonic() - begun))
                answer = (output.read_text() if agent == 'codex' and output.is_file() else
                          str(ar.antigravity_result(result.stdout).get('response') or '') if agent == 'antigravity' else
                          claude_answer(result.stdout))
            finally:
                shutil.rmtree(scratch, ignore_errors=True)
            after = tree_state(worktree) if before is not None else None
            if after != before:
                changed = sorted(name for name in {*before, *after} if before.get(name) != after.get(name))
                shown = ', '.join(changed[:10]) + (f' and {len(changed) - 10} more' if len(changed) > 10 else '')
                raise RunError(f'{agent}, round {round_no}: the worktree changed during its run ({shown}); its answer is not '
                               f'used (log {log})')
            if result.error == 'limit' and not self.stopping and (fallback := self.take_over(agent, round_no, result)):
                # At once, without waiting: the same round again with the fallback, which keeps the role to the end.
                agent = fallback
                text = prompt(self.folder, self.status, self.config, agent, round_no, worktree)
                before = tree_state(worktree) if agent == 'antigravity' else None
                waits = retried = limit_waited = 0
                continue
            if result.error == 'limit' and waits < LIMIT_WAITS and not self.stopping:
                waits += 1
                seconds = (result.reset if result.reset is not None else ar.LIMIT_WAIT) + 60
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
            if result.error and agent == 'claude' and over_budget(result.stdout):
                raise RunError(f"claude, round {round_no}: reached max_budget_usd (${self.config['max_budget_usd']}) "
                               f'of {CONFIG}; raise it there before resume (log {log})')
            if result.error:
                raise RunError(f'{agent}, round {round_no}: {result.summary()} (log {log})')
            block, why = parse_block(answer)
            if block is None and agent == 'antigravity' and isinstance(
                    denied := ar.antigravity_result(result.stdout).get('denied_actions'), list) and denied:
                names = ', '.join(sorted({str(d.get('action')) for d in denied if isinstance(d, dict)}))
                why += f'; a refused action ({names}) ended the answer'
            if block is None and not retried:
                retried = 1
                text += INVALID.format(why=why)
                continue
            if block is None:
                raise RunError(f'{agent}, round {round_no}: {why} twice (log {log})')
            return agent, answer, block, used


def claude_answer(stdout):
    """Claude Code's final message: the "result" of its JSON output (the whole output when it is not JSON)."""
    data = ar.claude_result(stdout)
    return data['result'] if isinstance(data, dict) and isinstance(data.get('result'), str) else stdout


def over_budget(stdout):
    """Whether Claude Code stopped at --max-budget-usd."""
    data = ar.claude_result(stdout)
    return isinstance(data, dict) and data.get('subtype') == 'error_max_budget_usd'


def run_usage(result, seconds):
    """What one agent run used: its time, and what its client reports. steps: Claude Code's turns, the commands Codex
    ran (from its --json events) or the tools Antigravity called. tokens are None when the client says nothing; only Claude Code gives a cost. Tokens by
    kind as Claude Code counts them: input without the cached part, cache read, cache write, output (Codex's
    input_tokens include cached_input_tokens and cache_write_input_tokens, which Codex 0.171 reports)."""
    used = ar.usage(result) or {}
    kinds = {}
    if result.argv[0] == 'claude':
        data = ar.claude_result(result.stdout) or {}
        steps = data.get('num_turns')
        counts = data.get('usage') if isinstance(data.get('usage'), dict) else {}
        kinds = {kind: counts[key] for kind, key in TOKEN_KINDS.items() if isinstance(counts.get(key), int)}
    elif result.argv[0] == 'agy':
        updates = [ar.json_event(line).get('step_update') for line in result.stdout.splitlines()]
        steps = len({u.get('step_index') for u in updates if isinstance(u, dict) and u.get('step_type') == 'tool'})
        counts = ar.antigravity_result(result.stdout).get('usage')
        counts = counts if isinstance(counts, dict) else {}
        kinds = {kind: counts[kind] for kind in ('input_tokens', 'cache_read_tokens', 'output_tokens')
                 if isinstance(counts.get(kind), int)}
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


def combine(total, used):
    """Two usage records added up; a value only one of them has is kept as it is."""
    if total is None:
        return dict(used)
    return {key: total.get(key) if used.get(key) is None else used[key] if total.get(key) is None
            else round(total[key] + used[key], 6) for key in {*total, *used}}


def duration(seconds):
    seconds = round(seconds or 0)
    return f'{seconds // 60}m {seconds % 60:02d}s' if seconds >= 60 else f'{seconds}s'


def describe(used):
    parts = [duration(used.get('seconds'))]
    if used.get('tokens') is not None:
        parts.append(f"{used['tokens']:,} tokens")
    if used.get('cost_usd') is not None:
        parts.append(f"${used['cost_usd']:.2f}")
    if used.get('steps') is not None:
        parts.append(f"{used['steps']} steps")
    if (used.get('runs') or 1) > 1:
        parts.append(f"{used['runs']} runs")
    return ', '.join(parts)


def usage_table(status):
    """What each agent used over the whole run, as a Markdown table, and the run's time (the two sides of a round run
    side by side, so a round takes as long as its slower side; a second agent and the fallback that took over from it
    run one after the other); [] before a round has finished."""
    rounds = status.get('usage') or {}
    totals = {}
    for agents in rounds.values():
        for agent, used in agents.items():
            totals[agent] = combine(totals.get(agent), used)
    if not totals:
        return []
    rows = ['| Agent | Model | Effort | Time | Tokens | Cost | Steps |', '|---|---|---|---|---|---|---|']
    for agent in (a for a in members(status) if a in totals):
        used, section = totals[agent], status.get(agent) or {}
        cost = '—' if used.get('cost_usd') is None else f"${used['cost_usd']:.2f}"
        rows.append(f"| {NAMES[agent]} | {section.get('model') or '—'} | {section.get('effort') or 'default'} | "
                    f"{duration(used.get('seconds'))} | "
                    f"{'—' if used.get('tokens') is None else format(used['tokens'], ',')} | {cost} | "
                    f"{'—' if used.get('steps') is None else used['steps']} |")
    wall = sum(max((agents.get('claude') or {}).get('seconds') or 0,
                   sum(u.get('seconds') or 0 for a, u in agents.items() if a != 'claude'))
               for agents in rounds.values() if agents)
    last = max(map(int, rounds))
    elapsed = status.get('elapsed_seconds')
    rows.append(f"run time: {duration(wall)}, round{'s 0-' if last else ' '}{last}"
                + (f'; from start to end {duration(elapsed)}' if elapsed is not None else ''))
    if (line := switch_line(status)):
        rows.append(line)
    for agent, seconds in sorted((status.get('waited_seconds') or {}).items()):
        rows.append(f'{NAMES[agent]} waited {duration(seconds)} for its usage limit')
    for agent in (a for a in members(status) if a in totals):
        kinds = [f"{totals[agent][kind]:,} {kind.removesuffix('_tokens').replace('_', ' ')}" for kind in TOKEN_KINDS
                 if totals[agent].get(kind) is not None]
        if kinds:
            rows.append(f"{NAMES[agent]} tokens: {', '.join(kinds)}")
    return rows


def switch_line(status):
    """From which round the fallback answered in the second agent's place and why, or None."""
    switch = status.get('switch')
    if not switch:
        return None
    return (f"fallback: {NAMES[switch['to']]} took over from {NAMES[switch['from']]} in round {switch['round']} and kept "
            f"the second role to the end; why: {switch['why']}")


def points_table(status):
    """The points each agent's status block gave per round: open, new and decisions; [] before a round has finished."""
    blocks = status.get('blocks') or {}
    if not blocks:
        return []
    shown = members(status)
    rows = ['| Round | ' + ' | '.join(f'{NAMES[a]} open / new / decisions' for a in shown) + ' |',
            '|---|' + '---|' * len(shown)]
    for round_no, agents in sorted(blocks.items(), key=lambda item: int(item[0])):
        cells = [' / '.join(str(agents[a].get(k, '—')) for k in ('open', 'new', 'decisions')) if a in agents else '—'
                 for a in shown]
        rows.append(f"| {round_no} | {' | '.join(cells)} |")
    return rows


def moved(status):
    """Whether the repository's HEAD has moved since the checked commit, and which files changed; None when it has
    not or Git cannot tell."""
    repo, sha = Path(status['repo']), status['sha']
    head = git(repo, 'rev-parse', 'HEAD', check=False)
    if not head or head == sha:
        return None
    if git(repo, 'merge-base', sha, head, check=False) != sha:
        return f'code moved: HEAD {head[:12]} does not descend from the checked commit {sha[:12]}'
    count = git(repo, 'rev-list', '--count', f'{sha}..{head}', check=False)
    files = git(repo, 'diff', '--name-only', sha, head, check=False).splitlines()
    shown = ', '.join(files[:10]) + (f' and {len(files) - 10} more' if len(files) > 10 else '')
    plural = '' if count == '1' else 's'
    return f'code moved: HEAD {head[:12]} is {count} commit{plural} after the checked commit; changed: {shown or "nothing"}'


def header(status, config, agent, round_no):
    section = config[agent]
    return (f"<!-- cross-check {status['run']}: round {round_no}, {agent}, model {section['model']}, effort "
            f"{section.get('effort') or 'default'}, commit {status['sha']}"
            f"{', with uncommitted changes' if status['with_changes'] else ''} -->\n\n")


def rounds(repo, folder, config, status, sleep=time.sleep):
    """Run the rounds left in a run, in a worktree removed at the end; returns the status."""
    # The run keeps its agents and their models and effort, also on resume after the settings changed.
    config = {**config, **{agent: status[agent] for agent in (*members(status), status.get('fallback')) if agent in status}}
    base = worktrees_dir(repo, config)
    runner = Runner(repo, folder, config, status, sleep=sleep)
    patch = folder / 'changes.patch' if status['with_changes'] else None
    worktree = None
    previous = signal.getsignal(signal.SIGTERM) if threading.current_thread() is threading.main_thread() else None

    def terminated(signum, frame):
        raise KeyboardInterrupt

    if previous is not None:
        signal.signal(signal.SIGTERM, terminated)
    begun = time.monotonic()
    try:
        worktree = add_worktree(repo, base, status['run'], status['sha'], patch)
        runner.save(status='running', error=None, worktree=str(worktree), pid=os.getpid(),
                    pid_started=process_started(os.getpid()))
        for round_no in range(status['completed_round'] + 1, status['rounds'] + 1):
            runner.save(current_round=round_no)
            # The second agent of this round: after the fallback took over, the fallback.
            agents = agents_of(status)
            with ThreadPoolExecutor(max_workers=len(agents)) as pool:
                futures = [pool.submit(runner.run, agent, round_no, worktree) for agent in agents]
                try:
                    answers = [future.result() for future in futures]
                except BaseException:
                    runner.stop()
                    raise
            for agent, answer, _, _ in answers:
                atomic_bytes(folder / result_name(round_no, agent),
                             (header(status, config, agent, round_no) + answer.strip() + '\n').encode(), 0o644)
            blocks = {agent: block for agent, _, block, _ in answers}
            used = {}
            for _, _, _, by_agent in answers:
                for agent, value in by_agent.items():
                    used[agent] = combine(used.get(agent), value)
            runner.save(completed_round=round_no, current_round=None,
                        blocks={**status.get('blocks', {}), str(round_no): blocks},
                        usage={**status.get('usage', {}), str(round_no): used})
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
    finally:
        if worktree is not None:
            remove_worktree(repo, base, worktree)
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
        # A resumed run adds its own time; the pause between the two is not counted.
        runner.save(worktree=None, pid=None, pid_started=None,
                    elapsed_seconds=round((status.get('elapsed_seconds') or 0) + time.monotonic() - begun, 1))
    return status


# Commands


def start(repo, config, task, name=None, max_rounds=None, with_changes=False, ref=None, efforts=None, now=None,
          sleep=time.sleep):
    """Start a run; efforts maps an agent to its effort for this run, in place of the settings'."""
    if not task.strip():
        raise RunError('the task is empty')
    efforts = {a: e for a, e in (efforts or {}).items() if e is not None}
    agents, fallback = pair(config), fallback_of(config)
    taking_part = (*agents, *([fallback] if fallback else []))
    if (absent := [a for a in efforts if a not in taking_part]):
        raise RunError(f"{', '.join(absent)}: not an agent of this run ({' and '.join(taking_part)})")
    config = {**config, **{a: {**config[a], 'effort': e} for a, e in efforts.items()}}
    errors = [f'{a} effort: {why}' for a, e in efforts.items() if (why := ar.effort_error(a, config[a]['model'], e))]
    if errors:
        raise RunError('; '.join(errors))
    switch = None
    if fallback and (problems := client_problems(repo, agents[1])) and not client_problems(repo, fallback):
        # The second agent's client cannot run here but the fallback's can: the fallback answers from round 0.
        switch = {'from': agents[1], 'to': fallback, 'round': 0, 'why': '; '.join(problems)}
        agents = ('claude', fallback)
    version = antigravity_version(repo, agents)
    sha = git(repo, 'rev-parse', '--verify', f'{ref or "HEAD"}^{{commit}}')
    reports = reports_dir(repo, config)
    run = run_id(reports, slug(name or task), now)
    folder = reports / run
    atomic_bytes(folder / 'task.md', (task.rstrip() + '\n').encode(), 0o644)
    warnings = []
    dirty = git(repo, 'diff', 'HEAD', '--name-only')
    untracked = len(git(repo, 'ls-files', '--others', '--exclude-standard').splitlines())
    if with_changes and ref:
        raise RunError('--with-changes applies to HEAD only, not to --ref')
    if with_changes:
        # As bytes: git() strips its output, and a patch may end with an empty context line.
        patch = subprocess.run(['git', '-C', str(repo), 'diff', 'HEAD', '--binary'], capture_output=True)
        if patch.returncode:
            raise RunError(f'git diff HEAD --binary: {patch.stderr.decode(errors="replace").strip()}')
        atomic_bytes(folder / 'changes.patch', patch.stdout, 0o644)
    elif dirty and not ref:
        warnings.append(f'{len(dirty.splitlines())} tracked files have uncommitted changes that are not checked '
                        '(use --with-changes)')
    if untracked:
        warnings.append(f'{untracked} untracked files are not checked')
    status = {'run': run, 'folder': str(folder), 'repo': str(repo), 'ref': ref or 'HEAD', 'sha': sha,
              'with_changes': with_changes, 'warnings': warnings, 'created': (now or datetime.now()).isoformat(
                  timespec='seconds'),
              'rounds': config['rounds'] if max_rounds is None else max_rounds, 'completed_round': -1,
              'agents': list(agents), 'fallback': fallback, **({'switch': switch} if switch else {}),
              **{a: config[a] for a in taking_part}, 'status': 'starting', 'pid': os.getpid(),
              'pid_started': process_started(os.getpid()),
              **({'agy_versions': [version]} if version else {})}
    if status['rounds'] < 0:
        raise RunError('--rounds is a whole number from 0')
    write_status(folder, status)
    print(f'cross-check {run}: {folder}', flush=True)
    for warning in warnings:
        print(f'warning: {warning}', flush=True)
    if switch:
        print(f"fallback: {fallback} from round 0, because {switch['why']}", flush=True)
    return rounds(repo, folder, config, status, sleep=sleep)


def antigravity_version(repo, agents):
    """The version of agy when it takes part in a run, else None; refuses one whose limits were not probed."""
    if 'antigravity' not in agents:
        return None
    import check_clients
    executable = shutil.which(check_clients.EXECUTABLES['antigravity'])
    version = check_clients.client_version(executable, repo, 20) if executable else None
    if (why := check_clients.too_old('antigravity', version)):
        raise RunError(f"{why} (found {version or 'none'})")
    return version


def find_run(repo, config, run=None):
    reports = reports_dir(repo, config)
    if run:
        folder = Path(run) if Path(run).is_absolute() else reports / Path(run).name
        if not (folder / 'status.json').is_file():
            raise RunError(f'no cross-check run {run} in {reports}')
        return folder
    found = sorted(p.parent for p in reports.glob('*/status.json')) if reports.is_dir() else []
    if not found:
        raise RunError(f'no cross-check run in {reports}')
    return found[-1]


def resume(repo, config, run, sleep=time.sleep):
    folder = find_run(repo, config, run)
    status = read_status(folder)
    if status.get('status') == 'done':
        return status
    if alive(status):
        raise RunError(f"{status['run']} is still running (pid {status['pid']}); wait for it or stop that process")
    version, known = antigravity_version(repo, agents_of(status)), status.get('agy_versions') or []
    if version and version not in known:
        status['agy_versions'] = [*known, version]
    return rounds(repo, folder, config, status, sleep=sleep)


def summary(status):
    folder = Path(status['folder'])
    lines = [f"cross-check {status['run']}: {status['status']}", f'folder: {folder}',
             f"commit: {status['sha']}{' + uncommitted changes' if status['with_changes'] else ''}",
             (f"finished: round 0 and {status['completed_round']} of {status['rounds']} cross rounds"
              if status['completed_round'] >= 0 else f"finished: nothing yet ({status['rounds']} cross rounds planned)")]
    if status.get('stop_reason'):
        lines.append(f"stop: {status['stop_reason']}")
    if status.get('current_round') is not None:
        lines.append(f"running: round {status['current_round']}")
    for agent, until in (status.get('waiting') or {}).items():
        lines.append(f'waiting: {agent} for its usage limit until {until}')
    if status.get('fallback') and not status.get('switch'):
        lines.append(f"fallback: {status['fallback']} if {agents_of(status)[1]} hits its usage limit")
    if (line := switch_line(status)):
        lines.append(line)
    if status.get('fallback_skipped'):
        lines.append(f"fallback not ready, waited instead: {status['fallback_skipped']}")
    if status.get('error'):
        lines.append(f"error: {status['error']}")
    if status['completed_round'] >= 0:
        last = status['completed_round']
        lines.append('last results: ' + ', '.join(str(folder / result_name(last, writer(status, last, a)))
                                                  for a in agents_of(status)))
    for round_no, agents in sorted((status.get('usage') or {}).items(), key=lambda item: int(item[0])):
        lines.append(f'usage round {round_no}: ' + '; '.join(f'{a} {describe(agents[a])}' for a in members(status)
                                                             if a in agents))
    for table in (usage_table(status), points_table(status)):
        if table:
            lines += ['', *table]
    change = moved(status)
    if change:
        lines += ['', change]
    lines += [f'warning: {w}' for w in status.get('warnings', [])]
    return '\n'.join(lines)


def check(repo, second=None, fallback=None):
    """Why the full mode cannot run here, or [] when it can. A second agent whose client cannot run does not count when
    the fallback's can: start then runs the fallback from round 0."""
    problems = []
    if git(repo, 'rev-parse', '--is-inside-work-tree', check=False) != 'true':
        return ['not a Git repository']
    config = {'second': second}
    try:
        config = load_config(repo, second, fallback)
    except RunError as error:
        problems.append(str(error))
    # With unreadable settings and no choice, the second agent is not known.
    readable = not problems
    for name in pair(config) if readable or second else ('claude',):
        found = client_problems(repo, name)
        if found and name != 'claude' and readable and (spare := fallback_of(config)) and not client_problems(repo, spare):
            continue
        problems += found
    return problems


def login_warning(repo, config, now=None):
    """A warning when Claude Code's stored sign-in ends before a run could end (every round at its timeout), or
    None. Claude Code 2.1.318 and later report the end as loginExpiresAt in `claude auth status`."""
    try:
        result = subprocess.run(['claude', 'auth', 'status'], cwd=repo, capture_output=True, text=True, timeout=20,
                                stdin=subprocess.DEVNULL)
        data = json.loads(result.stdout[result.stdout.index('{'):])
        ends = datetime.fromisoformat(data['loginExpiresAt'].replace('Z', '+00:00'))
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError):
        return None
    longest = timedelta(seconds=(config['rounds'] + 1) * config['timeout_seconds'])
    now = now or datetime.now(timezone.utc)
    if ends - now >= longest:
        return None
    return (f"warning: Claude Code's sign-in ends at {ends.astimezone().isoformat(timespec='minutes')}, before a run "
            f'could end (up to {duration(longest.total_seconds())}); run `claude auth login` first')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    begin = sub.add_parser('start', help='start a run; the task comes on stdin or from --task-file')
    begin.add_argument('--task-file')
    begin.add_argument('--name')
    begin.add_argument('--rounds', type=int)
    begin.add_argument('--with-changes', action='store_true')
    begin.add_argument('--ref')
    begin.add_argument('--effort', help='effort of both agents and the fallback for this run (default: config/cross-check.json)')
    for agent in AGENTS:
        begin.add_argument(f'--{agent}-effort', help=f'effort of {agent} for this run (overrides --effort)')
    again = sub.add_parser('resume', help='continue a run from its last finished round')
    again.add_argument('run')
    show = sub.add_parser('status', help='where a run is (the newest without RUN)')
    show.add_argument('run', nargs='?')
    sub.add_parser('clean', help='remove leftover worktrees of this project')
    ready = sub.add_parser('check', help='exit 0 when the full mode can run here')
    for command in (begin, ready):
        command.add_argument('--second', choices=SECONDS, help='the second agent (default: config/cross-check.json, else codex)')
        command.add_argument('--fallback', choices=(*SECONDS, 'none'),
                             help='the agent that takes over at once when the second agent hits its usage limit '
                                  '(default: config/cross-check.json, else none)')
    args = parser.parse_args(argv)
    repo = ROOT
    try:
        if args.command == 'check':
            problems = check(repo, args.second, args.fallback)
            if problems:
                print('\n'.join(problems))
                return 1
            config = load_config(repo, args.second, args.fallback)
            print('full mode: ready', f"rounds: {config['rounds']}", sep='\n')
            second, fallback = pair(config)[1], fallback_of(config)
            for agent in (*pair(config), *([fallback] if fallback else [])):
                ready = ('' if agent == 'claude' else
                         f"; {'not ready: ' + '; '.join(found) if (found := client_problems(repo, agent)) else 'ready'}")
                print(f"{'fallback ' if agent == fallback else ''}{agent}: {NAMES[agent]}, model {config[agent]['model']}, "
                      f"effort {config[agent].get('effort') or 'default'}"
                      + (f", at most ${config['max_budget_usd']} per round"
                         if agent == 'claude' and config.get('max_budget_usd') is not None else '') + ready)
            if fallback and client_problems(repo, second):
                print(f'start uses the fallback {fallback} from round 0')
            elif fallback:
                print(f'fallback: {fallback} takes over at once if {second} hits its usage limit')
            if (warning := login_warning(repo, config)):
                print(warning)
            return 0
        config = load_config(repo, getattr(args, 'second', None), getattr(args, 'fallback', None))
        if args.command == 'start':
            task = Path(args.task_file).read_text() if args.task_file else sys.stdin.read()
            efforts = {a: getattr(args, f'{a}_effort') or (args.effort if a in (*pair(config), fallback_of(config)) else None)
                       for a in AGENTS}
            status = start(repo, config, task, args.name, args.rounds, args.with_changes, args.ref, efforts)
        elif args.command == 'resume':
            status = resume(repo, config, args.run)
        elif args.command == 'status':
            status = read_status(find_run(repo, config, args.run))
            if not args.run:
                others = [folder.name for folder in sorted(reports_dir(repo, config).glob('*'))
                          if folder.name != status['run'] and (folder / 'status.json').is_file()
                          and alive(read_status(folder))]
                if others:
                    print('also running: ' + ', '.join(others) + ' (status RUN shows one)')
        else:
            removed = clean(repo, config)
            print('\n'.join(f'removed {p}' for p in removed) or 'no leftover worktrees')
            return 0
    except RunError as error:
        print(f'cross-check: {error}', file=sys.stderr)
        return 1
    print(summary(status))
    return 0 if status['status'] in ('done', 'running', 'starting') else 1


if __name__ == '__main__':
    sys.exit(main())
