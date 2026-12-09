# Codex import from Claude

Status: approved
Created: 2026-10-29
Updated: 2026-12-09
Source: User report 2026-10-29 from the myapp migration session (Codex Desktop's import from Claude recreated .codex/hooks.json); the error text in scripts/sync_agents.py (commit d65b3bd); key read from the user's ~/.codex/config.toml, not from public Codex docs
Paths: `.codex/**`
Review after: 2027-01-31

## Validation

- 2026-12-09: Checked the four commits since 2c6b9a3 that changed .codex/** (0333243, f358348, b1ff532, a1e8d73): only .codex/agents/*.toml changed (the `ap-` prefix, the new ap-security-reviewer, reviewer and task-implementer prompt text). scripts/sync_agents.py still stops on a .codex/hooks.json with the "Legacy Claude hook" error naming external-agent-import-sync-enabled = false, docs/shared-agent-context.md still documents it, and .codex/hooks.json is absent here. The note still holds; the Codex Desktop update check under Open remains.
- 2026-10-29: In this repository and in myapp an untracked .codex/hooks.json appeared on 2026-10-28, byte-identical to .claude/settings.json (Claude hooks with CLAUDE_PROJECT_DIR); sync then stops with "Legacy Claude hook". The user turned the import off with external-agent-import-sync-enabled = false. Unverified: that Codex no longer writes the file after a restart, and that the key name stays stable.
- 2026-10-30: Approved after the user restarted Codex Desktop (processes started 00:11:57). Codex rewrote ~/.codex/config.toml at 00:12:06 and kept external-agent-import-sync-enabled = false; .codex/hooks.json stayed absent here, and no hooks.json in the project folders is newer than 2026-10-26. Not checked: a Codex Desktop update.

## What exists

The sync error names the import and the setting, and sync_agents.py --migrate or bootstrap.py removes the file; see [shared context](../shared-agent-context.md#synchronization-and-conflicts).

## Decisions (why)

- Keep treating a .codex/hooks.json with CLAUDE_PROJECT_DIR as an error instead of accepting it: the copied commands need Claude's environment and would fail or run twice under Codex.

## Working agreement

Where the pack is used, keep Codex's import from Claude off; if the file reappears, remove it and check the setting before anything else.

## Open

- After the next Codex Desktop update, check that the setting and its key name survive and .codex/hooks.json stays absent.
