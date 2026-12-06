# Project name

Describe what this project does, how to run it and how to test it.

## Agent pack

This project uses a shared agent pack for Claude Code, Codex, OpenCode and Google Antigravity. Fill templates/project-profile.md, copy it into .agents/rules/ and sync. Edit rules in .agents/rules/, skills in .agents/skills/, commands in config/commands/, and MCP servers and subagents in config/agent-pack.json, then run:

    python3 scripts/sync_agents.py
    python3 scripts/sync_agents.py --check

Shared decisions and session handoffs live in docs/agent-memory/. Details: [shared context](docs/shared-agent-context.md).
