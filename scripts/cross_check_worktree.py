"""The read-only worktrees of cross-check runs and reviews: adding and removing them one at a time under a lock file,
the name of a review's worktree, and clean, which removes those no live process uses."""
import contextlib
import fcntl
import os
import shutil
import sys
import threading
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from cross_check_common import REVIEW_NAME, WORKTREE_LOCK_WAIT, RunError, git
from cross_check_config import reports_dir, worktrees_dir
from cross_check_status import alive, process_started, read_status
from review_bench import make_copy

# Worktrees


def listed_worktrees(repo: str | Path) -> list[Path]:
    return [Path(line[len('worktree '):]) for line in git(repo, 'worktree', 'list', '--porcelain').splitlines()
            if line.startswith('worktree ')]


@contextlib.contextmanager
def worktree_lock(repo: str | Path) -> Iterator[None]:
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


def remove_worktree(repo: str | Path, base: Path, path: Path) -> None:
    """Remove a worktree this script made; never one outside base."""
    with worktree_lock(repo):
        unlocked_remove_worktree(repo, base, path)


def unlocked_remove_worktree(repo: str | Path, base: Path, path: Path) -> None:
    if path.parent.resolve() != base.resolve():
        raise RunError(f'refusing to remove a worktree outside {base}: {path}')
    # Also a listed worktree whose folder is gone. No `git worktree prune`: it would remove the half made entry of a
    # worktree that anything else adds in this repository at that moment.
    if path.resolve() in [p.resolve() for p in listed_worktrees(repo)]:
        # Twice: a `git worktree add` that was killed leaves its entry locked.
        git(repo, 'worktree', 'remove', '--force', '--force', str(path))
    try:
        base.rmdir()
    except OSError:
        pass  # missing, or another run's worktree is in it


def discard_worktree(repo: str | Path, base: Path, path: Path) -> str | None:
    """remove_worktree at the end of a run or a review: a failure is the returned warning, since it must not replace a
    result that is already there."""
    try:
        remove_worktree(repo, base, path)
    except (RunError, OSError) as error:
        return f'the worktree {path} was not removed ({error}); remove it with python3 -B scripts/cross_check.py clean'
    return None


def add_worktree(repo: str | Path, base: Path, run: str, sha: str, patch: Path | None = None) -> Path:
    with worktree_lock(repo):
        return unlocked_add_worktree(repo, base, run, sha, patch)


def unlocked_add_worktree(repo: str | Path, base: Path, run: str, sha: str, patch: Path | None) -> Path:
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
        with contextlib.suppress(RunError, OSError):   # it must not replace an interruption
            unlocked_remove_worktree(repo, base, path)
        raise
    return path


COPY = '-copy'
# What Claude Code would apply of the reviewed, perhaps unmerged commit: hooks, allow rules and MCP servers.
PROJECT_SETTINGS = ('.claude/settings.json', '.claude/settings.local.json', '.mcp.json')


def add_copy(repo: Path, base: Path, name: str, sha: str) -> Path:
    """A copy of the repository at sha without later history (review_bench.make_copy), for /code-review, which needs Git
    commands; without the commit's PROJECT_SETTINGS, which its diff still shows. Its folder is in base, as the worktrees are, so usage_ledger.py counts the run as this project's."""
    work = base / f'{name}{COPY}'
    with worktree_lock(repo):   # remove_worktree of another run removes an empty base
        work.mkdir(parents=True)
    try:
        copy = make_copy(repo, sha, sha, work)
        for name in git(copy, 'ls-files', '--', *PROJECT_SETTINGS).splitlines():
            git(copy, 'update-index', '--skip-worktree', '--', name)   # git status does not show it as deleted
            (copy / name).unlink()
        return copy
    except BaseException as error:
        remove_copy(repo, work / 'copy')
        if not isinstance(error, (OSError, ValueError, RunError)):
            raise
        raise RunError(f'no copy of the repository for {sha}: {error}') from None


def remove_copy(repo: Path, copy: Path) -> None:
    """Remove a folder add_copy made, and base when nothing else is in it."""
    shutil.rmtree(copy.parent, ignore_errors=True)
    with contextlib.suppress(OSError, RunError), worktree_lock(repo):   # a busy lock must not lose a paid review
        copy.parent.parent.rmdir()


def review_name(now: datetime | None = None) -> str:
    """The worktree name of one review: its time, the pid and start time of the process that runs it (so that clean
    leaves the worktree of a live review, as of a live run) and the thread."""
    pid = os.getpid()
    return (f"review-{(now or datetime.now()).strftime('%Y%m%d-%H%M%S')}-{pid}-{process_started(pid) or 0}-"
            f"{threading.get_ident() % 10000}")


def clean(repo: Path, config: dict[str, Any]) -> list[Path]:
    """Remove the worktrees of runs and reviews that no process runs any more; a live one's worktree stays, also one
    whose status.json cannot say whether it lives. What stays for such a reason is a line on stderr."""
    base, reports = worktrees_dir(repo, config), reports_dir(repo, config)
    removed: list[Path] = []
    for work in sorted(base.glob(f'review-*{COPY}')):
        found = REVIEW_NAME.fullmatch(work.name.removesuffix(COPY))
        if found and not alive({'status': 'running', 'pid': int(found[1]), 'pid_started': int(found[2]) or None}):
            remove_copy(repo, work / 'copy')
            removed.append(work)
    for path in listed_worktrees(repo):
        if path.parent.resolve() == base.resolve():
            status_file = reports / path.name / 'status.json'
            try:
                if status_file.is_file() and alive(read_status(status_file.parent)):
                    continue
            except (OSError, ValueError, RecursionError, AttributeError) as error:  # AttributeError: not an object
                print(f'warning: {path} stays: {status_file} cannot be read ({error}); when no run uses it: '
                      f'git worktree remove --force {path}', file=sys.stderr)
                continue
            found = REVIEW_NAME.fullmatch(path.name)
            if found and alive({'status': 'running', 'pid': int(found[1]), 'pid_started': int(found[2]) or None}):
                continue
            try:
                remove_worktree(repo, base, path)
            except (RunError, OSError) as error:
                print(f'warning: {path} was not removed: {error}', file=sys.stderr)
                continue
            removed.append(path)
    return removed
