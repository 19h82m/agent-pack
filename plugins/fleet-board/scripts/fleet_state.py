#!/usr/bin/env python3
"""Claude Code hook of the fleet-board plugin: keep one state file per session for the Fleet panel.

Every Claude Code session with the plugin writes ~/.claude-fleet/sessions/SESSION_ID.json: its project, when it
started, its last activity and step, and whether it waits for the person and why (a permission request, a question, a
plan, or a finished turn), or that its turn ended on an API error (StopFailure: logged out, a usage limit, another
error). The plugin's mod (hooks/register.tsx) records each tool call's step in the same file, so hooks.json no longer runs
this hook on PostToolUse (it still handles one, for a settings hook that sends it). Text that looks like a secret is masked before it is written.
The panel reads these files together with `claude agents --json`.

A session in panel mode (the panel's switch writes `on` to ~/.claude-fleet/panel/SESSION_ID, or FLEET_APPROVALS=panel in its
environment) also takes the person's decision from the panel: on a permission request or a question the hook waits for
~/.claude-fleet/decisions/REQUEST_ID.json and answers with it, when the card it carries is the request the hook
recorded. Without a decision in FLEET_WAIT_SECONDS (default 300,
at most 330: the hooks.json timeout of these hooks is 360) it returns nothing, and Claude Code asks in the session as
usual. As the wait ends the hook claims the request in ~/.claude-fleet/decisions/REQUEST_ID.claim, which the panel
creates before it writes a decision; when the panel claimed it first, the hook waits up to GRACE seconds more for it. It does not wait at all when no Fleet pane is open anywhere: the mod of a session showing the pane touches
~/.claude-fleet/pane-alive on its poll, and a file older than PANE_FRESH seconds (or none) means nobody can decide in the
panel. An invalid FLEET_WAIT_SECONDS is reported on stderr, and the hook does not wait either. Outside panel mode the
hook never waits, and no hook waits more than LOCK_WAIT seconds for a session's lock. A request the hook waits on carries
`held_until` (epoch ms, when the wait ends): the panel decides only such a request, and only before that time.

FLEET_HOME moves the data directory (tests). The hook prints only a hook answer, and exits 0 on any error of its own,
so a broken state file never stops a session.

Usage:
  python3 fleet_state.py --hook   # stdin: the hook's JSON input
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import re
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

STEPS = 8
TEXT = 300
POLL = 0.5
# How long a hook in panel mode waits for the panel's decision (FLEET_WAIT_SECONDS), and the most it may wait: the
# hooks.json timeout of PermissionRequest and PreToolUse is 360 s.
DEFAULT_WAIT = 300
MAX_WAIT = 330
# The pane's heartbeat (hooks/register.tsx writes it while the pane is open) counts this long, in seconds.
PANE_FRESH = 60
# How long a hook tries to take a session's lock before it gives up (and exits 0 without an answer).
LOCK_WAIT = 5.0
# How long a hook waits past its wait for the decision of a request the panel claimed before the wait ended: the panel
# claims, then writes, so its file can land just after. Within the hooks.json timeout with MAX_WAIT and two locks.
GRACE = 5.0
# Decision and claim files older than this, in seconds, belong to no waiting hook (a killed hook, a request answered in
# the session's dialog): a hook that holds a new request removes them.
STALE = 3600
LOCK_PAUSE = 0.05
READ_TRIES = 5
READ_PAUSE = 0.02


def home():
    return Path(os.environ.get('FLEET_HOME') or Path.home() / '.claude-fleet')


def now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def short(text, limit=TEXT):
    text = ' '.join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


# Values that look like secrets, masked before any text reaches a state file. Best effort; the plugin's hooks/text.ts
# keeps the same list for the steps its mod writes.
SECRETS = [
    # An Authorization header, and a Bearer or Basic credential outside one only when it has a digit (or +, /):
    # "Basic validation" stays.
    (re.compile(r'(Authorization:\s*(?:Bearer|Basic|Token)\s+)[^\s"\']+', re.I), r'\1***'),
    (re.compile(r'\b(Bearer\s+)(?=[A-Za-z0-9._~+/=-]*\d)[A-Za-z0-9._~+/=-]{8,}'), r'\1***'),
    (re.compile(r'\b(Basic\s+)(?=[A-Za-z0-9+/]*[0-9+/])[A-Za-z0-9+/]{8,}={0,2}'), r'\1***'),
    # A password in a URL (scheme://user:password@host), after curl -u user:, and attached to mysql's -p.
    (re.compile(r'(\b[A-Za-z][A-Za-z0-9+.-]*://[^\s/:@]+:)[^\s/@]+@'), r'\1***@'),
    (re.compile(r'(\bcurl\b[^|;&\n]*?\s(?:-u|--user)(?:\s+|=)[\'"]?[^\s:\'"]+:)[^\s\'"]+'), r'\1***'),
    (re.compile(r'(\b(?:mysql|mysqldump|mysqladmin|mariadb)\b[^|;&\n]*?\s-p)(?=\S)\S+'), r'\1***'),
    (re.compile(r'(--?(?:password|passwd|token|secret|api[-_]?key)(?:=|\s+))("[^"]*"|\'[^\']*\'|\S+)', re.I), r'\1***'),
    (re.compile(r'(\b[\w.-]*(?:password|passwd|token(?![a-z])|secret|api[-_]?key|access[-_]?key)[\w.-]*\s*=\s*)'
                r'("[^"]*"|\'[^\']*\'|[^\s"\'&,;]+)', re.I), r'\1***'),
    (re.compile(r'("[\w.-]*(?:password|passwd|token(?![a-z])|secret|api[-_]?key|access[-_]?key)[\w.-]*"\s*:\s*)'
                r'("[^"]*"|[^\s,}]+)', re.I), r'\1"***"'),
    (re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,}'
                r'|sk-[A-Za-z0-9_-]{20,}|xox[abposr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})'), '***'),
    # A long base64-like value with a digit after `=`; a path (=/work/...) stays.
    (re.compile(r'=(?![/.~])(?=[A-Za-z0-9+/_-]*\d)[A-Za-z0-9+/_-]{32,}={0,2}'), '=***'),
]


def redact(text):
    for pattern, replacement in SECRETS:
        text = pattern.sub(replacement, text)
    return text


def safe(text, limit=TEXT):
    """Text for a state file: one line, secrets masked, then cut to the limit."""
    return short(redact(' '.join(str(text).split())), limit)


def project(cwd):
    """The project a working directory belongs to, worktrees included."""
    path = Path(cwd)
    for marker in ('/.claude/worktrees/', '/.worktrees/'):
        if marker in cwd:
            return Path(cwd.split(marker)[0]).name
    parts = path.parts
    if 'worktrees' in parts:
        at = parts.index('worktrees')
        if at + 1 < len(parts):
            return parts[at + 1]
    for folder in (path, *path.parents):
        if (folder / '.git').exists():
            return folder.name
    return path.name


def action(tool, data):
    """One line that says what a tool call does."""
    data = data if isinstance(data, dict) else {}
    for key in ('command', 'file_path', 'notebook_path', 'url', 'pattern', 'query', 'prompt', 'description'):
        if data.get(key):
            return safe(f'{tool}: {data[key]}')
    return safe(f'{tool} {json.dumps(data, ensure_ascii=False)}' if data else tool)


def questions(data):
    rows = []
    for item in (data or {}).get('questions') or []:
        options = [option.get('label', '') if isinstance(option, dict) else str(option)
                   for option in item.get('options') or []]
        rows.append({'question': safe(item.get('question', '')), 'options': [safe(o, 80) for o in options]})
    return rows


def panel_mode(session):
    """The panel's switch file for the session (anything but off is on); without one, FLEET_APPROVALS=panel. The
    switch wins, so the panel's Decide in session also ends panel mode for a session started with the variable."""
    try:
        return (home() / 'panel' / session).read_text().strip() != 'off'
    except OSError:
        return os.environ.get('FLEET_APPROVALS') == 'panel'


def read_state(path):
    """The session's state; a file the mod is writing in place can read half done, so a broken one is read again."""
    for attempt in range(READ_TRIES):
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            if attempt < READ_TRIES - 1:
                time.sleep(READ_PAUSE)
    return {}


@contextlib.contextmanager
def locked(session):
    """Read, change and write one session's state under a lock; hooks of one session can run at once."""
    # Created private (0700): with a shared group and umask 002 another user could otherwise write decisions. An
    # existing folder keeps its mode; docs/fleet-board.md asks to check it.
    home().mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = home() / 'sessions'
    folder.mkdir(mode=0o700, exist_ok=True)
    for name in ('decisions', 'panel'):  # the panel writes here and cannot create folders
        (home() / name).mkdir(mode=0o700, exist_ok=True)
    path = folder / f'{session}.json'
    with open(folder / f'{session}.lock', 'w') as lock:
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f'the lock of session {session} is busy for {LOCK_WAIT:g} s') from None
                time.sleep(LOCK_PAUSE)
        state = read_state(path)
        yield state
        if state.get('_remove'):
            path.unlink(missing_ok=True)
            Path(lock.name).unlink(missing_ok=True)
            (home() / 'panel' / session).unlink(missing_ok=True)
            (home() / 'subagents' / f'{session}.json').unlink(missing_ok=True)
            return
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(state, ensure_ascii=False, indent=1))
        temporary.replace(path)


def wait(state):
    state.update(status='waiting', waiting_for='user', waiting_since=now())


def work(state, step=None):
    state.update(status='working', waiting_for=None, reason=None, waiting_since=None, request=None, failure=None)
    if step:
        state['last_step'] = step
        state['steps'] = [*state.get('steps', []), step][-STEPS:]


# StopFailure's `error` kinds of a session that is no longer signed in. A usage limit comes as `rate_limit`, or its
# text names a limit and when it resets ("resets 3pm"); the exact text is not documented, so the time is best effort.
LOGGED_OUT = ('authentication_failed', 'oauth_org_not_allowed')
RESETS = re.compile(r'\bresets?\s+(?:at\s+)?(\d{1,2})(?![\d-])(?::(\d{2}))?\s*([ap]m)?', re.I)


def failure(event):
    """What a turn that ended on an API error (StopFailure) tells: logged out, a usage limit (until when) or another error."""
    error = str(event.get('error') or 'unknown')
    text = ' '.join(str(event.get(key) or '') for key in ('last_assistant_message', 'error_details')).strip()
    found = RESETS.search(text)
    kind = ('auth' if error in LOGGED_OUT
            else 'limit' if error == 'rate_limit' or (found and 'limit' in text.lower()) else 'api')
    until = ''
    if kind == 'limit' and found:
        hour, minutes, half = int(found[1]), found[2] or '00', (found[3] or '').lower()
        if half:
            hour = hour % 12 + (12 if half == 'pm' else 0)
        until = f'{hour:02d}:{minutes}'
    return {'kind': kind, 'error': error, 'until': until, 'text': safe(text, 200), 'at': now()}


def record(event, hold=None):
    """Update the session's state for one hook event; return the request to decide from the panel, if any. `hold` is
    how many seconds the hook can wait for the panel's decision, or None when it cannot (no Fleet pane open, an invalid
    FLEET_WAIT_SECONDS): only a request the hook holds gets `held_until`, so a later event never makes one decidable."""
    session = event.get('session_id') or 'unknown'
    name = event.get('hook_event_name', '')
    tool = event.get('tool_name', '')
    data = event.get('tool_input') or {}
    request = None
    # Read the switch once: the mode the panel sees is the one this request is held in.
    mode = panel_mode(session)
    with locked(session) as state:
        cwd = event.get('cwd') or state.get('cwd') or os.getcwd()
        state.setdefault('started_at', now())
        state.update(session_id=session, cwd=cwd, project=project(cwd), pid=os.getppid(), panel_mode=mode)
        if name != 'Notification':
            state['last_activity_at'] = now()
        if name == 'SessionEnd':
            state['_remove'] = True
        elif name == 'SessionStart':
            state.update(status='idle', waiting_for=None, reason=None, waiting_since=None, request=None, failure=None)
        elif name == 'UserPromptSubmit':
            work(state, safe('prompt: ' + event.get('prompt', ''), 120))
        elif name == 'PostToolUse':
            work(state, action(tool, data))
        elif name == 'Stop':
            wait(state)
            state.update(status='idle', reason='turn_done', request=None)
        elif name == 'StopFailure':
            state.update(status='error', waiting_for=None, reason=None, waiting_since=now(), request=None,
                         failure=failure(event))
        elif name == 'Notification':
            kind = event.get('notification_type', '')
            if kind == 'idle_prompt' and state.get('status') not in ('waiting', 'error'):
                wait(state)
                state.update(status='idle', reason='turn_done')
            elif kind in ('permission_prompt', 'elicitation_dialog') and not state.get('request'):
                wait(state)
                state.update(reason='approval' if kind == 'permission_prompt' else 'question',
                             request={'id': None, 'kind': 'approval', 'action': safe(event.get('message', ''))})
        elif name == 'PermissionRequest':
            request = {'id': uuid.uuid4().hex, 'kind': 'approval', 'tool': tool, 'action': action(tool, data),
                       'why': safe(data.get('description', '')) if isinstance(data, dict) else ''}
        elif name == 'PreToolUse' and tool == 'AskUserQuestion':
            request = {'id': uuid.uuid4().hex, 'kind': 'question', 'questions': questions(data)}
        elif name == 'PreToolUse' and tool == 'ExitPlanMode':
            wait(state)
            state.update(reason='plan', request={'id': None, 'kind': 'plan', 'action': 'approve the plan'})
        if request:
            if mode and hold is not None:
                request['held_until'] = int((time.time() + hold) * 1000)
                prune()
            wait(state)
            state.update(reason=request['kind'], request=request)
    return request if request and 'held_until' in request else None


def prune():
    """Remove the decision and claim files no hook reads any more (older than STALE)."""
    folder = home() / 'decisions'
    for path in [*folder.glob('*.json'), *folder.glob('*.claim')]:
        with contextlib.suppress(OSError):
            if time.time() - path.stat().st_mtime > STALE:
                path.unlink()


def take(request):
    """Claim the request for the hook as its wait ends: True unless the panel claimed it first. The claim file is
    created exclusively by whoever comes first, the panel before it writes a decision (`$.fs.write` with
    `ifVersion: 0`) or the hook here, so a decision is written only while a hook still waits for it."""
    path = home() / 'decisions' / f'{request["id"]}.claim'
    # Written whole under another name, then linked into place: link() fails when the name exists, as O_EXCL does,
    # and a panel that reads the claim never finds it empty.
    temporary = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    try:
        temporary.write_text(json.dumps({'id': request['id'], 'by': 'hook'}))
        temporary.chmod(0o600)
        os.link(temporary, path)
    except FileExistsError:
        return False
    except OSError:
        return True  # no claim can be made here, so the wait just ends, as before claims
    finally:
        temporary.unlink(missing_ok=True)
    return True


def pane_alive():
    """Whether a Fleet pane was open somewhere in the last PANE_FRESH seconds, by the heartbeat file's age."""
    try:
        return time.time() - (home() / 'pane-alive').stat().st_mtime <= PANE_FRESH
    except OSError:
        return False


def wait_seconds():
    """How long a hook in panel mode waits for the panel's decision: FLEET_WAIT_SECONDS, at most MAX_WAIT."""
    raw = os.environ.get('FLEET_WAIT_SECONDS') or DEFAULT_WAIT
    try:
        value = float(raw)
    except ValueError:
        value = float('nan')
    # 0 leaves no time to poll, and infinity is no alias for the maximum.
    if not (math.isfinite(value) and value > 0):
        raise ValueError(f'FLEET_WAIT_SECONDS must be a finite number of seconds above 0, not {raw!r}; '
                         'the session asks in its dialog')
    return min(value, MAX_WAIT)


def shown(request):
    """The card the panel shows for a request, as its decision carries it back (`shown`)."""
    return {'action': request.get('action', ''), 'why': request.get('why', ''), 'questions': request.get('questions', [])}


def decision(request, deadline):
    """The panel's decision for a request, or None when none comes before the deadline. At the deadline the hook
    claims the request (take()); when the panel claimed it first, its decision is on the way and is waited for up to
    GRACE more. A decision counts only when the card it carries is the one this hook recorded: a process that rewrote
    the card in the session state gets the person's decision for its text ignored, not applied to the real call
    (#52). It detects a changed card; it does not stop a process that writes the decision file itself
    (docs/fleet-board.md, Boundary)."""
    found, rejected = poll(request, deadline)
    if found or take(request) or rejected:
        # A turned-down file was the claim's decision: no other one can follow it.
        return found
    return poll(request, time.monotonic() + GRACE)[0]


def poll(request, deadline):
    """Read the request's decision file every POLL seconds until a valid one comes or the deadline passes; return
    it (or None) and whether a file was turned down meanwhile."""
    path = home() / 'decisions' / f'{request["id"]}.json'
    rejected = False
    while time.monotonic() < deadline:
        try:
            found = json.loads(path.read_text())
        except (OSError, ValueError):
            time.sleep(POLL)
            continue
        path.unlink(missing_ok=True)
        if found.get('id') == request['id'] and found.get('by') == 'fleet-board' and found.get('shown') == shown(request):
            return found, rejected
        rejected = True
    return None, rejected


CATEGORY = {
    'task': 'a decision for this task only (keep it in the handoff)',
    'rule': 'a lasting working rule for the project (a shared agent-memory note, approved by the user)',
    'decision': 'a project decision (a numbered entry in the project decision log, accepted by the user)',
}

SKIP = ('The user skipped this task in the Fleet panel. Stop working on it, note it as skipped with what was done, '
        'and go on with the next task if there is one.')


def answer(event, request, found):
    """The hook output that carries the panel's decision to Claude Code."""
    kind = found.get('kind')
    text = short(found.get('text', ''), 2000)
    if event.get('hook_event_name') == 'PermissionRequest':
        if kind == 'approve':
            return {'hookSpecificOutput': {'hookEventName': 'PermissionRequest', 'decision': {'behavior': 'allow'}}}
        message = {
            'deny': text or 'The user denied this in the Fleet panel. Find another way that does not need it.',
            'skip_task': SKIP,
            'pause': 'The user paused this work in the Fleet panel. Stop and wait for the user.',
        }.get(kind, 'Denied in the Fleet panel.')
        verdict = {'behavior': 'deny', 'message': message}
        if kind == 'pause':
            verdict['interrupt'] = True
        return {'hookSpecificOutput': {'hookEventName': 'PermissionRequest', 'decision': verdict}}
    if kind == 'pause':
        return {'continue': False, 'stopReason': 'Paused from the Fleet panel.'}
    reason = {
        'answer': f'The user answered your question in the Fleet panel: {text}. '
                  f'Record it as {CATEGORY.get(found.get("category"), CATEGORY["task"])}, then go on.',
        'decide_self': 'The user asks you to decide yourself: pick the option you recommend, say which and why, '
                       'and go on.',
        'skip_task': SKIP,
    }.get(kind, 'The question was dismissed in the Fleet panel.')
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                   'permissionDecisionReason': reason}}


def settle(event, request, found):
    """After a decision or a timeout, the session works again or waits in its own dialog."""
    with locked(event.get('session_id') or 'unknown') as state:
        current = (state.get('request') or {}).get('id')
        if found and current in (None, request['id']):
            # Only while the session shows this request (or none): an older request's decision must not clear a
            # newer one the panel still has to decide. The call still gets the decision; only its step is not recorded.
            work(state, safe(f'panel: {found.get("kind")} {found.get("text", "")}', 120))
        elif (state.get('request') or {}).get('id') == request['id']:
            # Only for the request the session shows: an older request's timeout must not hide the current one's.
            state['panel_timeout'] = request['id']


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv != ['--hook']:
        print(__doc__.split('\n\n')[0], file=sys.stderr)
        return 2
    try:
        event = json.loads(sys.stdin.read() or '{}')
        # Both before record(): a request the hook will not wait on is never published as held.
        try:
            hold = wait_seconds()
        except ValueError as error:
            print(f'fleet_state: {error}', file=sys.stderr)
            hold = None
        if not pane_alive():
            # Nobody sees the panel: the session asks in its own dialog at once.
            hold = None
        request = record(event, hold)
        if not request:
            return 0
        found = decision(request, time.monotonic() + hold)
        settle(event, request, found)
        if found:
            print(json.dumps(answer(event, request, found)))
    except Exception as error:  # noqa: BLE001 - a broken state file must never stop the session
        print(f'fleet_state: {error}', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
