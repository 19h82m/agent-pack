---
name: ap-handoff
description: "Write a session handoff to docs/agent-memory/sessions/ so another client or model can continue the work"
---

Use the user's task input as command arguments; interpret $ARGUMENTS as that input.

Write a handoff for the current session. Optional focus or topic from the user: $ARGUMENTS

When to write one (also unasked, and say so in one line): at a context checkpoint, a natural task boundary, before switching client or model, or before a long wait. In Claude Code with `context.transition: clear`, the first threshold (40% of the 400k reference, 160k by default) prepares a handoff and keeps work going. At the second threshold (45%, 180k), start no new work, finish the active step, wait for running work, and prepare the clear transition in step 9. Use the same handoff file per topic and day in this session. Background work can survive `/clear`, so record it under Work in flight and wait for it before preparing automatic loading. Projects using `new_session` keep step 10's launcher workflow.

1. Collect facts from this session and the repository: start with `python3 -B scripts/sessions.py handoff-facts --write docs/agent-memory/sessions/YYYY-MM-DD-<topic>.md` (the name of step 3; without `--write` when you update this session's own file; prints the exact branch, full HEAD SHA, working-tree status, uncommitted diff stat, recent commits and today's handoffs, and the ready-to-paste sections `## Branches and PRs` (every worktree and every recent local branch ahead of its upstream or without one: pushed / ahead / behind, PR number, base, state and CI rollup; `-` and a note line without gh or a GitHub tracker), `## Working tree` (per worktree) and `## Checks`, so exact identifiers are never re-summarized from memory). `--write` creates the file with the structure of step 4: the `Date`, `Branch` and `Working tree` lines and those three sections filled in (of `## Working tree` only the worktrees that are not clean; none: no section) and every other line left as its `<...>` text; it refuses a file that exists. In the file, drop the Branches and PRs rows that are merged or not this session's, replace the one `## Checks` placeholder line with every check you actually ran and its result, and replace each `<...>` line of the narrative sections (Goal, Work in flight, For the user, Done, Decisions, Open, Unverified, Next step, Resume, memory notes). Never retype a SHA or a table row: when you update your own file, paste the printed sections verbatim. If earlier turns were compacted out of your context, recover them with `python3 -B scripts/sessions.py show ID` (Claude Code, Codex and OpenCode; Antigravity: your prompts only). Do not guess what you did not observe. Then run `git fetch` and `python3 -B scripts/sessions.py handoffs`, and read today's handoffs written by other sessions: do not list as open what they closed, and repeat their open items only where this session touched them. Run `python3 -B scripts/sessions.py issues` too: an open item that already has an issue is written with its number (step 7), and an issue this session closed or created goes under Done.
2. Durable sources first: a plan, brief, task file, queue file, screenshot or decisions list the next session needs and that lives only in the session scratchpad or `/tmp` is copied into the durable run folder (`python3 -B scripts/run_progress.py save --run ID --name <file> --from <src>`, under `~/.claude-fleet/runs/<run>/`) or into `reports/<topic>/` (untracked is fine) and linked from the handoff; never leave a handoff pointing only at `/tmp` or an ephemeral scratchpad.
3. The file is `docs/agent-memory/sessions/YYYY-MM-DD-<topic>.md` (today's date, short kebab-case topic), created by step 1's `--write`. Update an existing file only if this session wrote it and you can see that in this conversation (or in `scripts/sessions.py show ID` for this session). Any other file with that name belongs to another session, even with the same topic: never overwrite it; add `-2`, `-3` to the new name instead.
4. Use exactly this structure (`--write` reads it from here); write `None.` for empty sections:

```markdown
# <Topic>

Date: YYYY-MM-DD
Client: <Claude Code | Codex | OpenCode | Antigravity>, <model if known>
Branch: <branch> @ <full commit SHA>
Working tree: <clean | dirty: N changed or untracked files>
Continues: <file name of the earlier handoff this one continues, or leave the line out>

## Goal

<what the user wanted, 1-3 lines>

## Work in flight

| What (agent, line, run) | Worktree / branch @ commit | Task | State | How to pick it up without this session |
|---|---|---|---|---|
| <one row per background agent, cross-check run, CI run or wait still running at handoff time> | | | | <e.g. `git log origin/<base>..<branch>`, the run folder, the progress board> |

## Branches and PRs

<pasted verbatim from `sessions.py handoff-facts`: | Branch @ commit | Worktree | Pushed | PR (base, state) | CI |; keep the branches this session made or changed that are not merged yet; the next action and who takes it go under For the user or Next step>

## Working tree

<from `sessions.py handoff-facts`: the rows of the worktrees that are not clean; leave the section out when every worktree is clean>

## For the user

- [ ] <only actions the user takes: push command, PR or compare link with the base, merge when green, files to copy, decisions to give — each with its link or command>
- [ ] <Proposed issue (step 7): title — the Open or Unverified item it carries, labels; or None.>

## Done

- <change, with file paths or commit hashes>

## Checks

<the facts' `## Checks` placeholder replaced by: - `<command>` — <passed | failed (exit code)>; only checks run in this session>

## Decisions

- <decision> — <why, and who decided>

## Open

- <one unfinished task, failing check or unanswered question per bullet, which can be closed on its own; keep task IDs or issue keys in its text; an item kept in an issue ends with `-> #N`>

## Unverified

- <claim in this handoff that was not checked, and how to check it>

## Next step

<the first concrete action for whoever continues>

## Resume

<a ready-to-paste first message for the next session, enough on its own: the project and the goal in one line; this file's path and the durable sources to read, with sections or line ranges; the worktree and branch to work in and the first commands that show its state; the order of the next steps up to the point where the user is asked (push, PR, a shared environment); the defaults the session follows for unanswered questions; what it must not start without asking; the language to talk to the user in>

## Suggested memory notes

- <durable decision or agreement worth a docs/agent-memory/ note, or None.>
```

5. Only when the session read or changed data in a shared environment (a shared database, files on a server, an external service), not just the repository: read `config/commands/ap-handoff/data.md` and follow it. A session without such work uses the structure unchanged. Only in the manager session (`/ap-manager`): read `config/commands/ap-handoff/manager.md` and add its section.
6. Keep it under about 100 lines (about 120 with the data sections); the tables replace prose. Empty *Work in flight*, *Branches and PRs* or *For the user* are `None.`. When Open leaves two or more tasks, Next step names the form of work that `.agents/rules/parallel-work.md` gives them. Never list a check you did not run, and put an assumption under Unverified instead of Done. Link files and commits instead of pasting code, logs or transcript excerpts. Never include secrets, tokens, credentials or personal data.
7. Issues. A handoff holds the session's state and the items for the next one or two sessions; an item that will outlive them (backlog, a plan, a bug, an Unverified claim already carried by two handoffs) belongs in the project's issue tracker, so that it survives without the handoff (in a repository that ignores its handoffs, the issue is its only durable copy). Read `config/tracker.json` (defaults `kind` auto, `create` ask):
   - `create` ask: list each such item under *For the user* as a Proposed issue (title, the item, labels such as P0-P3 or bug when the tracker uses them). Create it only after the user says yes, with `gh issue create` or `glab issue create` (body: the item, why it is open, its handoff file name and date, and the facts the next person needs; no transcript excerpts). Then keep the item in Open with `-> #N` and add "created #N" under Done. `create` never, `sessions.py issues` reporting `none` or `Incomplete`, or no yes: keep the item in Open as it is.
   - Never put into an issue what must stay private: personal settings, other or private projects, people, machines, private evaluations, and anything the user kept out of Git. In a public repository (`gh repo view --json visibility`, `glab repo view`), check the draft title and body first: `python3 -B ci/check_public.py <draft file>` when the project has it, else read it for names, private paths and tokens; a private item stays in the handoff only.
   - Never close or edit an issue without the user's yes; an issue closed with the user's yes goes under Done as "closed #N" with the reason.
   - Nothing is deleted from the handoff: the item stays in Open with `-> #N`, so its history remains.
8. Do not create or change docs/agent-memory/ notes yourself; list them under Suggested memory notes for the user to approve.
9. At the second context threshold in Claude Code's `clear` transition, after all work settles, check `/tasks` or the current task status and run `python3 -B scripts/clear_handoff.py --arm <exact handoff file>` in the folder you work in (in a linked worktree it takes the worktree's handoff, else the main checkout's by the same name or by its whole path, as in a repository that ignores its handoffs). It refuses a handoff over the length of step 6: shorten it and arm again. A `Note:` line names the Open items without an issue; pass it on to the user. If it succeeds, show the file path, For the user and Next step, state that the handoff is armed, and ask the user to run `/clear` then send `Continue`. The SessionStart hook loads the Resume once; skip printing that text and stop this turn. With `context.transition: auto_clear` (the arm message says so) do not ask: say in one line that the session clears itself in tmux when this turn ends and stop this turn; the user runs `/clear` and sends `Continue` only after a Stop-hook line says `auto_clear` refused. If either clear hook is absent from the project's `.claude/settings.json` or arming fails, use the fallback below. In Codex, OpenCode and Antigravity with `clear` or `auto_clear` (with `new_session` arm nothing there and use the fallback below), after the second reminder and after confirming no tasks are running, pass the client and the main conversation ID named by the reminder to `scripts/clear_handoff.py --arm <exact handoff file> --client <client> --session <id>`. Give the user the path, the reset command and the exact short `Continue AP-…` phrase printed by the script. Stop this turn. The next fresh conversation in the same client and worktree loads Resume once when the user sends that phrase. If the hook is unavailable or the phrase fails, use the fallback below. At the first context threshold in clear mode, save the handoff and give its path in one line. Keep working and skip the transition and Resume block.

   For a manual handoff, or if automatic loading is unavailable, show the user the file path, the *For the user* list (with any Proposed issues) and the Next step, then one line: before the next session (or after /clear), run `python3 -B scripts/tidy.py` in a terminal to remove merged worktrees and branches and update the main branch. End the reply with the output of `python3 -B scripts/sessions.py resume <file>` as one fenced block the user can copy whole, with nothing after it; never retype the Resume text from memory, and if the command fails, fix the file's Resume section first. Do not commit unless the user asks. A handoff that a later one names in `Continues:`, or whose Open and Unverified items all name closed issues, leaves the folder with `python3 -B scripts/sessions.py archive` (dry run; `--apply` moves it to `sessions/archive/`, never one of today); run it when the user agrees, and `check_memory.py` warns about a new handoff whose Open item has no `-> #N`, has no Resume or is too long.
10. Only for the `new_session` transition (including projects without a transition setting) and when `AGENT_PACK_NEW_SESSION` is set (a command in the environment) and `invocation.new_session` in `config/agent-pack.json` is `auto` or `propose` (the default `manual` skips this step: the user starts the next session from the Resume text): if the task is finished, or the context hook's second configured level was named and the step in progress is finished, and nothing is in flight (*Work in flight* is `None.`, no running subagents or background shell tasks, no wait on CI, a merge or the user), run `python3 -B scripts/new_session.py --handoff <file>` after step 9's reply instead of waiting for the user to paste the Resume text; at `propose`, first ask the user in one line and run it with `--confirmed` only after their yes (the Resume block stays as a fallback; this report is the one thing after it). It refuses while work is in flight or still runs, and closes this session only when that is safe; when the user wants a new session beside work still running here, add `--keep-old` (nothing closes and the output names that work, which stays out of the handoff: *Work in flight* must still be `None.`) (what it checks and which sessions stay open: docs/shared-agent-context.md, Synchronization and conflicts); its output says why a session stays open. The manager session runs `python3 -B scripts/manager.py hand-over` first and uses the command it prints, which names the successor. Report its output in one or two lines (the new session's name and link when the launcher prints them), then stop: do not start other work in this session. Mid-task before that level, or when it exits non-zero, keep the session and say why. After a context reminder in Codex, OpenCode or Antigravity, skip this step: the user starts the next session from the Resume text (user decision 2026-12-30).
