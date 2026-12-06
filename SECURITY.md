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

## Disclosure

Confirmed security fixes are documented under `### Security` in `docs/agent-pack-changelog.md` and tagged with a new release.
