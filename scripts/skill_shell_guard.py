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
exit 2 blocks it and the skill loads with `[not run: blocked by hook: <reason>]` in its place. Hard shell forms are
refused, not parsed: a backslash, a # after a line's first non-blank character and a < or > other than the exact
redirections 2>&1, >&2, 1>&2, >/dev/null, 2>/dev/null and &>/dev/null block. One shlex tokenizer then splits the command
into simple commands, and it passes only when every one is on the read-only list below: a wrapper (env, time, sudo,
xargs, ...), a VAR=value word, a substitution, a variable, an unknown program and a PowerShell command are blocked,
and so is input the hook cannot read or parse: when unsure, the guard holds. A read-only line that runs git is still
blocked while the git config that git reads (the repository's, the user's or the system's, in the event's cwd and
every folder a cd of the line names) sets a key that runs a program (GIT_PROGRAM_KEYS: core.pager, core.fsmonitor,
diff.external, textconv, filters, gpg programs, ...), while the repository has a post-index-change hook or
submodules, or while GIT_EXTERNAL_DIFF or GIT_PAGER is set; a cd it cannot follow holds git. AGENT_PACK_SKILL_SHELL_GUARD=0
in Claude Code's environment turns it off.

Observed live (Claude Code 2.1.352, 2026-12-22): the event carries cwd, tool_name "Bash", tool_input.command,
tool_use_id "<id>:preamble-<n>", command_name (the skill), command_source and invoked_by. Claude Code checks the command
with its own permissions first and fires this hook only for a command it would run: one it would not (`rm x`, `ls
$HOME`, `git diff --ext-diff`, also with a matching allowed-tools entry) loads as `[run this first, exactly as written,
and use its output: `<cmd>`]` or `[output of command <n>, `<cmd>`]` and never reaches the hook; the model then runs it
with the Bash tool, under the PreToolUse hooks. A blocked command (`echo hi # note`) loads as `[not run: blocked by
hook: <reason>]`. The strict option is "disableSkillShellExecution": true in Claude Code's settings,
which runs no load-time command at all.

Usage:
  python3 scripts/skill_shell_guard.py --hook     # stdin: Claude Code's PreSkillShellCommand input
  python3 scripts/skill_shell_guard.py --lint     # list the load-time shell lines of this checkout
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
LOCK = 'config/agent-pack.lock.json'
TREES = ('.agents/skills', '.claude/skills', 'config/commands')
# Findings in the pack's own skills that a review accepted, as the lint prints them without the line number
# ("<path>: <finding>"); the pack ships none.
PACK_ALLOWED: tuple[str, ...] = ()
INLINE = re.compile(r'(?:^|(?<=\s))!`([^`\n]+)`')
FENCE = re.compile(r'^\s*(`{3,}|~{3,})!\s*$')
UNREADABLE = 'allowed-tools could not be read safely; check it by hand'
# A quote or a backslash: what the allowed-tools lint does not lex in a flow list over several lines.
HARD_YAML = re.compile(r'["\'\\]')
TOP_KEY = r'''["']?[A-Za-z_][\w.-]*["']?\s*:'''
# The first line sync_agents.py writes after the frontmatter of a skill it generates from config/commands.
COMMAND_SKILL_LEAD = "Use the user's task input as command arguments; interpret $ARGUMENTS as that input.\n\n"
# Programs that only read, with the options that make them write or run another program. A long option also matches
# every abbreviation of it (GNU getopt and git accept unambiguous prefixes: --out for --output).
READ_ONLY = {'cd': (), 'cat': (), 'head': (), 'tail': (), 'ls': (), 'pwd': (), 'echo': (), 'printf': ('-v',), 'wc': (),
             'cut': (), 'tr': (), 'grep': (), 'egrep': (), 'fgrep': (), 'which': (), 'basename': (), 'dirname': (),
             'realpath': (), 'readlink': (), 'stat': (), 'du': (), 'df': (), 'true': (), 'false': (), 'test': (),
             '[': (), 'id': (), 'whoami': (), 'uname': (), 'nproc': (), 'printenv': (), 'jq': (),
             'date': ('-s', '--set'), 'sort': ('-o', '--output', '--compress-program'), 'rg': ('--pre',),
             'fd': ('-x', '-X', '--exec', '--exec-batch'),
             'find': ('-exec', '-execdir', '-ok', '-okdir', '-delete', '-fprint', '-fprint0', '-fprintf', '-fls')}
# git subcommands that only read, each with the words it may take (None: any word but the blocked options).
GIT_READ: dict[str, tuple[str, ...] | None] = {
    'status': None, 'log': None, 'diff': None, 'show': None, 'rev-parse': None, 'describe': None, 'ls-files': None,
    'ls-tree': None, 'cat-file': None, 'rev-list': None, 'merge-base': None, 'blame': None, 'shortlog': None,
    'branch': ('--show-current', '--list', '-a', '-r', '-v', '-vv', '--all', '--remotes'),
    'remote': ('-v', '--verbose'), 'tag': ('-l', '--list'), 'worktree': ('list', '--porcelain')}
# git options that run a program (a pager, a filter, a text converter, an external diff) or write a file.
GIT_GLOBAL_BLOCKED = ('-p', '--paginate', '-c', '--config-env', '--exec-path')
GIT_BLOCKED = ('--textconv', '--filters', '--ext-diff', '--output')
# git config keys (as `git config --get-regexp` prints them) that make a read-only git command run a program; a
# command that may run git is blocked while one of them is set (any value: core.fsmonitor=true starts git's own daemon,
# and that is held too), and so is git while GIT_EXTERNAL_DIFF or GIT_PAGER is set.
GIT_PROGRAM_KEYS = (r'^(core\.(pager|fsmonitor|alternaterefscommand)|pager\..*|diff\.external|diff\..*\.(textconv|command)'
                    r'|filter\..*\.(clean|smudge|process)|gpg\.(.*\.)?program|log\.showsignature)$')
GIT_PROGRAM_ENV = ('GIT_EXTERNAL_DIFF', 'GIT_PAGER')
# git's global options that take the next word, kept for the config lookup of the same repository.
GIT_PATH_OPTIONS = ('-C', '--git-dir', '--work-tree', '--namespace')
GH_READ = {'pr': ('view', 'diff', 'list', 'status', 'checks'), 'issue': ('view', 'list', 'status'), 'repo': ('view',),
           'run': ('list', 'view'), 'release': ('list', 'view')}
# Words in front of a program that run it in another way; blocked even as `env --version`.
WRAPPERS = ('env', 'time', 'nice', 'nohup', 'sudo', 'doas', 'su', 'xargs', 'timeout', 'stdbuf', 'command', 'builtin',
            'exec', 'eval', 'source', '.')
SEPARATORS = (';', '&&', '||', '|', '|&', '&')
# The redirections that only join or drop a stream, exactly as written: after a space or tab, before a space or tab, ;, |, &&
# or the line end. The guard removes them from a line and blocks any < or > left (also one inside quotes).
HARMLESS_REDIRECT = re.compile(r'(?<=[ \t])(?:2>&1|>&2|1>&2|>/dev/null|2>/dev/null|&>/dev/null)(?=[ \t]|;|\||&&|$)')
# shortcut: a backslash, a # after a line's start and a < or > outside these forms block even inside quotes, and an
# operator inside quotes counts as one, which only blocks more; a glob that expands to an option-like file name
# (`find *` next to a file named -delete) and an alias or a function of the user's shell are not followed, and
# PowerShell is always blocked; extend when a skill needs more.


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


def bracket_depth(text: str, depth: int = 0) -> int:
    """depth after text (a line without quotes or backslashes), counting [ and ] outside # comments."""
    for at, char in enumerate(text):
        if char == '#' and (at == 0 or text[at - 1].isspace()):
            break
        if char in '[]':
            depth += 1 if char == '[' else -1
    return depth


def allowed_tools(frontmatter: list[str]) -> list[tuple[int, str]]:
    """(line index, finding) of each Bash or PowerShell entry of allowed-tools (the key quoted or not): a string, a
    folded or literal scalar (> or |), a flow list over one or more lines, or a block list with blank and comment lines.
    A flow list over several lines with a quote or a backslash is not parsed: it is one UNREADABLE finding."""
    found = []
    for at, line in enumerate(frontmatter):
        match = re.match(r"""(["']?)allowed-tools\1\s*:\s*(.*)$""", line)
        if not match:
            continue
        values = [(at, match.group(2))]
        first = re.sub(r'(?:^|\s)#.*', '', match.group(2)).strip()
        depth = 0
        if first.startswith('[') and HARD_YAML.search(match.group(2)):
            # shortcut: quotes are not lexed; a quoted flow list counts as one line only when it ends in ] and the next
            # line that is not blank or a comment is absent or a new top-level key, else it is reported unread. Parse
            # YAML quoting when a skill needs more.
            follows = next((item for item in frontmatter[at + 1:]
                            if item.strip() and not item.lstrip().startswith('#')), None)
            if not first.endswith(']') or (follows is not None and not re.match(TOP_KEY, follows)):
                found.append((at, UNREADABLE))
                continue
        elif first.startswith('['):
            depth = bracket_depth(match.group(2))
        for later, item in enumerate(frontmatter[at + 1:], at + 1):
            if first.startswith('['):   # a flow list: up to its closing ]
                if depth <= 0:
                    break
                if HARD_YAML.search(item):
                    found.append((at, UNREADABLE))
                    values = []
                    break
                depth = bracket_depth(item, depth)
            elif first and first[0] not in '>|':
                break   # a plain string ends on its line
            elif item.strip() and not item.lstrip().startswith('#') and not re.match(r'\s+\S|-(?:\s|$)', item):
                break   # the next key: a block list or scalar ends at the first unindented line that is not an item
            values.append((later, item))
        for index, value in values:
            value = re.sub(r'(?:^|\s)#.*', '', value)
            for entry in re.findall(r'[A-Za-z_][\w:.-]*(?:\([^)]*\))?', value):
                if re.match(r'(?:Bash|PowerShell)(?:\(|$)', entry):
                    found.append((index, f'allowed-tools pre-approves {entry}'))
    return found


def scan(text: str) -> list[tuple[int, str]]:
    """(line number, finding) of each load-time shell line and shell pre-approval in a skill or command file."""
    lines = text.splitlines()
    found: list[tuple[int, str]] = []
    start = 0
    if lines[:1] == ['---']:
        end = next((at for at, line in enumerate(lines[1:], 1) if line == '---'), 0)
        found += [(at + 2, finding) for at, finding in allowed_tools(lines[1:end])]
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


def command_body(text: str) -> str:
    """A config/commands file without its frontmatter, as sync_agents.py puts it into the skill it generates."""
    match = re.match(r'^---\n(.*?)\n---\n(.*)$', text, re.S) if text.startswith('---\n') else None
    return (match.group(2) if match else text).strip()


def generated_skill(text: str, command: Path) -> bool:
    """Whether text is the SKILL.md sync_agents.py generates from command: a frontmatter of name, description and
    disable-model-invocation only, then COMMAND_SKILL_LEAD and the command's body."""
    match = re.match(r'^---\n(.*?)\n---\n\n(.*)$', text, re.S)
    try:
        body = command_body(command.read_text(encoding='utf-8', errors='replace'))
    except OSError:
        return False
    return (match is not None and match.group(2) == COMMAND_SKILL_LEAD + body + '\n'
            and all(line.split(':', 1)[0] in ('name', 'description', 'disable-model-invocation')
                    for line in match.group(1).splitlines()))


def findings(root: Path = ROOT) -> list[Finding]:
    """Every load-time shell line and shell pre-approval in the skill and command trees of root. A SKILL.md that sync
    generated from config/commands is read there, not twice; .claude/skills is read once when it links to
    .agents/skills."""
    root = Path(root)
    own = pack_files(root)
    commands = {path.stem: path for path in (root / 'config/commands').glob('*.md')}
    seen: set[Path] = set()
    found = []
    for tree in TREES:
        folder = root / tree
        for path in sorted(folder.rglob('*.md')) if folder.is_dir() else []:
            resolved = path.resolve()
            rel = path.relative_to(root).as_posix()
            parts = path.relative_to(folder).parts
            if resolved in seen or not path.is_file():
                continue
            seen.add(resolved)
            try:
                text = path.read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            if (tree != 'config/commands' and len(parts) == 2 and parts[1] == 'SKILL.md' and parts[0] in commands
                    and generated_skill(text, commands[parts[0]])):
                continue
            for line, finding in scan(text):
                found.append(Finding(rel, line, finding, own is None or rel in own))
    return found


def failures(root: Path = ROOT) -> list[Finding]:
    """The findings in the pack's own skills that PACK_ALLOWED does not name."""
    return [finding for finding in findings(root) if finding.own and finding.key not in PACK_ALLOWED]


def blocked_option(words: list[str], options: tuple[str, ...]) -> bool:
    """Whether a word is one of options: alone, as --option=value, as an abbreviation of a long option (--out, --out=x
    for --output) or (a short option) in a cluster such as -ro."""
    for word in words:
        key = word.split('=', 1)[0]
        for option in options:
            if key == option or (option.startswith('--') and len(key) > 2 and key.startswith('--')
                                 and option.startswith(key)):
                return True
            if len(option) == 2 and re.fullmatch(rf'-[A-Za-z]*{option[1]}\S*', word) and not word.startswith('--'):
                return True
    return False


def read_only_words(words: list[str]) -> bool:
    """Whether one simple command only reads."""
    name, rest = words[0], words[1:]
    if name in READ_ONLY:
        return not blocked_option(rest, READ_ONLY[name])
    if name == 'git':
        while rest and rest[0].startswith('-'):
            if blocked_option(rest[:1], GIT_GLOBAL_BLOCKED):
                return False
            rest = rest[2:] if rest[0] in GIT_PATH_OPTIONS else rest[1:]
        if not rest or rest[0] not in GIT_READ or blocked_option(rest, GIT_BLOCKED):
            return False
        words_allowed = GIT_READ[rest[0]]
        return words_allowed is None or all(word in words_allowed for word in rest[1:])
    if name == 'gh':
        return (len(rest) >= 2 and rest[1] in GH_READ.get(rest[0], ())
                and not blocked_option(rest[2:], ('--web', '-w')))
    # `node --version`: a program on PATH (no folder) asked only for its version
    return (re.fullmatch(r'[A-Za-z0-9._-]+', name) is not None and not name.startswith('-') and name not in WRAPPERS
            and rest in (['--version'], ['-V']))


def simple_commands(command: str) -> list[list[str]]:
    """The simple commands of a command line, split by one shlex tokenizer per line (newlines separate commands; blank
    lines and lines whose first non-blank character is # are skipped): ValueError with the reason for a backslash, any
    other #, a < or > outside the harmless redirections and anything but words and separators."""
    if '\r' in command or re.search(r'\\\n', command):
        raise ValueError('a carriage return or an escaped newline')
    if '\\' in command:
        raise ValueError('a backslash')
    for char in command:
        if char not in ' \t\n' and (unicodedata.category(char) in ('Cc', 'Cf') or char.isspace()):
            raise ValueError(f'a control character or a blank other than space, tab and newline (U+{ord(char):04X})')
    commands: list[list[str]] = []
    for line in command.split('\n'):
        if line.lstrip(' \t').startswith('#'):
            continue   # a comment line
        if '#' in line:
            raise ValueError('a # after the start of a line')
        line = HARMLESS_REDIRECT.sub(' ', line)
        if re.search('[<>]', line):
            raise ValueError('a redirection other than 2>&1, >&2, 1>&2, >/dev/null, 2>/dev/null and &>/dev/null')
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ''
        try:
            tokens = list(lexer)
        except ValueError:   # an open quote (also one that spans lines)
            raise ValueError('the command cannot be parsed') from None
        words: list[str] = []
        last = ''
        for token in tokens:
            if token and all(char in lexer.punctuation_chars for char in token):
                if token in SEPARATORS:
                    if not words:
                        raise ValueError('an empty command')
                    commands.append(words)
                    words, last = [], token
                else:
                    raise ValueError(f'the operator `{token}` (only ;, &&, ||, | and & pass)')
            else:
                words.append(token)
        if words:
            commands.append(words)
        elif last not in ('', ';'):
            raise ValueError('an empty command')
    if not commands:
        raise ValueError('empty command')
    return commands


def why_blocked(command: str, tool: str = 'Bash') -> str | None:
    """Why a load-time command does not run, or None when it only reads."""
    if tool != 'Bash':
        return f'{tool} commands are not checked for read-only use'
    if re.search(r'[`$]|/dev/(?:tcp|udp)/', command):
        return 'a substitution, a variable or a network path'
    try:
        commands = simple_commands(command)
    except ValueError as error:
        return str(error)
    for words in commands:
        if words[0] in WRAPPERS:
            return f'`{words[0]}` runs another program'
        if re.match(r'[A-Za-z_]\w*\+?=', words[0]):
            return 'a variable assignment in front of a program'
        if any(re.search(r'\{[^{}]*(?:,|\.\.)[^{}]*\}', word) for word in words):
            return 'a brace expansion'
        if not read_only_words(words):
            return f'`{shlex.join(words)}` is not on the read-only list'
    return None


def git_lookup(prefix: list[str], folder: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """git with the command's global options and args, run in folder; OSError or SubprocessError when it cannot run."""
    return subprocess.run(['git', *prefix, *args], cwd=folder, capture_output=True, text=True, timeout=5)


def git_risk_in(prefix: list[str], folder: Path) -> str | None:
    """Why git with these global options may run a program in folder, or None: the git config it reads sets a key of
    GIT_PROGRAM_KEYS, a post-index-change hook exists (git status and git diff may write the index), or the repository
    has submodules (their own config is not read here). A lookup that fails holds git."""
    try:
        found = git_lookup(prefix, folder, 'config', '--null', '--get-regexp', GIT_PROGRAM_KEYS)
        paths = git_lookup(prefix, folder, 'rev-parse', '--git-path', 'hooks/post-index-change', '--git-path', 'modules')
    except (OSError, subprocess.SubprocessError) as error:
        return f'the git config could not be read ({type(error).__name__})'
    if found.returncode == 0:
        keys = sorted({item.split('\n', 1)[0] for item in found.stdout.split('\0') if item})
        return f'the git config sets {", ".join(keys)}, which runs a program'
    if found.returncode != 1 or found.stdout:
        return 'the git config could not be read'
    if paths.returncode != 0:
        return None   # not a repository: git reads no repository config or hooks there
    hook_path, modules = (folder / line for line in paths.stdout.splitlines()[:2])
    if hook_path.exists():
        return 'the repository has a post-index-change hook, which git status and git diff may run'
    if modules.exists():
        return "the repository has submodules, whose own git config the guard does not read"
    return None


def git_config_risk(command: str, cwd: str) -> str | None:
    """Why the git commands of a read-only command line may still run a program, or None: GIT_EXTERNAL_DIFF or
    GIT_PAGER is set, or git_risk_in() finds a risk for a folder a git command may run in (cwd and every folder a cd of
    the line names, joined to each folder found so far, since a cd in a pipeline, after || or & does not carry over),
    with that command's -C, --git-dir and --work-tree. A cd the guard cannot follow (no folder, -, .., a symlink, or
    CDPATH set) holds git."""
    folders = [Path(cwd)]
    unfollowed = False
    for words in simple_commands(command):
        if words[0] == 'cd':
            name = os.path.expanduser(words[1]) if len(words) == 2 else ''
            if not name or name == '-' or '..' in Path(name).parts or os.environ.get('CDPATH'):
                unfollowed = True
                continue
            targets = [base / name for base in folders if (base / name).is_dir()]   # a failed cd stays put
            if any(target.resolve() != Path(os.path.normpath(target)) for target in targets):
                unfollowed = True   # a symlink: the shell's logical cd and the file system disagree on ..
            folders += [target for target in targets if target not in folders]
            continue
        if words[0] != 'git':
            continue
        if unfollowed:
            return 'git after a cd the guard cannot follow'
        named = [name for name in GIT_PROGRAM_ENV if os.environ.get(name)]
        if named:
            return f'{named[0]} is set, so git runs that program'
        prefix = []
        rest = words[1:]
        while rest and rest[0].startswith('-'):   # global options read_only_words() already let through
            take = 2 if rest[0] in GIT_PATH_OPTIONS else 1
            prefix += rest[:take]
            rest = rest[take:]
        for folder in folders:
            why = git_risk_in(prefix, folder)
            if why:
                return why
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
        why = git_config_risk(command, str(event.get('cwd') or os.getcwd()))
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
