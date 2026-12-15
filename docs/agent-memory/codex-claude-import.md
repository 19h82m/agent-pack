# Codex import from Claude

Status: approved
Created: 2026-10-29
Updated: 2026-12-15
Source: User report 2026-10-29 from the myapp migration session (Codex Desktop's import from Claude recreated .codex/hooks.json); the error text in scripts/sync_agents.py (commit d65b3bd); key read from the user's ~/.codex/config.toml, not from public Codex docs
Paths: `.codex/**`
Review after: 2027-01-31

## Validation

- 2026-12-15: Checked 118133b and its review fixup (branch feat/cheaper-fixups-and-batched-commands): it changes only the generated prompt of .codex/agents/ap-task-implementer.toml (from config/subagents/ap-task-implementer.md, a self-review step); no hook changes. The note still holds.
- 2026-12-14: Checked 04543c3 and its review fixup (branch fix/codex-hook-outside-project): they change only the generated hook command (prints {} where the git root has no scripts/context_watch.py); it still has no CLAUDE_PROJECT_DIR, so the legacy check is unaffected. The note still holds.
- 2026-12-13: Branch feat/codex-subagent-context: sync now generates its own .codex/hooks.json (the Codex subagent context watch, user decision 2026-12-12) whose command has no CLAUDE_PROJECT_DIR, so the legacy check still tells the two apart; a legacy file is now replaced by the pack's hook instead of deleted. The import problem and the setting are unchanged; the note still holds.
- 2026-12-12: Checked dab7c30, a67d65d, d3009e9 and the two review fixups after it (branch feat/subagent-context-and-brief): they change only the generated prompt of .codex/agents/ap-task-implementer.toml (from config/subagents/ap-task-implementer.md); no .codex/hooks.json is added and the "Legacy Claude hook" error stays. The note still holds.
- 2026-12-11: Checked 0e6618a (#157), the only commit since the last check that changed .codex/**: it sets `model = "gpt-6.1-terra"` in .codex/agents/ap-docs-sync.toml, ap-explorer.toml and ap-test-runner.toml (generated from config/agent-pack.json). scripts/sync_agents.py still stops on a .codex/hooks.json with the "Legacy Claude hook" error, and .codex/hooks.json is absent here. The note still holds; the Codex Desktop update check under Open remains (user asked for the re-check 2026-12-11).
- 2026-10-29: In this repository and in myapp an untracked .codex/hooks.json appeared on 2026-10-28, byte-identical to .claude/settings.json (Claude hooks with CLAUDE_PROJECT_DIR); sync then stops with "Legacy Claude hook". The user turned the import off with external-agent-import-sync-enabled = false. Unverified: that Codex no longer writes the file after a restart, and that the key name stays stable.
- 2026-10-30: Approved after the user restarted Codex Desktop (processes started 00:11:57). Codex rewrote ~/.codex/config.toml at 00:12:06 and kept external-agent-import-sync-enabled = false; .codex/hooks.json stayed absent here, and no hooks.json in the project folders is newer than 2026-10-26. Not checked: a Codex Desktop update.

## What exists

The sync error names the import and the setting, and sync_agents.py --migrate or bootstrap.py replaces the file with the pack's own generated .codex/hooks.json (the subagent context watch, without CLAUDE_PROJECT_DIR); see [shared context](../shared-agent-context.md#synchronization-and-conflicts).

## Decisions (why)

- Keep treating a .codex/hooks.json with CLAUDE_PROJECT_DIR as an error instead of accepting it: the copied commands need Claude's environment and would fail or run twice under Codex.

## Working agreement

Where the pack is used, keep Codex's import from Claude off; if a .codex/hooks.json with CLAUDE_PROJECT_DIR reappears, run sync_agents.py --migrate (it puts the pack's hook back) and check the setting before anything else.

## Open

- After the next Codex Desktop update, check that the setting and its key name survive and .codex/hooks.json keeps the pack's generated content (no CLAUDE_PROJECT_DIR).
