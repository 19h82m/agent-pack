#!/usr/bin/env python3
"""PreToolUse hook of shell commands: hold an irreversible action for a person, even in auto mode and under allow rules.

Held, with a reason that names the class: a push to the default branch (default_branches, or the remote's HEAD), a
force push (--force, -f, a +refspec; --force-with-lease to another branch passes), publish and deploy commands (also
infrastructure changes: OpenTofu, Terragrunt, CDK, Pulumi, destructive AWS CLI calls), outbound messages and, in a command that runs an SQL client, destructive SQL (DROP, TRUNCATE, DELETE FROM without WHERE). The
patterns are in config/guard.json over templates/guard.json, key by key. Everything else, read-only calls included,
passes without a word.

Claude Code gets the decision `ask` (deny > defer > ask > allow) and Antigravity `force_ask` (it ignores cached
approvals). Codex and OpenCode cannot ask from a hook, and neither can Claude Code in auto mode (its event says
`permission_mode: "auto"`): there a hook's `ask` goes to the auto mode classifier, which ran `git push --dry-run origin
HEAD:main` with no prompt (observed live in Claude Code 2.1.352, 2026-12-22). These get a deny whose reason tells the
agent to hand the command to the user. AGENT_PACK_IRREVERSIBLE_GUARD=0 in the client's environment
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
LISTS = ('default_branches', 'publish', 'deploy', 'outbound', 'no_dry_run', 'sql_clients', 'destructive_sql',
         'sql_without_where')
REGEXES = ('destructive_sql', 'sql_without_where')
COMMANDS = {'publish': 'publish', 'deploy': 'deploy', 'outbound': 'outbound message'}
# Words in front of the program that do not change what runs, with their options that take a value.
WRAPPERS = {'sudo', 'env', 'command', 'exec', 'time', 'nohup', 'nice', 'builtin', '!', '{', 'if', 'then', 'else', 'elif',
            'while', 'until', 'do'}
WRAPPER_ARGS = {'sudo': {'-u', '-g', '-C', '-D', '-h', '-p', '-r', '-t', '-T', '-U', '--user', '--group', '--chdir'},
                'env': {'-u', '--unset', '-C', '--chdir'}, 'nice': {'-n', '--adjustment'},
                'time': {'-f', '--format', '-o', '--output'}, 'exec': {'-a'}}
SHELLS = {'sh', 'bash', 'zsh', 'dash', 'ksh'}
# Global options of docker and podman (in front of `exec`) and of the prefix programs that take a value in the next word.
CONTAINER_ARGS = {'--context', '-c', '-H', '--host', '--config', '-l', '--log-level', '--connection', '--url',
                  '--identity', '--root', '--runroot', '--cgroup-manager'}
VALUE_OPTIONS = {'--context', '--namespace', '-n', '--cluster', '--user', '--kubeconfig', '--kube-context', '-s',
                 '--server', '--token', '--as', '--as-group', '--repo', '-R', '--prefix', '--registry', '-w',
                 '--workspace', '--otp', '--manifest-path', '-p', '--package', '-C', '--chdir'}
EXEC_ARGS = {'-e', '--env', '--env-file', '-u', '--user', '-w', '--workdir', '--detach-keys'}
GIT_OPTION_ARGS = {'-C', '-c', '--git-dir', '--work-tree', '--namespace'}
PUSH_OPTION_ARGS = {'-o', '--push-option', '--receive-pack', '--exec'}
PUNCTUATION = '();<>|&\n'
DRY_RUN = re.compile(r'--dry-run(?:=(\w+))?')
# Outside quotes: a comment line and the fd of a redirection that touches its operator (2>&1; `123 >log` keeps 123).
SHELL_NOISE = re.compile(r'''('[^']*'|"(?:\\.|[^"\\])*")|^[ \t]*\#.*$|(?<![^\s;&|()])\d+(?=[<>])''', re.M)
# A string literal, a quoted identifier, a block comment and a line comment of SQL: what they hold is no statement. A
# dollar-quoted literal stays: it may be an executable body (`DO $$ ... $$`, CREATE FUNCTION).
SQL_NOISE = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`[^`]*`|/\*.*?\*/|--[^\n]*", re.S)
GIT_TIMEOUT = 3
# shortcut: a shell parser stays incomplete: variables, $(...) words as programs, eval of built strings, `env -S`,
# `docker compose exec`, a trailing `# comment` (its words stay arguments) and SQL read from a file (`psql -f`,
# `< dump.sql`) are not followed; extend the parser when a missed or a false hold shows up in use.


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


def skip_options(words: list[str], takes: set[str], dash: bool = False) -> list[str]:
    """words without the leading options; takes are the options with a value in the next word (also last in a cluster
    such as -iu); a lone `-` counts as an option only with dash."""
    while words and words[0].startswith('-') and (words[0] != '-' or dash):
        option, words = words[0], words[1:]
        if option == '--':
            break
        if option.startswith('--'):
            if option in takes:
                words = words[1:]
            continue
        for at, letter in enumerate(option[1:], 2):   # a cluster such as -Eu: a value option takes the rest
            if f'-{letter}' in takes:
                words = words[1:] if at == len(option) else words
                break
    return words


def unwrapped(words: list[str]) -> list[str]:
    """words without the wrappers in front (with their options) and VAR=value."""
    while words:
        name = os.path.basename(words[0])
        if name in WRAPPERS:
            words = skip_options(words[1:], WRAPPER_ARGS.get(name, set()), dash=name == 'env')   # env - : no environment
        elif re.fullmatch(r'\w+=.*', words[0], re.S):
            words = words[1:]
        else:
            break
    return words


def exec_target(words: list[str]) -> list[str]:
    """The words a `docker exec [options] <container> ...` or `kubectl exec ... -- ...` runs inside, else []."""
    name = os.path.basename(words[0])
    if name in ('docker', 'podman'):
        rest = words[1:]
        rest = skip_options(rest, CONTAINER_ARGS, dash=True)
        if rest[:1] != ['exec']:
            return []
        return skip_options(rest[1:], EXEC_ARGS, dash=True)[1:]
    if name == 'kubectl' and 'exec' in words and '--' in words:
        return words[words.index('--') + 1:]
    return []


def simple_commands(text: str, depth: int = 0) -> list[list[str]]:
    """The words of each simple command in a shell line, wrappers and VAR=value in front left out; the strings of
    `sh -c` and `eval` and the command of `docker exec`/`kubectl exec` are split too. Redirections and comment lines
    are no command words; a here-string's word stays, as the input an SQL client reads."""
    text = SHELL_NOISE.sub(lambda match: match.group(1) or '', HEREDOC.sub(r'\3', text))
    lexer = shlex.shlex(text, posix=True, punctuation_chars=PUNCTUATION)
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = ' \t\r', True, ''
    runs: list[list[str]] = [[]]
    target = False   # the next word is a redirection's file or fd
    try:
        for word in lexer:
            if not (word and set(word) <= set(PUNCTUATION)):
                if not target:
                    runs[-1].append(word)
                target = False
                continue
            redirect = bool(set(word) & set('<>'))
            if not redirect or set(word) - set('<>&'):
                runs.append([])
            target = redirect and word != '<<<'
    except ValueError:   # an open quote: what came before it still counts
        pass
    found = []
    for words in runs:
        words = unwrapped(words)
        if not words:
            continue
        found.append(words)
        inner = None
        if os.path.basename(words[0]) in SHELLS:
            flags = [i for i, word in enumerate(words[1:], 1) if re.fullmatch(r'-[a-zA-Z]*c[a-zA-Z]*', word)]
            rest = words[flags[0] + 1:] if flags else []
            rest = rest[1:] if rest[:1] == ['--'] else rest
            inner = rest[0] if rest else None
        elif words[0] == 'eval':
            inner = ' '.join(words[1:])
        elif inside := exec_target(words):
            inner = shlex.join(inside)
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
        elif rest[0].startswith('-C'):   # -C/path
            at = at / os.path.expanduser(rest[0][2:])
        rest = rest[2 if rest[0] in GIT_OPTION_ARGS else 1:]
    if rest[:1] != ['push']:
        return []
    options, positional, repo, args = [], [], None, iter(rest[1:])
    for arg in args:
        if arg == '--':
            positional += list(args)
        elif arg == '--repo' or arg.startswith('--repo='):
            repo = arg[len('--repo='):] if '=' in arg else next(args, 'origin')
        elif arg.startswith('-'):
            options.append(arg)
            if arg in PUSH_OPTION_ARGS:
                next(args, None)
        else:
            positional.append(arg)
    # With --repo git still reads a first word as the remote; counting every word as a refspec holds either reading.
    remote, refspecs = (repo, positional) if repo else (positional[0] if positional else 'origin', positional[1:])
    classes = []
    forced = any(option == '--force' or re.fullmatch(r'-[a-zA-Z]*f[a-zA-Z]*', option) for option in options)
    if found['force_push'] and (forced or any(spec.startswith('+') for spec in refspecs)):
        classes.append('force push')
    if not found['push_to_default_branch']:
        return classes
    defaults = set(found['default_branches'])
    if head := git(at, 'symbolic-ref', '--short', f'refs/remotes/{remote}/HEAD'):
        defaults.add(head.removeprefix(f'{remote}/'))
    if {'--all', '--branches', '--mirror'} & set(options):
        targets = set(defaults)
    elif refspecs:
        targets = set()
        for spec in refspecs:
            spec = spec.lstrip('+')
            if spec == ':' or '*' in spec:   # the matching branches or a wildcard: it may reach the default branch
                targets |= defaults
                continue
            target = spec.rpartition(':')[2] or spec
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


def gives(word: str, option: str) -> bool:
    """Whether a command word is an entry's option: the same word; when the entry's option has no value, also with one
    (`--force=yes`), and a long one cut short (`--rec` for `--recursive`, as the AWS CLI reads it; an ambiguous cut
    fails there, so holding it costs nothing). An entry's option with a value (`-chdir=prod`) is only itself, and a
    short one is not looked for inside a cluster (`-rf`)."""
    if word == option or '=' in option:
        return word == option
    name = word.split('=', 1)[0]
    return name == option or (option.startswith('--') and len(name) > 2 and option.startswith(name))


def runs_prefix(words: list[str], entry: str, dry_runs: bool = True) -> bool:
    """True when words run the command of a config entry such as `kubectl apply`: the same program, then the entry's
    other words as its leading subcommand words, with only options and their values in between (`kubectl --context
    prod apply`), so `cargo test publish` passes. A word after a known value option is read both ways, as the option's
    value and as a subcommand word (`npm -s publish`), and so is a subcommand word right after any other option
    (`aws --profile s3 s3 rb`): either match holds. An option word of the entry (`aws s3 rm
    --recursive`) is no subcommand word: the command must give it as well, anywhere (gives). A --dry-run option
    passes too, unless dry_runs is False (the entry names a program of no_dry_run)."""
    program, *rest = entry.split()
    wanted = [program] + [word for word in rest if not word.startswith('-')]
    options = [word for word in rest if word.startswith('-')]
    if os.path.basename(words[0]) != program or not all(any(gives(word, option) for word in words[1:])
                                                        for option in options):
        return False
    # States (position in words, entry words matched); the word in front of a position is the previous one.
    todo, seen = [(1, 0)], set()
    while todo:
        at, done = todo.pop()
        if (at, done) in seen:
            continue
        seen.add((at, done))
        if done == len(wanted) - 1:
            return not (dry_runs and dry_run(words))
        if at >= len(words):
            continue
        word, previous = words[at], words[at - 1]
        if word == wanted[done + 1]:
            todo.append((at + 1, done + 1))
        if word.startswith('-'):
            todo.append((at + 1, done))
            if word in VALUE_OPTIONS and at + 1 < len(words):
                todo.append((at + 2, done))   # the next word as the option's value
        elif previous.startswith('-') and '=' not in previous:
            todo.append((at + 1, done))   # the value of an option
    return False


def dry_run(words: list[str]) -> bool:
    """Whether the last --dry-run option (alone or =client, server, true, 1, yes) before any `--` is a real one."""
    # shortcut: an option counts only after a word that is no option, so `--notes --dry-run` (a value) is held and so is
    # `--verbose --dry-run`; add a per-program table of value options when such false holds show up
    result = False
    for previous, word in zip(words, words[1:], strict=False):
        if word == '--':
            break
        if match := DRY_RUN.fullmatch(word):
            if match.group(1) not in (None, 'client', 'server', 'true', '1', 'yes'):
                result = False   # a later disabling value clears an earlier exemption, whatever comes before it
            elif DRY_RUN.fullmatch(previous) or not previous.startswith('-'):
                result = True
    return result


def sql_classes(pieces: list[str], found: dict[str, Any]) -> list[str]:
    """'destructive SQL' when a piece of SQL drops or truncates, or deletes without a WHERE in the same statement;
    string literals, quoted identifiers and comments do not count, and `--option=` or a short-flag cluster such as `-c`
    or `-NBe` in front of a word is left out (every length of the cluster is tried: `-NBeDROP` holds its SQL too)."""
    for piece in pieces:
        piece = re.sub(r'^--?[\w-]+=', '', piece)
        cluster = re.match(r'-[A-Za-z]+', piece)
        for text in [piece] + ([piece[k:] for k in range(2, cluster.end() + 1)] if cluster else []):
            if sql_hit(SQL_NOISE.sub(' ', text), found):
                return ['destructive SQL']
    return []


def sql_hit(text: str, found: dict[str, Any]) -> bool:
    """Whether the SQL text has a destructive statement."""
    return (any(re.search(pattern, text, re.I) for pattern in found['destructive_sql']) or any(
                (hit := re.search(pattern, statement, re.I)) and not re.search(r'\bWHERE\b', statement[hit.end():], re.I)
                for statement in text.split(';') for pattern in found['sql_without_where']))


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
            if any(runs_prefix(words, entry, not set(entry.split()) & set(found['no_dry_run'])) for entry in found[key]):
                classes.append(name)
    if any(os.path.basename(words[0]) in found['sql_clients'] for words in runs):
        # The SQL: each word, each simple command (`echo DROP TABLE t | psql`) and each here-document body; a statement
        # never spans two of them.
        bodies = [match.group(0).split('\n', 1)[1].rsplit('\n', 1)[0] for match in HEREDOC.finditer(command)]
        classes += sql_classes([word for words in runs for word in words] + [' '.join(words) for words in runs] + bodies,
                               found)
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
    if cannot_ask(event, client):
        text += (' This client cannot ask from a hook here, so the command did not run: show the user the exact command '
                 'and let them run it, or wait until they turn the guard off.')
    return text


def cannot_ask(event: dict[str, Any], client: str) -> bool:
    """Whether a hook's ask would not reach a person: Codex and OpenCode, and Claude Code in auto mode."""
    return client in ('codex', 'opencode') or (client == 'claude' and event.get('permission_mode') == 'auto')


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


def output(text: str | None, client: str, event: dict[str, Any] | None = None) -> dict[str, Any]:
    if not text:
        return {}
    if client == 'antigravity':   # parsed strictly as PreToolHookResult: no other keys
        return {'decision': 'force_ask', 'reason': text}
    decision = 'deny' if cannot_ask(event or {}, client) else 'ask'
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
        result = output(reason(event, client=client), client, event) if isinstance(event, dict) else {}
    except Exception as error:  # a hook must never break the tool call
        print(f'irreversible_guard: {type(error).__name__}: {error}; the command is not held', file=sys.stderr)
        result = {}
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
