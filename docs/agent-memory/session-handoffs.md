# Session handoffs

Status: approved
Created: 2026-10-26
Updated: 2026-12-11
Source: User decision 2026-10-26 in the Claude Code session that added the handoff command (commit e5ab26a); see sessions/2026-10-26-session-sync-phase-1-handoff.md
Paths: `config/commands/ap-handoff.md`

## Validation

- 2026-12-11: User decided (this session) that `invocation.new_session` in config/agent-pack.json (`manual` default, `propose`, `auto`) decides who starts the next session; `AGENT_PACK_NEW_SESSION` only names the launcher command. Step 10 of config/commands/ap-handoff.md and `context_watch.py` follow it; `new_session.py` refuses at `manual` and needs `--confirmed` at `propose`. The pack itself uses `propose`, and new installs inherit it from the copied config (user decision 2026-12-11). The handoff structure still holds.
- 2026-12-11: User decided (this session, #176) that the hand-over refuses while background work still runs (`scripts/session_work.py`: the client's background agents and shells, agent commands under the tmux panes) and closes only a Claude Code session, checking again just before the close; a millisecond window before `kill-session` is accepted. Checked against step 10 of config/commands/ap-handoff.md: the handoff structure and the other decisions still hold.
- 2026-12-11: User decided (this session, PR #162, 170cac7) on an opt-in hand-over: with `AGENT_PACK_NEW_SESSION` set, `/ap-handoff` step 10 and `context_watch.py` make the agent start the next session itself with `scripts/new_session.py` once the task is finished and nothing is in flight, and the old tmux session closes; in the pack, the agent picks the safe point, the old session closes itself. Checked #162 against this note: the handoff is still written by the explicit command (or the hook's prompt to run it), the section structure is unchanged and new_session.py reads only Resume and Work in flight; the other decisions still hold.
- 2026-12-09: Checked the four commits since 011353c that changed config/commands/ap-handoff.md (bd01b44: the context_watch prompt moved to 40 % and 60 %; 6eb3796: step 9 ends with `sessions.py resume` on the handoff file instead of retyped Resume text and names `tidy.py`; 17888ae: Antigravity prompts for `show`; a1e8d73 (#129): step 1 starts with `sessions.py handoff-facts`, and background tasks survive /clear): only the intro, step 1 and step 9 changed; the section structure, tags and decisions still hold.
- 2026-12-07: Step 5 (data in a shared environment) moved word for word to `config/commands/ap-handoff/data.md`, read only for such sessions (#40); the section names, tags and decisions still hold.
- 2026-12-07: ap-handoff step 7 proposes issues for items that outlive the next one or two sessions, creates them only on the user's yes and keeps the item in Open with `-> #N`; ap-whats-left reads `sessions.py issues` (user decision 2026-12-07, see Decisions). The section structure and the decisions above still hold; Open bullets gain the `-> #N` suffix only.
- 2026-11-27: ap-handoff marks items `[system]` / `[data]` and adds `Data changes` and `Data state` when a session worked with data in a shared environment (user decision 2026-11-27, first used in myapp). The section names stay, and a new test shows that `sessions.py handoffs` keeps the tags and skips the two data sections; the decisions above still hold.
- 2026-11-25: Checked the change to config/commands/ap-handoff.md: only the client label names Antigravity (user decision 2026-11-25: Git handoffs, no native reader for it). The decisions hold; the pack has four clients, and Antigravity runs the command as /ap-handoff.
- 2026-11-20: ap-handoff now fetches and reads the day's handoffs of other sessions before writing (user decision 2026-11-20 on parallel sessions, agent-memory rule point 7); the decisions above still hold.
- 2026-11-20: ap-handoff asks for one task per Open bullet that can be closed on its own (after the cross-check 2026-11-20-1304-handoff-item-ids); the decisions still hold. Persistent item IDs were proposed and put off by that cross-check: handoffs have been edited after their commit (c51175c), so an ID from an item's position is not stable.
- 2026-11-18: The command was renamed to ap-handoff (user decision 2026-11-18: an `ap-` prefix for the pack's shared commands except the frozen task-* ones); its text is unchanged and the decisions still hold.
- 2026-10-26: User chose handoffs in Git and an explicit command over local-only storage and hooks, and approved this note.

## What exists

The shared `ap-handoff` command ([config/commands/ap-handoff.md](../../config/commands/ap-handoff.md)) writes `sessions/YYYY-MM-DD-<topic>.md`; format and reading order are in the [index](README.md#session-handoffs).

## Decisions (why)

- Handoffs live in Git under `sessions/` — they must move with the project across machines, clients and models; native histories cannot be resumed in another client. Exception: this pack's own repository is public and git-ignores `sessions/`; its durable open items live in GitHub issues instead, without a backup or a private notes repository — user decision 2026-12-07.
- Handoffs and issues split by lifetime: the session's state and the items of the next one or two sessions stay in the handoff, an item that outlives them goes to an issue (created only on the user's yes, never for private matters), and the handoff keeps it as `-> #N`; nothing is deleted from a handoff — user decision 2026-12-07.
- Written only when the user runs the command — the same behavior in all clients; Codex and OpenCode have no equivalent session-end hook, and automatic summaries would need an extra LLM call. The next session may start without the user, but only opt-in: with `AGENT_PACK_NEW_SESSION` set (the launcher command) and `invocation.new_session` at `auto`, the agent runs `scripts/new_session.py` after the handoff, at a point with nothing in flight, and the old tmux session closes (since 2026-12-11, #176: only a Claude Code session, and only when `scripts/session_work.py` finds no running work before the start and again just before the close; other clients' sessions stay open); at `propose` it asks the user first, at `manual` (the default) the user starts the next session (user decisions 2026-12-11; hooks cannot run /clear or start a session).
- Code and data are told apart by a tag on each item, not by new subsections: `sessions.py` reads Done, Decisions, Open and Unverified by their names, and a subheading inside them would join the item before it. A session's data writes and the state of each environment go in two sections of their own — user decision 2026-11-27.
- No persistent IDs for handoff items — user decision 2026-11-20, after a measurement the same day: ap-whats-left ran on all 107 Open and Unverified items of this repository's 17 handoffs (two Claude Code runs on claude-opus-5-5, one Codex run on gpt-6.2-sol) against statuses set by hand from commits and later handoffs. Claude Code made no wrong call (one borderline partial item; the two runs differed on 2 items), about $1.40 and 5 minutes a run; Codex left 3 items open while quoting the commits that closed them and closed 1 without a trace. No error was one an item ID would have prevented; the real problems were items that report done work, handoffs extended after their commit and bundled items. Measure again before reopening this, for example in a project with many bundled handoffs such as myapp.
- Shared commands are generated as explicit-only skills plus an OpenCode command — no project skill folder is read by Codex alone, so a command and a generated skill would be listed twice.

## Working agreement

Suggested memory notes in a handoff stay suggestions until the user approves them.
