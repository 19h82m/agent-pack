#!/usr/bin/env python3
"""The load-time shell path of skills and commands: a lint of the lines that run when a skill loads, and a Claude Code
PreSkillShellCommand hook that lets only read-only commands run there.

A skill or command runs an inline !`cmd` (at the start of a line or after whitespace) and the lines of a ```! block
before Claude reads it, and its allowed-tools can pre-approve them; PreToolUse hooks do not see these commands.

Lint (doctor.py, sync_agents.py --check): lists every load-time shell line and every Bash or PowerShell entry of
allowed-tools in .agents/skills/**, .claude/skills/** and config/commands/**. A finding in the pack's own skills (the
files the lock lists; in the pack checkout, which has no lock, every file) fails unless PACK_ALLOWED names it; one in
any other skill warns.

Hook: Claude Code fires PreSkillShellCommand (matchers Bash, PowerShell) before a loading skill runs such a command;
exit 2 blocks it and the skill loads with `[not run: blocked by hook: <reason>]` in its place. A command passes only
when every simple command in it is on the read-only list below; a redirection to a file, a substitution, a variable,
sudo, an unknown program and a PowerShell command are blocked, and so is input the hook cannot read: when unsure, the
guard holds. AGENT_PACK_SKILL_SHELL_GUARD=0 in Claude Code's environment turns it off. The strict option is
"disableSkillShellExecution": true in Claude Code's settings, which runs no load-time command at all.

Usage:
  python3 scripts/skill_shell_guard.py --hook     # stdin: Claude Code's PreSkillShellCommand input
  python3 scripts/skill_shell_guard.py --lint     # list the load-time shell lines of this checkout
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
from irreversible_guard import SHELL_NOISE, simple_commands  # noqa: E402 (after dont_write_bytecode)

ROOT = Path(__file__).resolve().parents[1]
LOCK = 'config/agent-pack.lock.json'
TREES = ('.agents/skills', '.claude/skills', 'config/commands')
# Findings in the pack's own skills that a review accepted, as the lint prints them without the line number
# ("<path>: <finding>"); the pack ships none.
PACK_ALLOWED: tuple[str, ...] = ()
INLINE = re.compile(r'(?:^|(?<=\s))!`([^`\n]+)`')
FENCE = re.compile(r'^\s*(`{3,}|~{3,})!\s*$')
SHELL_TOOLS = ('Bash', 'PowerShell')
# Programs that only read, with the options that make them write or run another program.
READ_ONLY = {'cd': (), 'cat': (), 'head': (), 'tail': (), 'ls': (), 'pwd': (), 'echo': (), 'printf': (), 'wc': (), 'cut': (),
             'tr': (), 'grep': (), 'egrep': (), 'fgrep': (), 'which': (), 'basename': (), 'dirname': (),
             'realpath': (), 'readlink': (), 'stat': (), 'du': (), 'df': (), 'true': (), 'false': (), 'test': (),
             '[': (), 'id': (), 'whoami': (), 'uname': (), 'nproc': (), 'printenv': (), 'jq': (),
             'date': ('-s', '--set'), 'sort': ('-o', '--output'), 'rg': ('--pre',),
             'fd': ('-x', '-X', '--exec', '--exec-batch'),
             'find': ('-exec', '-execdir', '-ok', '-okdir', '-delete', '-fprint', '-fprint0', '-fprintf', '-fls')}
# git subcommands that only read, each with the words it may take (None: any word but the blocked options).
GIT_READ: dict[str, tuple[str, ...] | None] = {
    'status': None, 'log': None, 'diff': None, 'show': None, 'rev-parse': None, 'describe': None, 'ls-files': None,
    'ls-tree': None, 'cat-file': None, 'rev-list': None, 'merge-base': None, 'blame': None, 'shortlog': None,
    'branch': ('--show-current', '--list', '-a', '-r', '-v', '-vv', '--all', '--remotes'),
    'remote': ('-v', '--verbose'), 'tag': ('-l', '--list'), 'worktree': ('list', '--porcelain')}
GIT_BLOCKED = ('-c', '--config-env', '--exec-path', '--ext-diff', '--output', '--ou')   # --ou: any abbreviation
GH_READ = {'pr': ('view', 'diff', 'list', 'status', 'checks'), 'issue': ('view', 'list', 'status'), 'repo': ('view',),
           'run': ('list', 'view'), 'release': ('list', 'view')}
# Outside quotes: a redirection that only joins or drops a stream (2>&1, >/dev/null, &>/dev/null).
HARMLESS_REDIRECT = re.compile(r'(?:\d|&)?>>?(?:&[\d-]|\s*/dev/null(?![\w/.]))')
# shortcut: a glob that expands to an option-like file name (`find *` next to a file named -delete) and an alias or a
# function of the user's shell are not followed, and PowerShell is always blocked; extend when a skill needs more.


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    text: str
    own: bool

    @property
    def key(self) -> str:
        return f'{self.path}: {self.text}'

    def __str__(self) -> str:
        return f'{self.path}:{self.line}: {self.text}'


def allowed_tools(frontmatter: list[str]) -> list[tuple[int, str]]:
    """(line index, entry) of each Bash or PowerShell entry of allowed-tools, as a string or a YAML list."""
    found = []
    for at, line in enumerate(frontmatter):
        match = re.match(r'allowed-tools\s*:\s*(.*)$', line)
        if not match:
            continue
        values = [(at, match.group(1))]
        for later, item in enumerate(frontmatter[at + 1:], at + 1):
            listed = re.match(r'\s*-\s*(.*)$', item)
            if not listed:
                break
            values.append((later, listed.group(1)))
        for index, value in values:
            for entry in re.findall(r'[A-Za-z_][\w:.-]*(?:\([^)]*\))?', value.strip('[]')):
                if re.match(r'(?:Bash|PowerShell)(?:\(|$)', entry):
                    found.append((index, entry))
    return found


def scan(text: str) -> list[tuple[int, str]]:
    """(line number, finding) of each load-time shell line and shell pre-approval in a skill or command file."""
    lines = text.splitlines()
    found: list[tuple[int, str]] = []
    start = 0
    if lines[:1] == ['---']:
        end = next((at for at, line in enumerate(lines[1:], 1) if line == '---'), 0)
        found += [(at + 2, f'allowed-tools pre-approves {entry}') for at, entry in allowed_tools(lines[1:end])]
        start = end + 1 if end else 0
    at = start
    while at < len(lines):
        fence = FENCE.match(lines[at])
        if fence:
            close = next((later for later in range(at + 1, len(lines))
                          if lines[later].strip().startswith(fence.group(1)[0] * len(fence.group(1)))
                          and not lines[later].strip().strip(fence.group(1)[0])), len(lines))
            body = '; '.join(line.strip() for line in lines[at + 1:close] if line.strip())
            found.append((at + 1, f'load-time shell block ```! {body}'))
            at = close + 1
            continue
        found += [(at + 1, f'load-time shell !`{match.group(1)}`') for match in INLINE.finditer(lines[at])]
        at += 1
    return found


def pack_files(root: Path) -> set[str] | None:
    """The pack's files the project's lock lists, or None without a lock (the pack checkout: every file is the pack's)."""
    path = root / LOCK
    if not path.is_file():
        return None
    try:
        files = json.loads(path.read_text(encoding='utf-8')).get('files', {})
    except (OSError, ValueError, AttributeError):
        return set()   # a broken lock: nothing counts as the pack's, so every finding warns; doctor reports the lock
    return set(files) if isinstance(files, dict) else set()


def findings(root: Path = ROOT) -> list[Finding]:
    """Every load-time shell line and shell pre-approval in the skill and command trees of root. A skill sync generates
    from config/commands is read there, not twice; .claude/skills is read once when it links to .agents/skills."""
    root = Path(root)
    own = pack_files(root)
    commands = {path.stem for path in (root / 'config/commands').glob('*.md')}
    seen: set[Path] = set()
    found = []
    for tree in TREES:
        folder = root / tree
        for path in sorted(folder.rglob('*.md')) if folder.is_dir() else []:
            resolved = path.resolve()
            rel = path.relative_to(root).as_posix()
            parts = path.relative_to(folder).parts
            if resolved in seen or not path.is_file() or (tree != 'config/commands' and parts[0] in commands):
                continue
            seen.add(resolved)
            try:
                text = path.read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            for line, finding in scan(text):
                found.append(Finding(rel, line, finding, own is None or rel in own))
    return found


def failures(root: Path = ROOT) -> list[Finding]:
    """The findings in the pack's own skills that PACK_ALLOWED does not name."""
    return [finding for finding in findings(root) if finding.own and finding.key not in PACK_ALLOWED]


def blocked_option(words: list[str], options: tuple[str, ...]) -> bool:
    """Whether a word is one of options, alone, as --option=value or (a short option) in a cluster such as -ro."""
    for word in words:
        for option in options:
            if word == option or word.startswith(option + '=') or (option.startswith('--') and word.startswith(option)):
                return True
            if len(option) == 2 and re.fullmatch(rf'-[A-Za-z]*{option[1]}\S*', word) and not word.startswith('--'):
                return True
    return False


def read_only_words(words: list[str]) -> bool:
    """Whether one simple command (wrappers left out) only reads."""
    name, rest = words[0], words[1:]
    if name in READ_ONLY:
        return not blocked_option(rest, READ_ONLY[name])
    if name == 'git':
        while rest and rest[0].startswith('-'):
            if blocked_option(rest[:1], GIT_BLOCKED):
                return False
            rest = rest[2:] if rest[0] in ('-C', '--git-dir', '--work-tree') else rest[1:]
        if not rest or rest[0] not in GIT_READ or blocked_option(rest, GIT_BLOCKED):
            return False
        words_allowed = GIT_READ[rest[0]]
        return words_allowed is None or all(word in words_allowed for word in rest[1:])
    if name == 'gh':
        return (len(rest) >= 2 and rest[1] in GH_READ.get(rest[0], ())
                and not blocked_option(rest[2:], ('--web', '-w')))
    # `node --version`: a program on PATH (no folder) asked only for its version
    return '/' not in name and rest in (['--version'], ['-V'])


def why_blocked(command: str, tool: str = 'Bash') -> str | None:
    """Why a load-time command does not run, or None when it only reads."""
    if tool != 'Bash':
        return f'{tool} commands are not checked for read-only use'
    if not command.strip():
        return 'empty command'
    try:
        shlex.split(command)
    except ValueError:
        return 'the command cannot be parsed'
    bare = SHELL_NOISE.sub(lambda match: '' if match.group(1) else match.group(0), command)   # quoted strings out
    if re.search(r'[`$]|<\(|>\(|/dev/(?:tcp|udp)/', command):
        return 'a substitution, a variable or a network path'
    if '>' in HARMLESS_REDIRECT.sub('', bare):
        return 'a redirection that may write a file'
    if re.search(r'(?:^|[\s;&|(])(?:sudo|doas|su)(?:\s|$)', bare) or re.search(r'(?:^|[\s;&|(])[A-Za-z_]\w*=', bare):
        return 'sudo or a variable assignment in front of a program'
    for words in simple_commands(command):
        if not read_only_words(words):
            return f'`{shlex.join(words)}` is not on the read-only list'
    return None


def hook(event: Any) -> str | None:
    """The reason to block a PreSkillShellCommand event, or None to let it run."""
    if os.environ.get('AGENT_PACK_SKILL_SHELL_GUARD') == '0':
        return None
    if not isinstance(event, dict):
        return 'the hook input is not a JSON object'
    given = event.get('tool_input')
    command = given.get('command') if isinstance(given, dict) else None
    if not isinstance(command, str):
        return 'the hook input has no command'
    why = why_blocked(command, str(event.get('tool_name') or ''))
    if why is None:
        return None
    skill = event.get('command_name')
    return (f'agent-pack skill shell guard: the load-time command of {skill or "this skill"} only runs when it reads '
            f'({why}); run it yourself, or set AGENT_PACK_SKILL_SHELL_GUARD=0 to turn the guard off')


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ['--lint']:
        for finding in findings(ROOT):
            print(f"{'FAIL' if finding.own and finding.key not in PACK_ALLOWED else 'WARN'} {finding}")
        return int(bool(failures(ROOT)))
    if args != ['--hook']:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        raw = sys.stdin.read()
        why = hook(json.loads(raw)) if raw.strip() else 'the hook input is empty'
    except Exception as error:  # the guard holds: a load-time command it cannot check does not run
        why = f'agent-pack skill shell guard: {type(error).__name__}: {error}; the command is blocked'
    if why:
        print(why, file=sys.stderr)
        return 2
    print('{}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
