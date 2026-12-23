"""status.json of a cross-check run: writing it (with the Fleet panel's copy), whether a run's process still lives,
the status block of an answer, result file names, usage sums and the tables and summary `status` prints, and the
runs of a project (find_run, pending)."""
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from cross_check_common import NAMES, STATUS_BLOCK, TOKEN_KINDS, RunError, git
from cross_check_config import (
    agent_at,
    agents_of,
    fallbacks_left,
    members,
    played,
    reports_dir,
    switches,
    triggers_of,
    when_text,
)
from sync_backups import atomic_bytes, private_dirs

# Status


def write_status(folder: Path, status: dict[str, Any]) -> None:
    atomic_bytes(folder / 'status.json', (json.dumps(status, indent=2, ensure_ascii=False) + '\n').encode(), 0o644)
    fleet_mirror(folder, status)


def fleet_mirror(folder: Path, status: dict[str, Any]) -> None:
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


def read_status(folder: Path) -> Any:
    return json.loads((folder / 'status.json').read_text())


def process_started(pid: Any) -> int | None:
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


def alive(status: dict[str, Any]) -> bool:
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


def parse_block(text: str | None) -> tuple[dict[str, Any] | None, str | None]:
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
    counts: dict[str, Any] = {}
    ids: dict[str, list[str]] = {}
    for key in ('open', 'new', 'decisions'):
        value = block.get(key)
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            counts[key], ids[key] = len(value), value
        elif isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            counts[key] = value
        else:
            return None, f'"{key}" must be a list of IDs such as ["C-01"] (or a count)'
    return {**counts, 'ids': ids} if ids else counts, None


def result_name(round_no: int, agent: str) -> str:
    return f'{round_no:02d}-{agent}-result.md'


def combine(total: dict[str, Any] | None, used: dict[str, Any]) -> dict[str, Any]:
    """Two usage records added up; a value only one of them has is kept as it is, and a text (the reported model)
    is the newer one."""
    if total is None:
        return dict(used)
    return {key: total.get(key) if used.get(key) is None else used[key]
            if total.get(key) is None or isinstance(used[key], str) else round(total[key] + used[key], 6)
            for key in {*total, *used}}


def duration(seconds: float | None) -> str:
    seconds = round(seconds or 0)
    return f'{seconds // 60}m {seconds % 60:02d}s' if seconds >= 60 else f'{seconds}s'


def describe(used: dict[str, Any]) -> str:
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


def usage_table(status: dict[str, Any]) -> list[str]:
    """What each agent used over the whole run, as a Markdown table, and the run's time (the two sides of a round run
    side by side, so a round takes as long as its slower side; a side's agent and the fallbacks that took over from it
    run one after the other); [] before a round has finished."""
    rounds = status.get('usage') or {}
    totals: dict[str, dict[str, Any]] = {}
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


def switch_lines(status: dict[str, Any]) -> list[str]:
    """From which round each fallback answered for its side and why, [] without a switch."""
    moves = switches(status)
    last = {move['side']: index for index, move in enumerate(moves)}
    return [f"fallback: {NAMES[move['to']]} took over from {NAMES[move['from']]} in round {move['round']}"
            f"{' and kept the side to the end' if index == last[move['side']] else ''}; why: {move['why']}"
            for index, move in enumerate(moves)]


def points_table(status: dict[str, Any]) -> list[str]:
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


def moved(status: dict[str, Any]) -> str | None:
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


def find_run(repo: Path, config: dict[str, Any], run: str | None = None) -> Path:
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


def pending(repo: Path, config: dict[str, Any]) -> list[dict[str, Any]]:
    """The statuses of this project's runs that ended without final-result.md, oldest first: a run whose process still
    lives is not over yet; one whose process died while it ran (still 'running' or 'starting' in status.json) is.
    A status.json that cannot be read stands as {'run': FOLDER, 'unreadable': REASON}, so it hides no other run."""
    reports = reports_dir(repo, config)
    folders = sorted(path.parent for path in reports.glob('*/status.json')) if reports.is_dir() else []
    found: list[dict[str, Any]] = []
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


def pending_line(status: dict[str, Any]) -> str:
    """One line for a run of pending(): line breaks in an error or a JSON string become spaces, and a lone surrogate
    from the JSON is escaped, as strict UTF-8 cannot print it."""
    return ' '.join(pending_text(status).splitlines()).encode('utf-8', 'backslashreplace').decode()


def pending_text(status: dict[str, Any]) -> str:
    if 'unreadable' in status:
        return f"{status['run']}: status.json unreadable ({status['unreadable']})"
    last = status.get('completed_round')
    last = last if type(last) is int and last >= 0 else 'none'
    state = status['status'] + (' (its process ended)' if status['status'] in ('starting', 'running') else '')
    return (f"{status['run']}: started {status.get('created') or 'unknown'}, last finished round {last} of "
            f"{status.get('rounds') if type(status.get('rounds')) is int else 'unknown'}, {state}")


def summary(status: dict[str, Any]) -> str:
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
