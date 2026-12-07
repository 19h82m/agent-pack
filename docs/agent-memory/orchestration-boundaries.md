# Orchestration boundaries

Status: approved
Created: 2026-12-06
Updated: 2026-12-07
Source: User decision 2026-12-06 on items 7-9 of the external analyses triage (sessions/2026-12-06-external-analyses.md); docs/cross-check.md (first role, issue 5)
Paths: `config/commands/ap-parallel.md`, `config/commands/ap-parallel/**`, `scripts/queue_state.py`, `scripts/cross_check.py`, `plugins/fleet-board/hooks/register.tsx`

## Validation

- 2026-12-07: Checked the #40 split: the normal and high review steps moved to `ap-parallel/review.md` and the queue state paragraph to `ap-parallel/queue.md`, word for word; this follows "split big files when touched", judgment stays in the command text and the decisions still hold.
- 2026-12-06: User accepted the three proposals below after the 0.99.0 release; checked against main @ b646a2c (ap-parallel.md 14.8 KB plus ap-parallel/queue.md 26 KB, register.tsx 2384 lines, cross_check.py 1494 lines).
- 2026-12-07: Checked after the review tiers of /ap-parallel and its queue mode, cross-check session reuse and `check --review`: judgment (tiers, routing) stays in the command text, deterministic checks in `scripts/cross_check.py`; no runtime added and the first role unchanged. cross_check.py grew to 1708 lines without a split; the decisions still hold.
- 2026-12-07: Checked after #49 (branch fix/queue-state-49) and the queue-42 changes to cross_check.py (`pending`) and register.tsx (`off` over FLEET_APPROVALS): the queue_state gaps the first real queue run showed moved into the script (`reviewing`, `add`, held lines as a whole), as the first decision foresees; judgment stays in queue.md; no runtime added; register.tsx and cross_check.py were not split, as neither change was substantial. The decisions still hold.
- 2026-12-07: Checked after #53 (branch queue-42b/clear): `ap-parallel/queue.md` documents `push: pr`, which `queue_state.py` already accepted; the publication rule (a done line, push first, then the PR) is judgment in the command text, no script or runtime was added and merging stays with the user. The decisions still hold.
- 2026-12-07: Checked after #52 item 4 (branch fix/fleet-root-mode): `cross_check.py` `fleet_mirror` creates the fleet folder through the shared `private_dirs` helper (0700); a small deterministic change, no runtime added and no split due. The decisions still hold.
- 2026-12-07: Checked after #52 item 3 (held branch queue-42b/held-fleet, about 110 changed lines in register.tsx): one decision check in `decide()` and a claim; no module split, as the change is a fix of existing paths, not a substantial rework. The remaining hook/panel races need a lock shared by the hook and the panel, a design change left to #52 (user decision 2026-12-07). The decisions still hold.
- 2026-12-07: Checked after the #52 item 3 cross-check fixes (same held branch, about 120 more changed lines in register.tsx, 40 in fleet_state.py): eligibility moved to the request (`held_until`, written by the hook) and the check, claim and history warning stay in `decide()`; still a fix of existing paths, so register.tsx was not split. The two review fixups after it (views follow an ended hold and a pending write; a failed claim update strands nothing) are of the same kind. The decisions still hold.
- 2026-12-07: Checked after #52 item 1 (branch fix/fleet-guard-first-match, about 15 changed lines in register.tsx's `writesControl`): a small fix of the guard's text match, so no split is due. The decisions still hold.
- 2026-12-07: Checked after #52 item 2 (branch fix/fleet-card-binding, a few lines in register.tsx's `decide()` and in fleet_state.py's `decision()`): the decision carries the shown card and the hook compares it; a small fix, no split due. The decisions still hold.
- 2026-12-07: Checked after #52 item 5 (branch fix/fleet-hook-panel-lock, about 25 changed lines in register.tsx's `decide()`, 50 in fleet_state.py): the hook/panel races are closed with one claim file per request (`decisions/REQUEST.claim`, created exclusively by the panel or the hook), not a shared lock, which the panel cannot take (user decision 2026-12-07: the better design over less code). A fix inside existing paths, so no split is due. The decisions still hold.

## Decisions (why)

- **No separate orchestration runtime.** Claude Code subagents are started by the session itself; an external Python runtime could only start them through `claude -p`, losing the session's context and costing more. Instead, deterministic parts of the commands (state, checks, claims) move into scripts when a bug shows they need to, as `scripts/queue_state.py` did in 0.99.0. Judgment stays in the command text.
- **The first role stays Claude Code.** A symmetric first role (Codex, OpenCode or Antigravity coordinating) was rejected; it contradicts the issue 5 decision in [docs/cross-check.md](../cross-check.md), where writing workers are Claude Code subagents. Reopen only for a concrete need, such as running `/ap-cross-check` from Codex.
- **Split big files when touched, not in a mass refactor.** `ap-parallel.md` was already split into a core and `ap-parallel/queue.md` (0.99.0). `plugins/fleet-board/hooks/register.tsx` and `scripts/cross_check.py` are split into modules by the next change that touches them substantially.
