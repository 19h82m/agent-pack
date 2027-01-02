# Agent memory (shared by Claude Code, Codex, OpenCode and Antigravity)

Short notes that all four tools read, so work can continue across sessions and tools. One file per topic, in git.

Claude Code's private auto-memory (`~/.claude/projects/.../memory/`) only points here. That pointer is per user and is not in this repository. See [shared agent context](../shared-agent-context.md).

Skim this index at session start and open only the notes that match the task. Only `approved` notes are established context; `candidate` is unverified and `deprecated` is historical. Before writing a note, read [CONTRACT.md](CONTRACT.md) and run `python3 -B scripts/check_memory.py`.

## Index

Add `docs/agent-memory/<topic>.md` and a row here.

| Note | Topic | Status | Updated |
|------|-------|--------|---------|
| [Codex import from Claude](codex-claude-import.md) | Codex Desktop's import writes .codex/hooks.json; keep it off | approved | 2026-12-23 |
| [Cursor removal](cursor-removal.md) | Pack without Cursor: one rule copy, Claude links, @AGENTS.md, migration only up to 0.99 | approved | 2026-12-06 |
| [gh pr edit fails on this repository](gh-pr-edit-graphql.md) | `gh pr edit` hits a GraphQL "Projects (classic)" error; use `gh api -X PATCH .../pulls/N` | candidate | 2026-12-07 |
| [Native history boundary](native-history-boundary.md) | Native client histories are read-only; the one local copy is the masked search index cache; no Cursor reader (Cursor dropped); no OpenCode or Antigravity reader | approved | 2027-01-02 |
| [OpenCode 2 compatibility](opencode-2-compatibility.md) | Pack generates the native 2.x format (2.3.2+), no 1.x; review-only client, probe and external_directory | approved | 2027-01-02 |
| [Orchestration boundaries](orchestration-boundaries.md) | No orchestration runtime, the session coordinates and any two agents argue, split big files when touched | approved | 2026-12-31 |
| [Pack file ownership](pack-file-ownership.md) | Pack-managed vs project-owned files; lock as upgrade base | approved | 2026-12-31 |
| [Review before merge](review-before-merge.md) | External review before the push by `review_before_merge`, checked again at the merge (no hook or worker), setting from the base, only the fixup after the first review | approved | 2027-01-01 |
| [Review benchmark spread](review-benchmark-spread.md) | One benchmark run of a reviewer says little: the same reviewer differed by 3 to 7 real findings between runs | candidate | 2026-12-29 |
| [Session handoffs](session-handoffs.md) | Handoffs in Git (not in this public pack), written by the explicit ap-handoff command; long-lived items go to issues; `context.transition` decides how the next session starts | approved | 2027-01-02 |

## Session handoffs

`sessions/YYYY-MM-DD-<topic>.md` files are dated handoffs written by the shared `ap-handoff` command (`/ap-handoff`; Codex: `$ap-handoff`), so the next session in any client or model can continue the work. They are not notes: no status and no checker. When continuing earlier work, read the newest matching handoff and compare its commit and checks with the current checkout; without one, `python3 -B scripts/sessions.py` lists, shows and searches this project's native Claude Code and Codex sessions (never copy its output into Git).
