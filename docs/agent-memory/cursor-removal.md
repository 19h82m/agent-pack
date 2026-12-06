# Cursor removal

Status: approved
Created: 2026-10-28
Updated: 2026-11-24
Source: User decision 2026-10-28 that the pack serves only Claude Code, Codex and OpenCode, prompted by a trial install in myapp-agentpack (branch chore/agent-pack-trial); implementation in scripts/sync_agents.py and scripts/bootstrap.py
Review after: 2027-01-31

## Validation

- 2026-11-24: This session loaded AGENTS.md although CLAUDE.md had no `@AGENTS.md` line and no setting enables AGENTS.md next to CLAUDE.md (Claude Code memory docs: by default it reads AGENTS.md only without a CLAUDE.md); the only cause was `@AGENTS.md` inside a sentence of CLAUDE.md, so the always-on rules loaded twice. The user chose (2026-11-24) to detect the import as Claude Code reads it and to put the name in backticks in the pack's CLAUDE.md. Unverified: a fresh session showing that a code-span `@AGENTS.md` is not imported (documented behavior; `claude -p` in a scratch directory loaded no project CLAUDE.md at all).
- 2026-11-08: User approved the note. The myapp, myapp-clients and myapp-worker checkouts have .agents/rules and .claude/rules and no .cursor/, so the real migration is done; a separate fresh-session load check in myapp was not run. The Open item is closed by this approval.
- 2026-10-28: The user decided to drop Cursor and asked for one rule copy, .agents/skills with a .claude/skills link, subagents only in config/agent-pack.json, @AGENTS.md support and a moving (not duplicating) migration. The design choices below are agent inferences: unit tests in scripts/test_sync_agents.py and scripts/test_bootstrap.py pass, and dry runs on clones of myapp main and the trial branch migrated cleanly. Unverified: a migration of the real myapp checkout.
- 2026-10-28: Claude Code 2.1.312 in the scripts/check_clients.py fixture, recorded by an InstructionsLoaded hook: the linked always-on rule loaded at session_start (reported as .agents/rules/always.md) and the linked scoped rule loaded on reading src/smoke.py (path_glob_match), the same as a real-file control rule; the answers contained the matching markers.

## What exists

Rules live once in .agents/rules/; sync links them into .claude/rules/ and embeds or indexes them in AGENTS.md. Bootstrap moves a Cursor layout into .agents/. Details: [shared context](../shared-agent-context.md#sources-and-adapters) and [bootstrap](../shared-agent-context.md#bootstrap-and-checks).

## Decisions (why)

- Per-file links in .claude/rules instead of a directory link: Claude Code loads every rule without paths at startup, so on-demand rules must stay out, and project-owned Claude rules can sit beside the links.
- @AGENTS.md is detected in CLAUDE.md rather than configured in config/agent-pack.json: the trial loaded karpathy twice because CLAUDE.md imported AGENTS.md; detection cannot disagree with the file it describes. It follows Claude Code's reading: an @AGENTS.md word anywhere outside code blocks and inline code, also inside a sentence, counts (2026-11-24). When the import is present, always-on rules are not linked, so Codex and OpenCode keep the embedded bodies and Claude Code reads them once.
- The scoped-rule index is one line per rule: the YAML dump of globs and paths made the trial AGENTS.md grow by 751 lines (myapp main clone: +174 now).
- A pack rule is skipped when the project has a rule with the same file name elsewhere (myapp general/karpathy-guidelines, general/llm-wiki): the project version wins and nothing loads twice.
- Cursor-only agents and other .cursor/ files are reported, not converted: model names such as composer-2.5 are Cursor's and broke the Claude subagent through the .claude/agents link.

## Working agreement

Migrate a Cursor project only with bootstrap --target --preview first; resolve every conflict and the MANUAL MERGE list by hand.
