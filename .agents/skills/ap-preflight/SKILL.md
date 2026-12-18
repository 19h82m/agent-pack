---
name: ap-preflight
description: "Run the project's declared CI checks (config/ci-checks.json) from this worktree before pushing"
disable-model-invocation: true
---

Use the user's task input as command arguments; interpret $ARGUMENTS as that input.

Run the project's declared CI checks before pushing:

1. Run `python3 -B scripts/preflight.py` from the current worktree (or pass `--path <changed-file>` for path-scoped checks). Each run stamps the worktree's Git tree SHA into `.git/agent-pack-preflight.json`; `python3 -B scripts/preflight.py --status` checks whether that result is still fresh (0 fresh PASS, 1 fresh FAIL, 2 stale, all-skipped or not run; add `--require-full` to reject a partial `--path` PASS with exit 2).
2. Report each check's `PASS` / `FAIL` / `SKIP` line verbatim.
3. If any check fails, stop and fix the root cause before pushing.
4. Before a push or a pull request, and once a pull request is open, follow steps 7, 7a and 8 of the ap-docs-sync-before-push skill: `preflight.py --conflicts` (a trial merge with the base and every other open pull request into the same base), `--check-pr --wait` (the base and the checks, waiting until they ended; `BEHIND`, step 8) and `--review-needed` (an external review: before the push without a number, before the merge with the PR's `<N>`).
5. If `config/ci-checks.json` has no checks yet, fall back to the checks named in `AGENTS.md`, `README.md` or `.github/workflows/`.

Settings (`config/ci-checks.json`, project-owned): `pr_base`, `review_before_merge` (`code`, `all` or `off`; not set is off; read as the base branch has it), `workflow` (the CI workflow file whose commands the checks should match; doctor warns on a difference) and `checks`, a list of `{name, command, install, paths, timeout_seconds}`. `command` and each `install` step run through the shell in the worktree; `paths` (globs) limits a check to changed files; `timeout_seconds` (default: the file's top-level `timeout_seconds`, 900) applies to each step, and a step that runs longer fails as timed out with its whole process group killed.

Trust: these commands run with your rights, as the project's CI would. In a repository you did not write, read `config/ci-checks.json` (and a diff that changes it) before running preflight.
