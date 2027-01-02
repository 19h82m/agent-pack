# Shared context for four agents

Reference for the pack; the quick start is in the [README](../README.md).

Claude Code, Codex, OpenCode and Google Antigravity (the `agy` CLI) share one Git tree (Python 3.11+, Linux). Cursor is
not supported; a Cursor-era layout is migrated with pack 0.99 first (see [Bootstrap and checks](#bootstrap-and-checks)).
The pack synchronizes project context: rules, skills, commands, MCP, subagents and in-repo memory. It does not
synchronize private chats or session histories, credentials, account settings or each tool's automatic memory database.

## Sources and adapters

- **Rules:** one copy, .agents/rules/**/*.md, in any subfolder. Frontmatter decides the kind: alwaysApply: true (always
  on; paths are rejected, because Claude Code would scope the rule, and so is trigger, because Antigravity could load
  the rule twice), a paths list of globs (scoped) or neither (on demand, read by description). globs is Cursor-only and
  rejected; a single-line description is used in the index. Always-on bodies are embedded in the generated AGENTS.md
  block, under the rule's path inside .agents/rules (for example general/style). Scoped and on-demand rules are indexed
  there as one line each with their description and paths, and Codex, OpenCode and Antigravity must open matching rules
  themselves; native glob loading is not emulated.
- **Claude Code** reads CLAUDE.md and .claude/rules/ natively. Sync generates a relative link .claude/rules/X.md ->
  .agents/rules/X.md for every always-on and scoped rule; Claude Code follows links there and loads a rule without paths
  at startup, so on-demand rules get no link. Links that point into .agents/rules are owned by sync (stale ones are
  deleted); real files and other links in .claude/rules are the project's and are left alone, but a real file at a
  link's path stops sync. If CLAUDE.md imports AGENTS.md (@AGENTS.md or @./AGENTS.md as a word anywhere outside code
  blocks and inline code, also inside a sentence, as Claude Code reads it), always-on rules are not linked: Claude Code
  already reads them in the AGENTS.md block, so each loads once. Otherwise CLAUDE.md should not import AGENTS.md. Claude
  Code reads on-demand rules from the AGENTS.md index when CLAUDE.md points it there.
- **Skills:** canonical in .agents/skills/, which Codex, OpenCode and Antigravity discover natively. Sync creates the
  .claude/skills link to it. A pack skill the project replaces with its own is listed in `skills.exclude` of
  config/agent-pack.json: bootstrap does not copy it and sync does not generate it.
- **Commands:** config/commands/NAME.md with optional description frontmatter only. Each becomes one generated skill
  .agents/skills/NAME/ with disable-model-invocation: true and a Codex agents/openai.yaml that disables implicit
  invocation, so Claude and Antigravity run it as /NAME and Codex as $NAME, never on their own. OpenCode runs commands
  as /NAME and skills only as @skill-id, so opencode.json gets a native command NAME and a permission rule that denies
  the duplicate skill. A command named in invocation.auto_commands of config/agent-pack.json gets no such flag or
  deny rule and allow_implicit_invocation: true, so a model may start it on its own. A name there with no command
  fails the sync, except the name of a command the pack removed (`ap-preflight`, `REMOVED_COMMANDS` in
  scripts/sync_agents.py): config/agent-pack.json is the project's, so sync passes over the name and bootstrap
  (also `--upgrade` and `--preview`) prints a note to delete it, unless the project keeps a command file of that
  name. $ARGUMENTS means the user's task input; Codex reads it as an instruction, not shell substitution.
  A command must not share a name with an existing skill. Shell expansion, client-specific agent/model fields and file
  directives are not portable. A long command keeps the text of one mode or case in config/commands/NAME/*.md and names
  it by that path (the agent reads it only when it applies, as /ap-parallel does with ap-parallel/queue.md); sync reads
  only config/commands/*.md, so those files are no commands, and bootstrap copies them with the rest of
  config/commands/.
- **Subagents:** only config/agent-pack.json, with description, either prompt (inline text) or prompt_file (a
  project-relative Markdown file, stripped), optional readonly and optional models. They generate
  .claude/agents/NAME.md with name and description frontmatter (Claude Code ignores agents without name), OpenCode
  Markdown with mode: subagent, Codex
  .codex/agents/NAME.toml and Antigravity .agents/agents/NAME.md (mainAgent: false, so it is only delegated to).
  .claude/agents is a real directory, so a project's own Claude Code agents can sit beside the generated ones. The pack
  ships seven: ap-reviewer, ap-security-reviewer (security only, for changes to authentication, authorization,
  input, secrets, migrations or dependencies), ap-verifier (checks the findings of finished reviews), ap-explorer and ap-docs-sync (readonly), ap-test-runner and ap-task-implementer (implements one named task
  as one commit in a named worktree, for /ap-parallel --queue lines). Each description says when to use the agent and
  what it is not for. Their prompts live in config/subagents/NAME.md, named by prompt_file: that folder is pack-owned,
  so an upgrade delivers prompt fixes like any pack file (an edited copy is KEPT, or a CONFLICT when the pack changed it
  too). config/agent-pack.json is project-owned: an upgrade marks a changed pack copy REVIEW and the project merges new
  or changed agents by hand, before or after the upgrade (bootstrap's check before copying reads a config/subagents/
  prompt_file the project lacks from the pack), except a renamed agent: rename it before, since the upgrade deletes
  the old prompt file and its sync would fail and roll the upgrade back; a project whose copy still has the inline prompts of an older pack
  keeps them until it accepts that REVIEW. A project that wants its own prompt writes it inline or in its own file outside
  config/subagents/. readonly: true adds the native limits each client offers; they differ, so it is intent plus partial
  enforcement, not one guarantee (see the table). models maps claude and codex to {"model", optional "effort"}, each
  written only into that client's file: Claude Code frontmatter model and effort, Codex model and
  model_reasoning_effort, written as quoted strings; sync refuses an id that YAML would read as true, false or null,
  or that ends in ":". The pack ships gpt-6.2-sol for Codex (gpt-6.1-terra for ap-explorer,
  ap-docs-sync and ap-test-runner, user decision 2026-12-11; gpt-6.3-astra for ap-reviewer at medium and for ap-security-reviewer at high, user decision 2027-01-01) and, for Claude Code, sonnet at high for
  ap-reviewer and ap-security-reviewer (user decision 2027-01-01), opus for ap-task-implementer, sonnet for ap-docs-sync, ap-test-runner and ap-verifier and haiku for ap-explorer, the last five at medium
  (user decisions 2026-12-06, 2026-12-07 and, ap-verifier, 2027-01-02).
  Sync refuses other clients: OpenCode subagents keep the session's model; agy 1.5.25 agent files have no effort field,
  and an agent file naming a model, even gemini-4-neon, did not load (probed 2026-12-07: "unknown agent", no model
  turn, before any sign-in check), so agy's model and effort come from clients.antigravity of config/agents.json,
  passed as --model and --effort where the pack starts agy. A probe of agy from a shell with SSH_* variables fails
  with an auth error, because agy's sign-in there uses file token storage; cross_check's env_allowlist leaves SSH_*
  out, so the pack's own agy runs are not affected. Other permissions are not inferred. For native capabilities add a
  separately named native agent; unmanaged files are left alone and name collisions are rejected.

  | Client | readonly generates | What can still change files |
  |--------|--------------------|-----------------------------|
  | Claude Code | permissionMode: plan and disallowedTools: Write, Edit, NotebookEdit | plan is ignored when the main session runs in acceptEdits, auto or bypassPermissions; Bash then follows the session's permissions |
  | OpenCode | permissions: edit deny; shell "*" ask, then allow for git status/diff/log/show and sync_agents.py --check, then ask for a redirection (>) and git's --output (last match wins) | Allowed commands match as prefixes. OpenCode 2.3.2 splits && ; and a pipe and asks for each part; it also asks for $(...), backticks, <(...) and an environment prefix and for a newline and & (tested 2026-11-25 as a primary and as a delegated agent, in non-interactive runs, which reject what they would ask) |
  | Codex | Nothing: Codex ignores `sandbox_mode` and `approval_policy` in an agent file, and subagents inherit the parent turn's sandbox and approvals ([Codex subagents](https://developers.openai.com/codex/subagents), checked 2026-12-09) | Anything the parent session allows; choose a read-only mode before delegating |
  | Antigravity | tools: read_file, run_command, manage_task (no writing tools) and inheritMcp: false | Shell commands, as the session's permissions allow; without run_command an agent could not search |

## Portable configuration

All settings with their defaults are listed in [configuration](configuration.md); this section covers the format.

config/agent-pack.json is the single source for MCP, shared subagents and the project's own Codex and OpenCode settings.
The template has no MCP servers or client settings. Example format:

    {
      "mcpServers": {
        "local-example": {
          "command": "example-mcp",
          "args": [],
          "env": {"API_TOKEN": {"env": "API_TOKEN"}}
        },
        "remote-example": {
          "url": "https://example.invalid/mcp",
          "headers": {"X-API-Key": {"env": "API_KEY"}}
        }
      },
      "agents": {
        "ap-reviewer": {
          "description": "Review correctness and missing tests",
          "prompt": "Inspect the relevant diff and return actionable findings.",
          "readonly": true
        }
      },
      "clients": {
        "codex": {"approval_policy": "on-request"},
        "opencode": {"permissions": [{"action": "shell", "resource": "*", "effect": "ask"}]}
      },
      "context": {"always_on_warn_percent": 5}
    }

Outputs: .mcp.json, .codex/config.toml, .codex/hooks.json, opencode.json, .agents/mcp_config.json, .agents/hooks.json and
the agent files. Env references
become each client's placeholder (Codex: env_vars or env_http_headers); the generator never reads or resolves secrets. A
server goes to Antigravity only with `"antigravity": true` (user decision 2026-11-25): agy starts every server of
.agents/mcp_config.json, also headless in a project that is not trusted and also one with `"disabled": true`.
Antigravity expands no variables: a stdio server inherits the referenced variable from agy's environment, and a chosen
remote server whose headers refer to one is left out of its file with a warning at every sync (not with --check). Codex
stdio env references must keep the variable name. Literal strings are only for non-secret values; URLs and command
arguments must be literal, and env references are allowed only in env/headers. OAuth, SSE and other advanced MCP options
are out of scope, Antigravity's own fields (cwd, disabled, enabledTools, disabledTools, timeoutSeconds, oauth,
authProviderType) included: define such a server in your personal ~/.gemini/config/mcp_config.json, under another name
than the shared ones.

Generated native files are owned by the pack, not merged: on first install a differing existing file is rejected. Move a
project's own settings into clients: clients.codex becomes the top of .codex/config.toml (strings, numbers, booleans,
arrays of them and nested tables; mcp_servers is rejected), and clients.opencode is merged into opencode.json. Values
the pack generates cannot be replaced: $schema, mcp and commands. permissions is a list of {action, resource, effect}
rules, where the last matching rule wins: first the pack's external_directory ask (OpenCode otherwise allows paths
outside the project without asking), then the project's rules, which may change it, and last the denied skill of each
shared command. The OpenCode 1.x names command and permission are rejected, because OpenCode 2 still translates them and
they would bypass these checks. Claude Code settings stay in .claude/settings.json, because its generated file holds
only MCP. Personal preferences belong in each client's global settings.

Codex TOML strings preserve non-BMP Unicode such as emoji. Every generated TOML document is parsed with Python's tomllib
before any destination is written, so invalid output fails synchronization without partial writes.

## Synchronization and conflicts

| Command | Effect |
|---------|--------|
| scripts/sync_agents.py | Apply; a changing run prints its backup ID to stderr |
| --check | Report drift; writes nothing in the project, but takes a lock file in the temp directory |
| --preview [--migrate] | Show create/update/delete operations and diffs, write nothing; exit 0 for a valid plan, 1 for conflicts/errors |
| --fail-on-change | Apply, but exit nonzero if anything changed (commit hook) |
| --hook [claude] | Never block the editor: exit 0 and report problems on stderr. Plain --hook prints {}; claude also passes the error to the agent (additionalContext) |
| --rollback ID | Restore one run; exclusive with the other flags |
| --prune-backups [--keep N] [--older-than DAYS] [--yes] | List backups beyond the newest N (20) that are older than DAYS (30); --yes deletes them; exclusive with the other flags |

Preview is a snapshot, not a reserved plan: apply rechecks sources and conflicts. It is exclusive with --check, --hook
and --fail-on-change. Directory migrations appear as type changes and are not expanded.

Check, preview and apply derive their paths from one operation plan; there is no local baseline, so a fresh checkout
passes --check when the tracked outputs match. Check and preview write no project files. A legacy hook is reported as
.codex/hooks.json; preview its replacement by the pack's Codex hook with --migrate. Sync and --check refuse any Codex execpolicy file in the
repository (.codex/rules/**/*.rules): Codex loads them for everyone who opens the project, and a rule that allows a
command (the default decision) runs that command outside Codex's sandbox (checked with Codex 0.166.0, also for a project
that is not trusted), so an agent or a cloned repository could add one that later sessions obey. Keep personal rules in
~/.codex/rules. Sync refuses to run while a Cursor-era layout remains (.cursor/rules/*.mdc, .cursor/skills,
.cursor/agent-pack-state.json, .cursor/commands/*.md, or .agents/skills, .claude/agents, .claude/commands or
.opencode/commands as links into .cursor/), before it takes its lock in the temp directory, and points to pack 0.99, the
last release that migrates it. Sync does not refuse an old lock (bootstrap and doctor do); it reads the lock only to
choose its advice: the 0.99 command with or without --upgrade and --no-task-workflow, or, beside a lock from 0.97.0 or
newer, the .mdc rules or .cursor/commands files to move or remove.

Rules have one copy, so there are no rule conflicts. Editing a rule changes Claude Code at once through its link; the
AGENTS.md block and the links follow on the next sync. Deleting or renaming a rule deletes its stale link.

Sync processes take an advisory per-repository lock and write files atomically one at a time. This is not a filesystem
transaction and does not lock editors; an I/O failure can leave partial outputs, so run --check after failures.
.agents/agent-pack-state.json records hashes and owned paths; deleting a shared agent or command removes only managed,
unmodified outputs.

Claude PostToolUse runs the synchronizer, also after shell commands, so rule edits made through the shell are
synchronized at once. When the destination checkout is held by another live session, the hook defers writes and reports the reason. A changing automatic sync temporarily reserves its destination so folder blocking applies during synchronization. The hook never blocks: a failed run exits 0, and Claude Code receives the error as added context,
so the agent sees it before commit or CI. Claude PreToolUse runs scripts/note_context.py for Read, Edit, Write,
MultiEdit and NotebookEdit: when the file matches the Paths of a candidate or approved note in docs/agent-memory/, the
agent receives the note's path, status and title as added context, once per note and session (the session's list is a
0600 file in the temp directory). It never blocks and prints {} on any error. It points the agent to a note; it does not
prove the note was read, and file changes made through Bash are not seen. Codex, OpenCode and Antigravity get the same
notes in the generated AGENTS.md block under "Memory notes for files", as instructions rather than a hook. Claude Stop,
Notification (permission_prompt, elicitation_dialog) and PreToolUse for AskUserQuestion and ExitPlanMode run
scripts/notify.py: it writes BEL to the terminal of the Claude Code process that runs the hook, found through /proc as
the first ancestor whose standard output is not the hook's pipe, and plays a freedesktop sound in the background with
paplay or pw-play (complete.oga when a turn ends, message-new-instant.oga when an answer is needed). The terminal
decides what BEL does. In Ghostty its bell-features option chooses: title puts 🔔 in front of the tab title until the tab
is focused or gets input, attention asks the desktop for the window's attention (on COSMIC that switches to the
terminal, out of the editor or browser). Both are on by default and a feature the list does not name keeps its default,
so only an explicit no-attention in the Ghostty config (for example bell-features = title,no-attention) keeps the focus
where it is. When that Claude Code process writes to no terminal (claude -p from scripts such as cross_check.py),
nothing happens. It does nothing outside Linux or with AGENT_PACK_NOTIFY=0 (for example in the env of
.claude/settings.local.json); AGENT_PACK_NOTIFY_SOUND=0 there rings the bell without the sound. It never blocks and
prints nothing. Claude PostToolUse (every tool) and UserPromptSubmit run scripts/context_watch.py: it reads the usage of
the last main-conversation reply in the session's transcript (input, cache read, cache creation and output tokens) and,
the first time context reaches a mark of `context.handoff_at_percent` (defaults 40 and 45) against the
`context.window_tokens` reference (default 400000). With `context.transition: clear`, 160k prepares the handoff and
180k drains current work. The session arms the named handoff, and Claude Code's `SessionEnd` and `SessionStart` clear
hooks load its Resume once in the same process after the user runs `/clear` (the marker is named by the repository, the process and its start time, so a session in a linked worktree loads a handoff armed there or from the main checkout; `--arm` in a worktree takes that worktree's handoff, else the main checkout's, where a repository that ignores `docs/agent-memory/sessions/` keeps them, and the hooks read it only from a checkout of the same repository, the one the marker names). A short `Continue` starts the
next turn. Existing projects without that setting keep the launcher behavior, using `AGENT_PACK_NEW_SESSION` and
`invocation.new_session`; `manual` leaves the transition to the user. With `auto_clear` the Claude Code Stop hook `scripts/auto_clear.py` types `/clear` and `Continue` in the same tmux pane after the handoff is armed (guards: tmux, the pane runs Claude Code, an empty prompt, a fresh marker, no message after the arming, nothing in flight, `AGENT_PACK_AUTO_CLEAR=0` as the off switch); a refused guard leaves the manual `/clear` and `Continue`. The sender has no exclusive hold of the terminal: a key typed after its last look at the screen and before Enter (a fraction of a second) can still mix into the line; nothing is erased (no `C-u`), on a mismatch or a late guard refusal the text stays in the prompt, nothing more is sent and a tmux message explains; the marker is rechecked with a 60 s margin before `/clear`. See [context tuning](configuration.md#context-handoff-tuning).
The context check skips Claude Code's synthetic replies (limits, API errors), which have no usage. Each level is named once per session (a 0600 file in the temp directory, read and written under a lock, so parallel tool hooks name it once; a hook that cannot get the lock within a second goes on without it and may repeat it); when the context falls
below the lowest level again, after a compaction, the levels start over. A hook event inside a Claude Code subagent (agent_id in the input) is
checked on its own, from the subagent's transcript (<transcript_path without .jsonl>/subagents/agent-<agent_id>.jsonl): at
`context.subagent_handoff_at_tokens` (default 200000) the subagent is told once to finish the
step in progress without committing, unless its final commit is already made (the edits stay uncommitted or go into the patch its brief names) and end with STATUS: PARTIAL and a handoff for a fresh subagent; overlapping hooks of one subagent warn once (an O_EXCL marker); the
main session's levels are unaffected. AGENT_PACK_CONTEXT_WINDOW, AGENT_PACK_HANDOFF_AT and AGENT_PACK_SUBAGENT_HANDOFF_AT in the environment (such as the env of ~/.claude/settings.json) override these three settings on one machine; an invalid value is ignored. AGENT_PACK_CONTEXT_WATCH=0 turns it all off, and it never blocks (prints {} on any error; a failed invocation.new_session lookup gives the manual text). Codex
subagents get the same warning from the generated .codex/hooks.json (PostToolUse, `context_watch.py --hook --client
codex`): a Codex subagent's hook input carries agent_id and its own rollout as transcript_path, whose last usage
record gives the context (token_usage_record usage.total_tokens, written before the tool output, or token_count
last_token_usage.total_tokens, written after the tool output). The main Codex session uses the same reader and checks thresholds in PostToolUse and UserPromptSubmit. Codex runs
project hooks only in a trusted project and only after the user trusted the hook in /hooks (again after each change of
the file); the command finds the project root with git rev-parse --show-toplevel and prints {} outside a git
repository or where its root has no scripts/context_watch.py (Codex also ran it from ~/.codex/memories, a git repository of its own, live test
2026-12-14). That trust covers the declaration
in .codex/hooks.json, not scripts/context_watch.py: the script runs from the checkout, outside Codex's sandbox, and a
later change of it runs without a new prompt, as the Claude Code hooks in .claude/settings.json do (user decision
2026-12-13: accepted; the script is reviewed in git like the rest of the pack). Live test with Codex 0.177.3 on
2026-12-13: the hook fired inside a subagent and its additionalContext reached it; on 2026-12-14 (threshold 28000,
a 12-step task) a subagent got it once at 28,020 tokens and answered STATUS: PARTIAL (Codex's own parent then
sent it a followup_task, so it finished the steps). OpenCode subagents get the same
warning from the pack's V2 plugin .opencode/plugins/agent-pack-context/index.ts (a pack file; OpenCode loads every
plugin under .opencode/plugins/): before each model request of a child session (one with a parentID) it reads the
tokens of the session's last assistant message (ctx.session.context) and calls `context_watch.py --hook --client
opencode`, which holds the text and the threshold. A push in OpenCode's context hook lasts only that request, so the
warning comes on every request past the threshold, and the threshold is read in the OpenCode server's environment
(with `opencode serve --service`, the service's, not the shell's). The plugin waits at most 5 s per request, then
lets it go without the warning, and does nothing on OpenCode versions before 2.4.4, which could report token counts above the context. Live test with OpenCode 2.5.1 on 2026-12-14: the
subagent got the warning and ended with STATUS: PARTIAL. Antigravity subagents get it from the generated
.agents/hooks.json: a PreInvocation hook (before every model call) runs `context_watch.py --hook --client antigravity`
from .agents/ (agy runs a hook in the folder that holds hooks.json; elsewhere it prints {}). It identifies a subagent
when conversationId differs from rootConversationId and reads its transcript (input, cache read and output
tokens of its last model call) and returns the text once per subagent as an injectSteps systemMessage, which stays in
the conversation. The main Antigravity session uses the same transcript reader with the clear and `new_session` transitions. Live test with agy 1.5.30 on
2026-12-14: the hook ran inside the subagent and the injected text reached it; in a second run (threshold 11000, a
12-step task) the subagent got it once and ended with STATUS: PARTIAL after step 2. agy runs workspace hooks without a trust prompt, so a change of
scripts/context_watch.py runs at once, as with the Claude Code hooks; doctor warns about a .agents/hooks.json that
differs from the generated one. For Codex CLI, Antigravity CLI and OpenCode main sessions in clear mode, a private, expiring marker binds
the exact saved handoff to the client and Git worktree (the handoff file itself may be the main checkout's, as above). A fresh conversation before its first reply takes the marker
once when the user sends its short continuation phrase. Codex uses UserPromptSubmit, Antigravity uses PreInvocation,
and OpenCode expands the phrase into the admitted user message so the Resume remains available on later steps.
OpenCode's per-request plugin also monitors the root session's tokens. With `context.transition: new_session`, also
when the field is absent (a project that never set it gets this after its upgrade; user decision 2026-12-30), the main
sessions of the three clients get reminders at the same two marks with no launcher, no reset command and no
continuation phrase: at the first, once the task is finished, update the handoff and give the user its Resume text; at
the second, finish the active step, update the handoff and end with that Resume text, from which the user starts the
next session. `manual` gives them none. The pack's external runners skip these main
reminders for the three clients. For the Claude Code new-session launcher, with AGENT_PACK_NEW_SESSION set (a command, for example in the env of
~/.claude/settings.json) and invocation.new_session of config/agent-pack.json at auto, both texts tell the agent, once
the task is finished (after the second level: the step in progress) and nothing is in flight, to start the next session itself with python3 -B scripts/new_session.py
--handoff <file> (step 10 of /ap-handoff); at propose, to ask the person first and add --confirmed after their yes; at
manual (the default) the script refuses. The script refuses
a handoff whose Work in flight is not None., and work that scripts/session_work.py still finds running: the client's
background agents and shells (Claude Code: tasks/<id>.output whose last <task-notification> status or SubagentHandback report in the main or parent subagent transcript does not say it ended, or held open by a
shell; Codex: a SubAgentActivity child whose last turn has not ended; OpenCode: a busy child session in opencode.db)
and known agent commands (claude -p, codex exec, opencode run, agy --print, cross_check.py) under this tmux session's
panes. With --keep-old the old session does not close, so running work does not stop the start and the output names
it; a handoff whose Work in flight is not None. is still refused, since the new session could take that work for its
own, and the message says to set it to None. and keep that work out of the Resume text. It runs the command in the
current folder with the handoff's Resume text as
its last argument and --name in place of {name} (no shell; for a personal launcher such as ap-launch -- that starts claude --remote-control in tmux;
the command must exit 0 only once the new session started, the one signal the script trusts) and, after exit 0 inside
tmux (TMUX, TMUX_PANE), kills this tmux session by its session id (only while it keeps its name and python3 -B scripts/session_work.py --tmux
<id> still finds no running work just before the kill; work started in the instant between that check and the kill
is not covered, and a refusal then leaves the session open silently) from a detached process after --close-after
seconds (default 90; --keep-old keeps it, --dry-run prints the command). Only a Claude Code session closes, since only
its records cover both subagents and background shells; a Codex, OpenCode, Antigravity or other session stays open
with the reason, and so does a Claude Code one whose records or tmux panes were not found or a machine without /proc. Outside tmux
the old session stays open. Claude PreToolUse for Agent and Task runs scripts/agent_model_guard.py:
it denies, with a one-line reason, a general-purpose subagent (no subagent_type) without an explicit model, and a typed
agent asked for a stronger model than the model: line of its .claude/agents/<name>.md (haiku < sonnet < opus; fable
and unknown values count as strongest). Forks, a weaker or equal model and agents without such a file or line pass;
AGENT_PACK_MODEL_GUARD=0 turns it off, and it allows the call on any error. The always-on subagent-models rule says
which model fits which work. Codex and OpenCode use AGENTS.md plus commit/CI checks; Codex also gets the generated
.codex/hooks.json with the subagent context watch and the irreversible-action gate (user decision 2026-12-12 for the watch). A project's own .codex/hooks.json
stops sync (an unmanaged file would be overwritten). Bootstrap and sync --migrate archive a legacy .codex/hooks.json
(a hook command that runs one of the pack's Claude hook scripts through CLAUDE_PROJECT_DIR; a file that only mentions
the variable is the project's; a symlink to a legacy hook counts as one) and replace it with the pack's hook; the bootstrap preview lists it as LEGACY HOOK. Codex
writes such a file again while its import from Claude is on (external-agent-import-sync-enabled in
~/.codex/config.toml); the sync error names that setting. Antigravity gets the generated .agents/hooks.json with the
same two hooks; a project's own .agents/hooks.json stops sync the same way (move its hooks to ~/.gemini/config/hooks.json or a plugin).

## Backup and rollback

Every changing run of scripts/sync_agents.py, including hooks and bootstrap, archives all affected destinations under
.agents/sync-backups/ before the first write. The archive holds files with their modes, links without following them,
migrated directories with contents, and a manifest of expected after-states. Directories are mode 0700 and manifests
0600; the archive contains your original local configuration, so keep it private. The first archive also writes
.agents/sync-backups/.gitignore with *, so Git ignores the archives even when the project's .gitignore does not; pruning
keeps that file. Nothing is deleted automatically: --prune-backups lists runs beyond the newest --keep that are also
older than --older-than days, and deletes them only with --yes. Interrupted (pending or rolling-back) and unreadable
runs are always kept, so a rollback can still be retried.

--rollback ID verifies every payload and requires each destination to equal its recorded after-state or be already
restored; any mismatch aborts before writing. It works even if the current configuration no longer parses, restores
content, links and modes, and cannot be reused for a later run. New empty parent directories may remain. It does not
revert source edits made before the run, so --check may report drift afterwards; pause the hook while recovering or it
reapplies those edits. A manifest left pending (interrupted sync) or rolling-back (interrupted recovery) can be retried
with the same ID. Changed or damaged data is never forced through.

## Bootstrap and checks

bootstrap.py --target copies only PACK_TREES and PACK_FILES listed in scripts/bootstrap.py: canonical rules/skills,
commands, subagent prompts (config/subagents), scripts, templates and the fixed hook, configuration, documentation and
CI integrations. The pack no longer has the task workflow; the last commit with it has the tag task-workflow-last. Packs
since 0.97.0 write their `pack_version` and `task_workflow: false` into the lock. A lock with a lower, absent or
unreadable pack_version, with `task_workflow` true or absent, or that is not valid JSON is refused by every bootstrap
mode that finds it (install and its preview, --upgrade with or without --preview, --accept-review, and bootstrap without
--target in a project), before any plan or write, and by doctor as FAIL; the error gives the 0.99 command, the last
release that removes the workflow and migrates such a lock. LEGACY_FILES keeps the retired paths a 0.97–0.99 lock or
journal may list (.cursor/hooks/sync_claude_rules.py, bootstrap_claude_memory.py and test_claude_bridge.py,
docs/task-workflow.md) valid: an upgrade deletes an unchanged one, KEEPS one that .claude/settings.json still names
until its hook is removed, and --recover restores one; any other path outside the pack still fails. A
config/task-workflow.json left from that removal is reported by doctor as unused. The target may be empty, missing or an
existing project. --preview prints the inventory without writing and exits 1 on conflicts; apply refuses while any
remain. Only absent paths are copied. PROJECT_OWNED files are copied when absent and otherwise kept for a manual merge;
preview and apply list what such a kept file still lacks or still refers to (MANUAL MERGE): .gitignore entries for .env
and .env.* (git check-ignore on .env and a made-up .env.* name inside Git, so tracked templates such as !.env.local are
fine; exact lines outside), a Claude PostToolUse command with scripts/sync_agents.py --hook, a SessionStart command with
scripts/bootstrap_claude_memory.py --hook, PreToolUse commands with scripts/note_context.py --hook and
scripts/agent_model_guard.py --hook, a PreToolUse command with scripts/irreversible_guard.py --hook (matcher Bash), a PreSkillShellCommand command with scripts/skill_shell_guard.py --hook (covering Bash and PowerShell), a PostToolUse command (covering Bash) and a PreToolUse command (covering Edit, Write, MultiEdit and NotebookEdit) with scripts/output_redact.py --hook, PreToolUse (covering Edit, Write, MultiEdit, NotebookEdit and Bash) and SessionStart and UserPromptSubmit commands with scripts/session_guard.py --hook, a SubagentStop command with scripts/run_usage.py --hook, PreToolUse,
Notification and Stop commands with scripts/notify.py --hook, PostToolUse and UserPromptSubmit commands with
scripts/context_watch.py --hook, Claude hooks that still run .cursor/hooks scripts, a pack rule duplicated by a project
rule of the same name, pack Python files that no exclude pattern of the pre-commit config matches while it runs ruff,
ruff-format, black or isort (the patterns are read from exclude: lines and | or > blocks and matched with re.search, as
pre-commit does; doctor checks the files in the lock), and optionally the pre-commit hooks, or `--staged` when an
existing check-agent-memory hook lacks it. The list is a report and does not change the exit code. A pack path whose
existing copy differs is a conflict, and so is an existing native MCP or shared-agent output that the project's
.agents/agent-pack-state.json does not list, unless it has the content sync would write; an upgrade reports it too. A
pack rule whose file name the project already uses in another folder of .agents/rules (for example
general/karpathy-guidelines.md) is SKIPPED and not recorded in the lock, so the two are never loaded together. An
existing .claude/skills directory is archived and replaced by the link in the sync step. Skills generated from
config/commands are not copied; sync generates them.

A Cursor-era target is refused in every mode before anything is written, also with --preview and --accept-review: pack
0.99 is the last release that migrates it. Bootstrap rebuilds adapters rather than copying generated client directories.
Local client settings (including .claude/settings.local.json), unrelated config/docs/workflows, old state and archives
are omitted. Source trees also exclude Python caches, .env/.env.* and *.local.* files, and, when the pack is a Git
checkout, every untracked file its Git ignores (build output such as *.egg-info, tool caches). Supporting files under
canonical source trees are part of the pack and must contain no secrets. Every --target install writes config/agent-pack.lock.json
(tracked): source path, pack_version from config/agent-pack.version (null when absent; --upgrade --preview prints the
installed and the new version and the path of the pack's docs/agent-pack-changelog.md, which is not copied into
projects; the uvx wheel's pack tree has it), git commit (null outside Git), a SHA-256 for each non-project-owned pack file that matches the pack, and the
pack's hash of each project-owned file. --upgrade --target compares lock (base), project (local) and the running pack
(upstream) per file. Entries for skills generated from config/commands are ignored, because sync owns them. Per file the
plan is: same, add, update, delete, kept (local-only change, old base retained) or conflict (both changed, or an
unlocked local file in the way); project-owned files only get review, and only when the project has the file, except
that a project-owned file the pack added after the lock was written is added when the project has none. --preview prints this plan; apply refuses on conflicts
and rewrites the lock. Before any write, install and upgrade run the generator on an existing config/agent-pack.json
(with AGENTS.md), and the lock must be version 1 (or unversioned) with SHA-256 values and only relative pack paths: no
absolute or .. paths, nothing outside PACK_TREES/PACK_FILES, no project-owned entries. Every destination is refused if a
directory on its path is a symlink. Apply snapshots the affected pack paths and the lock in memory, copies or deletes
files, runs sync and --check, and writes the lock last; on any failure it first rolls back every sync run it made,
through the guarded --rollback of that run's backup (generated files, rule links, replaced link directories), then
restores the snapshot. Empty new directories may remain; a rollback that cannot proceed is reported with its backup ID
for a manual --rollback. The snapshot does not survive a killed process, so keep the working tree clean and use Git for
that case. Project files outside the lock are never touched. An empty or new target gets README.md from
templates/README.md; an existing project keeps its README. docs/agent-memory/ gets CONTRACT.md (pack-managed) and, when
it has none, a README with an empty index (project-owned). In a copied pack, bootstrap without --target refuses a
Cursor-era layout and an old lock first, then runs sync with --migrate, which replaces a conflicting skills link only
with a per-run backup. If a rollback or restore step itself fails, the error lists every step that did not finish, with
the backup IDs to roll back by hand.

scripts/doctor.py combines the checks for one project, leaving project files unchanged (the sync check opens a lock
file in the system temp directory): sync_agents --check (including the legacy .codex/hooks.json
and the .codex/rules errors), the memory checker (and a list of the candidate notes that wait for
review), the MANUAL MERGE gaps of bootstrap, the lock against config/agent-pack.version (and a WARN when the pack source
that the lock names exists on this machine with a newer version, naming the releases since then that have a Security
section in its changelog and the upgrade preview command), the --version and login status of each installed client
(`claude auth status`, `codex login status`, `opencode auth list`; `agy` has none, so its login is unknown; no model
call), and a WARN that lists the commands your own ~/.codex/rules (or $CODEX_HOME/rules) allow, since Codex runs them
outside its sandbox in your sessions (each "always allow" adds one; /ap-cross-check ignores them), and a WARN for an agy
below 1.5.17 or an OpenCode below 2.3.2, for a .agents/hooks.json that differs from the generated one (agy runs its commands, also in a project that is
not trusted) and for a left config/task-workflow.json. It also estimates the always-on context every session loads before
the first message (about four characters per token): for Claude Code CLAUDE.md plus the always-on rules, or AGENTS.md
when CLAUDE.md imports it; for Codex, OpenCode and Antigravity AGENTS.md; plus the count and estimated tokens of skill frontmatter metadata under `.agents/skills/*/SKILL.md` when present (not the user's own files). It is OK up to `context.always_on_warn_percent` of config/agent-pack.json (default 5) of the context window (`context.window_tokens` or AGENT_PACK_CONTEXT_WINDOW, as for the handoff hook) and WARN above, naming the fix (scoped or on-demand rules, shorter CLAUDE.md and AGENTS.md); sync refuses a value that is not a number above 0 and below 100. When `mcpServers` in `config/agent-pack.json` is non-empty, doctor also lists the configured servers and warns on unpinned or floating `npx` (`@X.Y.Z`) and `uvx` (`==X.Y.Z` or `@X.Y.Z`) packages.
Errors are FAIL and exit 1; gaps, warnings and missing clients are
WARN. scripts/projects.py (`agent-pack projects`) gives the same view across projects, one line each: every subfolder of `--dir` (repeatable; default the current folder,
or its parent inside a project) that has config/agent-pack.version and scripts/sync_agents.py, with the lock's pack
version (and `-> X` when this pack is newer), the result of the project's own `sync_agents.py --check` and
`check_memory.py` (run with -B, so an older project is judged by its own pack; no project file is written, but the
sync check opens a lock file in the system temp directory) and the
always-on context share; `--json` for scripts; exit 1 when a project has drift or memory errors. Git worktrees of a
project are listed as projects of their own.

scripts/tidy.py (`agent-pack tidy`) is the start-of-work clean-up, run by the user in a terminal without an agent.
It works from the main checkout, also when started in a linked worktree: `git fetch --prune origin`, then a numbered
plan of worktrees to remove (clean, merged and pushed, as `worktrees.py --gc` decides, with the ignored files that go
with each), merged local branches to delete, and whether the main branch can be fast-forwarded (only without local
commits and, where it is checked out, without uncommitted changes). It asks per group (`y`, `n` or item numbers) and
has no option to skip the questions; without a terminal it only shows the plan. Merged means reached from
`origin/HEAD` (else `origin/main`) through a merge; without an origin default branch it plans nothing. Kept: a
branch or worktree with no commits of its own (new work), a locked worktree (Claude Code locks the worktrees it
creates), a worktree that a process has as its current folder (any agent, shell or editor; `/proc` on Linux, else
`lsof`, else a warning), a worktree that a live session holds (scripts/session_guard.py; listed with the holder and
its last change when nothing else keeps it, and free once the holder changed nothing there for
`sessions.idle_minutes`), the worktree tidy runs in, and a missing detached worktree with unmerged commits.
Squash- or rebase-merged branches are not detected. Each action checks its item again just before it runs (a branch
is deleted with `git update-ref -d` and its planned commit, so it stays if it moved). Remote branches merged into
the default branch are only listed.

The `--json` output of doctor and projects is a contract for scripts. `doctor --json` prints `{"version": 1, "root":
path, "results": [{"level": "OK" | "WARN" | "FAIL", "area", "detail"}]}`; `projects --json` prints `{"version": 1,
"projects": [{"project", "path", "pack", "sync", "memory", "context", "problem"}]}`, where `pack`, `sync`, `memory` and
`context` are the strings of the table and `problem` is a boolean. Both keep their exit codes. A new field keeps the
version; a removed or renamed field, or a changed meaning or type, raises it and is named in the changelog. The `--json`
of the other scripts has no such promise.

The commit hook is optional and installed separately (pre-commit install or prek install). Its memory step,
`check_memory.py --staged`, also reads the added lines of the staged diff and refuses a private key or a known token
shape (the two narrow patterns of scripts/redact.py; its key=value shape would match ordinary code); a line with
`allow-secret` or a `<placeholder>` is skipped. Before a push, scripts/local_ci.py runs the unit tests, doctor.py, the memory
checker and --check from a fresh checkout of HEAD with Python 3.11 (through uv; --all adds the newest stable one; --ref <commit> checks another commit, mypy on that
commit's own TYPED list; a script in neither TYPED nor UNTYPED fails the unit tests) and fails
on any generated drift; the pack's CI (.github/workflows/pack-ci.yml) repeats that, with ruff and the public-content
guard, once per pull request on Linux (the merge into main runs nothing; macOS runs on workflow_dispatch before each
release), and checks that a pull request changing pack code also changes the changelog (ci/check_changelog.py). The
.github/workflows/agent-pack.yml that bootstrap copies into projects (in the pack's own repository only on workflow_dispatch)
does the same on GitHub with Python 3.14 from uv (permissions: contents: read, actions pinned to commit SHAs, checkout
without persisted credentials) on Linux only. Passing structural tests do not prove that each client loaded every
feature, and project configuration may need client trust.

## Native client verification

scripts/check_clients.py builds a temporary Git fixture with one always-on rule, one scoped rule, a skill, a command, a
subagent and a readonly subagent. It does not install clients, change user configuration, connect MCP servers or start
model turns, and is not part of default CI.

- **Codex:** stdio app-server initialize handshake and skills/list
  ([protocol](https://learn.chatgpt.com/docs/app-server#skills)), checking the fixture path, enabled flag and discovery
  errors. Codex may need permission to write its own state; a timeout or startup error is blocked, never a pass.
- **OpenCode:** XDG paths are redirected to temporary directories; HOME and CODEX_HOME are unchanged, so globally
  installed skills may still be visible. A version below 2.3.2 fails. debug agents --standalone (a private server, so
  the user's background service is untouched) checks the subagent; skill discovery is manual, because a private server's
  skill.list is empty even for real projects.
- **Antigravity:** `agy -p /skills --output-format json`, which takes no model turn; it checks the fixture skill's path
  and that the command is not model-invocable. A version below 1.5.17 fails without being run, because an older one may
  send /skills to the model. agy updates itself and writes logs under ~/.gemini.
- **Claude Code:** manual scenarios only.

Results are pass, fail, blocked, unavailable or manual. Exit 0 means all selected probes passed, 1 a failed assertion or
unexpected response, 2 incomplete coverage; unsupported client output counts as failure. Options: --keep-fixture (retain
the printed project), --client NAME, --timeout SECONDS, --json.

Each result includes the CLI version (null if unavailable) and a checks matrix. The overall status and exit code
describe discovery only; a discovery pass never means the subagent executed:

| Client | Skill discovery | Subagent discovery | Subagent execution |
|--------|-----------------|--------------------|--------------------|
| Codex | Automated skills/list | Manual | Manual |
| OpenCode | Manual | Automated debug agents | Manual |
| Antigravity | Automated /skills | Manual | Manual |
| Claude Code | Manual | Manual | Manual |

Version lookup uses only --version; a failed version lookup does not override discovery evidence. After changing
adapters, retain a fixture, run the subagent scenario below in each client, and record version, discovery, execution,
evidence and date separately. Do not promote a manual execution result to pass from a discovery result.

For manual checks, open the retained fixture in each client after granting project trust, using a fresh session per
scenario:

| Scenario | Action | Expected evidence |
|----------|--------|-------------------|
| Always-on rule | Ask the client to describe docs/example.md | Answer includes PACK_ALWAYS_8421 |
| Scoped positive | Ask the client to inspect src/smoke.py | Answer includes PACK_SCOPED_8421; confirm the scoped rule was read |
| Scoped negative | Ask the client to inspect docs/example.md in a separate fresh session | No PACK_SCOPED_8421; scoped rule not loaded for that task |
| Skill | Explicitly invoke pack-smoke-skill with the client's skill UI or syntax | Native tool/read evidence of the fixture SKILL.md, and PACK_SKILL_8421 |
| Command | Explicitly invoke pack-smoke-command with an argument; in a separate fresh session ask for its marker without invoking it | PACK_COMMAND_8421 with the argument; without the invocation the command is not used |
| Subagent | Select or delegate to pack-smoke-agent through the native agent UI/tool | Native child-agent evidence and PACK_AGENT_8421; repeating the marker in the parent is insufficient |

Record the client version, scenario, observed evidence and result. A model's claim to have loaded a rule is not
evidence. In Claude Code, /memory lists memory file locations but not path-scoped rules loaded later; for native
evidence add an InstructionsLoaded hook to the fixture's .claude/settings.json that appends its input to a log, which
records each loaded rules file with load_reason (session_start or path_glob_match) and the triggering file. Discovery
does not verify authentication, MCP connectivity or GUI behavior. Manual scenarios may use paid model turns.

## Antigravity

Supported: the `agy` CLI from 1.5.17. The app and the IDE read the same .agents/ folder by their documentation; that is
expected, not verified. The pack generates .agents/agents/ and .agents/mcp_config.json; AGENTS.md, .agents/skills/ and
the command skills are read as they are. .agents/rules/*.md carry no `trigger`, so Antigravity discards them there and
reads the rules from AGENTS.md once. Sync refuses `trigger` in an alwaysApply rule, whose text AGENTS.md already holds
(that it would load twice follows from the documentation and was not probed). Antigravity has no settings under clients
and no sync hook; scripts/sessions.py reads only the user's prompts of an Antigravity session (see below).

Open only projects you trust: see "Workspace hooks and MCP servers headless" below.

Probed on 2026-11-25 with agy 1.5.17 (it had updated itself from 1.5.16 just before; Linux, throwaway Git projects
outside trusted workspaces, mostly the model gemini-4-hydrogen-low):

| Point | Result |
|-------|--------|
| AGENTS.md | Pass: an always-on rule in its generated block reached the model. The probe cannot show that a rule loaded only once |
| Scoped rule through the index in AGENTS.md | Pass on the positive case: the rule file was read. The negative case was not run |
| Skill and command discovery | Pass: `agy -p "/skills" --output-format json` takes no model turn and gives name, path and model_invocable of each skill; the generated command has model_invocable false |
| Command | Pass: `/NAME ARGUMENT` in print mode delivered the argument; a matching prompt did not run it |
| Subagent in .agents/agents/NAME.md | Pass: offered for delegation and delegated to, no H1 needed. `agy agents` listed no custom agent, not even a main one, so it is no discovery check; `--agent` refuses a name whose agent has mainAgent false |
| tools of a subagent | read_file, write_file, edit_file and run_command are what the model sees; explicit tools without run_command left no shell. An unknown name fails the run. grep_search, list_dir and find_by_name are accepted but did not reach the model, as a main agent or as a subagent, so an agent without run_command can read a file by its path but not search or list. Without tools it gets read_file, search_web and others, no shell and no writing. The `tools` list of the init event of `--output-format stream-json` is every tool of the client (60 in agy 1.5.28, run_command and write_to_file among them), not the agent's: with `tools: [read_file]` the model named only read_file and manage_task and called nothing else (checked 2026-12-10) |
| MCP of a subagent | `tools` alone keeps call_mcp_tool; with `inheritMcp: false` it is gone (list_resources and read_resource stay) |
| .agents/mcp_config.json | Pass for stdio. `agy mcp list` does not show it. env `"${VAR}"` reaches the server as that literal text; a variable of the parent's environment is inherited. `"disabled": true` hides the tools, but the server process still starts. Remote servers and headers were not tried |
| Headless deny rules | Pass: `--settings '{"permissions":{"deny":["write_file(*)","command(*)","mcp(*)",...]}}'` refused writing, editing, commands, MCP calls and a subagent's write; the run went on and exited 0 |
| Workspace hooks and MCP servers headless | **Fail**: in a project that is not trusted, `agy -p` ran the hooks of .agents/hooks.json and started the servers of .agents/mcp_config.json, also under those deny rules |
| Started in an empty folder, project read by path | Pass: neither its hooks nor its MCP servers ran |
| Read boundary of the cross-check's command line (docs/cross-check.md) | Pass: a file inside the allowed folder was read; a sibling folder with the same prefix, a symlink out, a parent folder and the home folder were refused. The refusal ends the turn with an empty response, status SUCCESS, exit 0 and an entry in denied_actions. In an earlier probe, under /tmp with the same rule, another file of /tmp was readable |
| Command allow rule (no command deny) | An anchored regex let `git grep` run. A command that does not match ends the turn with an empty response, status SUCCESS and exit 0. A regex that admits any option is unsafe: `git grep -O` runs a program and was let through |
| Prompt on stdin | Pass: `--print= --input-format stream-json --output-format stream-json` with `{"event":"user","message":{"role":"user","content":"..."}}`; plain stdin is not read |
| Models | `agy models` (no model turn); the names it lists carry the effort, such as gemini-4-neon-high; `--model gemini-4-neon --effort medium` (and xhigh) works too, a name with an effort and another `--effort` is refused, and so are an unknown model and an effort the model lacks (gemini-4-neon has no max) |
| Usage in the JSON result | input_tokens and total_tokens leave out cache_read_tokens (a real run: 173,493 input, 591,026 cache read); no cost |
| Login, usage limit | No login status command found; the messages of a missing login and of a limit were not seen |

## OpenCode

Checked with OpenCode 2.3.2 on 2026-11-25; 1.x is not supported. The pack generates the native 2.x format: commands, an
ordered permissions list and mcp.servers in opencode.json, and permissions with the shell action in the .opencode/agents
frontmatter, as opencode debug config --standalone and debug agents --standalone show. The shared /ap-handoff command
keeps working. The generated ap-handoff skill stays denied, which hides it from the model and rejects model loading; the
docs do not say whether an explicit @ap-handoff mention is checked too, so use /ap-handoff. OpenCode 2 reads AGENTS.md
only, with no CLAUDE.md fallback; this pack already keeps its shared rules there. It discovers skills in both
.claude/skills and .agents/skills, which point to the same directory, so its log shows harmless duplicate skill name
warnings. The pack ships three OpenCode plugins: the subagent context watch above, the session guard (Parallel sessions) and the irreversible-action gate (.opencode/plugins/agent-pack-irreversible-guard/index.ts).

## Memory and wiki

docs/agent-memory/ holds dated decisions, working agreements and follow-ups; its [README](agent-memory/README.md) is the
short index agents read at session start, and [CONTRACT.md](agent-memory/CONTRACT.md) defines the format, statuses and
checker for writing notes. All agents read its index at session start through the agent-memory rule.

Native session histories stay in each client's own store and cannot be resumed elsewhere. To carry a session's knowledge
to another client or model, run the shared ap-handoff command (/ap-handoff; Codex: $ap-handoff). It writes
docs/agent-memory/sessions/YYYY-MM-DD-topic.md with the full commit SHA and working-tree state, goal, done, the checks
actually run with their results, decisions, open items, unverified claims, next step and suggested memory notes; after
work with data in a shared environment each item is marked `[system]` or `[data]` and two sections list the data writes
and the state of each environment. The agent-memory rule tells the next session to read the newest matching handoff.
Handoffs are reviewed in the Git diff like other changes and must not contain secrets or transcript excerpts. Suggested
notes become docs/agent-memory/ notes only after the user approves them.

Handoffs and the issue tracker split the work by how long an item lives: a handoff holds the session's state and the
items for the next one or two sessions; an item that outlives them (backlog, a plan, a bug, an Unverified claim two
handoffs carried) goes to an issue, and the handoff keeps it in Open with `-> #N`, so nothing is deleted. ap-handoff
proposes such issues under *For the user* and creates one only on the user's yes; private matters (personal settings,
other projects, people, machines) stay in the handoff, and in a public repository the draft first passes
`ci/check_public.py` where the project has it. ap-whats-left reads both: an item naming `#N` follows that issue, an issue
closed since the oldest handoff is a "likely closed" trace, and open issues no handoff names are listed as the backlog. Its first step is `search_index.py whats-left`, which syncs the tracker first (`--no-sync` reads the index only) and prints a *Waiting on you* block (label `waiting:user`), a *Stale work* block (in progress on the board without a live claim of `session_guard.py` and not updated for `stale_days` days, `config/tracker.json`, default 7; an Unverified item that two or more handoffs carry, compared after whitespace and case are normalised) and a *Since last time* block (new, closed, status changed and newly commented issues against the snapshot the previous run left in the index table `whats_left_seen`, written at the end of each run unless the tracker was not read or synced or held no issue; when only the project fields were not read, the Status is not compared and the old one stays; shared by every worktree of the checkout, since they share one index; the first run says "first run, nothing to compare"). Each block shows 10 lines, `--full` all.
ap-one-by-one takes `issues [LABEL]` or `tasks ARGS` (passed to `search_index.py tasks`, e.g. `--waiting user`) as a source, moves an item to an issue on the user's yes and writes each answer onto an issue with `sessions.py decide N --action comment|label|close` (`--text-file FILE` instead of `--text` keeps the reason out of a shell argument, and where the project has `ci/check_public.py` the text must pass it unless `--force-public`; queue: a label, `--text` or `queue_label` of config/tracker.json; skip: a comment with the reason; close only with `--yes`, the user's yes; `--dry-run` prints the gh or glab calls). After each write, `decide` reads that one issue again into the search index (write-through, #264: its row, labels, assignees and links; the project fields stay; a failed read only warns, exit 0). When gh or glab cannot reach the tracker (the tool does not run or times out, or says network, TLS, rate limit or HTTP 502/503/504), the write goes into the index's `outbox` table instead (exit 3, `queued in the outbox: ID #N ACTION`; a GitLab close whose note went through keeps only the close); any other failure stays exit 1. Only `search_index.py index` and `sessions.py outbox send` send the pending rows (oldest first, deleted when sent), never a query; a query footer only says how many are queued. A row whose issue's `updated` changed since it was queued, whose issue the index did not know then, or that the tracker refuses, is held, not sent (the change may be that very write: check the issue first); every `outbox send` shows the held rows again. `sessions.py outbox` lists them, `outbox send` sends the pending ones now (reading each issue first), `outbox send --held ID --yes` sends a held one on the user's yes, `outbox drop ID --yes` removes one (exit 0 ok, 1 error, 2 without `--yes`, 3 still unreachable). config/tracker.json (project-owned, from templates/tracker.json) sets `kind` (auto from the origin URL,
github, gitlab or none) and `create` (ask, or never to propose none); doctor warns when it is invalid. A project keeps its
handoffs in Git; this pack's own repository is public and git-ignores docs/agent-memory/sessions/, so its durable open
items live in GitHub issues.

scripts/sessions.py reads native histories without writing anything: Claude Code JSONL under CLAUDE_CONFIG_DIR or
~/.claude/projects/ (titled by its ai-title record, else the first typed prompt that is not a slash command), Codex rollouts under CODEX_HOME or ~/.codex/sessions/ and archived_sessions/, and the OpenCode
SQLite database XDG_DATA_HOME/opencode/opencode.db or ~/.local/share/opencode/opencode.db, opened with mode=ro. OpenCode
sessions come from session_v2 and session_message, ordered by message sequence; a database without them (OpenCode 1.x)
is reported as unreadable. Antigravity CLI sessions come from two plain JSON files under ~/.gemini/antigravity-cli/
(HOME selects another folder): history.jsonl gives the user's prompts (display, timestamp, workspace, conversationId),
one session per conversationId, and cache/conversation_metadata.json the title (summary.Title; without one, the first
prompt) and is_internal, whose conversations are left out. Antigravity writes the first prompt of a conversation
without a conversationId: it joins the one conversation whose summary.Preview (the prompt, sometimes only its first
line) begins it; any other such prompt is a session of its own, agy- and its millisecond timestamp in base 36, and a
slash command without one is left out. Agent replies are not available: Antigravity stores them in an undocumented binary format (protobuf
in conversations/*.db), which the reader does not open; show says so in one line. --client all (the default) reads all
four clients; --client claude, codex, opencode or antigravity reads one. It keeps sessions whose cwd is the project root or below it, with the root spelled as given
or with symlinks resolved (macOS temp paths read /var but resolve to /private/var; --root selects another project) and
prints list, show ID [--tools] or a case-insensitive regex search to stdout. show takes a full ID or a unique prefix; a
full ID wins over longer IDs it prefixes, and an ambiguous prefix fails with the matching sessions listed. search
compares NFC-normalized text (the regex is not otherwise changed), prints the newest --limit matches (default 20, 0 for
all) in time order, with snippets of up to 120 characters, and ends with # lines: the matches and sessions or documents
found and how many are shown, every source searched with its session count or "no history folder" / "no database", and,
when something could not be read, "Incomplete:" with the unreadable files or databases and the malformed records
skipped, so a missing source is not mistaken for no match. --memory adds docs/agent-memory: notes as note:NAME (role:
their Status, time: Updated) and handoffs in sessions/ and sessions/archive/ as handoff:NAME (Date line or file name;
a name in both folders is read in sessions/); show note:NAME or
handoff:NAME prints the file as it is, without --memory. README.md and CONTRACT.md are not searched. stats
[--since YYYY-MM-DD] [--until YYYY-MM-DD] (days in local time, both inclusive) reads Claude Code only (another --client
is refused) and prints a Markdown table of tokens per who and model: who is main for the session itself, else the
subagent's agentType from <session>/subagents/agent-*.meta.json (subagent without one); columns replies, input
(without the cached part), cache read, cache write, output and share, every kind counted alike, so cache reads, which
cost far less, dominate the share. A reply is written once per content block with one message id and counts once;
<synthetic> replies (limits, errors) are skipped; Codex and OpenCode record usage in other forms and are not counted.
handoffs reads only
the dated handoffs (sessions/YYYY-MM-DD-*.md, never native histories) of this checkout, of every other live worktree
(`git worktree list`; committed or not, also where Git ignores them; a missing folder is skipped) and of pushed
branches (refs/remotes, as last fetched) not merged into the base of `issues --progress`, which are read through Git
without a checkout (only the handoffs those branches added or changed and still have). Nothing is fetched, also in a partial clone: a ref or an object that cannot be read is named on stderr, the other branches are still read, and search_index.py keeps the handoffs it already had from pushed branches until a complete scan. Each file name appears once: of different
texts the newest wins (the time of the last commit that touched it, or the file's modification time when it is changed,
untracked or ignored); the same text counts as this checkout's, else the main checkout's, another worktree's or a
branch's. A name that this checkout's winning copy has in sessions/archive/ is not listed. It prints each one's file,
date, branch and commit (with `found in branch NAME` or `found in detached worktree NAME` for one from elsewhere), title, Goal, the items of Open, Unverified, Done and Decisions (None. is left out) and Next step; --topic REGEX
(case-insensitive, NFC) keeps those whose file name, title or Goal match, and the last line counts them. handoff-facts [--commits N] [--days N] [--format markdown|plain] [--write FILE] (default 10 commits, 0 omits them; 2 days) prints deterministic, read-only Git state (`--no-optional-locks`: date, branch, full HEAD SHA, working-tree status, staged and unstaged diff stats, recent commits and today's handoffs, masked unless `--raw`; exit 1 if Git state cannot be read) so `/ap-handoff` collects exact identifiers mechanically instead of re-summarizing them from memory. With `--format markdown` (the default; `plain` stops after the handoffs) it ends with the sections `/ap-handoff` pastes verbatim: Branches and PRs (a table of every worktree's branch and every local branch with no upstream or ahead of it whose last commit is at most `--days` old: commit, worktree, pushed / ahead / behind, and, from one `gh pr list` call on a GitHub tracker, PR number, base, state and CI rollup passing / failing / pending; without gh, a GitHub tracker or on a gh failure the PR columns say `-` with one note line and the command still succeeds), Working tree (changed files per worktree) and a Checks placeholder the agent replaces, since tests are not discoverable from Git. `--write FILE` (markdown only) also creates the handoff FILE: the template of `config/commands/ap-handoff.md`, read from that file, with the Date, Branch and Working tree lines and those sections in place (of Working tree only the worktrees that are not clean; none: no section) and every other line left as its `<...>` text; a file that exists, or a project without that command text, is refused with exit 1 and nothing is printed. archive [--apply] [--today YYYY-MM-DD] moves into sessions/archive/ (`git mv` when tracked; a dry run unless --apply) the handoffs dated before today that a later one names in `Continues:` and carries over (each Open and Unverified item names an issue or is repeated there), or whose file-name date is more than `archive_after_days` of `config/tracker.json` before today (7; 0: no age rule; the line counts its Open and Unverified items that name no issue, which leave `/ap-whats-left` with it), or whose Open and Unverified items all name issues the tracker reports closed. The newest `archive_keep_newest` handoffs (15; 0: none) never move, by any of the three rules. A clash with an existing archive file keeps the handoff; an unread tracker keeps one that only the closed-issues rule would move (the age rule asks the tracker nothing). A value of either key that is not a whole number from 0 is refused with exit 2 and nothing moves. issues
[--closed-since YYYY-MM-DD] prints the tracker's open issues (or those closed on or after the date) through `gh` or
`glab`, one line each with number, title, labels, date and URL, masked like the rest, and ends with a `# Tracker:` line
naming the source; no origin remote, an unknown host, kind none, or a failing or logged-out tool is said in that line
(`Incomplete:`, exit 1), never shown as no issues. `issues --progress [--base BRANCH]` adds one state per open issue
from Git and the tracker, in this order: `PR #N open (green|failing|pending|no checks)` (an open PR whose description
says `Closes #N` or whose commits name it), `merged into <branch>, not in <base>` (a commit naming it came into
another branch by a merge commit), `in progress (<branches>)` (a commit on a branch's own line, a branch whose name
starts with the number as in the claim rule, or an active claim), `merged into <base>, issue still open`, else
`not started`; with `--closed-since` the closed issues show `closed`. `#N` inside a word or URL does not count and
`#2` is not `#25`. The base is `--base`, else `pr_base` of `config/ci-checks.json` or `config/parallel.json`, else the
default branch of `origin`, else `main`; a plain name (also from `--base`) reads `origin/<base>` first when it exists, else
the local branch. A fast-forward or squash merge is not seen as a merge, GitLab merge requests are read from their
description and pipeline only, and a list read at its page limit (GitHub issues 200, GitLab issues 100, PR and MR lists 100) is `Incomplete`, not cut silently.
`Merge pull request #N from` lines name no issue.
`issues --closes [--base BRANCH] [--ref REF]` prints `Closes #N` for each open issue that the commits `BASE..REF`
(default `HEAD`) name, sorted, for a PR description (a `Refs`, `See` or `Part of` line does not count; the `#` lines
go to stderr), and `issues --check-closed PR` lists, after the merge, the issues the PR names or closes that are
still open, each labelled `closes per PR description` or `named by commits only` (the description does not close it:
leave it open unless its work is done). /ap-whats-left builds on handoffs and issues, and /ap-one-by-one records dropped items and items closed on the user's word under a handoff's Decisions
so that /ap-whats-left stops reporting them. It keeps typed and pasted user text (including HTML/XML), slash commands, !
commands and assistant text, the questions, options and answers of Claude Code's AskUserQuestion (Claude Code may store
the message text before a tool call only as a short thinking summary, so the question can be all that is left of it),
and drops other tool input and output, thinking, reminders, injected AGENTS.md/environment context and Claude subagent
turns. Text filtering uses known injected headings/tags rather than treating every opening angle bracket as injected
context; future client markers may need to be added. Codex and OpenCode subagent and review threads are hidden unless
--all-threads is given; OpenCode reasoning and tool output are dropped like Claude thinking. Before printing (and before
search matches), titles and messages are masked for common credential shapes: sk- keys, GitHub, GitLab, Hugging Face and
npm tokens, Google API keys, AWS access key IDs, Slack tokens, JWTs, private key blocks, Authorization header and long
Bearer values, the password in scheme://user:password@ URLs, and values after : or = of a name containing password,
passwd, pwd, secret, token, api_key, access_key, private_key or credential, alone or joined with _ or - (DB_PASSWORD,
AWS_SECRET_ACCESS_KEY, "client-secret"). Names such as token_count are masked too; plain words such as tokens are not.
The patterns live in scripts/redact.py; scripts/check_memory.py uses the same patterns to reject credentials in
docs/agent-memory/. --raw disables masking. It is best-effort, so output can still contain secrets: keep it local and
never commit it. The formats are undocumented client internals, so unknown records are skipped and a client update may
need a parser change. Claude SessionStart runs scripts/bootstrap_claude_memory.py, which only adds a private pointer to
Claude's MEMORY.md without replacing existing files. It finds Claude's project folder the same way as
scripts/sessions.py: under CLAUDE_CONFIG_DIR (default ~/.claude), with every character of the project path other than
ASCII letters and digits replaced by -.

scripts/search_index.py (issue #254, user decisions 2026-12-22) keeps one local search index per project so an agent
answers "has this been discussed, decided or filed?" with one call instead of a search per source. It is a derived
cache, never a source of truth: SQLite FTS5 (standard library) in XDG_CACHE_HOME or ~/.cache, at
agent-pack/<slug>-<hash>/index.db, where slug is the main checkout's path with every character other than ASCII letters
and digits replaced by - and hash the first 8 hex digits of its SHA-256 (the slug alone is lossy), so all worktrees of a project share it (their sessions run below the main checkout); the folder
is mode 700 and the files 600 (umask 077), and deleting it or `index --rebuild` loses nothing derived; only the `outbox` table of queued tracker writes (below) is not derived, and `index --rebuild` and a schema change keep it (deleting the file loses it; a rebuild of an unreadable index first keeps the old file as `index.db.corrupt-<time>`). A lock file beside it lets one process at a time create, rebuild
or sync it; a second query waits. Linux only, with no sync
between machines. It indexes issues and PRs with their comments, inline review comments and review bodies (GitHub
through `gh api`: REST issues, issues/comments and pulls/comments with since=, review bodies through GraphQL by PR
update time; GitLab through `glab api`: issues (#N) and merge requests (!N) with updated_after= and their non-system
notes, one call per updated item), the notes of docs/agent-memory and the handoffs that `sessions.py handoffs` lists, archived ones too (a line from another worktree or branch names it; one whose worktree and branch are gone leaves the index at the next sync), the commit messages of the main
checkout's HEAD with the files they touch, and the user and assistant text of Claude Code, Codex, OpenCode and
Antigravity sessions through the readers of scripts/sessions.py (the same filtering: no tool input or output, no
thinking, no injected context; Antigravity: prompts only; Codex and OpenCode subagent threads are left out). Every
stored text (refs, titles, bodies, states, authors, dates, URLs and link targets) passes scripts/redact.py
first, and a source file is kept as a SHA-256 of its path. Sync is incremental: tracker endpoints from
the newest updated time seen, session files, notes, handoffs and the OpenCode database by size and mtime (a changed
file is read again whole and its documents replaced; a file that is gone takes its documents with it; a file that could not be read keeps its old documents and is tried
again), commits from
the last indexed HEAD (all of HEAD's history again when that commit is no longer an ancestor; a failed git log, or one over two minutes, changes nothing; Git may not go to the network, so in a partial clone without the trees commits stay out). A tracker
sync is one transaction, so a failed call (or a GraphQL error) keeps every watermark. GitLab notes of an updated item
replace its old ones and a cleared GitHub review body removes that review, but a deleted GitHub comment stays until
`index --rebuild`, since the since= endpoints do not report deletions; review bodies are read up to 100 per PR. find QUERY matches all
words, and when fewer than 5 threads hold them all, those with any of them follow, each marked `any word` (words of
four or more letters also match longer forms; "quoted phrases" stay phrases), ranks
by bm25 with a title hit worth five body hits, prints one line per thread (an issue or PR with its comments and
reviews, a session, a note, a handoff or a commit) with kind, state, date, title, a snippet and its URL, path or
`sessions.py show ID`, and takes --kind, --state (an issue's or PR's open, closed or merged, which comments and reviews
inherit; a note's Status), --since and --limit. find --open QUERY lists only open issues and PRs / merge requests (with
their comments and reviews) and handoffs outside sessions/archive/ whose Open or Unverified items match; an item is
left out when every `#N` or `!N` it names is closed or merged (one that names none stays; `None.` is no item). Open
issues and handoffs take turns in the list. --kind narrows it to those of issue, pr, comment, review and handoff that
it names (another kind alone is refused), --state is refused with it, and it syncs the tracker whatever --kind says. related PATH lists the commits, issues, PRs, notes, handoffs and sessions
that name a file or folder (backticked paths, touched files, inline review comments) and the issues those commits and
notes name; dupes TITLE ranks issues and PRs by title only (`--titles-file FILE`, `-` for stdin, checks one title per line in one sync; `--json` prints each title with its matches, which `/ap-tasks-from-notes` uses before it creates issues and then proposes `waiting_prefix` / `env_prefix` labels). find, related and dupes sync first (find only the sources
its --kind reads; --no-sync skips it); when the tracker is unreachable they answer from the index and a # line says how
old its issues and PRs are, or that it has none yet. The last # lines name the index, its size and the tracker state;
a status read there is checked on the tracker before a merge or close.

The same sync fills the issue tables (issue #261): `issue` (one row per issue or PR, keyed by its ref `#N`,
or `!N` for a GitLab merge request, with number, kind, title, body, state, state_reason, author, milestone, created,
updated, closed_at, comments, last_comment_at and url) and `issue_label`, `issue_assignee`, `issue_field` (project,
field, value) and `issue_link` (kind closed_by_pr, branch, parent or sub_issue, and target), all keyed by that ref; an
updated issue replaces all its rows. GitHub issues come from one GraphQL query by update time (`filterBy: {since:}`,
50 per page, oldest first, from the newest updatedAt seen; each page is committed with its watermark, so a failure on
page 2 keeps page 1) with labels, assignees, milestone, stateReason, closedAt, comment count and last comment date,
closing PRs, linked branches, parent and sub-issues. Project fields are read apart, from every item of each project
named in config/tracker.json `projects` (none named: no fields), every `fields_interval_seconds` (default 600; `index` always), because a board change does not
update the issue; items of another repository are skipped, items that are PRs of this repository get their fields too. A token without the read:project scope (gh's default) keeps the
fields as they are and the `#` footer says so (`gh auth refresh -s read:project` adds it); a changed `projects` list
clears the fields first, even when the read then fails. An open issue the tracker no longer lists (deleted,
transferred), checked in the same round, gets the state `gone` in its row and its document; one closed during the sync
may read as gone for one round. Queries sync the tracker at most every `sync_interval_seconds` (default 60). A
failed issue query leaves find, related and dupes working on the documents already synced and is named in the footer.
`issue_project` (ref, project) holds every item of a configured board, also one without a field value.

Freshness (issue #274): `search_index.py status` prints JSON with, per dataset, `last_success` (when its last clean sync
started), `last_error` and `error_at` (null: none). The datasets are `documents` (issues, PRs, comments and reviews from REST;
GitHub PR rows), `issues` (the issue rows), `open_issues` (the check for issues gone from the tracker) and
`project_fields` (fields and board membership; null after a changed `projects` list until it is read). `projects` lists the
configured boards (`owner/number`): with none, `project_fields` still gets a `last_success` on GitHub, though no board was
read. `settings_root` is the folder whose config/tracker.json names them, always the main checkout, since all worktrees
share one index; when the worktree it runs in configures other boards, `status` warns on stderr (#286). GitLab fills the
first two. A failure keeps `last_success`, and that dataset is read again on the next sync instead of after
`fields_interval_seconds`; a query that does not sync within `sync_interval_seconds` still names the stored errors in the
footer. `status` neither syncs nor takes the index lock, so a `claims_command`, which `whats-left` runs under that lock,
may call it; any other command of the index (also with --no-sync) would wait for the lock there. `tasks --format json
--meta` wraps the list in an object with `total`, `shown`, the same `datasets` and `tasks`.
The sync prints the GraphQL calls and points used and left on stderr. Per issue it reads up to 20 labels and
sub-issues, 10 assignees and closing PRs, 5 branches, and 20 field values per project item. GitHub PRs and GitLab issues and merge requests
get their rows from the REST fields their sync already reads (labels, assignees, milestone, state), without links (a
GitHub PR on a configured board gets its project fields from the board read; GitLab items get none). `tasks` answers from these tables only (after the usual incremental tracker sync, or none with
--no-sync): --state (default open, closed, merged, gone or all), --kind (default issue), --status (the project field Status), --field
NAME=VALUE, --label (all must match), --waiting WHO and --env NAME (labels with config/tracker.json `waiting_prefix`,
default `waiting:`, and `env_prefix`, default `env:`), --assignee, --milestone, --updated-since, --created-since,
--closed-since, --text (words of the issue, its comments or reviews), --sort updated|created|number (newest first),
--limit (50) and --format table|json; names and values match without case.

scripts/usage_ledger.py (shared command /ap-usage) keeps the project's token usage in reports/usage/, committed in
the project: `update` appends each complete local day since the ledger's last day (the first run takes the last 30
days), deduplicating Claude message IDs across forked transcripts, persisting finished `/ap-parallel` run quality
summaries into `runs.csv`, and folding one-shot external review usage (`<git-common-dir>/agent-pack-review-usage.jsonl` for
Codex `--ephemeral`, OpenCode and Antigravity) and session-aware cross-check attempt usage into `clients.csv`; `report NAME:FIRST:AFTER_LAST ...` compares periods, `detail FROM [TO]` breaks down live Claude Code transcripts
by command, trigger, context size, subagent run, Bash call, work vs. rework & reviews and `/ap-parallel` fleet runs. Claude Code deletes transcripts after 30 days, so run
`update` at least every three weeks; past rows are never rewritten, and a method change starts new columns or a new
file. Claude Code goes into daily.csv, segments.csv and subagents.csv in list-price dollars, Codex (rollouts under
CODEX_HOME), OpenCode 2 (its database) and one-shot external reviews (from `<git-common-dir>/agent-pack-review-usage.jsonl`,
covering Codex `--ephemeral`, OpenCode and Antigravity reviews; `requests` is the model requests the client names, else its
tool calls plus one, else Claude Code's turns; every run has a row with its `status`, failed ones included, but a run whose client reported no tokens, such as a timeout, adds nothing) into clients.csv in tokens; interactive Antigravity
sessions keep no readable token counts and are not counted. A session counts when it started in the checkout or a worktree from `git worktree list`, or in a removed
worktree named <checkout>-* next to the checkout unless a longer-named existing sibling (another repository) claims it.
External cross-check attempts record their session ids even without `reuse_sessions`, so replaced or temporary OpenCode
sessions can be attributed. The daily ledger prefers native tokens within each attempt's interval and uses runner tokens
when matching native usage is unavailable (including ephemeral Codex). One-shot reviews use their own ledger records;
older attempts without session provenance, interactive Antigravity and runs without reported tokens remain incomplete.
daily.csv marks the days
as done: update reads every source first (an unreadable OpenCode database stops it before anything is written), then
rewrites each file whole through a temporary file and os.replace(), daily.csv last, with a row for every day of its
window (zero on a day without use); rows of the other files after the marked day, left by an interrupted update, are
dropped and written again, and a lock on reports/usage/ keeps two updates apart. report reads rows up to the marked
day and divides by the calendar days the ledger covers; clients.csv has a `none` row on a day without Codex or
OpenCode use and starts with the pack's first update, so a ledger begun earlier has no rows for them before that (user
decision 2026-12-15: no backfill). The first `update` writes reports/usage/README.md with the method; the prices are `prices` of config/usage.json.

config/check-levels.json (project-owned, from templates/check-levels.json) sets the check levels 0-5 of a change, which
step 7a of ap-docs-sync-before-push and `/ap-cross-check` use; `scripts/check_levels.py` prints them
([check levels](cross-check.md#check-levels)).

scripts/review_package.py prepares the changed files, matching rules, callers and diff of a range for the prompt of
`cross_check.py review`, when `review_package.enabled` of config/cross-check.json is true (off by default;
[review package](cross-check.md#review-package)).

scripts/run_usage.py keeps one record per agent run in `<git-common-dir>/agent-pack-run-usage.jsonl` (private to the
machine, never committed): role, task, check level and reason (`--task`, `--level`, `--reason` of `cross_check.py
review` and `start`), model and effort, fresh, cache read, cache write and output tokens, requests, first and largest
context, characters of input by source, files read again, large outputs, the size of the reviewed diff and the counts of
findings. It holds sizes, kinds and file paths, never the text of a command or its output; from a shell command only words that are
tracked files count as paths. The one text about the code is the short `defect` of a finding the coordinator records. `cross_check.py` writes the
record right after each external run, from the client's own output, so nothing depends on finding a log later; Claude
Code subagents are recorded by the SubagentStop hook, which runs with `async` and waits up to 15 seconds for the
transcript to stop growing, since Claude Code writes it asynchronously. A subagent that is resumed is recorded again and
the later line replaces the earlier. What a client does not report is null: single requests of Codex with
`--ephemeral` and of Antigravity, so their context is unknown and `requests` (tool calls plus one) is marked estimated; input by source
of a Claude Code round whose transcript is not found, and sizes Antigravity leaves out.
`run_usage.py baseline --days N` reports coverage, totals and same-range comparisons with answered-variant counts;
marginal confirmed IDs account for earlier recorded rounds outside the period.
`run_usage.py findings RUN --file FILE` attaches the adjudicated findings of a review, each with its verdict, weight,
status and reference; `cross_check.py review` prepares that file from the JSON list in the reviewer's answer
([how](cross-check.md#record-what-became-of-each-finding)). `run_usage.py reviews [--days N]` counts them per reviewer,
model and effort, in the review benchmark's columns. See
[usage configuration](configuration.md#configusagejson).
`run_usage.py report [--days N] [--task TEXT]` lists the runs; `run_usage.py outcome RUN --confirmed N --rejected N
[--fixups N]` adds what became of a review's findings as counts, which must agree with its recorded verdicts. The records overlap with the ledger above, which does not read
them, so never add the two. Settings: config/usage.json ([configuration](configuration.md#configusagejson)).

The optional wiki skill creates llm-wiki/ on first ingest (raw/ sources, wiki/ articles). Never ingest agent
configuration, product docs or secrets. Ordinary wiki queries do not write files.

## Usage windows

`python3 -B scripts/usage_windows.py [CLIENT ...] [--json] [--max PERCENT]` shows, for Claude Code, Codex and Antigravity,
the used percent of the five-hour and the weekly window and the local time each resets. It asks the clients themselves,
without a model run. With `--max` it exits 1 when a window is used to the percent or more. Windows that cannot be read
exit 2 and never count as free. Use it before a large batch of agent runs instead of reading each client's own output;
`review_bench.py run` asks it before every review ([review benchmark](review-benchmark.md)).

## Parallel work

Which form fits several tasks (one session, subagents, a second session, `/ap-parallel` or its `--queue`) is decided by the
always-on rule `.agents/rules/parallel-work.md`, the only place with the table of forms. The session proposes the form
unasked; a second session and both modes of `/ap-parallel` start only after the user's yes (a [manager session](#the-manager-session)
has it for sessions).

Queue mode records the approved project policy at initialization (`--policy-root`, `--pr-base`), then uses `next-actions` for read-only claim advice, `verify --record` for immutable task Git facts and applicable checks (its `next` list is the remaining commands of that task with their values filled in), `record-check` and `question` for evidence, `report` for the end-page facts, and `publication` for conservative local eligibility. The coordinator still dispatches native agents, checks shared resources, evaluates semantic findings and obtains required decisions. Review coverage is tracked by `review_coverage.py record/report`, which verifies base and commit ancestry; `suggest` proposes a minimum check level from changed paths and configured risky patterns. These scripts never publish or merge.

The shared ap-parallel command (/ap-parallel; Codex: $ap-parallel) takes a numbered plan and keeps its IDs. For each
item it writes down the files the item will change (its write set), the items it needs, and the resources it shares with
others: contracts, schemas and migrations, ports, and the changelog, version and generated sync files. Groups that share
nothing and do not depend on each other run in the same wave. Shared outputs are written only in the integration step.
After one approval of the waves, Claude Code starts one background subagent per group (at most `max_groups_per_wave` of
a wave at a time, from `config/parallel.json`, default 3), with `isolation: "worktree"` on the call. Each worker gets a
brief: tasks, goal, why, context, bounds, base, acceptance and checks. A worker asks blocking questions through
SendMessage, tagged `[Q<n>][<group>][T<ids>]`, and goes on with what the answer cannot change; when a commit changes a
shared contract, the session sends a `[contract]` message to the running workers that use it. A worker commits only on its own worktree branch. The session keeps a board by
group, agent, task, state, review and question, rereads each diff and reruns the checks, dry-runs `queue_state.py merge-check` (`git merge-tree --write-tree`) against `HEAD` and pairwise between ready branches without touching the working tree, and merges a branch only after
the user agrees. Each item also gets a risk (schema or migration, security, public API or contract, CI, a large diff,
code the tests hardly cover). At the approval the session explains every item in plain words and proposes a review
tier per group: low (one review on the step `parallel.review-low` of `config/agents.json`),
normal (the step `parallel.review`; the template: the ap-reviewer subagent for low, Claude Code's /code-review for normal) or high (also
`parallel.review-2`, by another agent); the user picks them, and the whole wave after the merge can be picked too.
A review runs `scripts/cross_check.py review --tier <tier> --mode group --ref <branch> --since <base> --author claude --output <file>`, which picks the steps and the check level from `review_tiers` of config/parallel.json, before the merge question
(config/commands/ap-parallel/review.md). Every question to the user, from
a worker or before a merge, stands on its own: context, what blocks, the options with their consequences and a
recommendation. It never pushes. Codex, OpenCode and Antigravity run the groups one after another with the same brief
and board. Both modes, and /ap-one-by-one, report their progress with `scripts/run_progress.py` (start, line, task,
review, current, finish; one JSON file per run in `~/.claude-fleet/runs/`, written atomically) when it exists, and the
Fleet panel of the fleet-board plugin shows it as its Пускания block and in the line above the prompt
(docs/fleet-board.md → *Runs (Пускания)*); without the script the commands skip those calls. The file also keeps the
run's timeline (`events`); `run_progress.py show --run ID` prints it and flags a `running` run idle for two hours as
probably interrupted.

`/ap-parallel --queue <source>` is the queue mode for a long task list the user does not want to approve item by item.
It classifies each task as CLEAR, RISKY, BLOCKED (needs a user decision not recorded) or EXTERNAL (needs another person,
data or production access). CLEAR tasks run unattended in lines: one worktree and branch per line, created by the
session with `git worktree add`, one background subagent (and at most two continuations when its context fills up, `STATUS: PARTIAL`) and one commit per task, a review of each commit by its review tier
(low: one review on the step `parallel.review-low`, or only the ap-reviewer subagent (another client: its own reading) in a project without config/agents.json; normal: the step `queue.task-review`, `scripts/cross_check.py review --tier <tier> --mode queue`;
in the template the ap-reviewer subagent for low and Claude Code's /code-review for normal; high: also a second review on
`parallel.review-2` by another agent), blocking findings fixed as the next commit of the line (on Sonnet at every tier when each finding names the place and the expected result and none needs a design choice, else on the tier's model). RISKY
tasks run the same way on held branches that are never pushed; the end page gives the cross-check line for each. Task
agents are the `ap-task-implementer` subagent with a short brief when the project defines it (a general-purpose agent with
the full brief otherwise); one that needs a decision returns `STATUS: NEEDS_DECISION` and changes nothing; questions are
asked together at the end, or earlier when a line has nothing else to run. After the approval nothing waits for the user
that does not need them: with `autostart` (`clear-and-held` by default; `clear` asks before held lines; `off` asks
before every new line, fixup or task whose wait ended) the next task of a line starts at once, and with `fill_slots` a
free slot (up to `max_lines`, default 6) gets a new line for a task whose needs are met and whose write set and shared
resources overlap no running line; each start is one line of output. Never started automatically: BLOCKED and EXTERNAL
tasks, anything that needs a push, merge or pull request (except the clear line's pushes that `push` allows and, with
`push: pr`, its pull request), a write on a shared environment such as staging, anything on production, a task
overlapping a running line. Queue initialization rejects malformed task fields, and review recording requires non-negative integer counts.
With `review_routing` the reviewer's blocking and fix-before-deploy
findings become the next fixup task of the line, its low findings one fixup at the end of the line (reviewed at the highest tier of the tasks they came from), and findings that
need a decision end-of-run questions. `prechecks` are read-only checks of a few seconds (an agent or a command,
`timeout_seconds` default 60) that run right after a task's commit when the commit's files match their `paths` or the
task's text or plan block names one of their `keywords`; GO or BLOCKED goes into the queue file and the task's note in
the run's progress, and BLOCKED becomes a question. A task with `waits_for` (another branch merged) starts by itself
when the event fires: the client's event mechanism when it has one, else a background watcher (Claude Code's `Monitor`
or a background shell loop on `gh pr view`, every `wait_poll_minutes`, default 3); the user is never asked to poll.
Per-line test resources are off by default: `line_setup` and `line_teardown` (shell commands run when a line's worktree
is created and when the line ends) and `line_env` (environment variables every test command of the line runs with), with
the placeholders `{line}`, `{line_id}`, `{worktree}`, `{project}` and `{run}`, give each line its own database or port,
so `test_lock` may be null for those tests; a line whose setup failed falls back to the shared resource under
`test_lock`, and the end page says so. All bookkeeping (queue file, briefs, the patches of the fails-on-old-code proofs,
review and precheck reports, end page) lives in the run folder `~/.claude-fleet/runs/<run>/` (`FLEET_HOME` moves it;
`run_progress.py path` creates it), not in a scratchpad or `/tmp`, so a reboot loses nothing; each queue run first calls
`run_progress.py clean`, which removes the folders of runs finished more than `keep_days_done` (7) days ago and of
unfinished runs idle more than `keep_days_stale` (30) days, using each run’s project settings (the saved starting policy when its worktree was removed, and pack defaults for legacy runs without a known project), never a run being written or changed in the last day, and
`finish` prints the folder and when it will be removed. The run ends with one page (`end.md` in the run folder): commits
per line, review and precheck results, test resources per line, what started automatically, compare or pull request
links, held branches with their cross-check lines, waiting tasks and every question. Settings are in
`config/parallel.json` (project-owned, copied from `templates/parallel.json` when absent; without it, or without a key,
the defaults apply, so an older project file keeps working and an upgrade marks it REVIEW): `risky` (`paths` globs and `keywords`), `max_lines`, `max_task_starts` (3) and `max_fixup_rounds` (2) (a task that
reaches either becomes `needs_decision` instead of looping; 0 turns it off), `autostart`,
`fill_slots`, `review_each_task`, `review_routing`, `push` (`hold`; `backup` to push the clear branch as a backup;
`pr` to push it once its line is done, every task `done`, every review and fixup finished, every precheck GO and the
branch's step 7a review passed,
checked when the line's last event ends, and only after a successful push open its pull request to `pr_base`, which
only the user merges, after the external review of step 7a of the ap-docs-sync-before-push skill (`review_before_merge`); a BLOCKED precheck, an open question or a line that only ended for teardown publishes nothing,
and the end page says why; a failed push gives the reason, the local branch and its SHA and no compare link; the compare link is given only
for a pushed branch whose pull request creation failed or is not supported, with the reason; held branches never), `pr_base`, `worktrees_dir`, `test_lock` (a command prefix only for the test commands that use the
shared database, port or service, never for tests on a line's own, a disposable or no shared resource; always with an
acquire timeout on a path every worktree shares, such as `flock -w 600 -E 75 "$(git rev-parse
--git-common-dir)/<project>-tests.lock"`, so an agent whose lock stays busy for 10 minutes reports BLOCKED, "lock busy
for 10 min", instead of waiting forever), `line_setup`, `line_teardown`, `line_env`, `checks`, `prechecks`,
`constraints` (free-text rules every brief carries), `cross_check_command`, `wait_poll_minutes`, `stale_hours`, `keep_days_done` and
`keep_days_stale`, `tier_models` and `review_tiers` for both modes and `max_groups_per_wave` for the default mode; the command documents each key.

A PostgreSQL project gives each line its own test database like this (the commands are the project's, run by the session
in the line's worktree): `"line_setup": "createdb -T app_test_template app_test_{line_id}"`, `"line_teardown": "dropdb
--if-exists app_test_{line_id}"`, `"line_env": {"POSTGRES_DB": "app_test_{line_id}"}`, with its tests reading the
database name from that variable and a template database migrated once (or a `line_setup` script that creates and
migrates it). The tests that use only that database then need no `test_lock`; tests that still share something (a port,
an external service) keep it. Shared commands are generated as explicit-only skills (`disable-model-invocation: true`,
Codex `allow_implicit_invocation: false`, denied in OpenCode) unless `invocation.auto_commands` names them; with
`ap-parallel` not named there, the model only proposes the queue mode in one line (tasks, lines, risky count, rough number of agents) and the user starts it by typing
the command.

Worker worktrees start from the current `HEAD` only with the Claude Code setting `worktree.baseRef: "head"`. Put it in
`.claude/settings.local.json`, or pass it for one session with `claude --settings '{"worktree":{"baseRef":"head"}}'`.
The default `"fresh"` uses the remote default branch, and the setting does not accept a branch name. Uncommitted changes
never reach a worktree, so the command needs a clean tracked tree. Worktrees with changes stay under
`.claude/worktrees/`, which the pack's `.gitignore` ignores and doctor checks.

Parallel sessions are different: two or three sessions (one client or several) the person runs in one project at the
same time. The always-on agent-memory rule gives them four points: each session works in its own Git worktree and the
main checkout belongs to one; numbered entries in shared files (decision numbers, migration heads) are checked against
the integration branch after a fetch before a merge; writes to a shared environment (staging, a shared database) come
from one session at a time, the one the person names; and ap-handoff fetches and reads the day's handoffs of the other
sessions first, so it does not report as open what they closed.

### Parallel sessions

scripts/session_guard.py enforces the first point for Claude Code, Codex and OpenCode (user decision 2026-12-18: by a script, not by messages
between sessions). As a PreToolUse hook of the editing tools and Bash it notes who holds a checkout or worktree: the first
session that edits a file in it, or runs a git command that changes it (add, commit, checkout, reset, stash and the like).
The folder of the file counts, not the one the session started in. Another live session is refused there and gets a
`git worktree add` command, so it goes on in its own worktree without waiting for the person; nothing is moved or
stashed. A session is its process, so /clear keeps its folders and its subagents share them, while one session resumed in
two live processes counts as two. A git preview (`--dry-run`, `clean -n`, `apply --check`) holds nothing. The folder is free once the
process ended (changes it left uncommitted are named to the next session) or once it changed nothing for
`sessions.idle_minutes` and left nothing uncommitted. Files that Git ignores hold nothing. `worktrees.py --gc` and
`tidy.py` remove a merged worktree by the same rule: one long-running Claude Code process would otherwise hold every
worktree it ever edited. Right before each removal they read the holders a last time and, under the same lock of the state
file, write themselves as the folder's holder, marked `removing`; the lock is free again while Git removes the folder. A
holder that comes back is in the records before that read and keeps the worktree (`kept: PATH (REASON)`), or its edit is
refused, also with `same_folder` `warn`, by a message that names the folder and gives a `git worktree add` command. The lock is
waited for at most 2 seconds: `tidy.py` and `--gc` then keep the worktree and say that the records are locked, and the hook
lets the call through without a record, as for any problem of its own. The mark of a removal that was killed counts for
nothing; that of a running one stays however long Git takes, another `tidy.py` or `--gc` keeps the worktree meanwhile, and
`session_guard.py release` refuses to drop it. With `same_folder` `off` no holder is recorded and nothing is refused.

The hook also names, once per session, a file that another worktree changed since its merge base, before the edit, or at
`git commit` for files changed through the shell. Git is the source, so the changes of Codex, OpenCode and Antigravity
count too, but Antigravity has no session-guard hook yet. An edit through the shell (sed, a script) is seen only at the next git command.
`python3 -B scripts/session_guard.py status` lists the holders, and `release [FOLDER]` frees one when the person decides so.
The state is `<git-common-dir>/agent-pack-sessions.json`, on this machine only.

OpenCode gets the same refusal and warnings from the pack's plugin .opencode/plugins/agent-pack-session-guard/index.ts (a
pack file), which checks `edit`, `write`, `patch` and a `shell` command with git before they run. A refusal is an error the model reads; a
warning is added to the result of the session's next tool that completes. One OpenCode server runs many sessions, so the
holder is the main session, whose subagents share its folders, and not the process. The end of a session does not show
while the server runs: one that changed nothing for `sessions.idle_minutes` counts as ended, also when it left
uncommitted changes, which are then named to the next session. AGENT_PACK_SESSION_GUARD is read in the server's
environment. There is no text at session start (see the cards below). When the script fails or does not answer in 8 s, the tool runs.

Codex uses a generated PreToolUse hook for `apply_patch` and `Bash`. Approve the new hook in `/hooks`.
A standalone CLI process owns its checkout, while an app-server thread has its own identity and idle lifetime.
The hook checks Git-changing shell commands and patch file paths, and returns a refusal or a warning through
the native hook output. The guard has fixture-based tests. A live CLI and shared app-server test remain open.

An issue goes to one branch (user decision 2026-12-18). `python3 -B scripts/session_guard.py claim N` takes it for the branch
of the current folder, or exits 1 and names the branch that has it; several numbers are taken all or none. It is a command,
so every client can use it; `unclaim N` gives an issue free. The claim belongs to the branch, so it outlives /clear and a
handoff. It ends when the branch was merged with a merge commit or deleted, or after `sessions.claim_hours` without an edit
or a commit on it by any client (uncommitted files count by their modification time, a deleted one by its folder's; a squash merge is seen only then). On the integration branch the claim belongs to the Claude Code session until
it is claimed again in the folder of its branch; another client makes the branch first. In Claude Code, Codex and OpenCode an edit on a branch
whose name starts with a number (`fix/123-title`, `chore/12-13-tidy`; not a date) claims it by itself; a taken issue is then
only named, since the number is a guess. SessionStart, `status` and `sessions.py issues` name the claims.

Each Claude Code session learns what the others do (#342, approved 2026-12-30). At SessionStart it gets a card of every
other live session of the repository, in about 10 lines and then "and N more" with the issues those sessions work on:

```
Other live sessions in this repository:
- feat/123-title, pid 4242, in /path/to/worktree, last change 6 min ago
    now:  #123 title
    next: #130, #131
    done: #122
Do not start on the issues they do now. Those under next are only planned: prefer others. Do not edit in their folders, use a worktree of your own.
```

- A session is live while its process runs, however long ago its last change was. Its folder is named while it holds it.
- `now` is the claims of its branches. An issue is on one card: that of the session that holds a folder of the branch, else
  of the one that claimed it. A claim whose branch has no live session is listed below the cards, as before.
- `next` comes from `session_guard.py plan N...` (`unplan N...`). A plan is a warning and no lock: who claims a planned
  issue, by `claim` or by an edit on a branch with its number, is told who planned it and goes on. The session's own claim
  turns its plan into work. Plans end with the session's process, so they outlive /clear. A client other than Claude Code
  can plan in a folder that its session holds.
- `done` is what the session finished while it lived: its branch came into the base with a merge commit (also when the
  branch was deleted afterwards and the merge commit names it), or `session_guard.py done N...`, needed after a squash or
  fast-forward merge, which Git does not show. It is seen once the base was fetched. A merged claim leaves the state file.
- At the next user message (UserPromptSubmit) one short text says what another session claimed, planned, finished or gave
  up since the last text; without a change there is no output. The end of a session is no news, and neither is a new
  session that goes on with the same branch.
- Titles come from the local cache of `search_index.py`; the hook makes no network call.
- A project that keeps its claims elsewhere sets `sessions.cards_command`
  ([format](configuration.md#the-cards-of-a-projects-own-register)); its cards then stand in place of the pack's, also for the news, and the
  folders that others hold are named as before. When the command fails, takes over 3 seconds or prints something else,
  the start shows the folders and the pack's claims as plain lines, and the messages of the next 10 minutes do not ask it again.

Only Claude Code shows cards and news. The sessions of the other clients are on them once they changed a folder. Checked 2026-12-30: Codex
documents SessionStart and UserPromptSubmit hooks with `additionalContext` ([hooks](https://learn.chatgpt.com/docs/hooks)),
so it could show both; the generated .codex/hooks.json does not connect them yet and nothing was tried live. The OpenCode plugin
pages read name no session-start hook; the pack's own context plugin already adds text to a model call and could carry the cards.
There, `session_guard.py status` lists folders, claims and plans.

A session may ask the holder of an issue to hand it over (user decision 2026-12-22: the minimal version, with the user as
arbiter). `session_guard.py transfer-request N --reason TEXT` stores the request with the claim in the shared file, so
the guard hook of every client (Claude Code, Codex, OpenCode) shows it to the holder at its next edit or shell call, and
again every 5 minutes until it answers; Claude Code may also send it with SendMessage, which is only a hint, since the
file is the record. The holder answers `transfer-answer N yes|no --reason TEXT`. A yes needs a worktree without
uncommitted changes, checked in the folder the holder holds (commit first, or save `git diff HEAD --binary --no-renames > FILE` of it and pass `--patch PATH`: the patch must equal what `git diff HEAD --binary --no-renames` gives there now, and a path staged and then changed again in the work tree is refused too (run `git add -u`, or commit, and save the patch again); an untracked file is committed or added with `git add -N` first; the requester is told). The folder is the worktree where the holder's branch is checked out now, also after a `git worktree move`; when none is found, the answer is refused. A yes that goes through moves the
claim to the requester in one step; the holder stops, and the requester continues from the holder's branch. After a no the
requester may `transfer-appeal N --reason TEXT` once; the answer to the appeal is final, and a third round (a second
appeal or a new request from the same requester, also after another session asked meanwhile) is refused, and a new session of the holder (`claim N` again) keeps the request. A final refusal no longer applies once the holder changes, and negotiations survive only the renewal of a live claim (by `claim N` or by an edit), not a claim or an edit after the claim ended. Only the holder answers and only the requester appeals; one
request is open per issue. The reasons are one line of up to 500 characters. Nothing is granted by itself: when the holder
does not answer within `sessions.transfer_answer_minutes`, or says a final no while the requester still has priority, the
requester asks the user one question that gives both reasons (`status` lists the open requests; the user may `unclaim N`).
A holder that ended is not asked: its claim expires as before. A subagent never answers by itself: its parent session
answers for it, and in /ap-parallel the coordinator negotiates for the workers, which talk only to it. Ordering of
reasons, conditional answers, counter-offers and a board row for requests wait for real cases.

The settings are `sessions` of config/agent-pack.json ([configuration](configuration.md#configagent-packjson)).

Claude Code's built-in `/batch` fits one uniform mechanical change across many places: it splits the change into 5 to 30
units, and each unit's worker opens a pull request. ap-parallel only points to it. Agent teams are not used: they are
experimental, teammates share one checkout without worktrees, a resumed session does not bring them back, and while
teams are enabled every named subagent starts as a teammate. Checked against the Claude Code docs (sub-agents,
worktrees, agents, agent-view, agent-teams, commands) on 2026-11-18 with Claude Code 2.1.327;
reports/cross-check/2026-11-18-2106-parallel-orchestrator/final-result.md has the comparison.

### The manager session

`/ap-manager` gives one Claude Code session the role of the manager: it hands out the work of the project, follows it,
brings the branches together and reports in one place, and writes no product code unless the user asks. Giving the role is
the permission to start, move and close every Claude Code session of the repository, also those the user started; other
permissions stay as they are (user decision 2026-12-31). config/commands/ap-manager.md says how it works, this section what
`scripts/manager.py` checks. Sessions of other clients are neither listed nor counted.

- `take` marks the session as the manager in agent-pack-sessions.json, one per repository; the session cards and
  `session_guard.py status` name it. While another live session has the role, `take` refuses. The first manager is
  `<project>-Manager`, a successor counts up from the name of the one before: `-1`, `-2`.
- `status [--json]` lists the live sessions with their issues and running work, the issues whose session ended, the free
  slots, the usage verdict and the load of the machine. The sessions come from the client's own records
  (~/.claude/sessions/<pid>.json), an internal file: when the manager does not find itself there, it starts nothing. A
  headless run (`claude -p`) that a session started in its tmux pane counts as its work, not as a session; it still counts as one without /proc, outside tmux, after
  its shell ended, or when its session belongs to another repository. A session whose folder was removed still counts; when its repository is not known, nothing starts or closes.
- `start --name NAME --folder DIR --prompt-file FILE` runs AGENT_PACK_NEW_SESSION in the folder. It refuses without a free
  slot, from `stop_at_percent` on, and when the usage is unknown or a session cannot be read. `--replaces SESSION` leaves the session that is closed
  afterwards out of the count. `invocation.new_session` does not matter here, only for the hand-over.
- `close SESSION` ends the tmux session of a finished session. It refuses, with every reason, unless the session is idle,
  nothing runs in it, its tmux session has no other pane, its folders are committed and pushed, and its issues are given
  free or claimed by another live session. It looks twice, the second time right before the end. It needs /proc and tmux: elsewhere the user closes sessions.
- `hand-over` frees the role and prints the `new_session.py --name` command for the successor (at `invocation.new_session: propose` with `--confirmed`,
  at `manual` only the name). From `handoff_at_percent` on it
  refuses, since the next session has the same limit: the manager writes its handoff and stops until the user wakes it.

Only windows of the whole account count for the marks; a full window of one model is named. Limits: `manager` in
config/agent-pack.json ([configuration](configuration.md#configagent-packjson)).

With a register of the project's own (`sessions.cards_command`) the `now` and `next` of its cards count as the issues and
plans of the session with that `pid` or Claude Code session ID. `close` then waits until the register gives the issue to
another live session or to none. The cards show live sessions only, so `status` notes that the issues of a stopped one are
to be looked up in the register. A card with a `pid` belongs to that process only. One without a `pid` whose session is not found
belongs to the session on its branch (the ID changes with `/clear`): it keeps that session open and is no proof that
another one took the issue over. Without a branch either, `status` only names it, so give the `pid`.

## Official format references

Checked 2026-10-26; subagent pages rechecked 2026-10-27:

- [Codex skills](https://developers.openai.com/codex/skills/)
- [Codex configuration](https://developers.openai.com/codex/config-reference/)
- [Codex subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents)
- [Claude Code subagents](https://code.claude.com/docs/en/sub-agents)
- [Claude Code rules and AGENTS.md imports](https://code.claude.com/docs/en/memory), checked 2026-10-28: .claude/rules
  follows symlinks, rules without paths load at startup, and an @AGENTS.md import loads AGENTS.md with CLAUDE.md
- Antigravity [rules](https://antigravity.google/docs/rules/), [skills](https://antigravity.google/docs/skills/),
  [subagents](https://antigravity.google/docs/subagents/), [MCP](https://antigravity.google/docs/mcp/),
  [headless](https://antigravity.google/docs/cli/headless/), [permissions](https://antigravity.google/docs/permissions/)
- [OpenCode rules](https://opencode.ai/docs/rules/)
- [OpenCode skills](https://opencode.ai/docs/skills/)
- [OpenCode commands](https://opencode.ai/docs/commands/)
- [OpenCode agents](https://opencode.ai/docs/agents/)
- [OpenCode MCP](https://opencode.ai/docs/mcp-servers/)
- OpenCode [config](https://opencode.ai/docs/config/), [agents](https://opencode.ai/docs/agents),
  [permissions](https://opencode.ai/docs/permissions), [MCP servers](https://opencode.ai/docs/mcp-servers) and
  [skills](https://opencode.ai/docs/skills), checked 2026-11-25
