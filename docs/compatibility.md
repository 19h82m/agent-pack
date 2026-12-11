# Client Compatibility Matrix

Recorded per release from `python3 -B scripts/check_clients.py --json` plus manual delegation checks (`docs/shared-agent-context.md#native-client-verification`). Blocked or unverified items stay visible until verified with a real client run.

| Client | Minimum version | Tested version | Skill discovery | Subagent discovery | Subagent execution / real turn | Notes |
|--------|-----------------|----------------|-----------------|--------------------|--------------------------------|-------|
| Claude Code | — | 2.1.333 | OK | OK | OK | Full hooks (`sync_agents`, `note_context`, `notify`, `context_watch`), `fleet-board` plugin, background subagents |
| Codex | — | 0.172.0 | OK | OK | OK | Read-only subagents enforced by prompt; `/ap-cross-check` isolates MCP with `--ignore-user-config` and `-c features.apps=false` |
| OpenCode | 2.3.2 | 2.3.2 | OK | OK | Blocked (not verified with real model turn in 0.98.0) | Native 2.x format (`opencode.json` + `.opencode/agents/*.md`); permissions verified via `opencode debug agents` / `debug config` |
| Antigravity (`agy`) | 1.5.17 | 1.5.25 | OK | OK | OK | Explicit MCP opt-in (`"antigravity": true`); `sessions.py` reads the prompts from Antigravity's JSON files; agent replies are not available |

## Platform support

| OS | Status | Notes |
|----|--------|-------|
| Linux | Supported (CI `ubuntu-latest`) | Full feature set including `fcntl` locks, `/proc` PID checks, `notify.py` |
| macOS | Tested in CI (`macos-latest`, run by hand before each release) | Core scripts, sync, bootstrap, memory and tests run; `notify.py` and `/proc`-based PID start checks are Linux-only no-ops/fallbacks |
| Windows | Not supported | Checks that leave project files unchanged (`doctor`, `--check`) import `fcntl` lazily; write/lock paths and symlinks require POSIX |
