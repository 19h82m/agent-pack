#!/usr/bin/env python3
"""The pack's CI checks on this machine, before a push. From a clean checkout of HEAD (what a push sends, not the working
tree), the oldest supported Python (VERSIONS[0], through uv, which fetches it; --all: each Python in VERSIONS, the
oldest supported and the newest stable, as CI does: about 33 s against 59 s on the pack, user decision 2026-12-11) runs the
unit tests (in parallel, with pytest-xdist through uv; a project without them skips this), then doctor.py, the memory checker, the synchronization check and a check that the checkout stayed clean, as
.github/workflows/pack-ci.yml does; the versions run side by side, each in its own checkout. ruff and mypy run where
the project has ruff.toml; --lint runs only those two, in the working tree, and is how pack-ci.yml runs them, so their
versions (RUFF, MYPY) and paths are set here alone. In the pack's repository ci/check_changelog.py checks the branch against
origin/<PR base>. Exit 0 when every step passed; a step that could not
run (no uv) is NOT RUN and fails the run. Standard library only."""
import argparse
import ast
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import preflight

ROOT = Path(__file__).resolve().parents[1]
# The oldest supported Python and the newest stable one; raise the second when a new Python is released.
VERSIONS = ('3.11', '3.14')
# The one ruff pin: pack-ci.yml runs ruff through --lint, so a new ruff release does not fail an unchanged commit.
RUFF = 'ruff@0.15.0'
TYPESCRIPT = 'typescript@5.8.3'
# mypy checks only the fully annotated modules (#20); add a module here once it passes these flags. typecheck reads
# this list from the checked commit's copy of this file (checked_typed), so keep it a literal tuple. Imported modules
# are read for their types but not reported (--follow-imports=silent), so a module outside TYPED is not reported.
MYPY = 'mypy@2.4.1'
MYPY_ARGS = ('--python-version', '3.11', '--follow-imports=silent', '--check-untyped-defs', '--disallow-untyped-defs')
TYPED = ('scripts/agent_model_guard.py', 'scripts/agent_runners.py', 'scripts/auto_clear.py', 'scripts/bootstrap.py',
         'scripts/bootstrap_claude_memory.py', 'scripts/check_clients.py', 'scripts/check_levels.py',
         'scripts/check_memory.py', 'scripts/clear_handoff.py', 'scripts/cli.py', 'scripts/clients.py',
         'scripts/context_watch.py', 'scripts/cross_check.py', 'scripts/cross_check_common.py',
         'scripts/cross_check_config.py', 'scripts/cross_check_final.py', 'scripts/cross_check_launch.py',
         'scripts/cross_check_prompts.py', 'scripts/cross_check_runner.py', 'scripts/cross_check_status.py',
         'scripts/cross_check_worktree.py',
         'scripts/day.py', 'scripts/dependency_cooldown.py', 'scripts/doctor.py', 'scripts/irreversible_guard.py',
         'scripts/local_ci.py', 'scripts/manager.py', 'scripts/new_session.py', 'scripts/note_context.py', 'scripts/notify.py',
         'scripts/output_redact.py', 'scripts/preflight.py', 'scripts/projects.py', 'scripts/queue_state.py',
         'scripts/queue_workflow.py', 'scripts/redact.py', 'scripts/review_bench.py', 'scripts/review_coverage.py',
         'scripts/review_package.py',
         'scripts/run_progress.py', 'scripts/run_usage.py', 'scripts/search_index.py', 'scripts/session_guard.py',
         'scripts/session_work.py', 'scripts/sessions.py', 'scripts/size_budget.py', 'scripts/skill_shell_guard.py',
         'scripts/statusline.py', 'scripts/sync_agents.py', 'scripts/sync_backups.py', 'scripts/tidy.py',
         'scripts/usage_ledger.py', 'scripts/usage_windows.py', 'scripts/worktrees.py')
# Scripts mypy does not check yet: a new script goes to TYPED or here, and test_local_ci fails until it does (#250).
UNTYPED = ()
# pytest with pytest-xdist runs the unittest suites in parallel (-n auto: about 55 s to 11 s for scripts/); uv adds
# them to each Python's run, so the pack and the projects stay standard library only. pack-ci.yml repeats these pins.
PYTEST = ('pytest==9.2.0', 'pytest-xdist==3.8.0')
PYTEST_ARGS = ('-B', '-m', 'pytest', '-q', '-n', 'auto', '-p', 'no:cacheprovider')
# The pack's plugin tests and public-content guard; a project that bootstrap copied this into has neither.
PLUGIN_TESTS = 'plugins/fleet-board/scripts'
PLUGIN_TSCONFIG = 'plugins/fleet-board/tsconfig.json'
PUBLIC_CHECK = 'ci'


def step(argv: list[str], cwd: Path, env: dict[str, str] | None = None) -> tuple[bool, str]:
    """(passed, output) of one command; the untracked-files listing passes only when it lists nothing."""
    done = subprocess.run(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    untracked = argv[1:3] == ['ls-files', '--others']
    return done.returncode == 0 and not (untracked and done.stdout.strip()), done.stdout


def public_env() -> dict[str, str] | None:
    """The environment of the public check: the checkout lacks the untracked deny list, so it names ROOT's."""
    words = ROOT / '.private-words'
    return {**os.environ, 'AGENT_PACK_PRIVATE_WORDS': str(words)} if words.is_file() else None


def steps(python: list[str], checkout: Path = ROOT) -> list[tuple[str, list[str]]]:
    """(name, argv) of what one Python runs in checkout, in order; the last five are pack-ci.yml's fresh-checkout
    checks. The plugin and public steps run where the checked commit has them."""
    plugins = [('plugin tests', [*python, *PYTEST_ARGS, PLUGIN_TESTS])]
    public = [('guard tests', [*python, '-B', '-m', 'unittest', 'discover', '-s', PUBLIC_CHECK, '-p', 'test_*.py']),
              ('public check', [*python, '-B', f'{PUBLIC_CHECK}/check_public.py'])]
    # A project has no pack tests (bootstrap.PACK_ONLY); both run doctor.py, as the workflow agent-pack.yml does.
    tests = [('tests', [*python, *PYTEST_ARGS, 'scripts'])] if any((checkout / 'scripts').glob('test_*.py')) else []
    return [*tests,
            *(plugins if (checkout / PLUGIN_TESTS).is_dir() else []),
            *(public if (checkout / PUBLIC_CHECK / 'check_public.py').is_file() else []),
            ('doctor', [*python, '-B', 'scripts/doctor.py']),
            ('memory', [*python, '-B', 'scripts/check_memory.py']),
            ('sync', [*python, '-B', 'scripts/sync_agents.py', '--check']),
            ('clean tree', ['git', 'diff', '--exit-code']),
            ('no new files', ['git', 'ls-files', '--others', '--exclude-standard'])]


def job(version: str, checkout: Path) -> tuple[str, str, str]:
    """(label, status, detail) of one Python's steps in its checkout; it stops at the first step that fails."""
    uv = shutil.which('uv')
    if not uv:
        return f'python {version}', 'NOT RUN', 'uv is not installed (https://docs.astral.sh/uv/)'
    done: list[str] = []
    python = [uv, 'run', '--no-project', '--python', version, *(f'--with={package}' for package in PYTEST), 'python']
    for name, argv in steps(python, checkout):
        passed, output = step(argv, checkout, public_env() if name == 'public check' else None)
        if not passed:
            tail = '\n'.join(output.rstrip().splitlines()[-30:])
            return f'python {version}', 'FAILED', f"at {name} (after {', '.join(done) or 'nothing'}):\n{tail}"
        done.append(name)
    return f'python {version}', 'OK', ', '.join(done)


def lint(checkout: Path) -> tuple[str, str, str]:
    """ruff on the pack's scripts, plugins and ci, where the project has ruff.toml (projects do not get one)."""
    if not (checkout / 'ruff.toml').is_file():
        return 'ruff', 'SKIP', 'no ruff.toml'
    uv = shutil.which('uv')
    if not uv:
        return 'ruff', 'NOT RUN', 'uv is not installed'
    paths = ['scripts', 'plugins', *([PUBLIC_CHECK] if (checkout / PUBLIC_CHECK).is_dir() else [])]
    passed, output = step([uv, 'tool', 'run', RUFF, 'check', *paths], checkout)
    return 'ruff', 'OK' if passed else 'FAILED', ' '.join(paths) if passed else output.rstrip()


def typecheck(checkout: Path) -> tuple[str, str, str]:
    """mypy on the annotated modules in the checked commit's TYPED, where the project has ruff.toml (the pack's
    repository only)."""
    if not (checkout / 'ruff.toml').is_file():
        return 'mypy', 'SKIP', 'no ruff.toml'
    uv = shutil.which('uv')
    if not uv:
        return 'mypy', 'NOT RUN', 'uv is not installed'
    try:
        typed = checked_typed(checkout)
    except ValueError as error:   # literal_eval of a non-literal raises ValueError too
        return 'mypy', 'FAILED', f'TYPED in the checked scripts/local_ci.py: {error or "not a literal tuple"}'
    if typed is None:
        return 'mypy', 'SKIP', 'no TYPED in the checked scripts/local_ci.py'
    missing = [path for path in typed if not (checkout / path).is_file()]
    if missing:   # a checkout of HEAD: a new module counts once committed; --lint reads the working tree
        return 'mypy', 'FAILED', 'missing from the checked tree (a new module counts once committed): ' + ', '.join(missing)
    passed, output = step([uv, 'tool', 'run', MYPY, *MYPY_ARGS, *typed], checkout)
    return 'mypy', 'OK' if passed else 'FAILED', f'{len(typed)} modules' if passed else output.rstrip()


def checked_typed(checkout: Path) -> tuple[str, ...] | None:
    """The TYPED list of checkout's own scripts/local_ci.py, so --ref <older commit> checks the modules that commit
    listed, not this checkout's; None when the file or its TYPED is missing (a commit from before mypy, #131).
    ValueError when the file cannot be read or parsed, or TYPED is not a literal tuple of path strings."""
    try:
        tree = ast.parse((checkout / 'scripts' / 'local_ci.py').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except (OSError, SyntaxError, UnicodeDecodeError) as error:
        raise ValueError(f'cannot read it: {error}') from error
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):   # narrows the type for mypy; the other statements had no targets
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if any(isinstance(t, ast.Name) and t.id == 'TYPED' for t in targets) and node.value:
            value = ast.literal_eval(node.value)
            if not (isinstance(value, tuple) and all(isinstance(path, str) for path in value)):
                raise ValueError('TYPED is not a tuple of path strings')
            return value
    return None


def tsx_check(checkout: Path) -> tuple[str, str, str]:
    """tsc --noEmit on fleet-board TSX and tests where the checkout has plugins/fleet-board/tsconfig.json.
    The native claude-code/testing runtime is bundled in Claude Code and not available as a standalone package."""
    if not (checkout / PLUGIN_TSCONFIG).is_file():
        return 'fleet-board tsc', 'SKIP', f'no {PLUGIN_TSCONFIG}'
    npx = shutil.which('npx')
    if not npx:
        return 'fleet-board tsc', 'NOT RUN', 'npx is not installed'
    passed, output = step([npx, '--yes', '-p', TYPESCRIPT, 'tsc', '--noEmit', '-p', PLUGIN_TSCONFIG], checkout)
    return 'fleet-board tsc', 'OK' if passed else 'FAILED', PLUGIN_TSCONFIG if passed else output.rstrip()


def changelog_check(checkout: Path) -> tuple[str, str, str]:
    """ci/check_changelog.py against origin/<PR base> where the checkout has it (the pack's own repository)."""
    if not (checkout / PUBLIC_CHECK / 'check_changelog.py').is_file():
        return 'changelog', 'SKIP', f'no {PUBLIC_CHECK}/check_changelog.py'
    base = f'origin/{preflight.resolved_pr_base(ROOT) or "main"}'
    passed, output = step([sys.executable, '-B', f'{PUBLIC_CHECK}/check_changelog.py', '--base', base], checkout)
    return 'changelog', 'OK' if passed else 'FAILED', f'against {base}' if passed else output.rstrip()

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--ref', default='HEAD', help='the commit to check (default HEAD)')
    parser.add_argument('--lint', action='store_true', help='run only ruff and mypy, in the working tree (what CI runs)')
    parser.add_argument('--all', action='store_true', help='each Python in VERSIONS, not only the oldest (CI runs all)')
    args = parser.parse_args(argv)
    if args.lint:
        found = [lint(ROOT), typecheck(ROOT)]
        for label, status, detail in found:
            print(f'{status:8} {label}: {detail}')
        return 1 if any(status in ('FAILED', 'NOT RUN') for _, status, _ in found) else 0
    base = Path(tempfile.mkdtemp(prefix='agent-pack-ci-'))
    versions = VERSIONS if args.all else VERSIONS[:1]
    checkouts = [base / version for version in versions]
    try:
        for checkout in checkouts:
            subprocess.run(['git', '-C', str(ROOT), 'worktree', 'add', '-q', '--detach', str(checkout), args.ref],
                           check=True)
        with ThreadPoolExecutor(len(versions) + 4) as pool:
            linted = pool.submit(lint, checkouts[0])
            checked = pool.submit(typecheck, checkouts[0])
            typed = pool.submit(tsx_check, checkouts[0])
            logged = pool.submit(changelog_check, checkouts[0])
            found = [*pool.map(job, versions, checkouts), linted.result(), checked.result(), typed.result(),
                     logged.result()]
    finally:
        for checkout in checkouts:
            if checkout.exists():
                subprocess.run(['git', '-C', str(ROOT), 'worktree', 'remove', '--force', str(checkout)],
                               capture_output=True)
        shutil.rmtree(base, ignore_errors=True)
    for label, status, detail in found:
        print(f'{status:8} {label}: {detail}')
    failed = [label for label, status, _ in found if status in ('FAILED', 'NOT RUN')]
    print('local CI: ' + (f"failed ({', '.join(failed)})" if failed else 'passed'))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
