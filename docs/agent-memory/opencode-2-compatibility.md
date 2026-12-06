# OpenCode 2 compatibility

Status: approved
Created: 2026-10-27
Updated: 2026-11-25
Source: Commits 89a3018, 99386c7, 2255273 and 002ef71; checked against OpenCode 2.2.0 on 2026-10-27, see sessions/2026-10-27-codex-review-improvements.md and the OpenCode 2 section of docs/shared-agent-context.md
Review after: 2027-01-31

## Validation

- 2026-11-25: User decision to drop OpenCode 1.x and follow 2.3.2 and newer. With OpenCode 2.3.2, opencode debug config --standalone shows the native keys, `scripts/check_clients.py --client opencode` passed, and `scripts/sessions.py --client opencode` lists the same sessions for myapp, agent-pack and ai-router as before (no session was only in the 1.x tables). In non-interactive runs a primary agent with the reviewer's permissions ran git status, git log and git diff --stat, and was refused a redirection, git diff --output, fd -x and a chained touch. Not tested: an MCP server from mcp.servers.
- 2026-11-25: Checked with OpenCode 2.3.2 (non-interactive, MiniMax-M3.1-Flash): the reviewer's permissions, as a primary agent and as a subagent delegated by an allow-all primary, refused $(...) (also quoted, nested and inside ${X:-...}), backticks, <(...), a second line, &, | tee, ||, &&, a redirection, git diff --output, git -c alias with !, and a GIT_EXTERNAL_DIFF prefix with and without env; git status ran and no file was created. The delegated run was repeated the same day in a scratch repository with the reviewer's permissions and a test prompt in place of its body (git status ran; $(...) quoted and inside ${X:-...}, a second line, &, | tee, ||, ; were each refused before the shell started; no file was created), so both agent kinds cover these forms. In the TUI (tmux, default_agent allow-all, the same delegated reviewer) git log -1 | tee M5 showed a Permission required dialog (Allow once, Always allow, Reject) and no file existed while it waited; Reject opened its reason field, and the session was ended there.
- 2026-10-31: With OpenCode 2.2.2, a newer 2.x release: `scripts/check_clients.py --client opencode` passed (subagent discovery pass, skill discovery manual), and `scripts/sessions.py --client opencode --root /work/myapp list` listed myapp's sessions, all 14 of which are only in session_v2 (none 1.x-only). Approved by the user on 2026-10-31 on this evidence.
- 2026-10-30: A real task review with OpenCode 2.2.0 (MiniMax-M3): the generated reviewer agent ran headless; OpenCode split a chained shell command into its parts and rejected it because some parts were not allowed; `opencode run` needed --standalone (the shared background service of an older version held the port), ignored the model picked in the TUI, and printed every message, so the workflow reads the last review object. OpenCode 2's execute (code mode) tool is allowed by the agent's default permission; the tools it calls still assert their permissions.
- 2026-10-27: With OpenCode 2.2.0, opencode debug config --standalone and debug agents --standalone translated the generated opencode.json and .opencode/agents files (bash became shell, rule order kept) without deprecation warnings. A real 2.2.0 session was stored only in session_v2 and session_message and was listed by sessions.py. Unverified: behavior on later 2.x releases and whether OpenCode splits chained shell commands under the bash allow list.

## What exists

The pack generates the native OpenCode 2 format and needs 2.3.2 or newer (OPENCODE_MIN in scripts/check_clients.py); details are in [shared context](../shared-agent-context.md#opencode).

## Decisions (why)

- Generate the native 2.x format, without 1.x support — user decision 2026-11-25; it replaces the earlier choice to keep the 1.x format, which 2.x translated.
- sessions.py reads only session_v2 and session_message with mode=ro — 2.x writes sessions only there; the documented session list/export CLI would start the background service.
- opencode.json asks for external_directory — 2.x allows outside paths by default; user decision 2026-10-27.
- clients.opencode rejects the 1.x names command and permission — 2.x still translates them, past the pack's checks and rule order. A project's permissions come after the pack's default and before its denied command skills.
- The 2.x probe uses debug agents --standalone and leaves skill discovery manual — a private server's skill.list is empty.

## Working agreement

After an OpenCode upgrade, run python3 -B scripts/check_clients.py --client opencode and python3 -B scripts/sessions.py --client opencode list before relying on the pack in OpenCode.

## Open

- 2026-10-31: Recheck with the working agreement above after each OpenCode upgrade.
