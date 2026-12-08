---
name: ap-docs-sync-before-push
description: Keep docs, rules, skills and adapters for Claude Code, Codex, OpenCode and Antigravity current before finishing, committing, pushing or opening a PR, and write a commit message that a later agent can search.
---

# Docs and agent pack gate

1. Scan git status, diff and commits against the relevant base.
2. Update existing README.md and docs/shared-agent-context.md when behavior or configuration changes.
3. Update canonical rules/skills and the human-written AGENTS.md index when relevant. Keep substantive shared notes in docs/agent-memory/; note-only edits do not require product documentation changes.
4. Review python3 -B scripts/sync_agents.py --preview, then run python3 scripts/sync_agents.py, then python3 scripts/sync_agents.py --check. Resolve conflicts; never overwrite generated outputs to bypass a conflict. Changing runs print a local backup ID; use --rollback ID for guarded recovery, following docs/shared-agent-context.md.
5. Run `python3 -B scripts/preflight.py` when `config/ci-checks.json` declares checks, plus `python3 -B scripts/check_memory.py` while working, and the unit tests: in the pack repository `python3 -B -m unittest discover -s scripts -p 'test_*.py'`, and when the change touches `plugins/fleet-board/`, `claude plugin test plugins/fleet-board` (the panel's TSX tests, which neither CI nor `local_ci.py` runs); in a project its own tests and `python3 -B scripts/doctor.py` (the pack's tests are not installed there); after the commit, before the push, run `python3 -B scripts/local_ci.py` (the CI steps from a clean checkout of HEAD with Python 3.11 and the newest; NOT RUN counts as failed).
6. Write the commit message as in "Commit message" below.
7. Before an authorized push, commit the synchronized change set and emit this report. Do not push until all relevant items pass. For pull requests, read the target base with `python3 -B scripts/preflight.py --pr-base` (from `config/ci-checks.json`, falling back to `config/parallel.json`) for every compare link, and once a PR is open run `python3 -B scripts/preflight.py --check-pr` — report "do not merge" if the base differs, any started check is not green or none has started yet (a check named in `no_runner_wait_minutes` of `config/ci-checks.json` stops blocking once GitHub cancelled it or it waited that long for a runner; the script prints it as `SKIPPED, no runner`, and the PR says so) (right after a push `gh pr checks --watch` may return before GitHub registers the checks). Before the push and before opening a PR, run `python3 -B scripts/preflight.py --conflicts`: it trial-merges HEAD with `origin/<pr_base>` and with every other open PR. A CONFLICT with the base fails: rebase first (regenerate generated files with sync_agents.py instead of merging them by hand). A WARN about an open PR means whichever merges second must rebase; name the overlap in the PR description.
8. After a PR merges, update each of your other open PR branches at once, not when its turn to merge comes. When the base requires up-to-date branches (GitHub branch protection "strict"; `--check-pr` prints BEHIND), every one of them is blocked even without a conflict; otherwise rebase those that `--conflicts` reports. Rebase onto `origin/<pr_base>`, run sync, the tests and `local_ci.py`, then `git push --force-with-lease`.

Pre-push docs sync:
- [ ] Diff scanned
- [ ] Existing docs updated or N/A
- [ ] Rules, skills and AGENTS.md updated or N/A
- [ ] Agent pack synchronization check passes
- [ ] Tests pass
- [ ] No conflict with the base (`preflight.py --conflicts`); overlaps with open PRs named
- [ ] Sync committed
Ready to push: yes / no

## Commit message

A later agent finds the commit through `git blame`, `git log -S` or `git log --grep` and reads its message to learn why the code is as it is. Write what the diff cannot show; never retell the diff, which `git show` already gives.

- Subject: one line with the outcome (with the version first in a release commit, if the project does that).
- Body, scaled to the change: none for a typo, a few lines for a fix, up to about 30 lines for a design decision. Plain paragraphs or the labels below; leave out a label with nothing to say.
  - `Why:` the problem or request, and the cause found for a bug.
  - `Decision:` the approach and the constraints behind it; a user decision with its date.
  - `Rejected:` alternatives considered and why they lost.
  - `Verified:` the checks and tests run, with their result.
  - `Not verified:` what was not run or is still open, and known limits.
- Trailers at the end, each only when it applies: `Handoff: docs/agent-memory/sessions/<file>.md`, `Note: docs/agent-memory/<note>.md`, `Refs: <issue or task>`, then the co-author lines the client requires. They form one final block without an empty line, or Git does not read the lines above the gap as trailers.
- Name the files, functions, flags and error texts a search would use. No secrets, tokens, personal data or private session IDs.

Do not create commits or push unless authorized. If a sandbox prevents adapter installation, report the exact incomplete step; do not mark the gate ready.
