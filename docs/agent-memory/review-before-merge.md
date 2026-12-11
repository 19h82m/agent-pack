# Review before merge

Status: approved
Created: 2026-12-10
Updated: 2026-12-11
Source: User decisions 2026-12-10 (review on commit as variant B; review only the fixup; mixed coverage); #138, #139, #141, #145, #146 (`preflight.py --review-needed`, step 7a of the ap-docs-sync-before-push skill)
Paths: `scripts/preflight.py`, `.agents/skills/ap-docs-sync-before-push/SKILL.md`

## Validation

- 2026-12-10: User decisions, recorded in the 2026-12-10 handoff and in the changelog entries of #138 and #141; checked against main @ f98bd02: `preflight.py --review-needed [PR]` and step 7a implement them. The user merged #141 by hand (not an unknown actor).
- 2026-12-10: User decision on mixed review coverage, recorded in #145 (step 7a and the changelog).
- 2026-12-10: Checked against #146: step 7a carries a review over only on the reviewed base branch, which the PR comment records; the decisions below still hold (user yes to fixing the retarget gap).
- 2026-12-11: Checked #166 (f0bb77a) against this note (user asked for the re-check 2026-12-11): scripts/preflight.py only gains a type annotation on the load_config defaults; `--review-needed` and the decisions still hold.

## What exists

`preflight.py --review-needed <N>` decides by `review_before_merge` in `config/ci-checks.json` (`code`, `all`, `off`); step 7a of the ap-docs-sync-before-push skill runs `cross_check.py review` on the PR's range and blocks the merge on blocking or fix-before-deploy findings. Details live in the skill and in docs/cross-check.md.

## Decisions (why)

- Review at the PR, from the session (variant B), not a commit hook, review queue or worker: the 2026-12-08 outside brief's commit-triggered review would need an orchestration runtime, which [Orchestration boundaries](orchestration-boundaries.md) rejects. A setting: `code` (every PR that changes more than documentation, instruction files such as AGENTS.md included) for the pack and new projects, `all` also for documentation-only PRs; existing projects off until they set it.
- The setting is read from the PR's base branch, so a branch cannot turn off its own review.
- A review that is not independent (the author's own agent, or the `ap-reviewer` subagent) counts, marked so in the PR comment.
- Blocking and fix-before-deploy findings block the merge; low findings are listed in the PR comment.
- After the first review, review only the fixup, and a small one not at all: #138 took three full rounds of about 600k tokens each with shrinking findings. Step 7a of the ap-docs-sync-before-push skill defines when a fixup counts as small and when an earlier review carries over.
- A range with mixed coverage (an `/ap-parallel` run whose low tasks got no review) gets a review of only the unreviewed commits; an earlier review counts when it would count at step 7a, the `ap-reviewer` fallback included (user decision 2026-12-10, #145). A retargeted PR (a changed base branch, even with the same SHAs) or a rewritten branch is still reviewed whole (#146).

## Working agreement

Do not propose a commit hook, review queue or worker for this again without a new user request. When step 7a or `preflight.py` changes these decisions, update this note in the same change.
