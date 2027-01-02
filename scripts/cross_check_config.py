"""The settings of scripts/cross_check.py: config/cross-check.json and config/agents.json (steps of one agent or of two
sides, inherit, clients, step clients, fallback_on), the command line's --second, --fallback and --pair, their checks, and the
helpers that read a run's sides, agents, switches and fallbacks from its settings or status.json; also whether a
client can run here (client_problems, antigravity_version)."""
import json
import os
import re
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import agent_runners as ar
from cross_check_common import (
    AGENTS,
    AGENTS_CONFIG,
    APART,
    CODE_REVIEW,
    CONFIG,
    DEFAULT_STEP,
    DEFAULT_WEAK,
    LEGACY_TRIGGERS,
    LIMIT_WAITS,
    MAX_LIMIT_WAIT,
    REVIEW_STEP,
    REVIEW_STEPS,
    REVIEWERS,
    SECONDS,
    SESSION_RUN,
    STEP_NAME,
    TRIGGERS,
    WHEN,
    RunError,
    client_of,
    git,
)
from review_package import settings_error as package_error

# Settings


def pair(config: dict[str, Any]) -> tuple[str, ...]:
    """The two agents a run with these settings (or a run's status) starts with, one per side."""
    return tuple(side['agent'] for side in sides_of(config))


def sides_of(found: dict[str, Any]) -> list[dict[str, Any]]:
    """The two sides of a run's settings or status as the run started, each {'agent', 'fallbacks'}: `sides`, else (a
    step of the old form, and runs written before sides) Claude Code without fallbacks and the second agent with its
    fallbacks."""
    if isinstance(found.get('sides'), list):
        return [{'agent': side['agent'], 'fallbacks': list(side.get('fallbacks') or [])} for side in found['sides']]
    moves = [move for move in switches(found) if move['side'] == 1]
    second = moves[0]['from'] if moves else found.get('second') or agents_of(found)[1]
    return [{'agent': 'claude', 'fallbacks': []}, {'agent': second, 'fallbacks': fallbacks_of(found)}]


def run_agents(found: dict[str, Any]) -> tuple[str, ...]:
    """Every agent a run may use: each side's agent and fallbacks, and each agent that took part."""
    named = [agent for side in sides_of(found) for agent in (side['agent'], *side['fallbacks'])]
    return tuple(dict.fromkeys((*named, *(members(found) if 'agents' in found else ()))))


def fallbacks_of(config: dict[str, Any]) -> list[str]:
    """The ordered fallbacks of these settings (or a run's status): `fallbacks`, else the one `fallback` of settings and
    runs from before the chain."""
    if 'fallbacks' in config:
        return list(config['fallbacks'] or [])
    return [config['fallback']] if config.get('fallback') else []


def triggers_of(config: dict[str, Any]) -> list[str]:
    """When a side passes to its next fallback (`fallback_on` of the settings or a run's status)."""
    return list(config['fallback_on']) if isinstance(config.get('fallback_on'), list) else list(LEGACY_TRIGGERS)


def agents_of(status: dict[str, Any]) -> tuple[str, ...]:
    """The agents of a run's two sides now; a run from before the choice had Claude Code and Codex. After a fallback
    took over a side, that fallback stands for it."""
    return tuple(status.get('agents') or ('claude', 'codex'))


def switches(status: dict[str, Any]) -> list[dict[str, Any]]:
    """Each time a fallback took over a side (its index in `side`), in order; a run from before the sides only switched
    the agent next to Claude Code (side 1), and one from before the chain kept one switch as an object."""
    found = status.get('switch')
    found = list(found) if isinstance(found, list) else [found] if isinstance(found, dict) else []
    return [{'side': 1, **move} for move in found]


def chain_of(status: dict[str, Any], side: int = 1) -> list[str]:
    """The agent a side of a run started with and its fallbacks, in order."""
    found = sides_of(status)[side]
    return list(dict.fromkeys((found['agent'], *found['fallbacks'])))


def fallbacks_left(status: dict[str, Any], side: int = 1) -> list[str]:
    """The fallbacks that may still take over a side of a run, in order: never an agent that took part already, also
    on the other side."""
    chain, now = chain_of(status, side), agents_of(status)[side]
    return [name for name in chain[chain.index(now) + 1:] if name not in members(status)] if now in chain else []


def played(status: dict[str, Any], side: int) -> tuple[str, ...]:
    """The agents that answered for a side of a run, in order: the one it started with and each fallback that took
    over."""
    return tuple(dict.fromkeys((sides_of(status)[side]['agent'],
                                *(move['to'] for move in switches(status) if move['side'] == side),
                                agents_of(status)[side])))


def members(status: dict[str, Any]) -> tuple[str, ...]:
    """Every agent that took part in a run, side by side."""
    return tuple(dict.fromkeys(agent for side in range(len(agents_of(status))) for agent in played(status, side)))


def agent_at(status: dict[str, Any], side: int, round_no: int) -> str:
    """The agent that answered for a side in a round: the one a later switch of that side replaced, else the side's
    agent now."""
    for move in switches(status):
        if move['side'] == side and round_no < move['round']:
            return move['from']
    return agents_of(status)[side]


def read_json(repo: Path, name: str) -> Any:
    try:
        return json.loads((repo / name).read_text())
    except ValueError as error:
        raise RunError(f'{name}: {error}') from error


def derived_agents(config: dict[str, Any]) -> dict[str, Any]:
    """config/agents.json as config/cross-check.json alone says it, for a project without the former: the second agent
    and its one fallback for every step that runs cross-check, the old triggers, and the ap-reviewer subagent for the
    queue's task review."""
    first = {'agent': config.get('second') or 'codex', 'fallbacks': [config['fallback']] if config.get('fallback') else []}
    return {'clients': {name: config[name] for name in AGENTS if isinstance(config.get(name), dict)},
            'fallback_on': list(LEGACY_TRIGGERS),
            'steps': {DEFAULT_STEP: first, 'parallel.review': {'inherit': DEFAULT_STEP},
                      'queue.held-review': {'inherit': DEFAULT_STEP},
                      REVIEW_STEP: {'agent': 'subagent:ap-reviewer', 'fallbacks': []}}}


def agents_errors(agents: Any) -> list[str]:
    """What is wrong with the shape of config/agents.json; models and efforts are checked with the run's settings."""
    if not isinstance(agents, dict):
        return ['it is a JSON object']
    errors = []
    clients = agents.get('clients', {})
    if not isinstance(clients, dict) or any(name not in (*AGENTS, CODE_REVIEW) or not isinstance(section, dict)
                                            for name, section in clients.items()):
        errors.append(f'clients maps {", ".join((*AGENTS, CODE_REVIEW))} to their model and effort')
    triggers = agents.get('fallback_on', list(TRIGGERS))
    if not isinstance(triggers, list) or any(t not in TRIGGERS for t in triggers):
        errors.append(f'fallback_on is a list of {", ".join(TRIGGERS)}')
    weak = agents.get('weak', list(DEFAULT_WEAK))
    if not isinstance(weak, list) or not all(isinstance(entry, str) and entry.partition(':')[0] in (*AGENTS, CODE_REVIEW)
                                             and (':' not in entry or entry.partition(':')[2].strip() == entry.partition(':')[2] != '')
                                             for entry in weak):
        errors.append(f'weak is a list of client or client:model, the client one of {", ".join((*AGENTS, CODE_REVIEW))}')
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
            errors += step_clients_errors(name, step)
        elif unknown := set(step) - {'agent', 'fallbacks', 'clients'}:
            errors.append(f'steps.{name}: no key {", ".join(sorted(unknown))}; a step has "agent", "fallbacks" and "clients"')
        elif not isinstance(step.get('fallbacks', []), list):
            errors.append(f'steps.{name}: "fallbacks" is a list')
        else:
            chain = [step.get('agent'), *(step.get('fallbacks') or [])]
            errors += step_clients_errors(name, step)
            if any(entry not in REVIEWERS and not (isinstance(entry, str) and SESSION_RUN.fullmatch(entry)) for entry in chain):
                errors.append(f'steps.{name}: each agent is {", ".join(REVIEWERS)}, subagent:NAME or skill:NAME')
            elif len(set(chain)) != len(chain):
                errors.append(f'steps.{name}: an agent comes once')
            elif any(SESSION_RUN.fullmatch(entry) for entry in chain[:-1]):
                errors.append(f'steps.{name}: a subagent or a skill can only be the last entry')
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


def step_clients_errors(name: str, step: dict[str, Any]) -> list[str]:
    """What is wrong with the `clients` of a step: a client's model and effort for this step only."""
    clients = step.get('clients', {})
    if not isinstance(clients, dict) or any(client not in (*AGENTS, CODE_REVIEW) or not isinstance(section, dict)
                                            or set(section) - {'model', 'effort'} for client, section in clients.items()):
        return [f'steps.{name}.clients maps {", ".join((*AGENTS, CODE_REVIEW))} to their model and effort']
    return []


def clients_of(agents: dict[str, Any], step: str, config: dict[str, Any]) -> dict[str, Any]:
    """The clients of a step: config/cross-check.json's sections, replaced by the top-level `clients`, then each
    client's model and effort replaced by the step's own (an inherit step takes the inherited step's), so a step that
    sets only an effort keeps the model from either file."""
    base = {**{name: config[name] for name in AGENTS if isinstance(config.get(name), dict)}, **(agents.get('clients') or {})}
    own = step_of(agents, step).get('clients') or {}
    return {**base, **{name: {**base.get(name, {}), **section} for name, section in own.items()}}


def sides_errors(name: str, step: dict[str, Any]) -> list[str]:
    """What is wrong with a step of two sides: each side one agent and its fallbacks, any of the four agents, an agent
    once in a side, the two sides' agents different."""
    sides = step.get('sides')
    if unknown := set(step) - {'sides', 'clients'}:
        return [f'steps.{name}: no key {", ".join(sorted(unknown))}; a step of two sides has "sides" and "clients"']
    if (not isinstance(sides, list) or len(sides) != 2
            or any(not isinstance(side, dict) or set(side) - {'agent', 'fallbacks'}
                   or not isinstance(side.get('fallbacks', []), list) for side in sides)):
        return [f'steps.{name}.sides is a list of two {{"agent", "fallbacks"}}']
    for side in sides:
        chain = [side.get('agent'), *(side.get('fallbacks') or [])]
        if any(isinstance(entry, str) and SESSION_RUN.fullmatch(entry) for entry in chain):
            return [f'steps.{name}.sides: no subagent or skill; a side is {", ".join(AGENTS)}']
        if any(entry not in AGENTS for entry in chain):
            return [f'steps.{name}.sides: each agent is {", ".join(AGENTS)}']
        if len(set(chain)) != len(chain):
            return [f'steps.{name}.sides: an agent comes once in a side']
    if sides[0]['agent'] == sides[1]['agent']:
        return [f'steps.{name}.sides: the two sides have different agents']
    return []


def step_of(agents: dict[str, Any], step: str, source: str = AGENTS_CONFIG) -> dict[str, Any]:
    """A step of config/agents.json as it applies: {"agent", "fallbacks"} or {"sides"}; an "inherit" step takes
    another's. source: the file the steps come from (load_agents), which the error for a missing step names."""
    seen: list[str] = []
    while True:
        found = (agents.get('steps') or {}).get(step)
        if not isinstance(found, dict):
            raise RunError(f'{source}: no step {step}' + (f" (from {' → '.join(seen)})" if seen else ''))
        if step in seen:
            raise RunError(f"steps.{seen[0]}: inherit goes round in a circle ({' → '.join([*seen, step])})")
        seen.append(step)
        if 'inherit' not in found:
            return found
        step = found['inherit']


def step_chain(agents: dict[str, Any], step: str) -> list[Any]:
    """The agents of a step of one agent in order: its agent, then its fallbacks."""
    found = step_of(agents, step)
    return [found.get('agent'), *(found.get('fallbacks') or [])]


def load_agents(repo: Path, config: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """config/agents.json, or what config/cross-check.json alone says when it is absent; with the source's name."""
    if not (repo / AGENTS_CONFIG).is_file():
        return derived_agents(config), CONFIG
    agents = read_json(repo, AGENTS_CONFIG)
    errors = agents_errors(agents)
    if errors:
        raise RunError(f'{AGENTS_CONFIG}: ' + '; '.join(errors))
    return agents, AGENTS_CONFIG


def load_config(repo: Path, second: str | None = None, fallback: str | None = None, step: str | None = None,
                review: bool = False, settings_only: bool = False,
                pair: list[str] | tuple[str, ...] | None = None) -> dict[str, Any]:
    """The project's settings: config/cross-check.json, with the clients, the step's agents (`sides` for a run; for a
    step of one agent also `second`, `fallbacks` and `chain`) and `fallback_on` of config/agents.json, else as
    derived_agents(). A step of one agent runs it against Claude Code, which has no fallbacks. second and fallback (a
    comma list of agents, or 'none') replace the step's external agents for one run; a --second that is one of the
    fallbacks leaves that one out, and a `subagent:` or `skill:` entry of the step stays last. On a step of two sides fallback
    replaces each side's fallbacks, and second is refused. pair (two agents) replaces the agents of both sides for one
    run; each side keeps its fallbacks. A side's fallbacks never name its own agent or the other side's. review: the
    step may end in a subagent or a skill (or be one), whose entry stays in `chain` only; a step of two sides is refused.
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
    found = step_of(agents, step, source)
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
        config.update(clients_of(agents, step, config),
                      step=step, fallback_on=agents.get('fallback_on', list(TRIGGERS)), second=None, fallbacks=[],
                      sides=apart(sides))
        refuse_errors(config, agents, source, fallback=fallback)
        return config
    chain = step_chain(agents, step)
    # The command line changes the external agents only; the session's subagent or skill stays the last resort.
    own = [entry for entry in chain if isinstance(entry, str) and SESSION_RUN.fullmatch(entry)]
    chain = [entry for entry in chain if entry not in own]
    if second:
        chain = [second, *(entry for entry in chain[1:] if entry != second)]
    if fallback:
        chain = [*chain[:1], *([] if fallback == 'none' else [f.strip() for f in fallback.split(',') if f.strip()])]
    chain += own
    external = [entry for entry in chain if not (isinstance(entry, str) and SESSION_RUN.fullmatch(entry)
                                                 or entry == CODE_REVIEW and not review)]
    if not review and len(external) < len(chain):
        raise RunError(f'{source}: step {step} names {", ".join(sorted(set(chain) - set(external)))}; a cross-check '
                       f'run takes {", ".join(SECONDS)} only')
    config.update(clients_of(agents, step, config),
                  step=step, chain=chain, fallback_on=agents.get('fallback_on', list(TRIGGERS)),
                  weak=agents.get('weak', list(DEFAULT_WEAK)),
                  second=external[0] if external and chain[0] == external[0] else None, fallbacks=external[1:])
    if config['second'] is None:
        config['fallbacks'] = []
    if not review:
        config['sides'] = [{'agent': 'claude', 'fallbacks': []}, {'agent': config['second'], 'fallbacks': config['fallbacks']}]
        if pair:
            config['sides'] = apart([{'agent': pair[0], 'fallbacks': []},
                                     {'agent': pair[1], 'fallbacks': config['fallbacks']}])
    refuse_errors(config, agents, source, review, fallback)
    return config


def refuse_errors(config: dict[str, Any], agents: dict[str, Any], source: str, review: bool = False,
                  fallback: str | None = None) -> None:
    """Raise what is wrong with the settings of a run, each error after the file that holds it: a client's model and
    effort come from source when its step's or its top-level `clients` set them (clients_of), else from the client's
    section in config/cross-check.json; without one there, source is where it belongs. Fallbacks that --fallback
    (fallback) set are that option's error, which comes first, then those of config/cross-check.json; --second and
    --pair are checked whole when the command line is read."""
    top, own = agents.get('clients') or {}, step_of(agents, config['step']).get('clients') or {}
    clients = [(CONFIG if name not in top and key not in own.get(name, {}) and set(config.get(name) or {}) - set(own.get(name, {}))
                else source, error)
               for name, key, error in client_errors(config, review)]
    option = fallback_errors(config) if fallback else []
    said = {'--fallback': option,
            CONFIG: config_errors(config, agents=False) + [e for e in agent_errors(config) if e not in option],
            AGENTS_CONFIG: []}
    for file, error in clients:
        said[file].append(error)
    if any(said.values()):
        raise RunError('; '.join(f'{file}: ' + '; '.join(errors) for file, errors in said.items() if errors))


def apart(sides: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The sides with each side's fallbacks without its own agent and the other side's."""
    agents = [side['agent'] for side in sides]
    return [{'agent': side['agent'], 'fallbacks': [name for name in dict.fromkeys(side['fallbacks']) if name not in agents]}
            for side in sides]


def agent_errors(config: dict[str, Any]) -> list[str]:
    """What is wrong with the agents of the settings: the sides (or the second agent and its fallbacks) and when
    fallbacks take over."""
    errors = []
    if config.get('second') not in (None, *REVIEWERS):
        errors.append(f'second is {" or ".join(SECONDS)}')
    errors += fallback_errors(config)
    if not isinstance(config.get('fallback_on', []), list) or any(t not in TRIGGERS for t in config.get('fallback_on', [])):
        errors.append(f'fallback_on is a list of {", ".join(TRIGGERS)}')
    if config.get('sides') and (len(config['sides']) != 2 or any(a not in AGENTS for a in run_agents(config))
                                or pair(config)[0] == pair(config)[1]):
        errors.append(f'the two sides are different agents of {", ".join(AGENTS)}')
    return errors


def fallback_errors(config: dict[str, Any]) -> list[str]:
    """What is wrong with the second agent's fallbacks. Those beside a --pair that replaced it may name it; apart() has
    left the pair's own agents out."""
    fallbacks, second = fallbacks_of(config), config.get('second') or 'codex'
    replaced = bool(config.get('sides')) and pair(config) != ('claude', second)
    if (any(name not in REVIEWERS for name in fallbacks) or len(set(fallbacks)) != len(fallbacks)
            or second in fallbacks and not replaced):
        return [f'fallback is {", ".join(SECONDS)} other than the second agent, each once, or none']
    return []


def client_errors(config: dict[str, Any], review: bool = False) -> list[tuple[str, str, str]]:
    """What is wrong with the sections of the agents that take part: each the client, its key (model or effort) and the
    error."""
    errors = []
    taking_part = (run_agents(config) if not review else [*pair(config), *fallbacks_of(config)] if config.get('second')
                   else ['claude'])
    for name in (n for n in taking_part if n in (*AGENTS, CODE_REVIEW)):
        section = config.get(name)
        if not isinstance(section, dict) or not isinstance(section.get('model'), str) or not section['model'].strip():
            errors.append((name, 'model', f'{name}.model must name one model (no list, no default)'))
            continue
        if name == CODE_REVIEW and section.get('effort') is None:
            errors.append((name, 'effort', f'{name}.effort must name the effort /code-review runs at'))
        elif (why := ar.effort_error(client_of(name), section['model'], section.get('effort'))):
            errors.append((name, 'effort', f'{name}.effort: {why}'))
    return errors


def config_errors(config: dict[str, Any], agents: bool = True) -> list[str]:
    """What is wrong with the settings; agents False leaves out the agents, their sections and when fallbacks take over."""
    errors = []
    rounds = config.get('rounds')
    if not isinstance(rounds, int) or isinstance(rounds, bool) or rounds < 0:
        errors.append('rounds is a whole number from 0')
    if agents:
        errors += agent_errors(config) + [error for _, _, error in client_errors(config)]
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
    for key, default in (('limit_waits', LIMIT_WAITS), ('limit_wait_seconds', ar.LIMIT_WAIT)):
        value = config.get(key, default)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            errors.append(f'{key} is a whole number from 0')
    budget = config.get('max_budget_usd')
    if budget is not None and (isinstance(budget, bool) or not isinstance(budget, (int, float)) or budget <= 0):
        errors.append('max_budget_usd is a dollar amount above 0, or null')
    if not isinstance(config.get('reuse_sessions', True), bool):
        errors.append('reuse_sessions is true or false')
    if why := package_error(config.get('review_package', {})):
        errors.append(why)
    if not isinstance(config.get('extra_read_dirs', []), list):
        errors.append('extra_read_dirs is a list of folders')
    if not isinstance(config.get('env_allowlist'), list):
        errors.append('env_allowlist is a list of variable names')
    return errors


def with_effort(config: dict[str, Any], agents: Iterable[str], effort: str | None) -> dict[str, Any]:
    """The settings with a check level's effort for these agents (config/check-levels.json); None changes nothing.
    OpenCode's auto-free takes no effort: it keeps its settings, with a note."""
    if effort is None:
        return config
    found, errors = dict(config), []
    for name in agents:
        model = config[name]['model']
        if name == 'opencode' and model == ar.AUTO_FREE:
            print(f"note: OpenCode's {model} takes no effort; the level's {effort} does not apply to it", flush=True)
        elif why := ar.effort_error(client_of(name), model, effort):
            errors.append(f"{name}: the level's effort {effort}: {why}")
        else:
            found[name] = {**config[name], 'effort': effort}
    if errors:
        raise RunError('; '.join(errors))
    return found


def is_weak(config: dict[str, Any], agent: str) -> bool:
    """Whether `weak` of config/agents.json names the agent, alone or with the model the run's settings give it."""
    weak = config.get('weak') or []
    return agent in weak or f"{agent}:{(config.get(agent) or {}).get('model')}" in weak


def when_text(triggers: Iterable[str]) -> str:
    """When a fallback takes over, in words: "hits its usage limit or cannot run"."""
    said = [WHEN[t] for t in TRIGGERS if t in triggers]
    return ', '.join(said[:-1]) + f' or {said[-1]}' if len(said) > 1 else said[0] if said else 'never'


def client_problems(repo: Path, name: str) -> list[str]:
    """Why a client cannot run here (not installed, not logged in, too old), or [] when it can; what check asks.
    OpenCode's free models need no login, so a missing credential does not count for it."""
    import check_clients
    name = client_of(name)
    found = check_clients.readiness(name, repo)
    if not found['installed']:
        return [f'{name} is not installed or not on PATH']
    if found['logged_in'] is False and name != 'opencode':
        return [f'{name} is not logged in']
    if name in APART and (why := check_clients.too_old(name, found['version'])):
        return [f"{why} (found {found['version'] or 'none'})"]
    return []


def reports_dir(repo: Path, config: dict[str, Any]) -> Path:
    return (repo / config['reports_dir']).resolve()


def worktrees_dir(repo: Path, config: dict[str, Any]) -> Path:
    if config.get('worktrees_dir'):
        path = Path(config['worktrees_dir']).expanduser()
        return (path if path.is_absolute() else repo / path).resolve()
    repo = repo.resolve()

    # Without the caller's GIT_DIR, as a Git hook sets it: with it every folder answers with that repository.
    env = {name: value for name, value in os.environ.items() if not name.startswith('GIT_')}

    def common_dir(folder: Path) -> str:
        return git(folder, 'rev-parse', '--path-format=absolute', '--git-common-dir', check=False, env=env)

    # The outermost checkout of this repository around it. Not from the common folder's path: that of a submodule or of
    # --separate-git-dir lies elsewhere.
    own = common_dir(repo)
    around = [folder for folder in repo.parents if own and (folder / '.git').exists() and common_dir(folder) == own]
    if around:
        main = around[-1]
        # Beside a worktree inside the main checkout, Claude Code would also read that checkout's CLAUDE.md.
        # The whole path in the name: `clean` of another worktree with the same folder would take its live runs.
        return main.parent / '-'.join([main.name, *repo.relative_to(main).parts, 'cross-check'])
    return repo.parent / f'{repo.name}-cross-check'


def antigravity_version(repo: Path, agents: Iterable[str]) -> str | None:
    """The version of agy when it takes part in a run, else None; refuses one whose limits were not probed."""
    if 'antigravity' not in agents:
        return None
    import check_clients
    executable = shutil.which(check_clients.EXECUTABLES['antigravity'])
    version = check_clients.client_version(executable, repo, 20) if executable else None
    if (why := check_clients.too_old('antigravity', version)):
        raise RunError(f"{why} (found {version or 'none'})")
    return version
