# agent-pack

**Why.** When you work with more than one AI coding agent — Claude Code, Codex, OpenCode or Google Antigravity — rules, skills, slash commands, subagents, MCP servers and project decisions quickly drift apart across tool-specific config folders. `agent-pack` keeps one canonical source in Git and generates every client's native adapter files safely, so switching tool, agent or model never loses project knowledge.

## Requirements

- **OS:** Linux (macOS is untested since 2026-10-30; Windows is not supported because scripts use `fcntl` locks and symlinks).
- **Runtime:** Python 3.11+ with **zero external Python dependencies** (standard library only).
- **Supported clients:** Claude Code, Codex, OpenCode (`2.3.2+`), Google Antigravity CLI `agy` (`1.5.17+`). Cursor is not supported (bootstrap migrates Cursor-era projects).

## 5-Minute Quick Start

Run directly with `uvx` (no clone required):

```bash
uvx --from git+https://github.com/19h82m/agent-pack agent-pack init /absolute/path/to/new-project
uvx --from git+https://github.com/19h82m/agent-pack agent-pack upgrade /absolute/path/to/project --preview
uvx --from git+https://github.com/19h82m/agent-pack agent-pack doctor --root /absolute/path/to/project
```

Or clone the pack once on your machine:

```bash
git clone https://github.com/19h82m/agent-pack.git
cd agent-pack
```

### 1. New project (empty directory)

```bash
python3 scripts/bootstrap.py --target /absolute/path/to/new-project
python3 -B /absolute/path/to/new-project/scripts/doctor.py
```

### 2. Existing project (preview first, writes nothing)

```bash
python3 -B scripts/bootstrap.py --target /absolute/path/to/project --preview
python3 scripts/bootstrap.py --target /absolute/path/to/project
```

Resolve any reported `CONFLICT` or `MANUAL MERGE` items (`.gitignore`, Claude Code hooks, pre-commit). Fill `templates/project-profile.md`, copy it into `.agents/rules/`, and sync.

### 3. Upgrade an installed project

```bash
python3 -B scripts/bootstrap.py --target /absolute/path/to/project --upgrade --preview
python3 scripts/bootstrap.py --target /absolute/path/to/project --upgrade
```

Unchanged pack files update automatically; local edits are kept; conflicts stop the upgrade before writing. Project-owned files are never overwritten — `REVIEW` stays visible in `--upgrade --preview` and `doctor.py` until merged or accepted with `python3 scripts/bootstrap.py --accept-review PATH`.

## How it works

```mermaid
flowchart LR
  subgraph Sources["Single Source (edit here)"]
    R[".agents/rules/**/*.md"]
    S[".agents/skills/"]
    C["config/commands/*.md"]
    J["config/agent-pack.json"]
    M["docs/agent-memory/"]
  end

  Sync["scripts/sync_agents.py\n(preview · backup · rollback)"]

  R --> Sync
  S --> Sync
  C --> Sync
  J --> Sync

  subgraph Adapters["Generated Client Adapters"]
    CC["Claude Code\n.claude/rules · .claude/agents\n.claude/skills · .mcp.json"]
    CX["Codex\nAGENTS.md · .codex/config.toml\n.codex/agents/*.toml"]
    OC["OpenCode\nAGENTS.md · opencode.json\n.opencode/agents/*.md"]
    AG["Antigravity\nAGENTS.md · .agents/agents/*.md\n.agents/mcp_config.json"]
  end

  Sync --> CC
  Sync --> CX
  Sync --> OC
  Sync --> AG
  M -. shared in Git .-> Adapters
```

## What's included

- **One source, four adapters.** Edit rules, skills, commands and `config/agent-pack.json` once. `scripts/sync_agents.py` generates each client's files, refuses to overwrite hand edits, previews diffs, backs up every changing run and rolls back on demand.
- **Shared subagents.** `reviewer`, `explorer` and `docs-sync` (read-only), `test-runner` (diagnoses failures) and `task-implementer` (one task, one commit in a named worktree).
- **Cross-check in rounds (`/ap-cross-check`).** Runs Claude Code and a second agent (Codex, Antigravity or OpenCode, with ordered fallbacks in `config/agents.json` or `config/cross-check.json`) independently in a temporary worktree for up to N rounds. Note: the model IDs in `config/cross-check.json` and `config/agents.json` are defaults — adjust them to the models available on your accounts. Details: [docs/cross-check.md](docs/cross-check.md).
- **Parallel work (`/ap-parallel` & `--queue`).** Splits a plan into waves of independent worktree groups or runs a long task list unattended on line branches with per-commit reviews and end-of-run questions. Settings live in `config/parallel.json`. Details: [docs/shared-agent-context.md](docs/shared-agent-context.md#parallel-work).
- **Memory & handoffs in Git.** Status-tracked notes (`candidate`, `approved`, `deprecated`) with `scripts/check_memory.py`, plus `/ap-handoff`, `/ap-whats-left` and `/ap-one-by-one` to carry context across clients and models. Read-only native session lookup via `scripts/sessions.py` (with best-effort secret redaction).
- **Fleet panel (`plugins/fleet-board/`).** Claude Code side panel showing every local session, cross-check run, and `/ap-parallel` / `/ap-one-by-one` progress (`Runs` block), with optional panel-mode approvals. English by default (`FLEET_LANG=bg` for Bulgarian). Details: [docs/fleet-board.md](docs/fleet-board.md).
- **Health check & local CI.** `scripts/doctor.py` gives a read-only report of sync drift, memory notes, lock status and installed clients; `scripts/local_ci.py` mirrors GitHub Actions before every push.

## Where to edit

| Source | Consumers |
|--------|-----------|
| `.agents/rules/**/*.md` | Claude Code through generated links in `.claude/rules/`; generated `AGENTS.md` block for Codex, OpenCode and Antigravity |
| `.agents/skills/` | Codex, OpenCode and Antigravity directly; Claude Code through `.claude/skills` link |
| `config/commands/*.md` | Explicit-only skills for Claude and Antigravity (`/NAME`) and Codex (`$NAME`); `opencode.json` commands for OpenCode |
| `config/agent-pack.json` | MCP servers (Antigravity: only those with `"antigravity": true`) and shared subagents for all four clients; project Codex/OpenCode settings under `clients` |
| `docs/agent-memory/` | Shared decisions and working agreements: [index](docs/agent-memory/README.md) and [contract](docs/agent-memory/CONTRACT.md) |
| `docs/agent-memory/sessions/` | Session handoffs written by `/ap-handoff` |
| `llm-wiki/` | Optional source-based knowledge, created on first ingest |

Generated outputs are one-way: edit the source, never the output.

```bash
python3 -B scripts/sync_agents.py --preview          # planned changes, writes nothing
python3 scripts/sync_agents.py                       # apply; prints a backup ID
python3 -B scripts/sync_agents.py --rollback ID      # restore one run
python3 -B scripts/sync_agents.py --prune-backups    # list old backups; add --yes to delete
```

## Continue in another client

1. Run `/ap-handoff` (Codex: `$ap-handoff`) to write `docs/agent-memory/sessions/YYYY-MM-DD-topic.md`.
2. Start the next session in any client or model — the always-on `agent-memory` rule reads the newest matching handoff.
3. Promote durable decisions to `docs/agent-memory/` notes once approved.

Look up earlier native sessions directly (read-only, secrets masked; `--raw` turns masking off):

```bash
python3 -B scripts/sessions.py list
python3 -B scripts/sessions.py show ID [--tools]
python3 -B scripts/sessions.py [--memory] search PATTERN [--limit N]
python3 -B scripts/sessions.py handoffs [--topic REGEX]
```

## Verify

Run the full CI mirror before pushing:

```bash
python3 -B scripts/local_ci.py
```

Or run individual checks:

```bash
python3 -B -m unittest discover -s scripts -p 'test_*.py'
python3 -B -m unittest discover -s plugins/fleet-board/scripts -p 'test_*.py'
python3 -B scripts/check_memory.py
python3 -B scripts/sync_agents.py --check
python3 -B scripts/doctor.py
python3 -B scripts/check_clients.py --json
```

For full bootstrap, migration, upgrade, hook and client details, see [docs/shared-agent-context.md](docs/shared-agent-context.md), [docs/compatibility.md](docs/compatibility.md) and [docs/agent-pack-changelog.md](docs/agent-pack-changelog.md).

## Limits

Native chats and session histories, credentials, account settings and each client's own memory database are not synchronized; shared knowledge lives in Git as handoffs, memory notes and the optional wiki. `reports/` and `research_notes/` are ignored by Git, except `final-result.md` of each `/ap-cross-check` run under `reports/cross-check/`. Never store secrets in shared files.

## Contributing & Security

- Contributing guide: [CONTRIBUTING.md](CONTRIBUTING.md)
- Security policy & private vulnerability reporting: [SECURITY.md](SECURITY.md)

## License

MIT; see [LICENSE](LICENSE). Vendored third-party skills keep their own MIT licenses: [karpathy-guidelines](.agents/skills/karpathy-guidelines/LICENSE) and [karpathy-llm-wiki](.agents/skills/karpathy-llm-wiki/LICENSE).
