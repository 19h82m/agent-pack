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
4. If `config/ci-checks.json` has no checks yet, fall back to the checks named in `AGENTS.md`, `README.md` or `.github/workflows/`.
