#!/usr/bin/env python3
"""Keep parallel sessions out of each other's way. Claude Code hook (PreToolUse of the editing tools and Bash, SessionStart).

- One folder, one session. The first session that edits files of a Git checkout or worktree, or runs a git command that
  changes it, holds that folder. Another live session is refused there and gets the command for a worktree of its own.
  Nothing is moved or stashed. The folder is free once the holder's process ended, or once the holder changed nothing
  there for idle_minutes and left no uncommitted changes.
- The same file in another worktree: the session is told once, before the edit, or at `git commit` for files that were
  changed through the shell. Git is the source, so changes of any client count.
- SessionStart names the folders that other live sessions hold.

The holders are in <git common dir>/agent-pack-sessions.json, which all worktrees of a repository share. The settings are
`sessions` of config/agent-pack.json; AGENT_PACK_SESSION_GUARD=0 turns the hook off. A problem of the hook's own never
stops a tool call: it prints {} and exits 0. An edit made through the shell is seen only at the next git command.

Usage:
  session_guard.py --hook              # stdin: the hook's JSON input
  session_guard.py status              # who holds which folder of this repository
  session_guard.py release [FOLDER]    # give a folder (default: this one) free; for the user to decide
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shlex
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
from worktrees import default_base, parse_worktrees  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STATE = 'agent-pack-sessions.json'
DEFAULTS: dict[str, Any] = {'same_folder': 'block', 'same_file': 'warn', 'idle_minutes': 30, 'recent_days': 3,
                            'ignore_paths': []}
MODES = {'same_folder': ('block', 'warn', 'off'), 'same_file': ('warn', 'off')}
EDITS = ('Edit', 'Write', 'MultiEdit', 'NotebookEdit')
# git commands that change the files, the index or the branch of the folder they run in.
CHANGES = {'add', 'am', 'apply', 'checkout', 'cherry-pick', 'clean', 'commit', 'merge', 'mv', 'pull', 'rebase', 'reset',
           'restore', 'revert', 'rm', 'stash', 'switch'}
RECHECK = 600        # seconds until a file that was clean elsewhere is looked up again
LOCK_WAIT = 2.0
KEEP = 7 * 86400     # seconds a session's list of checked files is kept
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
    for key in ('idle_minutes', 'recent_days'):
        if isinstance(found[key], bool) or not isinstance(found[key], int) or found[key] <= 0:
            raise ValueError(f'sessions.{key} is a whole number above 0')
    if not isinstance(found['ignore_paths'], list) or not all(isinstance(item, str) and item for item in found['ignore_paths']):
        raise ValueError('sessions.ignore_paths is a list of globs')
    return found


def settings(root: Path | None = None) -> dict[str, Any]:
    """guard_settings of root's config; the defaults when it is missing or invalid (the sync names the error)."""
    try:
        return guard_settings(json.loads(((root or ROOT) / 'config/agent-pack.json').read_text(encoding='utf-8')))
    except (OSError, ValueError, AttributeError):
        return dict(DEFAULTS)


def git(folder: Path | str, *args: str) -> str | None:
    """Output of a read-only git command in folder, or None when it fails."""
    try:
        done = subprocess.run(['git', '--no-optional-locks', '-C', str(folder), '-c', 'core.quotepath=off', *args],
                              capture_output=True, text=True, errors='replace', timeout=4)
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
    """When the process began, in the system's own notation, or None when it does not run: a pid is used again."""
    if PROC.is_dir():
        try:
            return (PROC / str(pid) / 'stat').read_text().rpartition(')')[2].split()[19]
        except (OSError, IndexError):
            return None
    try:
        return subprocess.run(['ps', '-o', 'lstart=', '-p', str(pid)], capture_output=True, text=True,
                              timeout=4).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def client_pid() -> int:
    """The Claude Code process that runs this hook: the nearest one above it, else the direct parent."""
    pid = os.getppid()
    while pid > 1:
        if any(os.path.basename(part) == 'claude' for part in argv_of(pid)[:2]):
            return pid
        try:
            pid = int((PROC / str(pid) / 'stat').read_text().rpartition(')')[2].split()[1])
        except (OSError, IndexError, ValueError):
            break
    return os.getppid()


def me(event: dict[str, Any]) -> dict[str, Any]:
    pid = client_pid()
    return {'session': str(event.get('session_id') or ''), 'pid': pid, 'start': started(pid)}


def same(one: dict[str, Any], other: dict[str, Any]) -> bool:
    """One session: the same process (after /clear it has a new id) or the same id (resumed in a new process)."""
    return ((one.get('pid'), one.get('start')) == (other.get('pid'), other.get('start'))
            or bool(one.get('session')) and one.get('session') == other.get('session'))


def alive(holder: dict[str, Any]) -> bool:
    pid = holder.get('pid')
    return isinstance(pid, int) and bool(holder.get('start')) and started(pid) == holder['start']


# The state file

@contextlib.contextmanager
def state(common: Path) -> Iterator[dict[str, Any]]:
    """The repository's state under a lock, written back when it changed; a file that cannot be read starts anew."""
    with open(common / f'{STATE}.lock', 'a', encoding='utf-8') as lock:
        end = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.02)
        path = common / STATE
        try:
            text = path.read_text(encoding='utf-8')
            data = json.loads(text)
            if not all(isinstance(data[key], dict) and all(isinstance(item, dict) for item in data[key].values())
                       for key in ('folders', 'files')):
                raise ValueError
        except (OSError, ValueError, TypeError, KeyError):
            text, data = '', {'folders': {}, 'files': {}}
        yield data
        if (new := json.dumps(data, indent=1, sort_keys=True)) != text:
            temporary = path.with_name(f'{STATE}.tmp')
            temporary.write_text(new, encoding='utf-8')
            temporary.replace(path)


def uncommitted(top: Path) -> list[str] | None:
    found = git(top, 'status', '--porcelain')
    return None if found is None else [line[3:] for line in found.splitlines()]


def ago(then: float) -> str:
    minutes = max(0, int((time.time() - then) / 60))
    return f'{minutes} min ago' if minutes < 120 else f'{minutes // 60} h ago'


def own_worktree(top: Path, session: str) -> str:
    """The command that makes this session's own worktree next to the main checkout."""
    listed = parse_worktrees(top)
    main = Path(str(listed[0]['worktree'])) if listed else top
    name = re.sub(r'\W', '', session)[:8] or str(os.getpid())
    path, branch, number = main.with_name(f'{main.name}-{name}'), f'session-{name}', 1
    while path.exists() or git(top, 'rev-parse', '--verify', '-q', f'refs/heads/{branch}') is not None:
        number += 1
        path, branch = main.with_name(f'{main.name}-{name}-{number}'), f'session-{name}-{number}'
    return shlex.join(['git', '-C', str(main), 'worktree', 'add', '-b', branch, str(path), base_of(top)])


def base_of(top: Path) -> str:
    try:
        base = resolved_pr_base(top)
    except (OSError, ValueError, SystemExit):
        base = None
    if base and git(top, 'rev-parse', '--verify', '-q', f'origin/{base}') is not None:
        return f'origin/{base}'
    return default_base(top)


def hold(top: Path, common: Path, mine: dict[str, Any], found: dict[str, Any]) -> tuple[bool, str | None]:
    """(refused, text): take the folder for this session, or say who holds it. A folder is taken over from a session that
    ended, or that is idle and left nothing uncommitted."""
    with state(common) as data:
        folders = data['folders']
        for gone in [path for path in folders if not Path(path).is_dir()]:
            del folders[gone]
        holder = folders.get(str(top))
        note = None
        if holder and not same(holder, mine):
            at = float(holder.get('at') or 0)
            if alive(holder):
                idle = time.time() - at > found['idle_minutes'] * 60
                if not idle or uncommitted(top) != []:
                    who = (f"{top} is in use by another live session (pid {holder['pid']}, branch "
                           f"{holder.get('branch') or '?'}, last change {ago(at)})")
                    if found['same_folder'] == 'block':
                        return True, (
                            f'{who}. Nothing was changed. Do not work around this: make your own worktree and go on there '
                            f'without asking, with absolute paths:\n{own_worktree(top, mine["session"])}\n'
                            'Start it from another ref when your task builds on one. Leave the files of the other session '
                            'alone. Ask the user only when your task needs its uncommitted changes.')
                    return False, f'{who}. Your changes can mix with its own; a worktree of your own avoids that.'
            elif left := uncommitted(top):
                note = (f'{top} holds uncommitted changes of a session that ended: {", ".join(left[:5])}'
                        f'{f" and {len(left) - 5} more" if len(left) > 5 else ""}. Do not discard them or put them in your '
                        'commit unless the user says so.')
        branch = (git(top, 'branch', '--show-current') or '').strip()
        folders[str(top)] = {**mine, 'at': time.time(), 'branch': branch}
        return False, note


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
    named = (git(folder, 'diff', '--name-only', '-z', start, '--', *specs) or '') + (
        git(folder, 'ls-files', '--others', '--exclude-standard', '-z', '--', *specs) or '')
    return sorted(set(filter(None, named.split('\0'))))


def elsewhere(top: Path, common: Path, mine: dict[str, Any], found: dict[str, Any], rels: list[str]) -> str | None:
    """Which of rels another worktree changed too, each named once per session and worktree."""
    key = f"{mine['pid']}:{mine['start']}"
    now = time.time()
    with state(common) as data:
        for old in [name for name, files in data['files'].items() if now - float(files.get('at') or 0) > KEEP]:
            del data['files'][old]
        seen = dict(data['files'].get(key, {}))
    rels = [rel for rel in rels if not matches(found['ignore_paths'], rel)
            and now - float(seen.get(f'{top}/{rel}', [0])[0]) > RECHECK]
    if not rels:
        return None
    others = [item for item in parse_worktrees(top) if 'bare' not in item and 'prunable' not in item
              and Path(str(item['worktree'])) != top and Path(str(item['worktree'])).is_dir()]
    base, since = base_of(top), now - found['recent_days'] * 86400
    with ThreadPoolExecutor(8) as pool:
        both = list(pool.map(lambda item: changed_in(Path(str(item['worktree'])), base, rels, since), others))
    lines = []
    for rel in rels:
        told = list(seen.get(f'{top}/{rel}', [0, []])[1])
        for item, files in zip(others, both, strict=True):
            if rel in files and item['worktree'] not in told:
                told.append(item['worktree'])
                branch = str(item.get('branch', 'no branch')).removeprefix('refs/heads/')
                lines.append(f"- {rel}: {branch} ({item['worktree']})")
        seen[f'{top}/{rel}'] = [now, told]
    with state(common) as data:
        data['files'][key] = {**data['files'].get(key, {}), **seen, 'at': now}
    if not lines:
        return None
    more = f'\n- and {len(lines) - 10} more' if len(lines) > 10 else ''
    return ('Also changed in another worktree of this repository, so a merge conflict is likely:\n' + '\n'.join(lines[:10])
            + more + '\nLook at that change first (git -C <worktree> diff) and keep yours small there. When both change the '
            'same lines or the same behaviour, tell the user.')


# What a tool call touches

def git_folders(command: str, cwd: Path) -> list[tuple[Path, str]]:
    """(folder, git command) for each git command in a shell command that changes the folder it runs in. `cd` and `git -C`
    are followed; a folder named by a variable is unknown and left out."""
    lexer = shlex.shlex(HEREDOC.sub(r'\3', command), posix=True, punctuation_chars='();<>|&\n')
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = ' \t\r', True, ''
    runs: list[list[str]] = [[]]
    with contextlib.suppress(ValueError):   # an open quote: what came before it still counts
        for word in lexer:
            if word and set(word) <= set('();|&\n'):
                runs.append([])
            else:
                runs[-1].append(word)

    def moved(folder: Path | None, to: str) -> Path | None:
        to = os.path.expanduser(to)
        if re.search(r'[$`*]', to) or (folder is None and not os.path.isabs(to)):
            return None
        return Path(os.path.normpath((folder or Path('/')) / to))

    found, folder = [], cwd if cwd.is_absolute() else None
    for words in runs:
        while words and re.fullmatch(r'\w+=.*', words[0], re.S):
            words = words[1:]
        if words[:1] == ['cd'] and len(words) > 1:
            folder = moved(folder, words[1])
        elif words[:1] == ['git']:
            at, rest = folder, words[1:]
            while rest and rest[0].startswith('-'):
                if rest[0] == '-C' and len(rest) > 1:
                    at = moved(at, rest[1])
                rest = rest[2 if rest[0] in ('-C', '-c', '--git-dir', '--work-tree') else 1:]
            if at and rest and rest[0] in CHANGES and rest[1:2] not in (['list'], ['show'], ['--help'], ['-h']):
                found.append((at, rest[0]))
    return found


def before_tool(event: dict[str, Any]) -> tuple[bool, str | None]:
    """(refused, text) for a tool call that is about to run."""
    found, tool, given = settings(), event.get('tool_name'), event.get('tool_input')
    if not isinstance(given, dict):
        return False, None
    cwd = Path(str(event.get('cwd') or ROOT))
    wanted: list[tuple[Path, str | None]] = []   # (path, git command or None for an edit)
    if tool in EDITS:
        path = given.get('file_path') or given.get('notebook_path')
        if isinstance(path, str) and path:
            wanted.append((Path(os.path.normpath(cwd / path)), None))
    elif tool == 'Bash' and 'git' in str(given.get('command')):
        wanted += git_folders(str(given['command']), cwd)
    mine, texts, held = me(event), [], set()
    for path, command in wanted:
        where = repository(path)
        if not where:
            continue
        top, common = where
        rel = None
        if command is None:
            rel = os.path.relpath(path.parent.resolve() / path.name, top)
            if rel.startswith('..') or git(top, 'check-ignore', '-q', '--', rel) is not None:
                continue   # inside .git, or a file Git ignores: no commit can mix it up
        if found['same_folder'] != 'off' and top not in held:
            refused, text = hold(top, common, mine, found)
            if refused:
                return True, text
            held.add(top)
            texts.append(text)
        if found['same_file'] != 'off' and (rel or command == 'commit'):
            start = (git(top, 'merge-base', base_of(top), 'HEAD') or 'HEAD').strip() if rel is None else ''
            rels = [rel] if rel else list(filter(None, (git(top, 'diff', '--name-only', '-z', start) or '').split('\0')))
            texts.append(elsewhere(top, common, mine, found, rels))
    return False, '\n\n'.join(filter(None, texts)) or None


def others_text(folder: Path, mine: dict[str, Any] | None) -> str | None:
    """The folders of this repository that live sessions other than mine hold."""
    if not (where := repository(folder)):
        return None
    with state(where[1]) as data:
        held = [(path, holder) for path, holder in sorted(data['folders'].items())
                if Path(path).is_dir() and alive(holder) and not (mine and same(holder, mine))]
    return '\n'.join(f"- {path}: branch {holder.get('branch') or '?'}, pid {holder['pid']}, last change {ago(holder['at'])}"
                     for path, holder in held) or None


def hook(event: dict[str, Any]) -> dict[str, Any]:
    name = event.get('hook_event_name')
    if os.environ.get('AGENT_PACK_SESSION_GUARD') == '0':
        return {}
    if name == 'SessionStart':
        if settings()['same_folder'] == 'off' or not (
                text := others_text(Path(str(event.get('cwd') or ROOT)), me(event))):
            return {}
        return {'hookSpecificOutput': {'hookEventName': name, 'additionalContext':
                'Other live sessions work in this repository; do not edit in their folders, use a worktree of your own:\n' + text}}
    refused, text = before_tool(event)
    if not text:
        return {}
    answer = {'permissionDecision': 'deny', 'permissionDecisionReason': text} if refused else {'additionalContext': text}
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', **answer}}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ['--hook']:
        output: dict[str, Any] = {}
        try:
            event = json.loads(sys.stdin.read() or '{}')
            output = hook(event) if isinstance(event, dict) else {}
        except Exception:  # a hook must never break the tool call
            output = {}
        print(json.dumps(output))
        return 0
    if args == ['status']:
        print(others_text(Path.cwd(), None) or 'No live session holds a folder of this repository.')
        return 0
    if args[:1] == ['release'] and len(args) <= 2:
        where = repository(Path(args[1] if len(args) == 2 else '.').resolve())
        if not where:
            print('not a Git checkout', file=sys.stderr)
            return 1
        with state(where[1]) as data:
            holder = data['folders'].pop(str(where[0]), None)
        print(f'{where[0]}: ' + (f"released (it was held by pid {holder['pid']})" if holder else 'nobody held it'))
        return 0
    print((__doc__ or '').strip(), file=sys.stderr)
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
