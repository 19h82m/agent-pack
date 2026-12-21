# Security Policy

## Supported versions

Security fixes are released on the latest version of `agent-pack`. Projects installed with `scripts/bootstrap.py` can run `python3 -B scripts/doctor.py` to see when a newer pack release contains `### Security` fixes.

## Reporting a vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Report vulnerabilities privately through GitHub's Private Vulnerability Reporting:

- https://github.com/19h82m/agent-pack/security/advisories/new

Include:
- A clear description of the issue and affected files or scripts.
- Steps to reproduce or a minimal proof of concept.
- Impact assessment (for example: secret leakage, sandbox bypass, path traversal, or unintended command execution).

## Security boundaries in scope

- **Secret redaction and public-repo guards:** `scripts/redact.py`, `scripts/check_memory.py --staged`, `ci/check_public.py`, `plugins/fleet-board/scripts/fleet_state.py`.
- **Safe file sync and upgrades:** path traversal or symlink escapes in `scripts/bootstrap.py`, `scripts/sync_agents.py`, `scripts/sync_backups.py`.
- **Subprocess and sandbox isolation:** `scripts/cross_check.py`, `scripts/agent_runners.py` (`env_allowlist`, read-only agent invocation, MCP/config isolation).
- **Declared CI commands:** `scripts/preflight.py` runs the shell commands of a project's `config/ci-checks.json` with the user's rights and a per-step timeout. Running them is intended; a way to make preflight run a command the file does not declare, or to escape the timeout, is in scope.
- **Fleet panel control boundary:** `plugins/fleet-board/` decision/panel file protection (note: processes running as the same OS user share filesystem permissions unless isolated by an external sandbox; see `docs/fleet-board.md#who-may-decide`).

## What the pack does not protect

The pack is executable software, not just Markdown: treat an install or upgrade like any other dependency.

- **Hooks run code.** `.claude/settings.json` starts the pack's Python scripts on session start, before and after tool calls, on prompts, notifications and stop. Install and upgrade from a release tag (`vX.Y.Z`), not from a moving `main`, and read `bootstrap.py --upgrade --preview` before applying it.
- **A Git worktree is not a sandbox.** `/ap-parallel` lines, subagents and cross-check runs share the user's file system, network, SSH keys, cloud credentials, Docker socket, databases, Git metadata and other processes. Run untrusted or high-risk work in a container or VM; the pack does not set one up.
- **Read-only differs by client.** Cross-check runs are restricted by each client's own flags (Claude Code `--allowedTools Read Glob Grep`, Codex `-s read-only`, Antigravity deny rules, OpenCode permission rules). Shared read-only subagents are not equal: Claude Code gets `permissionMode: plan` and no Write, Edit or NotebookEdit, but keeps Bash; OpenCode allows only listed read-only shell commands; Antigravity gets a read-only tool list; Codex agent files cannot set a sandbox, so there read-only is an instruction in the prompt only.
- **Redaction is best effort.** `scripts/redact.py` masks known token shapes and private keys; it is no secret scanner. Use a dedicated scanner (such as Gitleaks) where leaked secrets matter.
- **Session history holds what was said.** `scripts/sessions.py` reads the local Claude Code, Codex and OpenCode histories read-only and masks likely secrets in its output; `--raw` prints them unmasked. Anything pasted into a session stays in those files.
- **New package releases can be hijacked.** `agent-pack cooldown [--days 7] [--apply]` sets a release-age delay for npm, pnpm and uv in your user-level config (it shows a diff and writes nothing without `--apply`). It is opt-in, covers only those three managers, edits only files whose shape it can edit safely (otherwise it leaves the file and prints the line to add by hand), and does not replace lockfiles or review.
- **Processes of one OS user share its permissions,** including the Fleet panel's decision files, unless an external sandbox separates them.

## Disclosure

Confirmed security fixes are documented under `### Security` in `docs/agent-pack-changelog.md` and tagged with a new release.
