#!/usr/bin/env python3
"""PreToolUse hook of shell commands: hold an irreversible action for a person, even in auto mode and under allow rules.

Held, with a reason that names the class: a push to the default branch (default_branches, or the remote's HEAD), a
force push (--force, -f, a +refspec; --force-with-lease to another branch passes), publish and deploy commands, outbound
messages and, in a command that runs an SQL client, destructive SQL (DROP, TRUNCATE, DELETE FROM without WHERE). The
patterns are in config/guard.json over templates/guard.json, key by key. Everything else, read-only calls included,
passes without a word.

Claude Code gets the decision `ask` (a hook's ask reaches the prompt in auto mode; deny > defer > ask > allow) and
Antigravity `force_ask` (it ignores cached approvals). Codex and OpenCode cannot ask from a hook: they get a deny whose
reason tells the agent to hand the command to the user. AGENT_PACK_IRREVERSIBLE_GUARD=0 in the client's environment
turns it off. A broken config/guard.json falls back to the template with one stderr line; on any other problem the hook
prints {} and exits 0.

Usage:
  python3 scripts/irreversible_guard.py --hook                        # stdin: Claude Code's hook input
  python3 scripts/irreversible_guard.py --hook --client codex         # stdin: Codex's hook input
  python3 scripts/irreversible_guard.py --hook --client opencode      # stdin: {tool, input, directory} from the plugin
  python3 scripts/irreversible_guard.py --hook --client antigravity   # stdin: agy's PreToolUse input
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
from session_guard import HEREDOC  # noqa: E402 (after dont_write_bytecode)

ROOT = Path(__file__).resolve().parents[1]
CONFIG = 'config/guard.json'
TEMPLATE = ROOT / 'templates/guard.json'
FLAGS = ('push_to_default_branch', 'force_push')
LISTS = ('default_branches', 'publish', 'deploy', 'outbound', 'sql_clients', 'destructive_sql', 'sql_without_where')
REGEXES = ('destructive_sql', 'sql_without_where')
COMMANDS = {'publish': 'publish', 'deploy': 'deploy', 'outbound': 'outbound message'}
# Words in front of the program that do not change what runs.
WRAPPERS = {'sudo', 'env', 'command', 'exec', 'time', 'nohup', 'nice', 'builtin', '!', '{', 'if', 'then', 'else', 'elif',
            'while', 'until', 'do'}
SHELLS = {'sh', 'bash', 'zsh', 'dash', 'ksh'}
GIT_OPTION_ARGS = {'-C', '-c', '--git-dir', '--work-tree', '--namespace'}
PUSH_OPTION_ARGS = {'-o', '--push-option', '--repo', '--receive-pack', '--exec'}
GIT_TIMEOUT = 3


def load(root: Path | None = ROOT) -> dict[str, Any]:
    """config/guard.json of root over the template, key by key (root None: the template alone). Raises ValueError."""
    found: dict[str, Any] = json.loads(TEMPLATE.read_text(encoding='utf-8'))
    path = root / CONFIG if root else None
    if path and path.is_file():
        try:
            own = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as error:
            raise ValueError(f'{CONFIG}: {error}') from None
        if not isinstance(own, dict):
            raise ValueError(f'{CONFIG}: the file must be a JSON object')
        if unknown := sorted(set(own) - set(found)):
            raise ValueError(f"{CONFIG}: unknown key {', '.join(unknown)}; known: {', '.join(found)}")
        found.update(own)
    for key in FLAGS:
        if not isinstance(found[key], bool):
            raise ValueError(f'{CONFIG}: {key} must be true or false')
    for key in LISTS:
        if not isinstance(found[key], list) or not all(isinstance(item, str) and item.strip() for item in found[key]):
            raise ValueError(f'{CONFIG}: {key} must be a list of non-empty strings')
    for key in REGEXES:
        for pattern in found[key]:
            try:
                re.compile(pattern)
            except re.error as error:
                raise ValueError(f'{CONFIG}: {key}: {pattern!r}: {error}') from None
    return found


def settings(root: Path) -> dict[str, Any]:
    try:
        return load(root)
    except ValueError as error:
        print(f'irreversible_guard: {error}; using templates/guard.json', file=sys.stderr)
        return load(None)


def simple_commands(text: str, depth: int = 0) -> list[list[str]]:
    """The words of each simple command in a shell line, wrappers and VAR=value in front left out; the strings of
    `sh -c` and `eval` are split too."""
    lexer = shlex.shlex(HEREDOC.sub(r'\3', text), posix=True, punctuation_chars='();<>|&\n')
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = ' \t\r', True, ''
    runs: list[list[str]] = [[]]
    try:
        for word in lexer:
            if word and set(word) <= set('();<>|&\n'):
                runs.append([])
            else:
                runs[-1].append(word)
    except ValueError:   # an open quote: what came before it still counts
        pass
    found = []
    for words in runs:
        while words and (words[0] in WRAPPERS or re.fullmatch(r'\w+=.*', words[0], re.S)):
            words = words[1:]
        if not words:
            continue
        found.append(words)
        inner = None
        if os.path.basename(words[0]) in SHELLS:
            flags = [i for i, word in enumerate(words[1:], 1) if re.fullmatch(r'-[a-z]*c[a-z]*', word)]
            inner = words[flags[0] + 1] if flags and flags[0] + 1 < len(words) else None
        elif words[0] == 'eval':
            inner = ' '.join(words[1:])
        if inner and depth < 3:
            found += simple_commands(inner, depth + 1)
    return found


def git(folder: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(['git', '-C', str(folder), *args], capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def push_classes(words: list[str], cwd: Path, found: dict[str, Any]) -> list[str]:
    """The classes of a `git ... push ...` command: push to the default branch, force push."""
    rest, at = words[1:], cwd
    while rest and rest[0].startswith('-'):
        if rest[0] == '-C' and len(rest) > 1:
            at = at / os.path.expanduser(rest[1])
        rest = rest[2 if rest[0] in GIT_OPTION_ARGS else 1:]
    if rest[:1] != ['push']:
        return []
    options, positional, args = [], [], iter(rest[1:])
    for arg in args:
        if arg == '--':
            positional += list(args)
        elif arg.startswith('-'):
            options.append(arg)
            if arg in PUSH_OPTION_ARGS:
                next(args, None)
        else:
            positional.append(arg)
    classes = []
    forced = any(option == '--force' or re.fullmatch(r'-[a-zA-Z]*f[a-zA-Z]*', option) for option in options)
    if found['force_push'] and (forced or any(spec.startswith('+') for spec in positional[1:])):
        classes.append('force push')
    if not found['push_to_default_branch']:
        return classes
    remote = positional[0] if positional else 'origin'
    defaults = set(found['default_branches'])
    if head := git(at, 'symbolic-ref', '--short', f'refs/remotes/{remote}/HEAD'):
        defaults.add(head.removeprefix(f'{remote}/'))
    if {'--all', '--branches', '--mirror'} & set(options):
        targets = set(defaults)
    elif positional[1:]:
        targets = set()
        for spec in positional[1:]:
            target = spec.lstrip('+').rpartition(':')[2] or spec.lstrip('+')
            if target in ('HEAD', '@'):
                target = git(at, 'symbolic-ref', '--short', '-q', 'HEAD') or ''
            targets.add(target.removeprefix('refs/heads/'))
    elif '--tags' in options:
        targets = set()
    else:   # the current branch, as push.default simple and current do
        targets = {git(at, 'symbolic-ref', '--short', '-q', 'HEAD') or ''}
    if targets & defaults:
        classes.insert(0, 'push to the default branch')
    return classes


def runs_prefix(words: list[str], entry: str) -> bool:
    """True when words run the command of a config entry such as `kubectl apply`: the same program, and the entry's
    other words among its arguments, in order. A --dry-run call passes."""
    wanted = entry.split()
    if os.path.basename(words[0]) != wanted[0] or any(word.startswith('--dry-run') for word in words):
        return False
    args = iter(words[1:])
    return all(word in args for word in wanted[1:])


def sql_classes(text: str, found: dict[str, Any]) -> list[str]:
    statements = re.split(r'[;"\']', text)
    if any(re.search(pattern, text, re.I) for pattern in found['destructive_sql']) or any(
            (hit := re.search(pattern, statement, re.I)) and not re.search(r'\bWHERE\b', statement[hit.end():], re.I)
            for statement in statements for pattern in found['sql_without_where']):
        return ['destructive SQL']
    return []


def classes_of(command: str, cwd: Path, found: dict[str, Any]) -> list[str]:
    """The irreversible classes a shell command matches, in order, without repeats."""
    classes: list[str] = []
    runs = simple_commands(command)
    folder = cwd
    for words in runs:
        if words[0] == 'cd' and len(words) > 1 and not re.search(r'[$`*]', words[1]):
            # shortcut: a cd inside ( ) still moves the commands after it; follow subshells once that misses a held push
            folder = folder / os.path.expanduser(words[1])
        elif os.path.basename(words[0]) == 'git':
            classes += push_classes(words, folder, found)
        for key, name in COMMANDS.items():
            if any(runs_prefix(words, entry) for entry in found[key]):
                classes.append(name)
    if any(os.path.basename(words[0]) in found['sql_clients'] or set(found['sql_clients']) & set(words) for words in runs):
        classes += sql_classes(command, found)
    return list(dict.fromkeys(classes))


def reason(event: dict[str, Any], root: Path | None = None, client: str = 'claude') -> str | None:
    """Why this shell command waits for a person, or None to let it pass."""
    if os.environ.get('AGENT_PACK_IRREVERSIBLE_GUARD') == '0':
        return None
    shell = shell_call(event, client)
    if shell is None:
        return None
    command, cwd = shell
    classes = classes_of(command, cwd, settings(root or ROOT))
    if not classes:
        return None
    text = (f"Irreversible action ({', '.join(classes)}): a person confirms it before it runs "
            f'(config/guard.json, AGENT_PACK_IRREVERSIBLE_GUARD=0 turns the guard off).')
    if client in ('codex', 'opencode'):
        text += (' This client cannot ask from a hook, so the command did not run: show the user the exact command and '
                 'let them run it, or wait until they turn the guard off.')
    return text


def shell_call(event: dict[str, Any], client: str) -> tuple[str, Path] | None:
    """(command, folder it runs in) of a client's shell tool event, or None for any other event."""
    if client == 'antigravity':
        call = event.get('toolCall')
        if not isinstance(call, dict) or call.get('name') != 'run_command' or not isinstance(call.get('args'), dict):
            return None
        command, cwd = call['args'].get('CommandLine'), call['args'].get('Cwd') or event.get('cwd')
    elif client == 'opencode':
        given = event.get('input')
        if event.get('tool') != 'shell' or not isinstance(given, dict):
            return None
        command, cwd = given.get('command'), Path(str(event.get('directory') or ROOT)) / str(given.get('workdir') or '')
    else:
        given = event.get('tool_input')
        if event.get('tool_name') != 'Bash' or not isinstance(given, dict):
            return None
        command, cwd = given.get('command'), event.get('cwd')
    if not isinstance(command, str) or not command.strip():
        return None
    return command, Path(str(cwd or ROOT))


def output(text: str | None, client: str) -> dict[str, Any]:
    if not text:
        return {}
    if client == 'antigravity':   # parsed strictly as PreToolHookResult: no other keys
        return {'decision': 'force_ask', 'reason': text}
    decision = 'deny' if client in ('codex', 'opencode') else 'ask'
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': decision,
                                   'permissionDecisionReason': text}}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    clients = ('codex', 'opencode', 'antigravity')
    if args != ['--hook'] and not (args[:2] == ['--hook', '--client'] and len(args) == 3 and args[2] in clients):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    client = args[2] if len(args) == 3 else 'claude'
    result: dict[str, Any] = {}
    try:
        event = json.loads(sys.stdin.read() or '{}')
        result = output(reason(event, client=client), client) if isinstance(event, dict) else {}
    except Exception as error:  # a hook must never break the tool call
        print(f'irreversible_guard: {type(error).__name__}: {error}; the command is not held', file=sys.stderr)
        result = {}
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
