#!/usr/bin/env python3
"""Review benchmark: which code review finds the most real defects, at what time and price. Started by hand only
(docs/review-benchmark.md); no command, hook or check level calls it, and only `run` calls a model. cross_check.py takes
make_copy and claude_argv from here for its `code-review` agent, so that it runs what the benchmark measures.

  review_bench.py init                                  the benchmark's files into its folder, when missing
  review_bench.py run KIND BASE COMMIT EFFORT OUT       one review of BASE..COMMIT in a copy without later history
                      [--current LABEL]                 with the reviewer's definition as it is here now, not the commit's
                      [--model MODEL]                   the model of code-review (else the client's own default)
                      [--over-cap]                      also when the client's usage window is over usage_cap_percent
  review_bench.py blind OUT JUDGE [--seed N]            letters for the reviews, the known defects, the judges' rules
  review_bench.py merge ANSWERS KEY RUN [--write]       the judges' lines into verdicts.txt; RUN (a date) marks who
  review_bench.py show [COMMIT ...]                     a line per review, over all or the named changes
                      [--pairs]                         one review and every pair of two, as means with intervals
  review_bench.py reproduced COMMIT N REFERENCE         mark the N-th defect of a change as reproduced by a test

KIND is code-review (Claude Code's /code-review), subagent:NAME (that subagent in Claude Code) or codex:NAME (its
instructions in Codex, read-only). Settings: config/review-benchmark.json. Standard library only."""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import random
import re
import shutil
import string
import subprocess
import sys
import tempfile
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import agent_runners as ar
import check_clients
import usage_windows
from sync_backups import atomic_bytes

ROOT = Path(__file__).resolve().parents[1]
CONFIG = 'config/review-benchmark.json'
TEMPLATE = 'templates/review-benchmark.json'
TEMPLATE_DIR = 'templates/review-benchmark'
TEMPLATE_FILES = ('README.md', 'judge-rules.txt', 'results.csv')
DEFAULTS: dict[str, Any] = {'dir': 'reports/review-benchmark', 'changes': [], 'project': '', 'decisions': [],
                            'integration_branch': None, 'hide_names': [], 'timeout_seconds': 2400, 'codex_model': None,
                            'usage_cap_percent': 80}
# Client, vendor and model names a review may sign itself with.
NAMES = (r'codex', r'antigravity', r'opencode', r'openai', r'anthropic', r'chatgpt', r'gemini(?:[\w.-]*\w)?', r'gpt-[\w.-]*\w',
         r'gpt', r'big-pickle', r'claude(?: code)?', r'opus', r'sonnet', r'haiku', r'fable')
# A name with the version after it ("Opus 5.6"), but not inside a path (.claude/agents, CLAUDE.md, docs/codex/x.md):
# the judge opens the paths a finding names. So a name next to a "/" stays readable.
NAME = r'(?<![\w./])(?:{})(?:[ -]?\d+(?:[.-]\d+)*)?(?![\w/]|\.[a-z])'
# What a Claude Code review may use. No git grep or rg: the Grep tool covers them, and git grep -O can start a program.
TOOLS = ('Read', 'Grep', 'Glob', *(f'Bash(git {name}:*)' for name in
                                   ('diff', 'log', 'show', 'status', 'blame', 'merge-base', 'rev-parse')))
LINE = re.compile(
    r'\s*([0-9a-f]{9,40}) \| (?:K(\d+)\b(.*?)|NEW (.*?)) \| (REAL|WRONG|UNSURE) \| (HIGH|MEDIUM|LOW|-)'
    r' \| ([A-Z](?:, ?[A-Z])*) \| (.*)'
)
# A line LINE does not read but a judge meant as an answer: a list bullet, a table row, backticks, a short hash, no
# spaces around "|". It stops the write; prose without these passes.
ANSWER = re.compile(r'^\W*[0-9a-f]{7,40}\W*\||\|\s*\W*(?:K\d+|NEW|REAL|WRONG|UNSURE)\b')
SHORT = 9
RECORD_VERSION = 1
# Set and let through to the client, one of these makes it bill an API account instead of the subscription.
API_KEYS = {'claude': ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN'), 'codex': ('CODEX_API_KEY',)}
RESAMPLES = 2000


def load_config(root: Path = ROOT) -> dict[str, Any]:
    """config/review-benchmark.json over the template and the defaults; raises ValueError when it is invalid."""
    found = dict(DEFAULTS)
    for source in (root / TEMPLATE, root / CONFIG):
        if not source.is_file():
            continue
        try:
            data = json.loads(source.read_text(encoding='utf-8'))
        except (OSError, ValueError) as error:
            raise ValueError(f'{CONFIG}: {error}') from None
        if not isinstance(data, dict):
            raise ValueError(f'{CONFIG}: must be a JSON object')
        found.update(data)

    def texts(value: object) -> bool:
        return isinstance(value, list) and all(isinstance(item, str) and item for item in value)

    if unknown := sorted(set(found) - set(DEFAULTS)):
        raise ValueError(f"{CONFIG}: unknown key {', '.join(unknown)}")
    if not isinstance(found['dir'], str) or not found['dir']:
        raise ValueError(f'{CONFIG}: dir must be a folder name')
    if not isinstance(found['project'], str):
        raise ValueError(f'{CONFIG}: project must be a string')
    for key in ('decisions', 'hide_names'):
        if not texts(found[key]):
            raise ValueError(f'{CONFIG}: {key} must be a list of strings')
    for key in ('integration_branch', 'codex_model'):
        if found[key] is not None and not (isinstance(found[key], str) and found[key]):
            raise ValueError(f'{CONFIG}: {key} must be a name or null')
    timeout = found['timeout_seconds']
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        raise ValueError(f'{CONFIG}: timeout_seconds must be a positive integer')
    cap = found['usage_cap_percent']
    if cap is not None and (not isinstance(cap, (int, float)) or isinstance(cap, bool) or not 0 < cap <= 100):
        raise ValueError(f'{CONFIG}: usage_cap_percent must be a number above 0, up to 100, or null')
    changes = found['changes']
    if not isinstance(changes, list) or not all(
            isinstance(change, dict) and set(change) == {'base', 'commit'} and texts(list(change.values()))
            for change in changes):
        raise ValueError(f'{CONFIG}: changes must be a list of objects with base and commit')
    return found


def bench_dir(root: Path, config: dict[str, Any]) -> Path:
    return root / str(config['dir'])


def git(cwd: Path, *args: str) -> str:
    """stdout of git in cwd; raises ValueError when it fails. GIT_DIR and the like of the caller do not apply."""
    env = {name: value for name, value in os.environ.items() if not name.startswith('GIT_')}
    done = subprocess.run(['git', '-C', str(cwd), *args], env=env, capture_output=True, text=True, errors='replace')
    if done.returncode:
        raise ValueError(f'git {args[0]}: {done.stderr.strip()}')
    return done.stdout


def commit_of(repo: Path, name: str) -> str:
    return git(repo, 'rev-parse', '--verify', '--end-of-options', f'{name}^{{commit}}').strip()


def make_copy(repo: Path, base: str, commit: str, work: Path, integration_branch: str | None = None) -> Path:
    """A new repository in work that borrows repo's objects, detached at commit: no remotes, branches or tags, so
    nothing names the later history. With integration_branch, origin/<it> is base."""
    objects = Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip()) / 'objects'
    copy = work / 'copy'
    git(work, 'init', '--quiet', str(copy))
    (copy / '.git/objects/info').mkdir(parents=True, exist_ok=True)
    (copy / '.git/objects/info/alternates').write_text(f'{objects}\n')
    git(copy, 'checkout', '--quiet', '--detach', commit)
    if integration_branch:
        git(copy, 'update-ref', f'refs/remotes/origin/{integration_branch}', base)
    return copy


def brief_text(copy: Path, base: str, commit: str, project: str) -> str:
    """The review request of the subagent and codex kinds."""
    log = git(copy, 'log', '--no-merges', '--format=- %s%n%b', f'{base}..{commit}').splitlines()[:120]
    stat = git(copy, 'diff', '--stat', f'{base}..{commit}').splitlines()[-60:]
    of = f' of this repository ({project})' if project else ' of this repository'
    return '\n'.join([
        f'Review the range {base}..{commit}{of}. What the change is meant to do, from its commit messages:', *log,
        'Changed files:', *stat,
        'Report bugs, regressions, broken edge cases and tests that prove nothing, with file:line and a concrete '
        'failing case, ranked blocking / fix before deploy / low.', ''])


def parse_kind(kind: str) -> tuple[str, str]:
    """KIND as (client kind, subagent name); raises ValueError for another one."""
    if kind == 'code-review':
        return kind, ''
    found = re.fullmatch(r'(subagent|codex):(\w[\w.-]*)', kind)
    if not found:
        raise ValueError(f'unknown kind {kind}: code-review, subagent:NAME or codex:NAME')
    return found[1], found[2]


def claude_argv(kind: str, name: str, effort: str, base: str, model: str | None = None) -> list[str]:
    if kind == 'code-review':
        prompt = f'/code-review {effort} --include-nits --include-pre-existing --max-findings all {base}..HEAD'
        start = ['claude', '-p', prompt]
        tools = [*TOOLS, 'Agent']
    else:
        start = ['claude', '-p', '--agent', name, '--effort', effort]
        tools = list(TOOLS)
    return [*start, *(['--model', model] if model else []), '--output-format', 'json', '--permission-mode', 'dontAsk', '--allowedTools', *tools]


def codex_argv(copy: Path, output: Path, model: str | None, effort: str, instructions: str) -> list[str]:
    argv = ar.codex_exec(copy, output, model=model, effort=effort)
    extra = ['--no-subagents', '--web-search', 'disabled',
             '-c', f'developer_instructions={json.dumps(instructions, ensure_ascii=False)}']
    return [*argv[:-1], *extra, argv[-1]]  # the last one is '-', the prompt on stdin


def read_json(root: Path, *names: str) -> dict[str, Any]:
    """The first of the files under root that exists, {} without one."""
    for name in names:
        if (root / name).is_file():
            try:
                return ar.dict_of(json.loads((root / name).read_text(encoding='utf-8')))
            except (OSError, ValueError) as error:
                raise ValueError(f'{name}: {error}') from None
    return {}


def outside_repository(repo: Path, out: Path) -> bool:
    """Whether out is in no worktree of repo, nor in its Git folder."""
    out = out.resolve()
    common = git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip()
    existing = next(path for path in (out, *out.parents) if path.is_dir())
    try:
        theirs = git(existing, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip()
    except ValueError:
        theirs = ''
    return not out.is_relative_to(repo.resolve()) and theirs != common


def use_current(copy: Path, source: Path, rel: str) -> None:
    """Put the repository's definition at rel of the copy, where git status and git diff do not show it."""
    target = copy / rel
    for part in (target, *target.parents[:len(Path(rel).parts) - 1]):
        if part.is_symlink():  # the write would follow it, out of the copy or onto another file of it
            raise ValueError(f'--current: {part.relative_to(copy)} is a link in the reviewed commit')
    tracked = target.is_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(source.read_bytes())
    if tracked:
        git(copy, 'update-index', '--skip-worktree', '--', rel)
    else:
        exclude = copy / '.git/info/exclude'
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open('a', encoding='utf-8') as lines:
            lines.write(f'/{rel}\n')
    # A "!" rule of the commit's .gitignore outranks info/exclude; the user's status.showUntrackedFiles must not decide.
    if git(copy, 'status', '--porcelain', '--untracked-files=all').strip():
        raise ValueError(f'--current: {rel} shows in git status of the copy; the reviewed commit does not let it be '
                         'hidden')


def client_version(client: str, cwd: Path) -> str | None:
    executable = shutil.which(client)
    return check_clients.client_version(executable, cwd, 20) if executable else None


def run_record(result: ar.Result, asked: dict[str, Any], windows_read: bool, allowlist: list[str],
               version: str | None) -> dict[str, Any]:
    """What one attempt was asked and what came back. A value nobody reported is null, with why under "unknown". No
    argument, output, path or variable of the client gets in, so a record can be published without its review."""
    client = result.argv[0]
    used = ar.usage(result) or {}
    api = any(ar.environment(allowlist).get(name) for name in API_KEYS[client])
    values: dict[str, tuple[Any, str]] = {
        'model_asked': (asked.pop('model_asked'), "none named: the client's default"),
        'definition_sha256': (asked.pop('definition_sha256'), 'the kind has no definition in the repository'),
        'model_reported': (ar.reported_model(result), ar.unreported_why(result) or 'not in the output of the client'),
        'client_version': (version, 'the client did not say'),
        'tokens': (used.get('tokens'), 'not in the output of the client'),
        'cost_usd': (used.get('cost_usd'), 'not in the output of the client'),
        'billing': ('api' if api else 'subscription' if windows_read else None, 'its usage windows were not read'),
    }
    return {'schema_version': RECORD_VERSION, **asked, **{name: value for name, (value, _) in values.items()},
            'exit_code': result.code,
            'unknown': {name: why for name, (value, why) in values.items() if value is None}}


def write_record(folder: Path, stem: str, record: dict[str, Any]) -> None:
    """STEM.json, or STEM~2.json and so on when the cell ran before: an earlier attempt keeps its record. No kind,
    effort or label has a "~", so the number cannot name another cell."""
    text = json.dumps(record, indent=2, ensure_ascii=False) + '\n'
    for number in itertools.count(1):
        try:
            with (folder / (f'{stem}.json' if number == 1 else f'{stem}~{number}.json')).open('x', encoding='utf-8') as file:
                file.write(text)
            return
        except FileExistsError:
            continue


def run_review(root: Path, kind: str, base: str, commit: str, effort: str, out: Path,
               current: str | None = None, over_cap: bool = False, model: str | None = None) -> int:
    """One review; writes OUT/<commit>/<kind>-<effort>.md (only for an answered run) and its log, prints one line.
    Every attempt that started a client, also a failed one, leaves a record beside them (run_record).
    With current (a label), the reviewer's definition is the one root holds now and the file ends in -<label>.md.
    model: of code-review only, whose file then ends in -<model>.md; the other kinds name theirs in a file.
    A client over usage_cap_percent, or whose usage windows cannot be read, starts no review unless over_cap."""
    config = load_config(root)
    client_kind, name = parse_kind(kind)
    client = 'codex' if client_kind == 'codex' else 'claude'
    if effort not in ar.EFFORTS[client]:
        raise ValueError(f"effort {effort}: {client} takes {', '.join(ar.EFFORTS[client])}")
    definition = {'subagent': f'.claude/agents/{name}.md', 'codex': f'.codex/agents/{name}.toml'}.get(client_kind, '')
    if model is not None:
        if client_kind != 'code-review':
            raise ValueError('--model is for code-review; a subagent\'s definition and codex_model name the others\'')
        if not re.fullmatch(r'\w[\w.-]*', model):   # it ends the review's file name
            raise ValueError(f'--model takes a name of letters, digits, ".", "-" and "_": {model}')
    if current is not None:
        if not definition:
            raise ValueError('--current: code-review is a command of Claude Code, with no definition in the repository')
        # It ends the review's file name, after the effort: with a "-" or as an effort's name it could name the file
        # of another review (subagent:x at high with the label high, subagent:x-high at high).
        if not re.fullmatch(r'[\w.]+', current) or any(current in efforts for efforts in ar.EFFORTS.values()):
            raise ValueError(f'--current takes a label of letters, digits, "." and "_" that is no effort: {current}')
        if not (root / definition).is_file():
            raise ValueError(f'the repository has no {definition}')
    if not out.is_absolute() or not outside_repository(root, out):
        raise ValueError(f'OUT must be an absolute path outside the repository: {out}')
    base, commit = commit_of(root, base), commit_of(root, commit)
    try:  # a later base would become origin/<integration_branch> in the copy and name the fix
        git(root, 'merge-base', '--is-ancestor', base, commit)
    except ValueError:
        raise ValueError(f'BASE {base[:SHORT]} is not an ancestor of COMMIT {commit[:SHORT]}') from None
    allowlist = read_json(root, 'config/cross-check.json', 'templates/cross-check.json').get('env_allowlist')
    if not isinstance(allowlist, list):
        raise ValueError('config/cross-check.json: env_allowlist is a list of variable names')
    folder = out / commit[:SHORT]
    # OUT/<commit> may be a link into the repository, and TMPDIR a folder of it.
    for what, path in (('OUT', folder), ('the temporary folder', Path(tempfile.gettempdir()))):
        if not outside_repository(root, path):
            raise ValueError(f'{what} must be outside the repository: {path.resolve()}')
    windows_read = config['usage_cap_percent'] is not None and not over_cap
    if windows_read:
        if why := usage_windows.refusal(usage_windows.read(client), config['usage_cap_percent']):
            raise ValueError(f'{why}; no review started (--over-cap starts it all the same)')
    work = Path(tempfile.mkdtemp(prefix='review-bench-'))
    try:
        copy = make_copy(root, base, commit, work, config['integration_branch'])
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"{kind.replace(':', '-')}-{effort}" + (f'-{current}' if current else '') + (f'-{model}' if model else '')
        review = folder / f'{stem}.md'
        used_definition = b''
        stdin = None if client_kind == 'code-review' else brief_text(copy, base, commit, config['project'])
        if client_kind == 'codex':
            agent = (root if current else copy) / definition
            if not agent.is_file():
                raise ValueError(f'the change has no {definition}')
            settings = tomllib.loads(agent.read_text(encoding='utf-8'))
            instructions = settings.get('developer_instructions')
            if not instructions:
                raise ValueError(f'{definition} has no developer_instructions')
            clients = ar.dict_of(read_json(root, 'config/agents.json', 'templates/agents.json').get('clients'))
            model = config['codex_model'] or settings.get('model') or ar.dict_of(clients.get('codex')).get('model')
            argv, used_definition = codex_argv(copy, review, model, effort, instructions), agent.read_bytes()
        else:
            if client_kind == 'subagent' and current:
                use_current(copy, root / definition, definition)
            elif client_kind == 'subagent' and not (copy / definition).is_file():
                raise ValueError(f'the change has no {definition}')
            argv = claude_argv(client_kind, name, effort, base, model)
            if definition:
                used_definition = (copy / definition).read_bytes()
            found = re.search(rb'\A---\n(?:(?!---).*\n)*?model:[ \t]*["\']?([\w.\[\]-]+)', used_definition)
            model = found[1].decode() if found else model
        review.unlink(missing_ok=True)  # the folder shows this run, not an earlier one
        # Before the run: HEAD may move while the client works.
        version, checkout = client_version(client, copy), commit_of(root, 'HEAD')
        began, started = datetime.now(UTC), time.monotonic()
        try:
            result = ar.run(argv, cwd=copy, env_allowlist=allowlist, timeout=config['timeout_seconds'],
                            log_path=folder / f'{stem}.log', stdin_text=stdin)
        except KeyboardInterrupt:
            review.unlink(missing_ok=True)  # Codex writes it itself, maybe just before the signal
            raise
    except BaseException:   # also Ctrl-C, SIGTERM and SIGHUP (main); only a run that ended leaves its copy
        shutil.rmtree(work, ignore_errors=True)
        raise
    seconds = round(time.monotonic() - started)
    price, error, text = 'subscription', result.error, ''
    if client == 'claude':
        data = ar.claude_result(result.stdout) or {}
        cost = data.get('total_cost_usd')
        price = f'${cost} {ar.reported_model(result) or ""}'.strip() if cost is not None else 'unknown'
        if not error and data.get('is_error'):
            error = 'nonzero'
        if not error and isinstance(data.get('result'), str):
            text = data['result'].strip()
            if text:
                review.write_text(text + '\n', encoding='utf-8')
    elif review.is_file():
        if error:
            review.unlink()
        else:
            text = review.read_text(encoding='utf-8', errors='replace').strip()
    if result.error != 'missing_cli':
        asked = {'started': began.isoformat(timespec='seconds'), 'kind': kind, 'label': current, 'base': base,
                 'commit': commit, 'checkout_commit': checkout, 'effort_asked': effort,
                 'model_asked': model, 'seconds': seconds, 'error': error, 'review_characters': len(text),
                 'definition_sha256': hashlib.sha256(used_definition).hexdigest() if used_definition else None}
        write_record(folder, stem, run_record(result, asked, windows_read, allowlist, version))
    print(f"{kind} {commit[:SHORT]} {effort}{f' current {current}' if current else ''}{f' model {model}' if kind == 'code-review' and model else ''}: exit {result.code}, "
          f'{seconds} s, {price}, {len(text)} characters, copy {copy}')
    if not text:
        print(f"review_bench: no review: {result.summary() if result.error else 'empty or failed answer'}; "
              f'see {folder / stem}.log', file=sys.stderr)
        review.unlink(missing_ok=True)
        return 1
    return 0


def load_verdicts(path: Path) -> list[list[str]]:
    """verdicts.txt as rows of commit, defect, verdict, weight, who and reproduction reference ('-' for none)."""
    rows = []
    for number, line in enumerate(path.read_text(encoding='utf-8').splitlines() if path.is_file() else [], 1):
        if not line.strip():
            continue
        row = line.split(' | ')
        if len(row) not in (5, 6):
            raise ValueError(f'{path}:{number}: a line has 5 or 6 fields separated by " | "')
        rows.append(row if len(row) == 6 else [*row, '-'])
    return rows


def save_verdicts(path: Path, rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_bytes(path, ''.join(' | '.join(row) + '\n' for row in rows).encode(), 0o644)


def judge_rules(root: Path, config: dict[str, Any]) -> str:
    """The judges' instructions: the project's copy of judge-rules.txt when it has one, else the pack's."""
    own = bench_dir(root, config) / 'judge-rules.txt'
    text = (own if own.is_file() else root / TEMPLATE_DIR / 'judge-rules.txt').read_text(encoding='utf-8')
    branch = config['integration_branch']
    if not branch:  # the whole line of the rule goes
        text = ''.join(line for line in text.splitlines(keepends=True) if '{integration_branch}' not in line)
    decisions = ', '.join(config['decisions'])
    values = {'repository': str(root), 'project': f" ({config['project']})" if config['project'] else '',
              'decisions': f'in {decisions}' if decisions else "in the project's docs",
              'folder': str(config['dir']), 'integration_branch': branch or ''}
    return re.sub(r'\{(\w+)\}', lambda found: values.get(found[1], found[0]), text)


def blind(root: Path, out: Path, judge: Path, rng: random.Random) -> None:
    """Write JUDGE/<commit>-<letter>.md, JUDGE/<commit>-known.md and JUDGE/judge-rules.txt, and next to JUDGE the key."""
    config = load_config(root)
    known: dict[str, list[list[str]]] = {}
    for row in load_verdicts(bench_dir(root, config) / 'verdicts.txt'):
        known.setdefault(row[0], []).append(row)
    changes = {}
    for folder in sorted(p for p in out.iterdir() if p.is_dir() and re.fullmatch(f'[0-9a-f]{{{SHORT}}}', p.name)):
        reviews = sorted(folder.glob('*.md'))
        if len(reviews) > len(string.ascii_uppercase):
            raise ValueError(f'{folder.name}: more reviews than letters')
        if reviews:
            changes[folder.name] = reviews
    if not changes:
        raise ValueError(f'no reviews in {out}')
    words = [*NAMES, *(re.escape(name) for name in sorted(config['hide_names'], key=len, reverse=True))]
    names = re.compile(NAME.format('|'.join(words)), re.I)
    rules = judge_rules(root, config)
    key_path = judge.resolve().with_name(judge.resolve().name + '-key.json')
    if key_path.exists():  # of an earlier run whose folder was moved: its answers still need it
        raise ValueError(f'{key_path} exists already')
    judge.mkdir(parents=True)
    key: dict[str, dict[str, str]] = {}
    for commit, reviews in changes.items():
        rng.shuffle(reviews)
        for letter, review in zip(string.ascii_uppercase, reviews, strict=False):
            key.setdefault(commit, {})[letter] = review.stem
            # Only a header (cross_check.py review writes one that names the agent); a finding may quote "<!--".
            text = re.sub(r'\A\s*<!--.*?-->', '', review.read_text(encoding='utf-8', errors='replace'), flags=re.S)
            (judge / f'{commit}-{letter}.md').write_text(names.sub('reviewer', text).strip() + '\n', encoding='utf-8')
        (judge / f'{commit}-known.md').write_text(''.join(
            f'K{i} | {row[1]} | {row[2]} | {row[3]}\n' for i, row in enumerate(known.get(commit, []), 1)),
            encoding='utf-8')
    (judge / 'judge-rules.txt').write_text(rules, encoding='utf-8')
    key_path.write_text(json.dumps(key, indent=1) + '\n', encoding='utf-8')


def merge(rows: list[list[str]], answers: str, key: dict[str, dict[str, str]], run: str) -> int:
    """The judges' lines into rows; returns how many lines of a change could not be read."""
    known: dict[str, list[list[str]]] = {}
    texts: dict[str, set[str]] = {}   # with the NEW lines read so far, which get no K number in this run
    for row in rows:
        known.setdefault(row[0], []).append(row)
        texts.setdefault(row[0], set()).add(row[1].casefold())
    bad = 0
    for line in answers.splitlines():
        found = LINE.match(line)
        if not found:
            if ANSWER.search(line):
                print('UNREAD', line[:160])
                bad += 1
            continue
        commit, number, more, new, verdict, weight, letters, reason = found.groups()
        commit = commit[:SHORT]
        names = key.get(commit, {})
        given = [letter.strip() for letter in letters.split(',')]
        mine = known.get(commit, [])
        why = ('a letter outside the key' if any(letter not in names for letter in given)
               else '" | " inside the defect' if ' | ' in (new or '')
               else 'no such K number' if number and not 1 <= int(number) <= len(mine)
               else 'one K number per line' if number and re.search(r'\bK\d', more)
               else 'REAL needs a weight' if verdict == 'REAL' and weight == '-'
               else 'this change has a defect with the same text' if new and new.strip().casefold() in texts.get(
                   commit, set()) else '')
        if why:
            print(f'UNREAD ({why})', line[:160])
            bad += 1
            continue
        who = {f'{names[letter]}@{run}' for letter in given}
        if number:
            row = known[commit][int(number) - 1]
            if row[2:4] != [verdict, weight]:
                print('CHANGED', commit, f'K{number}', row[2:4], '->', verdict, weight, reason[:120])
                row[2:4] = [verdict, weight]
            row[4] = ', '.join(sorted(set(row[4].split(', ')) | who))
        else:
            rows.append([commit, new.strip(), verdict, weight, ', '.join(sorted(who)), '-'])
            texts.setdefault(commit, set()).add(new.strip().casefold())
            print('NEW', commit, verdict, weight, new.strip(), '|', reason[:120])
    return bad


def show(rows: list[list[str]], commits: list[str]) -> None:
    """The counts over all rows or those of commits (a prefix will do); raises ValueError for a commit without rows."""
    wanted = tuple(commit[:SHORT] for commit in commits)
    if missing := [commit for commit in wanted if not any(row[0].startswith(commit) for row in rows)]:
        raise ValueError(f"no defect of {', '.join(missing)} in verdicts.txt")
    rows = [row for row in rows if not wanted or row[0].startswith(wanted)]
    real = [row for row in rows if row[2] == 'REAL' and row[3] in ('HIGH', 'MEDIUM')]
    print(f"known high or medium {len(real)}, high {sum(row[3] == 'HIGH' for row in real)}, "
          f"reproduced {sum(row[5] != '-' for row in real)}")
    print(f"{'review':40}found reproduced high  low wrong unsure")
    for name in sorted({who for row in rows for who in row[4].split(', ')}):
        mine = [row for row in rows if name in row[4].split(', ')]
        print(f'{name:40}{sum(row in real for row in mine):5}'
              f"{sum(row in real and row[5] != '-' for row in mine):11}"
              f"{sum(row[2] == 'REAL' and row[3] == 'HIGH' for row in mine):5}"
              f"{sum(row[2] == 'REAL' and row[3] == 'LOW' for row in mine):5}"
              f"{sum(row[2] == 'WRONG' for row in mine):6}{sum(row[2] == 'UNSURE' for row in mine):7}")


def show_pairs(rows: list[list[str]], commits: list[str]) -> None:
    """One review and two reviews together, per kind over its runs: mean and range of the real high or medium defects,
    mean wrong ones, and what a pair of two kinds finds beyond the better kind run twice (the A+A control). The 95%
    intervals resample the changes, the same draw for every line, so they say how far the counts hang on them."""
    names = sorted({who for row in rows for who in row[4].split(', ') if '@' in who})   # a source without a run is no review
    rows = [row for row in rows if not commits or row[0].startswith(tuple(commit[:SHORT] for commit in commits))]
    changes = sorted({row[0] for row in rows})
    if not changes:
        raise ValueError('no judged defect to count')
    found: dict[str, dict[str, list[set[int]]]] = {}   # kind -> run -> per change the numbers of its real and wrong rows
    for name in names:   # also a run that found nothing counted here: without it the means would favour the others
        kind, _, run = name.partition('@')
        found.setdefault(kind, {})[run] = [set() for _ in range(2 * len(changes))]
    for number, row in enumerate(rows):
        bad = row[2] == 'WRONG'
        if not bad and not (row[2] == 'REAL' and row[3] in ('HIGH', 'MEDIUM')):
            continue
        for who in row[4].split(', '):
            kind, at, run = who.partition('@')
            if at:
                found[kind][run][changes.index(row[0]) + bad * len(changes)].add(number)
    rng = random.Random(0)
    draws = [rng.choices(range(len(changes)), k=len(changes)) for _ in range(RESAMPLES)]

    def interval(values: list[float], *controls: list[float]) -> str:
        """Of the sum of values, less the best control of that draw: which control is better hangs on the draw too."""
        sums = sorted(sum(values[i] for i in draw) - max((sum(one[i] for i in draw) for one in controls), default=0)
                      for draw in draws)
        return f'{sums[RESAMPLES // 40]:.1f}..{sums[-RESAMPLES // 40 - 1]:.1f}'

    def together(one: str, two: str | None) -> list[list[int]]:
        """Per combination of runs the counts per change, real ones first."""
        if two is None:
            return [[len(part) for part in sets] for sets in found[one].values()]
        pairs = (itertools.combinations(found[one].values(), 2) if one == two
                 else itertools.product(found[one].values(), found[two].values()))
        return [[len(a | b) for a, b in zip(first, second, strict=True)] for first, second in pairs]

    kinds = sorted(found)
    counts = {key: made for key in [*((kind, None) for kind in kinds), *((kind, kind) for kind in kinds),
                                    *itertools.combinations(kinds, 2)] if (made := together(*key))}
    n = len(changes)
    mean = {key: [sum(column) / len(made) for column in zip(*made, strict=True)] for key, made in counts.items()}
    print(f'{n} changes; found: real high or medium; gain: over the better of the two kinds run twice')
    print(f"{'runs':>4} {'found':>6} {'range':>7} {'95%':>12} {'wrong':>6} {'gain':>6} {'95%':>12}  review")
    for key, made in counts.items():
        totals = [sum(one[:n]) for one in made]
        controls = [mean[kind, kind][:n] for kind in key if kind and (kind, kind) in mean] if key[0] != key[1] else []
        gain, spread = '-', '-'
        if key[1] and len(controls) == 2:
            gain = f'{sum(mean[key][:n]) - max(map(sum, controls)):+.1f}'
            spread = interval(mean[key][:n], *controls)
        print(f"{len(made):4} {sum(mean[key][:n]):6.1f} {f'{min(totals)}-{max(totals)}':>7} {interval(mean[key][:n]):>12} "
              f"{sum(mean[key][n:]):6.1f} {gain:>6} {spread:>12}  {' + '.join(kind for kind in key if kind)}")


def reproduced(rows: list[list[str]], commit: str, number: int, reference: str) -> list[str]:
    """Set the reference of the number-th defect of commit (the K number of blind) and return its row."""
    mine = [row for row in rows if row[0] == commit[:SHORT]]
    if not 1 <= number <= len(mine):
        raise ValueError(f'{commit[:SHORT]} has {len(mine)} defects, not a number {number}')
    if not reference.strip() or ' | ' in reference or reference.splitlines() != [reference]:
        raise ValueError('REFERENCE is one line without " | ", or - to clear it')
    mine[number - 1][5] = reference.strip()
    return mine[number - 1]


def init(root: Path) -> None:
    """Copy the benchmark's files into its folder; a file that is there stays."""
    folder = bench_dir(root, load_config(root))
    folder.mkdir(parents=True, exist_ok=True)
    for name in TEMPLATE_FILES:
        if not (folder / name).exists():
            shutil.copyfile(root / TEMPLATE_DIR / name, folder / name)
            print(f'added {folder / name}')


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = top.add_subparsers(dest='command', required=True)
    commands.add_parser('init')
    command = commands.add_parser('run')
    for name in ('kind', 'base', 'commit', 'effort'):
        command.add_argument(name)
    command.add_argument('out', type=Path)
    command.add_argument('--current', metavar='LABEL')
    command.add_argument('--model')
    command.add_argument('--over-cap', action='store_true')
    command = commands.add_parser('blind')
    command.add_argument('out', type=Path)
    command.add_argument('judge', type=Path)
    command.add_argument('--seed', type=int)
    command = commands.add_parser('merge')
    command.add_argument('answers', type=Path)
    command.add_argument('key', type=Path)
    command.add_argument('run')
    command.add_argument('--write', action='store_true')
    command = commands.add_parser('show')
    command.add_argument('commits', nargs='*')
    command.add_argument('--pairs', action='store_true')
    command = commands.add_parser('reproduced')
    command.add_argument('commit')
    command.add_argument('number', type=int)
    command.add_argument('reference')
    return top


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == 'init':
            init(root)
        elif args.command == 'run':
            try:
                with ar.stopped_by_sigterm():
                    return run_review(root, args.kind, args.base, args.commit, args.effort, args.out, args.current,
                                      args.over_cap, args.model)
            except KeyboardInterrupt:
                print('review_bench: the review was interrupted', file=sys.stderr)
                return 130
        elif args.command == 'blind':
            if args.judge.exists():
                raise ValueError(f'{args.judge} exists already')
            blind(root, args.out, args.judge, random.Random(args.seed))
        else:
            path = bench_dir(root, load_config(root)) / 'verdicts.txt'
            rows = load_verdicts(path)
            if args.command == 'show':
                show(rows, args.commits)
                if args.pairs:
                    print()
                    show_pairs(rows, args.commits)
            elif args.command == 'reproduced':
                print(' | '.join(reproduced(rows, args.commit, args.number, args.reference)))
                save_verdicts(path, rows)
            else:
                if not re.fullmatch(r'[\w.-]+', args.run):  # it becomes part of a field of verdicts.txt
                    raise ValueError(f'RUN is a date or a name of letters, digits, ".", "-" and "_": {args.run}')
                key = json.loads(args.key.read_text(encoding='utf-8'))
                bad = merge(rows, args.answers.read_text(encoding='utf-8'), key, args.run)
                if args.write and not bad:
                    save_verdicts(path, rows)
                    print('written')
                return 1 if bad else 0
    except (OSError, ValueError) as error:
        print(f'review_bench: {error}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
