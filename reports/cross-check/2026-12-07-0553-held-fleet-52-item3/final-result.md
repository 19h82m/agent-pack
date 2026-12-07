# Cross-check result: held branch queue-42b/held-fleet (#52 item 3)

- Task: review the held branch `queue-42b/held-fleet` (5140194, 81ef8ce, 669c8f1). It routes every fleet-board decision path through one check in `decide()` and documents the remaining hook/panel races as a boundary.
- Run folder: `reports/cross-check/2026-12-07-0553-held-fleet-52-item3`
- Checked commit: 669c8f1b038a45a8c9e49d4cc80df2429fac52c7 (no uncommitted changes applied)
- Agents: Claude Code claude-opus-5-5, effort medium; Codex gpt-6.2-sol, effort medium (step `queue.held-review`; no fallback used)

| Agent | Model | Effort | Time | Tokens | Cost | Steps |
|---|---|---|---|---|---|---|
| Claude Code | claude-opus-5-5 | medium | 4m 05s | 1,126,469 | $1.42 | 25 |
| Codex | gpt-6.2-sol | medium | 4m 39s | 1,604,758 | — | 22 |

Run time 4m 41s, rounds 0-2.

| Round | Claude Code open / new / decisions | Codex open / new / decisions |
|---|---|---|
| 0 | 5 / 9 / 2 | 1 / 9 / 2 |
| 1 | 1 / 0 / 5 | 5 / 0 / 6 |
| 2 | 0 / 0 / 6 | 0 / 0 / 6 |

Stopped: no dispute after round 2.

Agreed and checked by both: every writer (buttons, `y`, `/fleet-answer`, `/fleet-deny`) reaches `decide()` (`register.tsx:1659-1687,2011-2041,2084-2096,2259-2305`). The Python changes behave as described: the switch read once per event selects the wait path, `pane_alive()` can still skip polling (`fleet_state.py:233-275,340-371`), and caught hook exceptions exit 0.

## Tasks

Ordered so that the code tasks come before the docs and tests that describe them.

### T1 (C-04, X-03): a claim stranded by a failed clock call; a pending claim reported as written
- Scenario: `decide()` claims the request, then `clock.now()` rejects. The claim stays and no decision is written. A second command, or the card, sees the claim and reports "already written" or Sent. This also happens while a write is only pending.
- Evidence: `register.tsx:1664-1677` (claim, then `home()` and `clock.now()`), `:1669`, `:1829`, `:2197`. `home()` is cached (`:172-183`) and already called by `notWaited()` (`:1810`), so only the clock can fail there.
- Checked by: both (Codex reproduced the stranded claim).
- Change: read the clock before the claim, or release the claim on any failure before the write. Tell a pending claim from a finished write in the refusal text.
- Acceptance: a plugin test where the clock rejects after eligibility. Afterwards the request is not claimed, and a retry writes the decision. A second decision during a pending write gets a "being written" refusal, not "already written".

### T2 (X-07): a state file whose JSON is `null` throws in the check
- Evidence: `register.tsx:1806-1817`: `JSON.parse('null')` gives `null`, and `state.request` at `:1814` throws, so the normal refusal is skipped.
- Checked by: both (Codex reproduced). Low.
- Change: treat a parsed value that is not an object as `{}`.
- Acceptance: a plugin test with a `null` state file: no decision is written and the usual refusal message is shown.

### T3 (C-04, X-04): a history write failure after the decision file was written
- Evidence: `register.tsx:1673-1686`: the history append sits outside any `try`, so `:2019-2022` and `:2033-2040` (the command's "written" result) are never reached.
- Checked by: both (Codex reproduced).
- Change: depends on D-2. Either the history write is best effort once the decision file exists, or the result says "written" plus a separate history warning.
- Acceptance: a plugin test where the history write rejects. The decision file exists, the claim stays, and the command reports the decision as written (with a warning under D-2's second option).

### T4 (C-02, X-06): `panel_mode` is a session property, so a request can become decidable with no hook waiting
- Scenario: a request opens in the session dialog (panel mode off), and the person then switches **Panel mode on** (offered while a request is shown, `register.tsx:2316`). A later `Notification` (`fleet_state.py:234,238`, keeping the request at `:257-263`), or another loop's tool call (`register.tsx:1150-1162,1177`), republishes `panel_mode: true` for the same request id. `notWaited()` (`:1816`) then lets the panel write a decision no hook reads. The opposite switch refuses a request whose hook still polls. The state stays wrong even when nothing changes between the panel's read and its write, so this is not only a race.
- Checked by: both (Codex reproduced both directions in memory).
- Change: depends on D-1. Either store the eligibility with the request when the hook starts waiting (`held: true` written by the hook, read by `notWaited()`), or document it as a lasting state under #52.
- Acceptance (fix): the Python test shows that a Notification after a switch keeps the request's own eligibility, and a plugin test shows that a request opened in the dialog stays refused after the switch.

### T5 (C-03, X-01, X-02): stale eligibility after the hook ends without recording it
- Scenarios: (a) An invalid `FLEET_WAIT_SECONDS` makes `fleet_state.py:364` raise after `record()` has already published the request; the error is caught at `:369-371`, so the hook exits 0 and the request still looks waited on. (b) `settle()` gives up on a busy lock (`:170-178,342`), so no `panel_timeout` is recorded. (c) A dead session's file still becomes a card through `fromState()` (`register.tsx:435-447,1040-1042`) until main-loop work clears the request (`fleet_state.py:245-251`, `register.tsx:1165-1176`) or the file ages out (`KEEP_MS`, 30 min, `register.tsx:47,437`). The stored `pid` is the hook's parent, so a live pid does not prove polling.
- Checked by: both (Codex reproduced (a)).
- Change: validate `FLEET_WAIT_SECONDS` before `record()` publishes the request. Under D-1, also put a time limit on eligibility (request time + wait seconds) so that a hook that ended unrecorded stops counting. Otherwise list these cases in *Races*.
- Acceptance: a Python test where an invalid wait value publishes no waited-on request. Under the fix, a plugin test where a request older than its wait window is refused.

### T6 (C-05, X-05): no in-session hint once the timeout is known (low)
- Evidence: the text view still offers `/fleet-answer` for a timed-out request (`register.tsx:933-944`), and the card hides its controls but says nothing (`:2106-2107,2197-2200`).
- Checked by: both.
- Change: with a matching `panel_timeout`, show "decide in the session" in both views.
- Acceptance: plugin tests for `/fleet text` and the card with a timed-out request.

### T7 (C-09, X-06): docs and changelog statements that are wrong at 669c8f1
- Evidence: `docs/fleet-board.md:135,161,166-167,191`; `docs/agent-pack-changelog.md:26`.
  - The changelog's description of the old `y` is wrong: it lacked only a timeout check.
  - Another panel's claim does not itself hide `y`.
  - Only an older request that settled **with a decision** clears a newer one; an older timeout cannot.
  - *Races* presents C-02 as a race between check and write; it is a lasting mismatch (T4).
  - An unread decision file stays in `decisions/`; `SessionEnd` cleanup does not cover it.
- Checked by: both.
- Change: correct these statements after T1-T6 to match the code as shipped.
- Acceptance: each statement matches the code at the commit that ships it; a reviewer finds no claim stronger than the code.

### T8 (C-08, X-08): tests that do not separate the fix from weaker code
- Evidence: `fleet-board.test.tsx:1425-1468,1471-1546`. The refreshed-mode test would also pass with a cached mode check. The overlap test's mock write completes at once, so a claim moved after the write could pass under serial scheduling.
- Checked by: both (by reading the diff; the suites were not run in the review).
- Change: add tests for a mode change and a request-id change after the last refresh, a retry after a failed write, and a barrier that holds the first write open during the second attempt.
- Acceptance: each new test fails on a variant of `decide()` that checks the cached board or claims after the write.

## Decisions and questions

- **D-1 (T4, T5; C-02, C-03, X-01, X-02):** fix lasting false eligibility on this branch (request-level eligibility set by the hook, a time limit, and validating the wait value), or defer it to #52 and list it in *Races* as a lasting state? Both agents agree on the facts. The user's earlier decision (2026-12-07, option b) deferred only the races that need a shared lock.
- **D-2 (T3; C-04, X-04):** after the decision file is written and the history write fails, should the person see "written" (history best effort), or "written" plus a separate history warning?

## Unverified

- When the `permission_prompt` Notification fires, whether the hook is ended on an interrupt or at session close, and whether `SessionEnd` runs after a crash. Check them in a disposable Claude Code session with the plugin and `FLEET_APPROVALS=panel`.
- Neither plugin suite was run during the review. Whether the overlap test really has two decisions in flight needs a barrier (T8). Run `claude plugin test plugins/fleet-board` and `python3 -B -m unittest discover -s plugins/fleet-board/scripts`.
- Issue #52's current text was not read by the agents.

## If the code has moved

Main moved from the branch's base ccae02f to d2d946f. Files of these tasks that changed on main since then: `docs/fleet-board.md` (#58: Python writers create the fleet folder 0700, folder-mode paragraph only), `docs/agent-pack-changelog.md` (entries under [Unreleased]), `docs/agent-memory/orchestration-boundaries.md` (validation lines), `plugins/fleet-board/tests/fleet-board.test.tsx` (#57: `FLEET_LANG: 'bg'` in three mocks). The held branch must rebase onto main before it is pushed; the expected conflict is one validation line in orchestration-boundaries.md.
