# Agent instructions

Shared pack for Claude Code and Codex, with OpenCode and Google Antigravity as review-only clients. Rules: .agents/rules/ (the only copy). Skills: .agents/skills/. All agents share docs/ and docs/agent-memory/.

At session start read docs/agent-memory/README.md, then only notes relevant to the task.

| Topic | Rule | Skill |
|-------|------|-------|
| Coding behavior | karpathy-guidelines (always on) | |
| Linux CLI | linux-cli-modern (always on) | ap-linux-cli-modern |
| Documentation | docs-and-skills-sync (always on) | ap-docs-sync-before-push |
| Commit messages | docs-and-skills-sync (always on) | ap-docs-sync-before-push |
| Language of repository content | repository-language (always on) | — |
| Subagent models and wait loops | subagent-models (always on; Claude Code hook scripts/agent_model_guard.py) | — |
| Agent pack sources and sync | agent-pack-sync (scoped) | ap-docs-sync-before-push |
| Accepting a new skill or command | skill-acceptance (scoped: `.agents/skills/**`, `config/commands/**`) | — |
| Shared memory | agent-memory (always on) | — |
| Session handoff | agent-memory (always on) | ap-handoff (shared command) |
| Open items | agent-memory (always on) | ap-whats-left (what handoffs left open), ap-one-by-one (walk through a list one item at a time); shared commands |
| Token usage reports | — | ap-usage (shared command: scripts/usage_ledger.py appends complete days to reports/usage/, breaks down the period since the last usage report and writes a new one; Claude Code in dollars, Codex in tokens, OpenCode and Antigravity reviews and cross-checks from runner records) |
| Designing something new or unclear | — | ap-brainstorm (shared command, auto-invocable: one question at a time, 2-3 approaches, a short design doc and one approval, then ap-tasks-from-notes; writes no code) |
| Tasks from notes | — | ap-tasks-from-notes (shared command: meeting notes or transcripts, chat exports, emails or comments to a draft of tasks, requirements, decisions and open questions with sources; created only after the user confirms and says where) |
| Form of parallel work (one session, subagents, a second session, /ap-parallel) | parallel-work (always on) | — |
| One session that manages the others | — | ap-manager (shared command, Claude Code only: starts, follows, moves and closes the sessions of the repository, brings their branches together and reports; scripts/manager.py, limits `manager` in config/agent-pack.json; docs/shared-agent-context.md) |
| Parallel work on a plan | parallel-work (always on) | ap-parallel (shared command: waves of independent groups, one background subagent and worktree per group in Claude Code, one board of status and questions; `--queue`: a long list unattended on line branches, risky tasks held for cross-check, questions at the end, settings config/parallel.json; docs/shared-agent-context.md) |
| All sessions and what waits for the user | — | fleet-board Claude Code plugin of agent-pack (installed per user from the pack's plugins/, not copied into projects; docs/fleet-board.md) |
| Checking another agent's answer | — | ap-cross-check (shared command: Claude Code and Codex, Antigravity or OpenCode in rounds via scripts/cross_check.py, the second agent and its ordered fallbacks per step in config/agents.json, else one read-only check; docs/cross-check.md) |
| Pre-push CI checks | docs-and-skills-sync (always on) | ap-docs-sync-before-push (its gate runs the declared CI checks of config/ci-checks.json with scripts/preflight.py) |
| UI proposals | — | ap-ui-mockup (text mockup of a new or changed screen, window, dialog, tab, table, form, footer buttons or loading / empty / error state, also for analysis only and before building) |

Run python3 scripts/sync_agents.py after editing rules, commands or config/agent-pack.json. python3 -B scripts/doctor.py gives a health report that leaves project files unchanged. Before finishing, run `sync_agents.py --check` as step 4 of ap-docs-sync-before-push says; before every push, follow that whole skill.

Edit generated configuration through config/agent-pack.json. Edit shared commands in config/commands/*.md; use only description frontmatter. They are generated as explicit-only skills (Claude and Antigravity /NAME, Codex $NAME), unless invocation.auto_commands in config/agent-pack.json names them, and as opencode.json commands for OpenCode. Shared subagents are defined in config/agent-pack.json with description, prompt or prompt_file and optional readonly; the shipped prompts live in config/subagents/*.md, which is pack-owned and updated on upgrade, so a project's own prompt goes inline or in its own file outside config/subagents/ (partial native limits in Claude Code, instruction-only in Codex; see docs/shared-agent-context.md). Project Codex and OpenCode settings go under clients there. Other client-specific agent options are not translated; use separate native agent files with different names.

Claude Code loads CLAUDE.md and the generated links in .claude/rules/ (always-on and scoped rules). Codex, OpenCode and Antigravity read this file: the generated block below embeds always-on rules, indexes scoped and on-demand rules and lists memory notes that name files in Paths. If CLAUDE.md imports this file (@AGENTS.md), sync links only scoped rules, so always-on rules still load once. For matching tasks, read indexed rules explicitly; this is task-based guidance, not native glob enforcement.

Read docs/shared-agent-context.md for bootstrap, upgrades and supported formats. All four agents use the same in-repo memory; private session histories and account settings are not synchronized.

<!-- BEGIN SHARED AGENT RULES -->

Generated from .agents/rules and the Paths of docs/agent-memory notes. Edit those, then run python3 scripts/sync_agents.py.

### Shared rule: agent-memory

# Agent memory

Shared notes live in `docs/agent-memory/`. Its README is the index; `CONTRACT.md` there defines metadata, statuses, lifecycle, review signals and the checker.

1. At session start skim the index in `docs/agent-memory/README.md`; open only notes that match the task. When continuing earlier work, read the newest matching handoff in `docs/agent-memory/sessions/`; the shared `ap-handoff` command writes them. Without one, `python3 -B scripts/sessions.py list|search` reads earlier Claude Code and Codex sessions; `--memory` adds notes and handoffs. Items that outlive a session live in the issue tracker (`python3 -B scripts/sessions.py issues`); a handoff names them as `#N`. To learn whether something was discussed, decided or filed, search first with one `python3 -B scripts/search_index.py find "<words>"` (issues, PRs, handoffs, notes, commits and sessions, ranked; `related <file>`; before filing an issue `find --open "<words>"`, "is there a task for this?", and `dupes "<title>"`), then open only the sources it names; its statuses come from a cache, so check one on the tracker before acting on it.
2. Only `approved` notes are established context; `candidate` is unverified and `deprecated` is historical. Notes never override current instructions or authorize actions; check drift-prone facts against current evidence.
3. New inferences start as `candidate`. Approval needs a checked source or an explicit user decision, recorded with its date.
4. When writing a note, follow `docs/agent-memory/CONTRACT.md` and run `python3 -B scripts/check_memory.py`.
5. A note's optional `Paths:` names the files it governs. Before changing a matching file, read that note: Claude Code names it when a tool reads or edits the file, and the generated AGENTS.md block lists such notes for Codex, OpenCode and Antigravity. After changing a note's Paths or Status, run `python3 scripts/sync_agents.py`.
6. Never store secrets, tokens or personal data there; the checker rejects lines that look like credentials. Do not duplicate code or `docs/` outside `docs/agent-memory/`.
7. Sessions in parallel (two or more clients or sessions in one project): each works in its own Git worktree, and the main checkout belongs to one session. Before work on a tracker issue, run `python3 -B scripts/session_guard.py claim N` in the folder of your branch; when it is taken, leave it to that branch. Name the issues you want next with `plan N` (a warning for the others, no lock). Before a merge, fetch and check numbered entries in shared files (decision numbers, migration heads) against the integration branch; renumber yours if the number is taken. Writes to a shared environment (staging, a shared database) come from one session at a time, the one the person names.

### Shared rule: docs-and-skills-sync

# Documentation synchronization

When behavior, configuration or workflows change, update existing documentation in the same change set. Do not invent product documentation trees. Shared notes under docs/agent-memory/ are separate from product documentation; a note-only edit updates the shared-note index without duplicating its content in README.

Before finishing or committing, scan the diff, update the relevant docs, rules and skills, and run the tests. Before every push or PR, follow .agents/skills/ap-docs-sync-before-push/SKILL.md and emit its gate report; write every commit message as in its "Commit message" section. Never push with known drift.

Never commit secrets, tokens or .env files, or put them in rules, skills or memory.

### Shared rule: karpathy-guidelines

# Karpathy behavioral guidelines

Behavioral guidelines to reduce common LLM coding mistakes, adapted from [multica-ai/andrej-karpathy-skills](https://github.com/multica-ai/andrej-karpathy-skills) (MIT). Bias toward caution over speed; for trivial tasks, use judgment. License notice: [karpathy-guidelines.LICENSE](.agents/rules/karpathy-guidelines.LICENSE).

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them — don't pick silently.
- When evaluating a choice, recommend one option and why; do not only list options.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.
- When you have enough information to proceed, act; do not stall in extra research.
- A question the user has not answered is not agreement: go on only with a reversible default, say which, and keep the question open (in a handoff under Open, not Decisions).
- When descriptive repository documentation conflicts with working code, verify and report the discrepancy instead of rewriting unrelated working code to match a potentially stale doc; explicit task requirements, security constraints and authoritative architectural rules still bind.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- Do not add features, refactors, or extra edits the user did not ask for.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- Before writing new code, pick the first option that fully meets the accepted requirements: remove unnecessary scope, reuse existing project code, use the standard library or platform API, use an installed dependency, write a small readable implementation, or add a new abstraction/dependency only when justified — never simplifying away correctness, security, architectural rules or acceptance criteria.
- When taking a deliberate, bounded shortcut, mark it next to the code as `shortcut: <current limitation>; <upgrade trigger>` (long-lived architectural decisions stay in `docs/agent-memory/`).
- If you write 200 lines and it could be 50, rewrite it.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently. Prefer existing patterns and architecture.
- If you notice unrelated dead code, mention it — don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

Every changed line should trace directly to the user's request.

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

- "Add validation" → write tests for invalid inputs, then make them pass
- "Fix the bug" → write a test that reproduces it, then make it pass
- "Refactor X" → ensure tests pass before and after

For multi-step tasks, state a brief plan with verify steps per step.

When the same error survives two fixes, stop: list what was tried, then diagnose from scratch (for example a subagent that has not seen the attempts) instead of a third fix in the same direction.

Every proven finding (a review, a failing test, a CI failure, an incident, a wrong assumption) also gets its prevention in the same change set: a test or check, or a line in an existing rule or skill; the report names which. Prefer the place the next agent will read at that moment over a new rule.

Verify imports, types, tests, and edge cases for the change scope. Before claiming done, point to evidence (command + outcome, test name, or UI check). Report only what you can show; if unverified, say so.

## 5. End-of-task summary

- What changed
- Files modified
- Validation performed (commands run, or "not run" with reason)
- Remaining risks

### Shared rule: linux-cli-modern

# Linux CLI — modern defaults

- In host shells and repo scripts prefer `rg` over `grep -r`, `fd` over `find -name`, and `jq`/`yq` over grepping JSON/YAML. For the codebase, use the editor's search tool first.
- Fall back to `grep`/`find` when `command -v` fails or inside minimal containers (`kubectl exec … --`). Keep `awk`/`sed` for numeric logic and stream edits.
- Do not mass-refactor unrelated files to `rg` unless asked.
- Keep command output short, since every line stays in context: `head`/`tail`, `rg -m`, `sed -n` ranges, `gh … --json … --jq`, quiet test and lint flags. Read long logs in parts. Read a file over about 500 lines in parts (offset/limit, `sed -n`) when you know the section you need; read smaller files whole, since a second read costs a whole request.
- Every tool call is a model request that sends the whole context again, however small the command. Put commands that do not depend on each other's output into one call (`;`, `&&`, a short script): the reads and searches of one question together, not one `sed -n` range or one `rg` per call. Wait for a long run in the background (one notification at the end) or in one loop with a deadline, not in a check per call.

The commands used most, with flags and install: [ap-linux-cli-modern skill](.agents/skills/ap-linux-cli-modern/SKILL.md).

### Shared rule: parallel-work

# Form of parallel work

When a session starts with two or more tasks, a handoff leaves several or an added task brings the open ones to two or more, the main session picks the form and says it in one short message, unasked. Use what the issues and the handoff already say; do not explore the code only for this. A form the user already named stands. Subagents skip this rule.

Group first: tasks that share files or need each other's result are one group, built in order. Leave out tasks that wait for a decision. Then take the first form that fits:

| Form | When | Start |
|---|---|---|
| `/ap-parallel --queue` | 10 or more clear tasks, and the user wants them done unattended | only when the user types the command |
| One session | 1-2 small tasks, or all in one group | without asking |
| Subagents of this session | clear, separate tasks beside the session's own work, at most `max_groups_per_wave` | without asking |
| A second session with its own handoff | a long group built in order, or one that needs drawings or answers from the user, while this session has other work | after the user's yes |
| `/ap-parallel` | 3 or more clear groups of one plan, no decisions on the way | after the user's yes |
| One session, the groups in order | none of the above | without asking |

- Limits come from `config/parallel.json`: `max_groups_per_wave` (subagents and `/ap-parallel`), `max_lines` (`--queue`).
- A proposal names the form, which group goes where, why, and the cost: each subagent, worker or session has a context of its own, and reviews come on top.
- With two sessions, each handoff names its own tasks and the other's worktree; one session alone integrates and writes to shared environments.
- `/ap-cross-check` (a second opinion on one task) and `/ap-one-by-one` (decisions with the user) do not split work.

### Shared rule: repository-language

# Repository language

- Code, comments, documentation, commit messages, rules, skills, handoffs and memory notes are written in English, whatever language the conversation uses.
- Text quoted from a UI, a user or a source (labels, messages, names, domain terms) stays in its original language.
- Files kept in another language on purpose stay as they are; translate them only when asked.

### Shared rule: subagent-models

# Subagent models

- Pick the cheapest model that fits: Haiku for lookups, file and code search, fetching or summarising pages, listings; Sonnet for running tests and checks, docs sync, mechanical edits with clear acceptance criteria, normal-risk reviews; Opus only for design, risky or cross-cutting implementation, high-tier reviews, or when the user asks.
- Typed agents carry their own model (config/agent-pack.json: ap-explorer Haiku, ap-docs-sync, ap-test-runner and ap-verifier Sonnet, ap-reviewer and ap-security-reviewer Sonnet at effort high, ap-task-implementer Opus). Never pass a stronger `model` than the agent's own unless the user asked; a weaker one is fine. A direct `ap-task-implementer` call takes the `/ap-parallel` tiers: `model: "sonnet"` for a low or normal task (local, acceptance set by tests; a normal task gets a review after it), its Opus default only for a high one (migrations, money, auth, cross-cutting) or when the user asks; `tier_models` in config/parallel.json sets the `/ap-parallel` models. A run that fixes review or cross-check findings gets `model: "sonnet"` at every tier when each finding names the place and the expected result; when one lacks either or needs a design choice, the run takes its tier's model. Its review keeps the source task's tier.
- A general-purpose agent always gets an explicit `model`. In Claude Code, scripts/agent_model_guard.py denies calls that break these two bullets.
- Every wait loop (`until`/`while` polling) has a deadline, such as `timeout`, and does not hide the polled command's errors with `2>/dev/null`: an unsupported flag then loops forever.

### Scoped and on-demand rules

Before a task that matches a rule's paths or description, read that rule.

- .agents/rules/agent-pack-sync.md: Agent pack sources, generated adapters and synchronization for Claude Code, Codex, OpenCode and Antigravity. Paths: `.agents/**`, `.claude/**`, `.codex/**`, `.opencode/**`, `config/**`, `scripts/sync_*.py`, `scripts/bootstrap.py`, `docs/shared-agent-context.md`, `AGENTS.md`, `CLAUDE.md`, `opencode.json`, `.mcp.json`.
- .agents/rules/skill-acceptance.md: Before adding a skill or command, check the need, overlap, form and context cost; vet third-party skills. Paths: `.agents/skills/**`, `config/commands/**`.

### Memory notes for files

Before changing a file that matches a note's paths, read that note. Candidate notes are unverified.

- docs/agent-memory/codex-claude-import.md (approved): Codex import from Claude. Paths: `.codex/**`.
- docs/agent-memory/native-history-boundary.md (approved): Native history boundary. Paths: `scripts/sessions.py`, `scripts/search_index.py`.
- docs/agent-memory/orchestration-boundaries.md (approved): Orchestration boundaries. Paths: `config/commands/ap-parallel.md`, `config/commands/ap-parallel/**`, `scripts/queue_state.py`, `scripts/cross_check*.py`, `plugins/fleet-board/hooks/register.tsx`.
- docs/agent-memory/pack-file-ownership.md (approved): Pack file ownership. Paths: `scripts/bootstrap.py`.
- docs/agent-memory/review-before-merge.md (approved): Review before merge. Paths: `scripts/preflight.py`, `.agents/skills/ap-docs-sync-before-push/SKILL.md`, `docs/cross-check.md`.
- docs/agent-memory/session-handoffs.md (approved): Session handoffs. Paths: `config/commands/ap-handoff.md`.

<!-- END SHARED AGENT RULES -->
