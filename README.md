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
- **Multi-Agent Orchestration & Independent Cross-Check** — Run two different agents in adversarial rounds (`/ap-cross-check`), split plans into parallel Git worktrees (`/ap-parallel` and `--queue`), and require a review before pushing or merging.
- **Lean Engineering & Deterministic Gates** — Enforce Karpathy behavioral rules, Decision Ladder, `shortcut:` debt markers, diff-only lean reviews, `Already decided` repeat-review tracking, Git-tree test freshness (`preflight.py --status`), recorded review coverage and local CI mirroring (`local_ci.py`). Deterministic Python helpers calculate task readiness and publication eligibility; the coordinating agent makes semantic decisions.
- **Shared Memory & Cost Observability** — Carry decisions and handoffs in Git across clients and models (`/ap-handoff`, `/ap-whats-left`, `/ap-one-by-one`), monitor live sessions in Fleet Board (`plugins/fleet-board/`), and track estimated list-price spend, token counts, rework share and `/ap-parallel` first-pass rates (`/ap-usage`). Compare token usage, tool reads and adjudicated findings across matching review ranges before changing model or context policies.

### What you can do with Agent Pack

| Situation | Workflow | Result |
|---|---|---|
| Different coding agents work on the same repository | One shared configuration and memory | Consistent project instructions, agent roles and engineering decisions across clients. |
| Several tasks wait and the form of work is unclear | Always-on rule `parallel-work` | The session proposes one session, subagents, a second session or `/ap-parallel`, with the reason and the cost. |
| A development plan has multiple independent tasks | `/ap-parallel` | Separate worktrees, parallel implementation, task-level reviews and a consolidated status report. |
| A long backlog needs autonomous progress | `/ap-parallel --queue <source>` | Dependency-aware execution, bounded retries, decisions and held branches for risky changes. |
| An architecture proposal or difficult diagnosis needs a second opinion | `/ap-cross-check` | Evidence-backed agreement and disagreement from two independently configured agent sides. |
| A change is ready for publication | `scripts/preflight.py`, review and GitHub CI | Fresh test evidence, conflict checks, review coverage and a verified PR base. |
| A long chat is approaching an expensive context size | Context watcher and `/ap-handoff` | Continue from a compact, saved summary after resetting the conversation. |
| Several sessions are editing simultaneously | Git worktrees and session guard | Checkout ownership, overlapping-file warnings and issue claims. |
| Several tasks are waiting for approval | Fleet Board | See the sessions, their status, active runs and pending decisions in one Claude Code panel. |
| AI costs or repeated review rounds are increasing | `/ap-usage`, run telemetry and review policies | Compare model and workflow usage, cache behavior, finding coverage and rework. |
| Requirements are scattered across notes and meetings | `/ap-tasks-from-notes` | Source-cited draft tasks, decisions and unresolved questions for confirmation. |

### How responsibility is divided

The main coding session coordinates work, interprets requirements, chooses risk levels and evaluates review findings. Native subagents perform focused tasks such as exploration, implementation, review and testing. External clients provide additional analysis through the cross-check runner. Python scripts and Git handle repeatable operations such as configuration generation, validation, dependency readiness, evidence accounting, conflict checks, review coverage and context thresholds. The use of local scripts keeps these operations reproducible and avoids spending model requests on reconstructing the same facts.

The pack runs locally within a repository and uses the installed coding clients. Model selection, account access, permissions and provider quotas are controlled by those clients and the project configuration. A single client is enough for the basic configuration, memory and local checks. Multiple installed and authenticated clients make the external review and cross-check workflows available.

## Table of Contents

- [Requirements](#requirements)
- [5-Minute Quick Start](#5-minute-quick-start)
- [How It Works](#how-it-works)
- [Client capabilities](#client-capabilities)
- [Shared Rules & Lean Engineering](#shared-rules--lean-engineering)
- [Shared Subagents](#shared-subagents)
- [Shared Commands (Full Reference)](#shared-commands-full-reference)
- [Quality Gates & Pre-Push Workflow](#quality-gates--pre-push-workflow)
- [Parallel session isolation](#parallel-session-isolation)
- [Memory, Handoffs, Sessions & Usage Telemetry](#memory-handoffs-sessions--usage-telemetry)
- [Context & Cost Tuning](#context--cost-tuning)
- [Configuration at a glance](#configuration-at-a-glance)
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
uvx --from git+https://github.com/19h82m/agent-pack@v2.20.0 agent-pack init /absolute/path/to/new-project
uvx --from git+https://github.com/19h82m/agent-pack@v2.20.0 agent-pack upgrade /absolute/path/to/project --preview
uvx --from git+https://github.com/19h82m/agent-pack@v2.20.0 agent-pack doctor --root /absolute/path/to/project
```

### CLI Subcommands (`agent-pack <command>`)

Run `agent-pack <command> --help` for options; an unknown or misspelt option exits with code `2` before writing anything:

| Command | What it does |
|---------|--------------|
| `init DIR` / `upgrade DIR [--preview]` | Install the pack into a project, or upgrade an existing installation (always preview first). |
| `accept-review PATH... [--target DIR]` | Mark a project-owned file as accepted after merging upstream changes by hand. |
| `doctor [--root DIR] [--json]` | Read-only health report (leaves project files unchanged; sync check uses a temp lock): sync drift, memory notes, lock status, client readiness, load-time shell lines in skills, and always-on context size ([`--json` fields](docs/shared-agent-context.md)). |
| `projects [--dir DIR] [--json]` | Print one status line per `agent-pack` project in a directory (default: current directory, or its parent when inside a project). |
| `check-memory` | Validate `docs/agent-memory/` metadata, statuses, index links, secret redaction and stale `Paths:`. |
| `sync`, `preflight`, `worktrees` | Direct wrappers for `scripts/sync_agents.py`, `scripts/preflight.py` and `scripts/worktrees.py`. |
| `tidy` | Fetch, then show merged worktrees and local branches ready to delete and whether `main` can fast-forward; asks per group in a terminal, never deletes without confirmation, and only lists remote branches. |
| `cooldown` | Make npm, pnpm and uv skip package versions published in the last N days (`--days`, default 7), a guard against hijacked releases. Shows the diff for `~/.npmrc` (`min-release-age`), pnpm's global `config.yaml` (`minimumReleaseAge`, in minutes) and `~/.config/uv/uv.toml` (`exclude-newer`); writes only with `--apply`, keeps values you already set and every other line, and leaves a file it cannot edit safely (invalid TOML, flow or indented YAML, mixed LF/CRLF endings, a non-regular file) untouched, printing the line to add by hand. |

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

### Installation, upgrades and customization

The installation lock tracks the source of the installed pack. Each upgrade compares the installed baseline with the new pack and the local project. Pack-owned files that have no local conflict can update automatically. Project-owned configuration and explicit native settings retain project customization and may require review. The sync preview shows planned adapter changes before applying them, while the upgrade preview also identifies files requiring acceptance or manual merge.

MCP entries are configured once in `config/agent-pack.json`; sync generates the client-specific representation. Antigravity receives explicitly opted-in MCP servers. The pack does not provision credentials or manage a shared account. Configure and authenticate each client separately, then use doctor to check its readiness.

---

## Client capabilities

| Capability | Claude Code | Codex | OpenCode | Antigravity |
|---|---|---|---|---|
| Shared instructions, skills and memory | Yes | Yes | Yes | Yes |
| Native shared subagent definitions | Yes | Yes | Yes | Yes |
| External cross-check / review participant | Yes | Yes | Yes | Yes |
| Main-context checkpoints and prepared handoff loading | Clear hooks | CLI prompt hook | V2 plugin (2.4.4+) | CLI invocation hook |
| Subagent context warning | Hook | Approved project hook | V2 plugin (2.4.4+) | Invocation hook |
| Automatic checkout ownership and duplicate-edit warnings | Hooks | Approved project hook | V2 plugin | — |
| Issue claim command | Yes | Yes | Yes | Yes |
| Native session history search | Messages | Messages | Messages | User prompts |
| Local usage ledger | Native and attributed runner data | Native and runner data | Native and runner data | External runner data when reported |

Read-only subagent enforcement varies by client. The shared configuration translates only supported native options. See [compatibility](docs/compatibility.md), [adapter behavior](docs/shared-agent-context.md#sources-and-adapters), and [security](SECURITY.md) for boundaries. The full unattended parallel worker workflow uses Claude Code as the coordinator; other clients can use the shared command instructions and deterministic queue helpers within their supported capabilities.

## Shared Rules & Lean Engineering

Rules live in `.agents/rules/` (the only copy) and synchronize into `.claude/rules/` (Claude Code) and the generated block of `AGENTS.md` (Codex, OpenCode, Antigravity):

| Rule | Scope | What it enforces |
|------|-------|------------------|
| `karpathy-guidelines` | Always on | Think before coding, **Decision Ladder** (drop unnecessary scope → reuse project code → stdlib/platform → installed dependency → small readable code → new abstraction only when justified), surgical changes, goal-driven verification, and **`shortcut: <limitation>; <upgrade trigger>`** local debt comments. Full guide: `ap-karpathy-guidelines`. |
| `docs-and-skills-sync` | Always on | Keep docs, rules, skills, changelog and adapters in sync in the same change set; follow `ap-docs-sync-before-push` before every push/PR; never commit secrets. |
| `agent-memory` | Always on | Skim `docs/agent-memory/README.md` at session start, read matching handoffs and `Paths:`-governed notes before editing, enforce `candidate`/`approved`/`deprecated` lifecycle, isolate parallel sessions in Git worktrees. |
| `linux-cli-modern` | Always on | Prefer `rg`, `fd`, `jq`/`yq`; keep outputs short; batch independent reads/commands into one tool call to reduce context resends. |
| `subagent-models` | Always on | Match model tier to task risk (Haiku for search/lookup, Sonnet for tests/docs/mechanical edits/concrete fixups, Opus for design/high-risk work); require deadlines on wait loops. Enforced in Claude Code by `scripts/agent_model_guard.py`. |
| `parallel-work` | Always on | With two or more tasks, pick one session, subagents, a second session or `/ap-parallel` and say so unasked; what needs the user's yes does not start without it. |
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
| `ap-reviewer` | Read-only | Sonnet (high) / `gpt-6.3-astra` | Review a commit, range or diff for bugs, regressions, boundary edge cases, weak tests, rule violations and diff-only lean issues (`low`); respects `shortcut:` comments and `Already decided` lists; reports severity, `file:line`, smallest fix and "what happens if skipped". |
| `ap-security-reviewer` | Read-only | Sonnet (high) / `gpt-6.3-astra` (high) | Focused security review (short threat model + ranked findings) when changes touch auth, authorization, user input, secrets, migrations or dependencies. |
| `ap-verifier` | Read-only | Sonnet / `gpt-6.2-sol` | Check the findings of finished reviews against the code, without their authors (check level 4): `WRONG`, `OLD`, `REAL` or `UNSURE` with the line that decides it. Advice: no finding is dropped for its verdict alone. |
| `ap-docs-sync` | Read-only | Sonnet / `gpt-6.1-terra` | Find docs, rules, skills, indexes and changelog entries made stale by a diff and return exact edits. |
| `ap-test-runner` | Worktree | Sonnet / `gpt-6.1-terra` | Run tests, diagnose root causes of failures and propose the smallest fix. |
| `ap-task-implementer` | Worktree (1 commit) | Opus / `gpt-6.2-sol` (Sonnet on low/normal tasks & concrete fixups) | Implement ONE named task as ONE commit in a named worktree and branch; reuses existing helpers, marks bounded shortcuts with `shortcut:`, proves tests fail before and pass after, self-reviews its diff before committing, and stops with `STATUS: NEEDS_DECISION` instead of guessing. |

> Read-only limits are enforced natively where supported (Claude Code, OpenCode, Antigravity) and by instruction on Codex; see [SECURITY.md](SECURITY.md). Adjust model IDs in `config/agent-pack.json` and `config/agents.json` to the models available on your accounts.

---

### Shared skills

All clients can use the pack's shared guidance in addition to the commands listed below.

| Skill | Purpose |
|---|---|
| `ap-karpathy-guidelines` | Practical engineering examples covering problem definition, reuse, minimal changes and testable acceptance criteria. |
| `ap-linux-cli-modern` | Common command-line tools and output-size guidance for efficient searches and deterministic shell operations. |
| `ap-docs-sync-before-push` | Step-by-step documentation, synchronization, testing, conflict and review requirements before publication. |
| `ap-karpathy-llm-wiki` | Source-backed knowledge curation, retrieval and evidence validation. |
| `ap-ui-mockup` | Text mockups for UI proposals: draw the closest existing element's real frame, mark states and buttons, list numbered open decisions, and compare screenshots after building. |

Skills organize reusable instructions. Permanent project rules live under `.agents/rules/`. The shared command sources live under `config/commands/` and are generated as the appropriate native invocation format. A project that has its own skill for the same task lists the pack's in `skills.exclude` of `config/agent-pack.json`: it is then not copied or generated, and an unchanged earlier copy is removed ([configuration](docs/configuration.md#configagent-packjson)).

### Create a project-specific subagent

Add a new entry under `agents` in `config/agent-pack.json` with a description, a prompt or `prompt_file`, optional `readonly`, and the appropriate client model settings. Keep project-specific prompt files outside the pack-owned `config/subagents/` directory. Run sync to generate each client's adapter. For example, a project can define a database-schema reviewer, a UI accessibility reviewer or an API contract specialist. See [subagent configuration](docs/configuration.md#configagent-packjson).

## Shared Commands (Full Reference)

Defined in `config/commands/*.md` and invoked as `/NAME` in Claude Code, OpenCode and Antigravity, or `$NAME` in Codex (explicit-only by default unless listed in `invocation.auto_commands`).

| Command | Use it to |
|---------|-----------|
| `/ap-cross-check` | Run two independent agents in adversarial rounds on a task or plan, then verify every point into `final-result.md` |
| `/ap-parallel` | Execute a plan in parallel Git worktrees (wave mode) or an unattended task queue (`--queue <source>`) with per-commit reviews |
| `/ap-manager` | Make this Claude Code session the manager of the project: it starts, follows, moves and closes the other sessions within the limits of `manager` in `config/agent-pack.json`, brings their branches together and reports in one place ([details](docs/shared-agent-context.md#the-manager-session)) |
| `/ap-handoff` | Write a structured session handoff to `docs/agent-memory/sessions/` before `/clear` or switching clients/models |
| `/ap-whats-left` | Reconcile open items from handoffs and GitHub/GitLab issues against recent commits and closed issues |
| `/ap-day` | Start or end the day with one status line per configured step (`scripts/day.py start|end`, `day` in `config/tracker.json`): sync, whats-left, duplicate and stale scans, worktrees, outbox, archive, handoff check; steps that remove things ask first. `/ap-whats-left` stays the read-only report |
| `/ap-one-by-one` | Walk through a list of open items or review findings one item at a time with explicit confirmation |
| `/ap-usage` | Update the append-only token usage ledger (`reports/usage/`) and break down cost, rework share and `/ap-parallel` first-pass rates |
| `/ap-brainstorm` | Before building something new or unclear: one question at a time, 2-3 approaches with a recommendation, a short design doc, one approval, then hand-off to `/ap-tasks-from-notes`; writes no code |
| `/ap-tasks-from-notes` | Turn meeting notes, transcripts, chats or comments into source-cited tasks, decisions and open questions before creating anything |

### `/ap-cross-check` — Multi-Agent Independent Analysis & Debate
- **Use it to:** Have two independent agents (default for new projects: Antigravity vs. Codex; configurable in `config/agents.json` with ordered fallbacks per side) analyze a task, plan or architecture decision in isolated temporary worktrees across multiple rounds, then verify every point in the coordinating session before writing `reports/cross-check/<run>/final-result.md`.
- **Key features:** Read-only worktree isolation, per-step fallback chains when a client hits a usage limit or error, Claude Code budget cap (`max_budget_usd`, default `$10`), `--pending` / `--status` / `--resume RUN` to continue interrupted runs, a [form check](docs/cross-check.md) of `final-result.md` before the plan is approved (`scripts/cross_check.py final-check`), and single-round external reviews via `scripts/cross_check.py review`, optionally with the changed files, rules, callers, related test/dependency hints and diff [prepared in the prompt](docs/cross-check.md#review-package) (off by default).
- **How a run works:** Both sides receive the same task and inspect a fixed Git reference. In subsequent rounds they can read each other's prior answer, reconsider findings and cite evidence. With `reuse_sessions: true`, the runner continues each client's own session when possible, saving repeated source reads. If a conversation is lost or a fallback takes over, the runner starts a fresh session with the necessary prompt. The coordinator verifies the findings and writes the final result.
- **Cost and resilience:** The runner records attempts, limits and failure reasons, uses configured fallbacks, and distinguishes requested models from reported models where available. OpenCode can use the configured `auto-free` selection. Model availability and quotas can change.
- **Examples:**

  ```text
  /ap-cross-check Assess whether the proposed database migration preserves existing records.
  /ap-cross-check --pending
  /ap-cross-check --resume RUN_ID
  ```

  Check the configured clients without requesting a review with `python3 -B scripts/cross_check.py check`. A one-shot review is useful for a commit or PR when a full debate is unnecessary.
- **Details:** [docs/cross-check.md](docs/cross-check.md).

### `/ap-parallel` — Wave & Unattended Queue Execution in Worktrees
- **Use it to:** Execute a multi-step plan in parallel Git worktrees without file collisions, or process a long backlog unattended with `--queue <source>`.
- **Key features:**
  - **Wave mode:** Groups independent tasks into waves, runs one background worker and worktree per group, checks write sets and shared resources, and reviews each group by risk tier (`low`, `normal`, `high`).
  - **Queue mode (`--queue`):** Runs line branches with deterministic state and verification (`scripts/queue_state.py verify`, `wave-check`, `merge-check`, `[stale]` detection), strict task and review-count validation, JSON dispatch advice (`next-actions`), factual task brief fields (`brief-facts`), the risky match of a draft task list (`classify`), recorded Git/check evidence with the task's remaining commands (`verify --record`), local publication eligibility, structured end reports, retry caps (`max_task_starts`, `max_fixup_rounds`), per-commit external reviews, automatic Sonnet fixup routing for concrete findings, `PARTIAL` context-full continuations, and end-of-run decision summaries.
  - **Settings:** `config/parallel.json`. Details: [docs/shared-agent-context.md](docs/shared-agent-context.md#parallel-work).

**Wave mode example**

Ask the coordinator to implement an approved plan. Independent changes can run together, while a task that needs the result of another waits for a later wave. Each group has a defined write set, branch, acceptance criteria and review tier. The coordinator integrates completed changes and checks for cross-group conflicts.

**Queue mode example**

```text
/ap-parallel --queue docs/implementation-plan.md
```

1. The coordinator converts the plan into tasks, dependencies, write sets, risk levels and questions, and asks for approval of the queue.
2. The scheduler uses deterministic state and readiness checks to select eligible tasks and fill available line slots (six by default). Tasks that depend on unfinished work wait.
3. An implementer receives a focused brief with Git facts, scoped rules and acceptance checks. Each task produces a single commit when successful. Missing decisions are surfaced as `NEEDS_DECISION`; context pressure may produce `PARTIAL` and a continuation.
4. The coordinator reads the independent review and routes concrete blocking findings to a fixup, low findings to a batched end-of-line fixup, and ambiguous decisions to the user. Defaults limit task starts to three and fixup rounds to two.
5. The queue retains progress, completed evidence, unanswered questions and held risky lines. Publication defaults to `hold`. Settings allow backup pushes or PR creation for eligible lines.

Use `config/parallel.json` to configure the number of workers, risk matching, test commands, read-only prechecks, resource isolation, worktree setup and teardown, and model tiers. Shared databases and ports can be serialized with `test_lock` or isolated per line through setup and environment settings. The end report identifies the branches, review state and decisions still required. See the [queue reference](config/commands/ap-parallel/queue.md).

### `scripts/preflight.py` — Local CI Checks, Test Freshness & PR Guards
A script, not a command: the `ap-docs-sync-before-push` skill calls it before a push and a merge.
- **Use it to:** Run the project's declared CI checks (`config/ci-checks.json`) from the current worktree and verify merge readiness before pushing or merging.
- **Key flags (`scripts/preflight.py`):**
  - *(no flags)* or `--path FILE` — Run matching checks (`PASS` / `FAIL` / `SKIP`) and stamp the worktree's Git tree SHA into `.git/agent-pack-preflight.json` (via a standalone temp index and temp object dir, leaving `.git/index` and `.git/objects` untouched).
  - `--status` (`--require-full`) — Check whether the last preflight result still matches the current worktree (`0` fresh PASS, `1` fresh FAIL, `2` stale, all-skipped, partial under `--require-full`, or not run).
  - `--conflicts` — Trial-merge `HEAD` against `origin/<pr_base>` and every other open PR targeting that base.
  - `--review-needed [PR]` — Check `review_before_merge` (`code`, `all`, `off`, read from the PR's base branch) and print whether an external review is required.
  - `--check-pr [PR] --wait` — Confirm the PR base branch and wait until GitHub registers and finishes all checks.

### `/ap-handoff` — Cross-Client Session Continuity
- **Use it to:** Write a structured, dated handoff (`docs/agent-memory/sessions/YYYY-MM-DD-<topic>.md`) before `/clear`, switching clients (e.g., Claude Code → Codex or Antigravity), or ending a session.
- **What it saves:** Full branch and commit, working-tree state, goal, active work, pending branches and PRs, actions for the user, completed changes, checks actually run, decisions, open and unverified items, and a compact Resume. During work on a shared database or other environment, the handoff identifies data changes and remaining verification separately.
- **Key features:** Collects deterministic Git state and the Branches and PRs, Working tree and Checks sections (PR and CI state through `gh`) via `scripts/sessions.py handoff-facts` (`--write FILE` creates the handoff file from the command's template with them in place), records decisions vs. open questions separately, proposes promoting long-lived open items to tracker issues (`-> #N`), and integrates with `scripts/new_session.py` for optional automatic next-session launch.

### `/ap-whats-left` — Open Items & Issue Reconciliation
- **Use it to:** Audit what recent handoffs left open alongside open GitHub/GitLab issues (`config/tracker.json`), cross-referencing recent commits, handoffs and closed issues to surface what is already done vs. truly still open.
- **How it works:** With a topic it starts with `search_index.py find --open "TOPIC"`. Handoffs come from every live worktree and from pushed branches that are not merged, one per file name (the newest wins). Items with an issue number follow the tracker's state. Other items can be matched against later evidence and marked likely closed for confirmation. Open issues that no handoff mentions appear as the remaining backlog. Before that it prints three short blocks from the search index (`scripts/search_index.py whats-left`, `--full` for every line): issues waiting on you (`waiting:user`), stale work (in progress without a live claim and without an update for `stale_days` days, Unverified items two handoffs carry) and what changed since its previous run (new, closed, status changed, new comments; the snapshot is shared by every worktree of the checkout). The command keeps unresolved work visible across separate sessions.

### `/ap-one-by-one` — Interactive Item-by-Item Walkthrough
- **Use it to:** Work through a list of open items, review findings or decisions one item at a time with explicit user confirmation per item, tracked in Fleet Board's `Runs` block via `scripts/run_progress.py`.
- **Lists and issues:** besides an earlier answer, handoffs, `issues [LABEL]` or a file, it takes `tasks ARGS` (for example `tasks --waiting user`, passed to `scripts/search_index.py tasks`). For an item that is an issue it writes the user's answer onto the issue with `python3 -B scripts/sessions.py decide N --action comment|label|close --text ... [--yes] [--dry-run]` (GitHub or GitLab): queue adds a label, skip leaves a comment with the reason, close needs the user's yes (`--yes`).

### `/ap-usage` — Token Usage Ledger & Rework Efficiency Reports
- **Use it to:** Maintain an append-only daily token/cost ledger in `reports/usage/` (`scripts/usage_ledger.py`) and generate comparative period reports with concrete cost levers.
- **Key features:**
  - `update` — Appends complete local days (Claude Code list-price dollars in `daily.csv`, `segments.csv`, `subagents.csv`, deduplicated across forked transcripts; finished `/ap-parallel` run outcomes in `runs.csv`; Codex, OpenCode and external review and cross-check tokens in `clients.csv`) before Claude Code's 30-day transcript cleanup deletes them.
  - `report NAME:FIRST:AFTER_LAST ...` — Compares $/day, requests/day, context sizes, model shares and Codex/OpenCode tokens across periods.
  - `detail FROM [TO]` — Read-only breakdown of live transcripts into sections `(a)`–`(k)`: cost by command/skill, trigger, context bucket, subagent type/model, Bash call streaks/repeats, **`(j) work vs. rework & reviews`** (implement vs. fixup vs. review/cross-check share) and **`(k) /ap-parallel runs`** (done tasks, first-pass rate without fixup, fixup tasks, human stops, review counts and average findings).

**Per-run review telemetry:** `python3 -B scripts/run_usage.py report` lists recorded attempts; `baseline --days 30` reports measurement coverage, exact-range comparisons and answered variants. The `findings` command attaches a review's adjudicated findings with their verdicts, and `reviews` counts them per reviewer, model and effort. Unknown measurements stay null, and failed attempts remain visible. The private run records overlap the daily ledger, so their totals must not be added together. See [usage configuration](docs/configuration.md#configusagejson).

### `/ap-tasks-from-notes` — Requirements & Tasks from Raw Notes
- **Use it to:** Turn meeting notes, transcripts, chat exports, emails or PR comments into a source-cited draft of tasks, requirements, decisions and open questions — creating issues, queue files or docs only after you confirm what to keep and where to put it.
- **Output:** A reviewable draft that preserves source references, separates actionable tasks and requirements from decisions and open questions, and makes the proposed destination explicit. Before it creates issues it shows close existing issues next to each draft (`search_index.py dupes`: new issue, comment on the existing one, or skip) and proposes `waiting:<who>` / `env:<name>` labels where the notes say so. The confirmed task list can serve as the input for a parallel queue.

---

## Quality Gates & Pre-Push Workflow

### Select the appropriate review level

| Level | Default check | Intended scope |
|---|---|---|
| 0 | No external review | Documentation and text changes, subject to the base branch policy. |
| 1 | One review by the `ap-reviewer` subagent, on Sonnet | Small changes, layout, release ranges. |
| 2 | One review by Claude Code's `/code-review` (Sonnet, effort xhigh); the `ap-reviewer` subagent when it cannot run | Ordinary application logic. |
| 3 | That review and a second one by another vendor (Codex) | Security-sensitive logic, permissions, financial formulas and optimizers. |
| 4 | Two reviews: `/code-review` (Opus, effort xhigh) and one by another vendor (Codex) | Difficult-to-test errors, multi-part contracts and conflicting reviews. |
| 5 | Cross-check with two follow-up rounds by default | Hard-to-reverse changes and disputed designs, with user decisions. |

Projects can adjust the check definitions in `config/check-levels.json`. The base branch's review policy determines when review is required. The coordinator verifies evidence and findings, including fallback independence. If no external reviewer is available, the documented fallback is recorded with its limitations.

### Review scope and evidence

`review_coverage.py` records adjudicated review evidence and calculates uncovered commits on a fetched PR base. Its risk suggestion uses project-configured risky paths and keywords as a floor for semantic classification. Required reviews cannot be satisfied by no-review decisions, and rewriting a verified task invalidates its prior review evidence.

For one-shot reviews, an optional review package supplies the changed files, diff, applicable rules, related callers, dependencies and candidate tests in a bounded prompt. It is off by default. Fixup reviews can reuse a previous independent reviewer's session when configured, receiving just the changed range and the findings being addressed. Measurements of input, repeated reads, finding IDs and completed review outcomes help evaluate whether those shortcuts save tokens without sacrificing review coverage.

### From code to a mergeable pull request

Before every push or pull request, the pack's gate skill ([ap-docs-sync-before-push](.agents/skills/ap-docs-sync-before-push/SKILL.md)) enforces:

1. **Docs & adapter sync** — Update affected docs/changelog, run `scripts/sync_agents.py` and verify `scripts/sync_agents.py --check`.
2. **Local CI parity** — Run `scripts/local_ci.py` (clean checkout of `HEAD`, Python 3.11 full test suite, `ruff`, `mypy`, Fleet Board `tsc`, `doctor`, `check_memory`, changelog check).
3. **Conflict & base check** — Run `scripts/preflight.py --conflicts` against `origin/<pr_base>` and all other open PRs.
4. **Review before push (step 7a)** — When `review_before_merge` in `config/ci-checks.json` requires it (`code` or `all`, read from the base branch), `cross_check.py review` names or runs the reviewer of the range (by default the `ap-reviewer` subagent at level 1, `/code-review` from level 2) *before* pushing so fixups do not re-trigger CI.
   - Subsequent rounds review **only the fixup** (`--since <reviewed head>`), pass an **`Already decided`** list of previously rejected/deferred findings so reviewers only reopen them on code changes or new concrete evidence, and exempt tiny test-covered fixups.
   - Once the PR is open, the review summary (including low and rejected/deferred findings) is posted as a PR comment and `preflight.py --check-pr --wait` verifies GitHub checks.

---

## Parallel session isolation

Separate Git worktrees let multiple sessions work without stashing or switching each other's changes.

- **Checkout ownership:** Claude Code and Codex hooks and the OpenCode session-guard plugin record the first active writer to a checkout. A competing writer receives a refusal and a worktree suggestion. Read-only operations can still proceed.
- **File overlap discovery:** The guard uses Git to detect files changed by another worktree since its merge base and warns before an edit or at a Git checkpoint. It can see changes made by any client through Git. Automatic enforcement is available in Claude Code, Codex and OpenCode. Codex requires trust of the generated PreToolUse hook.
- **Issue claims:** `session_guard.py claim N` assigns an issue to a branch on the local machine. This provides a common convention across all clients. Use `status` to inspect holders and issue claims and `unclaim N` when the claim is no longer needed.
- **What the others do:** A Claude Code session starts with a card of each other live session: the issues it works on now, plans next (`plan N`, a warning and no lock) and has finished (a merge commit, or `done N`). At a later message it is told once what changed. `sessions.cards_command` shows the cards of a project's own register.
- **Release:** An ended session or an idle clean checkout becomes available again according to the guard's rules. Uncommitted changes are surfaced. A human can explicitly release a held checkout.

```bash
python3 -B scripts/session_guard.py status
python3 -B scripts/session_guard.py claim 42
python3 -B scripts/session_guard.py unclaim 42
python3 -B scripts/session_guard.py plan 43 44
python3 -B scripts/manager.py status
python3 -B scripts/worktrees.py
python3 -B scripts/tidy.py
```

The guard's runtime ownership files are machine-local under the Git common directory. See [parallel sessions](docs/shared-agent-context.md#parallel-sessions) for client and platform limitations.

## Memory, Handoffs, Sessions & Usage Telemetry

### Shared Memory (`docs/agent-memory/`)
- Durable project decisions and working agreements live in Git as short Markdown notes with metadata (`Status: candidate | approved | deprecated`, `Source`, `Updated`, optional `Paths:` globs), indexed in [docs/agent-memory/README.md](docs/agent-memory/README.md) and validated by `scripts/check_memory.py` (including credential-pattern rejection).
- When a note sets `Paths:`, Claude Code's `note_context.py` hook alerts the agent before reading or editing matching files, and `sync_agents.py` indexes the note in `AGENTS.md` for Codex, OpenCode and Antigravity.

### Optional research wiki

The `ap-karpathy-llm-wiki` skill maintains a source-backed knowledge base under `llm-wiki/`. It organizes raw research sources separately from compiled articles, connects related articles and provides an evidence checker. The wiki is created on first ingest and is suitable for technical research and accumulated domain knowledge. Keep repository rules, product documentation and secrets out of the wiki. See the [wiki skill](.agents/skills/ap-karpathy-llm-wiki/SKILL.md) and its evidence-checking scripts.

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
python3 -B scripts/sessions.py handoff-facts [--commits N] [--days N] [--format markdown|plain] [--write FILE]   # Git state, today's handoffs and the Branches and PRs / Working tree / Checks sections for /ap-handoff; --write creates the handoff file with them in place
python3 -B scripts/sessions.py resume [FILE]                 # Resume text of the newest (or named) handoff, for after /clear
python3 -B scripts/sessions.py issues [--closed-since YYYY-MM-DD]
python3 -B scripts/sessions.py decide N --action comment|label|close [--text T | --text-file FILE|-] [--yes] [--dry-run] [--force-public]   # write a /ap-one-by-one decision onto an issue and refresh its index row; exit 3: tracker unreachable, queued in the outbox
python3 -B scripts/sessions.py outbox [send [--held ID --yes] | drop ID --yes]   # the queued tracker writes; only `search_index.py index` and `outbox send` send them (never a query), a write whose issue changed or was unknown is held for the user and shown again by every `outbox send`
python3 -B scripts/sessions.py archive [--apply [--expect ID]] [--today YYYY-MM-DD]   # move continued or all-closed handoffs and those older than `archive_after_days` (7) to sessions/archive/, never the newest `archive_keep_newest` (15), both in config/tracker.json (dry run by default; with `--expect ID`, `--apply` moves nothing and exits 2 unless the list is the one with that ID)
python3 -B scripts/session_guard.py claim N      # take issue N for this branch; unclaim N, done N, plan N, unplan N, status
python3 -B scripts/sessions.py stats [--since YYYY-MM-DD] [--until YYYY-MM-DD]   # quick Claude Code token summary
```

### Local Search Index (`scripts/search_index.py`)
One ranked call answers "has this been discussed, decided or filed?" across issues and PRs (with comments and reviews), handoffs, memory notes, commit messages and the sessions of all four clients:

```bash
python3 -B scripts/search_index.py find "QUERY" [--kind issue,pr,comment,review,handoff,note,commit,session] [--state open] [--since YYYY-MM-DD] [--limit N]
python3 -B scripts/search_index.py find --open "QUERY"   # only open issues and PRs / merge requests and handoffs whose Open or Unverified items match: is there a task for this?
python3 -B scripts/search_index.py related PATH       # commits, issues, PRs, notes, handoffs and sessions naming a file or folder
python3 -B scripts/search_index.py dupes "TITLE"      # issues and PRs with a similar title, before filing a new one (--titles-file FILE [--json]: many titles at once)
python3 -B scripts/search_index.py whats-left [--full] [--no-save]   # (--no-save keeps the snapshot of the next run) waiting on you, stale work, what changed since the last run (the snapshot is shared by every worktree of the checkout)
python3 -B scripts/search_index.py index [--rebuild] [--local]   # sync every source; find, related, dupes and tasks sync first anyway
python3 -B scripts/search_index.py tasks [--state open] [--kind issue|pr|all] [--status S] [--field NAME=VALUE] [--label L] [--waiting WHO] [--env NAME] [--assignee LOGIN] [--milestone M] [--updated-since|--created-since|--closed-since YYYY-MM-DD] [--text WORDS] [--sort updated|created|number] [--limit N] [--format table|json [--meta]]
python3 -B scripts/search_index.py status   # JSON: the configured boards, when each tracker dataset last synced cleanly and its last error; no sync, no lock
```

`tasks` lists issues (or PRs) from the index's issue tables: state, labels, assignees, milestone, dates, comment count, project fields (GitHub: every field of the projects named in `config/tracker.json` `projects`; none named, none stored; read at most every `fields_interval_seconds`, default 600, and queries sync at most every `sync_interval_seconds`, default 60; `index` always syncs) and links (closing PRs, linked branches, parent, sub-issues); the JSON also has `projects`, the configured boards the item is on, with or without a field value. `--format json --meta` prints an object with `total`, `shown`, `datasets` (as `status`) and `tasks`. A caller that decides on the index (claims, a board check) reads `status` first and asks the tracker itself when the `last_success` it needs is null or too old, or when the board it needs is not in `projects`. `--waiting user` and `--env staging` match the labels `waiting:user` and `env:staging` (prefixes `waiting_prefix` and `env_prefix` in `config/tracker.json`).

The index is a derived cache in `~/.cache/agent-pack/<project>-<hash>/index.db` (SQLite FTS5, mode 600, outside Git, shared by the project's worktrees), never a source of truth: a status used for a merge or close is checked on the tracker. Every text is masked by `scripts/redact.py` before it is stored; only user and assistant text of sessions is indexed, not tool input or output. Each query first syncs incrementally (the tracker by its last `updated` time, files by size and mtime, Git from the last indexed commit); when the tracker is unreachable it answers from the index and says how old it is. Linux only; `--no-sync` answers without syncing. Its one non-derived table, `outbox`, holds the `sessions.py decide` writes made while the tracker was unreachable; it survives `index --rebuild` and is sent by `index` and `sessions.py outbox send` only, never by a query (#264). Deleting the index file loses the queued writes (a rebuild of an unreadable index keeps the old file and its `-wal` / `-shm` aside as `index.db.corrupt-<time>-<pid>`); the JSON modes of `tasks` and `dupes` report queued writes on stderr.

---

## Context & Cost Tuning

### Main conversations and context reset

The default configuration uses a **400,000-token planning reference**, with two configurable checkpoints.

| Checkpoint | Context at default reference | Expected action |
|---|---:|---|
| 40% | 160,000 tokens | Prepare or update the handoff while continuing the active task. |
| 45% | 180,000 tokens | Finish the active step, settle outstanding work, then prepare the transition to a fresh conversation. |

The planning reference controls reminders. Actual context capacity is set by the selected model and provider. Use a smaller reference when the model has a smaller window.

```json
{
  "context": {
    "window_tokens": 400000,
    "handoff_at_percent": [40, 45],
    "subagent_handoff_at_tokens": 200000,
    "transition": "auto_clear"
  }
}
```

Merge these fields into the project's existing `config/agent-pack.json` to use the clear workflow. The pack's own config, which a new install copies, sets `"transition": "new_session"`.

| Client | Reset command | First message after reset | Resume loading |
|---|---|---|---|
| Claude Code | `/clear` (typed by the pack with `auto_clear` in tmux) | `Continue` (the same) | Synchronous SessionEnd and SessionStart hooks scope the handoff to the same process and worktree. |
| Codex CLI | `/clear` | The printed `Continue AP-…` phrase | Trusted project prompt hook loads the selected handoff. |
| Antigravity CLI | `/clear` | The printed `Continue AP-…` phrase | Invocation hook loads the handoff in the fresh conversation. |
| OpenCode 2.4.4+ | `/new` | The printed `Continue AP-…` phrase | Prompt hook expands the phrase into the new conversation's persisted input. |

The main session writes a compact handoff with the current goal, exact Git state, work in flight, completed checks, remaining work and a `Resume` section. The prepared marker is private, expires after 30 minutes and verifies the saved file. For Codex, OpenCode and Antigravity, the continuation phrase selects the exact handoff, even when multiple sessions share a worktree. The user sends the short phrase and avoids pasting the whole summary. Claude Code uses the natural `Continue` message.

The handoff is armed only after the current step is settled. If the hook is unavailable or the prepared marker expires, use the named file's Resume via `python3 -B scripts/sessions.py resume <file>`. Large summaries can be supplied by file reference. Existing projects retain project-owned configuration, and Claude Code users must merge its two clear hooks on upgrade. Codex requires approval of the updated project hook. End-to-end interactive reset in Antigravity and Codex Desktop remains to be verified. The Codex session guard has fixture-based tests. Live verification in the CLI and shared app server remains open.

### Subagents and external reviews

Native subagents have an independent **200,000-token** default warning threshold, configurable with `context.subagent_handoff_at_tokens`. A worker that has unfinished work returns its partial results and lets the parent start a fresh worker. Reviewers and explorers return findings and uncovered scope. This threshold uses each worker's context.

External review and cross-check attempts launched by the pack retain their own runner behavior. The new main reminders are suppressed for pack-launched Codex, OpenCode and Antigravity runs. Their token use is measured wherever the clients report it. Cross-check sessions can be reused between rounds to reduce repeated reads.

### Tune context and costs with data

- Override the reference using `AGENT_PACK_CONTEXT_WINDOW`, checkpoint percentages with `AGENT_PACK_HANDOFF_AT`, and worker threshold with `AGENT_PACK_SUBAGENT_HANDOFF_AT`. Set `AGENT_PACK_CONTEXT_WATCH=0` to disable the watcher.
- `context.transition` can select `auto_clear` (as `clear`, and in tmux Claude Code's Stop hook types `/clear` and `Continue` itself once the handoff is armed and nothing is in flight; outside tmux, or when a guard refuses, one line says so and the reset below stays yours), `clear`, `new_session` (the pack's own setting and the one a new install gets: the launcher behavior, where the agent starts the next session from the handoff when `invocation.new_session` allows it and `AGENT_PACK_NEW_SESSION` names a launcher, and the user starts it from the Resume text otherwise), or `manual`. The main sessions of Codex, OpenCode and Antigravity get the reminders at both marks in the clear modes and with `new_session`, also in a project that never set the field. With `new_session` they get no launcher and no reset command: the reminder asks for the handoff and ends with its Resume text, from which you start the next session.
- The watcher uses the latest recorded request's context. Claude Code includes fresh input, cache reads, cache writes and output. Codex uses the latest rollout usage, OpenCode reads the last assistant message's token fields, and Antigravity reads the available transcript counts. Unknown measurements stay unknown.
- Compare active context, cumulative usage and provider quota separately. The ledger reports Claude Code list-price-equivalent dollars and records token counts for the other supported sources. These estimates are useful for comparison across periods and workloads, while actual subscription or provider billing can differ.
- Measure full completed tasks, including handoff overhead, cache rebuilding, rework, review outcomes and elapsed time. Use context-band reports and matched review ranges before adjusting thresholds or model tiers. Review findings and their confirmed IDs help evaluate quality alongside cost.

For example, compare two consecutive completed reporting periods:

```bash
python3 -B scripts/usage_ledger.py update
python3 -B scripts/usage_ledger.py report first:2026-01-01:2026-01-08 second:2026-01-08:2026-01-15
python3 -B scripts/usage_ledger.py detail 2026-01-08 2026-01-15
python3 -B scripts/run_usage.py baseline --days 30
```

Dates use an exclusive end for report periods. Use dates relevant to your project. Interactive Antigravity coverage and per-request context in ephemeral Codex reviews are incomplete. See [settings and upgrade instructions](docs/configuration.md#context-handoff-tuning) and [usage configuration](docs/configuration.md#configusagejson).

## Configuration at a glance

| Configuration | Purpose |
|---|---|
| `config/agent-pack.json` | Shared agent roles, model IDs, native adapters, MCP servers, command invocation, session guard and context thresholds. |
| `config/agents.json` | External client models, effort, review roles, fallback trigger types and per-step chains. |
| `config/cross-check.json` | Rounds, timeouts, budget, session reuse, review package and local report settings. |
| `config/parallel.json` | Queue and wave concurrency, task risk, checks, retries, model tiers, worktree setup and publication policy. |
| `config/check-levels.json` | Risk-dependent check level, review requirements, decision owner and fixup policy. |
| `config/guard.json` | What the irreversible-action gate holds for a person: default-branch and force pushes, publish, deploy, outbound and destructive SQL commands. |
| `config/ci-checks.json` | Preflight commands, PR base, CI workflow, timeout and review policy. |
| `scripts/size_budget.py` | Optional code-size budget for a `config/ci-checks.json` check: `--max-lines N` fails when the branch adds more counted lines than that, unless a commit has a `Size-Budget: <reason>` trailer; exits 2 when git fails. |
| `config/tracker.json` | GitHub/GitLab tracker selection and issue-creation behavior. |
| `config/usage.json` | Usage prices and reporting settings. |
| `config/review-benchmark.json` | The hand-started review benchmark: folder, fixed changes and what the judges are told. |

See the complete [configuration reference](docs/configuration.md) for defaults, environment overrides and examples.

## Fleet Panel & Client Hooks

### Fleet Board (`plugins/fleet-board/`)
A Claude Code side panel (installed per user from `plugins/`, not copied into target projects) showing every active local session, permission request, cross-check run, Git collision warning, and `/ap-parallel` / `/ap-one-by-one` progress (`Runs` block), with optional panel-mode approvals. English by default (`FLEET_LANG=bg` for Bulgarian). Details: [docs/fleet-board.md](docs/fleet-board.md).

The panel can display background workers, open questions, pending permission requests, task states, review counts and Git branch or collision information. Panel mode supports answering permission requests and user questions, assigning a decision to a task, skipping or pausing a task, and checking the local record of decisions. Plan approval still happens in the session. Background Claude Code sessions can be attached, restarted, stopped or inspected from their cards. Cross-check and queue statuses are recorded in durable run folders so the coordinator and panel can inspect progress.

After installing the Claude Code plugin as described in the [installation guide](docs/fleet-board.md#install), use `/fleet` for the panel view or `/fleet text` for a terminal summary.

### Hooks Across Clients

| Hook / Plugin | Clients | What it does |
|---------------|---------|--------------|
| `sync_agents.py` (after Edit, Write, Bash) | Claude Code | Synchronizes generated adapters and reports failures without blocking. |
| `note_context.py` (before Read / edits) | Claude Code | Surfaces the memory note whose `Paths:` match the file, once per session. |
| `session_guard.py` (before edits and Bash; session start and user messages in Claude Code only) | Claude Code, Codex, OpenCode (`.opencode/plugins/agent-pack-session-guard/index.ts`) | Keeps parallel sessions apart: a second live session gets a worktree of its own instead of editing in the first one's folder, a file changed in another worktree is named before the edit (in OpenCode right after it), and an issue belongs to one branch: every client takes it with `session_guard.py claim N`, Claude Code, Codex and OpenCode also from a branch name such as `fix/123-title`. Claude Code sessions see what each other live session does now, plans next and has done (`sessions` in `config/agent-pack.json`, `AGENT_PACK_SESSION_GUARD=0` disables). |
| `context_watch.py`, `clear_handoff.py` (main session) | Claude Code, Codex CLI, Antigravity CLI, OpenCode 2.4.4+ | Prepares the handoff at 40% and asks for a clean conversation after work settles at 45%. Loads the selected Resume once after reset. With `new_session`, Codex, Antigravity and OpenCode get the same two marks, ending with the handoff's Resume text instead. Arming refuses a handoff over the length limit of `check_memory.py` and names the Open items without an issue. |
| `context_watch.py` (subagent watch) | Claude Code, Codex (`.codex/hooks.json`), Antigravity (`.agents/hooks.json`), OpenCode (`.opencode/plugins/agent-pack-context/index.ts`, 2.4.4+) | At `context.subagent_handoff_at_tokens` of `config/agent-pack.json` (default `200000`), tells a subagent whose commit is not yet made to save a partial patch and exit with `STATUS: PARTIAL`, so the parent continues with a fresh worker instead of letting context bloat. |
| `agent_model_guard.py` (before Agent calls) | Claude Code | Blocks general-purpose subagents without an explicit `model` and typed subagents asked for a stronger model than configured (`AGENT_PACK_MODEL_GUARD=0` disables). |
| `irreversible_guard.py` (before shell commands) | Claude Code, Codex (`.codex/hooks.json`), Antigravity (`.agents/hooks.json`), OpenCode (`.opencode/plugins/agent-pack-irreversible-guard/index.ts`) | Holds irreversible commands for a person even in auto mode and under allow rules: a push to the default branch, a force push (`--force-with-lease` to another branch passes), publish, deploy, outbound messages and destructive SQL (`config/guard.json`). Claude Code and Antigravity ask; Codex, OpenCode and Claude Code in auto mode (where a hook's `ask` goes to the auto mode classifier) cannot ask from a hook, so they refuse and tell the agent to hand the command to the user (`AGENT_PACK_IRREVERSIBLE_GUARD=0` disables). |
| `skill_shell_guard.py` (before a loading skill's shell command) | Claude Code (`PreSkillShellCommand`) | Lets a skill's or command's load-time `` !`cmd` `` and ```` ```! ```` commands run only when they read (`git status`, `git diff`, `gh pr view`, `ls`, `cat`, `node --version`, ...) and blocks the rest, which PreToolUse hooks never see; `doctor.py` and `sync_agents.py --check` list such lines and Bash or PowerShell pre-approvals in `allowed-tools` ([configuration](docs/configuration.md#load-time-shell-in-skills); `AGENT_PACK_SKILL_SHELL_GUARD=0` disables, `"disableSkillShellExecution": true` runs none). |
| `output_redact.py` (after Bash; before Edit, Write, MultiEdit and NotebookEdit) | Claude Code | Masks credential shapes (`scripts/redact.py`) and the secret values of the project's `.env*` files in Bash output before the model reads it (`updatedToolOutput`), and asks before an edit writes the `[REDACTED]` placeholder into a file. Best effort: the command already ran with the real values and telemetry keeps the original ([configuration](docs/configuration.md#secrets-in-tool-output); `AGENT_PACK_REDACT_OUTPUT=0` disables). |
| `statusline.py` (opt-in statusLine) | Claude Code | Shows context use against the handoff marks and the prompt-cache state on the status line. Not installed by the pack: add the snippet from [configuration](docs/configuration.md#statusline-opt-in). |
| `notify.py` (turn end, questions, prompts) | Claude Code (Linux) | Rings terminal bell and plays a sound; adds 🔔 to Ghostty-compatible tab titles (`AGENT_PACK_NOTIFY=0` / `AGENT_PACK_NOTIFY_SOUND=0`). |
| `run_usage.py` (SubagentStop) | Claude Code | Records subagent usage, source sizes and context measurements when available for later comparison. |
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
| `config/agent-pack.json` | MCP servers (Antigravity: only entries with `"antigravity": true`), shared subagents for all four clients, project Codex/OpenCode settings under `clients`, and `skills.exclude` (pack skills the project leaves out) |
| `config/subagents/*.md` | Prompts of shipped subagents (`prompt_file`); pack-owned and updated on upgrade |
| `docs/agent-memory/` | Shared decisions and working agreements: [index](docs/agent-memory/README.md) and [contract](docs/agent-memory/CONTRACT.md) |
| `docs/agent-memory/sessions/` | Session handoffs written by `/ap-handoff` |
| `config/tracker.json` | Issue tracker for `/ap-whats-left`, `/ap-handoff` and `/ap-one-by-one`: `kind` (`auto`, `github`, `gitlab`, `none`) and `create` (`ask`, `never`), and optional `projects`, `queue_label`, `stale_days`, `claims_command` and the other keys of `docs/configuration.md` |
| `config/check-levels.json` | Check levels 0-5 of a change: none, one or two reviews, a cross-check; `scripts/check_levels.py` prints them |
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

For a fresh install, run doctor and sync checks in the target project. When upgrading, inspect the preview to identify changes to project-owned configuration and native hooks. Current development features under `Unreleased` in the changelog may require a newer commit than the latest tagged release shown in the Quick Start.

Full documentation:
- [docs/install-and-upgrade.md](docs/install-and-upgrade.md) — bootstrap, preview statuses, upgrades and recovery
- [docs/configuration.md](docs/configuration.md) — every `config/` file, model tier and environment variable
- [docs/shared-agent-context.md](docs/shared-agent-context.md) — adapter internals, hooks, memory and parallel work
- [docs/cross-check.md](docs/cross-check.md) — cross-check rounds, external reviews, OpenCode/Antigravity isolation
- [docs/fleet-board.md](docs/fleet-board.md) — Fleet Board installation, panel approvals and UI
- [docs/review-benchmark.md](docs/review-benchmark.md) — measure which code review finds the most real defects (`scripts/review_bench.py`, started by hand)
- [docs/benchmark/audit.md](docs/benchmark/audit.md) — Benchmark Lab: audit of the review benchmark, with the public numbers, models and efforts checked
- [docs/compatibility.md](docs/compatibility.md) — OS and client version matrix
- [docs/agent-pack-changelog.md](docs/agent-pack-changelog.md) — release notes and upgrade instructions

## Limits

Native chats and session histories, credentials, account settings and each client's private memory database are not synchronized; shared knowledge lives in Git as handoffs, memory notes and the optional wiki. `reports/` and `research_notes/` are gitignored except `final-result.md` under `reports/cross-check/` (and `reports/usage/` when committed in a project). Never store secrets in shared files.

Explicit non-goals: Windows support, a distributed scheduler or remote workers (`/ap-parallel` and `/ap-cross-check` run local CLIs), a web dashboard (Fleet Board and `run_progress.py show` cover monitoring), a shared credential pool, and enterprise administration (central policy, user management or audit).

## Contributing, Security & License

- **Contributing:** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Security policy & private reporting:** [SECURITY.md](SECURITY.md)
- **License:** MIT ([LICENSE](LICENSE)). Vendored third-party skills keep their own MIT licenses: [ap-karpathy-guidelines](.agents/skills/ap-karpathy-guidelines/LICENSE) and [ap-karpathy-llm-wiki](.agents/skills/ap-karpathy-llm-wiki/LICENSE).
