# Configuration

Every setting a project can change, in one place: the file, what each key does, its default and when to change it.
The detailed behaviour stays in the linked pages; this page is the map. After an edit of `config/agent-pack.json` run
`python3 scripts/sync_agents.py` (the Claude Code hook does it after an edit); the other files are read when used.

## Files

| File | Owner | Sets | Details |
|---|---|---|---|
| `config/agent-pack.json` | project | MCP servers, the shared subagents and their models, Codex and OpenCode project settings, the context warning | [below](#configagent-packjson), [shared context](shared-agent-context.md#portable-configuration) |
| `config/agents.json` | project | which agents each review or cross-check step runs (a cross-check: any two of Claude Code, Codex, Antigravity, OpenCode), the fallbacks, and each client's model and effort there | [below](#configagentsjson), [cross-check](cross-check.md#agents-per-step-and-fallbacks) |
| `config/cross-check.json` | project | rounds, folders, time and cost limits of `/ap-cross-check` | [below](#configcross-checkjson), [cross-check](cross-check.md) |
| `config/parallel.json` | project | `/ap-parallel`: how many lines, what is risky, reviews, pushes, test resources | [below](#configparalleljson), `config/commands/ap-parallel/queue.md` section 7.1 |
| `config/ci-checks.json` | project | the checks `scripts/preflight.py` runs before a push, the PR base | [below](#configci-checksjson) |
| `config/tracker.json` | project | the issue tracker of handoffs and `/ap-one-by-one` | [below](#configtrackerjson) |
| `config/usage.json` | project | the usage record of each agent run: on or off, what counts as a large output, how input is sorted by source | [below](#configusagejson) |
| `config/check-levels.json` | project | the check levels 0-5 of a change: which review or cross-check each runs, who decides it, and the lighter review of a fixup | [below](#configcheck-levelsjson) |
| `config/guard.json` | project | what the irreversible-action gate holds for a person: pushes to the default branch, force pushes, publish, deploy, outbound messages, destructive SQL | [below](#configguardjson) |
| `config/review-benchmark.json` | project | the hand-started review benchmark: its folder, the fixed changes and what the judges are told | [below](#configreview-benchmarkjson), [review benchmark](review-benchmark.md) |
| `.claude/settings.json` | project | Claude Code hooks (sync, notify, context watch, model guard, irreversible-action gate, skill shell guard, output redaction) and permissions | [shared context](shared-agent-context.md) |
| `config/subagents/*.md`, `config/commands/` | pack | the shipped subagent prompts and shared commands; replaced on upgrade | a project's own prompt goes inline (`prompt`) or in a file outside `config/subagents/` |
| `config/agent-pack.version`, `config/agent-pack.lock.json` | pack, bootstrap | the pack version and the installed files | not settings |

Project-owned files are copied from `templates/` when absent and never overwritten: an upgrade marks a pack change to
them REVIEW and you merge it by hand. A missing key takes its default, so an older file keeps working.

## Who does what, and why

Two kinds of helpers run beside the main session. **Subagents** run inside the session's own client (Claude Code,
Codex) and are set in `config/agent-pack.json`. **External agents** are other clients started by `scripts/cross_check.py`
for a second opinion and are set in `config/agents.json`.

| Subagent | Job | Claude model | Why that model |
|---|---|---|---|
| `ap-explorer` | find where or how something works; read-only | Haiku | lookups and search need little reasoning, so the cheapest model |
| `ap-docs-sync` | list the docs a diff leaves stale; read-only | Sonnet | mechanical comparison with clear criteria |
| `ap-test-runner` | run tests, find the root cause of a failure | Sonnet | checks and small fixes with a clear pass/fail |
| `ap-reviewer` | review a diff for bugs and weak tests; read-only | Sonnet, effort high | found more real defects than Opus at medium on the maintainer's benchmark, at a lower price |
| `ap-security-reviewer` | security review of a diff that touches auth, input, secrets, migrations or dependencies; read-only | Sonnet, effort high | found as many serious security defects as Opus at medium on the maintainer's benchmark, at a lower price |
| `ap-verifier` | check the findings of check level 4's reviews against the code; read-only | Sonnet, effort medium | refuted more than half of the wrong findings in the maintainer's benchmark and few real ones; high effort was hardly better |
| `ap-task-implementer` | implement one queue task as one commit | Opus | changes code without a person watching each step |

The rule behind the choice is `.agents/rules/subagent-models.md`: the cheapest model that fits. Codex gets the cheaper
`gpt-6.1-terra` for the simple ones (`ap-explorer`, `ap-docs-sync`, `ap-test-runner`), `gpt-6.3-astra` for `ap-reviewer` (medium) and `ap-security-reviewer` (high), and `gpt-6.2-sol` for `ap-task-implementer` and `ap-verifier`. A session may pass a weaker `model` to a typed subagent, never a stronger one unless you
asked; `scripts/agent_model_guard.py` enforces this in Claude Code (`AGENT_PACK_MODEL_GUARD=0` turns it off).

Claude models are family aliases (`opus`, `sonnet`, `haiku`), not pinned IDs: Claude Code resolves each to the newest
model of that family it knows, so a new model arrives with a Claude Code update and no config change. To hold a model on
one machine set `ANTHROPIC_DEFAULT_OPUS_MODEL`, `ANTHROPIC_DEFAULT_SONNET_MODEL` or `ANTHROPIC_DEFAULT_HAIKU_MODEL`; a
project that wants a pinned model for everyone can still write a full ID in `config/agent-pack.json`,
`config/agents.json` or `config/cross-check.json`.

A project adds a role of its own (a database, DevOps or UI reviewer, say) as one more entry under `agents` in
`config/agent-pack.json`: a `description` that says when to use it and what it is not for, `readonly` for a reviewer,
`models`, and the prompt inline (`prompt`) or in a file outside `config/subagents/`, which upgrades replace. Sync then
generates it for every client, and upgrades keep it.

| Step (`config/agents.json`) | Used by | Template chain |
|---|---|---|
| `cross-check.second` (the name is historical) | `/ap-cross-check`, the two sides | Antigravity, then OpenCode, then Claude Code, against Codex, then OpenCode, then Claude Code |
| `parallel.review` | `/ap-parallel`, review of normal and high tier groups | Claude Code's [`/code-review`](cross-check.md#code-review-as-an-agent) (Sonnet, effort xhigh), then the `ap-reviewer` subagent |
| `parallel.review-low` | `/ap-parallel` and `/ap-parallel --queue`, review of low tier groups and tasks; the normal tier's step (`parallel.review`, in queue mode `queue.task-review`) takes over when the file lacks the step, and a project without the file gets the `ap-reviewer` subagent in queue mode | the `ap-reviewer` subagent |
| `parallel.review-fixup` | the review of a fixup (`review --fixup`), on cheaper models (`gpt-6.1-terra`, `gemini-4-hydrogen`); a file without it: `parallel.review-low`, then `queue.task-review` | Codex, then Antigravity, then OpenCode |
| `parallel.review-2` | `/ap-parallel`, second review of the high tier | Codex (`gpt-6.3-astra`, effort high), then Antigravity, then OpenCode |
| `parallel.review-deep` | the first review of check level 4 | `/code-review` (Opus, effort xhigh), then the `ap-reviewer` subagent |
| `queue.task-review` | `/ap-parallel --queue`, review of each normal or high task; check levels 2 and 3 | as `parallel.review` |
| `queue.held-review` | the cross-check the end page offers for a held branch | as `cross-check.second` |

Why Claude Code reviews first: on the maintainer's review benchmark `/code-review` found the most real defects, and the
subagent, which costs less and is wrong less often, more than the external reviewers (user decisions 2027-01-01, #335).
Both are Claude Code's own, so their reviews are marked not independent when Claude Code wrote the code, and they use
Claude's quota. `/code-review` also brings more wrong findings, so check each one against the code. A project that wants another vendor first names it in the step:
`{"agent": "codex", "fallbacks": ["antigravity", "subagent:ap-reviewer"]}`, the chain until
2.19.2. Work that another client wrote (`--author codex`, say) goes, before the subagent, to the external agents of
`parallel.review-2` that did not write it, with its model and effort of that step, since there the subagent would be the author's own.
That step itself (the second review) asks the author's own agent last, after every other agent of its chain.

Why another client gives the second review: a model from another vendor tends to miss other things than the one that wrote the code.
A fallback takes over when the agent before it fails on a reason in `fallback_on` (a usage limit, not installed or not
logged in); OpenCode runs on free models (`auto-free`), so the chain ends with an agent that needs no paid plan. Change
the order or drop an agent in `steps`.

## config/agent-pack.json

| Key | Default | Meaning |
|---|---|---|
| `mcpServers` | `{}` | MCP servers for every client; secrets only as `{"env": "NAME"}` references. A server reaches Antigravity only with `"antigravity": true` |
| `agents` | the seven `ap-*` subagents | shared subagents, generated for Claude Code, Codex, OpenCode and Antigravity |
| `agents` → `description` | required | when the parent should use the subagent; the client shows it when choosing one |
| `agents` → `prompt` / `prompt_file` | one of them | the instructions, inline or from a file |
| `agents` → `readonly` | false | true: Claude Code, OpenCode and Antigravity get no writing tools; Antigravity keeps `run_command` to search, and Codex has no per-agent sandbox (a subagent inherits the parent's), so there it is the prompt only ([details](shared-agent-context.md#sources-and-adapters)) |
| `agents` → `models` | none: the session's model | per client, `claude` and `codex` only: `{"model": ID, "effort": LEVEL}`; Claude effort `low`..`max`, Codex `minimal`..`xhigh`. Antigravity and OpenCode subagents use the session's model |
| `clients` | none | `codex`: keys placed at the top of `.codex/config.toml`; `opencode`: merged into `opencode.json` (`permissions` as `{action, resource, effect}` rules) |
| `invocation` → `auto_commands` | `[]` | shared commands (`config/commands/NAME.md`) the model may start on its own; every other command stays explicit-only: Claude Code and Antigravity `disable-model-invocation: true`, Codex `allow_implicit_invocation: false`, an OpenCode skill deny rule. A name with no command fails the sync, except the name of a command the pack removed (`ap-preflight`): sync passes over it and `bootstrap.py --upgrade` prints a note to delete it, unless the project keeps a command file of that name |
| `skills` → `exclude` | `[]` | pack skills (a folder in `.agents/skills/` or a shared command in `config/commands/`) the project leaves out because it has its own, e.g. `["ap-ui-mockup"]`. Bootstrap (also `--upgrade`) neither copies them nor lists them in the lock, and sync generates no skill, `opencode.json` command or rule for an excluded command; an unchanged copy from an earlier install is removed, an edited one is kept and reported (the project's own then). Unknown names warn on bootstrap; naming a command that `invocation.auto_commands` lists fails the sync. The project's own skill takes another name (a folder of the excluded name counts as a copy left over). `doctor.py` names each excluded skill and warns while a copy is left, or when neither the project nor the pack source of the lock has the name |
| `invocation` → `new_session` | `manual` | who starts the next session with the `new_session` transition (`scripts/new_session.py`, launcher command in `AGENT_PACK_NEW_SESSION`): `manual`, the user from the Resume text (the script refuses); `propose`, the agent asks in one line and runs it with `--confirmed` after the user's yes; `auto`, the agent runs it once the task is finished and nothing is in flight. The pack's own file sets `auto` (user decision 2026-12-11; `propose` before), and a new install copies it, so a new project starts with `auto`; an existing project keeps its own value |
| `manager` → `max_sessions` | 3 | working sessions beside the [manager session](shared-agent-context.md#the-manager-session) (`/ap-manager`); an idle session without a claimed issue takes no slot, except in its first five minutes |
| `manager` → `stop_at_percent` | `{"5h": 85, "7d": 95}` | used percent of Claude Code's five-hour and weekly window from which the manager starts no session and gives out no task; a missing window keeps its default |
| `manager` → `handoff_at_percent` | `{"5h": 95, "7d": 98}` | used percent from which every session, the manager too, writes its handoff and stops; not below `stop_at_percent` |
| `context` → `always_on_warn_percent` | 5 | doctor and `projects` warn when the always-on rules and AGENTS.md take more than this share of the context window |
| `context` → `window_tokens` | 400000 | planning reference in tokens for the handoff hook and doctor's context share; provider limits are separate; `AGENT_PACK_CONTEXT_WINDOW` overrides it |
| `context` → `handoff_at_percent` | `[40, 45]` | prepare and transition marks (160k and 180k at 400k); from the second the agent finishes only the active step and waits for running work; a single mark counts as the second; `AGENT_PACK_HANDOFF_AT` overrides it |
| `context` → `transition` | `new_session`, also when absent and in new pack installs | three modes. `auto_clear` (mode 1): as `clear`, and the Claude Code Stop hook `scripts/auto_clear.py` then types `/clear` and `Continue` itself in the same tmux pane (guards and fallback below); `new_session` (mode 2) follows `invocation.new_session` and the configured launcher; `clear` (mode 3) arms the handoff and asks for interactive `/clear` or OpenCode `/new` at the second mark. `manual` leaves the transition to the user. Codex, OpenCode and Antigravity treat `auto_clear` as `clear`, and with `new_session` get the two reminders without the launcher; `AGENT_PACK_AUTO_CLEAR=0` turns the typing off |
| `context` → `subagent_handoff_at_tokens` | 200000 | tokens in a Claude Code, Codex, OpenCode or Antigravity subagent's own context at which the hook tells it once (OpenCode: on every model request from then on), unless its final commit is already made, to finish the step without committing and end with `STATUS: PARTIAL` and a handoff; `AGENT_PACK_SUBAGENT_HANDOFF_AT` overrides it |
| `sessions` → `same_folder` | `block` | a second live Claude Code, Codex or OpenCode session that edits, or changes with git, the checkout or worktree another one holds: `block` refuses and gives the command for a worktree of its own, `warn` only says so, `off` ([shared context](shared-agent-context.md#parallel-sessions)) |
| `sessions` → `same_file` | `warn` | a file another worktree of the repository changed too: `warn` names it once before the edit or the commit (in OpenCode with the tool's result), `off` |
| `sessions` → `idle_minutes` | 30 | minutes without a change after which a live session loses a folder that has no uncommitted changes (to another session, and to `tidy.py` and `worktrees.py --gc` when the worktree is merged and pushed); an OpenCode or Codex app-server session counts as ended then, also with uncommitted changes |
| `sessions` → `recent_days` | 3 | a file changed in another worktree longer ago is not named; the file's modification time on disk decides, so a deleted file is always named |
| `sessions` → `ignore_paths` | `[]` | globs of files never named, such as a changelog that every branch adds a line to |
| `sessions` → `claim_from_branch` | `true` | an edit on a branch whose name starts with an issue number (`fix/123-title`) claims that issue |
| `sessions` → `claim_hours` | 24 | hours without an edit or a commit on its branch after which the claim of an issue ends |
| `sessions` → `transfer_answer_minutes` | 30 | minutes the holder of an issue has to answer a `transfer-request`; after that the requester is told to ask the user with both reasons, and nothing is granted by itself |
| `sessions` → `cards_command` | `""` | a shell command that prints the cards of the live sessions as JSON, for a project with a register of its own ([format](#the-cards-of-a-projects-own-register)); empty: the pack's own claims and plans ([shared context](shared-agent-context.md#parallel-sessions)) |

### The cards of a project's own register

`sessions.cards_command` runs with `sh -c` in the top folder of the session's checkout, at the start of a Claude Code session and at
each user message, so it must be quick and must not write. It has 3 seconds, exits 0 and prints one JSON list, `[]` when no
session runs:

```json
[{"session": "5f0c", "client": "Claude Code", "pid": 4242, "start": "8812345", "branch": "feat/123-title", "at": 1798650000,
  "now": [{"number": 123, "title": "title"}], "next": [130, 131], "done": [122]}]
```

| Field | Content |
|-------|---------|
| `session` | a text that stays the same while the session lives; needed when there is no `pid`. A Claude Code session ID changes with `/clear`, so give the `pid` too |
| `client`, `branch` | texts for the card, optional |
| `pid`, `start` | optional: the process of the session and when it began, as field 22 of `/proc/PID/stat` or, without `/proc`, as `ps -o lstart=` prints it. A card whose process ended is left out; without a `pid` the command itself leaves out ended sessions |
| `at` | optional: the time of the last change, in seconds since 1970 |
| `now`, `next`, `done` | lists of issues, each a number or an object with `number` and `title`; `done` newest first; a missing list is empty |

`null` counts as a missing field.

The session that asks is left out by its `pid`, or by a `session` equal to its Claude Code session ID. Another type in one of these
fields makes the whole output invalid, and the text falls back to the pack's own; unknown fields are ignored.

### Context handoff tuning

A new install copies the pack's own config, whose `context` is `{"window_tokens": 400000, "handoff_at_percent": [40, 45], "transition": "new_session"}`: the next session starts from the handoff, by the agent when `invocation.new_session` allows it and `AGENT_PACK_NEW_SESSION` names a launcher, else by the user from the Resume text. With `new_session` the main sessions of Codex, OpenCode and Antigravity get the reminders at the two marks too, with no launcher and no reset command (`scripts/new_session.py` starts and closes Claude Code sessions only): at the first, once the task is finished, update the handoff and give the user its Resume text; at the second, finish the active step, update the handoff and end with that Resume text, from which the user starts the next session. The clear workflow is a choice per project: with `"transition": "auto_clear"` Claude Code in tmux clears and continues by itself, elsewhere it works as `"clear"` (below). Existing projects retain their project-owned `config/agent-pack.json` and `.claude/settings.json`, with one exception in behavior (user decision 2026-12-30): after the upgrade the main sessions of Codex, OpenCode and Antigravity get the two reminders above, also in a project that never set `context.transition`; `manual` or `AGENT_PACK_CONTEXT_WATCH=0` silences them. To opt in to the clear workflow, set that field and merge the two `clear` matcher hooks and the Stop hook of `scripts/auto_clear.py` in the pack's `.claude/settings.json` (without the Stop hook, arming reports the manual `/clear` and `Continue`). A prior environment override still takes precedence. The subagent threshold is separate and remains 200k tokens by default.

With `"transition": "clear"` or `"auto_clear"` (arming refuses any other transition): at the first mark, prepare the handoff without interrupting the task. At the second, finish the active step, check that background work is idle, and arm the exact handoff. For Claude Code, run `/clear` and send `Continue` (with `auto_clear` in tmux the pack types both, see below); the clear hooks relay Resume in the same process and worktree. For Codex CLI and Antigravity CLI, run `/clear`. For OpenCode 2.4.4+, run `/new` in the same worktree. In these three clients, send the printed `Continue AP-…` phrase as the first prompt. It selects a single prepared handoff in the same Git worktree and client, including when several sessions run in parallel. In Codex approve the updated project hook in `/hooks`.

With `"transition": "auto_clear"` (Claude Code in tmux) nobody types: after the agent arms the handoff it ends its turn, and the Stop hook starts a detached sender that checks again that no work is in flight, types `/clear` (it sends Enter only when the prompt still shows exactly that text after a last check of the foreground process; otherwise it sends nothing more, erases nothing and leaves the text in the prompt with a tmux message), waits at most 60 seconds until the SessionStart clear hook has loaded the handoff (it writes an ack file `<marker>.loaded` after returning the context; a marker that just vanishes counts as a failure), then types `Continue` the same way. Claude Code has no hook output that clears the context or submits a prompt (hooks reference, 2026-12-22), so the sender uses `tmux send-keys`. It refuses, with one line in the session or in the tmux status line and the manual workflow left, when `AGENT_PACK_AUTO_CLEAR=0`, when `TMUX` or `TMUX_PANE` is not set, when the pane does not run this Claude Code process as the terminal's foreground process group, when the turn still runs or the prompt line is not empty or not recognised (a `❯` prompt line is expected; anything after it, a pipe or blanks included, is your input; it waits up to 20 seconds for that before typing anything; a key you type in the fraction of a second between its last look at the screen and Enter can still mix into the line), when the marker is older than 30 minutes (checked again, with a 60 second margin, before `/clear`), when a message came after the handoff was armed (read from the transcript and checked again right before Enter, since `/clear` would drop that turn; arm the handoff again; the notification of a finished background task does not count), or when work is in flight (the hook then runs again at the next turn end). The pack's `.claude/settings.json` carries the Stop hook; an existing project that sets `auto_clear` adds it (until it does, arming reports the manual `/clear` and `Continue`) (the upgrade's MANUAL MERGE list names it). The three modes are per project: a project that sets nothing keeps its current behavior, and `invocation.new_session` keeps working for `new_session`.

The marker expires after 30 minutes. Re-arm if the saved file changes or if a reset or hook fails. The manual fallback is `python3 -B scripts/sessions.py resume <file>`. With a single configured mark, every transition asks for the handoff at that mark. Other main-session transitions and the headless review and cross-check workflows keep their existing behavior.

The watch uses the last recorded request's fresh input, cache reads, cache writes and output tokens. Use `/ap-usage` to compare per-request context bands and account for cache rebuilding, then compare end-to-end spend and quality on completed tasks before tuning this reference or the percentages. Treat provider quota and cumulative token spend as separate measurements.

### Statusline (opt-in)

`scripts/statusline.py` is a Claude Code statusline that shows context use against the `handoff_at_percent` marks (`AGENT_PACK_HANDOFF_AT` counts too) and the prompt-cache state, for example `ctx 37% (handoff 40) · cache 1h warm, 42m left · hit 91%`. Green below the first mark, yellow from it, red from the second. The cache part needs Claude Code 2.1.251 or later and is left out before that. Nothing installs it; add it to `.claude/settings.local.json` (or `.claude/settings.json`) yourself:

```json
{"statusLine": {"type": "command", "command": "python3 \"${CLAUDE_PROJECT_DIR}/scripts/statusline.py\""}}
```

## config/agents.json

| Key | Default | Meaning |
|---|---|---|
| `clients` | Claude `opus`, Codex `gpt-6.2-sol`, Antigravity `gemini-4-neon`, all `medium`; OpenCode `auto-free` | `model` and `effort` of each client when the pack starts it as an external agent (cross-check, reviews) |
| `fallback_on` | `limit`, `not_ready`, `auth`, `model`, `timeout` | which failures of an agent hand its side (or a review) to the next fallback; any other error stops the run, but a failed `code-review` always hands over |
| `weak` | `opencode:auto-free` (also when the key is missing) | `client` or `client:model` entries whose review is marked `weak fallback` in its output file, on stdout and in the PR comment line; it still counts. `[]` marks none |
| `steps` | the eight steps above | `{"sides": [{"agent": A, "fallbacks": [B]}, {"agent": C, "fallbacks": [D]}]}` (a cross-check of any two different agents of `claude`, `codex`, `antigravity`, `opencode`, each side with its own fallbacks; `review` refuses it), `{"agent": A, "fallbacks": [B, C]}` (A against Claude Code, or one review agent; a step that `review` runs also takes `code-review`, Claude Code's `/code-review` started headless, whose `clients` section must name a model and an effort; [how](cross-check.md#code-review-as-an-agent)) or `{"inherit": "other step"}`; `subagent:NAME` or `skill:NAME` (a skill the session runs itself, such as `skill:code-review`; [how](cross-check.md#a-skill-at-the-end-of-a-chain)) may end a review chain; no default step names a skill. A step of the first two forms may add `"clients": {CLIENT: {"model", "effort"}}`, which overrides the top-level `clients` for that step only (the template does it for every review step but `parallel.review-low`) |

Without this file the steps use `second` and `fallback` of `config/cross-check.json`.

## config/cross-check.json

| Key | Default | Meaning |
|---|---|---|
| `rounds` | 2 | cross rounds after the independent round 0 |
| `reuse_sessions` | true | each agent continues its own session between rounds (fewer tokens) |
| `review_package` | `{"enabled": false, "max_chars": 60000}` | `enabled`: a `review` with `--base` or `--since` gets the changed files, matching scoped rules, callers and diff in its prompt ([cross-check](cross-check.md#review-package)); `max_chars`: what goes over it is named instead |
| `reports_dir` | `reports/cross-check` | run folders; only `final-result.md` belongs in Git |
| `worktrees_dir` | null: next to the project, for a worktree inside another checkout of the repository next to that checkout | where each run's read-only worktree goes |
| `language` | null: English | language of the run's files |
| `timeout_seconds` | 3600 | longest run of one agent in one round |
| `max_limit_wait_seconds` | 7200 | longest total wait for usage limits to reset |
| `limit_waits` | 5 | how often one agent run may wait for a usage limit before it fails |
| `limit_wait_seconds` | 1800 | how long it waits when the client does not say when the limit resets |
| `max_budget_usd` | 10 | dollar cap per Claude Code round (null: no cap) |
| `second`, `fallback` | `codex`, null | read only without `config/agents.json` |
| `claude`, `codex`, `antigravity` | `{"model", "effort"}` | models when `config/agents.json` has no `clients` section for them |
| `extra_read_dirs` | `[]` | project folders Claude Code may also read (a virtual environment) |
| `env_allowlist` | `PATH`, `HOME`, locale, XDG, `CODEX_HOME`, `CLAUDE_CONFIG_DIR`, `SSL_CERT_FILE` | the only environment variables passed to the external clients, so secrets in your shell do not reach them |

## config/parallel.json

Each key is described in `config/commands/ap-parallel/queue.md`, section 7.1.

| Key | Default | Meaning |
|---|---|---|
| `risky` (`paths`, `keywords`) | migrations, SQL, CI, Docker, deploy; security words | a matching task is RISKY: built on a held branch, never pushed until your cross-check; `queue_state.py classify --tasks FILE` prints the match per task before the plan |
| `max_lines` | 6 | lines (worktrees) that run at once |
| `max_task_starts`, `max_fixup_rounds` | 3, 2 | after that a task becomes `needs_decision` instead of looping |
| `budget` (`task_tokens`, `run_tokens`) | null, null (off) | new tokens (fresh input, cache writes, output) of the recorded agent runs of a task or of the whole run; reached: claim is refused and the task is `needs_decision`, and `release --status running` out of `needs_decision` is refused until the budget is raised; no recorded usage: not enforced. A task that fails the same way twice in a row (`release --error` / `--failing-test`) stops the same way |
| `autostart` | `clear-and-held` | what starts without asking after the approval (`clear`, `off`) |
| `fill_slots` | true | open a new line for a waiting independent task when a slot is free |
| `review_each_task` | true | review every task commit by its risk tier, as `review_tiers` says (low: one review on `parallel.review-low`; false: no task is reviewed) |
| `review_routing` | true | the reviewer's findings route themselves (fixup, note, question) |
| `push` | `hold` | `hold` pushes nothing; `backup` pushes the clear branch; `pr` opens a PR when a line is done |
| `pr_base` | null: the starting branch | base of PRs and compare links |
| `worktrees_dir` | null: `../<project>-q-<line>` | where line worktrees go |
| `test_lock` | null | command prefix for tests that use one shared database, port or service |
| `line_setup`, `line_teardown`, `line_env` | null, null, `{}` | give each line its own test resource and its environment |
| `checks` | `[]` | commands every task runs before its commit (linter, type checker) |
| `prechecks` | `[]` | fast read-only checks after each commit, by paths or keywords |
| `red_green` (`command`, `tests`, `timeout_seconds`, `require_red`) | `command` null (off), `test_*.py`, `*_test.py`, `*.test.*`, `*.spec.*` at any depth, 600, false | `queue_state.py verify` runs the changed test files on the base and on the branch; [below](#red-green-check) |
| `constraints` | `[]` | free-text rules every task brief carries |
| `cross_check_command` | `/ap-cross-check --ref {branch} --step queue.held-review` | the line the end page gives for a held branch |
| `wait_poll_minutes` | 3 | how often a waiting task's event is checked |
| `max_groups_per_wave` | 3 | groups at once in the default mode (without `--queue`); also the most subagents a session starts for separate tasks by the rule `parallel-work` |
| `tier_models` (`low`, `normal`, `high`, `fixup`) | `sonnet`, `sonnet`, `opus`, `sonnet` | the model of the agent that implements a task or group of that tier, and of a fixup with concrete findings; a tier left out takes its default |
| `review_tiers` (`low`, `normal`, `high`; each `level`, `group`, `queue`, `subagent_model`) | `low`: 1, `parallel.review-low` in both modes, `sonnet`; `normal`: 2, `parallel.review` (group) and `queue.task-review` (queue), `sonnet`; `high`: 3, the normal tier's step and then `parallel.review-2`, null | what `cross_check.py review --tier T --mode group\|queue` and `check --review --tier` run for a task or group of that tier: the check level of `config/check-levels.json`, the steps of `config/agents.json` in each mode (the first is the review, each further one a review by another agent) and the model of the subagent that reviews when no external agent does (null: its own); a tier or a key left out takes its default; a queue task needs as many different reviewers recorded (`record-review`, the publication check) as its tier had `queue` steps when the queue was initialized; see [cross-check](cross-check.md#a-review-tier-of-ap-parallel) |
| `stale_hours` | 2 | `queue_state.py summary` marks a running or reviewing task unchanged this long as `[stale]`; 0: off |
| `keep_days_done`, `keep_days_stale` | 7, 30 | retention of this project’s old run folders; explicit cleanup options override it |

### Red-green check

With a `red_green.command`, `queue_state.py verify` (plain, `--json`, `--record`) takes the files added or modified between the base and the branch that match `tests` (deleted files are ignored) and runs the command twice, each time in a temporary detached worktree that it removes afterwards: on the branch, and on the base with the branch's versions of those files checked out over it.

```json
{"red_green": {"command": "python3 -B -m pytest -q -p no:cacheprovider {tests}"}}
```

| Status | Meaning | `verify` |
|---|---|---|
| `red_green` | failed on the base, passed on the branch | passes |
| `not_green` | fails on the branch | problem, exit 1 |
| `not_red` | passes on the base too: the tests may prove nothing, or cover behaviour that already worked | printed and recorded; exit 1 with `require_red: true` |
| `no_tests` | no changed file matches `tests` | passes |
| `unknown` | timeout, the worktree or the command could not start (exit 75, 126, 127), or the base is not an ancestor | printed; no problem by itself, never a pass |

- `{tests}` becomes the shell-quoted paths; do not quote it again. A command without `{tests}` is refused: it would report a result for test files it never ran.
- The worktrees hold committed files only: a command that needs installed packages or other untracked files must set them up itself. Every other non-zero exit on the base counts as red, so make a setup step that fails exit 75, or its failure on the base reads as `red_green`: `(npm ci || exit 75) && npx vitest run {tests}`.
- The command must stop what it starts: only a timeout kills its process group, so a server left by the run on the branch could answer the run on the base.
- The command gets the session's environment, not `line_env`; when the tests use a shared database, port or service, put the lock in the command. Exit 75 (the lock stayed busy) reads as `unknown`.
- `timeout_seconds` applies to each run. Give the call that runs `verify` that much time or run it in the background: a killed `verify` leaves its temporary worktree (`git worktree remove --force <path>`).
- The settings are those of the checkout `verify` runs in (`--repo`), not of the worker's worktree.
- Granularity is the file, not the test function: a file is red when the command fails on it on the base for any reason. A test that needs a helper the branch also adds or changes (`conftest.py`, a fixture module) fails there only because the helper is missing; add such files' globs to `tests`, and they are then checked out over the base and passed in `{tests}` too.
- The default `**/*.test.*` also matches a snapshot such as `__snapshots__/a.test.ts.snap`: a branch that changes only the snapshot hands the runner a file it cannot run (`not_green`). Narrow `tests` to your test files' extensions (`**/*.test.ts`) when the project keeps snapshots.

`--json` and `--record` carry `red_green: {"status", "tests", "base_exit", "head_exit"}`.

### Example: a project with Postgres and pytest

All test isolation settings are off by default, since the pack cannot know a project's resources. For a project whose tests use one local Postgres (such as a FastAPI app with Alembic), the settings below give each line its own database, let only the tests that still share a resource take the lock, and check every task with ruff and mypy. Replace `myapp`, the database user and the paths with the project's own; the test configuration must read the database name from `POSTGRES_DB`.

```json
{
  "test_lock": "flock -w 600 -E 75 \"$(git rev-parse --git-common-dir)/myapp-tests.lock\"",
  "line_setup": "createdb -h localhost -U postgres myapp_test_{line_id}",
  "line_teardown": "dropdb --if-exists -h localhost -U postgres myapp_test_{line_id}",
  "line_env": {"POSTGRES_DB": "myapp_test_{line_id}"},
  "checks": ["uv run ruff check .", "uv run mypy app"],
  "prechecks": [
    {"paths": ["**/alembic/versions/*.py"], "command": "uv run alembic check", "timeout_seconds": 60,
     "note": "models and migrations agree"}
  ]
}
```

Merge these keys into the project's `config/parallel.json`; `python3 -B scripts/queue_state.py validate-config` checks the result. A line whose `createdb` fails runs its tests under `test_lock` instead.

## config/ci-checks.json

| Key | Default | Meaning |
|---|---|---|
| `pr_base` | null: `pr_base` of `config/parallel.json` | the branch PRs and `preflight.py --conflicts` compare against |
| `workflow` | null | the CI workflow file whose commands the checks should match; doctor warns on a difference |
| `checks` | `[]` | `{name, command, install, paths, timeout_seconds}`; `python3 -B scripts/preflight.py` runs them, only those whose `paths` (globs) match the change |
| `timeout_seconds` | 900 | longest run of each `install` step and `command` of a check that does not set its own |
| `review_before_merge` | not set: off (the pack and new projects: `code`) | `code`, `all` or `off`: before the push, `preflight.py --review-needed [--base BRANCH]` (this checkout's HEAD against `origin/<pr_base>` or the named base, fetched; it prints the merge base and head) and before the merge `--review-needed <PR>` (the PR's base and head) say whether the branch gets an external review (`cross_check.py review --level N`, on the steps of the chosen check level, step 7a of the ap-docs-sync-before-push skill); `code` skips a branch that changes only documentation (`docs/**`, `llm-wiki/**`, top-level `*.md` other than AGENTS.md, CLAUDE.md and GEMINI.md). The review runs before the push, so its fixups are pushed with the branch and CI runs once; a blocking or fix-before-deploy finding blocks the push, or the merge, until fixed. Read from the project's own file as the PR's base branch has it (without a PR number `origin/<pr_base>`, or the branch `--base` names): a branch cannot turn off its own review, a change applies after it merges, and the pack template's value does not turn it on in an existing project. A review by the author's own client (no independent one answered) counts, marked `not independent`. An explicit `null` counts as not set |
| `no_runner_wait_minutes` | `{}` | check-name prefix → minutes: `preflight.py --check-pr` stops counting such a check as not green when GitHub cancelled it or it is still queued that many minutes after it was queued (a hosted runner that never came); a started one blocks until it ends, and one that failed still blocks. The pack sets `{}`: since 2026-12-11 its macOS job no longer runs on pull requests, only on workflow_dispatch before a release |

`python3 -B scripts/preflight.py` runs the checks from the current worktree (`--path FILE` for path-scoped ones), prints a `PASS` / `FAIL` / `SKIP` line per check and stamps the worktree's Git tree SHA into `.git/agent-pack-preflight.json`; `--status` says whether that result is still fresh (0 fresh PASS, 1 fresh FAIL, 2 stale, all-skipped or not run; `--require-full` rejects a partial `--path` PASS with exit 2). `command` and each `install` step run through the shell in the worktree; a step that runs longer than its `timeout_seconds` fails as timed out, with its whole process group killed. The gate that calls it before a push and a merge is the `ap-docs-sync-before-push` skill (steps 5, 7, 7a and 8).

Trust: these commands run with your rights, as the project's CI would. In a repository you did not write, read `config/ci-checks.json` (and a diff that changes it) before running `preflight.py`.

Optional code-size budget: `scripts/size_budget.py --max-lines N` counts lines added minus removed between the merge base and HEAD (`--base`, default `pr_base`, else the remote default branch, else `main`), leaving out tests (`test_*.py`, `*_test.*`, `*.spec.*`, `*.test.*` by file name; any `tests` or `__tests__` directory), docs (top-level `docs/` and `*.md`), lockfiles, the adapters `sync_agents.py` generates (its fixed files and generated agent and skill files; a project's own files under `.codex/` and the agent folders count) and binary files, plus any `--exclude GLOB` (repeatable; matched against the whole path, where `*` also crosses `/`). A failing git command (such as a missing object) exits 2 with git's error instead of counting 0 lines. Above N it exits 1 unless a commit of the branch has the trailer `Size-Budget: <reason>` (exit 0, the reason is printed). It is off until a project adds it to `checks`, for example `{"name": "size-budget", "command": "python3 -B scripts/size_budget.py --max-lines 400"}`; the pack's own file does not.

## config/tracker.json

| Key | Default | Meaning |
|---|---|---|
| `kind` | `auto` | `auto` (from the origin URL), `github`, `gitlab` or `none` |
| `create` | `ask` | `ask`: handoffs propose issues and create them on your yes; `never`: propose none |
| `archive_after_days` | `7` | `sessions.py archive` (and the `archive-handoffs` step of `/ap-day end`) moves a handoff to `sessions/archive/` when the date in its file name is more than this many days before today (a whole number; `0`: no age rule, only a continued handoff or one whose issues are all closed moves). Its Open and Unverified items leave `/ap-whats-left` with it; the dry-run line counts those that name no issue. An archived handoff is still found by `search_index.py find` and `sessions.py --memory`. Nothing moves without `--apply` |
| `archive_keep_newest` | `15` | the newest handoffs that never move, whatever their age and by any rule of `sessions.py archive` (a whole number; `0`: none is kept for that) |
| `projects` | none | GitHub projects whose fields `scripts/search_index.py` stores, as a list of `{"owner": NAME, "number": N}`; none: no project fields are stored. Needs a token with `read:project` (`gh auth refresh -s read:project`); without it the fields already stored stay and the footer says so. A changed list clears the stored fields |
| `sync_interval_seconds` | `60` | `find`, `related`, `dupes` and `tasks` sync the tracker at most this often (`0`: every query); `index` always syncs |
| `fields_interval_seconds` | `600` | the open-issue check and the project fields are read at most this often (`0`: on every sync); `index` always reads them, and one that failed is read again on the next sync. A board read costs about 1 GraphQL point per 100 items |
| `stale_days` | `7` | `search_index.py whats-left` (and so `/ap-whats-left`) calls work stale when its board Status is `In progress`, no live claim holds it (`session_guard.py`, or `claims_command`) and it has had no update for this many days (a whole number, `0`: every unclaimed one) |
| `claims_command` | none | a shell command whose stdout is JSON: a list of claimed issue numbers, or objects with `number` and `alive`; when set, `search_index.py whats-left` takes the live claims from it instead of `session_guard.py` (for a project that claims issues elsewhere, such as on a board). A failing command or other output: "claims not read" |
| `queue_label` | none | the label `sessions.py decide N --action label` adds (and `/ap-one-by-one` uses for a queued issue) when no `--text` names one; no default, so the pack never invents a label name. A `decide` write the tracker cannot take (network, rate limit) waits in the search index's outbox, exit 3 (`sessions.py outbox`) |
| `waiting_prefix` | `waiting:` | label prefix that `search_index.py tasks --waiting WHO` matches (`waiting:user`, `waiting:ci`) |
| `env_prefix` | `env:` | label prefix that `search_index.py tasks --env NAME` matches (`env:staging`) |
| `day` | start: `sync`, `whats-left`, `dupes`, `stale-claims`, `worktrees`, `models`; end: `outbox`, `worktrees --clean`, `archive-handoffs`, `handoff` | `/ap-day` (`scripts/day.py start\|end`): an object with the lists `start` and `end`, each replacing the default of that mode. An item is a built-in step name with its flag (as listed) or `{"name": "x", "command": ["prog", "arg"]}`, a project's own command (argv list, run in the project root, no shell; exit 0 is OK, else WARN with its last output line). `worktrees --clean` and `archive-handoffs` only dry-run (a SKIP line listing every item and a short ID of the list) until `--only STEP --yes --expect ID` with the ID the user saw; `--yes` without `--only` naming one such step exits 2, and a missing or different ID changes nothing and prints the list as it is now. `outbox` is a WARN while a write is held for the user. `models` only reports pinned Claude IDs behind the newest of their family (Models API with `ANTHROPIC_API_KEY`, else the public overview page); it changes no config. An invalid value exits 2 |

## config/usage.json

External cross-check attempt records retain client session provenance. The daily ledger uses native token totals within the attempt’s time window when available and runner totals otherwise. One-shot reviews retain their dedicated ledger records. Earlier runner records without provenance are excluded from this fallback to avoid duplicate counts.

One record per agent run (external review, cross-check round, Claude Code subagent), written by `scripts/run_usage.py`;
see [shared context](shared-agent-context.md). Doctor warns about an invalid file.

| Key | Default | Meaning |
|---|---|---|
| `records` | true | false: no usage records at all |
| `subagents` | true | false: none for Claude Code subagents (the SubagentStop hook then writes nothing) |
| `large_output_chars` | 20000 | a tool output above this many characters counts as large |
| `prices` | `opus` 4 / 20 / 0.2, `sonnet` 2 / 10 / 0.1, `haiku` 0.5 / 2.5 / 0.05 (Haiku 5.5 above 100,000 prompt tokens; shorter prompts cost a fifth, so the ledger gives an upper bound) | list prices in dollars per 1M tokens (`input`, `output`, `cache_read`) that `scripts/usage_ledger.py` counts with; a family left out keeps its default, another family is refused (the ledger counts an unknown model as `opus`). A change applies to the days added after it |
| `input_sources` | `diff`, `rules`, `tests`, `search`, `code` | source name to regular expressions; a tool call (its shell command, or `read PATH`) belongs to the first source with a match, in the file's order, else to `other`; a command that does several things counts whole under that one; naming this key replaces the whole list. The names `diff`, `search` and `tests` are special: their calls are never counted as repeated reads |

For an observational baseline, run `python3 -B scripts/run_usage.py baseline --days 30`. It groups recorded runs by role,
client, model and check level, reports known counts and subtotals (null for wholly missing measurements), and lists
comparisons only when the exact start, head and check level are recorded, with answered-run and answered-variant counts
so failed attempts cannot be mistaken for successful comparisons. These totals overlap the daily usage ledger.
Record adjudicated findings with `run_usage.py findings RUN --file FILE`, where FILE is a JSON list of objects, all of
one of two shapes. The file replaces the run’s earlier finding list. Use stable finding IDs within a review or
cross-check and explicitly adjudicate duplicates.

| Field | Shape | Meaning |
|---|---|---|
| `id` | both | unique in the file |
| `status` | both | `fixed`, `accepted`, `rejected`, `duplicate` (repeats another finding of the same review), `open`, or `escaped` (a defect the review missed) |
| `reference` | both | `file:line`, the fixing commit, an issue or a decision |
| `defect` | with verdicts | the defect in a short text |
| `verdict` | with verdicts | `REAL`, `WRONG` or `UNSURE`, as in the [review benchmark](review-benchmark.md) |
| `weight` | with verdicts | `HIGH`, `MEDIUM` or `LOW`; required for `REAL` |
| `defect_id` | with verdicts, optional | the same text in the files of two runs that reviewed the same range marks the same defect; once per file, except for a `duplicate` |

The shape with verdicts is the one to use ([how to fill it](cross-check.md#record-what-became-of-each-finding)); the
short one, exactly `id`, `status` and `reference`, is still accepted. A `REAL` finding cannot be `rejected`, and a `WRONG`
one is `rejected` or `duplicate`; `UNSURE` goes with every status. With verdicts, a run's confirmed count is its `REAL`
findings and its rejected count its `WRONG` ones, `duplicate` and `escaped` left out, so `outcome` is needed only to add
`--fixups`: it still takes both counts and refuses numbers that disagree with the record. A stored list that `findings`
would refuse (the usage file edited by hand) counts as not recorded. An empty list (`[]`) records a review without findings:
0 confirmed, 0 rejected. Runs with the short shape or without a file keep the counts `outcome` gave them.

`run_usage.py reviews [--days N]` (default 30) counts the findings with verdicts per reviewer (client or subagent), model
and effort, in the columns of the benchmark; see [how to read it](review-benchmark.md#the-daily-reviews-beside-it).
The baseline counts adjudicated statuses and reports known fixup and round data, including newly
confirmed IDs among the adjudicated cross-check attempts in each round, using earlier recorded rounds even outside the report period; historical missing data remains unknown. Review records also capture
package length and exact range, and launch attempts indicate retries. Compare matched ranges with identical instructions
and settings before changing models or review levels; escaped defects need independently verified follow-up evidence.

## config/check-levels.json

`review_coverage.py suggest` offers a numeric risk floor from changed paths and `config/parallel.json` risky paths and keywords, using this project’s configured check definition. The coordinator selects or elevates the level for semantic risk.

One level is chosen per change and levels do not add up; [cross-check](cross-check.md#check-levels) says how.
`python3 -B scripts/check_levels.py` prints them as they apply here. A project's file may name only the levels and keys
it changes; a level whose `check` it changes takes no other run settings (`steps`, `subagent_model`, `effort`,
`rounds`, `needs_reason`, `verifier`) from the template. Doctor warns about an invalid file.

| Key | Default | Meaning |
|---|---|---|
| `wait_minutes` | 30 | how long an agent waits for the answer on a level the user decides, before it takes level 4 |
| `levels` | `0` none; `1` to `4` review; `5` cross-check | the six levels by number; no others |
| `check` | | `none`, `review` (`cross_check.py review --level N`) or `cross-check` (`cross_check.py start --level N`) |
| `for` | | which changes take the level, in words, for the agent that chooses |
| `steps` | `1` `parallel.review-low`; `2` `queue.task-review`; `3` `queue.task-review` and `parallel.review-2`; `4` `parallel.review-deep` and `parallel.review-2`; `5` `cross-check.second` | steps of `config/agents.json`: a review runs each, by different agents; a cross-check takes one |
| `subagent_model` | `1` `sonnet`, else null | the model of the `ap-reviewer` subagent when no external agent answers; null: its own |
| `effort` | null | `low`, `medium`, `high` or `xhigh`: the effort of the step's clients for a run with this level (`review --level N`, `start --level N`; `--effort` of `start` wins, for a named OpenCode model too), in place of the one in `config/agents.json`, and of the subagent or skill that reviews when none answers; null: as configured. OpenCode's `auto-free` takes none (a note says so); a usage record carries the effort that ran, but a review by a skill of the session has no record |
| `rounds` | `5` 2, else 0 | cross-check rounds after round 0 |
| `needs_reason` | `4` true, else false | the command refuses the level without `--reason`; an `/ap-parallel` review whose tier names such a level, or one whose `check` is no review, then runs on its step without the level |
| `verifier` | `4` `ap-verifier`, else null | the subagent that checks the findings of the level's reviews against the code, as advice; only on a level whose `check` is `review`. `cross_check.py review --level N` prints when and how to run it |
| `guard_mutation` | `3`, `4`, `5` true, else false | true: the review prompt (`review --level N`) and every round prompt of a cross-check (`start --level N`) and a fixup's review with an explicit level (`review --fixup --level N`, also a continued session) ask the reviewer to list each guard the diff adds and name the test that would fail without it, by reading only; a guard with no such test is a finding with a proposed test. `/code-review` gets no prompt: the session makes the check |
| `decides` | `5` `user`, else `agent` | who chooses the level |
| `merge` | `5` `user`, else `project` | `user`: the merge always waits for the user; `project`: the project's rules |
| `fixup` | `step` `parallel.review-fixup`, `subagent_model` `sonnet`, `effort` null, `max_rounds` 2, `same_reviewer` false | the review of a fixup's own diff (`review --fixup --since <reviewed head>`) at every level, at its own `effort` (as above; never the level's); after `max_rounds` of them per change the user decides |
| `same_reviewer` | false | true: reviews with `--level` or `--fixup` save the reviewer's session, and `--continue <the earlier --output>` reviews the fixup in it, with that review's model and effort; it knows the change already, but each step carries its whole earlier context. A session that cannot go on gives way to a new one on the fixup's step |

## config/review-benchmark.json

Read only by `scripts/review_bench.py`, which a person starts; see [review benchmark](review-benchmark.md). Doctor warns
about an invalid file.

| Key | Default | Meaning |
|---|---|---|
| `dir` | `reports/review-benchmark` | the project's folder of the benchmark: `verdicts.txt`, `results.csv`, its README and judge rules; relative to the project root |
| `changes` | `[]` | the fixed merged changes every run reviews, each `{"base": "<commit>", "commit": "<commit>"}` |
| `project` | `""` | one line that says what the repository is, for the review request and the judges |
| `decisions` | `[]` | files a judge treats as documented decisions |
| `integration_branch` | null | the branch of `origin` against which the judges mark a defect `STILL OPEN`; null: no such rule |
| `hide_names` | `[]` | further words `blind` replaces with "reviewer", besides the built-in client and model names |
| `timeout_seconds` | 2400 | the time limit of one review |
| `codex_model` | null | the model of a `codex:NAME` review; null: the model of the agent's definition, without one the `codex` model of `config/agents.json` |
| `usage_cap_percent` | 80 | `run` starts no review when a usage window of its client (five hours or a week, as [`usage_windows.py`](shared-agent-context.md#usage-windows) reads it) is used to this percent or more, or cannot be read; `--over-cap` starts it all the same, null never asks |

## config/guard.json

`scripts/irreversible_guard.py` runs before every shell command (Claude Code `Bash`, Codex `Bash`, OpenCode `shell`,
Antigravity `run_command`) and holds a command that matches one of these classes for a person: Claude Code asks
(`ask`, which reaches the prompt under allow rules), Antigravity asks every time (`force_ask`), and Codex, OpenCode
and Claude Code in auto mode, where a hook cannot ask, refuse it with a reason that tells the agent to hand the
command to the user. In auto mode a hook's `ask` goes to the auto mode classifier, not to a person: observed live in
Claude Code 2.1.352 (2026-12-22), where `git push --dry-run origin HEAD:main` ran with no prompt, so the guard reads
`permission_mode` from the event and refuses there. Everything else passes without a word. A project's file may name only the keys it changes; a key it leaves out
takes the value of `templates/guard.json`. An invalid file counts as absent, with one stderr line, and doctor warns
about it. Wrappers (`sudo -u x`, `env -i`, `nice -n 10`, `command --`), `sh -c` strings, `docker exec` and
`kubectl exec ... --` commands, redirections and comment lines are read through; variables, `eval` of built strings
and SQL read from a file are not. `scripts/test_guard_vectors.json` holds the probe commands of the guard's reviews
(command, expected classes, source); `scripts/test_irreversible_guard.py` runs every one, so a new bypass found in a
review becomes a vector there.

| Key | Default | Meaning |
|---|---|---|
| `push_to_default_branch` | true | hold `git push` to a branch of `default_branches` or the remote's HEAD branch, and a push without a refspec from such a branch, `--all`, `--mirror`, `:` (matching) and a wildcard refspec; `--repo` names the remote |
| `default_branches` | `main`, `master` | the branches a push to which is held, besides the remote's HEAD |
| `force_push` | true | hold `git push --force`, `-f` and `+refspec`; `--force-with-lease` to another branch passes |
| `publish` | `npm publish`, `pnpm publish`, `yarn publish`, `twine upload`, `uv publish`, `gh release create`, `gh release upload`, `gh release edit`, `gh release delete`, `cargo publish` | commands held as publish: the program, then the other words as its leading subcommand words, with only options and their values in between (`kubectl --context prod apply`, not `cargo test publish`); an option word in an entry (`aws s3 rm --recursive`) is no subcommand word: the command must give it as well, anywhere: the same word, with a value (`--force=yes`), or a long option cut short (`--rec`, which the AWS CLI accepts); an entry's option that has a value (`-chdir=prod`) is only that word, and a short option is not read inside a cluster (`-rf`); a subcommand word right after an option is read both as that option's value and as the subcommand (`aws --profile s3 s3 rb`); a `--dry-run` option (alone or `=client`, `server`, `true`, `1`, `yes`) before any `--` passes, except for the programs of `no_dry_run` |
| `deploy` | `kubectl apply`, `kubectl delete`, `helm upgrade`, `helm install`; `terraform`, `tofu` and `terragrunt` with `apply`, `destroy` and `state rm`; `terragrunt run-all` and `terragrunt run` with `apply` and `destroy`, `terragrunt run state rm`; `cdk` and `npx cdk` with `deploy` and `destroy`; `pulumi up`, `pulumi update`, `pulumi destroy`; `aws s3 rm --recursive`, `aws s3 rb`, `aws iam attach-role-policy`, `aws cloudformation delete-stack` | commands held as deploy, matched like `publish`: deploys and other changes of infrastructure. The read-only forms pass (`tofu plan`, `cdk diff`, `pulumi preview`, `terraform state list`, `aws s3 ls`, `aws s3 rm` of one object) |
| `outbound` | `sendmail`, `msmtp` | commands held as outbound messages, matched like `publish` |
| `no_dry_run` | `tofu`, `terragrunt`, `cdk`, `pulumi`, `aws` | programs whose held commands stay held with `--dry-run` (an entry that names one, such as `npx cdk deploy`): they have no such option, and a program that ignores an unknown option would run for real |
| `sql_clients` | `psql`, `mysql`, `mariadb`, `sqlite3`, `sqlcmd`, `duckdb`, `clickhouse-client` | the SQL is checked only in a command line that runs one of them as a program (also under a wrapper or `docker exec`), so a commit message about `DROP TABLE` or `rg psql` passes |
| `destructive_sql` | `\bDROP\s+[A-Z]`, `\bTRUNCATE\b` | regular expressions (any case) held in a word, a simple command or a here-document of such a line, outside SQL string literals and comments |
| `sql_without_where` | `\bDELETE\s+FROM\b` | regular expressions held when no `WHERE` follows in the same statement (up to `;`, within one word, simple command or here-document) |

## Load-time shell in skills

A skill or command runs an inline `` !`cmd` `` (at the start of a line or after whitespace) and every line of a
```` ```! ```` block while it loads, before Claude reads it; PreToolUse hooks do not see these commands, and a Bash or
PowerShell entry of the skill's `allowed-tools` pre-approves them. Two pack checks cover that path:

- `scripts/skill_shell_guard.py --hook`, a Claude Code `PreSkillShellCommand` hook (matcher `Bash|PowerShell`), lets a
  command run only when every simple command in it only reads: `cat`, `head`, `tail`, `ls`, `cd`, `echo`, `printf`
  (not `-v`), `wc`, `grep`, `rg` (not `--pre`), `find` (not `-exec`, `-delete`, `-fprint`), `fd` (not `-x`), `sort`
  (not `-o` or `--compress-program`), `jq`, `date` (not `-s`) and similar, read-only `git` subcommands (`status`,
  `log`, `diff`, `show`, `rev-parse`, `ls-files`, `branch --show-current`, ...; not the global `-p`, `--paginate`,
  `-c`, `--config-env` or `--exec-path`, nor `--textconv`, `--filters`, `--ext-diff` or `--output`), read-only `gh`
  (`pr view`, `pr diff`, `pr list`, `issue view`, `repo view`, `run view`, ...) and `<program> --version`. A blocked
  long option also matches its abbreviations and `--option=value` (`--out=x` for `--output`). Hard shell forms are
  refused, not parsed, also inside quotes: a backslash, a `#` after a line's first non-blank character (a line that
  starts with `#` is a comment and is skipped), a carriage return, any control character or blank other than space, tab and newline (a form feed, a non-breaking space or a zero-width character), and every `<` or `>` except the exact redirections
  `2>&1`, `>&2`, `1>&2`, `>/dev/null`, `2>/dev/null` and `&>/dev/null` written after whitespace and followed by
  whitespace, `;`, `|`, `&&` or the line end (so `10>/dev/null`, `2 >&1`, `ls>/dev/null` and `< file` input block).
  One shlex tokenizer then splits the command line by line (blank lines are skipped; a quote that spans lines is
  blocked). It blocks (exit 2; the skill loads with `[not run: blocked by hook: <reason>]` in the command's place) the
  forms above, a subshell, a brace expansion, `$`, backticks and
  process substitution, a wrapper in front of a program (`env`, `time`, `nice`, `nohup`, `sudo`, `xargs`, `timeout`,
  `command`, `exec`, `eval`, `source`, ...), a `VAR=value` or `VAR+=value` word in front of a program, a program given by path, every other program, every
  PowerShell command, an empty command, and input it cannot read or parse: when unsure, the guard holds. A line that
  passes but runs git is still blocked while the git config that git reads (the repository's, the user's or the
  system's, with its `-C`, `--git-dir` and `--work-tree`, in the event's `cwd` and in every folder a `cd` of the line
  names, since a `cd` in a pipeline or after `||` or `&` does not carry over) sets `core.pager`, `pager.*`,
  `core.fsmonitor`, `core.alternateRefsCommand`, `diff.external`, `diff.*.textconv`, `diff.*.command`,
  `filter.*.clean`/`smudge`/`process`, `gpg.program`, `gpg.*.program` or `log.showSignature`, while the repository has
  a `post-index-change` hook or submodules (whose own config it does not read), or while `GIT_EXTERNAL_DIFF` or
  `GIT_PAGER` is set; a `cd` it cannot follow (`cd`, `cd -`, `..`, a symlink, `CDPATH` set) or a config it cannot
  read holds git too. `AGENT_PACK_SKILL_SHELL_GUARD=0` turns it off. Only
  Claude Code has this event; other clients run no load-time skill commands of this kind.
  Observed live (Claude Code 2.1.352, 2026-12-22): Claude Code checks a load-time command with its own permissions
  first and fires the hook only for a command it would run. One it would not run (`rm x`, `ls $HOME`, `git diff
  --ext-diff`, also with a matching `allowed-tools` entry) loads as `[run this first, exactly as written, and use its
  output: ...]` or `[output of command <n>, ...]` without reaching the hook; the model then runs it with the Bash tool,
  under the PreToolUse hooks. A command the hook blocks (`echo hi # note`) loads as `[not run: blocked by hook: ...]`.
- `doctor.py` and `sync_agents.py --check` list each load-time shell line and each Bash or PowerShell entry of
  `allowed-tools` (a string, a quoted key, a folded or literal scalar, a flow list over several lines or a block list
  with comments; a flow list over several lines with a quote or a backslash is not parsed and is reported as
  `allowed-tools could not be read safely; check it by hand`, which counts like a pre-approval) in `.agents/skills/**`, `.claude/skills/**` and `config/commands/**` (`python3
  scripts/skill_shell_guard.py --lint` prints the same list); the `SKILL.md` sync generates from a `config/commands`
  file is read only there, every other file of that skill folder is read. In the pack's own skills (the files
  `config/agent-pack.lock.json` lists; in the pack checkout, every file) a finding fails unless `PACK_ALLOWED` in
  `scripts/skill_shell_guard.py` names it; in the project's own skills it is a warning (`skill shell (warning): ...`
  in `sync_agents.py --check`, which keeps its exit status).

The strict option is Claude Code's own setting `"disableSkillShellExecution": true` (in `.claude/settings.json`, or in
managed settings where users cannot override it): no load-time command of user, project or plugin skills runs, each is
replaced with `[shell command execution disabled by policy]`. Bundled and managed skills are not affected.

## Secrets in tool output

`scripts/output_redact.py --hook` runs in Claude Code after every Bash call (PostToolUse, matcher `Bash`). It masks the
credential shapes of `scripts/redact.py` (private keys, known token prefixes, `Authorization` and bearer headers,
passwords in URLs, `PASSWORD=`, `api_key:` and similar assignments) and the exact values of the project's `.env*`
files (not `.env.example`, `.sample`, `.template`, `.dist`, `.defaults`): a value of a secret-looking name of six
characters or more, and any value of 16 or more that mixes letters and digits without spaces, `/`, `:`, `.` or a
leading `-` (so URLs, paths, host names and flags stay). A quoted value ends at its closing quote, so a trailing
`# comment` is not part of it. A private key is masked to its end marker; without one (a quoted begin marker, a key
cut short) the mask ends with the rest of the marker's line and the lines after it that can be the key's: a line with
20 base64 characters in a row, whatever stands around them (a diff sign, a quote, a line number), or a shorter line
that holds one such run and nothing else. So a line of one word (`Done.`) or with a hash right after it goes too, and
the text after that stays. Credential shapes are masked first, then the exact values in one pass that leaves the
placeholders as they are. The command's stdout and stderr come back as `updatedToolOutput` in the Bash tool's own
shape (`stdout`, `stderr`, `interrupted`, `isImage` and any other field unchanged), with a note in `additionalContext`
that says how many values became `[REDACTED]`. With nothing to mask, or an image result, the hook returns nothing and
Claude reads the original.

Before Edit, Write, MultiEdit and NotebookEdit (PreToolUse, matcher `Edit|Write|MultiEdit|NotebookEdit`) the same
script asks when the new text holds more `[REDACTED]` and `[REDACTED PRIVATE KEY]` marks than the text it replaces
(Edit: `old_string`; MultiEdit: every `old_string`; Write: the file it overwrites; NotebookEdit: none): the model saw only the
placeholder and would write it where the value belongs.

Observed live (Claude Code 2.1.352, 2026-12-22): the Bash `tool_response` has `stdout`, `stderr`, `interrupted`,
`isImage` and `noOutputExpected`, and the masked output is what the model reads; the session transcript keeps the
original. In auto mode the edit hook's `ask` goes to the auto mode classifier, not to the user, so an edit can still
pass.

Limits: it is best effort and masks only these shapes and values; the command has already run with the real values;
Claude Code's telemetry and logs may keep the original output; only Bash is covered, since the hooks reference
documents no output shape for Read, Grep or other tools; shapes such as `token_count = total` are masked too (accepted
false positives). An assignment value that is code stays (#257): a call or subscript of a dotted name
(`secret = KEY.search(...)`, `os.environ['X']`), a number of up to five digits (`token: 16`), a comparison
(`token == x`) and a value without a letter or digit (`()`, a backtick); so does a real secret of one of these shapes. `.env*` files are read from the checkout that holds the script (in a worktree, the worktree's). On
an error of its own the hook prints `{}` and the output passes unmasked. `AGENT_PACK_REDACT_OUTPUT=0` turns both
hooks off.

## Environment variables

Set them in the shell or in the `env` of `~/.claude/settings.json` (all projects) or `.claude/settings.local.json` (one
project, not in Git).

| Variable | Default | Meaning |
|---|---|---|
| `AGENT_PACK_CONTEXT_WINDOW` | unset | a whole number above 0 replaces `context.window_tokens` of `config/agent-pack.json` on this machine |
| `AGENT_PACK_HANDOFF_AT` | unset | percentages such as `40,45` replace `context.handoff_at_percent` |
| `AGENT_PACK_SUBAGENT_HANDOFF_AT` | unset | a whole number above 0 replaces `context.subagent_handoff_at_tokens` (OpenCode reads it in its server's environment, with `opencode serve --service` the service's) |
| `AGENT_PACK_CONTEXT_WATCH` | on | `0` turns the context hook off |
| `AGENT_PACK_AUTO_CLEAR` | on | `0` turns off the typing of `/clear` and `Continue` that `context.transition: auto_clear` starts; the manual `/clear` workflow stays |
| `AGENT_PACK_CONTEXT_HEADLESS` | unset | private launcher flag set to `1` for pack-run external agents; skips main context reminders and continuation for Codex, OpenCode and Antigravity |
| `AGENT_PACK_NEW_SESSION` | unset | a launcher command (for example `ap-launch --`) that `scripts/new_session.py` runs to start the next session when `invocation.new_session` allows it; it must exit 0 only once the new session started. `{name}` in it is filled with the name of `new_session.py --name` and `manager.py start` (`ap-launch -n {name} --`) and left out, with the option before it, when there is none (a project on a pack version before `--name` passes it as it stands, so a variable shared by several projects needs them upgraded or a launcher that treats a literal `{name}` as no name); without `{name}` a named session starts unnamed and the output says so. What the script refuses and when it closes the old session: [shared context](shared-agent-context.md#synchronization-and-conflicts) |
| `AGENT_PACK_SESSION_GUARD` | on | `0` turns off the hook that keeps parallel sessions apart |
| `AGENT_PACK_MODEL_GUARD` | on | `0` turns off the subagent model guard |
| `AGENT_PACK_IRREVERSIBLE_GUARD` | on | `0` in the client's environment turns off the irreversible-action gate; a `VAR=0` prefix in the command does not |
| `AGENT_PACK_SKILL_SHELL_GUARD` | on | `0` in Claude Code's environment lets every load-time skill command run ([load-time shell](#load-time-shell-in-skills)) |
| `AGENT_PACK_REDACT_OUTPUT` | on | `0` in Claude Code's environment turns off the masking of Bash output and the placeholder check before Edit, Write, MultiEdit and NotebookEdit ([secrets in tool output](#secrets-in-tool-output)) |
| `AGENT_PACK_NOTIFY` | on | `0` turns off the terminal bell when Claude Code waits for you (Linux) |
| `AGENT_PACK_NOTIFY_SOUND` | on | `0` keeps the bell but drops the sound |
| `AGENT_PACK_PRIVATE_WORDS` | `.private-words` | file of words `ci/check_public.py` refuses in a public repository |
