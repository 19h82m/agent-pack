"""The prompts of a cross-check run from templates/cross-check/: what an agent started outside the worktree must know
to read it, what a later round says after a fallback took over a side, and the prompt of one agent's run in a
round."""
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from cross_check_common import APART, FILES_LIMIT, NAMES, PREFIX, TEMPLATES, WHY
from cross_check_config import agent_at, agents_of, switches
from cross_check_status import result_name

# Prompts


# The instruction of a review or a cross-check round at a level whose guard_mutation is true (config/check-levels.json).
# Static: the reviewers are read-only, so nothing is run or changed.
GUARD_MUTATION = (
    'Guard check, by reading only (run and change nothing): list each guard the diff adds (a condition, validation, '
    'early return, raised error, permission check) and name the test that would fail if that guard were removed, with '
    'the test\'s file:line and the assertion that would fail. Report every guard with no such test as a finding, with a '
    'proposed test (what it feeds, what it asserts) that would fail with the guard removed. Keep to the time of the '
    'review and name the guards you skipped.')


def access(worktree: Path, agent: str = 'antigravity') -> str:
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


def takeover(status: dict[str, Any], side: int, agent: str, round_no: int) -> str:
    """What a cross round's prompt says after a fallback took over a side in an earlier round, or ''. The IDs stay as
    they were given: each replaced agent's keep their prefix, a fallback numbers its own with its own."""
    moves = [move for move in switches(status) if move['round'] >= 1]
    if not moves or round_no < 1:
        return ''
    text = ''
    for move in moves:
        old, new = move['from'], move['to']
        text += (f"\n\nIn round {move['round']} {NAMES[new]} took over from {NAMES[old]}, which "
                 f"{WHY.get(move.get('on') or '', WHY['limit'])}. {NAMES[old]}'s points keep their IDs ({PREFIX[old]}-NN) and "
                 f'{NAMES[new]}\'s own are {PREFIX[new]}-NN; refer to every point by the ID it was given.')
    previous = agent_at(status, side, round_no - 1)
    if previous != agent:
        text += (f' The answer under <your-previous-answer> is your side\'s previous answer, written by {NAMES[previous]}: '
                 f'check it like your own, keep its IDs as given and number points you add {PREFIX[agent]}-NN, from '
                 f'{PREFIX[agent]}-01 unless you used that prefix already.')
    return text


def resumed_template(template: str) -> str:
    """round-n.md for an agent that continues its own session: the task, the round-0 instructions and its own previous
    answer are in that session already, so only the round's instructions and the other agent's answer are sent."""
    template = re.sub(r'\n*<task>\n\{\{TASK\}\}\n</task>\n*', '\n\n', template)
    template = re.sub(r'<your-previous-answer>\n\{\{OWN\}\}\n</your-previous-answer>\n*', '', template)
    return (template.replace('the task below', 'the task you got earlier in this session')
            .replace('The task and both answers below are', 'The task and the answers are'))


def prompt(folder: Path, status: dict[str, Any], config: dict[str, Any], side: int, agent: str, round_no: int,
           worktree: Path, resumed: bool = False) -> str:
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
    values['GUARDS'] = f'\n\n{GUARD_MUTATION}' if status.get('guards') else ''
    return fill(template, values)


def fill(template: str, values: dict[str, str]) -> str:
    """template with each {{KEY}} of values replaced, in one pass: a placeholder inside a value (a brief, a diff) stays."""
    return re.sub(r'\{\{(\w+)\}\}', lambda found: values.get(found[1], found[0]), template)
