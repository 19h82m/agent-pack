---
name: ap-docs-sync-before-push
description: Keep docs, rules, skills and adapters for Claude Code, Codex, OpenCode and Antigravity current before finishing, committing, pushing or opening a PR, and write a commit message that a later agent can search.
---

# Docs and agent pack gate

1. Scan git status, diff and commits against the relevant base.
2. Update existing README.md and docs/shared-agent-context.md when behavior or configuration changes.
3. Update canonical rules/skills and the human-written AGENTS.md index when relevant. Keep substantive shared notes in docs/agent-memory/; note-only edits do not require product documentation changes. For a large diff, Claude Code can hand steps 2-3 to the read-only `ap-docs-sync` subagent (the diff or range named), which returns the stale places with the exact edits; apply them yourself.
4. Review python3 -B scripts/sync_agents.py --preview, then run python3 scripts/sync_agents.py, then python3 scripts/sync_agents.py --check. Resolve conflicts; never overwrite generated outputs to bypass a conflict. Changing runs print a local backup ID; use --rollback ID for guarded recovery, following docs/shared-agent-context.md.
5. Run `python3 -B scripts/preflight.py` when `config/ci-checks.json` declares checks, plus `python3 -B scripts/check_memory.py` (under a second; it also warns when a code change leaves a note's Paths stale), and the unit tests: in the pack repository, while working, the test files that cover the modules you changed (`rg -l '<module>' scripts/test_*.py`, then `python3 -B -m unittest <test module>` in `scripts/`), not the whole suite, since `local_ci.py` below runs it (on Python 3.11; CI on the pull request adds the newest); and when the change touches `plugins/fleet-board/`, `claude plugin test plugins/fleet-board` (the panel's TSX tests, which neither CI nor `local_ci.py` runs); in a project its own tests and `python3 -B scripts/doctor.py` (the pack's tests are not installed there); after the commit, before the push, run `python3 -B scripts/local_ci.py` (the CI steps from a clean checkout of HEAD with Python 3.11, the newest with `--all`, which the pull request's CI runs anyway; NOT RUN counts as failed).
6. Write the commit message as in "Commit message" below.
7. Before an authorized push, commit the synchronized change set and emit this report. Do not push until all relevant items pass. For pull requests, read the target base with `python3 -B scripts/preflight.py --pr-base` (from `config/ci-checks.json`, falling back to `config/parallel.json`) for every compare link, and once a PR is open run `python3 -B scripts/preflight.py --check-pr --wait` (it waits until GitHub registered the checks and they ended, at most 30 min or `--wait MINUTES`, and ends at once on a wrong base, BEHIND or a failed check; an `/ap-parallel` run's PR to the run's own base: add `--base <that branch>`) — report "do not merge" if the base differs, any started check is not green, none has started yet or GitHub skipped every one (a check named in `no_runner_wait_minutes` of `config/ci-checks.json` stops blocking once GitHub cancelled it or it waited that long for a runner without starting; the script prints it as `SKIPPED, no runner`, and the PR says so). Do not use `gh pr checks --watch` for this: right after a push it may return before GitHub registers the checks. Before the push and before opening a PR, run `python3 -B scripts/preflight.py --conflicts`: it trial-merges HEAD with `origin/<pr_base>` and with every other open PR into that base. A CONFLICT with the base fails: rebase first (regenerate generated files with sync_agents.py instead of merging them by hand). A WARN about an open PR means whichever merges second must rebase; name the overlap in the PR description. When the PR should close issues, paste the output of `python3 -B scripts/sessions.py issues --closes [--base <pr_base>]` (one `Closes #N` line per open issue that the commits of `<base>..HEAD` name; a `Refs`, `See` or `Part of` line does not count) into its description and remove the lines for issues the PR only touches. After the merge, run `python3 -B scripts/sessions.py issues --check-closed <PR>`: it lists the issues the PR names that are still open (GitHub closes them only for a merge into the default branch); close them or say why not.
7a. Review before the push, checked again before the merge (user decision 2026-12-11). Follow [full rules](../../../docs/cross-check.md#review-before-the-push-step-7a), using `review_coverage.py record/report` when available.
   - After `local_ci.py` passed, run `python3 -B scripts/preflight.py --review-needed`. `review: skipped` or `off`: report it. Exit 1: fix the cause; the merge waits.
   - `review: needed`: choose one level (`scripts/check_levels.py` prints them), `Check level: N - <reason>` in the PR. Follow its columns (who decides, merge). A cross-check: `/ap-cross-check`. A review: pipe a brief (the range `<merge base>..<head>` with both full SHAs, the PR's purpose, findings ranked blocking, fix before deploy or low, those needing the user's decision apart) to `python3 -B scripts/cross_check.py review --level N --ref <head> --author <client that wrote the commits> --base <pr_base> --output <file outside the repository>`; its `pr-comment:` line is the PR comment below. Also run each further review it prints. A release range is level 1. Stdout `not independent`: run it once more with `--second <next agent of the chain>` and `--fallback none`. Exit 3 or 1: the `ap-reviewer` subagent, with the model the command names, on the same range (other clients: review it yourself), marked not independent. An external answer counts only when the commit in its header is that head; for a fallback review, record the head it read. A range this session already reviewed is not reviewed again, unless the PR's base branch changed or the branch was rewritten.
   - Check each finding against the code; say why you reject one. A blocking or fix-before-deploy finding that holds means no push: fix in a new commit, run `local_ci.py`, review only that fixup (`<reviewed head>..<new head>`, `--fixup --since <reviewed head>` in place of `--base`; pre-existing means older than the branch, not than the fixup; name `Already decided` findings; a small tested fixup gets none), then push once. In the fixup's review only blocking and fix-before-deploy findings in the branch's own changes get another fixup; list low and pre-existing ones for the user to put in an issue.
   - Once the PR is open, run `--review-needed <N>` before the merge: a changed head, merge base or base branch needs the full rules. Post `Review: <agent>, origin/<name> <merge base>..<head>, N blocking, N fix before deploy, N low` as a PR comment, listing low and rejected/deferred findings.
8. After a PR merges, update each of your other open PR branches at once, not when its turn to merge comes. When the base requires up-to-date branches (GitHub branch protection "strict"; `--check-pr` prints BEHIND), every one of them is blocked even without a conflict; otherwise rebase those that `--conflicts` reports. Rebase onto `origin/<pr_base>`, run sync, the tests and `local_ci.py`, then `git push --force-with-lease`.

Pre-push docs sync:
- [ ] Diff scanned
- [ ] Existing docs updated or N/A
- [ ] Rules, skills and AGENTS.md updated or N/A
- [ ] Agent pack synchronization check passes
- [ ] Tests pass
- [ ] No conflict with the base (`preflight.py --conflicts`); overlaps with open PRs named
- [ ] External review of HEAD done (or of an earlier head plus a review or a named small-fixup exemption of every commit since, as in step 7a) with no open blocking or fix-before-deploy finding, or `skipped` or `off`
- [ ] Sync committed
Ready to push: yes / no

Before merge (step 7a), in the report that asks to merge: `--check-pr` OK, and the external review done for the current head (or for an earlier head plus a review or a named small-fixup exemption of every commit since, as in step 7a) with no open blocking or fix-before-deploy finding, or `skipped` or `off`. Ready to merge: yes / no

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
