<div align="center">

# Agent Pack

### The Multi-Agent Engineering Toolkit

**Different agents. Shared memory. Coordinated development.**

Claude Code · Codex · OpenCode · Antigravity

Orchestration · Cross-agent Review · Persistent Memory

Parallel Development · Synchronization · Fleet Monitoring

</div>

---

**Why.** When you work with more than one AI coding agent — Claude Code, Codex, OpenCode or Google Antigravity — rules, skills, slash commands, subagents, MCP servers and project decisions quickly drift apart across tool-specific config folders. `agent-pack` keeps one canonical source in Git and generates every client's native adapter files safely, so switching tool, agent or model never loses project knowledge.

## Requirements

- **OS:** Linux; macOS runs the core scripts and tests in the pack's CI (`macos-latest`, after each merge to main), but `notify.py` and the `/proc`-based process checks are Linux-only ([compatibility](docs/compatibility.md)); Windows is not supported because scripts use `fcntl` locks and symlinks.
- **Runtime:** Python 3.11+ with **zero external Python dependencies** (standard library only).
- **Tools:** `git`; `uv` for `uvx` and `scripts/local_ci.py`; `gh` for the pull request and issue features (`glab` for GitLab issues).
- **Supported clients:** Claude Code, Codex, OpenCode (`2.3.2+`), Google Antigravity CLI `agy` (`1.5.17+`). Cursor is not supported; a Cursor-era project upgrades with pack 0.99 first.

## 5-Minute Quick Start

Run directly with `uvx` (no clone required), pinned to a release tag (use the newest one):

```bash
uvx --from git+https://github.com/19h82m/agent-pack@v2.8.0 agent-pack init /absolute/path/to/new-project
uvx --from git+https://github.com/19h82m/agent-pack@v2.8.0 agent-pack upgrade /absolute/path/to/project --preview
uvx --from git+https://github.com/19h82m/agent-pack@v2.8.0 agent-pack doctor --root /absolute/path/to/project
```

Every subcommand (`agent-pack <command> --help` lists its options; an unknown or misspelt option stops with exit code 2 before anything is written):

| Command | What it does |
|---------|--------------|
| `init DIR` / `upgrade DIR [--preview]` | install the pack into a project, or upgrade it (preview first) |
| `accept-review PATH... [--target DIR]` | accept a project-owned file you merged by hand after an upgrade |
| `doctor [--root DIR] [--json]` | health report that leaves project files unchanged (the sync check opens a lock file in the temp directory): sync drift, memory notes, locks, clients, always-on context size (`--json` fields in docs/shared-agent-context.md) |
| `projects [--dir DIR] [--json]` | one status line per agent-pack project in a folder (default: the current folder, or its parent inside a project) |
| `check-memory` | check the memory notes of the project in the current folder |
| `sync`, `preflight`, `worktrees` | the same as `scripts/sync_agents.py`, `scripts/preflight.py` and `scripts/worktrees.py` |
| `tidy` | fetch, then show merged worktrees and local branches to remove and whether `main` can be fast-forwarded; asks per group in a terminal, removes nothing without an answer, only lists remote branches |

Or clone the pack once on your machine:

```bash
git clone https://github.com/19h82m/agent-pack.git
cd agent-pack
```

The pack runs hooks in every session, so install a release rather than a moving `main`: `git checkout vX.Y.Z` (the newest tag) before bootstrap, or `git+https://github.com/19h82m/agent-pack@vX.Y.Z` with `uvx`, and read the `--upgrade --preview` of a new one first. SECURITY.md lists what the pack does not protect.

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

Resolve any reported `CONFLICT` or `MANUAL MERGE` items (`.gitignore`, Claude Code hooks, pre-commit). A `LEGACY HOOK` (a `.codex/hooks.json` that Codex imported from the pack's Claude hooks) needs nothing: bootstrap archives it and writes the pack's Codex hook. Fill `templates/project-profile.md`, copy it into `.agents/rules/`, and sync.

### Configure

Every setting a project can change (each file under `config/`, which subagent and external agent does what on which model and why, the environment variables) is listed with its default in [docs/configuration.md](docs/configuration.md).

### 3. Upgrade an installed project

First read the `Upgrade` section of each newer release in [the changelog](docs/agent-pack-changelog.md) and make its hand edits in project-owned files such as `config/agent-pack.json` and `config/agents.json`. Some must come before the upgrade: from 1.x, rename the agent keys to `ap-*` first, or the upgrade rolls back.

```bash
python3 -B scripts/bootstrap.py --target /absolute/path/to/project --upgrade --preview
python3 scripts/bootstrap.py --target /absolute/path/to/project --upgrade
```

Unchanged pack files update automatically; local edits are kept; conflicts stop the upgrade before writing. Project-owned files are never overwritten — `REVIEW` stays visible in `--upgrade --preview` and `doctor.py` until merged or accepted with `python3 scripts/bootstrap.py --accept-review PATH`. Preview statuses, project-owned files, the MANUAL MERGE list, projects older than 0.97 and recovery after an interrupted upgrade: [docs/install-and-upgrade.md](docs/install-and-upgrade.md).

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
    CX["Codex\nAGENTS.md · .codex/config.toml\n.codex/agents/*.toml · .codex/hooks.json"]
    OC["OpenCode\nAGENTS.md · opencode.json\n.opencode/agents/*.md"]
    AG["Antigravity\nAGENTS.md · .agents/agents/*.md\n.agents/mcp_config.json · .agents/hooks.json"]
  end

  Sync --> CC
  Sync --> CX
  Sync --> OC
  Sync --> AG
  M -. shared in Git .-> Adapters
```

## What's included

- **One source, four adapters.** Edit rules, skills, commands and `config/agent-pack.json` once. `scripts/sync_agents.py` generates each client's files, refuses to overwrite hand edits, previews diffs, backs up every changing run and rolls back on demand.
- **Shared subagents.** `ap-reviewer`, `ap-security-reviewer` (security only, for risky changes), `ap-explorer` and `ap-docs-sync` (these four are read-only; on Codex by prompt only, see SECURITY.md), `ap-test-runner` (diagnoses failures) and `ap-task-implementer` (one task, one commit in a named worktree).
- **Cross-check in rounds (`/ap-cross-check`).** Runs two agents, any two of Claude Code, Codex, Antigravity and OpenCode (by default for new projects Antigravity against Codex; an existing project keeps its pair until it edits `config/agents.json`; each side with ordered fallbacks in `config/agents.json`; without it Claude Code against the agent of `config/cross-check.json`), independently in a temporary worktree for up to N rounds; a Claude Code round is capped at $10 by default (`max_budget_usd`), and `--pending`, `--status` and `--resume RUN` list and continue unfinished runs. Note: the model IDs in `config/cross-check.json` and `config/agents.json` are defaults — adjust them to the models available on your accounts. Details: [docs/cross-check.md](docs/cross-check.md).
- **Parallel work (`/ap-parallel` & `--queue`).** Splits a plan into waves of independent worktree groups or runs a long task list unattended on line branches with per-commit reviews and end-of-run questions; scripted post-task, wave and pre-merge checks (`scripts/queue_state.py`), retry limits (`max_task_starts`, `max_fixup_rounds`) and `[stale]` task detection keep a long run safe; fixups of concrete review findings run on Sonnet. Settings live in `config/parallel.json`. Details: [docs/shared-agent-context.md](docs/shared-agent-context.md#parallel-work).
- **Review before merge.** `review_before_merge` in `config/ci-checks.json` (`code`, `all` or `off`; read from the PR's base branch, so a branch cannot turn off its own review) and `preflight.py --review-needed` (before the push; `<PR>` before the merge) decide whether a branch gets an external review, run before the push so that fixups do not run CI again, and checked before the merge; after the first round the gate reviews only fixups and commits no review covered yet, and the whole range again after a retarget or a rewritten branch. Details: [the gate skill](.agents/skills/ap-docs-sync-before-push/SKILL.md) (step 7a).
- **Memory & handoffs in Git.** Status-tracked notes (`candidate`, `approved`, `deprecated`) with `scripts/check_memory.py`, plus `/ap-handoff`, `/ap-whats-left` and `/ap-one-by-one` to carry context across clients and models. Read-only native session lookup via `scripts/sessions.py` (with best-effort secret redaction). `/ap-usage` keeps an append-only token usage ledger per project (`scripts/usage_ledger.py`, `reports/usage/`), since Claude Code deletes transcripts after 30 days.
- **Fleet panel (`plugins/fleet-board/`).** Claude Code side panel showing every local session, cross-check run, and `/ap-parallel` / `/ap-one-by-one` progress (`Runs` block), with optional panel-mode approvals. English by default (`FLEET_LANG=bg` for Bulgarian). Details: [docs/fleet-board.md](docs/fleet-board.md).
- **Health check & local CI.** `scripts/doctor.py` gives a report (project files unchanged) of sync drift, memory notes, lock status, installed clients and the size of the always-on context; `scripts/local_ci.py` mirrors GitHub Actions before every push.

### Commands

Shared commands from `config/commands/`: `/NAME` in Claude Code, OpenCode and Antigravity, `$NAME` in Codex.

| Command | Use it to |
|---------|-----------|
| `/ap-cross-check` | let two agents (by default Antigravity and Codex) analyse one task independently and check each other in rounds |
| `/ap-parallel` | run the groups of a plan in parallel worktrees; `--queue <source>` for a long task list |
| `/ap-preflight` | run the project's declared CI checks (`config/ci-checks.json`) from this worktree before pushing; `--status` checks whether the last run still matches the current worktree; `--review-needed` says whether the branch gets an external review (`review_before_merge`): before the push without a number, before the merge with the PR's |
| `/ap-handoff` | write a handoff to `docs/agent-memory/sessions/` before switching client, model or session |
| `/ap-whats-left` | list what handoffs left open and the open issues (GitHub or GitLab), with traces of what later commits, handoffs and closed issues closed |
| `/ap-one-by-one` | walk through such a list, or one from an earlier answer, one item at a time |
| `/ap-usage` | update the project's token usage ledger in `reports/usage/` (Claude Code in list-price dollars, Codex and OpenCode in tokens), break down the period since the last usage report and write a new one with findings and levers |
| `/ap-tasks-from-notes` | turn meeting notes or a transcript, chat exports, emails or comments into a draft of tasks, requirements, decisions and open questions with their sources; then, after your yes, a list for `/ap-parallel --queue`, issues or a file |

### Claude Code hooks

| Hook | What it does |
|------|--------------|
| `sync_agents.py` (after Edit, Write, Bash) | synchronizes generated files and reports failures to the agent without blocking |
| `note_context.py` (before Read and edits) | names the memory note whose `Paths` match the file, once per session |
| `context_watch.py` (after every tool, on each prompt) | at 40 % of the context suggests updating the handoff and `/clear` once the task is finished; at 50 % asks the agent to write or update the session's handoff now, start no new work, finish only the step in progress and hand over once the running work ended; with `AGENT_PACK_NEW_SESSION` (a launcher command) and `invocation.new_session` of `config/agent-pack.json` at `auto` (or `propose`, after the user's yes) the agent starts the next session from the handoff itself with `scripts/new_session.py`, which refuses while work still runs; a Claude Code subagent, a Codex subagent through the generated `.codex/hooks.json`, an Antigravity subagent through the generated `.agents/hooks.json` and an OpenCode subagent through the pack's `.opencode/plugins/agent-pack-context/index.ts`, at `AGENT_PACK_SUBAGENT_HANDOFF_AT` tokens (200000) is told once (OpenCode: on every model request from then on, from OpenCode 2.4.4), unless its commit is already made, to stop without committing and end with `STATUS: PARTIAL` and a handoff, so the parent continues with a fresh one ([details](docs/shared-agent-context.md#synchronization-and-conflicts)) |
| `agent_model_guard.py` (before Agent calls) | denies a general-purpose subagent without an explicit `model` and a typed one asked for a stronger model than its own; `AGENT_PACK_MODEL_GUARD=0` turns it off |
| `notify.py` (end of turn, questions, plan approval, permission prompts) | rings the terminal bell and plays a sound; Ghostty and similar terminals put 🔔 in front of the tab title. Linux only; `AGENT_PACK_NOTIFY=0` turns it off, `AGENT_PACK_NOTIFY_SOUND=0` only the sound |
| `bootstrap_claude_memory.py` (session start) | creates only a private pointer to `docs/agent-memory/` |

Codex gets only the subagent context watch above (the generated `.codex/hooks.json`; outside the pack's checkout, for example when Codex runs it from `~/.codex/memories`, it prints `{}`), OpenCode only the same watch through the pack's plugin `.opencode/plugins/agent-pack-context/index.ts`, and Antigravity only the same watch through the generated `.agents/hooks.json`; otherwise Codex, OpenCode and Antigravity follow `AGENTS.md` and the commit and CI checks. Details: [docs/shared-agent-context.md](docs/shared-agent-context.md#synchronization-and-conflicts).

## Where to edit

| Source | Consumers |
|--------|-----------|
| `.agents/rules/**/*.md` | Claude Code through generated links in `.claude/rules/`; generated `AGENTS.md` block for Codex, OpenCode and Antigravity |
| `.agents/skills/` | Codex, OpenCode and Antigravity directly; Claude Code through `.claude/skills` link |
| `config/commands/*.md` | Explicit-only skills for Claude and Antigravity (`/NAME`) and Codex (`$NAME`), unless `invocation.auto_commands` of `config/agent-pack.json` lets the model start them; `opencode.json` commands for OpenCode. `config/commands/NAME/` holds reference text a command reads on demand (for example `/ap-parallel --queue`, `/ap-cross-check --manual`) |
| `config/agent-pack.json` | MCP servers (Antigravity: only those with `"antigravity": true`) and shared subagents for all four clients; project Codex/OpenCode settings under `clients` |
| `config/subagents/*.md` | Prompts of the shipped subagents, named by `prompt_file` in `config/agent-pack.json`; pack-owned, so an upgrade updates them |
| `docs/agent-memory/` | Shared decisions and working agreements: [index](docs/agent-memory/README.md) and [contract](docs/agent-memory/CONTRACT.md) |
| `docs/agent-memory/sessions/` | Session handoffs written by `/ap-handoff`; keep them in Git (this public pack repository ignores its own) |
| `config/tracker.json` | Issue tracker for `/ap-whats-left`, `/ap-handoff` and `/ap-one-by-one`: `kind` (auto, github, gitlab, none) and `create` (ask, never) |
| `llm-wiki/` | Optional source-based knowledge, created on first ingest |

Generated outputs are one-way: edit the source, never the output.

```bash
python3 -B scripts/sync_agents.py --preview          # planned changes, writes nothing
python3 scripts/sync_agents.py                       # apply; prints a backup ID
python3 -B scripts/sync_agents.py --rollback ID      # restore one run
python3 -B scripts/sync_agents.py --prune-backups    # list old backups; add --yes to delete
```

## Languages

The pack sets no conversation language. Agents answer in the language you write in, or in the one your own client
instructions set (for example `~/.claude/CLAUDE.md` or a global `AGENTS.md`). The settings below are all the pack has:

| What | Setting | Default |
|------|---------|---------|
| Everything written to Git: code, comments, docs, commit messages, rules, skills, notes, handoffs | always-on rule `.agents/rules/repository-language.md` | English |
| Plans, questions and end pages of `/ap-parallel`, `/ap-one-by-one` and `/ap-cross-check --manual` | none: the command text says "in the user's language" | the language of the conversation |
| `final-result.md` of a cross-check | `language` in `config/cross-check.json` (a language name such as `"German"`) | `null`: English |
| Fleet panel UI | `FLEET_LANG` in the session's environment, or the plugin option `lang` (`en`, `bg`) | English |

To keep a repository in another language, edit `.agents/rules/repository-language.md` and run
`python3 scripts/sync_agents.py`. The rule is pack-managed: an upgrade keeps your edited copy, and stops with a
conflict to merge by hand only when the pack changed the rule too ([install and upgrade](docs/install-and-upgrade.md)).

## Continue in another client

1. Run `/ap-handoff` (Codex: `$ap-handoff`) to write `docs/agent-memory/sessions/YYYY-MM-DD-topic.md`.
2. Start the next session in any client or model — the always-on `agent-memory` rule reads the newest matching handoff.
3. Promote durable decisions to `docs/agent-memory/` notes once approved, and items that outlive the next sessions to issues (`/ap-handoff` proposes them; the handoff keeps `-> #N`).

Handoffs belong in Git, so they move with the project. This pack's own repository is public and ignores `docs/agent-memory/sessions/`; its durable open items live in GitHub issues instead. A project that is not public should not copy that ignore line.

Look up earlier native sessions directly (read-only, secrets masked; `--raw` turns masking off):

```bash
python3 -B scripts/sessions.py [--client all|claude|codex|opencode|antigravity] list   # Antigravity: prompts only
python3 -B scripts/sessions.py show ID [--tools]
python3 -B scripts/sessions.py [--memory] search PATTERN [--limit N]
python3 -B scripts/sessions.py handoffs [--topic REGEX]
python3 -B scripts/sessions.py handoff-facts [--commits N]   # deterministic Git state and today's handoffs for /ap-handoff
python3 -B scripts/sessions.py resume [FILE]   # the Resume text of the newest (or named) handoff, to paste after /clear
python3 -B scripts/sessions.py issues [--closed-since YYYY-MM-DD]
python3 -B scripts/sessions.py stats [--since YYYY-MM-DD] [--until YYYY-MM-DD]   # Claude Code tokens per model and subagent
```

## Verify

Before pushing, run `python3 -B scripts/local_ci.py`: it runs the same checks as CI from a clean checkout of `HEAD`, on Python 3.11 (`--all` adds the newest, as CI does); `--ref <commit>` checks another commit, with mypy on that commit's own `TYPED` list. The single steps are listed in [CONTRIBUTING.md](CONTRIBUTING.md#development-checks).

For full bootstrap, migration, upgrade, hook and client details, see [docs/install-and-upgrade.md](docs/install-and-upgrade.md), [docs/configuration.md](docs/configuration.md), [docs/shared-agent-context.md](docs/shared-agent-context.md), [docs/compatibility.md](docs/compatibility.md) and [docs/agent-pack-changelog.md](docs/agent-pack-changelog.md).

## Limits

Native chats and session histories, credentials, account settings and each client's own memory database are not synchronized; shared knowledge lives in Git as handoffs, memory notes and the optional wiki. `reports/` and `research_notes/` are ignored by Git, except `final-result.md` of each `/ap-cross-check` run under `reports/cross-check/`. Never store secrets in shared files.

Not goals of the pack: Windows support, a distributed scheduler or remote workers (`/ap-parallel` and `/ap-cross-check` start agent CLIs on the local machine), a web dashboard (the Fleet panel and `run_progress.py show` cover monitoring), an account or credential pool shared between agents, and enterprise administration such as central policy, user management or audit. The pack stays a Git-based toolkit that runs on the developer's own machine; proposals in these directions are declined unless a real need changes that.

## Contributing & Security

- Contributing guide: [CONTRIBUTING.md](CONTRIBUTING.md)
- Security policy & private vulnerability reporting: [SECURITY.md](SECURITY.md)

## License

MIT; see [LICENSE](LICENSE). Vendored third-party skills keep their own MIT licenses: [ap-karpathy-guidelines](.agents/skills/ap-karpathy-guidelines/LICENSE) and [ap-karpathy-llm-wiki](.agents/skills/ap-karpathy-llm-wiki/LICENSE).
