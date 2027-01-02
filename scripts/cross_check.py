#!/usr/bin/env python3
"""Cross-check between two agents, any two of Claude Code, Codex, Antigravity and OpenCode, in rounds (the shared
command /ap-cross-check), and one-shot read-only reviews by an external agent (review, for /ap-parallel --queue).

start: the task comes on stdin; a run folder <reports_dir>/<YYYY-MM-DD-HHMM-name>/ gets task.md and status.json, a
detached worktree of the checked commit is made in <worktrees_dir>/<run> (by default ../<project>-cross-check), both
agents check the task there independently (round 0), then each checks the other's last result (rounds 1..N). The
rounds stop early when both answers of a round leave nothing open. The agents only read: Claude Code with Read, Glob and
Grep, Codex in its read-only sandbox, Antigravity with read_file only and OpenCode with read, glob, grep and list only,
both started outside the worktree; this script writes
their final messages as NN-AGENT-result.md, in English unless `language` says otherwise. With reuse_sessions (the default)
each agent continues its own session of round 0 in rounds 1..N, which then carry only the round's instructions and the
other agent's answer (status.json keeps the session ids). The worktree is removed at the end, also after an
error or an interruption. The session that started the command writes final-result.md from the last results; when
Claude Code took part in the run, that check is not independent of one side, and the summary says so.

Several runs may go at once, from one session or several: each has its own folder and worktree, status.json keeps the
pid of the process that runs it (with its start time, so a reused pid does not count), and clean and resume leave a run alone while that process lives.

The two sides come from a step of config/agents.json (cross-check.second, a historical name, unless --step names
another): {"sides": [...]} names each side's agent and its ordered fallbacks (user decision 2026-12-08; the template's
pair is Antigravity and Codex), {"agent", "fallbacks"} one agent and its fallbacks against Claude Code, as before sides;
without that file `second` and `fallback` of config/cross-check.json say the latter. --pair A,B replaces both sides'
agents for one run. A side's agent whose run ends on a trigger of `fallback_on` (a usage limit, a client that cannot
run, a sign-in, model or timeout error) is replaced at once by the side's next ready fallback that is not the other
side's agent and did not take part yet, which reruns that round and keeps the side until it fails too; when the side
has no fallback left, a usage limit waits for the reset and any other error fails the run.

review runs the brief on stdin as one read-only answer of the first ready agent of a step (queue.task-review by default),
falling back along its chain; a `subagent:NAME` or `skill:NAME` entry ends the chain with exit 3, for the session to run that
subagent or skill. The agent `code-review` is Claude Code's /code-review, started headless in a copy of the repository.
review --tier T --mode group|queue runs every review of an /ap-parallel review tier (review_tiers of
config/parallel.json: the level, the steps and the subagent's model), one after the other, and ends with a `result N:`
line per review and `next:` lines for what the session still runs (exit 3), or `next: nothing to run` (exit 0).

resume RUN continues from the last finished round, status [RUN] shows where a run is, pending lists this project's runs
that ended without final-result.md, final-check [RUN] checks the form of a run's final-result.md before the plan is
approved (exit 1 with a line per problem), clean removes leftover worktrees and check says whether the full mode can
run here (exit 0) or why not.

This file is the command line and the commands; the rest is in cross_check_common (constants, names), cross_check_config
(settings, steps, sides), cross_check_status (status.json, tables, summary), cross_check_worktree,
cross_check_prompts, cross_check_launch (one agent run), cross_check_runner (the rounds) and cross_check_final (the
form check of final-result.md). Every name stays importable from cross_check."""
import argparse
import contextlib
import fcntl
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import agent_runners as ar
from check_levels import LEVELS, MODES, TIERS, at_effort, load_levels, load_tiers, on_model
from cross_check_common import (  # noqa: F401 - re-exported for `import cross_check as cc`
    AGENTS,
    AGENTS_CONFIG,
    APART,
    CLAUDE_TOOLS,
    CODE_REVIEW,
    CONFIG,
    CUMULATIVE,
    DEFAULT_STEP,
    DEFAULT_WEAK,
    FILES_LIMIT,
    INVALID,
    LEGACY_TRIGGERS,
    LIMIT_WAITS,
    LOW_STEP,
    MAX_LIMIT_WAIT,
    NAMES,
    NO_FREE_MODEL,
    PREFIX,
    REVIEW_NAME,
    REVIEW_STEP,
    REVIEW_STEPS,
    ROOT,
    SECONDS,
    SESSION_RUN,
    STATUS_BLOCK,
    STEP_NAME,
    STEPS,
    TEMPLATES,
    TOKEN_KINDS,
    TRANSLIT,
    TRIGGER_OF,
    TRIGGERS,
    USE_SUBAGENT,
    WHEN,
    WHY,
    WORKTREE_LOCK_WAIT,
    RunError,
    client_of,
    git,
    run_id,
    slug,
)
from cross_check_config import (  # noqa: F401 - re-exported for `import cross_check as cc`
    agent_at,
    agent_errors,
    agents_errors,
    agents_of,
    antigravity_version,
    apart,
    chain_of,
    client_problems,
    config_errors,
    derived_agents,
    fallbacks_left,
    fallbacks_of,
    is_weak,
    load_agents,
    load_config,
    members,
    pair,
    played,
    read_json,
    reports_dir,
    run_agents,
    sides_errors,
    sides_of,
    step_chain,
    step_of,
    switches,
    triggers_of,
    when_text,
    with_effort,
    worktrees_dir,
)
from cross_check_final import final_problems
from cross_check_launch import (  # noqa: F401 - re-exported for `import cross_check as cc`
    changed_text,
    claude_answer,
    command,
    free_order,
    launch,
    over_budget,
    record_runs,
    run_usage,
    tree_state,
)
from cross_check_prompts import (  # noqa: F401 - re-exported for `import cross_check as cc`
    GUARD_MUTATION,
    access,
    fill,
    prompt,
    resumed_template,
    takeover,
)
from cross_check_runner import (  # noqa: F401 - re-exported for `import cross_check as cc`
    Runner,
    header,
    made_again,
    rounds,
)
from cross_check_status import (  # noqa: F401 - re-exported for `import cross_check as cc`
    alive,
    combine,
    describe,
    duration,
    find_run,
    fleet_mirror,
    moved,
    parse_block,
    pending,
    pending_line,
    pending_text,
    points_table,
    process_started,
    read_status,
    result_name,
    summary,
    switch_lines,
    usage_table,
    write_status,
)
from cross_check_worktree import (  # noqa: F401 - re-exported for `import cross_check as cc`
    PROJECT_SETTINGS,
    add_copy,
    add_worktree,
    clean,
    discard_worktree,
    listed_worktrees,
    remove_copy,
    remove_worktree,
    review_name,
    unlocked_add_worktree,
    unlocked_remove_worktree,
    worktree_lock,
)
from redact import redact
from review_bench import claude_argv  # noqa: F401 - re-exported for `import cross_check as cc`
from review_package import DEFAULTS as PACKAGE_DEFAULTS, section as package_section
from run_usage import request_count
from sync_backups import atomic_bytes

# Commands


def start(repo: Path, config: dict[str, Any], task: str, name: str | None = None, max_rounds: int | None = None,
          with_changes: bool = False, ref: str | None = None, efforts: dict[str, str | None] | None = None,
          now: datetime | None = None, sleep: Callable[[float], Any] | None = None, check: dict[str, Any] | None = None,
          guards: bool = False) -> dict[str, Any]:  # noqa: F811 - the param shadows check()
    """Start a run; efforts maps an agent to its effort for this run, in place of the settings'. check: the task, level
    and reason its usage records carry (check_fields). guards: the level asks for the guard check in every round."""
    if not task.strip():
        raise RunError('the task is empty')
    round_count = config['rounds'] if max_rounds is None else max_rounds
    if round_count < 0:
        raise RunError('--rounds is a whole number from 0')
    if with_changes and ref:
        raise RunError('--with-changes applies to HEAD only, not to --ref')
    efforts = {a: e for a, e in (efforts or {}).items() if e is not None}
    sides = apart(sides_of(config))
    agents, taking_part = [side['agent'] for side in sides], run_agents({'sides': sides})
    if (absent := [a for a in efforts if a not in taking_part]):
        raise RunError(f"{', '.join(absent)}: not an agent of this run ({' and '.join(taking_part)})")
    config = {**config, **{a: {**config[a], 'effort': e} for a, e in efforts.items()}}
    errors = [f'{a} effort: {why}' for a, e in efforts.items() if (why := ar.effort_error(a, config[a]['model'], e))]
    if errors:
        raise RunError('; '.join(errors))
    agents, moves, problems = opening(repo, sides, triggers_of(config))
    if problems:
        raise RunError('; '.join(problems))
    version = antigravity_version(repo, agents)
    sha = git(repo, 'rev-parse', '--verify', f'{ref or "HEAD"}^{{commit}}')
    reports = reports_dir(repo, config)
    run = run_id(reports, slug(name or task), now)
    folder = reports / run
    atomic_bytes(folder / 'task.md', (task.rstrip() + '\n').encode(), 0o644)
    warnings: list[str] = []
    dirty = git(repo, 'diff', 'HEAD', '--name-only')
    untracked = len(git(repo, 'ls-files', '--others', '--exclude-standard').splitlines())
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
              'rounds': round_count, 'completed_round': -1,
              'agents': list(agents), 'sides': sides, 'step': config.get('step') or DEFAULT_STEP,
              'fallback_on': triggers_of(config), **({'switch': moves} if moves else {}),
              'reuse_sessions': config.get('reuse_sessions', True),
              **{a: config[a] for a in taking_part}, 'status': 'starting', 'pid': os.getpid(),
              'pid_started': process_started(os.getpid()),
              **({'agy_versions': [version]} if version else {}), **({'check': check} if check else {}),
              **({'guards': True} if guards else {})}
    write_status(folder, status)
    print(f'cross-check {run}: {folder}', flush=True)
    for warning in warnings:
        print(f'warning: {warning}', flush=True)
    for move in moves:
        print(f"fallback: {move['to']} from round 0 in place of {move['from']}, because {move['why']}", flush=True)
    return rounds(repo, folder, config, status, sleep=sleep)


def opening(repo: Path, sides: list[dict[str, Any]],
            triggers: Iterable[str]) -> tuple[list[str], list[dict[str, Any]], list[str]]:
    """The agents that answer for the sides from round 0, the switches that takes, and why a side cannot start, as
    start and check see it: a side whose agent's client cannot run here (not installed, not logged in, too old) starts
    with its first fallback whose client can, when not_ready is in fallback_on, never an agent another side starts
    with; a side left without one gives its problems."""
    agents: list[str] = [side['agent'] for side in sides]
    moves: list[dict[str, Any]] = []
    problems: list[str] = []
    for index, side in enumerate(sides):
        if not (found := client_problems(repo, side['agent'])):
            continue
        for candidate in side['fallbacks'] if 'not_ready' in triggers else ():
            if candidate in agents or candidate in (move['from'] for move in moves):
                continue
            if not (more := client_problems(repo, candidate)):
                moves.append({'from': side['agent'], 'to': candidate, 'round': 0, 'on': 'not_ready',
                              'why': '; '.join(found), 'side': index})
                agents[index] = candidate
                break
            found = [*found, *more]
        else:
            problems += found
    return agents, moves, problems


def resume(repo: Path, config: dict[str, Any], run: str | None, sleep: Callable[[float], Any] | None = None) -> dict[str, Any]:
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


def check(repo: Path, second: str | None = None, fallback: str | None = None, step: str | None = None,
          pair: list[str] | None = None) -> list[str]:  # noqa: F811 - the param shadows pair()
    """Why the full mode cannot run here, or [] when it can. A side's agent whose client cannot run does not count when
    a fallback's of that side can and `fallback_on` has not_ready: start then runs that fallback from round 0."""
    problems: list[str] = []
    if git(repo, 'rev-parse', '--is-inside-work-tree', check=False) != 'true':
        return ['not a Git repository']
    config = {'sides': [{'agent': name, 'fallbacks': []} for name in pair]} if pair else {'second': second}
    try:
        config = load_config(repo, second, fallback, step, pair=pair)
    except RunError as error:
        problems.append(str(error))
    if not problems:
        return opening(repo, apart(sides_of(config)), triggers_of(config))[2]
    # With unreadable settings and no choice, the agents of the sides are not known.
    claude_side: list[dict[str, Any]] = [{'agent': 'claude', 'fallbacks': []}]
    for side in sides_of(config) if second or pair else claude_side:
        problems += client_problems(repo, side['agent'])
    return problems


def review_check(repo: Path, config: dict[str, Any]) -> tuple[list[str], bool]:
    """check --review: the lines that say which entry of the step's chain review would use, walked as review() walks
    it without running an agent, and whether it can: an external agent is ready, or the chain reaches a
    subagent or a skill of the session."""
    lines: list[str] = []
    triggers = triggers_of(config)
    for entry in config['chain']:
        if SESSION_RUN.fullmatch(entry):
            lines.append(f"review uses the {entry.replace(':', ' ')}: no external agent before it is ready")
            return lines, True
        problems = client_problems(repo, entry)
        if not problems:
            lines.append(f"review uses {entry} ({NAMES[entry]}), model {config[entry]['model']}"
                         + ('; only with --base or --since and without --with-changes' if entry == CODE_REVIEW else ''))
            return lines, True
        lines.append(f"{entry}: not ready: {'; '.join(problems)}")
        if 'not_ready' not in triggers:
            break
    return lines + [f"review: no agent of step {config['step']} can answer"], False


def fallback_list(value: str) -> str:
    """--fallback: 'none' or a comma list of agents, checked by load_config (a step of one agent refuses claude)."""
    names = [name.strip() for name in value.split(',') if name.strip()]
    if value != 'none' and (not names or any(name not in AGENTS for name in names)):
        raise argparse.ArgumentTypeError(f"'none' or a comma list of {', '.join(AGENTS)}")
    return value


def pair_list(value: str) -> list[str]:
    """--pair: two different agents, comma separated."""
    names = [name.strip() for name in value.split(',')]
    if len(names) != 2 or any(name not in AGENTS for name in names) or names[0] == names[1]:
        raise argparse.ArgumentTypeError(f"two different agents of {', '.join(AGENTS)}, comma separated")
    return names


REVIEW_END = 'End of review.'


def relative_paths(answer: str, worktree: Path) -> str:
    """answer with its paths into worktree, which is removed after the review, made relative to the project root
    (`file://<worktree>/a.py#L1` -> `a.py#L1`, also percent-encoded); a link to the project checkout could show
    another revision than the reviewed commit, which output's header names."""
    for prefix in (f'file://{quote(str(worktree))}/', f'file://{worktree}/', f'{quote(str(worktree))}/', f'{worktree}/'):
        answer = answer.replace(prefix, '')
    return answer


def ended(answer: str) -> str | None:
    """The answer without the end line templates/cross-check/review.md asks for, or None when it lacks that line (a
    run cut off by a timeout or a broken stream can still exit 0). Markdown emphasis around the line is accepted."""
    lines = answer.rstrip().splitlines()
    if lines and lines[-1].strip().strip('*_`').strip() == REVIEW_END:
        return '\n'.join(lines[:-1]).rstrip()
    return None


FINDINGS = re.compile(r'findings:\s*(\d+)\s+blocking,\s*(\d+)\s+fix before deploy,\s*(\d+)\s+low\b', re.IGNORECASE)


def findings_counts(answer: str) -> tuple[int, ...] | None:
    """The counts (blocking, fix before deploy, low) of the `Findings:` line templates/cross-check/review.md asks
    for as the answer's last line, or None when that line is not last (counts quoted in the body do not count)."""
    lines = answer.strip().splitlines()
    found = FINDINGS.fullmatch(lines[-1].strip().strip('*_`').strip()) if lines else None
    return tuple(int(n) for n in found.groups()) if found else None


FINDING_BLOCK = re.compile(r'^[ \t]*```json[ \t\r]*\n(.*?)^[ \t]*```[ \t\r]*$', re.M | re.S | re.I)
# The weight (run_usage.WEIGHTS) a rank of templates/cross-check/review.md starts with; the coordinator may change it.
RANK_WEIGHTS = {'blocking': 'HIGH', 'fix before deploy': 'MEDIUM', 'low': 'LOW'}


def finding_list(answer: str) -> tuple[list[dict[str, str]], str]:
    """(findings, rest): the findings of the JSON block templates/cross-check/review.md asks for, the last one in the
    answer, each {'rank', 'reference', 'title'}, and the answer without it; raises ValueError when there is none."""
    blocks = list(FINDING_BLOCK.finditer(answer))
    if not blocks:
        raise ValueError('the answer has none')
    try:
        data = json.loads(blocks[-1][1])
    except RecursionError:
        raise ValueError('nested too deep') from None
    if not isinstance(data, list):
        raise ValueError('it is not a list')
    found = []
    for number, item in enumerate(data, 1):
        item = item if isinstance(item, dict) else {}
        rank, file, line, title = (item.get(key) for key in ('rank', 'file', 'line', 'title'))
        if not (isinstance(rank, str) and rank.strip().lower() in RANK_WEIGHTS and isinstance(file, str) and file.strip()
                and isinstance(title, str) and title.strip() and isinstance(line, int | str | None)
                and not isinstance(line, bool)):
            raise ValueError(f'entry {number} needs rank ({", ".join(RANK_WEIGHTS)}), file, line and title')
        found.append({'rank': rank.strip().lower(), 'reference': f'{file.strip()}:{line or ""}'.rstrip(': '),
                      'title': ' '.join(title.split())})
    return found, answer[:blocks[-1].start()] + answer[blocks[-1].end():]


# /code-review's severities as ranks. None is blocking: whether a finding holds the merge is the coordinator's to say.
CODE_REVIEW_RANKS = {'important': 'fix before deploy', 'nit': 'low', 'pre_existing': 'low'}


def from_code_review(answer: str) -> str:
    """An answer of /code-review, prose around one JSON list, in the form templates/cross-check/review.md asks of the
    other reviewers: ranked sections, the JSON block, the Findings line and the end line. An answer without a list that
    can be read comes back as it is; without the end line it counts as cut off."""
    if answer.strip() == '(none)':   # the whole answer of a clean review at low
        answer = '```json\n[]\n```'
    lists, other = [], False
    for found in FINDING_BLOCK.finditer(answer):
        try:
            items = json.loads(found[1])
        except (ValueError, RecursionError):
            items = None
        if isinstance(items, list):
            lists.append((found, items))
        else:
            other = True
    filled = [entry for entry in lists if entry[1]]
    if not filled and (other or not lists):   # an empty list is a clean review only without a block that is none
        return answer
    block, items = (filled or lists)[-1]
    sections: dict[str, list[str]] = {rank: [] for rank in RANK_WEIGHTS}
    data = []
    try:
        for number, item in enumerate(items, 1):
            # an unknown severity ranks high: a paid finding is not lost over a word
            rank, line = CODE_REVIEW_RANKS.get(str(item.get('severity')).lower(), 'fix before deploy'), item.get('line')
            title = ' '.join(item['summary'].split())
            data.append({'rank': rank, 'file': item['file'], 'line': line, 'title': title})
            place = f"{item['file']}:{line}" if line else item['file']
            sections[rank].append(f"{number}. `{place}`{' (pre-existing)' if item.get('severity') == 'pre_existing' else ''} {title}"
                                  f"\n   Fails when: {' '.join(str(item.get('failure_scenario') or '-').split())}")
    except (KeyError, TypeError, AttributeError):
        return answer
    rest = (answer[:block.start()] + answer[block.end():]).strip()
    counts = ', '.join(f'{len(found)} {rank}' for rank, found in sections.items())
    return '\n\n'.join([*([rest] if rest else []),
                        *(f'## {rank}\n\n' + '\n'.join(found) for rank, found in sections.items() if found),
                        f'```json\n{json.dumps(data, ensure_ascii=False)}\n```', f'Findings: {counts}', REVIEW_END])


def keep_filled(path: Path) -> None:
    """Move an older findings file aside, to the first free <stem>.N.json, unless it is a review's untouched list
    (every verdict and status the empty text it was written with): verdicts not yet recorded, or a file by hand, are
    not this review's to delete."""
    try:
        rows = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return
    except (ValueError, RecursionError):   # RecursionError: deeply nested brackets
        rows = None
    if isinstance(rows, list) and all(isinstance(row, dict) and row.get('verdict') == '' and row.get('status') == ''
                                      for row in rows):
        return
    number = 1
    while os.path.lexists(kept := path.with_name(f'{path.stem}.{number}.json')):   # a dangling link is taken too
        number += 1
    path.replace(kept)
    print(f'note: {path} was filled in or not written by a review; kept as {kept}', flush=True)


def write_findings(output: Path, answer: str, worktree: Path) -> Path | None:
    """Write <output stem>-findings.json, the file `run_usage.py findings` takes, with verdict and status left empty for
    the coordinator; None, with a note, when the answer has no valid block. It never fails the paid review."""
    path = output.with_name(f'{output.stem}-findings.json')
    try:
        keep_filled(path)
        path.unlink(missing_ok=True)  # of an older review with this output, untouched
    except OSError as error:   # not the answer's fault, and the path still holds the older review's findings
        print(f"note: no findings file: the older {path} cannot be read, moved or removed, it is not this review's: {error}",
              flush=True)
        return None
    try:
        found, _ = finding_list(answer)
        rows = [{'id': f'F{number}', 'defect': item['title'], 'reference': item['reference'],
                 'weight': RANK_WEIGHTS[item['rank']], 'verdict': '', 'status': ''} for number, item in enumerate(found, 1)]
        for row in rows:
            row.update({key: redact(relative_paths(row[key], worktree)) for key in ('defect', 'reference')})
        atomic_bytes(path, (json.dumps(rows, indent=2, ensure_ascii=False) + '\n').encode(), 0o644)
    except (OSError, ValueError) as error:
        print(f'note: no findings file, the JSON list of findings cannot be used: {error}', flush=True)
        return None
    counts, listed = findings_counts(answer), [item['rank'] for item in found]
    if counts and counts != tuple(listed.count(rank) for rank in RANK_WEIGHTS):
        print(f'note: {path} lists other findings than the Findings line counts; compare it with the answer', flush=True)
    return path


def review_start(repo: Path, ref: str | None = None, base: str | None = None, since: str | None = None) -> tuple[str, str]:
    """Where the reviewed range starts, as (what the PR comment line calls it, the commit): (`origin/<base> <merge base>`,
    <merge base>) with base, twice the commit of since (a fixup's reviewed head) with since, else ('', '') (the head alone). Resolved before the review runs, so a
    missing ref fails before an agent is paid for."""
    if base and since:
        raise RunError('--base and --since name the same thing; give one')
    if since:
        commit = git(repo, 'rev-parse', '--verify', f'{since}^{{commit}}')
        return commit, commit
    if base:
        commit = git(repo, 'merge-base', f'origin/{base}', ref or 'HEAD')
        return f'origin/{base} {commit}', commit
    return '', ''


FINDING_SECTION = re.compile(r'^#{1,6}\s*(?:\d+[.)]\s*)?\**(blocking|fix before deploy|low)\b', re.I)
FINDING_ITEM = re.compile(r'^(?:#{3,6}\s+|\s*(?:\d+[.)]\s+|\*\*\d+[.)]\s+))(.+)$')   # heading, numbered, bold numbered
FINDING_BULLET = re.compile(r'^\s*[-*]\s+(.+)$')   # an item only where the section has no heading or numbered one
FINDING_NONE = re.compile(r'(?:none|no findings?|n/a)\b', re.I)


def previous_findings(text: str) -> tuple[list[str], str]:
    """(findings, quoted): the items of the ranked sections (blocking, fix before deploy, low) of an earlier review,
    each headed by its rank and followed by its continuation lines (blank lines dropped); a ranked section with text
    but no item is one finding; with none found, the whole answer quoted instead."""
    text = whole = re.sub(r'\A<!--.*?-->\s*', '', text, flags=re.S)
    with contextlib.suppress(ValueError):   # the JSON list repeats the findings: no part of the last one
        text = finding_list(text)[1]
    found: list[str] = []
    rank: str | None = None
    items: list[list[str]] = []
    strong = False
    extra: list[str] = []

    def close() -> None:
        nonlocal items, strong, extra
        if rank and not items and extra:   # shortcut: a section of plain text becomes one finding; none other is split
            items = [extra]
        for item in items:
            if not FINDING_NONE.match(item[0].strip('*_ .')):
                found.append(f'[{rank}] ' + '\n   '.join(item))
        items, strong, extra = [], False, []

    for line in text.splitlines():
        section = FINDING_SECTION.match(line)
        if section or re.match(r'#{1,2}\s', line):   # a new section: close the one before
            close()
            rank = section.group(1).lower() if section else None
            continue
        if not rank or not line.strip():
            continue
        item = FINDING_ITEM.match(line)
        bullet = None if item or strong else FINDING_BULLET.match(line)
        if item or bullet:
            strong = strong or bool(item)
            title = cast(re.Match[str], item or bullet).group(1).strip()
            if item and line.lstrip().startswith('**'):   # **1. Title** rest: the bold markers go
                title = re.sub(r'\*\*', '', title, count=1).strip()
            items.append([title])
        elif items:
            items[-1].append(line.strip())
        else:
            extra.append(line.strip())
    close()
    return found, whole.strip()


def fixup_brief(repo: Path, args: argparse.Namespace) -> str:
    """The skeleton of a fixup review brief: the range after --since (never --base), the fixup commits, the findings of
    the earlier review to verify one by one, and the lines only the coordinator can fill."""
    head = git(repo, 'rev-parse', '--verify', f'{args.ref or "HEAD"}^{{commit}}')
    since = git(repo, 'rev-parse', '--verify', f'{args.since}^{{commit}}')
    commits = git(repo, 'log', '--reverse', '--format=commit %h %s%n%b', f'{since}..{head}')
    findings, quoted = previous_findings(Path(args.previous).read_text())
    lines = [f"Fixup review{f' of task {args.task}' if args.task else ''}: defects in git diff {since}..{head} only "
             '(run: review --fixup --since <sha>, without --base).']
    if args.tier:
        lines.append(f'Tier/level: {args.tier}')
    lines += ['', 'Fixup commits:', commits or '(none in the range)', '',
              'Findings of the previous review, verify each one is fixed and the fix opens nothing new:']
    # The parsed list is a summary: a step list inside a finding or text before its title may split or drop out, so
    # the whole earlier answer always follows it as the source.
    lines += ([f'{number}. {finding}' for number, finding in enumerate(findings, 1)] +
              ['', 'The previous review in full (the source; the list above is parsed from it):'] if findings else
              ['(no ranked findings parsed; the previous review, quoted)'])
    lines += ['> ' + line for line in quoted.splitlines()]
    lines += ['', 'Already decided: <findings rejected or deferred in earlier reviews, or none>',
              'Standing decisions: <recorded decisions the fix applies, or none>']
    return '\n'.join(lines)


def check_fields(args: argparse.Namespace) -> dict[str, Any]:
    """What --task, --level and --reason say about the checked work, for its usage records; only those given."""
    return {name: value for name, value in (('task', args.task), ('level', args.level), ('reason', args.reason))
            if value is not None}


class LevelRefused(RunError):
    """The project's config/check-levels.json makes the level another check than the one asked for, or wants a reason."""


def lacks_step(repo: Path, step: str) -> str | None:
    """The file whose steps lack step, or None when it has it."""
    if not (repo / CONFIG).is_file():
        return None   # load_config names the missing file
    agents, source = load_agents(repo, read_json(repo, CONFIG))
    return None if step in agents['steps'] else source


def step_or(repo: Path, step: str, default: str) -> str:
    """step, or default (with a note) when the project's config/agents.json lacks it."""
    if not (source := lacks_step(repo, step)):
        return step
    print(f'note: {source} has no step {step}; {default} is used', flush=True)
    return default


def level_plan(repo: Path, args: argparse.Namespace) -> dict[str, Any]:
    """What --level, and --fixup of review, choose: {'step', 'rounds', 'model', 'effort', 'next', 'left'}, or {} without
    them. step: the --step given, else the level's first (a fixup's own), else the default one when the project lacks it;
    model: the fallback subagent's; effort: the agents' for this run, None for the configured ones; next: the options of
    the level's further reviews; left: how many fixup reviews a change gets;
    keep: save the reviewer's session for its fixup (fixup.same_reviewer); guards: the level asks for guard mutation;
    verifier: the subagent that checks the findings of the level's reviews, or None.
    Refuses a level whose check is another command's and one that needs a reason and has none."""
    fixup = getattr(args, 'fixup', False)
    if fixup and not args.since:
        raise RunError('--fixup reviews what came after a reviewed head: name it with --since')
    if getattr(args, 'continues', None) and (not fixup or args.second):
        raise RunError('--continue goes with --fixup, and not with --second, which names another agent')
    if not fixup and args.level is None:
        return {}
    try:
        levels = load_levels(repo)
    except ValueError as error:
        raise RunError(str(error)) from None
    if fixup:
        found = levels['fixup']
        if not found['max_rounds']:
            raise RunError('fixup.max_rounds is 0: the user decides about a fixup; on their yes review it without --fixup')
        # An explicit level keeps its guard check on the fixup's review too (docs/configuration.md, guard_mutation).
        guards = args.level is not None and levels['levels'][args.level]['guard_mutation']
        # A project from before parallel.review-fixup keeps its fixups on the step they had.
        default = REVIEW_STEP if lacks_step(repo, LOW_STEP) else LOW_STEP
        return {'step': args.step or step_or(repo, found['step'], default), 'model': found['subagent_model'],
                'effort': found['effort'], 'next': [], 'left': found['max_rounds'], 'keep': found['same_reviewer'], 'guards': guards}
    level = levels['levels'][args.level]
    wanted = 'review' if args.command == 'review' or getattr(args, 'review', False) else 'cross-check'
    if level['check'] != wanted:
        raise LevelRefused(f'level {args.level} is ' + {
            'none': 'no check: tests and the diff', 'review': f'a review: use review --level {args.level}',
            'cross-check': f'a cross-check: use start --level {args.level}'}[level['check']])
    if level['needs_reason'] and args.command != 'check' and not (args.reason or '').strip():
        raise LevelRefused(f'level {args.level} needs --reason: why a lighter level is not enough')
    default = DEFAULT_STEP if wanted == 'cross-check' else REVIEW_STEP
    step = args.step or step_or(repo, level['steps'][0], default)
    # A further step the project lacks would go along the first one's chain again, so another agent is named instead.
    further = [] if args.step else [f'--step {step} --second <an agent that has not reviewed it> --fallback none'
                                    if lacks_step(repo, other) else f'--step {other}' for other in level['steps'][1:]]
    return {'step': step, 'rounds': level['rounds'], 'model': level['subagent_model'],
            'effort': level['effort'], 'next': further, 'keep': levels['fixup']['same_reviewer'], 'guards': level['guard_mutation'],
            'verifier': level['verifier']}


def reviewed_range(sha: str, start: str | None = None, with_changes: bool = False) -> str:
    """`<start>..<head>` of a review (review_start), or the head alone without a start."""
    head = sha + (' with uncommitted changes' if with_changes else '')
    return f'{start}..{head}' if start else head


def comment_line(found: dict[str, Any], start: str | None = None, author: str | None = None,
                 with_changes: bool = False) -> str:
    """The PR comment line of step 7a of the ap-docs-sync-before-push skill for an answered review: `Review: <agent>,
    <start>..<head>, N blocking, N fix before deploy, N low` (review_start; without one only the head)."""
    span = reviewed_range(found['sha'], start, with_changes)
    counts = found.get('counts')
    ranks = (f'{counts[0]} blocking, {counts[1]} fix before deploy, {counts[2]} low' if counts
             else 'counts unknown (no Findings line in the answer)')
    mark = ', not independent' if client_of(found['agent']) == author else ''
    mark += ', weak fallback' if found.get('weak') else ''
    return f"Review: {found['agent']}{mark}, {span}, {ranks}"


REVIEW_USAGE_NAME = 'agent-pack-review-usage.jsonl'
REVIEW_USAGE_FALLBACK = 'reports/cross-check/review-usage.jsonl'


def review_usage_path(repo: str | Path) -> Path:
    """Project-scoped path for one-shot review usage: inside the Git common dir so it survives linked-worktree
    removal and never dirties a worktree, falling back to reports/cross-check/ outside Git."""
    res = subprocess.run(
        ['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
        cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    if res.returncode == 0 and res.stdout.strip():
        return Path(res.stdout.strip()) / REVIEW_USAGE_NAME
    return Path(repo) / REVIEW_USAGE_FALLBACK


def record_review_usage(repo: str | Path, client: str, model: str, sha: str, step: str, used: Any, now: Any = None,
                        status: str = 'answered', session: str | None = None, requests: int = 1) -> None:
    """Append one JSONL usage record for a one-shot external review run, answered or not, so usage_ledger.py can count
    ephemeral Codex, OpenCode and Antigravity reviews without double-counting transcripts. status: answered, cut_off,
    empty, changed_worktree or the run's error (limit, timeout, ...). session: the id of a session the client saved,
    whose own file usage_ledger.py then leaves out. requests: its model requests (run_usage.request_count)."""
    if not isinstance(used, dict):
        return
    stamp = (now() if callable(now) else datetime.now(UTC)).astimezone(UTC).isoformat(timespec='seconds')
    row = {
        'at': stamp,
        'client': client,
        'model': model,
        'sha': sha,
        'step': step,
        'status': status,
        'requests': requests,
        'input': int(used.get('input_tokens') or 0),
        'cached': int(used.get('cache_read_tokens') or 0),
        'write': int(used.get('cache_write_tokens') or 0),
        'output': int(used.get('output_tokens') or 0),
        'cost_usd': used.get('cost_usd'),
        'ephemeral': client == 'codex' and session is None,
        **({'session': session} if session else {}),
    }
    path = review_usage_path(repo)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a', encoding='utf-8') as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                fh.write(json.dumps(row, sort_keys=True) + '\n')
                fh.flush()
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        return


SESSION_FILE = 'session.json'


def logs_of(output: Path) -> Path:
    """The folder of a review's logs, next to its output."""
    return output.parent / f'{output.stem}-logs'


@contextlib.contextmanager
def review_session_lock(path: Path) -> Iterator[None]:
    """Serialize claims and replacements of one review's saved session."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with (path.parent / '.session.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def session_revision(stat: os.stat_result) -> tuple[int, int, int, int]:
    return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size


def saved_review(output: str | Path) -> dict[str, Any] | None:
    """The session an earlier review saved next to its logs (review with keep): {'agent', 'session', 'section', 'totals',
    'home', 'sha', 'weak', 'file'}, or None when there is none that can be continued."""
    path = logs_of(Path(output).resolve()) / SESSION_FILE
    try:
        with path.open() as handle:
            found = json.load(handle)
            revision = session_revision(os.fstat(handle.fileno()))
    except (OSError, ValueError):
        return None
    good = (isinstance(found, dict) and found.get('agent') in SECONDS and isinstance(found.get('session'), str)
            and isinstance(found.get('section'), dict) and isinstance(found.get('sha'), str))
    return {**found, 'file': path, 'revision': revision} if good else None


def claim_saved_review(earlier: dict[str, Any]) -> bool:
    """Consume exactly the saved session the caller read, once, before starting its continuation."""
    path = earlier['file']
    with review_session_lock(path):
        try:
            if session_revision(path.stat()) != earlier['revision']:
                return False
            path.unlink()
        except FileNotFoundError:
            return False
    return True


def session_start(config: dict[str, Any], earlier: dict[str, Any], worktree: Path) -> tuple[bool, Path | None]:
    """Whether the session of an earlier review can go on, and the folder its run starts in (None: launch makes one).
    OpenCode makes a new empty session under an id it does not know, so it is asked first."""
    if earlier['agent'] != 'opencode':
        return True, None
    home = ar.opencode_session(earlier['session'], worktree, config['env_allowlist'])
    if home == ar.MISSING:
        return False, None
    home = home or earlier.get('home')
    start = made_again(home) if home else None
    return start is not False, start or None


def review_package(config: dict[str, Any], worktree: Path, start: str, sha: str) -> str:
    """The package of start..sha for the prompt when review_package is enabled, else ''. A package that cannot be made
    costs no review: the reviewer then collects what it needs, as without one."""
    found = {**PACKAGE_DEFAULTS, **config.get('review_package', {})}
    if not found['enabled']:
        return ''
    try:
        return package_section(Path(worktree), start, sha, found['max_chars'])
    except (OSError, ValueError, RecursionError) as error:
        print(f'note: no review package: {error}', flush=True)
        return ''


def uncommitted(repo: Path, sha: str) -> bytes:
    """The changes of tracked files since the commit, as a patch."""
    found = subprocess.run(['git', '-C', str(repo), 'diff', sha, '--binary'], capture_output=True)
    if found.returncode:
        raise RunError(f'git diff {sha} --binary: {found.stderr.decode(errors="replace").strip()}')
    return found.stdout


def review(repo: Path, config: dict[str, Any], brief: str, output: str | Path, ref: str | None = None,
           with_changes: bool = False, now: Any = None, author: str | None = None, start: str | None = None,
           check: dict[str, Any] | None = None, keep: bool = False, earlier: dict[str, Any] | None = None,
           guards: bool = False, head: str | None = None,
           changes: bytes | None = None) -> dict[str, Any]:  # noqa: F811 - the param shadows check()
    """One read-only answer to brief from the first agent of the step's chain (config['chain']) whose client is ready,
    in a temporary worktree of ref (HEAD, with the uncommitted changes of tracked files when with_changes), written to
    output; logs go to the folder <output stem>-logs next to it. An agent whose run ends on a trigger of fallback_on
    hands over to the next; no usage limit is waited for. Returns {'agent', 'answered', 'tried', 'usage'}: answered
    False when the chain reached a `subagent:NAME` or `skill:NAME` entry ('agent' its name, 'kind' which of the two),
    which the session then runs. With author, the agent
    that wrote the work, an answer by that same agent is marked not independent in output's header; one by an agent
    in `weak` of config/agents.json is marked weak fallback there ('weak' in the result). Paths into the
    temporary worktree in the answer become relative to the project root, since the worktree is removed. start: the commit
    the reviewed range begins at, and check (check_fields): both only for the usage record, whose id is 'record'. keep: save
    the session next to the logs, for a fixup's review. earlier (saved_review): this is that fixup's review, which first
    continues that session with its model; when it gives no answer, the chain reviews in a new session. guards: add the
    guard-mutation instruction to the prompt. head: the commit the caller already resolved ref to, so that a commit made
    meanwhile does not move the review; the uncommitted changes are then those since head. changes: their patch
    (uncommitted) when the caller read it already, for with_changes. The agent CODE_REVIEW reads a committed range (start) in a
    copy of its own and never the brief, and its answer is brought into the form of the others (from_code_review)."""
    if not brief.strip():
        raise RunError('the brief is empty')
    if with_changes and ref:
        raise RunError('--with-changes applies to HEAD only, not to --ref')
    triggers, package = triggers_of(config), ''
    tried: list[str] = []
    sha = head or git(repo, 'rev-parse', '--verify', f'{ref or "HEAD"}^{{commit}}')
    output = Path(output).resolve()
    logs = logs_of(output)
    destination_session = logs / SESSION_FILE
    if destination_session.parent.is_dir() and (not earlier or earlier['file'] != destination_session):
        with review_session_lock(destination_session):
            destination_session.unlink(missing_ok=True)  # of an older review with this output
    base, worktree, copy = worktrees_dir(repo, config), None, None
    name = review_name(now)
    scratch = Path(tempfile.mkdtemp(prefix='cross-check-review-'))
    patch = None
    try:
        if with_changes:
            patch = scratch / 'changes.patch'
            patch.write_bytes(uncommitted(repo, sha) if changes is None else changes)
        for entry, went in [*([(earlier['agent'], earlier)] if earlier else []), *((name, None) for name in config['chain'])]:
            if SESSION_RUN.fullmatch(entry):
                kind, _, own = entry.partition(':')
                return {'agent': own, 'kind': kind, 'answered': False, 'tried': tried, 'usage': None}
            problems = (['it reviews a committed range: name its start with --base or --since, without --with-changes']
                        if entry == CODE_REVIEW and (with_changes or not start) else client_problems(repo, entry))
            if problems:
                tried.append(f"{entry}: not ready: {'; '.join(problems)}")
                if 'not_ready' not in triggers and not went:
                    raise RunError('; '.join(tried))
                continue
            if entry == CODE_REVIEW:
                copy = add_copy(repo, base, name, sha)
            elif worktree is None:
                worktree = add_worktree(repo, base, name, sha, patch)
                package = review_package(config, worktree, start, sha) if start and not with_changes else ''
            if went and not claim_saved_review(went):
                tried.append(f'{entry}: its earlier session was already claimed or replaced')
                continue
            place = cast(Path, copy if entry == CODE_REVIEW else worktree)
            going, home = session_start(config, went, place) if went else (False, None)
            if went and not going:
                tried.append(f'{entry}: its earlier session cannot be continued')
                continue
            settings = ({**config, entry: went['section']} if went else
                        {**config, entry: {**config[entry], 'start': start}} if entry == CODE_REVIEW else config)
            values = {'AGENT': NAMES[entry], 'SHA': sha, 'LANGUAGE': config.get('language') or 'English',
                      'FOLDER': f'The folder {place}' if entry in APART else 'Your working folder',
                      'ACCESS': access(place, entry) if entry in APART else '', 'TASK': brief.rstrip(),
                      'CHANGES': 'with the uncommitted changes of tracked files applied' if with_changes else 'as committed'}
            if went:
                values['SINCE'] = went['sha']
            values['PACKAGE'] = package
            values['GUARDS'] = f'\n\n{GUARD_MUTATION}' if guards else ''
            log = logs / f"{entry}{'-continued' if went else ''}.log"
            result, answer, used, changed = launch(repo, settings, entry, place, fill(
                (TEMPLATES / ('review-fixup.md' if went else 'review.md')).read_text(), values), log,
                session=went['session'] if went else None, keep=keep, start=home)
            if entry == CODE_REVIEW and not result.error:
                answer = from_code_review(answer)
            # A continued session reports some counts as its totals so far.
            used, totals = Runner.own_usage(entry, used, went.get('totals') if went else None,
                                            not result.error and not changed)
            session = ar.session_id(result.argv[0], result.stdout) if keep and entry != CODE_REVIEW else None
            log = Path(result.log or log)
            section = settings[entry]
            reported = (used or {}).get('model')
            body = None if result.error else ended(answer)
            # Every run is recorded before its outcome is handled: a failed one used tokens too.
            status = ('changed_worktree' if changed else result.error or ('answered' if (body or '').strip() else
                      'cut_off' if body is None and answer.strip() else 'empty'))
            attempts = getattr(result, 'attempts', None) or [(result, used)]
            for attempt, attempt_used in attempts:
                if len(attempts) == 1:
                    attempt_used = used  # the cumulative session baseline has already been subtracted
                ledger_session = None
                if keep or entry in ('opencode', CODE_REVIEW):   # these save their session in any case
                    ledger_session = (getattr(attempt, 'session_id', None)
                                      or ar.session_id(attempt.argv[0], attempt.stdout)
                                      or (went['session'] if went else None))
                model = (getattr(attempt, 'model', None) or ar.reported_model(attempt)
                         or (reported if attempt is result else None) or section.get('model') or '?')
                record_review_usage(repo, client_of(entry), model, sha, config.get('step') or '', attempt_used, now=now,
                                    status=status if attempt is result else attempt.error or 'answered', session=ledger_session,
                                    requests=request_count(client_of(entry), attempt.stdout, getattr(attempt, 'began', None),
                                                           (attempt_used or {}).get('steps')))
            record = record_runs(repo, settings, entry, result, used, status,
                                 role=CODE_REVIEW if entry == CODE_REVIEW else 'review', step=config.get('step'),
                                 sha=sha, start=None if with_changes else start, author=author,
                                 findings=findings_counts(body or ''),
                                 package_chars=0 if entry == CODE_REVIEW else len(package),
                                 **({'resumed': True} if went else {}),
                                 **(check or {}))
            if changed:
                raise RunError(f'{entry}: the worktree changed during its run ({changed_text(changed)}); its answer is '
                               f'not used (log {log})')
            tried += [f"{entry} free model {skip['model']}: {skip['why']}" for skip in result.skipped]
            if not result.error:
                if body is None and answer.strip():
                    tried.append(f'{entry}: an answer without its end line, likely cut off (log {log})')
                    continue
                if not (body or '').strip():
                    tried.append(f'{entry}: an empty answer (log {log})')
                    continue
                assert body is not None   # an empty or missing body continued above
                answer = body
            if result.error:
                spent = entry == CODE_REVIEW and over_budget(result.stdout)
                tried.append(f'{entry}: ' + (f"reached max_budget_usd (${config['max_budget_usd']}) of {CONFIG}" if spent
                                             else result.summary()) + f' (log {log})')
                # /code-review stands before the session's own reviewer: any failure of it hands over.
                if went or entry == CODE_REVIEW or TRIGGER_OF.get(result.error) in triggers:
                    continue
                raise RunError('; '.join(tried))
            model = f"{section['model']}, reported {ar.reported_text(used)}"
            # The step's model, not the free one that answered; a continued session keeps the mark of its first
            # review, whose step may give the client another model than the fixup's step.
            weak = went['weak'] if went and isinstance(went.get('weak'), bool) else is_weak(config, entry)
            atomic_bytes(output, (f"<!-- review by {entry}, model {model}, effort "
                                  f"{section.get('effort') or 'default'}, commit {sha}"
                                  f"{', with uncommitted changes' if with_changes else ''}"
                                  f"{f', not independent: the author is also {client_of(entry)}' if client_of(entry) == author else ''}"
                                  f"{', weak fallback' if weak else ''} -->\n\n"
                                  + redact(relative_paths(answer.strip(), place)) + '\n').encode(), 0o644)
            listed = write_findings(output, answer, place)
            if session:
                with review_session_lock(destination_session):
                    atomic_bytes(logs / SESSION_FILE, (json.dumps({
                        # auto-free: the free model that answered, not another search for one.
                        'agent': entry, 'session': session, 'totals': totals,
                        'section': {**section, 'model': getattr(result, 'model', None) or section['model']},
                        'home': getattr(result, 'home', None), 'sha': sha, 'weak': weak}, indent=2) + '\n').encode(), 0o600)
            return {'agent': entry, 'answered': True, 'kept': bool(session), 'continued': bool(went), 'tried': tried, 'usage': used, 'sha': sha, 'record': record, 'findings_file': listed,
                    'counts': findings_counts(answer), 'weak': weak, 'warning': ar.model_mismatch(section['model'], reported)}
        raise RunError(f"no agent of step {config.get('step')} answered: " + ('; '.join(tried) or 'none is named'))
    finally:
        if copy is not None:
            remove_copy(repo, copy)
        if worktree is not None:
            if left := discard_worktree(repo, base, worktree):
                print(f'warning: {left}', file=sys.stderr)
        shutil.rmtree(scratch, ignore_errors=True)


def same_range(args: argparse.Namespace, head: str, since: str) -> str:
    """The options that give a further review the range, author, task and brief of this one, as commits that stay."""
    options = ['--with-changes'] if args.with_changes else ['--ref', head]
    options += ['--base', args.base] if args.base else ['--since', since] if since else []
    for name in ('author', 'task', 'task_file'):
        if value := getattr(args, name):
            options += [f"--{name.replace('_', '-')}", value]
    return shlex.join(options)


def verifier_text(name: str, span: str) -> str:
    """What the session does with the level's verifier after the reviews of span. Its verdicts are advice."""
    return (f'run the subagent {name} (none of that name: a general one on sonnet at effort medium, with the prompt '
            f'config/subagents/ap-verifier.md; in Codex gpt-6.2-sol at medium) on {span} with the findings of all its reviews, numbered, word for word '
            'with their failing cases and without the names of the reviewers; drop no finding for its verdict alone: '
            'check a WRONG one against the line it names, decide, and report it with that reason')


def print_next(repo: Path, args: argparse.Namespace, plan: dict[str, Any], head: str, since: str, agent: str | None = None) -> None:
    """What the level still asks for after this review of since..head, which agent gave (None: the session's subagent or
    skill)."""
    first = Path(args.output)
    for number, options in enumerate(plan.get('next', ()), 2):   # an output of its own: the same one would replace this report
        hint = ''
        if agent not in (None, CODE_REVIEW) and (step := re.fullmatch(r'--step (\S+)', options)):
            chain = [entry for entry in load_config(repo, None, None, step[1], review=True)['chain'] if entry in SECONDS]
            if agent in chain:   # it gave this review: name the others
                others = author_last([entry for entry in chain if entry != agent], args.author)
                options += f" --second {others[0]} --fallback {','.join(others[1:]) or 'none'}" if others else ''
                hint = '' if others else f' (it names only {agent}: --second <an agent other than {agent}> --fallback none)'
        options += f" --output {shlex.quote(str(first.with_name(f'{first.stem}-{number}{first.suffix}')))}{hint}"
        why = f' --reason {shlex.quote(args.reason)}' if (args.reason or '').strip() else ''   # a level may refuse without it
        given = (', before the code changes' if args.with_changes else '') + ('' if args.task_file else ', the same brief on stdin')
        print(f'level {args.level}: also a review of the same range by another agent{given}: {same_range(args, head, since)} '
              f'--level {args.level}{why} {options}')
    if plan.get('verifier') and not plan.get('tier'):   # tier_review names it once, after all its reviews
        print(f"level {args.level}: once every review of the range has answered"
              f"{', before the code changes' if args.with_changes else ''}, "
              + verifier_text(plan['verifier'], reviewed_range(head, since, args.with_changes)))
    if 'left' in plan:
        print(f"fixup reviews: at most {plan['left']} per change, then the user decides")


# The subagent that reviews when no external agent of a tier's step does and the step names none itself.
TIER_SUBAGENT = 'ap-reviewer'
SECOND_STEP = 'parallel.review-2'


def author_last(chain: list[str], author: str | None) -> list[str]:
    """chain with the author's own agents after every other external agent, for a further review."""
    external = [entry for entry in chain if not SESSION_RUN.fullmatch(entry)]
    return [*sorted(external, key=lambda entry: client_of(entry) == author),
            *(entry for entry in chain if SESSION_RUN.fullmatch(entry))]


def author_chain(repo: Path, chain: list[str], author: str | None) -> list[str]:
    """chain, or for the work of another client than Claude Code whose chain names TIER_SUBAGENT alone or after
    CODE_REVIEW: before that subagent the external agents of SECOND_STEP that did not write it, since in that client the
    subagent is the author's own."""
    own = f'subagent:{TIER_SUBAGENT}'
    if author in (None, 'claude') or chain not in ([own], [CODE_REVIEW, own]) or lacks_step(repo, SECOND_STEP):
        return chain
    others = load_config(repo, None, None, SECOND_STEP, review=True)['chain']
    return [*chain[:-1], *(entry for entry in others if entry not in (author, *chain) and not SESSION_RUN.fullmatch(entry)), own]


def review_command(repo: Path, args: argparse.Namespace, plan: dict[str, Any] | None = None, brief: str | None = None,
                   chain: list[str] | None = None,
                   pinned: tuple[str, tuple[str, str], bytes | None] | None = None) -> tuple[int, dict[str, Any]]:
    """review for one step: the exit code and what review() found. plan, brief and chain are the tier's (tier_review):
    its plan in place of the level's, the brief read once for every review of the tier, and the entries of the step's
    chain that may give this review (tier_chain). pinned: the head, the start (review_start) and the patch of the
    uncommitted changes (with --with-changes) the tier read once, so that all its reviews cover the same code."""
    plan = level_plan(repo, args) if plan is None else plan
    config = load_config(repo, args.second, args.fallback, plan.get('step', args.step), review=True)
    own = config['chain']
    if config['step'] == SECOND_STEP and not (args.second or args.fallback):
        own = author_last(own, args.author)
    config['chain'] = chain or (own if args.fallback else author_chain(repo, own, args.author))
    borrowed = [entry for entry in config['chain'] if entry not in own and not SESSION_RUN.fullmatch(entry)]
    if borrowed:   # author_chain took them from SECOND_STEP: with the model and effort they have there
        second = load_config(repo, None, None, SECOND_STEP, review=True)
        config.update({entry: second[entry] for entry in borrowed})
    config = with_effort(config, [a for a in config['chain'] if not SESSION_RUN.fullmatch(a)], plan.get('effort'))
    if brief is None:
        brief = Path(args.task_file).read_text() if args.task_file else sys.stdin.read()
    if pinned:
        head, (shown_from, since), changes = pinned
    else:
        head = git(repo, 'rev-parse', '--verify', f'{args.ref or "HEAD"}^{{commit}}')   # one head for both
        (shown_from, since), changes = review_start(repo, head, args.base, args.since), None
    earlier = saved_review(args.continues) if args.continues and plan['keep'] else None
    if args.continues and not earlier:
        print('note: no session to continue: ' + (f'{args.continues} saved none' if plan['keep'] else
                                                  'fixup.same_reviewer is false') + '; a new one starts')
    if earlier and earlier['sha'] != since:
        print(f"note: the session of {args.continues} reviewed {earlier['sha']}, not {since or None} of --since; "
              'a new one starts')
        earlier = None
    try:
        found = review(repo, config, brief, args.output, args.ref, args.with_changes, head=head,
                       author=args.author, start=since, check=check_fields(args),
                       keep=plan.get('keep', False), earlier=earlier, guards=plan.get('guards', False), changes=changes)
    except RunError as error:
        if not plan or plan.get('tier'):   # a tier names the subagent in its own lines
            raise
        raise RunError(f"{error}; a subagent that reviews instead runs {on_model(plan['model'])}"
                       f"{at_effort(plan['effort'])}") from error
    print('\n'.join(f'skipped {line}' for line in found['tried']))
    if not found['answered']:
        effort, own = plan.get('effort'), f"the {found['kind']} {found['agent']}"
        span = reviewed_range(head, since, args.with_changes)
        asked = 'no external agent of step {} answered' if found['tried'] else 'step {} names no external agent before it'
        print(f"review: {asked.format(config['step'])}; run {own}"
              + (f" {on_model(plan['model'])}" if plan and found['kind'] == 'subagent' else '')
              + at_effort(effort) + f' on {span}')
        if found['kind'] == 'skill':
            print(f"review: in Claude Code: /{found['agent']} {effort + ' ' if effort else ''}"
                  + (span if since and not args.with_changes else '<the range of the brief>')
                  + '; a client without that skill reviews the range itself')
        if plan.get('guards'):
            print('review: the level asks for the guard check, so the ' + found['kind'] + ' review must include it: '
                  + GUARD_MUTATION)
        if args.author == 'claude':   # every subagent and skill of the session runs in Claude Code
            print(f"review: not independent: {own} runs in Claude Code, which wrote "
                  'the work; say so with its findings')
        elif args.author:             # another client has neither: the session reads the diff itself
            print(f'review: not independent: without an external agent this session reviews the work of '
                  f'{NAMES[args.author]} itself; say so with its findings')
        print_next(repo, args, plan, head, since)
        return USE_SUBAGENT, found
    print(f"review: {found['agent']} ({NAMES[found['agent']]}) answered in {Path(args.output).resolve()}; "
          f"{describe(found['usage'])}")
    if found['continued']:
        print('review: it continued its earlier session')
    if found['kept']:
        print(f"session kept: review a fixup in it with --fixup --since {found['sha']} --continue "
              f'{Path(args.output).resolve()}')
    if found.get('warning'):
        print(f"warning: {found['agent']} {found['warning']}")
    if found['agent'] == CODE_REVIEW:
        print('review: /code-review read the range, not the brief: check its acceptance criteria and its Already decided '
              'list yourself; a finding that must hold the merge is yours to rank blocking')
        if args.fixup:
            print('review: /code-review does not know the findings the fixup answers: check yourself that each is fixed')
        if plan.get('guards'):
            print(f'review: the level asks for the guard check, which /code-review does not make; make it: {GUARD_MUTATION}')
    if client_of(found['agent']) == args.author:
        print(f"review: not independent: {NAMES[found['agent']]} reviewed work written by {NAMES[args.author]}; "
              'say so with its findings')
    if found['weak']:
        print(f"review: weak fallback: {NAMES[found['agent']]} is listed in weak of {AGENTS_CONFIG}; "
              'say so with its findings')
    if found.get('record'):
        file, checked = found['findings_file'], 'once its findings are checked'
        then = f"outcome {found['record']} --confirmed N --rejected N"
        if file:
            checked += ', with verdict and status filled in the file'
            then = f"findings {found['record']} --file {shlex.quote(str(file))}"
        print(f"usage record: {found['record']}; {checked}: python3 -B scripts/run_usage.py {then}")
        print(f"usage record id: {found['record']}")
    print('pr-comment: ' + comment_line(found, shown_from, args.author, args.with_changes))
    print_next(repo, args, plan, head, since, found['agent'])
    return 0, found


def tier_plan(repo: Path, args: argparse.Namespace) -> tuple[dict[str, Any], list[tuple[str, bool]]]:
    """What --tier and --mode of review and check --review choose (review_tiers of config/parallel.json): the plan of
    every review of the tier, as level_plan gives it, with the tier's subagent model and 'level' (None when the project
    refuses the tier's level: the reviews then run without one), and the steps in order, each with whether it is a step
    of its own. A first step the project lacks is the first of the mode's normal tier; a further one it lacks is the
    first step again (False), whose other agents are then asked. Raises for a step config/agents.json gets wrong.
    Prints the notes and the tier's line."""
    if not (args.tier and args.mode):
        raise RunError('--tier and --mode go together: the review tier of /ap-parallel and its mode, group or queue')
    given = [f'--{name}' for name, value in (('level', args.level), ('step', args.step), ('second', args.second),
                                               ('fallback', args.fallback), ('pair', getattr(args, 'pair', None)),
                                               ('fixup', getattr(args, 'fixup', False)),
                                               ('continue', getattr(args, 'continues', None))) if value]
    if given:
        raise RunError(f"--tier sets the step, the level and the agents: leave out {', '.join(given)}")
    try:
        tiers = load_tiers(repo)
    except ValueError as error:
        raise RunError(str(error)) from None
    row, names = tiers[args.tier], list(tiers[args.tier][args.mode])
    usual = tiers['normal'][args.mode][0]
    first = step_or(repo, names[0], usual) if names[0] != usual else names[0]
    steps = [(first, True)]
    for name in names[1:]:
        if source := lacks_step(repo, name):
            print(f'note: {source} has no step {name}; the other agents of {first} are asked', flush=True)
        steps.append((first, False) if source else (name, True))
    for step in dict.fromkeys(step for step, _ in steps):   # wrong settings stop the tier here: tier_review turns a
        load_config(repo, None, None, step, review=True)    # review's later error into the subagent's review
    # As review: check --review --tier then names the level the review will have (a level that needs a reason).
    leveled = argparse.Namespace(**{**vars(args), 'level': row['level'], 'step': first, 'command': 'review',
                                    'reason': getattr(args, 'reason', None)})
    try:
        plan = level_plan(repo, leveled)
    except LevelRefused as refused:
        print(f"note: level {row['level']} does not apply here ({refused}): the tier is reviewed without a level; say so "
              'with its findings', flush=True)
        plan = {'effort': None, 'keep': False, 'guards': False}
        leveled.level = None
    print(f"tier {args.tier} ({args.mode}): {'level ' + leveled.level if leveled.level else 'no level'}; steps "
          + ', '.join(names), flush=True)
    return {**plan, 'model': row['subagent_model'], 'next': [], 'tier': True, 'level': leveled.level}, steps


def tier_chain(repo: Path, step: str, own: bool, used: list[str], number: int,
               author: str | None = None) -> list[str]:
    """The entries of step's chain that review number of a tier may ask. The first review: all of them (author_chain). A further one:
    no agent that reviewed the range already (used) and no subagent or skill of the session, which TIER_SUBAGENT stands
    in for; on the first review's step again (own False) also none of those asked before the one that answered. The
    author's own agent comes last (author_last)."""
    chain: list[str] = load_config(repo, None, None, step, review=True)['chain']
    if number == 1:
        return author_chain(repo, chain, author)
    if not own:
        chain = chain[chain.index(used[0]) + 1:] if used and used[0] in chain else []
    return author_last([entry for entry in chain if entry not in used and not SESSION_RUN.fullmatch(entry)], author)


def tier_review(repo: Path, args: argparse.Namespace) -> int:
    """review --tier: every review the tier asks for, one after the other, so that a further one never goes to an agent
    that reviewed the range already; then a `result N:` line per review and what the session still runs as `next:`
    lines. A review no external agent gives is the step's subagent or skill, else the TIER_SUBAGENT subagent; that
    subagent never gives two reviews of one range. Exit 3 when the session has something to run, else 0."""
    plan, steps = tier_plan(repo, args)
    brief = Path(args.task_file).read_text() if args.task_file else sys.stdin.read()
    if not brief.strip():
        raise RunError('the brief is empty')
    if args.with_changes and args.ref:
        raise RunError('--with-changes applies to HEAD only, not to --ref')
    head = git(repo, 'rev-parse', '--verify', f'{args.ref or "HEAD"}^{{commit}}')
    begins = review_start(repo, head, args.base, args.since)
    span = reviewed_range(head, begins[1], args.with_changes)
    changes = uncommitted(repo, head) if args.with_changes else None
    first_output = Path(args.output).resolve()
    used: list[str] = []            # the external agents that reviewed this range
    stands_in: int | None = None    # the review TIER_SUBAGENT gives
    results: list[str] = []
    todo: list[str] = []
    mark = ', not independent' if args.author else ''    # a subagent or a skill is this session's
    effort = plan.get('effort')
    for number, (step, own) in enumerate(steps, 1):
        output = first_output if number == 1 else first_output.with_name(f'{first_output.stem}-{number}{first_output.suffix}')
        print(f'review {number} of {len(steps)}: step {step}, output {output}', flush=True)
        this = argparse.Namespace(**{**vars(args), 'level': plan['level'], 'step': step, 'output': str(output)})
        try:
            chain = tier_chain(repo, step, own, used, number, args.author)
            if not chain:
                raise RunError(f'no agent of step {step} is left that has not reviewed it or failed')
            found = review_command(repo, this, {**plan, 'step': step}, brief, chain, (head, begins, changes))[1]
        except RunError as error:
            found = {'answered': False, 'kind': 'subagent', 'agent': TIER_SUBAGENT, 'why': str(error)}
        if found['answered']:
            used.append(found['agent'])
            results.append(f"result {number}: {found['agent']} reviewed in {output}"
                           + (', not independent' if client_of(found['agent']) == args.author else '')
                           + (', weak fallback' if found['weak'] else ''))
            if found['agent'] == CODE_REVIEW:
                todo.append("next: check yourself what /code-review did not read: the brief's acceptance criteria and its "
                            'Already decided list' + (f'; and make the guard check: {GUARD_MUTATION}' if plan.get('guards') else ''))
            continue
        why = found.get('why') or f'no external agent of step {step} answered'
        if (found['kind'], found['agent']) == ('subagent', TIER_SUBAGENT):
            if stands_in:
                results.append(f'result {number}: no review: the subagent {TIER_SUBAGENT} already gives review {stands_in} '
                               f'and no other agent answered ({why}); say so with its findings')
                continue
            stands_in = number
        results.append(f"result {number}: the {found['kind']} {found['agent']} reviews ({why}){mark}")
        # review_command named the guard check already when it found the step's own subagent or skill.
        guard = ('' if not plan.get('guards') else '; it includes the guard check above' if 'why' not in found else
                 f'; it includes the guard check: {GUARD_MUTATION}')
        if found['kind'] == 'skill':
            todo.append(f"next: run the skill {found['agent']} in this session, never through a subagent: "
                        f"/{found['agent']} {effort + ' ' if effort else ''}"
                        + (span if begins[1] and not args.with_changes else '<the range of the brief>')
                        + " (never --fix or --comment); check the brief's acceptance criteria beside it and write the "
                          f'findings to {output} under a line with the skill, its effort, the range'
                        + (' and not independent' if mark else '') + guard)
        else:
            todo.append(f"next: run the subagent {found['agent']} {on_model(plan['model'])}{at_effort(effort)} on {span}, "
                        f'with the same brief; its report goes to {output}{guard}')
    if plan.get('verifier'):
        todo.append('next: once every review above has answered, ' + verifier_text(plan['verifier'], span))
    if todo and changes is not None:   # a later look at the working tree could show other changes than the reviews read
        patch = first_output.with_name(f'{first_output.stem}-changes.patch')
        atomic_bytes(patch, changes, 0o600)
        todo = [f'{line}; the uncommitted changes to review are the patch {patch}, not the working tree as it is then'
                for line in todo]
    print('\n'.join([*results, *(todo or ['next: nothing to run'])]))
    return USE_SUBAGENT if todo else 0


def tier_check(repo: Path, args: argparse.Namespace) -> int:
    """check --review --tier: who would give each review of the tier, without running an agent. Exit 1 when a review has
    neither a ready external agent nor a subagent or skill of its step: TIER_SUBAGENT would give it."""
    plan, steps = tier_plan(repo, args)
    used: list[str] = []
    ready_all = True
    for number, (step, own) in enumerate(steps, 1):
        config = load_config(repo, None, None, step, review=True)
        config['chain'] = tier_chain(repo, step, own, used, number)
        config = with_effort(config, [a for a in config['chain'] if not SESSION_RUN.fullmatch(a)], plan.get('effort'))
        lines, usable = review_check(repo, config)
        print(f"step {step}: {', then '.join(config['chain']) or 'no agent is left'}", *lines, sep='\n')
        ready = [entry for entry in config['chain'] if lines[-1].startswith(f'review uses {entry} ')]
        used += ready
        if not usable:
            ready_all = False
            print(f"review {number}: the subagent {TIER_SUBAGENT} reviews instead, {on_model(plan['model'])}, unless it "
                  'gives an earlier review of the tier')
    return 0 if ready_all else 1


def login_warning(repo: Path, config: dict[str, Any], now: datetime | None = None) -> str | None:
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
    now = now or datetime.now(UTC)
    if ends - now >= longest:
        return None
    return (f"warning: Claude Code's sign-in ends at {ends.astimezone().isoformat(timespec='minutes')}, before a run "
            f'could end (up to {duration(longest.total_seconds())}); run `claude auth login` first')


@contextlib.contextmanager
def stopped_by_sigterm() -> Iterator[None]:
    """SIGTERM ends the block as Ctrl-C does, so that its client is stopped and its copy removed."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def terminated(signum: int, frame: Any) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)   # a second one must not cut the clean-up short
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, terminated)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    begin = sub.add_parser('start', help='start a run; the task comes on stdin or from --task-file')
    begin.add_argument('--task-file')
    begin.add_argument('--name')
    begin.add_argument('--rounds', type=int)
    begin.add_argument('--with-changes', action='store_true')
    begin.add_argument('--ref')
    begin.add_argument('--effort', help='effort of both sides\' agents and the fallbacks for this run, OpenCode excepted (its '
                                        'effort is a model variant: --opencode-effort; default: the settings); with a '
                                        '--level that sets an effort it replaces that one, for a named OpenCode model too')
    for agent in AGENTS:
        begin.add_argument(f'--{agent}-effort', help=f'effort of {agent} for this run (overrides --effort)')
    fix = sub.add_parser('fixup-brief', help='print the skeleton of a fixup review brief (use with review --fixup --since)')
    fix.add_argument('--previous', required=True, help='the --output file of the earlier review')
    fix.add_argument('--since', required=True, metavar='REF', help='the reviewed head the fixup starts after')
    fix.add_argument('--ref', help='the fixup branch or commit (default HEAD)')
    fix.add_argument('--task', help='the task the fixup belongs to')
    fix.add_argument('--tier', help='the tier or check level line to show (e.g. "low", "level 2")')
    again = sub.add_parser('resume', help='continue a run from its last finished round')
    again.add_argument('run')
    show = sub.add_parser('status', help='where a run is (the newest without RUN)')
    show.add_argument('run', nargs='?')
    sub.add_parser('pending', help="list this project's runs that ended without final-result.md")
    sub.add_parser('clean', help='remove leftover worktrees of this project')
    form = sub.add_parser('final-check', help="check the form of a run's final-result.md before the plan is approved "
                                              '(the newest run without RUN): exit 1 with a line per problem')
    form.add_argument('run', nargs='?')
    ready = sub.add_parser('check', help='exit 0 when the full mode can run here')
    ready.add_argument('--review', action='store_true',
                       help=f'check a step for review instead (default {REVIEW_STEP}): exit 0 when an external agent is '
                            'ready or the chain reaches a subagent or a skill')
    one = sub.add_parser('review', help=f'one read-only answer of the first ready agent of a step (default {REVIEW_STEP}); '
                                        f'the brief comes on stdin or from --task-file; exit {USE_SUBAGENT}: run the '
                                        'subagent or the skill it names')
    one.add_argument('--output', required=True, help='the file the answer is written to')
    one.add_argument('--task-file')
    one.add_argument('--ref')
    one.add_argument('--with-changes', action='store_true')
    one.add_argument('--base', metavar='BRANCH',
                     help='the PR\'s base branch: the printed PR comment line names origin/BRANCH and the merge base')
    one.add_argument('--since', metavar='REF',
                     help='the commit the reviewed range starts after (a fixup\'s reviewed head, the commit before a queue '
                          'task), for the printed PR comment line and the usage record')
    one.add_argument('--author', choices=AGENTS,
                     help='the agent that wrote the work (/ap-parallel: claude); a review by it is marked not '
                          'independent')
    one.add_argument('--fixup', action='store_true',
                     help='review a fixup (needs --since) on the lighter step of config/check-levels.json')
    one.add_argument('--continue', dest='continues', metavar='FILE',
                     help='with --fixup and fixup.same_reviewer: the --output of the earlier review, whose session goes on')
    for command in (begin, one):  # noqa: F402 - shadows command() only here
        command.add_argument('--task', help='the task this checks, for the usage record (scripts/run_usage.py)')
        command.add_argument('--reason', help='why that level, for the usage record')
    for command in (ready, one):  # noqa: F402 - shadows command() only here
        command.add_argument('--tier', choices=TIERS,
                             help="the review tier of an /ap-parallel task or group (review_tiers of config/parallel.json), "
                                  'with --mode: every review of the tier, its step, level and subagent model; for check '
                                  'with --review')
        command.add_argument('--mode', choices=MODES, help="with --tier: /ap-parallel's default mode (group) or --queue")
    for command in (begin, ready, one):  # noqa: F402 - shadows command() only here
        command.add_argument('--level', choices=LEVELS,
                             help='the check level chosen for it (config/check-levels.json): sets the step, the effort and '
                                  'for start the rounds, unless given; also for the usage record')
        command.add_argument('--step', help=f'the step of {AGENTS_CONFIG} that names the agents and their fallbacks '
                                            f'(default {DEFAULT_STEP}, for review {REVIEW_STEP})')
        command.add_argument('--second', choices=SECONDS,
                             help="the agent against Claude Code, on a step of one agent (default: the step's agent)")
        command.add_argument('--fallback', type=fallback_list,
                             help='the agents that take over in this order, comma separated, or none; on a step of two '
                                  "sides, each side's (default: the step's fallbacks)")
        if command is not one:
            command.add_argument('--pair', type=pair_list, metavar='A,B',
                                 help=f"the agents of the two sides for this run, of {', '.join(AGENTS)} (each side "
                                      "keeps the step's fallbacks)")
    args = parser.parse_args(argv)
    repo = ROOT
    try:
        if args.command == 'fixup-brief':
            print(fixup_brief(repo, args))
            return 0
        if args.command == 'review':
            try:
                with stopped_by_sigterm():
                    return tier_review(repo, args) if args.tier or args.mode else review_command(repo, args)[0]
            except KeyboardInterrupt:
                print('cross-check: the review was interrupted', file=sys.stderr)
                return 130
        if args.command == 'check' and (args.tier or args.mode):
            if not args.review:
                raise RunError('--tier and --mode are for check --review')
            return tier_check(repo, args)
        if args.command == 'check':
            plan = level_plan(repo, args)
            args.step = plan.get('step', args.step)
        if args.command == 'check' and args.review:
            config = load_config(repo, args.second, args.fallback, args.step, review=True, pair=args.pair)
            config = with_effort(config, [a for a in config['chain'] if not SESSION_RUN.fullmatch(a)], plan.get('effort'))
            lines, usable = review_check(repo, config)
            print(f"step {config['step']}: {', then '.join(config['chain'])}", *lines, sep='\n')
            return 0 if usable else 1
        if args.command == 'check':
            problems = check(repo, args.second, args.fallback, args.step, args.pair)
            if problems:
                print('\n'.join(problems))
                return 1
            config = load_config(repo, args.second, args.fallback, args.step, pair=args.pair)
            config['rounds'] = plan.get('rounds', config['rounds'])
            config = with_effort(config, run_agents(config), plan.get('effort'))
            print('full mode: ready', f"rounds: {config['rounds']}", sep='\n')
            sides = sides_of(config)
            for side in sides:
                for agent in (side['agent'], *side['fallbacks']):
                    unready = client_problems(repo, agent)
                    state = f"; {'not ready: ' + '; '.join(unready) if unready else 'ready'}"
                    print(f"{'fallback ' if agent != side['agent'] else ''}{agent}: {NAMES[agent]}, model "
                          f"{config[agent]['model']}, effort {config[agent].get('effort') or 'default'}"
                          + (f", at most ${config['max_budget_usd']} per round"
                             if agent == 'claude' and config.get('max_budget_usd') is not None else '') + state)
                    if agent == 'opencode' and config[agent]['model'] == ar.AUTO_FREE:
                        free, failed = ar.opencode_models(config['env_allowlist'])
                        print(f'  free models: could not list them: {failed.summary()}' if failed else
                              f"  free models, in this order: {', '.join(free)}" if free else f'  {NO_FREE_MODEL}')
            moves = {move['side']: move for move in opening(repo, sides, triggers_of(config))[1]}
            for index, side in enumerate(sides):
                fallbacks = side['fallbacks']
                if index in moves:
                    print(f"start uses the fallback {moves[index]['to']} from round 0 in place of {side['agent']}")
                elif fallbacks:
                    print(f"fallback: {', then '.join(fallbacks)} take{'s' if len(fallbacks) == 1 else ''} over at once, "
                          f"in this order, if {side['agent']} {when_text(triggers_of(config))}")
            if 'claude' in run_agents(config):
                print("note: when Claude Code takes part, the session's final check is not independent of one side")
            print(f"step: {config['step']} of {AGENTS_CONFIG if (repo / AGENTS_CONFIG).is_file() else CONFIG}")
            # Claude Code's sign-in matters only when it may run.
            if 'claude' in run_agents(config) and (warning := login_warning(repo, config)):
                print(warning)
            return 0
        # resume, status, pending and clean take the agents of each run from its status.json, not from the current step.
        plan = level_plan(repo, args) if args.command == 'start' else {}
        config = load_config(repo, getattr(args, 'second', None), getattr(args, 'fallback', None),
                             plan.get('step', getattr(args, 'step', None)), settings_only=args.command != 'start',
                             pair=getattr(args, 'pair', None))
        if args.command == 'start':
            task = Path(args.task_file).read_text() if args.task_file else sys.stdin.read()
            # --effort leaves OpenCode out: its effort is a variant of its model (provider/model#variant), whose names
            # depend on the model, so only --opencode-effort sets one.
            efforts = {a: getattr(args, f'{a}_effort') or (args.effort if a != 'opencode' and a in run_agents(config)
                                                           else None) for a in AGENTS}
            # --effort replaces the level's for the whole run, --CLIENT-effort for that client. A named OpenCode model
            # would take the level's as its variant, so it takes --effort in its place; without a level's it stays out.
            if not args.effort:
                config = with_effort(config, [a for a in run_agents(config) if not efforts[a]], plan.get('effort'))
            elif (plan.get('effort') and not efforts['opencode'] and 'opencode' in run_agents(config)
                  and config['opencode']['model'] != ar.AUTO_FREE):
                efforts['opencode'] = args.effort
            status = start(repo, config, task, args.name, plan.get('rounds') if args.rounds is None else args.rounds,
                           args.with_changes, args.ref, efforts, check=check_fields(args),
                           guards=plan.get('guards', False))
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
        elif args.command == 'final-check':
            problems, summed = final_problems(find_run(repo, config, args.run))
            print('\n'.join([f'final-result: {problem}' for problem in problems] + [summed]))
            return int(bool(problems))
        elif args.command == 'pending':
            unfinished = pending(repo, config)
            print('\n'.join(map(pending_line, unfinished)) or 'no finished run without final-result.md')
            return 0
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
