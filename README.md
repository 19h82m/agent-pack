<div align="center">

# Agent Pack

### The Multi-Agent Engineering Toolkit

**Different agents. Shared memory. Coordinated development.**

Claude Code · Codex · OpenCode · Antigravity

Orchestration · Cross-agent Review · Persistent Memory

Parallel Development · Synchronization · Fleet Monitoring

</div>

---

## Overview

When you work across multiple AI coding agents — **Claude Code**, **Codex**, **OpenCode** and **Google Antigravity** — rules, skills, slash commands, subagents, MCP servers and engineering decisions quickly drift apart across tool-specific config folders.

**Agent Pack** solves this by keeping **one canonical source in Git** and generating every client's native adapter files safely, while adding the missing engineering workflow layer on top:

- **One Source, Four Clients** — Edit rules, skills, commands, subagents and MCP config once; `scripts/sync_agents.py` synchronizes Claude Code, Codex, OpenCode and Antigravity with previews, backups, conflict protection and rollback.
- **Multi-Agent Orchestration & Independent Cross-Check** — Run two different agents in adversarial rounds (`/ap-cross-check`), split plans into parallel Git worktrees (`/ap-parallel` and `--queue`), and require an independent external review before pushing or merging.
- **Lean Engineering & Deterministic Gates** — Enforce Karpathy behavioral rules, Decision Ladder, `shortcut:` debt markers, diff-only lean reviews, `Already decided` repeat-review tracking, Git-tree test freshness (`preflight.py --status`), recorded review coverage and local CI mirroring (`local_ci.py`). Deterministic Python helpers calculate task readiness and publication eligibility; the coordinating agent makes semantic decisions.
- **Shared Memory & Cost Observability** — Carry decisions and handoffs in Git across clients and models (`/ap-handoff`, `/ap-whats-left`, `/ap-one-by-one`), monitor live sessions in Fleet Board (`plugins/fleet-board/`), and track real spend, rework share and `/ap-parallel` first-pass rates (`/ap-usage`). Compare token usage, tool reads and adjudicated findings across matching review ranges before changing model or context policies.

## Table of Contents

- [Requirements](#requirements)
- [5-Minute Quick Start](#5-minute-quick-start)
- [How It Works](#how-it-works)
- [Shared Rules & Lean Engineering](#shared-rules--lean-engineering)
- [Shared Subagents](#shared-subagents)
- [Shared Commands (Full Reference)](#shared-commands-full-reference)
- [Quality Gates & Pre-Push Workflow](#quality-gates--pre-push-workflow)
- [Memory, Handoffs, Sessions & Usage Telemetry](#memory-handoffs-sessions--usage-telemetry)
- [Context & Cost Tuning](#context--cost-tuning)
- [Fleet Panel & Client Hooks](#fleet-panel--client-hooks)
- [Where to Edit](#where-to-edit)
- [Languages](#languages)
- [Verify](#verify)
- [Limits](#limits)
- [Contributing, Security & License](#contributing-security--license)

---

## Requirements

- **OS:** Linux; macOS runs the core scripts and tests in the pack's CI (`macos-latest`, on the manually dispatched release checks), but `notify.py` and the `/proc`-based process checks are Linux-only ([compatibility](docs/compatibility.md)); Windows is not supported because scripts use `fcntl` locks and symlinks.
- **Runtime:** Python 3.11+ with **zero external Python dependencies** (standard library only).
- **Tools:** `git`; `uv` for `uvx` and `scripts/local_ci.py`; `gh` for pull request and GitHub issue features (`glab` for GitLab issues).
- **Supported clients:** Claude Code, Codex, OpenCode (`2.3.2+`), Google Antigravity CLI `agy` (`1.5.17+`). Cursor is not supported; a Cursor-era project upgrades with pack `0.99` first.

## 5-Minute Quick Start

Run directly with `uvx` (no clone required), pinned to a release tag (use the newest one):

```bash
uvx --from git+https://github.com/19h82m/agent-pack@v2.10.0 agent-pack init /absolute/path/to/new-project
uvx --from git+https://github.com/19h82m/agent-pack@v2.10.0 agent-pack upgrade /absolute/path/to/project --preview
uvx --from git+https://github.com/19h82m/agent-pack@v2.10.0 agent-pack doctor --root /absolute/path/to/project
```

### CLI Subcommands (`agent-pack <command>`)

Run `agent-pack <command> --help` for options; an unknown or misspelt option exits with code `2` before writing anything:

| Command | What it does |
|---------|--------------|
| `init DIR` / `upgrade DIR [--preview]` | Install the pack into a project, or upgrade an existing installation (always preview first). |
| `accept-review PATH... [--target DIR]` | Mark a project-owned file as accepted after merging upstream changes by hand. |
| `doctor [--root DIR] [--json]` | Read-only health report (leaves project files unchanged; sync check uses a temp lock): sync drift, memory notes, lock status, client readiness, and always-on context size ([`--json` fields](docs/shared-agent-context.md)). |
| `projects [--dir DIR] [--json]` | Print one status line per `agent-pack` project in a directory (default: current directory, or its parent when inside a project). |
| `check-memory` | Validate `docs/agent-memory/` metadata, statuses, index links, secret redaction and stale `Paths:`. |
| `sync`, `preflight`, `worktrees` | Direct wrappers for `scripts/sync_agents.py`, `scripts/preflight.py` and `scripts/worktrees.py`. |
| `tidy` | Fetch, then show merged worktrees and local branches ready to delete and whether `main` can fast-forward; asks per group in a terminal, never deletes without confirmation, and only lists remote branches. |

### Clone-Based Install & Upgrade

Or clone the pack once locally:

```bash
git clone https://github.com/19h82m/agent-pack.git
cd agent-pack
```

The pack installs session hooks, so pin a release tag rather than a moving `main` (`git checkout vX.Y.Z` or `uvx --from ...@vX.Y.Z`) and read `--upgrade --preview` first. See [SECURITY.md](SECURITY.md) for the trust boundary.

#### 1. New project (empty directory)

```bash
python3 scripts/bootstrap.py --target /absolute/path/to/new-project
python3 -B /absolute/path/to/new-project/scripts/doctor.py
```

#### 2. Existing project (preview first, writes nothing)

```bash
python3 -B scripts/bootstrap.py --target /absolute/path/to/project --preview
python3 scripts/bootstrap.py --target /absolute/path/to/project
```

Resolve any reported `CONFLICT` or `MANUAL MERGE` items (`.gitignore`, Claude Code hooks, pre-commit). A `LEGACY HOOK` (a `.codex/hooks.json` imported by Codex from the pack's Claude hooks) is archived and replaced automatically. Fill `templates/project-profile.md`, copy it into `.agents/rules/`, and run `python3 scripts/sync_agents.py`.

#### 3. Upgrade an installed project

Read the `Upgrade` section of each newer release in [docs/agent-pack-changelog.md](docs/agent-pack-changelog.md) and apply any manual edits in project-owned files (`config/agent-pack.json`, `config/agents.json`). From 1.x, rename agent keys to `ap-*` before upgrading.

```bash
python3 -B scripts/bootstrap.py --target /absolute/path/to/project --upgrade --preview
python3 scripts/bootstrap.py --target /absolute/path/to/project --upgrade
```

Unchanged pack files update automatically; local edits are preserved; conflicts stop before writing. Project-owned files are never overwritten — `REVIEW` stays visible in `--upgrade --preview` and `doctor.py` until merged or accepted via `python3 scripts/bootstrap.py --accept-review PATH`. See [docs/install-and-upgrade.md](docs/install-and-upgrade.md) and [docs/configuration.md](docs/configuration.md) for all settings and defaults.

---

## How It Works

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

Generated outputs are strictly one-way: edit the canonical source and run `sync_agents.py` — sync refuses to overwrite hand-edited generated files, supports `--preview`, saves a backup ID on every changing run, and supports `--rollback ID`.

---

## Shared Rules & Lean Engineering

Rules live in `.agents/rules/` (the only copy) and synchronize into `.claude/rules/` (Claude Code) and the generated block of `AGENTS.md` (Codex, OpenCode, Antigravity):

| Rule | Scope | What it enforces |
|------|-------|------------------|
| `karpathy-guidelines` | Always on | Think before coding, **Decision Ladder** (drop unnecessary scope → reuse project code → stdlib/platform → installed dependency → small readable code → new abstraction only when justified), surgical changes, goal-driven verification, and **`shortcut: <limitation>; <upgrade trigger>`** local debt comments. Full guide: `ap-karpathy-guidelines`. |
| `docs-and-skills-sync` | Always on | Keep docs, rules, skills, changelog and adapters in sync in the same change set; follow `ap-docs-sync-before-push` before every push/PR; never commit secrets. |
| `agent-memory` | Always on | Skim `docs/agent-memory/README.md` at session start, read matching handoffs and `Paths:`-governed notes before editing, enforce `candidate`/`approved`/`deprecated` lifecycle, isolate parallel sessions in Git worktrees. |
| `linux-cli-modern` | Always on | Prefer `rg`, `fd`, `jq`/`yq`; keep outputs short; batch independent reads/commands into one tool call to reduce context resends. |
| `subagent-models` | Always on | Match model tier to task risk (Haiku for search/lookup, Sonnet for tests/docs/mechanical edits/concrete fixups, Opus for design/high-risk work); require deadlines on wait loops. Enforced in Claude Code by `scripts/agent_model_guard.py`. |
| `repository-language` | Always on | Keep code, comments, docs, commits, rules, skills, notes and handoffs in English regardless of conversation language (editable per project). |
| `agent-pack-sync` | Scoped | Edit canonical sources only and verify `sync_agents.py --check`. |
| `skill-acceptance` | Scoped | Check recurring need, overlap, form, context cost and security before adding a skill or command. |
| `llm-wiki` | Scoped | Maintain the optional source-backed wiki under `llm-wiki/` via `ap-karpathy-llm-wiki` without duplicating product docs or secrets. |

---

## Shared Subagents

Defined once in `config/agent-pack.json` with pack-owned prompts in `config/subagents/*.md` and generated for all four clients:

| Subagent | Access | Default Tier (Claude / Codex) | Role |
|----------|--------|-------------------------------|------|
| `ap-explorer` | Read-only | Haiku / `gpt-6.1-terra` | Locate where and how code works without pulling large files into the parent's context; returns conclusions with `file:line`. |
| `ap-reviewer` | Read-only | Opus / `gpt-6.2-sol` | Review a commit, range or diff for bugs, regressions, boundary edge cases, weak tests, rule violations and diff-only lean issues (`low`); respects `shortcut:` comments and `Already decided` lists; reports severity, `file:line`, smallest fix and "what happens if skipped". |
| `ap-security-reviewer` | Read-only | Opus / `gpt-6.2-sol` | Focused security review (short threat model + ranked findings) when changes touch auth, authorization, user input, secrets, migrations or dependencies. |
| `ap-docs-sync` | Read-only | Sonnet / `gpt-6.1-terra` | Find docs, rules, skills, indexes and changelog entries made stale by a diff and return exact edits. |
| `ap-test-runner` | Worktree | Sonnet / `gpt-6.1-terra` | Run tests, diagnose root causes of failures and propose the smallest fix. |
| `ap-task-implementer` | Worktree (1 commit) | Opus / `gpt-6.2-sol` (Sonnet on low/normal tasks & concrete fixups) | Implement ONE named task as ONE commit in a named worktree and branch; reuses existing helpers, marks bounded shortcuts with `shortcut:`, proves tests fail before and pass after, self-reviews its diff before committing, and stops with `STATUS: NEEDS_DECISION` instead of guessing. |

> Read-only limits are enforced natively where supported (Claude Code, OpenCode, Antigravity) and by instruction on Codex; see [SECURITY.md](SECURITY.md). Adjust model IDs in `config/agent-pack.json` and `config/agents.json` to the models available on your accounts.

---

## Shared Commands (Full Reference)

Defined in `config/commands/*.md` and invoked as `/NAME` in Claude Code, OpenCode and Antigravity, or `$NAME` in Codex (explicit-only by default unless listed in `invocation.auto_commands`).

| Command | Use it to |
|---------|-----------|
| `/ap-cross-check` | Run two independent agents in adversarial rounds on a task or plan, then verify every point into `final-result.md` |
| `/ap-parallel` | Execute a plan in parallel Git worktrees (wave mode) or an unattended task queue (`--queue <source>`) with per-commit reviews |
| `/ap-preflight` | Run declared CI checks (`config/ci-checks.json`), verify test freshness (`--status`), check conflicts (`--conflicts`), external review gates (`--review-needed`) and PR checks (`--check-pr --wait`) |
| `/ap-handoff` | Write a structured session handoff to `docs/agent-memory/sessions/` before `/clear` or switching clients/models |
| `/ap-whats-left` | Reconcile open items from handoffs and GitHub/GitLab issues against recent commits and closed issues |
| `/ap-one-by-one` | Walk through a list of open items or review findings one item at a time with explicit confirmation |
| `/ap-usage` | Update the append-only token usage ledger (`reports/usage/`) and break down cost, rework share and `/ap-parallel` first-pass rates |
| `/ap-tasks-from-notes` | Turn meeting notes, transcripts, chats or comments into source-cited tasks, decisions and open questions before creating anything |

### `/ap-cross-check` — Multi-Agent Independent Analysis & Debate
- **Use it to:** Have two independent agents (default for new projects: Antigravity vs. Codex; configurable in `config/agents.json` with ordered fallbacks per side) analyze a task, plan or architecture decision in isolated temporary worktrees across multiple rounds, then verify every point in the coordinating session before writing `reports/cross-check/<run>/final-result.md`.
- **Key features:** Read-only worktree isolation, per-step fallback chains when a client hits a usage limit or error, Claude Code budget cap (`max_budget_usd`, default `$10`), `--pending` / `--status` / `--resume RUN` to continue interrupted runs, and single-round external reviews via `scripts/cross_check.py review`, optionally with the changed files, rules, callers, related test/dependency hints and diff [prepared in the prompt](docs/cross-check.md#review-package) (off by default).
- **Details:** [docs/cross-check.md](docs/cross-check.md).

### `/ap-parallel` — Wave & Unattended Queue Execution in Worktrees
- **Use it to:** Execute a multi-step plan in parallel Git worktrees without file collisions, or process a long backlog unattended with `--queue <source>`.
- **Key features:**
  - **Wave mode:** Groups independent tasks into waves, runs one background worker and worktree per group, checks write sets and shared resources, and reviews each group by risk tier (`low`, `normal`, `high`).
  - **Queue mode (`--queue`):** Runs line branches with deterministic state and verification (`scripts/queue_state.py verify`, `wave-check`, `merge-check`, `[stale]` detection), strict task and review-count validation, JSON dispatch advice (`next-actions`), factual task brief fields (`brief-facts`), recorded Git/check evidence, local publication eligibility, structured end reports, retry caps (`max_task_starts`, `max_fixup_rounds`), per-commit external reviews, automatic Sonnet fixup routing for concrete findings, `PARTIAL` context-full continuations, and end-of-run decision summaries.
  - **Settings:** `config/parallel.json`. Details: [docs/shared-agent-context.md](docs/shared-agent-context.md#parallel-work).

### `/ap-preflight` — Local CI Checks, Test Freshness & PR Guards
- **Use it to:** Run the project's declared CI checks (`config/ci-checks.json`) from the current worktree and verify merge readiness before pushing or merging.
- **Key flags (`scripts/preflight.py`):**
  - *(no flags)* or `--path FILE` — Run matching checks (`PASS` / `FAIL` / `SKIP`) and stamp the worktree's Git tree SHA into `.git/agent-pack-preflight.json` (via a standalone temp index and temp object dir, leaving `.git/index` and `.git/objects` untouched).
  - `--status` (`--require-full`) — Check whether the last preflight result still matches the current worktree (`0` fresh PASS, `1` fresh FAIL, `2` stale, all-skipped, partial under `--require-full`, or not run).
  - `--conflicts` — Trial-merge `HEAD` against `origin/<pr_base>` and every other open PR targeting that base.
  - `--review-needed [PR]` — Check `review_before_merge` (`code`, `all`, `off`, read from the PR's base branch) and print whether an external review is required.
  - `--check-pr [PR] --wait` — Confirm the PR base branch and wait until GitHub registers and finishes all checks.

### `/ap-handoff` — Cross-Client Session Continuity
- **Use it to:** Write a structured, dated handoff (`docs/agent-memory/sessions/YYYY-MM-DD-<topic>.md`) before `/clear`, switching clients (e.g., Claude Code → Codex or Antigravity), or ending a session.
- **Key features:** Collects deterministic Git state via `scripts/sessions.py handoff-facts`, records decisions vs. open questions separately, proposes promoting long-lived open items to tracker issues (`-> #N`), and integrates with `scripts/new_session.py` for optional automatic next-session launch.

### `/ap-whats-left` — Open Items & Issue Reconciliation
- **Use it to:** Audit what recent handoffs left open alongside open GitHub/GitLab issues (`config/tracker.json`), cross-referencing recent commits, handoffs and closed issues to surface what is already done vs. truly still open.

### `/ap-one-by-one` — Interactive Item-by-Item Walkthrough
- **Use it to:** Work through a list of open items, review findings or decisions one item at a time with explicit user confirmation per item, tracked in Fleet Board's `Runs` block via `scripts/run_progress.py`.

### `/ap-usage` — Token Usage Ledger & Rework Efficiency Reports
- **Use it to:** Maintain an append-only daily token/cost ledger in `reports/usage/` (`scripts/usage_ledger.py`) and generate comparative period reports with concrete cost levers.
- **Key features:**
  - `update` — Appends complete local days (Claude Code list-price dollars in `daily.csv`, `segments.csv`, `subagents.csv`, deduplicated across forked transcripts; finished `/ap-parallel` run outcomes in `runs.csv`; Codex, OpenCode and external review and cross-check tokens in `clients.csv`) before Claude Code's 30-day transcript cleanup deletes them.
  - `report NAME:FIRST:AFTER_LAST ...` — Compares $/day, requests/day, context sizes, model shares and Codex/OpenCode tokens across periods.
  - `detail FROM [TO]` — Read-only breakdown of live transcripts into sections `(a)`–`(k)`: cost by command/skill, trigger, context bucket, subagent type/model, Bash call streaks/repeats, **`(j) work vs. rework & reviews`** (implement vs. fixup vs. review/cross-check share) and **`(k) /ap-parallel runs`** (done tasks, first-pass rate without fixup, fixup tasks, human stops, review counts and average findings).

**Per-run review telemetry:** `python3 -B scripts/run_usage.py report` lists recorded attempts; `baseline --days 30` reports measurement coverage, exact-range comparisons and answered variants. The `findings` command attaches adjudicated finding IDs and evidence references. Unknown measurements stay null, and failed attempts remain visible. The private run records overlap the daily ledger, so their totals must not be added together. See [usage configuration](docs/configuration.md#configusagejson).

### `/ap-tasks-from-notes` — Requirements & Tasks from Raw Notes
- **Use it to:** Turn meeting notes, transcripts, chat exports, emails or PR comments into a source-cited draft of tasks, requirements, decisions and open questions — creating issues, queue files or docs only after you confirm what to keep and where to put it.

---

## Quality Gates & Pre-Push Workflow

`review_coverage.py` records adjudicated review evidence and calculates uncovered commits on a fetched PR base. Its risk suggestion uses project-configured risky paths and keywords as a floor for semantic classification. Required reviews cannot be satisfied by no-review decisions, and rewriting a verified task invalidates its prior review evidence.

Before every push or pull request, the pack's gate skill ([ap-docs-sync-before-push](.agents/skills/ap-docs-sync-before-push/SKILL.md)) enforces:

1. **Docs & adapter sync** — Update affected docs/changelog, run `scripts/sync_agents.py` and verify `scripts/sync_agents.py --check`.
2. **Local CI parity** — Run `scripts/local_ci.py` (clean checkout of `HEAD`, Python 3.11 full test suite, `ruff`, `mypy`, Fleet Board `tsc`, `doctor`, `check_memory`, changelog check).
3. **Conflict & base check** — Run `scripts/preflight.py --conflicts` against `origin/<pr_base>` and all other open PRs.
4. **Independent review before push (step 7a)** — When `review_before_merge` in `config/ci-checks.json` requires it (`code` or `all`, read from the base branch), `cross_check.py review` runs an independent external agent on the range *before* pushing so fixups do not re-trigger CI.
   - Subsequent rounds review **only the fixup** (`--since <reviewed head>`), pass an **`Already decided`** list of previously rejected/deferred findings so reviewers only reopen them on code changes or new concrete evidence, and exempt tiny test-covered fixups.
   - Once the PR is open, the review summary (including low and rejected/deferred findings) is posted as a PR comment and `preflight.py --check-pr --wait` verifies GitHub checks.

---

## Memory, Handoffs, Sessions & Usage Telemetry

### Shared Memory (`docs/agent-memory/`)
- Durable project decisions and working agreements live in Git as short Markdown notes with metadata (`Status: candidate | approved | deprecated`, `Source`, `Updated`, optional `Paths:` globs), indexed in [docs/agent-memory/README.md](docs/agent-memory/README.md) and validated by `scripts/check_memory.py` (including credential-pattern rejection).
- When a note sets `Paths:`, Claude Code's `note_context.py` hook alerts the agent before reading or editing matching files, and `sync_agents.py` indexes the note in `AGENTS.md` for Codex, OpenCode and Antigravity.

### Continue in Another Client
1. Run `/ap-handoff` (Codex: `$ap-handoff`) to write `docs/agent-memory/sessions/YYYY-MM-DD-topic.md`.
2. Start the next session in any client or model — the always-on `agent-memory` rule loads the newest matching handoff.
3. Promote durable decisions to `docs/agent-memory/` notes once approved, and long-lived work to tracker issues (`-> #N`).

> Handoffs belong in Git so they move with the project. This public pack repository ignores `docs/agent-memory/sessions/`; private projects should keep handoffs tracked.

### Read-Only Native Session Lookup (`scripts/sessions.py`)
Look up earlier native Claude Code, Codex, OpenCode and Antigravity sessions directly (read-only, best-effort secret masking; `--raw` turns masking off):

```bash
python3 -B scripts/sessions.py [--client all|claude|codex|opencode|antigravity] list   # Antigravity: prompts only
python3 -B scripts/sessions.py show ID [--tools]
python3 -B scripts/sessions.py [--memory] search PATTERN [--limit N]
python3 -B scripts/sessions.py handoffs [--topic REGEX]
python3 -B scripts/sessions.py handoff-facts [--commits N]   # deterministic Git state and today's handoffs for /ap-handoff
python3 -B scripts/sessions.py resume [FILE]                 # Resume text of the newest (or named) handoff, for after /clear
python3 -B scripts/sessions.py issues [--closed-since YYYY-MM-DD]
python3 -B scripts/session_guard.py claim N      # take issue N for this branch; unclaim N, status
python3 -B scripts/sessions.py stats [--since YYYY-MM-DD] [--until YYYY-MM-DD]   # quick Claude Code token summary
```

---

## Context & Cost Tuning

The default planning reference is **400,000 tokens**. In the Claude Code clear workflow, **40% (160k)** prepares a handoff and work continues. At **45% (180k)** finish the active step and let background work settle, then run `/clear` when prompted. The hook loads the armed handoff’s Resume once, so you only send `Continue`. Adjust `context.window_tokens` and `context.handoff_at_percent` in `config/agent-pack.json` or override them with `AGENT_PACK_CONTEXT_WINDOW` and `AGENT_PACK_HANDOFF_AT`. This reference controls the pack's alerts; the model provider determines the actual capacity. Set a smaller reference when the model has a smaller window.

The watch estimates active context from the latest Claude Code reply's fresh input, cache reads, cache writes and output. Use `/ap-usage` or `scripts/usage_ledger.py detail` to compare context bands and cache costs on real tasks. Use `run_usage.py baseline` and adjudicated findings for matched review comparisons. Start with the defaults and measure complete tasks, including handoff, cache rebuilds and rework, before moving the thresholds. See [settings and upgrade instructions](docs/configuration.md#context-handoff-tuning).

## Fleet Panel & Client Hooks

### Fleet Board (`plugins/fleet-board/`)
A Claude Code side panel (installed per user from `plugins/`, not copied into target projects) showing every active local session, permission request, cross-check run, Git collision warning, and `/ap-parallel` / `/ap-one-by-one` progress (`Runs` block), with optional panel-mode approvals. English by default (`FLEET_LANG=bg` for Bulgarian). Details: [docs/fleet-board.md](docs/fleet-board.md).

### Hooks Across Clients

| Hook / Plugin | Clients | What it does |
|---------------|---------|--------------|
| `sync_agents.py` (after Edit, Write, Bash) | Claude Code | Synchronizes generated adapters and reports failures without blocking. |
| `note_context.py` (before Read / edits) | Claude Code | Surfaces the memory note whose `Paths:` match the file, once per session. |
| `session_guard.py` (before edits and Bash; session start in Claude Code only) | Claude Code, OpenCode (`.opencode/plugins/agent-pack-session-guard/index.ts`) | Keeps parallel sessions apart: a second live session gets a worktree of its own instead of editing in the first one's folder, a file changed in another worktree is named before the edit (in OpenCode right after it), and an issue belongs to one branch: every client takes it with `session_guard.py claim N`, Claude Code and OpenCode also from a branch name such as `fix/123-title` (`sessions` in `config/agent-pack.json`, `AGENT_PACK_SESSION_GUARD=0` disables). |
| `context_watch.py`, `clear_handoff.py` (main session) | Claude Code | Prepares the handoff at 40% and asks for `/clear` after work settles at 45%. A prepared handoff loads once in the new conversation. The alternative launcher is available through `context.transition: new_session`. |
| `context_watch.py` (subagent watch) | Claude Code, Codex (`.codex/hooks.json`), Antigravity (`.agents/hooks.json`), OpenCode (`.opencode/plugins/agent-pack-context/index.ts`, 2.4.4+) | At `context.subagent_handoff_at_tokens` of `config/agent-pack.json` (default `200000`), tells a subagent whose commit is not yet made to save a partial patch and exit with `STATUS: PARTIAL`, so the parent continues with a fresh worker instead of letting context bloat. |
| `agent_model_guard.py` (before Agent calls) | Claude Code | Blocks general-purpose subagents without an explicit `model` and typed subagents asked for a stronger model than configured (`AGENT_PACK_MODEL_GUARD=0` disables). |
| `notify.py` (turn end, questions, prompts) | Claude Code (Linux) | Rings terminal bell and plays a sound; adds 🔔 to Ghostty-compatible tab titles (`AGENT_PACK_NOTIFY=0` / `AGENT_PACK_NOTIFY_SOUND=0`). |
| `bootstrap_claude_memory.py` (session start) | Claude Code | Adds a private pointer from Claude's auto-memory to `docs/agent-memory/`. |

Details: [docs/shared-agent-context.md](docs/shared-agent-context.md#synchronization-and-conflicts).

---

Automatic sync defers writes when another live session holds the destination checkout. Bootstrap and doctor verify the Claude session guard covers every editing tool and Bash.

## Where to Edit

| Source | Consumers |
|--------|-----------|
| `.agents/rules/**/*.md` | Claude Code via `.claude/rules/` links; generated `AGENTS.md` block for Codex, OpenCode and Antigravity |
| `.agents/skills/` | Codex, OpenCode and Antigravity directly; Claude Code via `.claude/skills` link |
| `config/commands/*.md` | Explicit-only skills for Claude and Antigravity (`/NAME`) and Codex (`$NAME`), unless `invocation.auto_commands` enables auto-invocation; `opencode.json` commands for OpenCode. `config/commands/NAME/` holds on-demand reference docs (e.g., `/ap-parallel --queue`, `/ap-cross-check --manual`). |
| `config/agent-pack.json` | MCP servers (Antigravity: only entries with `"antigravity": true`), shared subagents for all four clients, and project Codex/OpenCode settings under `clients` |
| `config/subagents/*.md` | Prompts of shipped subagents (`prompt_file`); pack-owned and updated on upgrade |
| `docs/agent-memory/` | Shared decisions and working agreements: [index](docs/agent-memory/README.md) and [contract](docs/agent-memory/CONTRACT.md) |
| `docs/agent-memory/sessions/` | Session handoffs written by `/ap-handoff` |
| `config/tracker.json` | Issue tracker for `/ap-whats-left`, `/ap-handoff` and `/ap-one-by-one`: `kind` (`auto`, `github`, `gitlab`, `none`) and `create` (`ask`, `never`) |
| `config/check-levels.json` | Check levels 0-5 of a change: none, one or two reviews, a light or a full cross-check; `scripts/check_levels.py` prints them |
| `llm-wiki/` | Optional source-backed knowledge base, created on first ingest |

```bash
python3 -B scripts/sync_agents.py --preview          # planned changes, writes nothing
python3 scripts/sync_agents.py                       # apply; prints a backup ID
python3 -B scripts/sync_agents.py --rollback ID      # restore one run
python3 -B scripts/sync_agents.py --prune-backups    # list old backups; add --yes to delete
```

## Languages

The pack sets no conversation language — agents reply in the language you write in. The only language settings are:

| What | Setting | Default |
|------|---------|---------|
| Everything committed to Git (code, comments, docs, commits, rules, skills, notes, handoffs) | Always-on rule `.agents/rules/repository-language.md` | English |
| Plans, questions and end pages of `/ap-parallel`, `/ap-one-by-one` and `/ap-cross-check --manual` | Command text ("in the user's language") | Conversation language |
| `final-result.md` of `/ap-cross-check` | `language` in `config/cross-check.json` (e.g., `"German"`) | `null` (English) |
| Fleet panel UI | `FLEET_LANG` env var or plugin option `lang` (`en`, `bg`) | English |

To keep a repository in another language, edit `.agents/rules/repository-language.md` and run `python3 scripts/sync_agents.py`.

## Verify

Before pushing, run `python3 -B scripts/local_ci.py`: it runs the CI checks from a clean checkout of `HEAD` on Python 3.11 (`--all` adds the newest Python, as GitHub Actions does; `--ref <commit>` checks another commit). Individual steps are listed in [CONTRIBUTING.md](CONTRIBUTING.md#development-checks).

Full documentation:
- [docs/install-and-upgrade.md](docs/install-and-upgrade.md) — bootstrap, preview statuses, upgrades and recovery
- [docs/configuration.md](docs/configuration.md) — every `config/` file, model tier and environment variable
- [docs/shared-agent-context.md](docs/shared-agent-context.md) — adapter internals, hooks, memory and parallel work
- [docs/cross-check.md](docs/cross-check.md) — cross-check rounds, external reviews, OpenCode/Antigravity isolation
- [docs/fleet-board.md](docs/fleet-board.md) — Fleet Board installation, panel approvals and UI
- [docs/compatibility.md](docs/compatibility.md) — OS and client version matrix
- [docs/agent-pack-changelog.md](docs/agent-pack-changelog.md) — release notes and upgrade instructions

## Limits

Native chats and session histories, credentials, account settings and each client's private memory database are not synchronized; shared knowledge lives in Git as handoffs, memory notes and the optional wiki. `reports/` and `research_notes/` are gitignored except `final-result.md` under `reports/cross-check/` (and `reports/usage/` when committed in a project). Never store secrets in shared files.

Explicit non-goals: Windows support, a distributed scheduler or remote workers (`/ap-parallel` and `/ap-cross-check` run local CLIs), a web dashboard (Fleet Board and `run_progress.py show` cover monitoring), a shared credential pool, and enterprise administration (central policy, user management or audit).

## Contributing, Security & License

- **Contributing:** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Security policy & private reporting:** [SECURITY.md](SECURITY.md)
- **License:** MIT ([LICENSE](LICENSE)). Vendored third-party skills keep their own MIT licenses: [ap-karpathy-guidelines](.agents/skills/ap-karpathy-guidelines/LICENSE) and [ap-karpathy-llm-wiki](.agents/skills/ap-karpathy-llm-wiki/LICENSE).
