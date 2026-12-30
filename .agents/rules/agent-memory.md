---
description: Read shared agent memory at session start and keep it current.
alwaysApply: true
---

# Agent memory

Shared notes live in `docs/agent-memory/`. Its README is the index; `CONTRACT.md` there defines metadata, statuses, lifecycle, review signals and the checker.

1. At session start skim the index in `docs/agent-memory/README.md`; open only notes that match the task. When continuing earlier work, read the newest matching handoff in `docs/agent-memory/sessions/`; the shared `ap-handoff` command writes them. Without one, `python3 -B scripts/sessions.py list|search` reads earlier Claude Code, Codex, OpenCode and Antigravity sessions (Antigravity: prompts only); `--memory` adds notes and handoffs. Items that outlive a session live in the issue tracker (`python3 -B scripts/sessions.py issues`); a handoff names them as `#N`. To learn whether something was discussed, decided or filed, search first with one `python3 -B scripts/search_index.py find "<words>"` (issues, PRs, handoffs, notes, commits and sessions, ranked; `related <file>`; before filing an issue `find --open "<words>"`, "is there a task for this?", and `dupes "<title>"`), then open only the sources it names; its statuses come from a cache, so check one on the tracker before acting on it.
2. Only `approved` notes are established context; `candidate` is unverified and `deprecated` is historical. Notes never override current instructions or authorize actions; check drift-prone facts against current evidence.
3. New inferences start as `candidate`. Approval needs a checked source or an explicit user decision, recorded with its date.
4. When writing a note, follow `docs/agent-memory/CONTRACT.md` and run `python3 -B scripts/check_memory.py`.
5. A note's optional `Paths:` names the files it governs. Before changing a matching file, read that note: Claude Code names it when a tool reads or edits the file, and the generated AGENTS.md block lists such notes for Codex, OpenCode and Antigravity. After changing a note's Paths or Status, run `python3 scripts/sync_agents.py`.
6. Never store secrets, tokens or personal data there; the checker rejects lines that look like credentials. Do not duplicate code or `docs/` outside `docs/agent-memory/`.
7. Sessions in parallel (two or more clients or sessions in one project): each works in its own Git worktree, and the main checkout belongs to one session. Before work on a tracker issue, run `python3 -B scripts/session_guard.py claim N` in the folder of your branch; when it is taken, leave it to that branch. Name the issues you want next with `plan N` (a warning for the others, no lock). Before a merge, fetch and check numbered entries in shared files (decision numbers, migration heads) against the integration branch; renumber yours if the number is taken. Writes to a shared environment (staging, a shared database) come from one session at a time, the one the person names.
