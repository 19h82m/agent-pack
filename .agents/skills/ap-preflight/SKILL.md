---
name: ap-preflight
description: "Run the project's declared CI checks (config/ci-checks.json) from this worktree before pushing"
disable-model-invocation: true
---

Use the user's task input as command arguments; interpret $ARGUMENTS as that input.

Run the project's declared CI checks before pushing:

1. Run `python3 -B scripts/preflight.py` from the current worktree (or pass `--path <changed-file>` for path-scoped checks).
2. Report each check's `PASS` / `FAIL` / `SKIP` line verbatim.
3. If any check fails, stop and fix the root cause before pushing.
4. Before a push or a pull request, also run `python3 -B scripts/preflight.py --conflicts`: a trial merge (git merge-tree, worktree untouched) of HEAD with `origin/<pr_base>` and with the head of every other open pull request (`gh pr list`). A `CONFLICT` with the base exits 1: rebase first; generated files (sync state, the AGENTS.md block, client configs) are regenerated with `python3 scripts/sync_agents.py`, not merged by hand. A `WARN` about an open pull request means the one merged second must rebase right after the first merge. Once a pull request is open, `--check-pr` checks its base and checks and prints `BEHIND` when the base has newer commits and requires up-to-date branches (rebase, even without a conflict). Once a pull request is open, `--review-needed` says whether its branch gets an external review before merge (`review_before_merge`; step 7a of the ap-docs-sync-before-push skill runs it).
5. If `config/ci-checks.json` has no checks yet, fall back to the checks named in `AGENTS.md`, `README.md` or `.github/workflows/`.

Settings (`config/ci-checks.json`, project-owned): `pr_base`, `review_before_merge` (`code`, `all` or `off`; not set is off; read as the base branch has it), `workflow` (the CI workflow file whose commands the checks should match; doctor warns on a difference) and `checks`, a list of `{name, command, install, paths, timeout_seconds}`. `command` and each `install` step run through the shell in the worktree; `paths` (globs) limits a check to changed files; `timeout_seconds` (default 900) applies to each step, and a step that runs longer fails as timed out with its whole process group killed.

Trust: these commands run with your rights, as the project's CI would. In a repository you did not write, read `config/ci-checks.json` (and a diff that changes it) before running preflight.
