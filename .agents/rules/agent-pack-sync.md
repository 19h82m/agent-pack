---
description: Agent pack sources, generated adapters and synchronization for Claude Code, Codex, OpenCode and Antigravity
paths:
  - .agents/**
  - .claude/**
  - .codex/**
  - .opencode/**
  - config/**
  - scripts/sync_*.py
  - scripts/bootstrap.py
  - docs/shared-agent-context.md
  - AGENTS.md
  - CLAUDE.md
  - opencode.json
  - .mcp.json
---

# Agent pack synchronization

- Rules: edit .agents/rules/**/*.md, the only copy, then run python3 scripts/sync_agents.py. Claude Code reads generated links in .claude/rules/; Codex, OpenCode and Antigravity read the generated AGENTS.md block. An alwaysApply rule must not have `trigger`: Antigravity could load it a second time; sync refuses it. Do not edit that block or the links by hand.
- Skills: edit .agents/skills/. .claude/skills is a link; Codex, OpenCode and Antigravity discover .agents/skills natively.
- MCP, shared subagents and Codex/OpenCode project settings: edit config/agent-pack.json, then synchronize. Never edit generated outputs directly.
- Shipped subagent prompts: config/subagents/*.md (named by prompt_file), pack-owned and replaced on upgrade. A project's own prompt goes inline (prompt) or in its own file outside config/subagents/.
- Commands: edit config/commands/*.md, then synchronize. They become explicit-only skills for Claude, Codex and Antigravity (unless invocation.auto_commands in config/agent-pack.json names them) and opencode.json commands for OpenCode. invocation.new_session (manual, propose, auto) says who starts the next session after a handoff.
- New/renamed rules or skills: update AGENTS.md outside its generated block.
- Layout/bootstrap changes: update README.md and docs/shared-agent-context.md.

Before finishing, run `python3 scripts/sync_agents.py --check` (step 4 of the ap-docs-sync-before-push skill). The Claude Code hook reports sync errors without blocking the editor; do not claim hook success means synchronization succeeded.
