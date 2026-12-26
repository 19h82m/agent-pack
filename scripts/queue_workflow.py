#!/usr/bin/env python3
"""Deterministic queue verification, evidence, publication advice and reporting."""
from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import check_levels
import preflight
import review_coverage
from check_memory import glob_regex
from queue_state import (
    _find,
    _git,
    _in_write_set,
    _merge_conflicts,
    changed_files,
    locked_queue,
    next_actions,
    read_queue,
    resolved_commit,
    reviews_needed,
    set_status,
    verify_branch,
    write_queue,
)


def parallel_config(repo: Path) -> dict:
    path = repo / 'config/parallel.json'
    data = json.loads(path.read_text()) if path.is_file() else {}
    if not isinstance(data, dict):
        raise ValueError('config/parallel.json must be an object')
    return data


def publication_policy(repo: Path, base: str | None = None) -> dict:
    config = parallel_config(repo)
    base = base or config.get('pr_base') or _git(repo, 'branch', '--show-current').stdout.strip()
    if not base:
        raise ValueError('explicit run base required (detached HEAD)')
    return {key: config.get(key, default) for key, default in (
        ('push', 'hold'), ('review_each_task', True), ('autostart', 'clear-and-held'), ('fill_slots', True),
        ('checks', []), ('prechecks', []))} | {
            'pr_base': base, 'risky': review_coverage.risk_patterns(repo),
            'review_counts': {tier: len(row['queue']) for tier, row in check_levels.load_tiers(repo).items()}}


def matching_prechecks(config: dict, changed: list[str], text: str) -> list[dict]:
    """Applicable precheck entries based on the configured path or whole-word keyword match."""
    result = []
    for index, check in enumerate(config.get('prechecks', [])):
        if not isinstance(check, dict):
            raise ValueError(f'precheck {index} must be an object')
        paths, keywords = check.get('paths') or [], check.get('keywords') or []
        if any(not isinstance(values, list) or not all(isinstance(value, str) and value for value in values)
               for values in (paths, keywords)):
            raise ValueError(f'precheck {index} paths and keywords must be lists of strings')
        if (any(glob_regex(pattern).fullmatch(path) for pattern in paths for path in changed)
                or any(re.search(r'(?<!\w)' + re.escape(keyword) + r'(?!\w)', text, re.I) for keyword in keywords)):
            result.append({**check, 'index': index})
    return result


def task_verification(repo: Path, base: str, branch: str, writes: list[str], worktree: Path | None,
                      one_commit: bool, task: dict | None = None, task_text: str = '', policy: dict | None = None) -> dict:
    """Immutable Git facts and applicable project checks; does not execute test commands."""
    base, head = resolved_commit(repo, base), resolved_commit(repo, branch)
    problems, message = verify_branch(repo, base, head, writes, one_commit, worktree)
    changed = changed_files(repo, base, head)
    root = worktree or repo
    declared = [item.get('name') or item.get('command', '<unnamed>') for item in preflight.load_config(root)['checks']
                if preflight.matches_paths(item.get('paths'), changed)]
    if not declared:
        code, status = 0, 'not required'
    elif worktree is None:
        code, status = 2, 'worktree not supplied; applicable check results unknown'
    else:
        code, status = preflight.preflight_status(root)
        if code == 0:
            gitdir = preflight.git_dir(root)
            if gitdir is None:
                code, status = 2, 'preflight stamp unavailable'
            else:
                stamp = json.loads((gitdir / preflight.STAMP_NAME).read_text())
                passed = {entry['name'] for entry in stamp.get('checks', []) if entry.get('status') == 'pass'}
                if not set(declared) <= passed:
                    code, status = 2, 'preflight stamp does not cover every applicable check'
    text = ' '.join((task or {}).get(key, '') for key in ('title', 'done_when')) + ' ' + task_text
    config = policy if policy is not None else parallel_config(root)
    return {'task': (task or {}).get('id'), 'base': base, 'head': head, 'files': changed,
            'worktree': str(worktree.resolve()) if worktree else None, 'one_commit': one_commit,
            'problems': problems, 'message': message, 'ok': not problems,
            'checks': {'declared': declared, 'status': status, 'passed': code == 0,
                       'worker_checks': config.get('checks', [])},
            'prechecks': matching_prechecks(config, changed, text)}


def done_commands(queue: Path, task: dict, result: dict, policy: dict | None) -> list[dict]:
    """The commands that end a verified task (DONE of /ap-parallel --queue), in order, with the task's values filled
    in; <...> is what the session supplies. Advice of one verify call: nothing of it is recorded."""
    policy = policy or {}
    file, task_id, head = shlex.quote(str(queue)), shlex.quote(task['id']), result['head']
    state = 'python3 -B scripts/queue_state.py'
    check = f'{state} record-check --file {file} --task {task_id} --head {head}'
    record = f'{state} record-review --file {file} {task_id}'
    rows = []
    if result.get('checks', {}).get('worker_checks'):
        rows.append(('worker checks', f'{check} --reference <test report>'))
    rows += [(f"precheck {entry['index']}", f"{check} --precheck {entry['index']} --result <GO|BLOCKED> "
                                            '--reference <its output or report>') for entry in result['prechecks']]
    if not policy.get('review_each_task', True):
        return [{'step': step, 'command': command} for step, command in [*rows, ('record review', record)]]
    count = reviews_needed(policy, task.get('tier'))
    reviewers = ' '.join(f"--reviewer <reviewer{f' {number}' if count > 1 else ''}>" for number in range(1, count + 1))
    # A fixup task's review is the review of a fixup, of its own commit; --tier refuses --fixup.
    kind = '--fixup' if task.get('fixes') else f"--tier {task.get('tier') or '<tier>'} --mode queue"
    # An ID with a slash is no file name: joined, it would take the report out of the run folder (/tmp/T1, ../x).
    report = '<report file>' if '/' in task['id'] else shlex.quote(str(queue.parent / 'reviews' / f"{task['id']}.md"))
    evidence = shlex.quote(str(queue.parent / 'review-evidence.json'))
    rows += [
        ('review', f"python3 -B scripts/cross_check.py review {kind} --since {result['base']} --ref {head} "
                   f'--author <client> --task {task_id} --output {report}'),
        ('next task', f'{state} release --file {file} {task_id} --status reviewing'),
        ('record review', f'{record} --blocking <N> --fix-before-deploy <N> --low <N> {reviewers}'),
        ('review coverage', f'python3 -B scripts/review_coverage.py record --file {evidence} '
                            f"--base {shlex.quote(policy.get('pr_base') or '<pr_base>')} --head {head} "
                            f"--from {result['base']} --kind review {reviewers} --reference <report> --accepted"),
    ]
    return [{'step': step, 'command': command} for step, command in rows]


REACHES_SHOWN = 5


def classify(tasks: object, repo: Path) -> list[dict]:
    """The RISKY floor of a tasks file (queue.md 7.2), before the plan: a task is risky when an entry of its write set
    matches a risky.paths glob or its title, done_when or text names a risky.keywords word, as the publication check
    matches them later. reaches: the tracked risky files under a folder or glob entry, for the session to judge.
    Not risky here is no verdict: the other risks, BLOCKED and EXTERNAL stay the session's judgment."""
    if not isinstance(tasks, list):
        raise ValueError('tasks must be a list of objects')
    risky = review_coverage.risk_patterns(repo)
    tracked = [name for name in _git(repo, 'ls-files', '-z').stdout.split('\0') if name]
    risky_files = review_coverage.risk_matches(risky, tracked, '')[0]
    rows = []
    for index, task in enumerate(tasks, 1):
        if not isinstance(task, dict) or not isinstance(task.get('id'), str) or not task['id'].strip():
            raise ValueError(f'task {index} must be an object with a non-empty id')
        writes, texts = task.get('writes', []), [task.get(key, '') for key in ('title', 'done_when', 'text')]
        if not isinstance(writes, list) or not all(isinstance(entry, str) and entry.strip() for entry in writes):
            raise ValueError(f"task {task['id']}: writes must be a list of non-empty strings")
        if not all(isinstance(text, str) for text in texts):
            raise ValueError(f"task {task['id']}: title, done_when and text must be strings")
        entries = [entry.strip().strip('/') for entry in writes]
        # An entry that is the risky folder itself (db/migrations for **/migrations/**) matches with its slash.
        paths = [entry for entry in entries if review_coverage.risk_matches(risky, [entry, entry + '/'], '')[0]]
        words = review_coverage.risk_matches(risky, [], ' '.join(texts))[1]
        rest = [entry for entry in entries if entry not in paths]
        reaches = [name for name in risky_files if _in_write_set(name, rest)]
        rows.append({'id': task['id'], 'risky': bool(paths or words), 'paths': paths, 'keywords': words,
                     'reaches': reaches[:REACHES_SHOWN],
                     **({'reaches_total': len(reaches)} if len(reaches) > REACHES_SHOWN else {})})
    return rows


def record_verification(path: Path, task_id: str, data: dict, expected: dict, replace: str | None = None) -> None:
    """Persist a successful verification on the same task while it is still running."""
    if not data['ok'] or not data['one_commit'] or not data['worktree']:
        raise ValueError('recording verification requires a successful one-commit worktree check')
    with locked_queue(path):
        queue = read_queue(path)
        task = _find(queue, task_id)
        allowed = ('done', 'held', 'reviewing', 'running') if replace else ('running',)
        if task != expected or task['status'] not in allowed:
            raise ValueError(f'task {task_id} changed during verification or is not in an allowed status')
        if (resolved_commit(Path(data['worktree']), 'HEAD') != data['head']
                or _git(Path(data['worktree']), 'status', '--porcelain', '--untracked-files=all').stdout):
            raise ValueError('worktree moved or changed during verification')
        task.setdefault('verifications', [])
        if any(entry['head'] == data['head'] and not entry.get('superseded_by')
               for other in queue['tasks'] if other['id'] != task_id for entry in other.get('verifications', [])):
            raise ValueError('commit already verifies another task')
        if replace:
            old = next((entry for entry in task['verifications'] if entry['head'] == replace
                        and not entry.get('superseded_by')), None)
            if old is None or review_coverage.ancestor(Path(data['worktree']), replace, data['head']):
                raise ValueError('replacement must identify a recorded commit rewritten out of the verified history')
            old['superseded_by'] = data['head']
            data['replaces'] = replace
            for review in task.get('reviews', []):
                review.setdefault('superseded_by', data['head'])
            if (queue.get('policy') or {}).get('review_each_task', True):
                set_status(task, 'reviewing')
        previous = next((entry for entry in task['verifications'] if entry['head'] == data['head']
                         and not entry.get('superseded_by')), None)
        if previous is None:
            task['verifications'].append(data)
        else:
            immutable = ('base', 'head', 'files', 'worktree', 'one_commit', 'task', 'prechecks')
            if any(previous.get(key) != data.get(key) for key in immutable):
                raise ValueError(f'verification for {data["head"]} already recorded with different evidence')
            previous['checks'] = data['checks']
            if 'red_green' in data:
                previous['red_green'] = data['red_green']
        task['committed'] = True
        write_queue(path, queue)


def update_check_evidence(path: Path, task_id: str, head: str, reference: str,
                          precheck: int | None = None, result: str | None = None) -> None:
    """Record an adjudicated worker check or precheck against a previously verified commit."""
    if not reference.strip():
        raise ValueError('check evidence requires a reference or report')
    with locked_queue(path):
        data = read_queue(path)
        task = _find(data, task_id)
        evidence = next((entry for entry in task.get('verifications', []) if entry['head'] == head
                         and not entry.get('superseded_by')), None)
        if evidence is None:
            raise ValueError(f'no current verification for task {task_id} at {head}')
        if precheck is None:
            evidence['worker_check_reference'] = reference
        else:
            if precheck not in [check['index'] for check in evidence.get('prechecks', [])] or result not in ('GO', 'BLOCKED'):
                raise ValueError('precheck must be applicable and result must be GO or BLOCKED')
            evidence.setdefault('precheck_results', {})[str(precheck)] = {'result': result, 'reference': reference}
        write_queue(path, data)


def record_question(path: Path, task_id: str, question: str, answer: str | None = None) -> None:
    if not question.strip() or (answer is not None and not answer.strip()):
        raise ValueError('question and provided answer must be non-empty')
    with locked_queue(path):
        data = read_queue(path)
        task = _find(data, task_id)
        questions = task.setdefault('questions', [])
        if not isinstance(questions, list):
            raise ValueError('existing task questions must be a list')
        found = next((row for row in questions if isinstance(row, dict) and row.get('question') == question), None)
        if found is None:
            if answer is not None:
                raise ValueError('record the question before answering it')
            questions.append({'question': question, 'answer': None})
        elif answer is not None:
            found['answer'] = answer
        write_queue(path, data)


def open_questions(task: dict) -> list:
    questions = task.get('questions') or []
    if not isinstance(questions, list):
        questions = [questions]
    result = [q for q in questions if not isinstance(q, dict) or not q.get('answer')]
    if task.get('question') and not task.get('answer'):
        result.append(task['question'])
    return result


def queue_report(data: dict, progress: dict | None = None) -> dict:
    """Structured summary, preserving the coordinator's recorded questions and review outcomes."""
    grouped: dict[str, list[dict]] = {}
    counts: dict[str, int] = {}
    pending: list[dict] = []
    questions: list[dict] = []
    reviews = {'count': 0, 'blocking': 0, 'fix_before_deploy': 0, 'low': 0}
    for task in data.get('tasks', []):
        status = task['status']
        counts[status] = counts.get(status, 0) + 1
        unresolved = [check['index'] for entry in task.get('verifications', []) if not entry.get('superseded_by')
                      for check in entry.get('prechecks', [])
                      if entry.get('precheck_results', {}).get(str(check['index']), {}).get('result') != 'GO']
        row = {'id': task['id'], 'line': task.get('line', ''), 'status': status, 'title': task.get('title', ''),
               'note': task.get('note', ''), 'starts': task.get('starts', 0), 'fixup_rounds': task.get('fixup_rounds', 0),
               'held': bool(task.get('held')), 'waits_for': task.get('waits_for'),
               'commits': [entry['head'] for entry in task.get('verifications', []) if not entry.get('superseded_by')],
               'unresolved_prechecks': unresolved, 'open_questions': open_questions(task),
               'reviewers': next((review.get('reviewers', []) for review in reversed(task.get('reviews', []))
                                  if not review.get('superseded_by')), [])}
        grouped.setdefault(row['line'], []).append(row)
        if status not in ('done', 'closed', 'skipped', 'held'):
            pending.append(row)
        question_rows = open_questions(task)
        if not question_rows and status in ('needs_decision', 'blocked', 'external') and task.get('note'):
            question_rows.append(task['note'])
        questions.extend({'task': task['id'], 'question': q} for q in question_rows)
        for review in task.get('reviews', []):
            reviews['count'] += 1
            for key in ('blocking', 'fix_before_deploy', 'low'):
                reviews[key] += review.get(key, 0)
    line_states = {}
    for line, rows in grouped.items():
        states = {row['status'] for row in rows}
        if states & {'running', 'reviewing', 'fixup'}:
            state = 'active'
        elif any(row['open_questions'] or row['unresolved_prechecks'] or row['waits_for'] for row in rows):
            state = 'waiting'
        elif states == {'done'}:
            state = 'done'
        elif states <= {'done', 'held'} and 'held' in states:
            state = 'held'
        elif states <= {'done', 'closed', 'held', 'skipped', 'needs_decision', 'blocked', 'external', 'failed'}:
            state = 'stopped'
        else:
            state = 'pending'
        line_states[line] = {'status': state, 'done': sum(row['status'] == 'done' for row in rows), 'total': len(rows)}
    return {'counts': counts, 'lines': grouped, 'line_states': line_states, 'pending': pending, 'questions': questions,
            'legacy_questions': data.get('questions', []), 'reviews': reviews, 'next_actions': next_actions(data),
            'progress': {key: progress.get(key) for key in ('run', 'status', 'lines', 'reviews', 'finished')}
            if progress is not None else None}


def pure_base_merge(repo: Path, head: str, base: str) -> bool:
    """A clean automatic merge of the target base adds no task change requiring a separate task verification."""
    parents = _git(repo, 'show', '-s', '--format=%P', head).stdout.split()
    if len(parents) != 2 or not review_coverage.ancestor(repo, parents[1], base):
        return False
    merged = _git(repo, 'merge-tree', '--write-tree', parents[0], parents[1], ok=(0, 1))
    lines = merged.stdout.splitlines()
    return (merged.returncode == 0 and bool(lines) and
            lines[0] == _git(repo, 'rev-parse', f'{head}^{{tree}}').stdout.strip())


def publication(data: dict, repo: Path, line: str, branch: str, base: str, worktree: Path,
                evidence: list[dict]) -> dict:
    """Conservative local publication eligibility, never a push or a merge authorization."""
    config = data.get('policy') or {}
    mode = config.get('push', 'hold')
    tasks = [task for task in data.get('tasks', []) if task.get('line') == line]
    current = review_coverage.scope(repo, base, branch)
    review = review_coverage.coverage(repo, current, evidence)
    reasons = []
    if not data.get('policy'):
        reasons.append('no approved queue publication policy recorded')
    if config.get('pr_base') != base:
        reasons.append('target base differs from the approved run base')
    if mode not in ('backup', 'pr'):
        reasons.append('push policy holds publication')
    if not tasks or any(task.get('held') or task['status'] == 'held' for task in tasks):
        reasons.append('line is missing or held')
    text = ' '.join(task.get(key, '') for task in tasks for key in ('title', 'done_when'))
    paths, words = review_coverage.risk_matches(config.get('risky', {}),
                                               changed_files(repo, current['merge_base'], current['head']), text)
    if paths or words:
        reasons.append('actual changes or task text match the approved risky policy; hold for cross-check')
    if mode == 'pr' and any(task['status'] != 'done' for task in tasks):
        reasons.append('not every task is done')
    if any(open_questions(task) or (task.get('waits_for') and mode == 'pr') for task in tasks):
        reasons.append('open question or waiting event')
    if data.get('questions'):
        # Legacy free-form question tables cannot prove that all decisions for this line were answered.
        reasons.append('queue has legacy question records; adjudication required')
    if resolved_commit(worktree, 'HEAD') != current['head']:
        reasons.append('worktree HEAD does not match branch')
    if _git(worktree, 'status', '--porcelain', '--untracked-files=all').stdout:
        reasons.append('worktree is dirty')
    verified = set()
    for task in tasks:
        if mode == 'backup' and task['status'] != 'done':
            continue  # only already completed commits may be backed up
        entries = [entry for entry in task.get('verifications', []) if not entry.get('superseded_by')]
        if not entries:
            reasons.append(f"{task['id']}: no recorded task verification")
        if config.get('review_each_task', True):
            last = (task.get('reviews') or [{}])[-1]
            reviewers = set(last.get('reviewers', []))
            tier = task.get('tier')
            need = reviews_needed(config, tier)
            fallback = last.get('single_fallback') and 'ap-reviewer' in reviewers and last.get('note')
            if (last.get('superseded_by') or tier is None or (len(reviewers) < need and not fallback)
                    or last.get('blocking') or last.get('fix_before_deploy')):
                reasons.append(f"{task['id']}: required task review evidence is incomplete")
        for entry in entries:
            if not entry.get('ok') or not review_coverage.ancestor(repo, entry['head'], current['head']):
                reasons.append(f"{task['id']}: outdated or failed verification")
                continue
            verified.add(entry['head'])
            if entry.get('checks', {}).get('worker_checks') and not entry.get('worker_check_reference'):
                reasons.append(f"{task['id']}: worker check evidence missing")
            outcomes = entry.get('precheck_results', {})
            for check in entry.get('prechecks', []):
                if outcomes.get(str(check['index']), {}).get('result') != 'GO':
                    reasons.append(f"{task['id']}: precheck {check['index']} is not GO")
    unverified = set(current['commits']) - verified
    if not (set(current['commits']) & verified) or any(not pure_base_merge(repo, head, current['base']) for head in unverified):
        reasons.append('branch contains no verified task commits or contains unverified commits')
    if preflight.load_config(worktree)['checks']:
        code, message = preflight.preflight_status(worktree, require_full=True)
        if code:
            reasons.append(message)
    if not review['ready']:
        reasons.append('review coverage incomplete')
    conflicts = _merge_conflicts(repo, current['base'], current['head'])
    if conflicts:
        reasons.append('base merge conflicts: ' + ', '.join(conflicts))
    return {'line': line, 'branch': branch, 'head': current['head'], 'base_branch': base, 'mode': mode,
            'eligible': not reasons, 'reasons': reasons, 'review': review}
