# agent-pack

A base pack for almost any project: one set of rules, skills, commands, MCP servers, subagents and shared memory that Claude Code, Codex, OpenCode (2.3.2 or newer) and Google Antigravity (its CLI `agy`, 1.5.17 or newer) all read, so switching tool, agent or model does not lose project knowledge. Python 3.11+ on Linux (macOS is not tested since 2026-10-30, but may come back); no Python dependencies. Cursor is not supported; bootstrap migrates a Cursor-era project.

- **One source, four adapters.** Edit rules, skills, commands and config/agent-pack.json once. Rules have one copy in .agents/rules/. scripts/sync_agents.py generates each client's files, refuses to overwrite hand edits, previews diffs, backs up every changing run and can roll it back.
- **Shared subagents.** reviewer, explorer and docs-sync are read-only, with native limits in Claude Code, OpenCode and Antigravity (partial) and by instruction in Codex; test-runner runs the tests and diagnoses failures; task-implementer implements one named task as one commit in a named worktree.
- **Cross-check in rounds.** /ap-cross-check (Codex $ap-cross-check) gives one task to Claude Code and a second agent (Codex, Antigravity or OpenCode, chosen per step in config/agents.json or with `--second`; its ordered fallbacks take over at once when it hits its usage limit, cannot run, or fails to sign in, on its model or by a timeout) independently, lets each check the other's answer for up to N rounds in a temporary worktree, and ends with a plan to approve; without those clients it is one read-only check in chat. Details: [cross-check](docs/cross-check.md).
- **Parallel work.** /ap-parallel (Codex $ap-parallel) splits a plan into waves of independent groups, runs each group in a Claude Code background subagent in its own worktree, and keeps one board of status and questions by agent and task; you pick which risky groups the second agent of cross-check reviews (Codex, Antigravity or OpenCode, with its fallbacks), and merges wait for your yes. Other clients run the groups one after another. `/ap-parallel --queue <source>` runs a long task list unattended instead: clear tasks one commit each on line branches with a review per commit (by an external agent, else the reviewer subagent), risky tasks on held branches for a later cross-check, and every question at the end; after the approval it starts what needs nothing from you by itself (the next task of a line, review fixups, read-only prechecks, new lines in free slots up to 6, tasks whose awaited branch got merged) and keeps its bookkeeping in `~/.claude-fleet/runs/<run>/`, cleaned after 7 days (settings in config/parallel.json, including optional per-line test databases; the model only proposes it, you type the command). Details: [shared context](docs/shared-agent-context.md#parallel-work).
- **Memory in Git.** Short notes with candidate, approved and deprecated status and a checker. Handoffs (/ap-handoff, Codex $ap-handoff) carry a session's state to another client or model; /ap-whats-left lists what they left open, and /ap-one-by-one walks through such a list, or one from an earlier answer, one item at a time.
- **Session lookup.** scripts/sessions.py reads Claude Code, Codex and OpenCode histories without writing, and masks likely secrets.
- **Install and upgrade.** scripts/bootstrap.py creates a new project, migrates an existing one (including a Cursor layout) after a preview, and upgrades it from a newer pack with a three-way, all-or-nothing plan. The pack has a version (config/agent-pack.version) and a [changelog](docs/agent-pack-changelog.md).
- **Fleet panel.** The fleet-board Claude Code plugin (plugins/fleet-board/, installed once per user) shows every Claude Code session on the machine and the Codex and Antigravity runs of cross-check in one side panel: what waits for you and why (the command, the question), since when, which session is stuck, in panel mode it takes your decision on permission requests and questions, and its Пускания block counts the tasks, lines and reviews of each /ap-parallel and /ap-one-by-one run (reported through scripts/run_progress.py). Details: [Fleet panel](docs/fleet-board.md).
- **Health check.** scripts/doctor.py reports sync drift, memory errors, missing integration steps, the installed pack version and client versions in one read-only run.

## Start

In this repository or a copied pack:

    python3 scripts/bootstrap.py
    python3 scripts/sync_agents.py --check

New project in an empty directory (Git is not initialized); for an existing project see [Copy into an existing project](#copy-into-an-existing-project):

    python3 scripts/bootstrap.py --target /absolute/path/to/new-project

Bootstrap creates the links and generated adapters. A new project gets README.md from templates/README.md and an empty memory index. When migrating, bootstrap moves Cursor-era sources into .agents/ and archives a legacy .claude/skills directory and a legacy .codex/hooks.json before replacing them (Codex writes that file again while its import from Claude is on; sync names the setting, external-agent-import-sync-enabled in ~/.codex/config.toml); keep that archive until the migration is verified.

New-project copies use the source trees and integration files listed in scripts/bootstrap.py. Local client settings, unrelated configuration/docs/workflows, old sync state, archives and environment files are excluded; generated adapters are rebuilt.

## Where to edit

| Source | Consumers |
|--------|-----------|
| .agents/rules/**/*.md | Claude Code through generated links in .claude/rules/; generated AGENTS.md block for Codex, OpenCode and Antigravity |
| .agents/skills/ | Codex, OpenCode and Antigravity directly, Claude Code through the .claude/skills link |
| config/commands/*.md | Explicit-only skills for Claude and Antigravity (/NAME) and Codex ($NAME); opencode.json commands for OpenCode |
| config/agent-pack.json | MCP servers (Antigravity: only those with `"antigravity": true`) and shared subagents for all four clients; project Codex/OpenCode settings under clients |
| docs/agent-memory/ | Shared decisions and working agreements: [index](docs/agent-memory/README.md), read at session start, and [contract](docs/agent-memory/CONTRACT.md) for writing notes |
| docs/agent-memory/sessions/ | Session handoffs written by the shared ap-handoff command |
| llm-wiki/ | Optional source-based knowledge, created on first ingest |

Generated outputs are one-way: edit the source, never the output. A rule's frontmatter decides where it goes: alwaysApply: true (always on), paths (scoped) or neither (on demand, indexed only). Claude Code gets a link for always-on and scoped rules; when CLAUDE.md imports @AGENTS.md, only for scoped rules, because the AGENTS.md block already embeds the always-on ones.

Generated Codex TOML is parsed before any writes, including Unicode prompts and MCP values. Check, preview and apply use the same operation plan, so a fresh checkout passes --check without a local baseline.

    python3 -B scripts/sync_agents.py --preview          # planned changes, writes nothing
    python3 scripts/sync_agents.py                       # apply; prints a backup ID
    python3 -B scripts/sync_agents.py --rollback ID      # restore one run
    python3 -B scripts/sync_agents.py --prune-backups    # list old backups; add --yes to delete

The Claude Code hook runs the sync automatically and reports failures to the agent. Codex, OpenCode and Antigravity follow AGENTS.md and the commit/CI checks. Claude Code also rings the terminal bell and plays a sound when it finishes a turn or waits for an answer (a question, plan approval, a permission prompt); Ghostty and similar terminals then put 🔔 in front of the tab title. Linux only; `AGENT_PACK_NOTIFY=0` turns it off, `AGENT_PACK_NOTIFY_SOUND=0` only the sound ([shared context](docs/shared-agent-context.md#synchronization-and-conflicts)). How OpenCode reads the generated files: [shared context](docs/shared-agent-context.md#opencode); Antigravity: [shared context](docs/shared-agent-context.md#antigravity).

## Continue in another client

A native session cannot be resumed in another client, so the pack carries its knowledge instead:

1. Before switching, run the ap-handoff command: /ap-handoff in Claude Code, OpenCode and Antigravity, $ap-handoff in Codex. It writes docs/agent-memory/sessions/YYYY-MM-DD-topic.md with the full commit and working-tree state, goal, done, checks actually run, decisions, open and unverified items and the next step. After work with data in a shared environment, items are marked `[system]` or `[data]`, with a table of the data writes and the state of each environment.
2. The next session, in any client or model, reads the newest matching handoff through the always-on agent-memory rule.
3. Durable decisions from a handoff become docs/agent-memory/ notes once you approve them.

To look up earlier sessions directly (read-only, printed to stdout):

    python3 -B scripts/sessions.py list
    python3 -B scripts/sessions.py show ID [--tools]
    python3 -B scripts/sessions.py [--memory] search PATTERN [--limit N]
    python3 -B scripts/sessions.py handoffs [--topic REGEX]

Output masks common credential shapes (API keys, GitHub/AWS/Slack tokens, JWTs, private keys, Authorization/Bearer headers, passwords in URLs, and values of names such as DB_PASSWORD, MY_API_KEY or client_secret); --raw turns that off. Masking is best-effort, so the output can still contain secrets: keep it local and never commit it.

## Copy into an existing project

From the pack, preview first; it writes nothing and exits 1 on conflicts:

    python3 -B scripts/bootstrap.py --target /absolute/path/to/project --preview
    python3 scripts/bootstrap.py --target /absolute/path/to/project

The preview lists each pack path as NEW (copied), SAME, PROJECT-OWNED, SKIPPED, REPLACED or CONFLICT. Project-owned files (AGENTS.md, CLAUDE.md, .gitignore, config/agent-pack.json, config/cross-check.json, config/parallel.json, config/agents.json, docs/agent-memory/README.md, .claude/settings.json, .pre-commit-config.yaml) are copied only when absent, also by an upgrade when the pack adds one the lock does not know yet (except config/agents.json in a project that has config/cross-check.json, which keeps deriving it from there); otherwise keep yours and merge the pack's hooks, ignores and instructions by hand. A pack rule is SKIPPED when the project already has a rule with that file name in another folder (for example general/karpathy-guidelines.md), so it is not loaded twice. Preview and apply end with a MANUAL MERGE list of exactly what is missing or stale: .gitignore entries for .env files (checked with git check-ignore on .env and a made-up .env.* name, so broader patterns and tracked templates such as !.env.local count), the Claude Code sync, memory and notification hooks, Cursor-era hooks to remove, files that still refer to .cursor/, pack Python files that a pre-commit ruff, ruff-format, black or isort hook would rewrite (no exclude pattern matches them), and optionally the pre-commit hooks (or `--staged` missing from an existing check-agent-memory hook). Sync archives ignore themselves through .agents/sync-backups/.gitignore, so they never show up in git status. The project README and its own rules, skills and scripts are not touched. Conflicts must be resolved first: pack files that differ from the project's copy, and existing native MCP or agent files whose settings belong in config/agent-pack.json. A legacy .claude/skills directory is REPLACED: archived in a sync backup, then turned into a link. Copied files are new, untracked files in Git; the sync step prints its backup ID. Older packs with shared commands in .cursor/commands/ must move them to config/commands/.

A project with a .cursor/ layout is migrated in the same run; MIGRATE FROM CURSOR lists each move. Every .cursor/rules/**/*.mdc becomes .agents/rules/**/*.md in the same subfolder (general/, backend/, ...), with globs turned into paths; its .claude/rules copy is deleted and sync links the rule again unless it is on demand. A copy that differs from its .mdc is a conflict. .mdc rules cannot stay after the migration: sync refuses to run beside them. .cursor/skills/ moves to .agents/skills/, the .claude/agents link to .cursor/agents becomes a directory of generated agents, and the sync state moves to .agents/. Cursor-only agents and other .cursor/ files stay where they are and are listed for a manual decision; their model names do not apply to Claude Code.

Fill templates/project-profile.md, copy it into .agents/rules/ and sync.

## Upgrade a project

Bootstrap with --target writes config/agent-pack.lock.json: the pack source, its version (config/agent-pack.version), its commit and a hash of every pack file installed unchanged. The upgrade preview starts with the installed and the new version; docs/agent-pack-changelog.md lists what changed. Commit it. To take a newer pack, run its bootstrap against the project, preview first (a Cursor-era lock is read with its paths moved to .agents/, so unchanged pack rules and skills update instead of conflicting):

    python3 -B scripts/bootstrap.py --target /absolute/path/to/project --upgrade --preview
    python3 scripts/bootstrap.py --target /absolute/path/to/project --upgrade

Files you did not change are updated, added or deleted; files changed only in the project are KEPT. A file changed on both sides is a CONFLICT that stops the upgrade until you resolve it, and so is an existing file that the pack does not know at the path of a generated MCP or agent file. Project-owned files are never written; REVIEW lists those the pack changed, so you can merge them by hand. An unmerged REVIEW keeps its old hash in the lock and stays listed in `pending_reviews` (shown by `--upgrade --preview` and `doctor.py`) until the project matches the pack's copy or accepts it with `python3 scripts/bootstrap.py --accept-review PATH` (or from the pack with `--target`). Both modes validate config/agent-pack.json and every lock entry before writing, refuse paths outside the pack or behind a symlinked directory, and write the lock only after sync and --check succeed; if anything fails, the sync runs are rolled back from their backups and then the copied and deleted pack files and the lock are restored. That undo lives in memory, so a killed process can leave partial changes: upgrade on a clean working tree, where git diff shows its changes and git restore undoes them. The pack no longer has the task workflow: an upgrade of a project whose lock still records it (`task_workflow` true or absent) stops until `--no-task-workflow` gives consent, and then deletes its files you did not change (an edited one is a CONFLICT; config/task-workflow.json, being yours, stays, and doctor asks you to delete it).

## Verify

    python3 -B -m unittest discover -s scripts -p 'test_*.py'
    python3 -B -m unittest discover -s plugins/fleet-board/scripts -p 'test_*.py'
    python3 -B scripts/check_memory.py
    python3 scripts/sync_agents.py --check
    python3 -B scripts/doctor.py
    uvx ruff@0.15.0 check scripts plugins

Before a push, run the CI steps here (docs-sync-before-push does):

    python3 -B scripts/local_ci.py

It checks out HEAD (what a push sends, not the working tree) twice in a temporary folder and runs, with Python 3.11 and with the newest stable Python side by side (uv fetches them without touching the system Python), the tests, the memory checker, `sync_agents.py --check` and a check that the checkout stayed clean, plus ruff where ruff.toml exists. It prints OK, FAILED (with the end of the output), SKIP or NOT RUN per Python and for ruff, and exits 1 on FAILED or NOT RUN (no uv). `--ref` checks another commit.

ruff lints the pack's own scripts with ruff's former default rules, fixed in ruff.toml (`select`), so a newer ruff, whose defaults since 0.17 hold some 800 rules, checks the same (no formatter). Projects do not get ruff.toml. Test coverage is no longer measured in CI; `uv run --no-project --with coverage python -m coverage run --branch --source=scripts -m unittest discover -s scripts -p 'test_*.py'` measures it by hand.

doctor.py is a read-only report (OK, WARN or FAIL per line; exit 1 on any FAIL) of sync drift, memory notes (and the candidate notes that wait for review), the MANUAL MERGE gaps, the lock's pack version (and a newer one in the pack source the lock names, with its security releases), the installed claude, codex, opencode and agy versions and the commands your ~/.codex/rules allow outside Codex's sandbox; --root checks another project.

Before a push, scripts/local_ci.py runs the checks above with Python 3.11 and the newest Python. GitHub Actions (.github/workflows/pack-ci.yml) runs the same, plus ruff, on every push to main and every pull request. This repository is public: ci/check_public.py refuses a personal e-mail address, a path of a private machine, a real-looking token and the words of an optional local deny list (.private-words, untracked) in any tracked file; it runs in CI and in local_ci.py. Bootstrap still copies .github/workflows/agent-pack.yml into projects hosted on GitHub: it runs the same checks there, but only for a pull request that changes pack files (.agents, .claude, .codex, .opencode, config, docs/agent-memory, scripts, templates, AGENTS.md, CLAUDE.md, .mcp.json, opencode.json, the workflow itself) and with Python 3.14 from uv only, since the pack's own checks cover 3.11 and the newest; uv's Python, unlike actions/setup-python's, also starts on a self-hosted runner in the filtered environment the tests give their subprocesses (Linux; macOS is off until the repository variable `AGENT_PACK_CI_OS` is set to `["ubuntu-latest","macos-latest"]`; read-only repository permissions, actions pinned to commit SHAs). Windows is not supported: the scripts use fcntl locks and symlinks. The optional commit hook needs pre-commit install (or prek install); besides sync and the memory check it refuses a commit whose added lines hold a private key or a known token shape (`check_memory.py --staged`; mark a deliberate fake, such as a test fixture, with `allow-secret` on its line). Exclude the pack files listed in config/agent-pack.lock.json from formatter hooks: a reformatted pack file counts as a local edit and later becomes an upgrade conflict.

    python3 -B scripts/check_clients.py --json

This opt-in native check records client versions and separate results for skill discovery, subagent discovery and subagent execution. It starts no model turns; execution stays manual. Use --keep-fixture and the [manual scenarios](docs/shared-agent-context.md#native-client-verification) to verify real delegation after adapter changes.

## Limits

Native chats and session histories, credentials, account settings and each client's own memory database are not synchronized; shared knowledge lives in Git as handoffs, memory notes and the optional wiki. reports/ and research_notes/ are local research output and ignored by Git, except the `final-result.md` of each /ap-cross-check run under reports/cross-check/. Never store secrets in shared files. Details: [shared context](docs/shared-agent-context.md).

## License

MIT; see [LICENSE](LICENSE). Vendored third-party skills keep their own MIT licenses: [karpathy-guidelines](.agents/skills/karpathy-guidelines/LICENSE) (adapted from multica-ai/andrej-karpathy-skills, also the basis of the karpathy-guidelines rule) and [karpathy-llm-wiki](.agents/skills/karpathy-llm-wiki/LICENSE) (from Astro-Han/karpathy-llm-wiki). Bootstrap copies those skill licenses with the skills; the root LICENSE stays in this repository.
