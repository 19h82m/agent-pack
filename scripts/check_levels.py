#!/usr/bin/env python3
"""The check levels 0-5 of a change (config/check-levels.json): which check each level runs, who decides it and who merges,
and how a review's fixup is reviewed. One level is chosen per change; levels do not add up. Without arguments it prints
them as a table; cross_check.py review and start read them for --level and --fixup. A key the project's file lacks takes
the value of templates/check-levels.json."""
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONFIG = 'config/check-levels.json'
TEMPLATE = ROOT / 'templates/check-levels.json'
LEVELS = ('0', '1', '2', '3', '4', '5')
CHECKS = ('none', 'review', 'cross-check')
# The efforts every client that takes one knows (agent_runners.EFFORTS), and Claude Code's subagents and /code-review.
EFFORTS = ('low', 'medium', 'high', 'xhigh')
# The keys of a level the template leaves out where they say nothing.
OPTIONAL: dict[str, Any] = {'steps': [], 'subagent_model': None, 'effort': None, 'rounds': 0, 'needs_reason': False,
                            'verifier': None}
LEVEL_KEYS = ('check', 'for', 'decides', 'merge', 'guard_mutation', *OPTIONAL)
FIXUP_KEYS = ('step', 'subagent_model', 'effort', 'max_rounds', 'same_reviewer')
# The review tiers of /ap-parallel (review_tiers of config/parallel.json): low, normal or high, in the default mode
# (group) or with --queue.
PARALLEL_CONFIG = 'config/parallel.json'
PARALLEL_TEMPLATE = ROOT / 'templates/parallel.json'
TIERS = ('low', 'normal', 'high')
MODES = ('group', 'queue')
TIER_KEYS = ('level', *MODES, 'subagent_model')
EFFORT_ERROR = f"effort must be one of {', '.join(EFFORTS)}, or null for each client's configured one"


def whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def effort_ok(value: object) -> bool:
    return value is None or value in EFFORTS


def section(value: object, name: str, known: tuple[str, ...]) -> dict[str, Any]:
    """value as a JSON object that holds only known keys."""
    if not isinstance(value, dict):
        raise ValueError(f'{CONFIG}: {name} must be a JSON object')
    if unknown := sorted(set(value) - set(known)):
        raise ValueError(f"{CONFIG}: unknown key {', '.join(unknown)} in {name}")
    return value


def level_errors(name: str, level: dict[str, Any]) -> list[str]:
    errors, steps = [], level['steps']
    if level['check'] not in CHECKS:
        errors.append(f"check must be one of {', '.join(CHECKS)}")
    if not isinstance(steps, list) or not all(text(step) for step in steps):
        errors.append('steps must be a list of step names of config/agents.json')
    elif level['check'] == 'review' and not steps:
        errors.append('a review needs steps')
    elif level['check'] == 'cross-check' and len(steps) != 1:
        errors.append('a cross-check needs exactly one step in steps')
    if level['subagent_model'] is not None and not text(level['subagent_model']):
        errors.append("subagent_model must be a model name, or null for the subagent's own")
    if level['verifier'] is not None and not (text(level['verifier']) and level['check'] == 'review'):
        errors.append('verifier must be the name of a subagent, on a level whose check is review, or null')
    if not effort_ok(level['effort']):
        errors.append(EFFORT_ERROR)
    if not whole(level['rounds']):
        errors.append('rounds must be a whole number from 0')
    if not isinstance(level['needs_reason'], bool):
        errors.append('needs_reason must be true or false')
    if not isinstance(level['guard_mutation'], bool):
        errors.append('guard_mutation must be true or false')
    if level['decides'] not in ('agent', 'user'):
        errors.append('decides must be agent or user')
    if level['merge'] not in ('project', 'user'):
        errors.append('merge must be project or user')
    if not text(level['for']):
        errors.append('for must say what the level is for')
    return [f'levels.{name}: {error}' for error in errors]


def load_levels(root: Path = ROOT) -> dict[str, Any]:
    """config/check-levels.json over the pack's template, level by level and key by key; a level whose check the project
    changes keeps none of the template's steps, rounds and the like. Raises ValueError when it is invalid."""
    found: dict[str, Any] = json.loads(TEMPLATE.read_text(encoding='utf-8'))
    found['levels'] = {name: {**OPTIONAL, **level} for name, level in found['levels'].items()}
    if (root / CONFIG).is_file():
        try:
            data = json.loads((root / CONFIG).read_text(encoding='utf-8'))
        except (OSError, ValueError) as error:
            raise ValueError(f'{CONFIG}: {error}') from None
        data = section(data, 'the file', ('wait_minutes', 'levels', 'fixup'))
        for name, own in section(data.get('levels', {}), 'levels', LEVELS).items():
            base, own = found['levels'][name], section(own, f'levels.{name}', LEVEL_KEYS)
            if own.get('check', base['check']) != base['check']:
                base = {**base, **OPTIONAL}
            found['levels'][name] = {**base, **own}
        found['fixup'].update(section(data.get('fixup', {}), 'fixup', FIXUP_KEYS))
        found['wait_minutes'] = data.get('wait_minutes', found['wait_minutes'])
    errors = [error for name, level in found['levels'].items() for error in level_errors(name, level)]
    fixup = found['fixup']
    if not whole(found['wait_minutes']):
        errors.append('wait_minutes must be a whole number from 0')
    if not text(fixup['step']):
        errors.append('fixup.step must be a step name of config/agents.json')
    if fixup['subagent_model'] is not None and not text(fixup['subagent_model']):
        errors.append("fixup.subagent_model must be a model name, or null for the subagent's own")
    if not effort_ok(fixup['effort']):
        errors.append(f'fixup.{EFFORT_ERROR}')
    if not whole(fixup['max_rounds']):
        errors.append('fixup.max_rounds must be a whole number from 0')
    if not isinstance(fixup['same_reviewer'], bool):
        errors.append('fixup.same_reviewer must be true or false')
    if errors:
        raise ValueError(f"{CONFIG}: {'; '.join(errors)}")
    return found


def tier_errors(tiers: object) -> list[str]:
    """What is wrong with review_tiers of config/parallel.json as a project writes it; a tier or a key it leaves out
    takes the template's."""
    if not isinstance(tiers, dict):
        return ["'review_tiers' must be an object"]
    errors = []
    for tier, row in tiers.items():
        if tier not in TIERS or not isinstance(row, dict):
            errors.append(f"unknown key 'review_tiers.{tier}' in {PARALLEL_CONFIG}" if tier not in TIERS else
                          f"'review_tiers.{tier}' must be an object")
            continue
        for key, value in row.items():
            name = f'review_tiers.{tier}.{key}'
            if key not in TIER_KEYS:
                errors.append(f"unknown key '{name}' in {PARALLEL_CONFIG}")
            elif key == 'level' and (isinstance(value, bool) or str(value) not in LEVELS):
                errors.append(f"'{name}' must be a check level of {CONFIG}, {LEVELS[0]} to {LEVELS[-1]}")
            elif key in MODES and not (isinstance(value, list) and value and all(text(step) for step in value)):
                errors.append(f"'{name}' must be a list of step names of config/agents.json, the review's first, then "
                              "one per further review")
            elif key == 'subagent_model' and value is not None and not text(value):
                errors.append(f"'{name}' must be a model name, or null for the subagent's own")
    return errors


def load_tiers(root: Path = ROOT) -> dict[str, dict[str, Any]]:
    """review_tiers of config/parallel.json over the pack's template, tier by tier and key by key: the check level of
    /ap-parallel's review of a low, normal or high task or group, its steps in each mode and the model of the subagent
    that reviews when no external agent does. Raises ValueError when the project's is invalid."""
    found: dict[str, dict[str, Any]] = json.loads(PARALLEL_TEMPLATE.read_text(encoding='utf-8'))['review_tiers']
    if (root / PARALLEL_CONFIG).is_file():
        try:
            data = json.loads((root / PARALLEL_CONFIG).read_text(encoding='utf-8'))
        except (OSError, ValueError) as error:
            raise ValueError(f'{PARALLEL_CONFIG}: {error}') from None
        if not isinstance(data, dict):
            raise ValueError(f'{PARALLEL_CONFIG} must be an object')
        own = data.get('review_tiers', {})
        if errors := tier_errors(own):
            raise ValueError(f"{PARALLEL_CONFIG}: {'; '.join(errors)}")
        found = {tier: {**row, **own.get(tier, {})} for tier, row in found.items()}
    return {tier: {**row, 'level': str(row['level'])} for tier, row in found.items()}


def on_model(model: str | None) -> str:
    return f'with model {model}' if model else 'on its own model'


def at_effort(effort: str | None) -> str:
    """` at effort high`, or nothing without one."""
    return f' at effort {effort}' if effort else ''


def check_text(level: dict[str, Any]) -> str:
    """What a level runs, in words: `review on a, and by another agent on b (subagent with model m)`."""
    if level['check'] == 'none':
        return 'none'
    if level['check'] == 'cross-check':
        return f"cross-check on {level['steps'][0]}, rounds {level['rounds']}"
    return (f"review on {', and by another agent on '.join(level['steps'])} "
            f"(subagent {on_model(level['subagent_model'])})"
            + (f", then {level['verifier']} checks the findings" if level['verifier'] else ''))


def table(found: dict[str, Any]) -> str:
    rows = ['| Level | Check | Effort | For | Who decides | Merge |', '|---|---|---|---|---|---|']
    for name, level in found['levels'].items():
        decides = level['decides'] + (', with a recorded reason' if level['needs_reason'] else '')
        merge = 'waits for the user' if level['merge'] == 'user' else 'project rules'
        effort = '-' if level['check'] == 'none' else level['effort'] or 'as configured'
        rows.append(f"| {name} | {check_text(level)} | {effort} | {level['for']} | {decides} | {merge} |")
    fixup = found['fixup']
    same = 'in the first review\'s session, else ' if fixup['same_reviewer'] else ''
    return '\n'.join([*rows, '', f"Fixup: review of its own diff {same}on {fixup['step']} (subagent "
                      f"{on_model(fixup['subagent_model'])}){at_effort(fixup['effort'])}, at most {fixup['max_rounds']} per change, then the user decides.",
                      f"A level the user decides waits {found['wait_minutes']} minutes for the answer."])


def main() -> int:
    if len(sys.argv) > 1:
        print(__doc__)
        return 0 if sys.argv[1] in ('-h', '--help') else 2
    try:
        print(table(load_levels()))
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
