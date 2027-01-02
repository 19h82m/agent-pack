# Cursor removal

Status: approved
Created: 2026-10-28
Updated: 2027-01-02
Source: User decision 2026-10-28 that the pack serves only Claude Code, Codex and OpenCode, prompted by a trial install in myapp-agentpack (branch chore/agent-pack-trial); user decision 2026-12-06 (issue #19, Prepare 1.0) to drop the migration after 0.99; implementation in scripts/sync_agents.py and scripts/bootstrap.py
Review after: 2027-01-31

## Validation

- 2027-01-02: The pack removed its `llm-wiki` rule (user decision 2027-01-02); the myapp example under Decisions names a rule the pack no longer ships.
- 2026-12-06: Issue #19 (Prepare 1.0), approved by the user in an /ap-parallel run: the Cursor migration (convert_rule, cursor_migration, legacy_base, LEGACY_FILES, LEGACY_OWNED, LEGACY_HOOKS, the .cursor/commands check and old command links) and the task-workflow lock upgrade (--no-task-workflow) left the pack after 0.99.0, the last release with them. A Cursor-era layout (sync_agents.legacy_layout) now stops bootstrap, sync and doctor; a lock older than 0.97.0 stops every bootstrap mode and doctor, but not standalone sync, which reads the lock only to choose its advice. Both errors say to upgrade with pack 0.99 first. The MANUAL MERGE reports about .cursor/ references and files left in .cursor/ went too.
- 2026-12-06: Fixup after the cross-check 2026-12-06-2336-g1-t1 (coordinator defaults, confirmed by the user 2026-12-06, who also chose to upgrade the projects below 0.97 with 0.99 before 1.0): the lock gate is by pack_version (below 0.97.0, absent, unreadable, or task_workflow not false) on every bootstrap entry point; .cursor/commands/*.md and the old .claude/commands and .opencode/commands links count as Cursor-era markers again; the error names the 0.99 command for a project with or without a lock; a lock from 0.97.0 or newer turns later .mdc rules or .cursor/commands files into a "move or remove" error; LEGACY_FILES and LEGACY_HOOKS came back narrowly so 0.99 locks and journals with a kept Cursor hook script stay readable. Tested in scripts/test_bootstrap.py, scripts/test_sync_agents.py and scripts/test_doctor.py.
- 2026-11-24: This session loaded AGENTS.md although CLAUDE.md had no `@AGENTS.md` line and no setting enables AGENTS.md next to CLAUDE.md (Claude Code memory docs: by default it reads AGENTS.md only without a CLAUDE.md); the only cause was `@AGENTS.md` inside a sentence of CLAUDE.md, so the always-on rules loaded twice. The user chose (2026-11-24) to detect the import as Claude Code reads it and to put the name in backticks in the pack's CLAUDE.md. Unverified: a fresh session showing that a code-span `@AGENTS.md` is not imported (documented behavior; `claude -p` in a scratch directory loaded no project CLAUDE.md at all).
- 2026-11-08: User approved the note. The myapp, myapp-clients and myapp-worker checkouts have .agents/rules and .claude/rules and no .cursor/, so the real migration is done; a separate fresh-session load check in myapp was not run. The Open item is closed by this approval.
- 2026-10-28: The user decided to drop Cursor and asked for one rule copy, .agents/skills with a .claude/skills link, subagents only in config/agent-pack.json, @AGENTS.md support and a moving (not duplicating) migration. The design choices below are agent inferences: unit tests in scripts/test_sync_agents.py and scripts/test_bootstrap.py pass, and dry runs on clones of myapp main and the trial branch migrated cleanly. Unverified: a migration of the real myapp checkout.
- 2026-10-28: Claude Code 2.1.312 in the scripts/check_clients.py fixture, recorded by an InstructionsLoaded hook: the linked always-on rule loaded at session_start (reported as .agents/rules/always.md) and the linked scoped rule loaded on reading src/smoke.py (path_glob_match), the same as a real-file control rule; the answers contained the matching markers.

## What exists

Rules live once in .agents/rules/; sync links them into .claude/rules/ and embeds or indexes them in AGENTS.md. Since 1.0 bootstrap and sync refuse a Cursor layout and name pack 0.99, the last release that moves it into .agents/; beside a lock from 0.97.0 or newer, later .mdc rules or .cursor/commands files are named to move or remove instead. Details: [shared context](../shared-agent-context.md#sources-and-adapters) and [bootstrap](../shared-agent-context.md#bootstrap-and-checks).

## Decisions (why)

- Per-file links in .claude/rules instead of a directory link: Claude Code loads every rule without paths at startup, so on-demand rules must stay out, and project-owned Claude rules can sit beside the links.
- @AGENTS.md is detected in CLAUDE.md rather than configured in config/agent-pack.json: the trial loaded karpathy twice because CLAUDE.md imported AGENTS.md; detection cannot disagree with the file it describes. It follows Claude Code's reading: an @AGENTS.md word anywhere outside code blocks and inline code, also inside a sentence, counts (2026-11-24). When the import is present, always-on rules are not linked, so Codex and OpenCode keep the embedded bodies and Claude Code reads them once.
- The scoped-rule index is one line per rule: the YAML dump of globs and paths made the trial AGENTS.md grow by 751 lines (myapp main clone: +174 now).
- A pack rule is skipped when the project has a rule with the same file name elsewhere (myapp general/karpathy-guidelines, general/llm-wiki): the project version wins and nothing loads twice.
- Cursor-only agents and other .cursor/ files were reported, not converted (up to 0.99): model names such as composer-2.5 are Cursor's and broke the Claude subagent through the .claude/agents link.
- From 1.0 the migration is not kept: every known project (myapp, myapp-clients, myapp-worker, newsfeed) was migrated by 2026-11-09, and a project that was not can take the step with 0.99. The error stays, so a Cursor layout is never synced or half-migrated silently.

## Working agreement

Migrate a Cursor project with pack 0.99 only, bootstrap --target --preview first; resolve every conflict and the MANUAL MERGE list by hand, then upgrade with the current pack.
