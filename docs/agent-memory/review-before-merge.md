# Review before merge

Status: approved
Created: 2026-12-10
Updated: 2026-12-25
Source: User decisions 2026-12-10 (review on commit as variant B; review only the fixup; mixed coverage) and 2026-12-11 (review before the push); #138, #139, #141, #145, #146 (`preflight.py --review-needed`, step 7a of the ap-docs-sync-before-push skill)
Paths: `scripts/preflight.py`, `.agents/skills/ap-docs-sync-before-push/SKILL.md`, `docs/cross-check.md`

## Validation

- 2026-12-25: Checked the branch for #292 on these paths: step 7a and docs/cross-check.md ask the coordinator to record each checked finding with its verdict (`run_usage.py findings`) instead of only counting. When a review is needed, how findings are judged and what blocks a merge are unchanged; the decisions below still hold.
- 2026-12-25: Checked the branch for #291 and its review fixup on these paths: step 7a and docs/cross-check.md say how the session runs a skill that ends the review chain (`skill:NAME`; no default step names one) and at which effort; such a review of Claude Code's work counts, marked not independent, as the `ap-reviewer` subagent's does. When a review is needed and what blocks a merge are unchanged; the decisions below still hold.
- 2026-12-25: Checked the branch for #289 (user decision 2026-12-25 to build it, after a review benchmark): the default `queue.task-review` chain, which step 7a uses, is Codex, Antigravity, then the `ap-reviewer` subagent, without OpenCode; a review answered by an agent in `weak` of `config/agents.json` (default `opencode:auto-free`) is marked `weak fallback` in its header, on stdout and in the PR comment line and still counts, as a not independent one does. Step 7a and docs/cross-check.md say so; after the review fixup docs/cross-check.md also says that a fixup's review continuing a saved session keeps the mark of its first review. When a review is needed and what blocks a merge are unchanged; the decisions below still hold.
- 2026-12-23: Checked the commits c8db6f8..a98ca0d that changed `scripts/preflight.py`, step 7a and docs/cross-check.md: they add the prepared review package, `review_coverage.py`, `cross_check.py fixup-brief`, an optional fixup review in the first reviewer's own session (off by default) and a question about untested guards at levels 3-5. `config/check-levels.json` still gives a fixup `parallel.review-low` and at most 2 rounds; when a review is needed or counts is unchanged. The decisions still hold.
- 2026-12-18: User decisions (check levels 0-5; lighter fixup reviews, on the user's instruction to build them), recorded in the handoffs 2026-12-18-audit-fixes-and-review-cost.md and 2026-12-18-check-levels.md; branch feat/check-levels implements them in `config/check-levels.json`, step 7a and docs/cross-check.md. The decisions below still hold with the two entries added.
- 2026-12-10: User decisions, recorded in the 2026-12-10 handoff and in the changelog entries of #138 and #141; checked against main @ f98bd02: `preflight.py --review-needed [PR]` and step 7a implement them. The user merged #141 by hand (not an unknown actor).
- 2026-12-10: User decision on mixed review coverage, recorded in #145 (step 7a and the changelog).
- 2026-12-10: Checked against #146: step 7a carries a review over only on the reviewed base branch, which the PR comment records; the decisions below still hold (user yes to fixing the retarget gap).
- 2026-12-11: User decision (session analysis of CI runs: 35 of 114 PR pushes in agent-pack and 33 of 121 in a project with self-hosted runners since 2026-12-07/08 were repeats, mostly review fixups): review before the push; recorded in step 7a and the changelog; the user approved this note change.
- 2026-12-11: Checked #174 (45c0cfa, 07a109f, d3b69ec) and branch fix/check-pr-run-base (#175, with its review fixup: the no-runner exception covers only queued jobs, NO CHECK PASSED only GitHub skips) against this note (user asked for the re-check 2026-12-11): `--review-needed` without a number takes `--base BRANCH` for an `/ap-parallel` run's base and `--check-pr` now takes it too; the skill's checklist names the carry-over; What exists gains the `--base` form (user yes); the decisions still hold.
- 2026-12-11: User decisions (items 3a and 5 of the 2026-12-11 handoff): step 7a of the skill is a short list and its full rules moved to docs/cross-check.md (Review before the push); after the first fixup only blocking or fix-before-deploy findings in the branch's own changes get another fixup; the user approved this note change. Checked again after the second review fixup (the fixup's brief says pre-existing means older than the branch; a fallback review records the head it read): the decisions still hold.
- 2026-12-11: User decision (review cost, after the 2.4.0 release review): the cheaper step for release ranges and the soft command limit; recorded in step 7a, docs/cross-check.md and the changelog.

## What exists

`preflight.py --review-needed <N>` decides by `review_before_merge` in `config/ci-checks.json` (`code`, `all`, `off`); step 7a of the ap-docs-sync-before-push skill runs `cross_check.py review` on the branch's range before the push (`--review-needed` without a number: HEAD against `origin/<pr_base>`, or against `origin/<BRANCH>` with `--base BRANCH` when the PR will target an `/ap-parallel` run's base) and blocks the push, or the merge, on blocking or fix-before-deploy findings. The skill keeps a short list; the full rules live in docs/cross-check.md (Review before the push).

## Decisions (why)

- Review from the session (variant B), before the push since 2026-12-11 (user decision: fixups pushed after the PR's CI ran made CI run two or three times per PR; the merge still checks that the PR's head is the reviewed one), not a commit hook, review queue or worker: the 2026-12-08 outside brief's commit-triggered review would need an orchestration runtime, which [Orchestration boundaries](orchestration-boundaries.md) rejects. A setting: `code` (every PR that changes more than documentation, instruction files such as AGENTS.md included) for the pack and new projects, `all` also for documentation-only PRs; existing projects off until they set it.
- The setting is read from the PR's base branch, so a branch cannot turn off its own review.
- A review that is not independent (the author's own agent, or the `ap-reviewer` subagent) counts, marked so in the PR comment.
- Blocking and fix-before-deploy findings block the merge; low findings are listed in the PR comment.
- After the first review, review only the fixup, and a small one not at all: #138 took three full rounds of about 600k tokens each with shrinking findings. docs/cross-check.md (Review before the push) defines when a fixup counts as small and when an earlier review carries over.
- In the review of a fixup only a blocking or fix-before-deploy finding in the branch's own changes gets another fixup; low and pre-existing ones are listed for the user to put in an issue (user decision 2026-12-11: rounds that chase pre-existing and low findings).
- A range with mixed coverage (an `/ap-parallel` run whose low tasks got no review) gets a review of only the unreviewed commits; an earlier review counts when it would count at step 7a, the `ap-reviewer` fallback included (user decision 2026-12-10, #145). A retargeted PR (a changed base branch, even with the same SHAs) or a rewritten branch is still reviewed whole (#146).
- One check level 0-5 per change, and levels do not add up: the agent picks 0-4, level 4 (light cross-check) with a recorded reason, the user decides level 5 and its merge (user decision 2026-12-18: 85 % of the weekly Codex limit went in two days). The table is `config/check-levels.json`, so a project can change it.
- A fixup is reviewed on the lighter models and only its own diff, at most twice per change; then the user decides (2026-12-18).
- A range that changes only documentation, the changelog and the version files (a release) is reviewed on `parallel.review-low`, the cheaper models, and the review prompt asks for about 15 commands and no simulated install or upgrade (user decision 2026-12-11: about 2.7M review tokens in one session, 721k for the 5-file 2.4.0 release). The limit stays soft: a run cut off by a hard one lacks `End of review.` and hands over to the next agent.

## Working agreement

Do not propose a commit hook, review queue or worker for this again without a new user request. When step 7a or `preflight.py` changes these decisions, update this note in the same change.
