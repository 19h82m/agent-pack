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
falling back along its chain; a `subagent:NAME` entry ends the chain with exit 3, for the session to run that subagent.

resume RUN continues from the last finished round, status [RUN] shows where a run is, pending lists this project's runs
that ended without final-result.md, clean removes leftover worktrees and check says whether the full mode can run here
(exit 0) or why not."""
import argparse
import contextlib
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
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import agent_runners as ar
from redact import redact
from sync_backups import atomic_bytes, private_dirs

ROOT = Path(__file__).resolve().parents[1]
CONFIG = 'config/cross-check.json'
# Which agent each step uses and its fallbacks; without it they come from CONFIG (derived_agents).
AGENTS_CONFIG = 'config/agents.json'
TEMPLATES = ROOT / 'templates/cross-check'
AGENTS = ('claude', 'codex', 'antigravity', 'opencode')
# The external agents: the agent of a step of one agent (against Claude Code), its fallbacks and review's chain.
SECONDS = AGENTS[1:]
# The agents started in an empty folder outside the worktree, which they read by absolute paths.
APART = ('antigravity', 'opencode')
PREFIX = {'claude': 'C', 'codex': 'X', 'antigravity': 'A', 'opencode': 'O'}
NAMES = {'claude': 'Claude Code', 'codex': 'Codex', 'antigravity': 'Antigravity', 'opencode': 'OpenCode'}
# Why a side may pass to its next fallback: a usage limit, a client that cannot run here (not installed, not
# logged in, too old), a sign-in error, a model the account does not offer, a timeout. Without config/agents.json only
# the first two, as before it existed.
TRIGGERS = ('limit', 'not_ready', 'auth', 'model', 'timeout')
LEGACY_TRIGGERS = ('limit', 'not_ready')
# The trigger of each error of agent_runners.run.
TRIGGER_OF = {'limit': 'limit', 'missing_cli': 'not_ready', 'auth': 'auth', 'model': 'model', 'timeout': 'timeout'}
WHY = {'limit': 'hit its usage limit', 'not_ready': 'could not run here', 'auth': 'was not signed in',
       'model': 'refused its model', 'timeout': 'timed out'}
WHEN = {'limit': 'hits its usage limit', 'not_ready': 'cannot run', 'auth': 'is not signed in',
        'model': 'refuses its model', 'timeout': 'times out'}
# The steps of config/agents.json the pack's commands use. Projects may add their own; cross-check runs (start, check)
# take only external agents, review also ends in a subagent of the session.
DEFAULT_STEP = 'cross-check.second'
REVIEW_STEP = 'queue.task-review'
STEPS = (DEFAULT_STEP, 'parallel.review', 'queue.held-review', REVIEW_STEP)
# The steps the pack's commands run `review` on.
REVIEW_STEPS = ('parallel.review', 'parallel.review-2', REVIEW_STEP)
SUBAGENT = re.compile(r'subagent:[a-z0-9][a-z0-9-]*')
STEP_NAME = re.compile(r'[a-z0-9][a-z0-9.-]*')
# The worktree of a review (review_name): its time, the pid and the start time of its process, the thread.
REVIEW_NAME = re.compile(r'review-\d{8}-\d{6}-(\d+)-(\d+)-\d+')
# review's exit code when the chain reached a subagent: the session runs it.
USE_SUBAGENT = 3
# How much of the file list Antigravity gets, which can neither search nor list.
FILES_LIMIT = 60_000
# The kinds of tokens Claude Code reports, by the key in its JSON usage; Codex's are counted alike in run_usage.
TOKEN_KINDS = {'input_tokens': 'input_tokens', 'cache_read_tokens': 'cache_read_input_tokens',
               'cache_write_tokens': 'cache_creation_input_tokens', 'output_tokens': 'output_tokens'}
# The usage counts a client reports as the totals of the whole session, not of one run, when a run continues a session:
# Claude Code's total_cost_usd (its usage is the run's own), Codex's turn.completed usage (its session file shows the
# run's own as last_token_usage) and agy's result usage (num_turns counts the earlier turns too). Seen with Claude Code
# 2.1.337, Codex 0.172 and agy 1.5.25; OpenCode's step_finish events are the run's own.
CUMULATIVE = {'claude': ('cost_usd',),
              'codex': ('tokens', 'input_tokens', 'cache_read_tokens', 'cache_write_tokens', 'output_tokens'),
              'antigravity': ('tokens', 'input_tokens', 'cache_read_tokens', 'output_tokens')}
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
NO_FREE_MODEL = 'no free model available (opencode models lists none)'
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
    """The two agents a run with these settings (or a run's status) starts with, one per side."""
    return tuple(side['agent'] for side in sides_of(config))


def sides_of(found):
    """The two sides of a run's settings or status as the run started, each {'agent', 'fallbacks'}: `sides`, else (a
    step of the old form, and runs written before sides) Claude Code without fallbacks and the second agent with its
    fallbacks."""
    if isinstance(found.get('sides'), list):
        return [{'agent': side['agent'], 'fallbacks': list(side.get('fallbacks') or [])} for side in found['sides']]
    moves = [move for move in switches(found) if move['side'] == 1]
    second = moves[0]['from'] if moves else found.get('second') or agents_of(found)[1]
    return [{'agent': 'claude', 'fallbacks': []}, {'agent': second, 'fallbacks': fallbacks_of(found)}]


def run_agents(found):
    """Every agent a run may use: each side's agent and fallbacks, and each agent that took part."""
    named = [agent for side in sides_of(found) for agent in (side['agent'], *side['fallbacks'])]
    return tuple(dict.fromkeys((*named, *(members(found) if 'agents' in found else ()))))


def fallbacks_of(config):
    """The ordered fallbacks of these settings (or a run's status): `fallbacks`, else the one `fallback` of settings and
    runs from before the chain."""
    if 'fallbacks' in config:
        return list(config['fallbacks'] or [])
    return [config['fallback']] if config.get('fallback') else []


def triggers_of(config):
    """When a side passes to its next fallback (`fallback_on` of the settings or a run's status)."""
    return list(config['fallback_on']) if isinstance(config.get('fallback_on'), list) else list(LEGACY_TRIGGERS)


def agents_of(status):
    """The agents of a run's two sides now; a run from before the choice had Claude Code and Codex. After a fallback
    took over a side, that fallback stands for it."""
    return tuple(status.get('agents') or ('claude', 'codex'))


def switches(status):
    """Each time a fallback took over a side (its index in `side`), in order; a run from before the sides only switched
    the agent next to Claude Code (side 1), and one from before the chain kept one switch as an object."""
    found = status.get('switch')
    found = list(found) if isinstance(found, list) else [found] if isinstance(found, dict) else []
    return [{'side': 1, **move} for move in found]


def chain_of(status, side=1):
    """The agent a side of a run started with and its fallbacks, in order."""
    found = sides_of(status)[side]
    return list(dict.fromkeys((found['agent'], *found['fallbacks'])))


def fallbacks_left(status, side=1):
    """The fallbacks that may still take over a side of a run, in order: never an agent that took part already, also
    on the other side."""
    chain, now = chain_of(status, side), agents_of(status)[side]
    return [name for name in chain[chain.index(now) + 1:] if name not in members(status)] if now in chain else []


def played(status, side):
    """The agents that answered for a side of a run, in order: the one it started with and each fallback that took
    over."""
    return tuple(dict.fromkeys((sides_of(status)[side]['agent'],
                                *(move['to'] for move in switches(status) if move['side'] == side),
                                agents_of(status)[side])))


def members(status):
    """Every agent that took part in a run, side by side."""
    return tuple(dict.fromkeys(agent for side in range(len(agents_of(status))) for agent in played(status, side)))


def agent_at(status, side, round_no):
    """The agent that answered for a side in a round: the one a later switch of that side replaced, else the side's
    agent now."""
    for move in switches(status):
        if move['side'] == side and round_no < move['round']:
            return move['from']
    return agents_of(status)[side]


def read_json(repo, name):
    try:
        return json.loads((repo / name).read_text())
    except ValueError as error:
        raise RunError(f'{name}: {error}') from error


def derived_agents(config):
    """config/agents.json as config/cross-check.json alone says it, for a project without the former: the second agent
    and its one fallback for every step that runs cross-check, the old triggers, and the ap-reviewer subagent for the
    queue's task review."""
    first = {'agent': config.get('second') or 'codex', 'fallbacks': [config['fallback']] if config.get('fallback') else []}
    return {'clients': {name: config[name] for name in AGENTS if isinstance(config.get(name), dict)},
            'fallback_on': list(LEGACY_TRIGGERS),
            'steps': {DEFAULT_STEP: first, 'parallel.review': {'inherit': DEFAULT_STEP},
                      'queue.held-review': {'inherit': DEFAULT_STEP},
                      REVIEW_STEP: {'agent': 'subagent:ap-reviewer', 'fallbacks': []}}}


def agents_errors(agents):
    """What is wrong with the shape of config/agents.json; models and efforts are checked with the run's settings."""
    if not isinstance(agents, dict):
        return ['it is a JSON object']
    errors = []
    clients = agents.get('clients', {})
    if not isinstance(clients, dict) or any(name not in AGENTS or not isinstance(section, dict)
                                            for name, section in clients.items()):
        errors.append(f'clients maps {", ".join(AGENTS)} to their model and effort')
    triggers = agents.get('fallback_on', list(TRIGGERS))
    if not isinstance(triggers, list) or any(t not in TRIGGERS for t in triggers):
        errors.append(f'fallback_on is a list of {", ".join(TRIGGERS)}')
    steps = agents.get('steps')
    if not isinstance(steps, dict) or not steps:
        return [*errors, 'steps maps a step name to {"agent", "fallbacks"}, {"sides"} or {"inherit"}']
    for name, step in steps.items():
        if not STEP_NAME.fullmatch(str(name)) or not isinstance(step, dict):
            errors.append(f'steps.{name}: a step is {{"agent", "fallbacks"}}, {{"sides"}} or {{"inherit": STEP}}')
        elif 'inherit' in step:
            if set(step) != {'inherit'} or not isinstance(step['inherit'], str) or step['inherit'] not in steps:
                errors.append(f'steps.{name}.inherit names another step, alone')
        elif 'sides' in step:
            errors += sides_errors(name, step)
        elif not isinstance(step.get('fallbacks', []), list) or set(step) - {'agent', 'fallbacks'}:
            errors.append(f'steps.{name}: "fallbacks" is a list')
        else:
            chain = [step.get('agent'), *(step.get('fallbacks') or [])]
            if any(entry not in SECONDS and not (isinstance(entry, str) and SUBAGENT.fullmatch(entry)) for entry in chain):
                errors.append(f'steps.{name}: each agent is {", ".join(SECONDS)} or subagent:NAME')
            elif len(set(chain)) != len(chain):
                errors.append(f'steps.{name}: an agent comes once')
            elif any(SUBAGENT.fullmatch(entry) for entry in chain[:-1]):
                errors.append(f'steps.{name}: a subagent can only be the last entry')
    if not errors:
        for name in steps:
            try:
                step_chain(agents, name)
            except RunError as error:
                errors.append(str(error))
    if not errors:
        # The pack's commands run `review` on these steps, which needs one agent: a step that inherits a step of two
        # sides would refuse every review.
        errors += [f'steps.{name}: review runs it, so it is {{"agent", "fallbacks"}}, not two sides (directly or '
                   'through inherit)' for name in REVIEW_STEPS if name in steps and 'sides' in step_of(agents, name)]
    return errors


def sides_errors(name, step):
    """What is wrong with a step of two sides: each side one agent and its fallbacks, any of the four agents, an agent
    once in a side, the two sides' agents different."""
    sides = step.get('sides')
    if (set(step) != {'sides'} or not isinstance(sides, list) or len(sides) != 2
            or any(not isinstance(side, dict) or set(side) - {'agent', 'fallbacks'}
                   or not isinstance(side.get('fallbacks', []), list) for side in sides)):
        return [f'steps.{name}.sides is a list of two {{"agent", "fallbacks"}}, alone']
    for side in sides:
        chain = [side.get('agent'), *(side.get('fallbacks') or [])]
        if any(isinstance(entry, str) and SUBAGENT.fullmatch(entry) for entry in chain):
            return [f'steps.{name}.sides: no subagent; a side is {", ".join(AGENTS)}']
        if any(entry not in AGENTS for entry in chain):
            return [f'steps.{name}.sides: each agent is {", ".join(AGENTS)}']
        if len(set(chain)) != len(chain):
            return [f'steps.{name}.sides: an agent comes once in a side']
    if sides[0]['agent'] == sides[1]['agent']:
        return [f'steps.{name}.sides: the two sides have different agents']
    return []


def step_of(agents, step):
    """A step of config/agents.json as it applies: {"agent", "fallbacks"} or {"sides"}; an "inherit" step takes
    another's."""
    seen = []
    while True:
        found = (agents.get('steps') or {}).get(step)
        if not isinstance(found, dict):
            raise RunError(f'{AGENTS_CONFIG}: no step {step}' + (f" (from {' → '.join(seen)})" if seen else ''))
        if step in seen:
            raise RunError(f"steps.{seen[0]}: inherit goes round in a circle ({' → '.join([*seen, step])})")
        seen.append(step)
        if 'inherit' not in found:
            return found
        step = found['inherit']


def step_chain(agents, step):
    """The agents of a step of one agent in order: its agent, then its fallbacks."""
    found = step_of(agents, step)
    return [found.get('agent'), *(found.get('fallbacks') or [])]


def load_agents(repo, config):
    """config/agents.json, or what config/cross-check.json alone says when it is absent; with the source's name."""
    if not (repo / AGENTS_CONFIG).is_file():
        return derived_agents(config), CONFIG
    agents = read_json(repo, AGENTS_CONFIG)
    errors = agents_errors(agents)
    if errors:
        raise RunError(f'{AGENTS_CONFIG}: ' + '; '.join(errors))
    return agents, AGENTS_CONFIG


def load_config(repo, second=None, fallback=None, step=None, review=False, settings_only=False, pair=None):
    """The project's settings: config/cross-check.json, with the clients, the step's agents (`sides` for a run; for a
    step of one agent also `second`, `fallbacks` and `chain`) and `fallback_on` of config/agents.json, else as
    derived_agents(). A step of one agent runs it against Claude Code, which has no fallbacks. second and fallback (a
    comma list of agents, or 'none') replace the step's external agents for one run; a --second that is one of the
    fallbacks leaves that one out, and a `subagent:` entry of the step stays last. On a step of two sides fallback
    replaces each side's fallbacks, and second is refused. pair (two agents) replaces the agents of both sides for one
    run; each side keeps its fallbacks. A side's fallbacks never name its own agent or the other side's. review: the
    step may end in a subagent (or be one), whose entry stays in `chain` only; a step of two sides is refused.
    settings_only (resume, status, clean): config/cross-check.json alone, without the agents, which a run keeps in its
    status.json."""
    path = repo / CONFIG
    if not path.is_file():
        raise RunError(f'{CONFIG} is missing; copy templates/cross-check.json there')
    config = read_json(repo, CONFIG)
    if not isinstance(config, dict):
        raise RunError(f'{CONFIG}: it is a JSON object')
    if settings_only:
        errors = config_errors(config, agents=False)
        if errors:
            raise RunError(f'{CONFIG}: ' + '; '.join(errors))
        return config
    agents, source = load_agents(repo, config)
    step = step or (REVIEW_STEP if review else DEFAULT_STEP)
    if review and pair:
        raise RunError('--pair names the agents of a cross-check run; review takes a step of one agent')
    if pair and second:
        raise RunError('--second and --pair: name the agents with one of them')
    found = step_of(agents, step)
    if 'sides' in found:
        if review:
            raise RunError(f'{source}: step {step} has two sides; review takes a step with one agent and its '
                           f'fallbacks, such as {REVIEW_STEP}')
        if second:
            raise RunError(f'--second: step {step} has two sides; use --pair A,B')
        sides = [{'agent': side['agent'], 'fallbacks': list(side.get('fallbacks') or [])} for side in found['sides']]
        if pair:
            sides = [{**side, 'agent': agent} for side, agent in zip(sides, pair, strict=True)]
        if fallback:
            for side in sides:
                side['fallbacks'] = [] if fallback == 'none' else [f.strip() for f in fallback.split(',') if f.strip()]
        config.update({name: section for name, section in (agents.get('clients') or {}).items()},
                      step=step, fallback_on=agents.get('fallback_on', list(TRIGGERS)), second=None, fallbacks=[],
                      sides=apart(sides))
        errors = config_errors(config)
        if errors:
            raise RunError(f'{CONFIG}: ' + '; '.join(errors))
        return config
    chain = step_chain(agents, step)
    # The command line changes the external agents only; the session's subagent stays the last resort.
    subagents = [entry for entry in chain if isinstance(entry, str) and SUBAGENT.fullmatch(entry)]
    chain = [entry for entry in chain if entry not in subagents]
    if second:
        chain = [second, *(entry for entry in chain[1:] if entry != second)]
    if fallback:
        chain = [*chain[:1], *([] if fallback == 'none' else [f.strip() for f in fallback.split(',') if f.strip()])]
    chain += subagents
    external = [entry for entry in chain if entry in SECONDS or not (isinstance(entry, str) and SUBAGENT.fullmatch(entry))]
    if not review and len(external) < len(chain):
        raise RunError(f'{source}: step {step} names {", ".join(sorted(set(chain) - set(external)))}; a cross-check '
                       f'run takes {", ".join(SECONDS)} only')
    config.update({name: section for name, section in (agents.get('clients') or {}).items()},
                  step=step, chain=chain, fallback_on=agents.get('fallback_on', list(TRIGGERS)),
                  second=external[0] if external and chain[0] == external[0] else None, fallbacks=external[1:])
    if config['second'] is None:
        config['fallbacks'] = []
    if not review:
        config['sides'] = [{'agent': 'claude', 'fallbacks': []}, {'agent': config['second'], 'fallbacks': config['fallbacks']}]
        if pair:
            config['sides'] = apart([{'agent': pair[0], 'fallbacks': []},
                                     {'agent': pair[1], 'fallbacks': config['fallbacks']}])
    errors = config_errors(config, review=review)
    if errors:
        raise RunError(f'{CONFIG}: ' + '; '.join(errors))
    return config


def apart(sides):
    """The sides with each side's fallbacks without its own agent and the other side's."""
    agents = [side['agent'] for side in sides]
    return [{'agent': side['agent'], 'fallbacks': [name for name in dict.fromkeys(side['fallbacks']) if name not in agents]}
            for side in sides]


def agent_errors(config, review=False):
    """What is wrong with the agents of the settings: the sides (or the second agent and its fallbacks), when
    fallbacks take over and the sections of the agents that take part."""
    errors = []
    if config.get('second') not in (None, *SECONDS):
        errors.append(f'second is {" or ".join(SECONDS)}')
    fallbacks = fallbacks_of(config)
    if (any(name not in SECONDS for name in fallbacks) or len(set(fallbacks)) != len(fallbacks)
            or (config.get('second') or 'codex') in fallbacks):
        errors.append(f'fallback is {", ".join(SECONDS)} other than the second agent, each once, or none')
    if not isinstance(config.get('fallback_on', []), list) or any(t not in TRIGGERS for t in config.get('fallback_on', [])):
        errors.append(f'fallback_on is a list of {", ".join(TRIGGERS)}')
    if config.get('sides') and (len(config['sides']) != 2 or any(a not in AGENTS for a in run_agents(config))
                                or pair(config)[0] == pair(config)[1]):
        errors.append(f'the two sides are different agents of {", ".join(AGENTS)}')
    taking_part = (run_agents(config) if not review else [*pair(config), *fallbacks] if config.get('second')
                   else ['claude'])
    for name in (n for n in taking_part if n in AGENTS):
        section = config.get(name)
        if not isinstance(section, dict) or not isinstance(section.get('model'), str) or not section['model'].strip():
            errors.append(f'{name}.model must name one model (no list, no default)')
            continue
        if (why := ar.effort_error(name, section['model'], section.get('effort'))):
            errors.append(f'{name}.effort: {why}')
    return errors


def config_errors(config, review=False, agents=True):
    """What is wrong with the settings; agents False leaves out the agents, their sections and when fallbacks take over."""
    errors = []
    rounds = config.get('rounds')
    if not isinstance(rounds, int) or isinstance(rounds, bool) or rounds < 0:
        errors.append('rounds is a whole number from 0')
    if agents:
        errors += agent_errors(config, review)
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
    if not isinstance(config.get('reuse_sessions', True), bool):
        errors.append('reuse_sessions is true or false')
    if not isinstance(config.get('extra_read_dirs', []), list):
        errors.append('extra_read_dirs is a list of folders')
    if not isinstance(config.get('env_allowlist'), list):
        errors.append('env_allowlist is a list of variable names')
    return errors


def when_text(triggers):
    """When a fallback takes over, in words: "hits its usage limit or cannot run"."""
    said = [WHEN[t] for t in TRIGGERS if t in triggers]
    return ', '.join(said[:-1]) + f' or {said[-1]}' if len(said) > 1 else said[0] if said else 'never'


def client_problems(repo, name):
    """Why a client cannot run here (not installed, not logged in, too old), or [] when it can; what check asks.
    OpenCode's free models need no login, so a missing credential does not count for it."""
    import check_clients
    found = check_clients.readiness(name, repo)
    if not found['installed']:
        return [f'{name} is not installed or not on PATH']
    if found['logged_in'] is False and name != 'opencode':
        return [f'{name} is not logged in']
    if name in APART and (why := check_clients.too_old(name, found['version'])):
        return [f"{why} (found {found['version'] or 'none'})"]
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


def review_name(now=None):
    """The worktree name of one review: its time, the pid and start time of the process that runs it (so that clean
    leaves the worktree of a live review, as of a live run) and the thread."""
    pid = os.getpid()
    return (f"review-{(now or datetime.now()).strftime('%Y%m%d-%H%M%S')}-{pid}-{process_started(pid) or 0}-"
            f"{threading.get_ident() % 10000}")


def clean(repo, config):
    """Remove the worktrees of runs and reviews that no process runs any more; a live one's worktree stays."""
    base, reports = worktrees_dir(repo, config), reports_dir(repo, config)
    removed = []
    for path in listed_worktrees(repo):
        if path.parent.resolve() == base.resolve():
            status_file = reports / path.name / 'status.json'
            if status_file.is_file() and alive(read_status(status_file.parent)):
                continue
            found = REVIEW_NAME.fullmatch(path.name)
            if found and alive({'status': 'running', 'pid': int(found[1]), 'pid_started': int(found[2]) or None}):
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
        runs = private_dirs(Path(os.environ.get('FLEET_HOME') or Path.home() / '.claude-fleet') / 'runs')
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
    """When a process started: clock ticks since boot on Linux (/proc/PID/stat field 22), or Unix timestamp from
    `ps -o lstart=` on macOS/BSD, or None where neither can be read.
    A pid alone can name another process once the run's process is gone, for example after a reboot."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    try:
        # The command name (field 2) may hold spaces and parentheses, so the fields after it start at its last ")".
        return int(Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        pass
    ps_bin = '/bin/ps' if Path('/bin/ps').is_file() else 'ps'
    try:
        done = subprocess.run([ps_bin, '-p', str(pid), '-o', 'lstart='], capture_output=True, text=True,
                              env={**os.environ, 'LC_ALL': 'C'}, timeout=5)
        text = ' '.join(done.stdout.split())
        if done.returncode == 0 and text:
            return int(datetime.strptime(text, '%a %b %d %H:%M:%S %Y').timestamp())
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def alive(status):
    """Whether a process still runs this run (its pid in status.json, on this machine, started when status.json says)."""
    pid = status.get('pid')
    # A damaged status.json may hold a bool, 0 or a negative pid (a process group to kill(2)) or one past the C int.
    if status.get('status') not in ('starting', 'running') or type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError):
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


def access(worktree, agent='antigravity'):
    """What an agent started outside the worktree must know to read it: Antigravity has only read_file, OpenCode also
    searches and lists, both by absolute paths."""
    if agent == 'opencode':
        return (f'\n\nYou start outside that folder: give its absolute path, {worktree}, or a path under it to every read, '
                'list, glob and grep. Anything outside it is refused, and so is every other tool. Cite paths relative to '
                'it. Read its AGENTS.md first.')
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


def takeover(status, side, agent, round_no):
    """What a cross round's prompt says after a fallback took over a side in an earlier round, or ''. The IDs stay as
    they were given: each replaced agent's keep their prefix, a fallback numbers its own with its own."""
    moves = [move for move in switches(status) if move['round'] >= 1]
    if not moves or round_no < 1:
        return ''
    text = ''
    for move in moves:
        old, new = move['from'], move['to']
        text += (f"\n\nIn round {move['round']} {NAMES[new]} took over from {NAMES[old]}, which "
                 f"{WHY.get(move.get('on'), WHY['limit'])}. {NAMES[old]}'s points keep their IDs ({PREFIX[old]}-NN) and "
                 f'{NAMES[new]}\'s own are {PREFIX[new]}-NN; refer to every point by the ID it was given.')
    previous = agent_at(status, side, round_no - 1)
    if previous != agent:
        text += (f' The answer under <your-previous-answer> is your side\'s previous answer, written by {NAMES[previous]}: '
                 f'check it like your own, keep its IDs as given and number points you add {PREFIX[agent]}-NN, from '
                 f'{PREFIX[agent]}-01 unless you used that prefix already.')
    return text


def resumed_template(template):
    """round-n.md for an agent that continues its own session: the task, the round-0 instructions and its own previous
    answer are in that session already, so only the round's instructions and the other agent's answer are sent."""
    template = re.sub(r'\n*<task>\n\{\{TASK\}\}\n</task>\n*', '\n\n', template)
    template = re.sub(r'<your-previous-answer>\n\{\{OWN\}\}\n</your-previous-answer>\n*', '', template)
    return (template.replace('the task below', 'the task you got earlier in this session')
            .replace('The task and both answers below are', 'The task and the answers are'))


def prompt(folder, status, config, side, agent, round_no, worktree, resumed=False):
    """The prompt of one agent's run for a side in a round. resumed: the agent continues its own session of an earlier
    round, so the prompt leaves out what that session holds (the task, its own previous answer, the file list)."""
    agents = agents_of(status)
    # Each side checks the other side's previous answer, whichever agent wrote it.
    other = agent_at(status, 1 - side, round_no - 1) if round_no else agents[1 - side]
    apart = agent in APART
    language = config.get('language') or 'English'
    values = {
        'AGENT': NAMES[agent], 'OTHER': NAMES[other], 'PAIR': ' and '.join(NAMES[a] for a in agents),
        'FOLDER': f'The folder {worktree}' if apart else 'Your working folder',
        'ACCESS': (f'\n\nRead {worktree} by absolute paths, as before.' if resumed else access(worktree, agent)) if apart
                  else '',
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
        template = resumed_template(template) if resumed else template
        values['OWN'] = (folder / result_name(round_no - 1, agent_at(status, side, round_no - 1))).read_text()
        values['OTHER_RESULT'] = (folder / result_name(round_no - 1, other)).read_text()
        values['TAKEOVER'] = takeover(status, side, agent, round_no)
    return fill(template, values)


def fill(template, values):
    for key, value in values.items():
        template = template.replace('{{' + key + '}}', value)
    return template


# Agent runs


def command(repo, config, agent, worktree, output, prompt_file=None, session=None, keep=False, model=None):
    """The argument list of one read-only run of agent on worktree; session: continue that session of the agent, with
    the same restrictions; keep: save a new session, so later rounds can continue it (Codex's --ephemeral otherwise);
    model: in place of the settings' one (the free model OpenCode's auto-free tries)."""
    section = {**config[agent], **({'model': model} if model else {})}
    if agent == 'claude':
        extra = []
        for item in config.get('extra_read_dirs') or []:
            path = Path(item).expanduser()
            path = path if path.is_absolute() else repo / path
            if path.is_dir():
                extra += ['--add-dir', str(path.resolve())]
        budget = config.get('max_budget_usd')
        return (ar.claude_intake(section['model'], section.get('effort'), output='json', session=session) + extra
                + ['--tools', CLAUDE_TOOLS, '--strict-mcp-config'] + (['--max-budget-usd', str(budget)] if budget is not None else []))
    if agent == 'antigravity':
        return ar.antigravity_exec(worktree, model=section['model'], effort=section.get('effort'), session=session)
    if agent == 'opencode':
        return ar.opencode_exec(prompt_file, model=section['model'], effort=section.get('effort'), session=session)
    return ar.codex_exec(worktree, output, model=section['model'], effort=section.get('effort'), session=session,
                         keep=keep)


def free_order(models, state):
    """The free models an OpenCode run tries, in order: without a state all of them; with a round's state (free_state of
    launch) those that did not refuse their model earlier in the round, from the one whose limit the round waited for."""
    left = [model for model in models if model not in (state or {}).get('refused', ())]
    start = left.index(state['next']) if state and state.get('next') in left else 0
    return left[start:] + left[:start]


def launch(repo, config, agent, worktree, text, log, on_start=None, session=None, keep=False, free_state=None,
           stopped=None):
    """One read-only run of agent on worktree with the prompt text: (result, answer, usage, files the run changed). An
    agent of APART starts in a new empty folder, never in the worktree; the worktree's files are compared before and
    after its run, since it is not sandboxed. OpenCode with auto-free tries the free models (free_order(), free_state
    kept by the caller across one round's runs), continuing the session an earlier model of the run started; when
    every one failed and some hit a limit, the result is the limit that resets first. stopped(): checked before each
    start; RunError when it says so."""
    before = tree_state(worktree) if agent in APART else None
    scratch = Path(tempfile.mkdtemp(prefix='cross-check-'))
    output = scratch / 'final.md'
    cwd, stdin, extra, prompt_file = worktree, text, None, None
    try:
        if agent in APART:
            cwd = scratch / 'start'
            cwd.mkdir()
        if agent == 'antigravity':
            stdin = ar.antigravity_message(text)
            (cwd / '.agents/agents').mkdir(parents=True)
            (cwd / f'.agents/agents/{ar.ANTIGRAVITY_AGENT}.md').write_text(ar.ANTIGRAVITY_AGENT_FILE)
        elif agent == 'opencode':
            prompt_file, stdin = cwd / 'prompt.md', None
            prompt_file.write_text(text)
            (scratch / 'config').mkdir()
            extra = ar.opencode_env(worktree, scratch / 'config')
        # OpenCode's auto-free: the free models in their order, the next one after a refused model or a limit.
        free = agent == 'opencode' and config[agent]['model'] == ar.AUTO_FREE
        models, result, skipped, used, limited = [None], None, [], None, []
        if free:
            listed, result = ar.opencode_models(config['env_allowlist'])
            models = free_order(listed, free_state)
            if result is None and not models:
                result = ar.Result(['opencode', 'models'], None, 'model', '', NO_FREE_MODEL if not listed else
                                   'no free model left: each one refused its model in this round')
            if result is not None:
                result.skipped, result.log = skipped, str(log)
                atomic_bytes(Path(log), (f'$ opencode models --standalone\nexit: {result.code}  error: {result.error}\n'
                                         f'--- stdout ---\n{redact(result.stdout)}\n--- stderr ---\n'
                                         f'{redact(result.stderr)}\n').encode(), 0o600)
                used = run_usage(result, 0)
        for index, model in enumerate(models):
            if stopped and stopped():
                raise RunError(f'{agent}: stopped')
            argv = command(repo, config, agent, worktree, output, prompt_file, session, keep, model)
            begun = time.monotonic()
            result = ar.run(argv, cwd=cwd, env_allowlist=config['env_allowlist'], timeout=config['timeout_seconds'],
                            log_path=Path(log).with_name(f'{Path(log).stem}-free{index}.log') if index else log,
                            stdin_text=stdin, on_start=on_start, env_extra=extra)
            used = combine(used, run_usage(result, time.monotonic() - begun))
            if not free or TRIGGER_OF.get(result.error) not in ('limit', 'model'):
                result.model, result.skipped = model, skipped
                break
            result.model, result.skipped = model, skipped
            skipped.append({'model': model, 'why': result.summary()})
            if result.error == 'limit':
                limited.append(result)
            elif free_state is not None:
                free_state.setdefault('refused', []).append(model)
            if keep and not session:
                # The next free model continues the session this one started, so the round keeps one session.
                session = ar.session_id('opencode', result.stdout)
        else:
            if limited:
                # Every free model failed: the run waits for the earliest reset of a limited one and starts there.
                result = min(limited, key=lambda found: ar.LIMIT_WAIT if found.reset is None else found.reset)
                if free_state is not None:
                    free_state['next'] = result.model
        answer = (output.read_text() if agent == 'codex' and output.is_file() else
                  str(ar.antigravity_result(result.stdout).get('response') or '') if agent == 'antigravity' else
                  ar.opencode_text(result.stdout) if agent == 'opencode' else claude_answer(result.stdout))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    after = tree_state(worktree) if before is not None else None
    changed = sorted(name for name in {*before, *after} if before.get(name) != after.get(name)) if after != before else []
    return result, answer, used, changed


def changed_text(changed):
    return ', '.join(changed[:10]) + (f' and {len(changed) - 10} more' if len(changed) > 10 else '')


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

    def take_over(self, side, agent, round_no, result, trigger):
        """The next ready fallback after agent in its side's chain, in place of agent whose run ended on trigger,
        recorded in the status; None for a trigger not in fallback_on, or when no fallback is left or ready (then a
        limit waits and another error fails the run, as without one). An agent never comes back and never takes the
        other side's place: one that took part in the run, on either side, is skipped."""
        chain = chain_of(self.status, side)
        if trigger not in triggers_of(self.status) or agent not in chain:
            return None
        used, skipped = members(self.status), []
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

    def session_of(self, agent, round_no, worktree):
        """The session agent continues in this round, or None for a new one: with reuse_sessions, from round 1 on, the
        one it recorded in an earlier round of this run. A fallback that just took over has none. OpenCode makes a new,
        empty session under an id it does not know, so its session is looked up first."""
        session = (self.status.get('sessions') or {}).get(agent) if self.status.get('reuse_sessions') and round_no else None
        if session and agent == 'opencode' and ar.opencode_session_missing(session, worktree,
                                                                           self.config['env_allowlist']):
            self.fresh(agent, round_no, f'opencode has no session {session} any more')
            return None
        return session

    def free_model(self, round_no, result):
        """Record which free model an OpenCode run with auto-free answered with (None when none did) and the ones it
        skipped, with why."""
        with self.lock:
            self.status.setdefault('free_models', []).append({
                'round': round_no, 'model': None if result.error else result.model,
                'skipped': [dict(entry) for entry in result.skipped]})
            write_status(self.folder, self.status)

    def fresh(self, agent, round_no, why):
        """Record that agent's session could not be continued in this round, which then starts a new one."""
        with self.lock:
            self.status.setdefault('session_fallback', []).append({'agent': agent, 'round': round_no, 'why': why})
            self.status.get('sessions', {}).pop(agent, None)
            self.status.get('session_usage', {}).pop(agent, None)
            write_status(self.folder, self.status)

    def baseline(self, agent, session):
        """The session totals the last answered run of agent's session reported, which a run that continues it takes
        off its own (CUMULATIVE); None for a new session."""
        return ((self.status.get('session_usage') or {}).get(agent) or None) if session else None

    @staticmethod
    def own_usage(agent, spent, baseline, answered):
        """What one run used by itself, and the session totals the next run of its session takes off (or None). The
        counts of CUMULATIVE are the session's totals so far: a run that answered in a continued session gets its
        baseline taken off. A failed run counts what it reported as it is, never takes anything off and leaves the
        baseline alone: agy reports a failed turn with zero usage and its conversation id."""
        counted = CUMULATIVE.get(agent, ())
        if not answered:
            return spent, None
        totals = {key: spent[key] for key in counted if spent.get(key) is not None} or None
        return {**spent, **{key: round(spent[key] - baseline[key], 6) for key in counted if baseline
                            and isinstance(spent.get(key), (int, float)) and isinstance(baseline.get(key), (int, float))}
                }, totals

    def run(self, side, round_no, worktree):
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
        used = {}
        # OpenCode's auto-free within this round: the free models that refused theirs, the one a limit wait is for.
        free_state = {}
        logs = self.folder / 'logs'
        while True:
            if self.stopping:
                raise RunError(f'{agent}: stopped')
            attempt = waits + retried + restarts
            log = logs / f"{round_no:02d}-{agent}{f'-{attempt}' if attempt else ''}.log"
            result, answer, spent, changed = launch(self.repo, self.config, agent, worktree, text, log, self.started,
                                                    session, keep, free_state, lambda: self.stopping)
            # The log of the attempt that gave this result (a later free model's own log).
            log = Path(result.log or log)
            if agent == 'opencode' and self.config['opencode']['model'] == ar.AUTO_FREE:
                self.free_model(round_no, result)
            found = ar.session_id(result.argv[0], result.stdout) if keep else None
            spent, totals = self.own_usage(agent, spent, baseline, not result.error and not changed)
            if found and totals:
                # The next run of this session (a repeated answer in this round) counts from here.
                baseline = totals
            used[agent] = combine(used.get(agent), spent)
            if changed:
                raise RunError(f'{agent}, round {round_no}: the worktree changed during its run ({changed_text(changed)}); '
                               f'its answer is not used (log {log})')
            if result.error and agent == 'claude' and over_budget(result.stdout):
                # Over budget fails the run: no fallback takes over.
                raise RunError(f"claude, round {round_no}: reached max_budget_usd (${self.config['max_budget_usd']}) "
                               f'of {CONFIG}; raise it there before resume (log {log})')
            trigger = TRIGGER_OF.get(result.error)
            if trigger and not self.stopping and (fallback := self.take_over(side, agent, round_no, result, trigger)):
                # At once, without waiting: the same round again with the fallback, which keeps the side from now on.
                agent, free_state = fallback, {}
                session = self.session_of(agent, round_no, worktree)
                baseline = self.baseline(agent, session)
                text = prompt(self.folder, self.status, self.config, side, agent, round_no, worktree,
                              resumed=bool(session))
                waits = retried = limit_waited = restarts = 0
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
            block, why = parse_block(answer)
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
                # The answer came from a continued session (not from a new one after a lost session).
                used[agent] = {**used[agent], 'resumed': 1}
            # The session and its totals are saved with the round's usage (rounds), so an interrupted round leaves
            # both as they were and resume counts the round again from the same baseline.
            return agent, answer, block, used, {'session': found, 'totals': baseline if found else None}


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
    ran (from its --json events) or the tools Antigravity or OpenCode called. tokens are None when the client says nothing;
    only Claude Code and OpenCode give a cost. Tokens by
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
    elif result.argv[0] == 'opencode':
        steps = sum(ar.json_event(line).get('type') == 'tool_use' for line in result.stdout.splitlines())
        found = [step['tokens'] for step in ar.opencode_steps(result.stdout) if isinstance(step.get('tokens'), dict)]
        if found:
            total = lambda key: sum(tokens.get(key) or 0 for tokens in found)
            cache = lambda key: sum((tokens.get('cache') if isinstance(tokens.get('cache'), dict) else {}).get(key) or 0
                                    for tokens in found)
            # Reasoning is output the model is billed for.
            kinds = {'input_tokens': total('input'), 'cache_read_tokens': cache('read'), 'cache_write_tokens': cache('write'),
                     'output_tokens': total('output') + total('reasoning')}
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
    side by side, so a round takes as long as its slower side; a side's agent and the fallbacks that took over from it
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
    wall = sum(max(sum((agents.get(a) or {}).get('seconds') or 0 for a in played(status, side))
                   for side in range(len(agents_of(status))))
               for agents in rounds.values() if agents)
    last = max(map(int, rounds))
    elapsed = status.get('elapsed_seconds')
    rows.append(f"run time: {duration(wall)}, round{'s 0-' if last else ' '}{last}"
                + (f'; from start to end {duration(elapsed)}' if elapsed is not None else ''))
    rows += switch_lines(status)
    for agent, seconds in sorted((status.get('waited_seconds') or {}).items()):
        rows.append(f'{NAMES[agent]} waited {duration(seconds)} for its usage limit')
    for agent in (a for a in members(status) if a in totals):
        kinds = [f"{totals[agent][kind]:,} {kind.removesuffix('_tokens').replace('_', ' ')}" for kind in TOKEN_KINDS
                 if totals[agent].get(kind) is not None]
        if kinds:
            rows.append(f"{NAMES[agent]} tokens: {', '.join(kinds)}")
    return rows


def switch_lines(status):
    """From which round each fallback answered for its side and why, [] without a switch."""
    moves = switches(status)
    last = {move['side']: index for index, move in enumerate(moves)}
    return [f"fallback: {NAMES[move['to']]} took over from {NAMES[move['from']]} in round {move['round']}"
            f"{' and kept the side to the end' if index == last[move['side']] else ''}; why: {move['why']}"
            for index, move in enumerate(moves)]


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
    config = {**config, **{agent: status[agent] for agent in run_agents(status) if agent in status}}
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
            # Each side's agent of this round: after a fallback took over, that fallback.
            sides = range(len(agents_of(status)))
            with ThreadPoolExecutor(max_workers=len(sides)) as pool:
                futures = [pool.submit(runner.run, side, round_no, worktree) for side in sides]
                try:
                    answers = [future.result() for future in futures]
                except BaseException:
                    runner.stop()
                    raise
            for agent, answer, _, _, _ in answers:
                atomic_bytes(folder / result_name(round_no, agent),
                             (header(status, config, agent, round_no) + answer.strip() + '\n').encode(), 0o644)
            blocks = {agent: block for agent, _, block, _, _ in answers}
            used = {}
            for _, _, _, by_agent, _ in answers:
                for agent, value in by_agent.items():
                    used[agent] = combine(used.get(agent), value)
            # Each session with the totals its last answer reported, in one write with the round's usage.
            sessions = {agent: found['session'] for agent, _, _, _, found in answers if found['session']}
            totals = {agent: found['totals'] for agent, _, _, _, found in answers if found['totals']}
            runner.save(completed_round=round_no, current_round=None,
                        blocks={**status.get('blocks', {}), str(round_no): blocks},
                        usage={**status.get('usage', {}), str(round_no): used},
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
              'agents': list(agents), 'sides': sides, 'step': config.get('step') or DEFAULT_STEP,
              'fallback_on': triggers_of(config), **({'switch': moves} if moves else {}),
              'reuse_sessions': config.get('reuse_sessions', True),
              **{a: config[a] for a in taking_part}, 'status': 'starting', 'pid': os.getpid(),
              'pid_started': process_started(os.getpid()),
              **({'agy_versions': [version]} if version else {})}
    if status['rounds'] < 0:
        raise RunError('--rounds is a whole number from 0')
    write_status(folder, status)
    print(f'cross-check {run}: {folder}', flush=True)
    for warning in warnings:
        print(f'warning: {warning}', flush=True)
    for move in moves:
        print(f"fallback: {move['to']} from round 0 in place of {move['from']}, because {move['why']}", flush=True)
    return rounds(repo, folder, config, status, sleep=sleep)


def opening(repo, sides, triggers):
    """The agents that answer for the sides from round 0, the switches that takes, and why a side cannot start, as
    start and check see it: a side whose agent's client cannot run here (not installed, not logged in, too old) starts
    with its first fallback whose client can, when not_ready is in fallback_on, never an agent another side starts
    with; a side left without one gives its problems."""
    agents, moves, problems = [side['agent'] for side in sides], [], []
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


def pending(repo, config):
    """The statuses of this project's runs that ended without final-result.md, oldest first: a run whose process still
    lives is not over yet; one whose process died while it ran (still 'running' or 'starting' in status.json) is.
    A status.json that cannot be read stands as {'run': FOLDER, 'unreadable': REASON}, so it hides no other run."""
    reports = reports_dir(repo, config)
    folders = sorted(path.parent for path in reports.glob('*/status.json')) if reports.is_dir() else []
    found = []
    for folder in folders:
        if (folder / 'final-result.md').is_file():
            continue
        try:
            status = read_status(folder)
        except (OSError, ValueError, RecursionError) as error:  # RecursionError: JSON nested too deep to decode
            found.append({'run': folder.name, 'unreadable': str(error) or type(error).__name__})
            continue
        if not isinstance(status, dict) or not all(isinstance(status.get(key), str) for key in ('run', 'status')):
            found.append({'run': folder.name, 'unreadable': 'not an object with "run" and "status"'})
        elif not alive(status):
            found.append(status)
    return found


def pending_line(status):
    """One line for a run of pending(): line breaks in an error or a JSON string become spaces, and a lone surrogate
    from the JSON is escaped, as strict UTF-8 cannot print it."""
    return ' '.join(pending_text(status).splitlines()).encode('utf-8', 'backslashreplace').decode()


def pending_text(status):
    if 'unreadable' in status:
        return f"{status['run']}: status.json unreadable ({status['unreadable']})"
    last = status.get('completed_round')
    last = last if type(last) is int and last >= 0 else 'none'
    state = status['status'] + (' (its process ended)' if status['status'] in ('starting', 'running') else '')
    return (f"{status['run']}: started {status.get('created') or 'unknown'}, last finished round {last} of "
            f"{status.get('rounds') if type(status.get('rounds')) is int else 'unknown'}, {state}")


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
    for side, agent in enumerate(agents_of(status)):
        if (left := fallbacks_left(status, side)):
            lines.append(f"fallback: {', then '.join(left)} if {agent} {when_text(triggers_of(status))}")
    lines += switch_lines(status)
    if status.get('fallback_skipped'):
        lines.append(f"fallback not ready, skipped: {status['fallback_skipped']}")
    if status.get('error'):
        lines.append(f"error: {status['error']}")
    lines += [f"session: {move['agent']} started a new session in round {move['round']}; why: {move['why']}"
              for move in status.get('session_fallback') or []]
    lines += [f"opencode free model, round {entry['round']}: "
              + (f"{entry['model']} answered" if entry['model'] else 'none answered')
              + ''.join(f"; skipped {skip['model']}: {skip['why']}" for skip in entry['skipped'])
              for entry in status.get('free_models') or []]
    if status['completed_round'] >= 0:
        last = status['completed_round']
        lines.append('last results: ' + ', '.join(str(folder / result_name(last, agent_at(status, side, last)))
                                                  for side in range(len(agents_of(status)))))
    for round_no, agents in sorted((status.get('usage') or {}).items(), key=lambda item: int(item[0])):
        lines.append(f'usage round {round_no}: ' + '; '.join(f'{a} {describe(agents[a])}' for a in members(status)
                                                             if a in agents))
    for table in (usage_table(status), points_table(status)):
        if table:
            lines += ['', *table]
    change = moved(status)
    if change:
        lines += ['', change]
    if 'claude' in members(status):
        lines.append("note: Claude Code took part in this run, so the session's final check is not independent of one "
                     'side')
    lines += [f'warning: {w}' for w in status.get('warnings', [])]
    return '\n'.join(lines)


def check(repo, second=None, fallback=None, step=None, pair=None):
    """Why the full mode cannot run here, or [] when it can. A side's agent whose client cannot run does not count when
    a fallback's of that side can and `fallback_on` has not_ready: start then runs that fallback from round 0."""
    problems = []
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
    for side in sides_of(config) if second or pair else [{'agent': 'claude', 'fallbacks': []}]:
        problems += client_problems(repo, side['agent'])
    return problems


def review_check(repo, config):
    """check --review: the lines that say which entry of the step's chain review would use, walked as review() walks
    it without running an agent, and whether it can: an external agent is ready, or the chain reaches a subagent."""
    lines, triggers = [], triggers_of(config)
    for entry in config['chain']:
        if SUBAGENT.fullmatch(entry):
            lines.append(f"review uses the subagent {entry.partition(':')[2]}: no external agent before it is ready")
            return lines, True
        problems = client_problems(repo, entry)
        if not problems and entry == 'antigravity':
            try:
                antigravity_version(repo, (entry,))
            except RunError as error:
                problems = [str(error)]
        if not problems:
            lines.append(f"review uses {entry} ({NAMES[entry]}), model {config[entry]['model']}")
            return lines, True
        lines.append(f"{entry}: not ready: {'; '.join(problems)}")
        if 'not_ready' not in triggers:
            break
    return lines + [f"review: no agent of step {config['step']} can answer"], False


def fallback_list(value):
    """--fallback: 'none' or a comma list of agents, checked by load_config (a step of one agent refuses claude)."""
    names = [name.strip() for name in value.split(',') if name.strip()]
    if value != 'none' and (not names or any(name not in AGENTS for name in names)):
        raise argparse.ArgumentTypeError(f"'none' or a comma list of {', '.join(AGENTS)}")
    return value


def pair_list(value):
    """--pair: two different agents, comma separated."""
    names = [name.strip() for name in value.split(',')]
    if len(names) != 2 or any(name not in AGENTS for name in names) or names[0] == names[1]:
        raise argparse.ArgumentTypeError(f"two different agents of {', '.join(AGENTS)}, comma separated")
    return names


def review(repo, config, brief, output, ref=None, with_changes=False, now=None):
    """One read-only answer to brief from the first agent of the step's chain (config['chain']) whose client is ready,
    in a temporary worktree of ref (HEAD, with the uncommitted changes of tracked files when with_changes), written to
    output; logs go to the folder <output stem>-logs next to it. An agent whose run ends on a trigger of fallback_on
    hands over to the next; no usage limit is waited for. Returns {'agent', 'answered', 'tried', 'usage'}: answered
    False when the chain reached a `subagent:NAME` entry (agent), which the session then runs."""
    if not brief.strip():
        raise RunError('the brief is empty')
    if with_changes and ref:
        raise RunError('--with-changes applies to HEAD only, not to --ref')
    triggers, tried = triggers_of(config), []
    sha = git(repo, 'rev-parse', '--verify', f'{ref or "HEAD"}^{{commit}}')
    output = Path(output).resolve()
    logs = output.parent / f'{output.stem}-logs'
    base, worktree = worktrees_dir(repo, config), None
    name = review_name(now)
    scratch = Path(tempfile.mkdtemp(prefix='cross-check-review-'))
    patch = None
    if with_changes:
        found = subprocess.run(['git', '-C', str(repo), 'diff', 'HEAD', '--binary'], capture_output=True)
        if found.returncode:
            raise RunError(f'git diff HEAD --binary: {found.stderr.decode(errors="replace").strip()}')
        patch = scratch / 'changes.patch'
        patch.write_bytes(found.stdout)
    try:
        for entry in config['chain']:
            if SUBAGENT.fullmatch(entry):
                return {'agent': entry.partition(':')[2], 'answered': False, 'tried': tried, 'usage': None}
            problems = client_problems(repo, entry)
            if not problems and entry == 'antigravity':
                try:
                    antigravity_version(repo, (entry,))
                except RunError as error:
                    problems = [str(error)]
            if problems:
                tried.append(f"{entry}: not ready: {'; '.join(problems)}")
                if 'not_ready' not in triggers:
                    raise RunError('; '.join(tried))
                continue
            if worktree is None:
                worktree = add_worktree(repo, base, name, sha, patch)
            values = {'AGENT': NAMES[entry], 'SHA': sha, 'LANGUAGE': config.get('language') or 'English',
                      'FOLDER': f'The folder {worktree}' if entry in APART else 'Your working folder',
                      'ACCESS': access(worktree, entry) if entry in APART else '', 'TASK': brief.rstrip(),
                      'CHANGES': 'with the uncommitted changes of tracked files applied' if with_changes else 'as committed'}
            log = logs / f'{entry}.log'
            result, answer, used, changed = launch(repo, config, entry, worktree, fill(
                (TEMPLATES / 'review.md').read_text(), values), log)
            log = Path(result.log or log)
            if changed:
                raise RunError(f'{entry}: the worktree changed during its run ({changed_text(changed)}); its answer is '
                               f'not used (log {log})')
            tried += [f"{entry} free model {skip['model']}: {skip['why']}" for skip in result.skipped]
            if not result.error and not answer.strip():
                tried.append(f'{entry}: an empty answer (log {log})')
                continue
            if result.error:
                tried.append(f'{entry}: {result.summary()} (log {log})')
                if TRIGGER_OF.get(result.error) in triggers:
                    continue
                raise RunError('; '.join(tried))
            section = config[entry]
            model = f"{section['model']} ({result.model})" if result.model else section['model']
            atomic_bytes(output, (f"<!-- review by {entry}, model {model}, effort "
                                  f"{section.get('effort') or 'default'}, commit {sha}"
                                  f"{', with uncommitted changes' if with_changes else ''} -->\n\n"
                                  + answer.strip() + '\n').encode(), 0o644)
            return {'agent': entry, 'answered': True, 'tried': tried, 'usage': used}
        raise RunError(f"no agent of step {config.get('step')} answered: " + ('; '.join(tried) or 'none is named'))
    finally:
        if worktree is not None:
            remove_worktree(repo, base, worktree)
        shutil.rmtree(scratch, ignore_errors=True)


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
    now = now or datetime.now(UTC)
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
    begin.add_argument('--effort', help='effort of both sides\' agents and the fallbacks for this run, OpenCode excepted (its '
                                        'effort is a model variant: --opencode-effort; default: the settings)')
    for agent in AGENTS:
        begin.add_argument(f'--{agent}-effort', help=f'effort of {agent} for this run (overrides --effort)')
    again = sub.add_parser('resume', help='continue a run from its last finished round')
    again.add_argument('run')
    show = sub.add_parser('status', help='where a run is (the newest without RUN)')
    show.add_argument('run', nargs='?')
    sub.add_parser('pending', help="list this project's runs that ended without final-result.md")
    sub.add_parser('clean', help='remove leftover worktrees of this project')
    ready = sub.add_parser('check', help='exit 0 when the full mode can run here')
    ready.add_argument('--review', action='store_true',
                       help=f'check a step for review instead (default {REVIEW_STEP}): exit 0 when an external agent is '
                            'ready or the chain reaches a subagent')
    one = sub.add_parser('review', help=f'one read-only answer of the first ready agent of a step (default {REVIEW_STEP}); '
                                        f'the brief comes on stdin or from --task-file; exit {USE_SUBAGENT}: run the '
                                        'subagent it names')
    one.add_argument('--output', required=True, help='the file the answer is written to')
    one.add_argument('--task-file')
    one.add_argument('--ref')
    one.add_argument('--with-changes', action='store_true')
    for command in (begin, ready, one):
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
        if args.command == 'review':
            config = load_config(repo, args.second, args.fallback, args.step, review=True)
            brief = Path(args.task_file).read_text() if args.task_file else sys.stdin.read()
            found = review(repo, config, brief, args.output, args.ref, args.with_changes)
            print('\n'.join(f'skipped {line}' for line in found['tried']))
            if not found['answered']:
                print(f"review: no external agent of step {config['step']} answered; run the subagent {found['agent']}")
                return USE_SUBAGENT
            print(f"review: {found['agent']} ({NAMES[found['agent']]}) answered in {Path(args.output).resolve()}; "
                  f"{describe(found['usage'])}")
            return 0
        if args.command == 'check' and args.review:
            config = load_config(repo, args.second, args.fallback, args.step, review=True, pair=args.pair)
            lines, ready = review_check(repo, config)
            print(f"step {config['step']}: {', then '.join(config['chain'])}", *lines, sep='\n')
            return 0 if ready else 1
        if args.command == 'check':
            problems = check(repo, args.second, args.fallback, args.step, args.pair)
            if problems:
                print('\n'.join(problems))
                return 1
            config = load_config(repo, args.second, args.fallback, args.step, pair=args.pair)
            print('full mode: ready', f"rounds: {config['rounds']}", sep='\n')
            sides = sides_of(config)
            for side in sides:
                for agent in (side['agent'], *side['fallbacks']):
                    found = client_problems(repo, agent)
                    ready = f"; {'not ready: ' + '; '.join(found) if found else 'ready'}"
                    print(f"{'fallback ' if agent != side['agent'] else ''}{agent}: {NAMES[agent]}, model "
                          f"{config[agent]['model']}, effort {config[agent].get('effort') or 'default'}"
                          + (f", at most ${config['max_budget_usd']} per round"
                             if agent == 'claude' and config.get('max_budget_usd') is not None else '') + ready)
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
        config = load_config(repo, getattr(args, 'second', None), getattr(args, 'fallback', None),
                             getattr(args, 'step', None), settings_only=args.command != 'start',
                             pair=getattr(args, 'pair', None))
        if args.command == 'start':
            task = Path(args.task_file).read_text() if args.task_file else sys.stdin.read()
            # --effort leaves OpenCode out: its effort is a variant of its model (provider/model#variant), whose names
            # depend on the model, so only --opencode-effort sets one.
            efforts = {a: getattr(args, f'{a}_effort') or (args.effort if a != 'opencode' and a in run_agents(config)
                                                           else None) for a in AGENTS}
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
        elif args.command == 'pending':
            found = pending(repo, config)
            print('\n'.join(map(pending_line, found)) or 'no finished run without final-result.md')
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
