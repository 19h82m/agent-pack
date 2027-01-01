#!/usr/bin/env python3
"""The manager session of a repository: one Claude Code session that hands out, follows and brings together the work of
the others. This script holds its facts and limits; what the manager does with them is in config/commands/ap-manager.md.

  manager.py take                      # this session is the manager now; prints its name
  manager.py status [--json]           # the live sessions, free slots, issues without a session, usage and load
  manager.py start --name NAME --folder DIR --prompt-file FILE [--replaces SESSION] [--dry-run]
  manager.py close SESSION [--dry-run] # end a finished session (its pid or name)
  manager.py hand-over                 # the next session may take the role; prints the command that starts it

The role is `manager` in <git common dir>/agent-pack-sessions.json, the file of session_guard.py: one per repository. take is
refused while another live session has it and did not hand over. The first manager is <project>-Manager, each successor
counts up: -1, -2. start, close and hand-over work only in the manager's session.

Sessions are those of Claude Code: the client's own records, <config dir>/sessions/<pid>.json, an internal file of the
client that is read with care: what is missing or unknown there never allows a start or a close. A session that is idle and
has no claimed issue takes no slot, except in its first minutes. Limits: `manager` of config/agent-pack.json (docs/configuration.md). The marks count the
windows of the whole account; a window of one model is only named, since it does not say which model a session runs on.

start runs AGENT_PACK_NEW_SESSION in DIR with the file's text as the prompt (see new_session.py). It refuses without a free
slot, from the first usage mark on and when the usage is unknown. --replaces counts out a session that is closed afterwards.

close kills the tmux session, by its id, only when nothing would be lost: the session is idle, nothing runs in it
(session_work.py), its tmux session has no other pane, every folder it works in is committed and pushed, and each of its
issues is given free or claimed by another live session. Everything is checked twice, the second time right before the end.
Exit 1 names every reason that is left. take, start, close and hand-over run one at a time (a lock beside the state file).
Standard library only."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
import session_guard as sg  # noqa: E402 (after dont_write_bytecode)
import usage_windows  # noqa: E402
from new_session import ENV, launch, launch_command, session_mode, session_name  # noqa: E402
from session_guard import issue_titles, uncommitted  # noqa: E402
from session_work import agent_command, ancestors, argv_of, in_flight_work, parent_map, tmux_panes  # noqa: E402

LOCK = 'agent-pack-manager.lock'
LOCK_WAIT = 20.0     # seconds for another command of this script
YOUNG = 300          # seconds in which a new session takes a slot, also before it has claimed its issue
VISIBLE_WAIT = 15.0  # seconds until a started session shows in the client's records
MANAGER_NAME = re.compile(r'(.+)-Manager(?:-(\d+))?')


class Refused(Exception):
    """Why nothing was done."""


def settings() -> dict[str, Any]:
    try:
        config = json.loads((sg.ROOT / 'config/agent-pack.json').read_text(encoding='utf-8'))
        sg.guard_settings(config)   # sg.settings() takes the defaults for a wrong one, so the project's register would not be asked
        return sg.manager_settings(config)
    except (OSError, ValueError, AttributeError) as error:
        raise Refused(f'config/agent-pack.json: {error}') from error


def tmux(*args: str) -> str | None:
    try:
        done = subprocess.run(['tmux', *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


@contextlib.contextmanager
def alone(common: Path) -> Iterator[None]:
    """One take, start, close or hand-over at a time: the role, the slots and the checks hold until the command ended."""
    with open(common / LOCK, 'a', encoding='utf-8') as lock:
        end = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > end:
                    raise Refused('another manager.py command still runs; try again after it') from None
                time.sleep(0.1)
        yield


# The sessions

def client_records(problems: list[str] | None = None) -> list[dict[str, Any]]:
    """The client's records of its live interactive sessions, of every repository; problems gets those of a live process
    that cannot be read."""
    found = []
    config = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
    for path in sorted((config / 'sessions').glob('*.json')):
        try:
            item = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            item = None
        if not isinstance(item, dict) or type(item.get('pid')) is not int or not isinstance(item.get('cwd'), str):
            if problems is not None and path.stem.isdigit() and sg.started(int(path.stem)) is not None:
                problems.append(f'the client record {path.name} of a live process cannot be read')
            continue
        if item.get('kind') not in (None, 'interactive'):
            continue
        start = sg.started(item['pid'])
        # Without /proc the client may write the start of a process in another notation than ps gives.
        if start is None or sg.PROC.is_dir() and str(item.get('procStart')) != start:
            continue
        found.append({**item, 'start': start})
    return found


def plain(name: str) -> str:
    """The name without the --<session id> that a launcher may add."""
    return name.partition('--')[0]


def tmux_target(item: dict[str, Any]) -> tuple[str, str]:
    """(tmux name, pane id) of a client record, whose tmux is "NAME:@window.%pane"; ('', '') outside tmux."""
    found = re.fullmatch(r'(.*):@\d+\.(%\d+)', str(item.get('tmux') or ''))
    return (found[1], found[2]) if found else ('', '')


def names_of(item: dict[str, Any]) -> list[str]:
    """What a record may call its session: the launcher's name is that of the tmux session, the client has one of its own."""
    return [plain(name) for name in (tmux_target(item)[0], str(item.get('name') or '')) if name]


def nested(records: list[dict[str, Any]]) -> dict[int, int]:
    """{pid: pid of the session it is work of}: a `claude -p` that a session runs has a record like a session of its own, but
    its process descends from that session's and it names the same tmux pane. Without /proc (macOS)
    or outside tmux none is known."""
    parents = parent_map()
    if parents is None:
        return {}
    panes = {record['pid']: tmux_target(record)[1] for record in records}
    runs = [pid for pid, pane in panes.items() if pane and agent_command(argv_of(pid)) == 'claude -p']
    found = {}
    for pid in runs:
        # From the inside out. A run inside a run belongs to the session too; without a session, to the outermost run.
        above = sorted((one for one in ancestors(parents, pid) - {pid} if panes.get(one) == panes[pid]),
                       key=lambda one: -len(ancestors(parents, one)))
        if above:
            found[pid] = next((one for one in above if one not in runs), above[-1])
    # An owner is no run of another; a process list read while a pid was reused can say so, and would hide both.
    return {pid: owner for pid, owner in found.items() if owner not in found}


def survey(top: Path, common: Path) -> tuple[list[dict[str, Any]], dict[str, str], list[str], list[str]]:
    """(the live sessions of this repository, {issue: branch} of the claims without a live session, why the picture may be
    incomplete, what the project's own register leaves open). `issues` holds what a session has claimed, `register` those
    that come from the project's cards, `unsure` those of a card that only its branch ties to the session, `folders` what
    it holds and the folder it runs in, `runs` the pids of its own headless runs, whose claims and folders are its own."""
    found = sg.settings()
    sg.gave_up = False
    data, _, owners = sg.survey(top, common, found)
    manager = sg.live_manager(data)
    cards, problems = [], []
    if found['cards_command']:
        try:
            cards = sg.project_cards(found['cards_command'], top, {'pid': -1, 'start': '', 'session': ''})
        except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as problem:
            problems.append(f'sessions.cards_command failed: {problem}')
    records = client_records(problems)
    # A card without a pid whose session is not found: of another client, or its session id changed with a /clear.
    # Two processes may run one session id, and then the id names neither.
    ids = [record.get('sessionId') for record in records]
    lost = [card for card in cards if card['pid'] is None and ids.count(card['key']) != 1]
    sessions, placed = [], []
    places = {item['pid']: sg.repository(Path(item['cwd'])) for item in records}

    def here(item: dict[str, Any]) -> bool:
        where = places[item['pid']]
        return where is not None and where[1] == common or not Path(item['cwd']).is_dir() and sg.files_key(item) in data['sessions']
    ours = {item['pid'] for item in records if here(item)}
    # A run of a session of another repository stays a session here: nothing else would show it.
    inner = {pid: outer for pid, outer in nested(records).items() if outer in ours}
    for item in records:
        if item['pid'] in inner:
            continue
        key, gone, where = sg.files_key(item), not Path(item['cwd']).is_dir(), places[item['pid']]
        runs = [run for run in records if inner.get(run['pid']) == item['pid']]
        keys, pids = {key, *map(sg.files_key, runs)}, {item['pid'], *(run['pid'] for run in runs)}
        names = {one.get('sessionId') for one in [item, *runs]}
        if gone and not where and key not in data['sessions']:
            problems.append(f"the folder of session pid {item['pid']} is gone ({item['cwd']}), so its repository is not known")
        # A removed folder inside another repository counts as that one's.
        if item['pid'] not in ours:
            continue
        folder = item['cwd'] if gone or not where else str(where[0])
        record = data['sessions'].get(key, {})
        branch = str(record.get('branch') or '') if gone else (sg.git(folder, 'branch', '--show-current') or '').strip()
        beside = {str(place[0]) for run in runs if (place := places[run['pid']]) and place[1] == common and Path(run['cwd']).is_dir()} - {folder}
        branches = {branch, *((sg.git(one, 'branch', '--show-current') or '').strip() for one in beside)} - {''}
        held = [path for path, holder in data['folders'].items() if sg.files_key(holder) in keys and Path(path).is_dir()]
        own = [card for card in cards if card not in lost
               and (card['key'] in names if card['pid'] is None else card['pid'] in pids)]
        maybe = [card for card in lost if card['key'] in names or card['full_branch'] in branches]
        placed += maybe
        register = {number for card in own for number in card['now']}
        unsure = {number for card in maybe for number in card['now']} - register
        issues = {number for number, owner in owners.items() if owner in keys} | register | unsure
        plans = [*record.get('plan', []), *(number for one in sorted(keys - {key}) for number in data['sessions'].get(one, {}).get('plan', []))]
        planned = [*plans, *(number for card in [*own, *maybe] for number in card['next'])]
        status = item.get('status')
        sessions.append({
            'pid': item['pid'], 'start': item['start'], 'session': str(item.get('sessionId') or ''),
            'name': next(iter(names_of(item)), ''), 'names': names_of(item), 'status': status if isinstance(status, str) else None,
            'pane': tmux_target(item)[1], 'folder': folder, 'folders': sorted({*held, *beside, *([] if gone else [folder])}),
            'gone': gone, 'branch': branch, 'runs': sorted(pids - {item['pid']}),
            # An unknown start counts as a recent one: the session takes a slot.
            'young': not sg.finite(item.get('startedAt')) or time.time() - item['startedAt'] / 1000 < YOUNG,
            'issues': sorted(issues, key=int), 'next': [n for n in dict.fromkeys(planned) if n not in issues],
            'register': sorted(register | unsure, key=int), 'unsure': sorted(unsure, key=int),
            'manager': bool(manager) and sg.same(manager or {}, item)})
    loose = {number: str(data['claims'][number].get('branch') or '') for number, owner in owners.items() if owner is None}
    if sg.gave_up:
        problems.append('Git did not answer in time')
    notes = ["sessions.cards_command shows live sessions only: look up the issues of a stopped one in the project's register"] \
        if found['cards_command'] else []
    notes += [f"{card['who']} is not among these sessions and has {', '.join('#' + number for number in card['now'])}"
              f" ({card['branch'] or 'no branch'}): another client, or its session id changed" for card in lost
              if card['now'] and card not in placed]
    return sessions, loose, problems, notes


def takes_slot(item: dict[str, Any]) -> bool:
    return not item['manager'] and (item['status'] != 'idle' or bool(item['issues'] or item['runs']) or item['young'])


def the_one(sessions: list[dict[str, Any]], wanted: str) -> dict[str, Any]:
    """The session with this pid or name."""
    found = [item for item in sessions if wanted == str(item['pid']) or plain(wanted) in item['names']]
    if len(found) != 1:
        raise Refused(f"{len(found) or 'no'} live sessions of this repository are {wanted}: give the pid from `status`")
    return found[0]


# Usage

def usage_verdict(limits: dict[str, Any]) -> dict[str, Any]:
    """verdict: go; stop (no new session and no new task); hand over (everybody writes a handoff and stops); unknown.
    notes are the windows behind it, and the full windows of one model."""
    found = usage_windows.read('claude')
    whole = [row for row in found['windows'] if not row['scope']]
    if found['error'] or {row['window'] for row in whole} != set(limits['stop_at_percent']):
        return {'verdict': 'unknown', 'notes': [found['error'] or 'the five-hour or the weekly window is missing']}

    def note(row: dict[str, Any]) -> str:
        return f"{usage_windows.label(row)} is {row['used_percent']:.4g}% used, resets {row['resets_at'] or 'at an unknown time'}"
    marks = {verdict: [row for row in whole if row['used_percent'] >= limits[key][row['window']]]
             for verdict, key in (('hand over', 'handoff_at_percent'), ('stop', 'stop_at_percent'))}
    verdict = next((name for name, rows in marks.items() if rows), 'go')
    scoped = [row for row in found['windows'] if row['scope'] and row['used_percent'] >= limits['stop_at_percent'].get(row['window'], 100)]
    return {'verdict': verdict, 'notes': [note(row) for row in [*(marks.get(verdict) or whole), *scoped]]}


MEANING = {'go': 'new work may start', 'stop': 'no new session and no new task',
           'hand over': 'every session writes its handoff and stops, the manager too', 'unknown': 'unknown, so no session starts'}


# The role

def whoami() -> dict[str, Any]:
    pid = sg.claude_above()
    if not pid or not (start := sg.started(pid)):
        raise Refused('the manager is a Claude Code session: run this in one')
    return {'pid': pid, 'start': start}


def next_name(name: str) -> str:
    """app-Manager -> app-Manager-1 -> app-Manager-2."""
    if not (found := MANAGER_NAME.fullmatch(name)):
        return f'{name}-Manager'
    return f'{found[1]}-Manager-{int(found[2] or 0) + 1}'


def project(top: Path, common: Path) -> str:
    """The repository's name at origin, else the folder of the main checkout."""
    url = (sg.git(top, 'remote', 'get-url', 'origin') or '').strip().rstrip('/')
    name = re.split(r'[/:]', url)[-1].removesuffix('.git') or common.parent.name
    return re.sub(r'[^A-Za-z0-9._-]+', '-', name).lstrip('._-') or 'project'


def take(top: Path, common: Path) -> int:
    mine = whoami()
    own = next((names_of(item) for item in client_records() if sg.same(item, mine)), [])
    with sg.state(common) as data:
        if (now := sg.live_manager(data)) and not sg.same(now, mine):
            raise Refused(f"{now['name']} (pid {now['pid']}) is the manager. It gives the role on with `manager.py hand-over`; "
                          'ask the user when it does not answer')
        before = sg.manager_record(data)
        if before and sg.same(before, mine):
            name = before['name']
        elif given := next(filter(MANAGER_NAME.fullmatch, own), None):
            name = given
        else:
            name = next_name(before['name'] if before else project(top, common))
        data['manager'] = {**mine, 'name': name, 'at': time.time()}
    print(f'this session is the manager: {name}')
    if name not in own:
        print(f"its name is {own[0] if own else 'not known'}; the user can type /rename {name}")
    return 0


def as_manager(common: Path) -> dict[str, Any]:
    now = sg.live_manager(sg.read_state(common)[1])
    if not now or not sg.same(now, whoami()):
        raise Refused('this session is not the manager; the user gives the role with /ap-manager'
                      + (f" ({now['name']}, pid {now['pid']}, has it)" if now else ''))
    return now


def hand_over(top: Path, common: Path) -> int:
    now = as_manager(common)
    if (usage := usage_verdict(settings()))['verdict'] == 'hand over':
        raise Refused(f"{'; '.join(usage['notes'])}: a new session has the same limit. Write the handoff and stop; the user "
                      'wakes this session after the reset')
    mode, name = session_mode(top), next_name(now['name'])
    with sg.state(common) as data:
        data['manager'] = {**now, 'handed_over': True}
    if mode == 'manual':
        print(f'the role is free for the next session. invocation.new_session is manual: the user starts {name} from the Resume text')
    else:   # the role is the user's yes that propose asks for
        print('the role is free for the next session. Start it with:\n  python3 -B scripts/new_session.py --handoff FILE '
              f"--name {name}{' --confirmed' if mode == 'propose' else ''}")
    print('If it does not start, run `manager.py take` to have the role back.')
    return 0


# The commands

def status(top: Path, common: Path, as_json: bool) -> int:
    limits = settings()
    sessions, loose, problems, notes = survey(top, common)
    for item in sessions:
        place = tmux_of(item)
        running, keep = work_of(item, tmux_panes(place[0]) if place else None if item['pane'] else [])
        item['running'], item['unchecked'] = running, keep or ''
    busy = sum(map(takes_slot, sessions))
    usage = usage_verdict(limits)
    load = os.getloadavg()[0]
    facts = {'sessions': sessions, 'working': busy, 'max_sessions': limits['max_sessions'], 'free': max(0, limits['max_sessions'] - busy),
             'issues_without_session': loose, 'problems': problems, 'notes': notes,
             'usage': usage, 'load': round(load, 1), 'cpus': os.cpu_count()}
    if as_json:
        print(json.dumps(facts, indent=1))
        return 0
    titles = issue_titles(common, [number for item in sessions for number in item['issues']])
    for item in sorted(sessions, key=lambda one: (not one['manager'], one['name'])):
        print(f"- {item['name'] or 'unnamed'}, pid {item['pid']}{', the manager' if item['manager'] else ''}, "
              f"{item['status'] or 'status unknown'}{'' if item['pane'] else ', not in tmux'}: "
              f"{item['branch'] or 'no branch'} in {item['folder']}{' (removed)' if item['gone'] else ''}")
        for label, numbers in (('now: ', item['issues']), ('next:', item['next'])):
            if numbers:
                print(f'    {label} {sg.issues_line(numbers, titles)}')
        if item['running']:
            print(f"    runs: {'; '.join(item['running'])}")
        if item['unchecked']:
            print(f"    running work not checked: {item['unchecked']}")
    if problems:
        print(f"incomplete: {'; '.join(problems)}")
    if loose:
        print('no live session: ' + ', '.join(f"#{number} ({branch or 'no branch'})" for number, branch in loose.items()))
    for text in notes:
        print(f'note: {text}')
    print(f"{busy} of {limits['max_sessions']} working sessions, {facts['free']} free")
    print(f"usage: {MEANING[usage['verdict']]} ({'; '.join(usage['notes'])})")
    print(f'load: {load:.1f} on {os.cpu_count()} CPUs')
    return 0


def start(top: Path, common: Path, args: argparse.Namespace) -> int:
    now, limits = as_manager(common), settings()
    folder = Path(args.folder).resolve()
    where = sg.repository(folder) if folder.is_dir() else None
    if not where or where[1] != common:
        raise Refused(f'{folder} is no folder of this repository: make the worktree first')
    try:
        text = Path(args.prompt_file).read_text(encoding='utf-8').strip()
    except (OSError, ValueError) as error:
        raise Refused(f'the prompt cannot be read: {error}') from error
    if not text:
        raise Refused(f'{args.prompt_file} is empty')
    command, unnamed = launch_command(args.name)
    if not command:
        raise Refused(f'{ENV} is not set')
    sessions, _, problems, _ = survey(top, common)
    if problems:
        raise Refused(f"the sessions cannot be counted: {'; '.join(problems)}")
    if not any(sg.same(item, now) for item in sessions):
        raise Refused("the client's session records do not show this session, so the sessions cannot be counted")
    replaced = the_one(sessions, args.replaces) if args.replaces else None
    busy = [item for item in sessions if takes_slot(item) and item is not replaced]
    if len(busy) >= limits['max_sessions']:
        raise Refused(f"no free slot, {len(busy)} of {limits['max_sessions']} sessions work: "
                      + ', '.join(item['name'] or str(item['pid']) for item in busy))
    if (usage := usage_verdict(limits))['verdict'] != 'go':
        raise Refused(f"usage: {MEANING[usage['verdict']]} ({'; '.join(usage['notes'])})")
    if unnamed:
        print(f'the session starts {unnamed}')
    if args.dry_run:
        print(f"would start {args.name} in {folder}: {' '.join(command)} <{args.prompt_file}>")
        return 0
    if failed := launch(command, text, folder):
        raise Refused(failed)
    print(f'started {args.name} in {folder}')
    known, end = {item['pid'] for item in sessions}, time.monotonic() + VISIBLE_WAIT
    while not (shown := any(item['pid'] not in known for item in survey(top, common)[0])) and time.monotonic() < end:
        time.sleep(0.5)
    if not shown:
        print('it does not show in the client records yet: look at `status` before you start another one')
    return 0


def work_of(item: dict[str, Any], panes: list[int] | None) -> tuple[list[str], str | None]:
    """in_flight_work() of another session, in every temporary folder that its client may use: its own environment, which
    may differ from this one's, and this one's, since the client's settings can set the variable after the start."""
    try:
        own = dict(part.partition('=')[::2] for part in (sg.PROC / str(item['pid']) / 'environ').read_bytes()
                   .decode(errors='replace').split('\0') if '=' in part)
    except OSError:
        return [], 'its environment cannot be read'
    base = {'CLAUDE_CODE_SESSION_ID': item['session'] or 'unknown'}
    if config := os.environ.get('CLAUDE_CONFIG_DIR'):   # its record was found there
        base['CLAUDE_CONFIG_DIR'] = config
    running: list[str] = []
    for tmp in dict.fromkeys((own.get('CLAUDE_CODE_TMPDIR') or '/tmp', os.environ.get('CLAUDE_CODE_TMPDIR') or '/tmp')):
        found, keep = in_flight_work({**base, 'CLAUDE_CODE_TMPDIR': tmp}, panes, own_pid=item['pid'])
        running += [work for work in found if work not in running]
        if keep:
            return running, keep
    return running, None


def tmux_of(item: dict[str, Any]) -> tuple[str, int] | None:
    """(id, pane pid) of the tmux session, or None unless its pane is really the one the session runs in: a restarted
    tmux server gives the same ids again."""
    said = tmux('display-message', '-p', '-t', item['pane'], '#{session_id} #{pane_pid} #S') if item['pane'] else None
    found = re.match(r'(\$\d+) (\d+) ', said or '')
    parents = parent_map()
    if not found or parents is None or int(found[2]) not in ancestors(parents, item['pid']):
        return None
    return found[1], int(found[2])


def obstacles(item: dict[str, Any], sessions: list[dict[str, Any]], place: tuple[str, int] | None,
              claims: dict[str, dict[str, Any]]) -> list[str]:
    """Everything that closing the session would lose or leave without an owner."""
    found = []
    if item['status'] != 'idle':
        found.append(f"it is {item['status'] or 'in an unknown state'}, not idle")
    panes = tmux_panes(place[0]) if place else None
    if not place:
        found.append('its tmux session is not known, so only the user can close it')
    elif panes != [place[1]]:
        found.append('its tmux session has other panes, or they cannot be listed')
    # A run whose shell ended has no parent left to tell whose it is, but it keeps the pane.
    if shared := [other['pid'] for other in sessions if other is not item and item['pane'] and other['pane'] == item['pane']]:
        found.append(f"another claude process names the same tmux pane: pid {', '.join(map(str, shared))}")
    if item['runs']:
        found.append(f"a claude process of its own runs: pid {', '.join(map(str, item['runs']))}")
    running, keep = work_of(item, panes)
    if running or keep:
        found.append('; '.join(running) or str(keep))
    for name in item['folders']:
        folder = Path(name)
        if (changes := uncommitted(folder)) is None:
            found.append(f'the state of {folder} cannot be read')
        elif changes:
            found.append(f'{len(changes)} uncommitted files in {folder}')
        elif not (sg.git(folder, 'branch', '-r', '--contains', 'HEAD') or '').strip():
            found.append(f'the last commit in {folder} is not pushed (or run `git fetch`)')
    others = [other for other in sessions if other is not item]
    # What the project's register gives to this session, only that register gives to another: the pack's claim may come from
    # the branch name alone.
    left = [number for number in item['issues'] if not any(
        number in other['register'] and number not in other['unsure']
        or number not in item['register'] and sg.same(claims.get(number, {}), other) for other in others)]
    if own := [number for number in left if number not in item['register']]:
        found.append(f"it still has {', '.join('#' + number for number in own)}: `session_guard.py done` or `unclaim` in its "
                     'folder, or its successor claims them on the same branch')
    if theirs := [number for number in left if number in item['register']]:
        found.append(f"it still has {', '.join('#' + number for number in theirs)} in the project's own register "
                     '(sessions.cards_command): end or give up the claim there, or let its successor claim them there'
                     + ('; the card names a session that is not found, so only its branch or a shared session id ties it to this one'
                        if set(theirs) & set(item['unsure']) else ''))
    return found


def close(top: Path, common: Path, wanted: str, dry_run: bool) -> int:
    now = as_manager(common)
    settings()   # refuses a wrong config, with which the project's register would not be asked

    def checked(wanted: str) -> tuple[dict[str, Any], str, tuple[str, int]]:
        """(the session, what to call it, its tmux session); refuses while anything stands in the way."""
        sessions, _, problems, _ = survey(top, common)
        item = the_one(sessions, wanted)
        if sg.same(item, now):
            raise Refused('this is the manager itself: it gives the role on with `manager.py hand-over`')
        label = f"{item['name'] or 'the session'} (pid {item['pid']})"
        place = tmux_of(item)
        reasons = obstacles(item, sessions, place, sg.read_state(common)[1]['claims']) + problems
        if sg.gave_up and not problems:
            reasons.append('Git did not answer in time')
        if reasons or not place:
            raise Refused(f'{label} stays open:\n' + '\n'.join(f'- {reason}' for reason in reasons))
        return item, label, place

    first = checked(wanted)
    item, label, place = checked(str(first[0]['pid']))   # the first look took a while: all of it once more
    again = next((one for one in client_records() if sg.same(one, item)), {})
    if (first[0]['start'], first[0]['session'], first[2]) != (item['start'], item['session'], place) \
            or again.get('status') != 'idle' or str(again.get('sessionId') or '') != item['session'] \
            or tmux_of(item) != place:
        raise Refused(f'{label} stays open: it changed during the checks')
    if dry_run:
        print(f'would close {label}, tmux session {place[0]}')
        return 0
    if tmux('kill-session', '-t', place[0]) is None:
        raise Refused(f'{label}: tmux could not end session {place[0]}')
    print(f'closed {label}' + (f"; it had planned {', '.join('#' + n for n in item['next'])}" if item['next'] else ''))
    return 0


def main(argv: list[str] | None = None) -> int:
    top_parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = top_parser.add_subparsers(dest='command', required=True)
    commands.add_parser('take')
    commands.add_parser('status').add_argument('--json', action='store_true')
    starting = commands.add_parser('start')
    starting.add_argument('--name', type=session_name, required=True)
    starting.add_argument('--folder', required=True)
    starting.add_argument('--prompt-file', required=True)
    starting.add_argument('--replaces', metavar='SESSION')
    starting.add_argument('--dry-run', action='store_true')
    closing = commands.add_parser('close')
    closing.add_argument('session', metavar='SESSION')
    closing.add_argument('--dry-run', action='store_true')
    commands.add_parser('hand-over')
    args = top_parser.parse_args(argv)
    try:
        if not (where := sg.repository(Path.cwd())):
            raise Refused('not a Git checkout')
        if args.command == 'status':
            return status(*where, args.json)
        with alone(where[1]):
            if args.command == 'take':
                return take(*where)
            if args.command == 'start':
                return start(*where, args)
            if args.command == 'close':
                return close(*where, args.session, args.dry_run)
            return hand_over(*where)
    except Refused as why:
        print(f'manager: {why}', file=sys.stderr)
        return 1
    except OSError as error:
        print(f'manager: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
