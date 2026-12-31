#!/usr/bin/env python3
"""Keep parallel sessions out of each other's way. Claude Code hook (PreToolUse of the editing tools and Bash, SessionStart,
UserPromptSubmit);
OpenCode calls it from the pack's .opencode/plugins/agent-pack-session-guard/index.ts before edit, write, patch and shell,
and Codex from the generated .codex/hooks.json (PreToolUse of apply_patch and Bash).

- One folder, one session. The first session that edits files of a Git checkout or worktree, or runs a git command that
  changes it, holds that folder. Another live session is refused there and gets the command for a worktree of its own.
  Nothing is moved or stashed. The folder is free once the holder's process ended, or once the holder changed nothing
  there for idle_minutes and left no uncommitted changes.
- The same file in another worktree: the session is told once, before the edit, or at `git commit` for files that were
  changed through the shell. Git is the source, so changes of any client count.
- One issue, one branch. `claim N` gives an issue to the branch of the folder, or refuses when another branch has it; a
  branch name that starts with the number (fix/123-title) claims it at the first edit, and there a taken issue is only
  named. A claim ends when its branch was merged or deleted, or after claim_hours without an edit or a commit.
- A session may ask the holder of an issue to hand it over, with a reason. The holder answers yes or no with a reason; after
  a no the requester may appeal once and the second answer is final. The request is in the shared file, so the guard hook of
  every client shows it to the holder at its next tool call. A yes moves the claim to the requester in one step. Nobody
  answering within transfer_answer_minutes, or a final no, goes to the user with both reasons; nothing is granted by itself.
- SessionStart shows a card of each other live session: its folder, the issues it works on now, plans next and has
  finished; then the issues of branches without a live session. At a later user message (UserPromptSubmit) the session is
  told once what another one claimed, planned, finished or gave up since. `plan N` only warns: a planned issue can be
  claimed by anyone. sessions.cards_command gives the cards of a project with a register of its own.

The holders and claims are in <git common dir>/agent-pack-sessions.json, which all worktrees of a repository share. The settings are
`sessions` of config/agent-pack.json; AGENT_PACK_SESSION_GUARD=0 turns the hook off. A problem of the hook's own never
stops a tool call: it prints {} and exits 0. An edit made through the shell is seen only at the next git command.

Usage:
  session_guard.py --hook              # stdin: the hook's JSON input
  session_guard.py --hook --client opencode   # stdin: {tool, input, sessionID, pid, directory} from the plugin
  session_guard.py --hook --client codex      # stdin: Codex's hook input
  session_guard.py status              # who holds which folder of this repository
  session_guard.py release [FOLDER]    # give a folder (default: this one) free; for the user to decide
  session_guard.py claim N [N ...]     # take these issues for this folder's branch: all or, with exit 1, none
  session_guard.py unclaim N [N ...]   # give them free
  session_guard.py done N [N ...]      # they are finished: give them free and show them as done (a merge commit does so itself)
  session_guard.py plan N [N ...]      # this session wants them next: a warning for the others, no lock
  session_guard.py unplan N [N ...]    # it does not
  session_guard.py transfer-request N --reason TEXT    # ask the branch that holds issue N to hand it over
  session_guard.py transfer-answer N yes|no --reason TEXT [--patch PATH]   # the holder answers
  session_guard.py transfer-appeal N --reason TEXT     # after a no: one appeal, whose answer is final
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
from check_memory import matches  # noqa: E402 (after dont_write_bytecode)
from preflight import resolved_pr_base  # noqa: E402
from session_work import PROC, argv_of  # noqa: E402
from worktrees import worktree_items  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STATE = 'agent-pack-sessions.json'
DEFAULTS: dict[str, Any] = {'same_folder': 'block', 'same_file': 'warn', 'idle_minutes': 30, 'recent_days': 3,
                            'ignore_paths': [], 'claim_from_branch': True, 'claim_hours': 24, 'transfer_answer_minutes': 30,
                            'cards_command': ''}
# `manager` of config/agent-pack.json: the marks are used percent of Claude Code's five-hour and weekly window.
MANAGER: dict[str, Any] = {'max_sessions': 3, 'stop_at_percent': {'5h': 85, '7d': 95}, 'handoff_at_percent': {'5h': 95, '7d': 98}}
MODES = {'same_folder': ('block', 'warn', 'off'), 'same_file': ('warn', 'off')}
EDITS = ('Edit', 'Write', 'MultiEdit', 'NotebookEdit')
# git commands that change the files, the index or the branch of the folder they run in.
CHANGES = {'add', 'am', 'apply', 'checkout', 'checkout-index', 'cherry-pick', 'clean', 'commit', 'merge', 'mv', 'pull', 'rebase', 'reset',
           'restore', 'revert', 'rm', 'stash', 'switch'}
PREVIEW_N = {'add', 'clean', 'mv', 'rm'}   # here -n is --dry-run; for commit, merge and others it means something else
PREVIEW_APPLY = {'--check', '--stat', '--numstat', '--summary'}
SHELL_WORDS = {'if', 'then', 'else', 'elif', 'while', 'until', 'do', '!', '{', 'time', 'command', 'exec', 'env'}
BUDGET = 6.0         # seconds for all Git calls of one hook run, below the hook's timeout of 10 in .claude/settings.json
GIT_TIME = 4.0       # seconds for one Git call
CLAIM_TIME = 1.5     # seconds of BUDGET that the look into the other worktrees leaves for the claims
RECHECK = 600        # seconds until a file that was clean elsewhere is looked up again
LOCK_WAIT = 2.0
ISSUE = re.compile(r'[1-9][0-9]{0,8}')   # an issue number as the state keeps it
PATCHED = re.compile(r'^\*\*\* (?:(?:Add|Update|Delete) File|Move to): ([^\r\n]+)', re.M)   # the files of a patch
KEEP = 7 * 86400     # seconds a session's list of checked files is kept
STATES = ('asked', 'declined', 'appealed', 'final', 'granted')   # of a transfer request
PENDING = ('asked', 'appealed')   # the holder's answer is awaited
TOLD_AGAIN = 300     # seconds until the holder is shown an unanswered request again
REASON_MAX = 500
CARDS_TIME = 3.0     # seconds for sessions.cards_command, inside BUDGET
CARD_LINES = 10      # of the cards, and of the news
CARD_ISSUES = 5      # issues with a title in one line, and finished ones in a card
DONE_KEPT = 20       # finished issues a session's record keeps
TITLE_MAX = 70
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n.*?\n\s*\2(?=\n|$)", re.S)


def guard_settings(config: dict[str, Any]) -> dict[str, Any]:
    """`sessions` of config/agent-pack.json over the defaults; raises ValueError."""
    own = config.get('sessions', {})
    if not isinstance(own, dict):
        raise ValueError('sessions must be an object')
    if unknown := sorted(set(own) - set(DEFAULTS)):
        raise ValueError(f"unknown sessions key {', '.join(unknown)}; known: {', '.join(DEFAULTS)}")
    found = {**DEFAULTS, **own}
    for key, known in MODES.items():
        if found[key] not in known:
            raise ValueError(f"sessions.{key} is one of {', '.join(known)}")
    if not isinstance(found['claim_from_branch'], bool):
        raise ValueError('sessions.claim_from_branch is true or false')
    for key in ('idle_minutes', 'recent_days', 'claim_hours', 'transfer_answer_minutes'):
        if isinstance(found[key], bool) or not isinstance(found[key], int) or found[key] <= 0:
            raise ValueError(f'sessions.{key} is a whole number above 0')
    if not isinstance(found['ignore_paths'], list) or not all(isinstance(item, str) and item for item in found['ignore_paths']):
        raise ValueError('sessions.ignore_paths is a list of globs')
    if not isinstance(found['cards_command'], str):
        raise ValueError('sessions.cards_command is a shell command (a string)')
    return found


def manager_settings(config: dict[str, Any]) -> dict[str, Any]:
    """`manager` of config/agent-pack.json over the defaults (scripts/manager.py uses it); raises ValueError."""
    own = config.get('manager', {})
    if not isinstance(own, dict):
        raise ValueError('manager must be an object')
    if unknown := sorted(set(own) - set(MANAGER)):
        raise ValueError(f"unknown manager key {', '.join(unknown)}; known: {', '.join(MANAGER)}")
    found = {**MANAGER, **own}
    if type(found['max_sessions']) is not int or found['max_sessions'] < 1:
        raise ValueError('manager.max_sessions is a whole number above 0')
    for key in ('stop_at_percent', 'handoff_at_percent'):
        if not isinstance(found[key], dict) or set(found[key]) - set(MANAGER[key]) \
                or not all(finite(value) and 0 < value <= 100 for value in found[key].values()):
            raise ValueError(f'manager.{key} gives 5h and 7d a percent above 0, up to 100')
        found[key] = {**MANAGER[key], **found[key]}
    if any(found['stop_at_percent'][name] > found['handoff_at_percent'][name] for name in MANAGER['stop_at_percent']):
        raise ValueError('manager.stop_at_percent is not above manager.handoff_at_percent')
    return found


def settings(root: Path | None = None) -> dict[str, Any]:
    """guard_settings of root's config; the defaults when it is missing or invalid (the sync names the error)."""
    try:
        return guard_settings(json.loads(((root or ROOT) / 'config/agent-pack.json').read_text(encoding='utf-8')))
    except (OSError, ValueError, AttributeError):
        return dict(DEFAULTS)


deadline: float | None = None   # time.monotonic() at which this hook run starts no more Git calls
gave_up = False                 # a Git call of this hook run took too long, so an empty answer may be wrong


def time_left() -> float:
    return GIT_TIME if deadline is None else min(GIT_TIME, deadline - time.monotonic())


def git(folder: Path | str, *args: str) -> str | None:
    """Output of a read-only git command in folder, or None when it fails or the hook's time is over."""
    global gave_up
    if (limit := time_left()) <= 0:
        gave_up = True
        return None
    try:
        done = subprocess.run(['git', '--no-optional-locks', '-C', str(folder), '-c', 'core.quotepath=off', *args],
                              capture_output=True, text=True, errors='replace', timeout=limit)
    except subprocess.TimeoutExpired:
        gave_up = True
        return None
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def repository(path: Path) -> tuple[Path, Path] | None:
    """(top folder of the checkout or worktree, common Git folder) of a path that may not exist yet."""
    while not path.is_dir():
        if path == path.parent:
            return None
        path = path.parent
    found = (git(path, 'rev-parse', '--path-format=absolute', '--show-toplevel', '--git-common-dir') or '').splitlines()
    return (Path(found[0]), Path(found[1])) if len(found) == 2 else None


# The session

def started(pid: int) -> str | None:
    """When the process began, in the system's own notation, or None when it does not run: a pid is used again. Raises
    subprocess.TimeoutExpired when ps does not answer in time."""
    if PROC.is_dir():
        try:
            return (PROC / str(pid) / 'stat').read_text().rpartition(')')[2].split()[19]
        except (OSError, IndexError):
            return None
    try:
        return subprocess.run(['ps', '-o', 'lstart=', '-p', str(pid)], capture_output=True, text=True,
                              timeout=max(0.1, time_left())).stdout.strip() or None
    except OSError:
        return None


def client_pid() -> int:
    """The Claude Code process that runs this hook: the nearest one above it, else the direct parent."""
    return claude_above() or os.getppid()


def claude_above() -> int | None:
    return client_above('claude')[0]


def client_above(name: str) -> tuple[int | None, list[str]]:
    """(pid, command line) of the nearest process above this one that runs the client, or (None, [])."""
    pid = os.getppid()
    while pid > 1:
        try:
            if PROC.is_dir():
                argv, above = argv_of(pid), (PROC / str(pid) / 'stat').read_text().rpartition(')')[2].split()[1]
            else:
                above, *argv = subprocess.run(['ps', '-o', 'ppid=,args=', '-p', str(pid)], capture_output=True, text=True,
                                              timeout=max(0.1, time_left())).stdout.split()
            if any(os.path.basename(part) == name for part in argv[:2]):
                return pid, argv
            pid = int(above)
        except (OSError, IndexError, ValueError, subprocess.SubprocessError):
            break
    return None, []


def me(event: dict[str, Any]) -> dict[str, Any]:
    session = str(event.get('session_id') or '')
    if holder := event.get('holder'):   # another client's, see from_opencode() and from_codex()
        return {'session': session, **holder, 'start': started(holder['pid'])}
    pid = client_pid()
    return {'session': session, 'pid': pid, 'start': started(pid)}


def identity(holder: dict[str, Any]) -> tuple[Any, ...]:
    """One Claude Code session is one process: after /clear it has a new id, and one id can be resumed in two live
    processes. One OpenCode or Codex app server runs many sessions, so there the session's id (thread) counts too."""
    return holder.get('pid'), holder.get('start'), holder.get('thread')


def same(one: dict[str, Any], other: dict[str, Any]) -> bool:
    return identity(one) == identity(other)


def files_key(mine: dict[str, Any]) -> str:
    return ':'.join(str(part) for part in identity(mine) if part is not None)


def named(holder: dict[str, Any]) -> str:
    return f"{holder.get('client', 'OpenCode')} session {holder['thread']}" if holder.get('thread') else f"pid {holder['pid']}"


def alive(holder: dict[str, Any]) -> bool:
    """Its process runs. The end of a session does not show while its server runs, so there one that changed nothing for
    idle_minutes has ended."""
    pid = holder.get('pid')
    if holder.get('thread') and time.time() - float(holder.get('at') or 0) > settings()['idle_minutes'] * 60:
        return False
    try:
        return isinstance(pid, int) and bool(holder.get('start')) and started(pid) == holder['start']
    except subprocess.TimeoutExpired:
        return True   # not known to have ended, so its folder is not taken


# The state file

def finite(value: Any) -> bool:
    """A number (not a bool) that is a finite float: a hand-edited state file may hold 10**400 or NaN."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def read_state(common: Path) -> tuple[str, dict[str, Any]]:
    """(text, state) of the file, which is always replaced as a whole; ('', an empty state) when it cannot be read."""
    try:
        text = (common / STATE).read_text(encoding='utf-8')
        data = json.loads(text)
        if not all(isinstance(data[key], dict) and all(isinstance(item, dict) for item in data[key].values())
                   for key in ('folders', 'files')):
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError):
        text, data = '', {'folders': {}, 'files': {}}
    claims = data.get('claims')
    data['claims'] = {number: item for number, item in (claims if isinstance(claims, dict) else {}).items()
                      if ISSUE.fullmatch(number) and isinstance(item, dict)}
    transfers = data.get('transfers')
    data['transfers'] = {number: item for number, item in (transfers if isinstance(transfers, dict) else {}).items()
                         if ISSUE.fullmatch(number) and isinstance(item, dict) and item.get('state') in STATES
                         and isinstance(item.get('requester'), dict) and isinstance(item.get('holder'), dict)
                         and isinstance(item.get('history'), list) and finite(item.get('at'))
                         and all(isinstance(entry, dict) for entry in item['history'])}
    for item in data['transfers'].values():
        told, barred = item.get('told'), item.get('barred')
        item['told'] = {role: float(at) for role, at in (told if isinstance(told, dict) else {}).items()
                        if finite(at)}
        item['barred'] = [entry for entry in (barred if isinstance(barred, list) else []) if isinstance(entry, dict)]
    sessions = data.get('sessions')
    data['sessions'] = {key: session_record(item) for key, item in (sessions if isinstance(sessions, dict) else {}).items()
                        if isinstance(item, dict) and type(item.get('pid')) is int and item.get('start')}
    return text, data


def session_record(item: dict[str, Any]) -> dict[str, Any]:
    """The record of a session (see register()) without parts that a hand-edited file got wrong."""
    plan, done, shown = item.get('plan'), item.get('done'), item.get('shown')
    entries = shown if isinstance(shown, list) else [None]
    return {**item, 'at': float(item['at']) if finite(item.get('at')) else 0.0,
            'plan': [n for n in (plan if isinstance(plan, list) else []) if isinstance(n, str) and ISSUE.fullmatch(n)],
            'done': {n: float(at) for n, at in (done if isinstance(done, dict) else {}).items() if ISSUE.fullmatch(n) and finite(at)},
            'shown': shown if all(isinstance(entry, list) and len(entry) == 4 and all(isinstance(part, str) for part in entry)
                                  for entry in entries) else None}


@contextlib.contextmanager
def state(common: Path) -> Iterator[dict[str, Any]]:
    """The repository's state under a lock, written back when it changed; a file that cannot be read starts anew."""
    with open(common / f'{STATE}.lock', 'a', encoding='utf-8') as lock:
        end = time.monotonic() + min(LOCK_WAIT, max(0.1, time_left()))
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.02)
        path = common / STATE
        text, data = read_state(common)
        yield data
        if (new := json.dumps(data, indent=1, sort_keys=True)) != text:
            temporary = path.with_name(f'{STATE}.tmp')
            temporary.write_text(new, encoding='utf-8')
            temporary.replace(path)


def uncommitted(top: Path) -> list[str] | None:
    found = git(top, 'status', '--porcelain')
    return None if found is None else [line[3:] for line in found.splitlines()]


def untracked(top: Path) -> list[str] | None:
    found = git(top, 'status', '--porcelain')
    return None if found is None else [line[3:] for line in found.splitlines() if line.startswith('??')]


PATCH_COMMAND = 'git diff HEAD --binary --no-renames'   # staged and unstaged changes of tracked files, in one patch


def held_in(top: Path, claim_: dict[str, Any]) -> Path | None:
    """The folder where the holder works now: the worktree its branch is checked out in (it may have moved since the
    claim), else None; a claim without a branch has the folder it recorded, or top."""
    if branch := claim_.get('branch'):
        return next((Path(str(item['worktree'])) for item in worktrees_of(top)
                     if item.get('branch') == f'refs/heads/{branch}' and Path(str(item['worktree'])).is_dir()), None)
    folder = Path(str(claim_.get('folder') or top))
    return folder if folder.is_dir() else top


def incomplete_patch(folder: Path, patch: str) -> bool:
    """patch is not what `git diff HEAD --binary --no-renames` gives in folder now (up to the last newline), or a path
    is staged and then changed again in the work tree: `git diff HEAD` may leave a staged change of it out, so no patch
    can be known to hold it (run `git add -u`, or commit, and save the patch again)."""
    def names(*args: str) -> set[str]:
        return set((git(folder, 'diff', *args, '--name-only', '-z', '--no-renames') or '').split('\0'))

    now = git(folder, 'diff', 'HEAD', '--binary', '--no-renames')
    try:
        saved = Path(patch).read_text(errors='replace')
    except OSError:
        return True
    return now is None or now.rstrip('\n') != saved.rstrip('\n') or bool((names('--cached') & names()) - {''})


def ago(then: float) -> str:
    minutes = max(0, int((time.time() - then) / 60))
    return f'{minutes} min ago' if minutes < 120 else f'{minutes // 60} h ago'


def worktrees_of(top: Path) -> list[dict[str, Any]]:
    return worktree_items(git(top, 'worktree', 'list', '--porcelain') or '')


def own_worktree(top: Path, session: str) -> str | None:
    """The command that makes this session's own worktree next to the main checkout; None before the first commit."""
    base = base_of(top)
    if git(top, 'rev-parse', '--verify', '-q', f'{base}^{{commit}}') is None:
        return None
    listed = worktrees_of(top)
    main = Path(str(listed[0]['worktree'])) if listed else top
    name = re.sub(r'\W', '', session.removeprefix('ses_'))[:8] or str(os.getpid())
    path, branch, number = main.with_name(f'{main.name}-{name}'), f'session-{name}', 1
    while path.exists() or git(top, 'rev-parse', '--verify', '-q', f'refs/heads/{branch}') is not None:
        number += 1
        path, branch = main.with_name(f'{main.name}-{name}-{number}'), f'session-{name}-{number}'
    return shlex.join(['git', '-C', str(main), 'worktree', 'add', '-b', branch, str(path), base])


def base_of(top: Path) -> str:
    """The integration branch as Git can resolve it here: the project's pr_base, else the usual names, else HEAD."""
    try:
        named = resolved_pr_base(top)
    except (OSError, ValueError, SystemExit):
        named = None
    default = (git(top, 'symbolic-ref', '--short', 'refs/remotes/origin/HEAD') or '').strip()
    for base in (f'origin/{named}' if named else '', named, default, 'origin/main', 'main', 'origin/master', 'master'):
        if base and git(top, 'rev-parse', '--verify', '-q', base) is not None:
            return base
    return 'HEAD'


def idle_and_clean(top: Path, holder: dict[str, Any], found: dict[str, Any]) -> bool:
    """A live holder that changed nothing for idle_minutes and left nothing uncommitted: the folder can be taken over."""
    return time.time() - float(holder.get('at') or 0) > found['idle_minutes'] * 60 and uncommitted(top) == []


def being_removed(holder: dict[str, Any] | None) -> bool:
    """tidy.py or worktrees.py --gc has the folder now, to remove it (worktrees.removing())."""
    return bool(holder and holder.get('removing')) and alive(holder or {})


def removal_text(top: Path, common: Path, session: str) -> str:
    """The refusal for a folder that is being removed or is gone since this call looked it up."""
    listed = worktrees_of(common)
    command = own_worktree(Path(str(listed[0]['worktree'])), session) if listed else None
    return (f'{top} is being removed or was removed just now (tidy.py and worktrees.py --gc remove clean, merged '
            'worktrees). Nothing was changed. Do not make the folder again by writing into it'
            + (f': make a new worktree and go on there without asking, with absolute paths:\n{command}' if command else
               '.')
            + '\nIf the folder is still there in a moment, it was not removed and you can go on in it.')


def refusal(top: Path, who: str, session: str) -> str:
    command = own_worktree(top, session)
    if command is None and gave_up:
        return f'{who}. Nothing was changed. Git answers too slowly now to name a free worktree: try again in a moment.'
    if command is None:
        return (f'{who}. Nothing was changed. The repository has no commit yet, so it cannot have a second worktree: leave '
                'the files alone, and ask the user to let the other session make the first commit.')
    return (f'{who}. Nothing was changed. Do not work around this: make your own worktree and go on there '
            f'without asking, with absolute paths:\n{command}\n'
            'Start it from another ref when your task builds on one. Leave the files of the other session '
            'alone. Ask the user only when your task needs its uncommitted changes.')


def hold(wanted: dict[Path, Path], mine: dict[str, Any], found: dict[str, Any]) -> tuple[bool, list[str]]:
    """(refused, texts): take the folders {top: common Git folder} for this session, or none of them when another session
    holds one or one is being removed. A folder is taken over from a session that ended, or that is idle and left
    nothing uncommitted. Git runs outside the lock, so that a slow repository does not make another session's hook give
    up on it; a folder whose holder changed meanwhile is looked at again."""
    branches = {top: (git(top, 'branch', '--show-current') or '').strip() for top in wanted}
    for _ in range(5):
        texts, seen = [], {}
        for top, common in wanted.items():
            with state(common) as data:
                holder = seen[top] = data['folders'].get(str(top))
            if being_removed(holder) or not top.is_dir():   # in every mode: a warning would not save the edit
                return True, [removal_text(top, common, mine['session'])]
            if not holder or same(holder, mine):
                continue
            if alive(holder):
                if idle_and_clean(top, holder, found):
                    continue
                who = (f"{top} is in use by another live session ({named(holder)}, branch "
                       f"{holder.get('branch') or '?'}, last change {ago(float(holder.get('at') or 0))})")
                if found['same_folder'] == 'block':
                    return True, [refusal(top, who, mine['session'])]
                texts.append(f'{who}. Your changes can mix with its own; a worktree of your own avoids that.')
            elif (not mine['session'] or holder.get('session') != mine['session']) and (left := uncommitted(top)):
                texts.append(f'{top} holds uncommitted changes of a session that ended: {", ".join(left[:5])}'
                             f'{f" and {len(left) - 5} more" if len(left) > 5 else ""}. Do not discard them or put them in '
                             'your commit unless the user says so.')
        took: dict[Path, dict[str, Any]] = {}   # the records as written: a parallel call of this session writes its own
        for common in dict.fromkeys(wanted.values()):
            written = take(common, {top: branches[top] for top in wanted if wanted[top] == common}, seen, mine)
            if written is None:
                break
            took |= written
        else:
            return False, texts
        for top, record in took.items():   # the call may be refused now: give back what it took in the other repositories
            with state(wanted[top]) as data:
                if data['folders'].get(str(top)) != record:
                    continue
                if before := seen[top]:
                    data['folders'][str(top)] = before
                else:
                    del data['folders'][str(top)]
    raise RuntimeError('the holders keep changing')


def take(common: Path, branches: dict[Path, str], seen: dict[Path, Any], mine: dict[str, Any]
         ) -> dict[Path, dict[str, Any]] | None:
    """Write this session as the holder and return the records, or None when another one took or removed a folder since
    it was seen."""
    with state(common) as data:
        folders = data['folders']
        for gone in [path for path, holder in folders.items()
                     if not Path(path).is_dir() and not being_removed(holder)]:
            del folders[gone]
        for top in branches:
            now = folders.get(str(top))
            if not top.is_dir() or now and now != seen[top] and not same(now, mine):
                return None
        written = {top: {**mine, 'at': time.time(), 'branch': branch} for top, branch in branches.items()}
        folders.update({str(top): record for top, record in written.items()})
    return written


@contextlib.contextmanager
def guard_automatic_sync(root: Path, event: dict[str, Any]) -> Iterator[None]:
    """Reserve the actual sync destination briefly; never take a live foreign holder for an automatic write."""
    if os.environ.get('AGENT_PACK_SESSION_GUARD') == '0' or settings(root)['same_folder'] == 'off':
        yield
        return
    where = repository(root)
    if where is None:
        if gave_up or (root / '.git').exists():
            raise ValueError(f'Cannot establish session ownership of {root}; automatic sync deferred')
        yield  # synchronization also supports projects outside Git
        return
    top, common = where
    try:
        mine = me(event)
    except subprocess.TimeoutExpired as error:
        raise ValueError(f'Cannot establish session identity for {root}; automatic sync deferred') from error
    if not mine.get('start'):
        raise ValueError(f'Cannot establish session identity for {root}; automatic sync deferred')
    branch = (git(top, 'branch', '--show-current') or '').strip()
    key = str(top)
    with state(common) as data:
        previous = data['folders'].get(key)
        if previous and not same(previous, mine) and alive(previous):
            raise ValueError(f'{top} is held by another live session ({named(previous)}); automatic sync deferred')
        reservation = {**mine, 'at': time.time(), 'branch': branch}
        data['folders'][key] = reservation
    try:
        yield
    finally:
        with state(common) as data:
            # A concurrent edit can refresh the holder; only undo our own reservation.
            if data['folders'].get(key) == reservation:
                if previous is None:
                    del data['folders'][key]
                else:
                    data['folders'][key] = previous


# The same file in another worktree

def changed_in(folder: Path, base: str, rels: list[str], since: float) -> list[str]:
    """Those of rels that the worktree changed against its merge base with base, committed or not. A file untouched on
    disk since `since` is left out without asking Git: with many old worktrees that is nearly all of them."""
    likely = []
    for rel in rels:
        try:
            if (folder / rel).lstat().st_mtime < since:
                continue
        except OSError:
            pass   # deleted there, or not there yet: Git knows
        likely.append(rel)
    if not likely:
        return []
    start = (git(folder, 'merge-base', base, 'HEAD') or 'HEAD').strip()
    specs = [f':(literal){rel}' for rel in likely]
    named = git(folder, 'ls-files', '--others', '--exclude-standard', '-z', '--', *specs) or ''
    return sorted({*tracked_changes(folder, start, specs), *filter(None, named.split('\0'))})


def tracked_changes(folder: Path, start: str, specs: list[str]) -> set[str]:
    """Files that differ from start on disk or in the index: a staged edit can be undone on disk and still be committed."""
    return {rel for cached in ([], ['--cached'])
            for rel in (git(folder, 'diff', *cached, '--name-only', '-z', start, '--', *specs) or '').split('\0') if rel}


def elsewhere(top: Path, common: Path, mine: dict[str, Any], found: dict[str, Any], rels: list[str]) -> str | None:
    """Which of rels another worktree changed too, each named once per session and worktree."""
    key = files_key(mine)
    now = time.time()
    with state(common) as data:
        for old in [name for name, files in data['files'].items() if now - float(files.get('at') or 0) > KEEP]:
            del data['files'][old]
        seen = dict(data['files'].get(key, {}))
    rels = [rel for rel in rels if not matches(found['ignore_paths'], rel)
            and now - float(seen.get(f'{top}/{rel}', [0])[0]) > RECHECK]
    if not rels:
        return None
    others = [item for item in worktrees_of(top) if 'bare' not in item and 'prunable' not in item
              and Path(str(item['worktree'])) != top and Path(str(item['worktree'])).is_dir()]
    base, since = base_of(top), now - found['recent_days'] * 86400
    with ThreadPoolExecutor(8) as pool:
        both = list(pool.map(lambda item: changed_in(Path(str(item['worktree'])), base, rels, since), others))
    lines: list[str] = []
    hidden = 0
    for rel in rels:
        told, looked = list(seen.get(f'{top}/{rel}', [0, []])[1]), now
        for item, files in zip(others, both, strict=True):
            if rel in files and item['worktree'] not in told:
                if len(lines) == 10:
                    hidden, looked = hidden + 1, 0   # not named yet: the next call on this file names it
                    continue
                told.append(item['worktree'])
                branch = str(item.get('branch', 'no branch')).removeprefix('refs/heads/')
                lines.append(f"- {rel}: {branch} ({item['worktree']})")
        seen[f'{top}/{rel}'] = [looked, told]
    if not gave_up:   # else a worktree may not have answered: look again at the next edit
        with state(common) as data:
            data['files'][key] = {**data['files'].get(key, {}), **seen, 'at': now}
    if not lines:
        return None
    more = f'\n- and {hidden} more' if hidden else ''
    return ('Also changed in another worktree of this repository, so a merge conflict is likely:\n' + '\n'.join(lines)
            + more + '\nLook at that change first (git -C <worktree> diff) and keep yours small there. When both change the '
            'same lines or the same behaviour, tell the user.')


# Issues

def branch_issues(branch: str) -> list[str]:
    """The issue numbers a branch name starts with after its last slash: fix/123-title, chore/1065-1085-tidy, issue-7.
    A date (2026-12-18-notes, 20261218-2) is none."""
    found = re.match(r'(?:(?:issues?|gh)-)?([0-9]{1,7}(?:-[0-9]{1,7})*)(?=-[0-9]*[^\W\d]|$)', branch.rpartition('/')[2], re.I)
    if not found or re.match(r'20\d\d-(0[1-9]|1[0-2])(-|$)', found[1]):
        return []
    return list(dict.fromkeys(str(int(number)) for number in found[1].split('-') if int(number)))


def claims_it(claim_: dict[str, Any], branch: str, mine: dict[str, Any]) -> bool:
    return bool(branch) and claim_.get('branch') == branch or bool(mine.get('start')) and same(claim_, mine)


def claim_ended(top: Path, claim_: dict[str, Any], base: str, found: dict[str, Any]) -> bool:
    """Its branch was merged or deleted (a claim without a branch: its session ended), or nothing happened for claim_hours."""
    at, branch = float(claim_.get('at') or 0), claim_.get('branch')
    oldest = time.time() - found['claim_hours'] * 3600
    if not branch:
        return not alive(claim_) or at < oldest
    tip = git(top, 'log', '-1', '--format=%H %ct', f'refs/heads/{branch}')
    if tip is None:
        return not gave_up
    commit, committed = tip.split()
    if max(at, float(committed)) < oldest and last_edit(top, branch) < oldest:
        return not gave_up
    return commit != claim_.get('merged_tip') and merged(top, commit, base)


def merged(top: Path, commit: str, base: str) -> bool:
    """commit came into base with a merge commit: it is in base but not on its first-parent line, where the tip of a
    branch without commits of its own is. A squash merge and a fast-forward are not seen."""
    if base == 'HEAD' or git(top, 'merge-base', '--is-ancestor', commit, base) is None:
        return False
    line = git(top, 'log', '--first-parent', '--format=%H', base)
    return line is not None and commit not in line.split()


def last_edit(top: Path, branch: str) -> float:
    """When an uncommitted file of the branch's worktree, wherever that is now, was changed last, by any client; 0 when
    there is none. For a deleted file the folder it was in has the time."""
    times = [0.0]
    for folder in [Path(str(item['worktree'])) for item in worktrees_of(top) if item.get('branch') == f'refs/heads/{branch}']:
        for line in filter(None, (git(folder, 'status', '--porcelain', '-z', '-uall', '--no-renames') or '').split('\0')):
            path = folder / line[3:]
            while not os.path.lexists(path) and path != folder:
                path = path.parent
            with contextlib.suppress(OSError):
                times.append(path.lstat().st_mtime)
    return max(times)


def claim_text(number: str, claim_: dict[str, Any]) -> str:
    return f"#{number}: branch {claim_.get('branch') or 'not made yet'} ({claim_.get('folder')}), last change {ago(float(claim_.get('at') or 0))}"


def claim(numbers: list[str], top: Path, common: Path, branch: str, mine: dict[str, Any], found: dict[str, Any],
          base: str, partly: bool = False) -> dict[str, dict[str, Any]]:
    """Take the issues for the branch, all or none (partly: those that are free); returns the claims of others that stand
    in the way. merged_tip is the branch's tip when base has it already: a later branch can start from merged work."""
    tip = (git(top, 'rev-parse', '--verify', '-q', f'refs/heads/{branch}') or '').strip() if branch else ''
    merged_tip = tip if tip and merged(top, tip, base) else None
    for _ in range(5):
        with state(common) as data:
            seen = {number: data['claims'].get(number) for number in numbers}
        ended = {number for number, other in seen.items() if other and claim_ended(top, other, base, found)}
        taken = {number: other for number, other in seen.items()
                 if other and number not in ended and not claims_it(other, branch, mine)}
        free = [number for number in numbers if number not in taken]
        if not free or taken and not partly:
            return taken
        with state(common) as data:
            if all(data['claims'].get(number) in (None, seen[number]) for number in free):
                for number in free:
                    if number in ended:
                        data['transfers'].pop(number, None)   # the old negotiations ended with their claim
                    data['claims'][number] = {**mine, 'branch': branch, 'folder': str(top), 'at': time.time(),
                                              'merged_tip': merged_tip}
                    if (record := data['sessions'].get(files_key(mine))) and number in record['plan']:
                        record['plan'].remove(number)
                    if (asked := data['transfers'].get(number)) and asked['state'] != 'granted' and branch \
                            and asked['holder'].get('branch') == branch:   # the same holder in a new session
                        asked['holder'].update({key: data['claims'][number].get(key) for key in ('pid', 'start', 'thread', 'folder')})
                return taken
    raise RuntimeError('the claims keep changing')


def claims_of_edit(top: Path, common: Path, mine: dict[str, Any], found: dict[str, Any]) -> str | None:
    """An edit in top: its branch's claims stay active, and the issues its name holds are claimed. Names, once per
    session, those that another branch has."""
    branch, key = (git(top, 'branch', '--show-current') or '').strip(), files_key(mine)
    now = time.time()
    with state(common) as data:
        asked = {number: dict(item) for number, item in data['claims'].items()
                 if branch and item.get('branch') == branch and number in data['transfers']}
    base = base_of(top) if asked else ''   # an edit without negotiations costs no extra git calls
    ended = {number: item for number, item in asked.items() if claim_ended(top, item, base, found)}
    with state(common) as data:
        own = [number for number, item in data['claims'].items() if branch and item.get('branch') == branch]
        for number in own:
            if ended.get(number) == data['claims'][number]:
                data['transfers'].pop(number, None)   # the old negotiations ended with their claim
            data['claims'][number]['at'] = now
        told = data['files'].get(key, {})
        if mine.get('start'):
            register(data, mine).update(at=now, branch=branch)
    wanted = [number for number in branch_issues(branch) if number not in own]
    if not found['claim_from_branch'] or not wanted:
        return None
    taken = claim(wanted, top, common, branch, mine, found, base_of(top), partly=True)
    planned = planned_text(common, [number for number in wanted if number not in taken], mine)   # once: then it is claimed
    if not (new := {number: item for number, item in taken.items() if f'#{number}' not in told}):
        return planned
    with state(common) as data:
        data['files'].setdefault(key, {'at': now}).update({f'#{number}': [now, []] for number in new})
    return ('The name of this branch holds an issue that another branch works on:\n'
            + '\n'.join(f'- {claim_text(number, item)}' for number, item in new.items())
            + '\nLook at that branch first. If it is the same work, stop and tell the user.'
            + (f'\n{planned}' if planned else ''))


def active_claims(folder: Path) -> dict[str, dict[str, Any]]:
    """The claims of the repository that have not ended, by issue number; reads only."""
    if not (where := repository(folder)):
        return {}
    claims = sorted(read_state(where[1])[1]['claims'].items(), key=lambda item: int(item[0]))
    base, found = base_of(where[0]) if claims else '', settings()
    return {number: item for number, item in claims if not claim_ended(where[0], item, base, found)}


def claims_text(folder: Path, all_of_them: bool = False) -> str | None:
    """The issues that other branches than the folder's have (all_of_them: every branch)."""
    branch = '' if all_of_them else (git(folder, 'branch', '--show-current') or '').strip()
    return '\n'.join(f'- {claim_text(number, item)}' for number, item in active_claims(folder).items()
                     if not branch or item.get('branch') != branch) or None


def caller(top: Path, base: str) -> tuple[str, dict[str, Any]] | None:
    """(branch, session) of the command line's caller, or None after saying that it has neither."""
    branch = (git(top, 'branch', '--show-current') or '').strip()
    if branch == base.removeprefix('origin/'):
        branch = ''   # every session starts there: the claim belongs to the session until its branch is made
    pid = claude_above()
    if not branch and pid is None:
        print('make the branch for the work first, then claim the issue in its folder', file=sys.stderr)
        return None
    return branch, {'session': '', 'pid': pid, 'start': started(pid) if pid else None}


def claim_command(action: str, numbers: list[str]) -> int:
    """`claim`, `unclaim`, `done`, `plan` and `unplan` of the command line."""
    if not (where := repository(Path.cwd())):
        print('not a Git checkout', file=sys.stderr)
        return 1
    top, common = where
    if action == 'unclaim':
        with state(common) as data:
            gone = [number for number in numbers if data['claims'].pop(number, None)]
            for number in numbers:
                data['transfers'].pop(number, None)
        print(f"given free: {', '.join('#' + number for number in gone) or 'none, nobody had them'}")
        return 0
    base = base_of(top)
    if action in ('plan', 'unplan'):
        return plan_command(action, numbers, top, common, base)
    if not (who := caller(top, base)):
        return 1
    branch, mine = who
    if action == 'done':
        return done_command(numbers, common, branch, mine)
    if taken := claim(numbers, top, common, branch, mine, settings(), base):
        print('Taken, nothing was claimed. Leave it to that branch and take another issue, or ask the user:\n'
              + '\n'.join(f'- {claim_text(number, item)}' for number, item in taken.items()))
        return 1
    print(f"claimed for {branch or 'this session'}: {', '.join('#' + number for number in numbers)}"
          + ('' if branch else '; claim again in the folder of the branch once it is made'))
    if planned := planned_text(common, numbers, mine):
        print(planned)
    return 0


def done_command(numbers: list[str], common: Path, branch: str, mine: dict[str, Any]) -> int:
    with state(common) as data:
        live = live_sessions(data)
        foreign = [number for number in numbers if (item := data['claims'].get(number)) and not claims_it(item, branch, mine)]
        free = [number for number in numbers if number not in data['claims']]
        if not foreign and not free:
            for number in numbers:
                owner = owner_of(data['claims'][number], live, data)
                if mine.get('start') or owner:
                    record = register(data, mine if mine.get('start') else live[owner or ''])
                    finish(record, number, time.time())
                del data['claims'][number]
                data['transfers'].pop(number, None)
    if foreign or free:
        print(f"Nothing was changed. Not claimed by {branch or 'this session'}: "
              + ', '.join(f'#{number}' for number in foreign + free), file=sys.stderr)
        return 1
    print(f"done: {', '.join('#' + number for number in numbers)}")
    return 0


# What each session does now, next and has done

def register(data: dict[str, Any], mine: dict[str, Any]) -> dict[str, Any]:
    """The record of a session in the state (made when it has none): client, pid, start and thread, the time (at) and the
    branch of its last change, plan, done {issue: time} and what it was shown of the others (shown). Records of ended
    sessions, and with them their plans, are dropped when a new one is made."""
    key = files_key(mine)
    if key not in data['sessions']:
        data['sessions'] = {old: item for old, item in data['sessions'].items() if alive(item)}
        data['sessions'][key] = session_record({name: mine[name] for name in ('pid', 'start', 'thread', 'client') if mine.get(name)})
    data['sessions'][key]['session'] = mine.get('session') or data['sessions'][key].get('session') or ''
    return data['sessions'][key]


def finish(record: dict[str, Any], number: str, at: float) -> None:
    """Put an issue into the done of a session's record, which keeps the newest DONE_KEPT."""
    record['done'][number] = at
    record['done'] = dict(sorted(record['done'].items(), key=lambda pair: -pair[1])[:DONE_KEPT])


def live_sessions(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The live sessions by files_key(): those with a record, and the holders of folders that have none."""
    found = {key: item for key, item in data['sessions'].items() if alive(item)}
    for holder in data['folders'].values():
        if not holder.get('removing') and (key := files_key(holder)) not in found and alive(holder):
            found[key] = session_record(holder)
    return found


def manager_record(data: dict[str, Any]) -> dict[str, Any] | None:
    """The newest manager session of the repository, also when it ended or handed over (scripts/manager.py writes it)."""
    found = data.get('manager')
    return found if isinstance(found, dict) and type(found.get('pid')) is int and isinstance(found.get('start'), str) \
        and isinstance(found.get('name'), str) and found['name'] else None


def live_manager(data: dict[str, Any]) -> dict[str, Any] | None:
    found = manager_record(data)
    return found if found and not found.get('handed_over') and alive(found) else None


def owner_of(claim_: dict[str, Any], live: dict[str, dict[str, Any]], data: dict[str, Any]) -> str | None:
    """The one live session that works on a claim: the holder of a folder of its branch, else the session that claimed it,
    else the one that was on the branch last."""
    branch = claim_.get('branch')
    holding = [files_key(holder) for holder in data['folders'].values() if branch and holder.get('branch') == branch]
    claimed = [files_key(claim_)] if claim_.get('start') else []
    there = sorted((key for key, item in live.items() if branch and item.get('branch') == branch), key=lambda key: -live[key]['at'])
    return next((key for key in [*holding, *claimed, *there] if key in live), None)


def merge_named(top: Path, claim_: dict[str, Any], base: str) -> bool:
    """A deleted branch came into base: a merge commit since its last edit names it, as Git and GitHub word it."""
    since = int(float(claim_.get('at') or 0)) - 60
    subjects = git(top, 'log', '--merges', '--first-parent', f'--since=@{max(0, since)}', '--format=%s', base) or ''
    return re.search(rf"(?:^|[\s/'\"]){re.escape(str(claim_['branch']))}(?=$|['\"\s])", subjects, re.M) is not None


def survey(top: Path, common: Path, found: dict[str, Any]) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, str | None]]:
    """(state, live sessions, {issue: its live session or None} of the claims that stand). A claim whose branch was merged
    goes to the done of its session; it and one whose branch is gone leave the file, so that they are not looked up again."""
    data = read_state(common)[1]
    live, base = live_sessions(data), base_of(top) if data['claims'] else ''
    owners: dict[str, str | None] = {}
    over: dict[str, bool] = {}   # issue: merged
    for number, item in sorted(data['claims'].items(), key=lambda pair: int(pair[0])):
        if not claim_ended(top, item, base, found):
            owners[number] = owner_of(item, live, data)
            continue
        branch = item.get('branch')
        tip = (git(top, 'rev-parse', '--verify', '-q', f'refs/heads/{branch}') or '').strip() if branch else ''
        came = tip != item.get('merged_tip') and merged(top, tip, base) if tip else bool(branch) and merge_named(top, item, base)
        if came or not tip and (branch or not alive(item)):   # else only claim_hours passed: an edit brings it back
            over[number] = came
    if over and not gave_up:
        now = time.time()
        with state(common) as fresh_data:
            for number, came in over.items():
                if fresh_data['claims'].get(number) != data['claims'][number]:
                    continue
                owner = owner_of(data['claims'][number], live, data)
                if came and owner:
                    finish(register(fresh_data, live[owner]), number, now)
                del fresh_data['claims'][number]
                fresh_data['transfers'].pop(number, None)
        ended = {number: item for number, item in data['claims'].items() if number not in owners}
        data = read_state(common)[1]
        live = live_sessions(data)   # another session may have changed any claim meanwhile
        owners = {number: owner_of(item, live, data) for number, item in sorted(data['claims'].items(), key=lambda pair: int(pair[0]))
                  if ended.get(number) != item}
    return data, live, owners


def own_cards(top: Path, common: Path, mine: dict[str, Any], found: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, str], set[str]]:
    """(cards of the other live sessions, {issue: branch} of claims without a live session, my own issues)."""
    data, live, owners = survey(top, common, found)
    here, key = (git(top, 'branch', '--show-current') or '').strip(), files_key(mine)
    own = {number for number, owner in owners.items()
           if owner == key or owner is None and claims_it(data['claims'][number], here, mine)}   # another's stay on its card
    held = {} if found['same_folder'] == 'off' else data['folders']
    cards, manager = [], live_manager(data)
    for name, item in live.items():
        if name == key:
            continue
        now = [number for number, owner in owners.items() if owner == name and number not in own]
        cards.append({'key': name, 'branch': item.get('branch') or '', 'who': named(item), 'at': item['at'],
                      'folders': [path for path, holder in sorted(held.items()) if files_key(holder) == name
                                  and Path(path).is_dir() and not idle_and_clean(Path(path), holder, found)],
                      'now': now, 'next': [number for number in item['plan'] if number not in now],
                      'done': [number for number in sorted(item['done'], key=lambda n: -item['done'][n]) if number not in now],
                      'titles': {}, 'manager': manager['name'] if manager and files_key(manager) == name else ''})
    loose = {number: str(data['claims'][number].get('branch') or '') for number, owner in owners.items()
             if owner is None and number not in own}
    return cards, loose, own


def command_output(command: str, folder: Path) -> str:
    """stdout of a shell command that exits 0 within CARDS_TIME; else raises. What it started is ended with it."""
    with subprocess.Popen(command, shell=True, cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, start_new_session=True) as process:
        try:
            out = process.communicate(timeout=max(0.1, min(CARDS_TIME, time_left())))[0]
        finally:
            with contextlib.suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
    if process.returncode:
        raise ValueError(f'cards_command: exit {process.returncode}')
    return out.decode(errors='replace')


def short(text: Any) -> str:
    """One line without control characters: titles and names come from outside."""
    line = one_line(''.join(sign if sign.isprintable() else ' ' for sign in str(text)))
    return line if len(line) <= TITLE_MAX else line[:TITLE_MAX - 1] + '…'


def project_cards(command: str, top: Path, mine: dict[str, Any]) -> list[dict[str, Any]]:
    """The cards of the other live sessions as sessions.cards_command prints them (docs/configuration.md has the format),
    with texts shortened for display except key and full_branch; raises ValueError for any other output."""
    given = json.loads(command_output(command, top))
    if not isinstance(given, list) or not all(isinstance(item, dict) for item in given):
        raise ValueError('cards_command: not a list of objects')
    cards = []
    for item in given:
        pid, start, session = item.get('pid'), item.get('start'), item.get('session')
        texts = [item.get(key) for key in ('session', 'client', 'start', 'branch')]
        if not (all(text is None or isinstance(text, str) for text in texts) and (session or pid)
                and (pid is None or type(pid) is int and pid > 0) and (item.get('at') is None or finite(item['at']))):
            raise ValueError('cards_command: wrong type of a field')
        titles: dict[str, str] = {}
        card: dict[str, Any] = {'titles': titles}
        for key in ('now', 'next', 'done'):
            issues = [] if item.get(key) is None else item[key]
            if not isinstance(issues, list):
                raise ValueError(f'cards_command: {key} is no list')
            card[key] = []
            for issue in issues:
                number = issue.get('number') if isinstance(issue, dict) else issue
                if type(number) is not int or not ISSUE.fullmatch(str(number)):
                    raise ValueError(f'cards_command: {key} holds no issue number')
                card[key].append(str(number))
                if isinstance(issue, dict) and issue.get('title') is not None:
                    if not isinstance(issue['title'], str):
                        raise ValueError('cards_command: a title is no text')
                    titles[str(number)] = short(issue['title'])
        if pid == mine['pid'] and start in (None, mine['start']) or session and session == mine['session']:
            continue
        if pid is not None and (now := started(pid)) != (start or now) or pid is not None and now is None:
            continue   # it ended
        card |= {'key': session or f'pid {pid}', 'pid': pid, 'full_branch': item.get('branch') or '', 'branch': short(item.get('branch') or ''), 'at': item.get('at'), 'folders': [],
                 'who': ' '.join(filter(None, [short(item.get('client') or ''), f'pid {pid}' if pid else f'session {short(session)}']))}
        cards.append(card)
    return cards


def issue_titles(common: Path, numbers: list[str]) -> dict[str, str]:
    """Titles of issues as search_index.py's cache on this machine has them; no sync, and {} without a cache."""
    if not numbers:
        return {}
    try:
        from search_index import SCHEMA, index_path  # here: only a text that names issues needs it
        path = index_path(common.parent if common.name == '.git' else common)
        with contextlib.closing(sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True, timeout=0.3)) as con:
            if con.execute('pragma user_version').fetchone()[0] != SCHEMA:
                return {}
            rows = con.execute(f"select number, title from issue where kind = 'issue' and number in ({', '.join('?' * len(numbers))})",
                               [int(number) for number in numbers]).fetchall()
    except (ImportError, OSError, ValueError, sqlite3.Error):
        return {}
    return {str(number): short(title) for number, title in rows if title}


def issues_line(numbers: list[str], titles: dict[str, str]) -> str:
    """Every number, since a session is told of each one once; the first CARD_ISSUES with their titles."""
    return ', '.join(f'#{number} {titles.get(number, "") if at < CARD_ISSUES else ""}'.strip() for at, number in enumerate(numbers))


def rest_line(count: int, numbers: list[str]) -> str:
    """The last line of a text that is too long: how many sessions it leaves out, and their issues."""
    return f'- and {count} more' + (f": {issues_line(list(dict.fromkeys(numbers)), {})}" if numbers else '')


def cards_text(cards: list[dict[str, Any]], common: Path) -> str | None:
    """The cards in about CARD_LINES lines: sessions with an issue in work first, then the newest change."""
    if not cards:
        return None
    lines: list[str] = []
    cards = sorted(cards, key=lambda card: (not card['now'], -(card['at'] or 0)))
    titles = issue_titles(common, [number for card in cards for number in card['now'] if number not in card['titles']])
    left = len(cards)
    for card in cards:
        head = ', '.join([*filter(None, [card['branch'], card['who'], card.get('manager') and f"manager session {card['manager']}"]),
                          *(f'in {path}' for path in card['folders'][:3])])
        change = f"last change {ago(float(card['at']))}" if card['at'] else 'no change yet' if card['at'] is not None else ''
        block = [f"- {', '.join(filter(None, [head, change]))}"]
        for label, key in (('now: ', 'now'), ('next:', 'next'), ('done:', 'done')):
            if card[key]:   # titles only for what is in work, to keep the text short
                shown = card[key][:CARD_ISSUES] if key == 'done' else card[key]
                more = f' and {len(card[key]) - len(shown)} more' if len(card[key]) > len(shown) else ''
                block.append(f"    {label} {issues_line(shown, {**titles, **card['titles']} if key == 'now' else {})}{more}")
        if lines and len(lines) + len(block) > CARD_LINES:
            break
        lines += block
        left -= 1
    rules = []
    if any(card['now'] for card in cards):
        rules.append('Do not start on the issues they do now.')
    if any(card['next'] for card in cards):
        rules.append('Those under next are only planned: prefer others.')
    if any(card['folders'] for card in cards):
        rules.append('Do not edit in their folders, use a worktree of your own.')
    return '\n'.join(['Other live sessions in this repository:', *lines, *([rest_line(left, [number for card in cards[-left:] for number in card['now']])] if left else []),
                      *([' '.join(rules)] if rules else [])])


def entries(cards: list[dict[str, Any]], loose: dict[str, str]) -> list[list[str]]:
    """What a session was shown: [now, next or done, issue, session, branch or name]."""
    return [[key, number, card['key'], card['branch'] or card['who']] for card in cards for key in ('now', 'next', 'done')
            for number in card[key]] + [['now', number, '', branch] for number, branch in loose.items()]


def news_text(old: list[list[str]], cards: list[dict[str, Any]], loose: dict[str, str], own: set[str], common: Path) -> str | None:
    """What the others claimed, planned, finished or gave up since old. The end of a session is no news, nor is another
    session that goes on with the same branch."""
    new = entries(cards, loose)
    said: dict[str, list[tuple[str, str]]] = {}
    for key, number, session, who in new:
        if not any(entry[:2] == [key, number] and (entry[2] == session or entry[3] == who) for entry in old):
            said.setdefault(who, []).append(({'now': 'claimed', 'next': 'planned', 'done': 'finished'}[key], number))
    taken = own | {entry[1] for entry in new if entry[0] != 'next' and entry not in old}   # who took it over is the news
    names = {card['key']: card['branch'] or card['who'] for card in cards}
    for number, session in dict.fromkeys((entry[1], entry[2]) for entry in old if entry[0] != 'done'):
        if number not in taken and session in names and not any(
                entry[1] == number and entry[0] != 'done' and (entry[2] == session or entry[3] == names[session]) for entry in new):
            said.setdefault(names[session], []).append(('gave up', number))
    if not said:
        return None
    titles = issue_titles(common, [number for items in said.values() for _, number in items])
    for card in cards:
        titles |= card['titles']
    lines = [f"- {who or 'a session without a branch'}: " + '; '.join(
        f'{what} {issues_line([number for name, number in items if name == what], titles)}'
        for what in dict.fromkeys(name for name, _ in items)) for who, items in said.items()]
    rest = [number for items in list(said.values())[CARD_LINES:] for _, number in items]
    more = [rest_line(len(lines) - CARD_LINES, rest)] if rest else []
    return '\n'.join(['News from the other sessions in this repository:', *lines[:CARD_LINES], *more])


def remember(common: Path, mine: dict[str, Any], **changes: Any) -> None:
    if mine.get('start'):
        with state(common) as data:
            register(data, mine).update(changes)


def start_text(folder: Path, mine: dict[str, Any]) -> str | None:
    """The text of SessionStart about the other sessions, their folders and their issues."""
    found = settings()
    if not (where := repository(folder)):
        return None
    top, common = where
    if found['cards_command']:
        failed = 0.0
        try:
            cards = project_cards(found['cards_command'], top, mine)
        except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
            failed = time.time()
        said = [] if failed else [cards_text(cards, common)]
        if found['same_folder'] != 'off' and (held := others_text(folder, mine)):
            said.append('Other live sessions work in this repository; do not edit in their folders, use a worktree of your own:\n' + held)
        if failed and (claimed := claims_text(folder)):
            said.append('Issues that other branches have; do not start on them:\n' + claimed)
        remember(common, mine, cards_failed=failed, shown=None if failed else entries(cards, {}))
        return '\n\n'.join(filter(None, said)) or None
    here = (git(top, 'branch', '--show-current') or '').strip()
    with state(common) as data:
        if mine.get('start') and not (record := register(data, mine)).get('branch'):
            record['branch'] = here   # until its first change
    cards, loose, _ = own_cards(top, common, mine, found)
    said = [cards_text(cards, common)]
    if loose:
        claims = read_state(common)[1]['claims']
        said.append('Issues that other branches have; do not start on them:\n'
                    + '\n'.join(f'- {claim_text(number, claims[number])}' for number in loose if number in claims))
    remember(common, mine, shown=None if gave_up else entries(cards, loose))
    return '\n\n'.join(filter(None, said)) or None


def prompt_text(folder: Path, mine: dict[str, Any]) -> str | None:
    """The news for UserPromptSubmit; None when nothing changed since the last text, or when that cannot be known now."""
    found = settings()
    if not (where := repository(folder)):
        return None
    top, common = where
    record = read_state(common)[1]['sessions'].get(files_key(mine), {})
    loose: dict[str, str] = {}
    own: set[str] = set()
    if found['cards_command']:
        if finite(record.get('cards_failed')) and time.time() - record['cards_failed'] < RECHECK:
            return None
        try:
            cards = project_cards(found['cards_command'], top, mine)
        except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
            remember(common, mine, cards_failed=time.time())
            return None
    else:
        cards, loose, own = own_cards(top, common, mine, found)
        if gave_up:
            return None
    old, new = record.get('shown'), entries(cards, loose)
    if old != new:
        remember(common, mine, shown=new)
    return None if old is None else news_text(old, cards, loose, own, common)


def planned_text(common: Path, numbers: list[str], mine: dict[str, Any]) -> str | None:
    """Which other live sessions planned the issues."""
    live = live_sessions(read_state(common)[1])
    return '\n'.join(f"#{number} is planned by {', '.join(filter(None, [item.get('branch'), named(item)]))}: a plan is no lock, "
                     'you may go on. Tell the user when both would do the same work.'
                     for number in numbers for key, item in live.items() if number in item['plan'] and key != files_key(mine)) or None


def plan_command(action: str, numbers: list[str], top: Path, common: Path, base: str) -> int:
    pid = claude_above()
    mine = {'session': '', 'pid': pid, 'start': started(pid) if pid else None}
    if not pid:   # another client: the session that holds the folder
        holder = read_state(common)[1]['folders'].get(str(top))
        if not holder or holder.get('removing') or not alive(holder):
            print('no session to plan for: run this in Claude Code, or in the folder that your session edits', file=sys.stderr)
            return 1
        mine = holder
    branch = (git(top, 'branch', '--show-current') or '').strip()
    with state(common) as data:
        record = register(data, mine)
        if branch != base.removeprefix('origin/') or not record.get('branch'):
            record['branch'] = branch
        if holder_at := float(mine.get('at') or 0):
            record['at'] = max(record['at'], holder_at)
        record['plan'] = [number for number in record['plan'] if number not in numbers] + (numbers if action == 'plan' else [])
    if action == 'unplan':
        print(f"no longer planned: {', '.join('#' + number for number in numbers)}")
        return 0
    print(f"planned: {', '.join('#' + number for number in numbers)}; claim each one when you start on it")
    if taken := [claim_text(number, item) for number, item in active_claims(top).items()
                 if number in numbers and not claims_it(item, branch, mine)]:
        print('Another branch works on these now:\n' + '\n'.join(f'- {text}' for text in taken))
    if planned := planned_text(common, numbers, mine):
        print(planned)
    return 0


def plans_status(folder: Path) -> str | None:
    if not (where := repository(folder)):
        return None
    return '\n'.join(f"- {', '.join(filter(None, [item.get('branch'), named(item)]))}: {', '.join('#' + n for n in item['plan'])}"
                     for item in live_sessions(read_state(where[1])[1]).values() if item['plan']) or None


# Handing an issue over

def one_line(text: str) -> str:
    return ' '.join(text.split())


def side(item: dict[str, Any]) -> str:
    where = f" ({item['folder']})" if item.get('folder') else ''
    return (f"branch {item['branch']}" if item.get('branch') else f"the session of pid {item.get('pid')}") + where


def history_text(transfer: dict[str, Any]) -> str:
    return '\n'.join(f"- {entry.get('by')} ({entry.get('what')}): {entry.get('reason')}" for entry in transfer['history'])


def fresh(claim_: dict[str, Any], transfer: dict[str, Any]) -> bool:
    """The request still belongs to its claim: the holder it was made to still holds the issue, or, after a yes, the
    requester does."""
    if transfer['state'] == 'granted':
        wanted = transfer['requester']
        return claims_it(claim_, str(wanted.get('branch') or ''), wanted)
    holder = transfer['holder']   # the same branch is the same holder, also in a new session of it (claim N again)
    if claim_.get('branch') and holder.get('branch'):
        return claim_['branch'] == holder['branch']
    return all(claim_.get(key) == holder.get(key) for key in ('branch', 'pid', 'start', 'thread'))


def timed_out(transfer: dict[str, Any], found: dict[str, Any], now: float) -> bool:
    return transfer['state'] in PENDING and now - float(transfer['at']) >= found['transfer_answer_minutes'] * 60


def to_the_user(number: str, transfer: dict[str, Any], why: str) -> str:
    return (f'#{number}: {why} Do not take it, and do not hand it over by yourself. Ask the user one question that gives '
            f"both reasons and wait for the answer:\n{history_text(transfer)}\n"
            f"The user can give it free with `session_guard.py unclaim {number}`.")


def transfer_text(number: str, transfer: dict[str, Any], role: str | None, found: dict[str, Any], now: float) -> str | None:
    """What the holder, the requester (role) or nobody in particular (None) should hear about a request."""
    state_, minutes = transfer['state'], found['transfer_answer_minutes']
    if role == 'holder' and state_ in PENDING:
        final = ' This answer is final.' if state_ == 'appealed' else ''
        after = (f' Nobody answered within {minutes} min, so the user decides now.' if timed_out(transfer, found, now)
                 else f' If nobody answers within {minutes} min, the user decides.')
        return (f"#{number}: {side(transfer['requester'])} asks you to hand this issue over.\n{history_text(transfer)}\n"
                f'Answer: python3 -B scripts/session_guard.py transfer-answer {number} yes|no --reason TEXT.{final} '
                'A yes gives the claim to them, and needs a worktree without uncommitted changes: commit first, or save a '
                f'patch ({PATCH_COMMAND} > FILE; untracked files committed or added with git add -N) and pass --patch PATH. A no keeps it. A subagent does not answer: its parent session does.' + after)
    if role == 'requester':
        if timed_out(transfer, found, now):
            return to_the_user(number, transfer, f'nobody answered within {minutes} min.')
        if state_ == 'declined':
            return (f"#{number}: {side(transfer['holder'])} said no.\n{history_text(transfer)}\nYou may appeal once: "
                    f'python3 -B scripts/session_guard.py transfer-appeal {number} --reason TEXT. Otherwise take another task.')
        if state_ == 'final':
            return (f"#{number}: the final no, there is no further round.\n{history_text(transfer)}\nTake another task. Only "
                    f'if you still have priority, ask the user one question that gives both reasons.')
        if state_ == 'granted':
            patch = f" The holder saved a patch: {transfer['patch']}." if transfer.get('patch') else ''
            return (f"#{number} is yours now.\n{history_text(transfer)}\nContinue from branch "
                    f"{transfer['holder'].get('branch') or '?'}.{patch}")
        return None
    if role is None:
        return (f"- #{number}: {state_} (requester {side(transfer['requester'])}, holder {side(transfer['holder'])}"
                + (f"), no answer for {minutes} min: the user decides" if timed_out(transfer, found, now) else ')'))
    return None


def live_transfers(top: Path, common: Path, found: dict[str, Any]) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """{number: (claim, request)} of the requests whose claim still stands; reads only."""
    data = read_state(common)[1]
    wanted = {number: (data['claims'][number], item) for number, item in sorted(data['transfers'].items(), key=lambda it: int(it[0]))
              if number in data['claims'] and fresh(data['claims'][number], item)}
    base = base_of(top) if wanted else ''
    return {number: pair for number, pair in wanted.items() if not claim_ended(top, pair[0], base, found)}


def transfer_notes(folder: Path, event: dict[str, Any]) -> str | None:
    """The requests that this session, as holder or requester, has not been told yet (the holder's again every TOLD_AGAIN
    seconds until it answers); the guard hook adds it to its output."""
    if not (where := repository(folder)) or not read_state(where[1])[1]['transfers']:
        return None
    top, common = where
    found, now = settings(), time.time()
    if not (live := live_transfers(top, common, found)):
        return None
    branch, mine = (git(top, 'branch', '--show-current') or '').strip(), me(event)
    said, told = [], []
    for number, (claim_, transfer) in live.items():
        last = transfer.get('told', {}) if isinstance(transfer.get('told'), dict) else {}
        for role, item in (('holder', claim_), ('requester', transfer['requester'])):
            if role == 'holder' and transfer['state'] == 'granted' or not claims_it(item, branch, mine):
                continue
            if not (text := transfer_text(number, transfer, role, found, now)):
                continue
            since = float(last.get(role) or 0)
            if since < float(transfer['at']) or role == 'holder' and transfer['state'] in PENDING and now - since > TOLD_AGAIN:
                said.append(text)
                told.append((number, role, transfer['state'], transfer['at']))
    if told:
        with state(common) as data:
            for number, role, state_, at in told:   # not a record that changed since it was read
                if (item := data['transfers'].get(number)) and (item['state'], item['at']) == (state_, at):
                    item['told'][role] = now
    return '\n\n'.join(said) or None


def transfers_status(folder: Path) -> str | None:
    if not (where := repository(folder)):
        return None
    now, found = time.time(), settings()
    return '\n'.join(filter(None, (transfer_text(number, item, None, found, now)
                                   for number, (_, item) in live_transfers(where[0], where[1], found).items()))) or None


def transfer_command(action: str, number: str, answer: str, reason: str, patch: str) -> int:
    """`transfer-request`, `transfer-answer` and `transfer-appeal` of the command line; exit 1 when refused."""
    def refuse(text: str) -> int:
        print(text, file=sys.stderr)
        return 1

    if not (where := repository(Path.cwd())):
        return refuse('not a Git checkout')
    top, common = where
    found, base = settings(), base_of(top)
    if not (who := caller(top, base)):
        return 1
    branch, mine = who
    if not (reason := one_line(reason)) or len(reason) > REASON_MAX:
        return refuse(f'give a reason of 1 to {REASON_MAX} characters with --reason TEXT')
    if patch and (not os.path.isfile(patch) or not os.path.getsize(patch)):
        return refuse(f'{patch} is no saved patch (a file that is not empty)')
    for _ in range(5):
        with state(common) as data:
            claim_, stored = data['claims'].get(number), data['transfers'].get(number)
        if claim_ is None or claim_ended(top, claim_, base, found):
            return refuse(f'#{number} is not claimed (or its claim ended): claim it yourself with `claim {number}`.')
        transfer = stored if stored and fresh(claim_, stored) else None   # else made to a holder that is gone
        holds, asked = claims_it(claim_, branch, mine), transfer is not None and claims_it(transfer['requester'], branch, mine)
        now = time.time()
        entry = {'by': 'holder' if holds else 'requester', 'what': action if action != 'answer' else answer, 'reason': reason, 'at': now}
        dirty: list[str] | None = []
        tip, merged_tip, bad_patch = '', None, False
        if action == 'answer' and answer == 'yes' and transfer and holds and transfer['state'] in PENDING:
            where_held = held_in(top, claim_)
            if where_held is None:
                dirty = None
            elif patch:
                bad_patch = incomplete_patch(where_held, os.path.abspath(patch))
                dirty = untracked(where_held)
            else:
                dirty = uncommitted(where_held)
            tip = (git(top, 'rev-parse', '--verify', '-q', f"refs/heads/{transfer['requester'].get('branch')}") or '').strip()
            merged_tip = tip if tip and merged(top, tip, base) else None
        with state(common) as data:
            if (data['claims'].get(number), data['transfers'].get(number)) != (claim_, stored):
                continue   # changed meanwhile
            if transfer:
                transfer = data['transfers'][number]   # the one that is written back
            if action == 'request':
                if holds:
                    return refuse(f'you hold #{number} yourself.')
                if transfer and any(claims_it(old, branch, mine) for old in transfer['barred']):
                    return refuse(f'#{number}: the answer to you was final; there is no further round.')
                if transfer and asked:
                    return refuse(f"#{number}: you asked already ({transfer['state']}); "
                                  + ('use transfer-appeal once.' if transfer['state'] == 'declined' else
                                     'wait for the answer.' if transfer['state'] in PENDING else 'the answer is final.'))
                if transfer and (transfer['state'] in PENDING or transfer['state'] == 'declined'
                                 and now - float(transfer['at']) < found['transfer_answer_minutes'] * 60):
                    return refuse(f'#{number}: another session asked already; leave it, or ask the user.')
                barred = [*transfer['barred'], *([transfer['requester']] if transfer['state'] == 'final' else [])] if transfer else []
                data['transfers'][number] = {'state': 'asked', 'at': now, 'history': [entry], 'told': {}, 'barred': barred,
                                             'requester': {**mine, 'branch': branch, 'folder': str(top)},
                                             'holder': {key: claim_.get(key) for key in ('branch', 'pid', 'start', 'thread', 'folder')}}
                print(f"asked {side(claim_)} to hand #{number} over. Its guard hook shows the request at its next tool call. "
                      f"Wait for the answer (python3 -B scripts/session_guard.py status); do not edit for #{number} meanwhile. "
                      f"After {found['transfer_answer_minutes']} min without an answer, ask the user with both reasons.")
                return 0
            if not transfer:
                return refuse(f'#{number}: there is no open request.')
            if action == 'appeal':
                if not asked:
                    return refuse(f'#{number}: only the session that asked appeals.')
                if transfer['state'] != 'declined':
                    return refuse(f"#{number}: " + ('no answer yet, wait for it.' if transfer['state'] == 'asked'
                                                     else 'one appeal only; the answer to it is final.'))
                transfer.update(state='appealed', at=now, told={})
                transfer['history'].append(entry)
                print(f"appealed #{number}. The holder's answer is final. Wait for it; do not edit for #{number} meanwhile.")
                return 0
            if not holds:
                return refuse(f"#{number}: only the holder ({side(claim_)}) answers.")
            if transfer['state'] not in PENDING:
                return refuse(f"#{number}: nothing to answer ({transfer['state']}).")
            if answer == 'no':
                final = transfer['state'] == 'appealed'
                transfer.update(state='final' if final else 'declined', at=now, told={})
                transfer['history'].append(entry)
                print(f"answered no to #{number}" + ('; this is the final answer.' if final else '; the requester may appeal once.'))
                return 0
            if bad_patch:
                return refuse(f'{patch} is not a patch of this worktree (it must hold all its changes): save it with `{PATCH_COMMAND} > FILE` in '
                              f'{side(claim_)} after the last change; a path staged and then changed again in the work tree is refused: run '
                              f'`git add -u` (or commit) first.')
            if dirty is None or dirty:
                return refuse(f"#{number}: handing it over needs a worktree without uncommitted changes"
                              + (f": {', '.join(dirty[:5])}" if dirty else ' (Git did not answer)')
                              + (f'. A patch holds no untracked file: commit it, or `git add -N` it and save the patch again with '
                                 f'`{PATCH_COMMAND} > FILE`.' if patch and dirty else
                                 f'. Commit them, or save a patch ({PATCH_COMMAND} > FILE) and pass --patch FILE, then answer again.'))
            wanted = transfer['requester']
            data['claims'][number] = {**{key: item for key, item in wanted.items() if key not in ('branch', 'folder')},
                                      'branch': wanted.get('branch'), 'folder': wanted.get('folder'), 'at': now,
                                      'merged_tip': merged_tip}
            transfer.update(state='granted', at=now, told={}, barred=[])
            if patch:
                transfer['patch'] = os.path.abspath(patch)
            transfer['history'].append(entry)
            print(f"handed #{number} over to {side(wanted)}. Stop working on it; your branch {branch or '?'} stays as it is, "
                  'and the new holder continues from it.')
            return 0
    raise RuntimeError('the request keeps changing')


def transfer_arguments(args: list[str]) -> tuple[str, str, str, str, str] | None:
    """(action, issue number, yes or no, reason, patch path) of a transfer command's words, or None when they do not fit."""
    action = args[0].removeprefix('transfer-')
    rest = args[1:]
    if not rest or not re.fullmatch(r'#?0*[1-9][0-9]{0,8}', rest[0]):
        return None
    number, rest, answer = rest[0].lstrip('#0'), rest[1:], ''
    if action == 'answer':
        if not rest or rest[0] not in ('yes', 'no'):
            return None
        answer, rest = rest[0], rest[1:]
    options = {'--reason': '', '--patch': ''}
    while rest:
        if rest[0] not in options or len(rest) < 2 or (rest[0] == '--patch' and answer != 'yes'):
            return None
        options[rest[0]], rest = rest[1], rest[2:]
    return action, number, answer, options['--reason'], options['--patch']


# What a tool call touches

def previews(command: str, args: list[str]) -> bool:
    """A call of a command of CHANGES that only shows something."""
    if args[:1] in (['--help'], ['-h']) or command == 'stash' and args[:1] in (['list'], ['show']):
        return True
    options, given = [], iter(args[:args.index('--')] if '--' in args else args)
    for option in given:
        options.append(option)
        if re.fullmatch(r'-[a-zA-Z]*[mF]|--message|--file', option):
            next(given, None)   # the text of a message is no option
    return ('--dry-run' in options
            or command in PREVIEW_N and any(re.fullmatch(r'-[a-zA-Z]*n[a-zA-Z]*', option) for option in options)
            or command == 'apply' and '--apply' not in options and bool(PREVIEW_APPLY & set(options)))


def git_folders(command: str, cwd: Path) -> list[tuple[Path, str]]:
    """(folder, git command) for each git command in a shell command that changes the folder it runs in. `cd` and `git -C`
    and --work-tree are followed, and so is the end of a ( subshell ); a folder named by a variable is unknown and left out."""
    lexer = shlex.shlex(HEREDOC.sub(r'\3', command), posix=True, punctuation_chars='();<>|&\n')
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = ' \t\r', True, ''
    runs: list[list[str] | str] = [[]]   # the words of each command; '(' and ')' between them
    with contextlib.suppress(ValueError):   # an open quote: what came before it still counts
        for word in lexer:
            if word and set(word) <= set('();|&\n'):
                runs += [*(sign for sign in word if sign in '()'), []]
            else:
                runs[-1].append(word)   # type: ignore[union-attr]   # the last one is always a list

    def moved(folder: Path | None, to: str) -> Path | None:
        to = os.path.expanduser(to)
        if re.search(r'[$`*]', to) or (folder is None and not os.path.isabs(to)):
            return None
        return Path(os.path.normpath((folder or Path('/')) / to))

    found, folder = [], cwd if cwd.is_absolute() else None
    outer: list[Path | None] = []
    for words in runs:
        if isinstance(words, str):
            if words == '(':
                outer.append(folder)
            elif outer:
                folder = outer.pop()
            continue
        while words and (words[0] in SHELL_WORDS or re.fullmatch(r'\w+=.*', words[0], re.S)):
            words = words[1:]
        if words[:1] == ['cd'] and len(words) > 1:
            folder = moved(folder, words[1])
        elif words[:1] == ['git']:
            at, rest = folder, words[1:]
            while rest and rest[0].startswith('-'):
                if rest[0] in ('-C', '--work-tree') and len(rest) > 1:
                    at = moved(at, rest[1])
                elif rest[0].startswith('--work-tree='):
                    at = moved(at, rest[0].partition('=')[2])
                rest = rest[2 if rest[0] in ('-C', '-c', '--git-dir', '--work-tree') else 1:]
            if at and rest and rest[0] in CHANGES and not previews(rest[0], rest[1:]):
                found.append((at, rest[0]))
    return found


def patched(text: Any) -> list[str]:
    return [path.strip() for path in PATCHED.findall(str(text))]


def from_codex(event: dict[str, Any]) -> dict[str, Any]:
    """Codex's hook input in the form of Claude Code's. `codex` and `codex exec` are one process per session, as Claude
    Code is; the app server runs many."""
    pid, argv = client_above('codex')
    if pid is None:
        raise RuntimeError('no codex process above the hook')
    session = str(event['session_id'])
    made = {**event, 'holder': {'pid': pid, 'client': 'Codex', **({'thread': session} if 'app-server' in argv else {})}}
    if event.get('tool_name') == 'apply_patch':
        made |= {'tool_name': 'Edit', 'tool_input': {'file_paths': patched(event['tool_input']['command'])}}
    return made


def from_opencode(event: dict[str, Any]) -> dict[str, Any]:
    """The plugin's input in the form of Claude Code's hook input."""
    tool, given, cwd = event.get('tool'), event.get('input'), Path(str(event.get('directory') or ROOT))
    given = given if isinstance(given, dict) else {}
    made = {'hook_event_name': 'PreToolUse', 'session_id': event['sessionID'],
            'holder': {'pid': int(event['pid']), 'client': 'OpenCode', 'thread': str(event['sessionID'])}}
    if tool == 'shell':
        return {**made, 'cwd': str(cwd / str(given.get('workdir') or '')), 'tool_name': 'Bash', 'tool_input': given}
    paths: list[Any] = [given.get('path')] if tool in ('edit', 'write') else []
    if tool == 'patch':
        paths = patched(given.get('patchText'))
    return {**made, 'cwd': str(cwd), 'tool_name': 'Edit', 'tool_input': {'file_paths': paths}}


def before_tool(event: dict[str, Any]) -> tuple[bool, str | None]:
    """(refused, text) for a tool call that is about to run."""
    global deadline, gave_up
    found, tool, given = settings(), event.get('tool_name'), event.get('tool_input')
    if not isinstance(given, dict):
        return False, None
    cwd = Path(str(event.get('cwd') or ROOT))
    wanted: list[tuple[Path, str | None]] = []   # (path, git command or None for an edit)
    if tool in EDITS:
        for path in given.get('file_paths') or [given.get('file_path') or given.get('notebook_path')]:
            if isinstance(path, str) and path:
                wanted.append((Path(os.path.normpath(cwd / path)), None))
    elif tool == 'Bash' and 'git' in str(given.get('command')):
        wanted += git_folders(str(given['command']), cwd)
    mine = me(event)
    targets: list[tuple[Path, Path, str | None, str | None]] = []   # (top, common Git folder, edited file, git command)
    places: dict[Path, tuple[Path, Path] | None] = {}   # a patch can name many files: Git is asked once per folder
    for path, command in wanted:
        folder = path if command else path.parent
        if folder not in places:
            places[folder] = repository(folder)
        if not (where := places[folder]):
            continue
        rel = None if command else os.path.relpath(path.parent.resolve() / path.name, where[0])
        if rel is None or rel.split(os.sep)[0] != '..':   # else inside .git
            targets.append((*where, rel, command))
    for at in {top for top, _, rel, _ in targets if rel}:   # a file Git ignores: no commit can mix it up
        ignored = (git(at, 'check-ignore', '--', *(rel for top, _, rel, _ in targets if top == at and rel)) or '').splitlines()
        targets = [target for target in targets if target[0] != at or target[2] not in ignored]
    texts: list[str | None] = []
    if found['same_folder'] != 'off' and targets:
        refused, said = hold({top: common for top, common, _, _ in targets}, mine, found)
        if refused:
            return True, said[0]
        texts += said
    end = deadline
    deadline = None if end is None else end - CLAIM_TIME
    for top, common in {top: common for top, common, _, _ in targets}.items() if found['same_file'] != 'off' else ():
        rels = {rel for at, _, rel, _ in targets if at == top and rel}
        if any(at == top and command == 'commit' for at, _, _, command in targets):
            rels |= tracked_changes(top, (git(top, 'merge-base', base_of(top), 'HEAD') or 'HEAD').strip(), [])
        if rels:
            texts.append(elsewhere(top, common, mine, found, sorted(rels)))
    deadline, gave_up = end, False   # a late answer about the files says nothing about the claims
    for top, common in {top: common for top, common, _, _ in targets}.items():
        with contextlib.suppress(OSError, RuntimeError):   # what is said above counts more
            texts.append(claims_of_edit(top, common, mine, found))
    return False, '\n\n'.join(filter(None, texts)) or None


def others_text(folder: Path, mine: dict[str, Any] | None) -> str | None:
    """The folders of this repository that live sessions other than mine hold and that cannot be taken over yet."""
    if not (where := repository(folder)):
        return None
    with state(where[1]) as data:
        folders = sorted(data['folders'].items())
    found = settings()
    return '\n'.join(f"- {path}: branch {holder.get('branch') or '?'}, {named(holder)}, last change {ago(holder['at'])}"
                     for path, holder in folders if Path(path).is_dir() and alive(holder)
                     and not (mine and same(holder, mine)) and not idle_and_clean(Path(path), holder, found)) or None


def hook(event: dict[str, Any]) -> dict[str, Any]:
    global gave_up
    gave_up = False
    name = event.get('hook_event_name')
    if os.environ.get('AGENT_PACK_SESSION_GUARD') == '0':
        return {}
    if name == 'SessionStart':
        folder, said = Path(str(event.get('cwd') or ROOT)), []
        if others := start_text(folder, me(event)):
            said.append(others)
        with contextlib.suppress(Exception):   # what is said above counts more
            if asked := transfer_notes(folder, event):
                said.append(asked)
        return {'hookSpecificOutput': {'hookEventName': name, 'additionalContext': '\n\n'.join(said)}} if said else {}
    if name == 'UserPromptSubmit':
        news = prompt_text(Path(str(event.get('cwd') or ROOT)), me(event))
        return {'hookSpecificOutput': {'hookEventName': name, 'additionalContext': news}} if news else {}
    refused, text = before_tool(event)
    if not refused:
        with contextlib.suppress(Exception):   # the claims and files above count more
            text = '\n\n'.join(filter(None, [text, transfer_notes(Path(str(event.get('cwd') or ROOT)), event)])) or None
    if not text:
        return {}
    answer = {'permissionDecision': 'deny', 'permissionDecisionReason': text} if refused else {'additionalContext': text}
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', **answer}}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    clients = {'opencode': from_opencode, 'codex': from_codex}
    if args == ['--hook'] or args[:2] == ['--hook', '--client'] and args[2:] in [[name] for name in clients]:
        global deadline
        output: dict[str, Any] = {}
        deadline = time.monotonic() + BUDGET
        try:
            event = json.loads(sys.stdin.read() or '{}')
            if isinstance(event, dict):
                output = hook(event if args == ['--hook'] else clients[args[2]](event))
        except Exception:  # a hook must never break the tool call
            output = {}
        print(json.dumps(output))
        return 0
    if args == ['status']:
        print(others_text(Path.cwd(), None) or 'No live session holds a folder of this repository.')
        print(f'Claimed issues:\n{claimed}' if (claimed := claims_text(Path.cwd(), True)) else 'No issue is claimed.')
        if (where := repository(Path.cwd())) and (manager := live_manager(read_state(where[1])[1])):
            print(f"Manager session: {manager['name']}, {named(manager)}")
        if planned := plans_status(Path.cwd()):
            print(f'Planned issues:\n{planned}')
        if asked := transfers_status(Path.cwd()):
            print(f'Requests to hand an issue over:\n{asked}')
        return 0
    if args[:1] in (['transfer-request'], ['transfer-answer'], ['transfer-appeal']):
        if not (parsed := transfer_arguments(args)):
            print((__doc__ or '').strip(), file=sys.stderr)
            return 2
        try:
            return transfer_command(*parsed)
        except OSError as error:
            print(f'the requests cannot be written ({error}); in a sandbox, run this outside it', file=sys.stderr)
            return 1
    if args[:1] in (['claim'], ['unclaim'], ['done'], ['plan'], ['unplan']) and len(args) > 1 and all(re.fullmatch(r'#?0*[1-9][0-9]{0,8}', arg) for arg in args[1:]):
        try:
            return claim_command(args[0], list(dict.fromkeys(arg.lstrip('#0') for arg in args[1:])))
        except OSError as error:
            print(f'the claims cannot be written ({error}); in a sandbox, run this outside it', file=sys.stderr)
            return 1
    if args[:1] == ['release'] and len(args) <= 2:
        where = repository(Path(args[1] if len(args) == 2 else '.').resolve())
        if not where:
            print('not a Git checkout', file=sys.stderr)
            return 1
        with state(where[1]) as data:
            if being_removed(data['folders'].get(str(where[0]))):   # the mark is all that refuses an edit there now
                print(f'{where[0]} is being removed by tidy.py or worktrees.py --gc; not released', file=sys.stderr)
                return 1
            holder = data['folders'].pop(str(where[0]), None)
        print(f'{where[0]}: ' + (f"released (it was held by {named(holder)})" if holder else 'nobody held it'))
        return 0
    print((__doc__ or '').strip(), file=sys.stderr)
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
