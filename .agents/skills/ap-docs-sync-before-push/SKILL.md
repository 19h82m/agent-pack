---
name: ap-docs-sync-before-push
description: Keep docs, rules, skills and adapters for Claude Code, Codex, OpenCode and Antigravity current before finishing, committing, pushing or opening a PR, and write a commit message that a later agent can search.
---

# Docs and agent pack gate

1. Scan git status, diff and commits against the relevant base.
2. Update existing README.md and docs/shared-agent-context.md when behavior or configuration changes.
3. Update canonical rules/skills and the human-written AGENTS.md index when relevant. Keep substantive shared notes in docs/agent-memory/; note-only edits do not require product documentation changes.
4. Review python3 -B scripts/sync_agents.py --preview, then run python3 scripts/sync_agents.py, then python3 scripts/sync_agents.py --check. Resolve conflicts; never overwrite generated outputs to bypass a conflict. Changing runs print a local backup ID; use --rollback ID for guarded recovery, following docs/shared-agent-context.md.
5. Run `python3 -B scripts/preflight.py` when `config/ci-checks.json` declares checks, plus `python3 -B scripts/check_memory.py` (under a second; it also warns when a code change leaves a note's Paths stale), and the unit tests: in the pack repository, while working, the test files that cover the modules you changed (`rg -l '<module>' scripts/test_*.py`, then `python3 -B -m unittest <test module>` in `scripts/`), not the whole suite, since `local_ci.py` below runs it on both Python versions; and when the change touches `plugins/fleet-board/`, `claude plugin test plugins/fleet-board` (the panel's TSX tests, which neither CI nor `local_ci.py` runs); in a project its own tests and `python3 -B scripts/doctor.py` (the pack's tests are not installed there); after the commit, before the push, run `python3 -B scripts/local_ci.py` (the CI steps from a clean checkout of HEAD with Python 3.11 and the newest; NOT RUN counts as failed).
6. Write the commit message as in "Commit message" below.
7. Before an authorized push, commit the synchronized change set and emit this report. Do not push until all relevant items pass. For pull requests, read the target base with `python3 -B scripts/preflight.py --pr-base` (from `config/ci-checks.json`, falling back to `config/parallel.json`) for every compare link, and once a PR is open run `python3 -B scripts/preflight.py --check-pr` — report "do not merge" if the base differs, any started check is not green or none has started yet (a check named in `no_runner_wait_minutes` of `config/ci-checks.json` stops blocking once GitHub cancelled it or it waited that long for a runner; the script prints it as `SKIPPED, no runner`, and the PR says so) (right after a push `gh pr checks --watch` may return before GitHub registers the checks). Before the push and before opening a PR, run `python3 -B scripts/preflight.py --conflicts`: it trial-merges HEAD with `origin/<pr_base>` and with every other open PR. A CONFLICT with the base fails: rebase first (regenerate generated files with sync_agents.py instead of merging them by hand). A WARN about an open PR means whichever merges second must rebase; name the overlap in the PR description.
7a. Before a PR merges (a merge condition, not a push condition): once it is open and `--check-pr` confirmed its base, run `python3 -B scripts/preflight.py --review-needed <N>` with the PR's number: it compares the PR's own base and head (`gh pr view`), not this checkout's. It reads `review_before_merge` of the project's `config/ci-checks.json` as the PR's base branch has it, so a branch cannot turn off its own review (`code`: every branch that changes more than documentation, a moved file counting by its old path too; `all`; `off`, or not set); exit 1 (a malformed setting, an unreadable base or head) keeps the merge pending until fixed. On `review: needed`, start the external review in the background while CI runs: pipe a brief (the range `<merge base>..<head>` with the two full SHAs it printed; what the PR is for; and the request to rank findings blocking, fix before deploy or low, with those that need the user's decision apart) to `python3 -B scripts/cross_check.py review --step queue.task-review --ref <head> --author <the client that wrote the branch's commits: claude, codex, antigravity or opencode> --output <a file outside the repository>`; it reads the commit, not the worktree. When stdout says `not independent` (the chain's first agent wrote the work), run it once more with `--second` set to the next agent of the chain that did not write it and `--fallback none`, so the author cannot answer again; when there is none or it does not answer, the first review counts, marked not independent. Exit 3 (the chain reached `subagent:ap-reviewer`, or no `config/agents.json`) or 1 (no external agent answered): Claude Code runs the `ap-reviewer` subagent on the same range with the same brief, other clients review the range themselves; report such a review as not independent; it counts for the merge, marked so in the PR comment (user decision 2026-12-10). The review counts only for the PR's current head: the commit in the answer's header must equal the head `--review-needed <N>` printed; run `--review-needed <N>` again before the merge: when its merge base or head differ from the reviewed ones, the earlier skip or review does not count. Check each finding against the code before acting on it, and say which you reject and why. A blocking or fix-before-deploy finding that holds means do not merge: fix it in a new commit on the branch, push, and review the new range again. Do not review twice: when every commit of the range already had an external review in this session (an `/ap-parallel` group or task review, a cross-check) and nothing was added since, name that review instead. Post the result as a PR comment (`Review: <agent>, N blocking, N fix before deploy, N low`, the low findings listed). `review: skipped` or `review: off`: say so in the report.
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

Before merge (step 7a), in the report that asks to merge: `--check-pr` OK, and the external review done for the current head with no open blocking or fix-before-deploy finding, or `skipped` or `off`. Ready to merge: yes / no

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
