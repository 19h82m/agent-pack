---
name: ap-handoff
description: "Write a session handoff to docs/agent-memory/sessions/ so another client or model can continue the work"
disable-model-invocation: true
---

Use the user's task input as command arguments; interpret $ARGUMENTS as that input.

Write a handoff for the current session. Optional focus or topic from the user: $ARGUMENTS

When to write one (also unasked, and say so in one line): the context is at about 50 % or more (in Claude Code the pack's `scripts/context_watch.py` hook says when: at 50 % and again at 75 % of `AGENT_PACK_CONTEXT_WINDOW`); a natural boundary was reached (a batch merged, plans approved, a release); before switching client or model; before a long wait on CI, cross-checks or the user. During one session keep ONE handoff file per topic and day and update it at each such checkpoint instead of writing a new one (step 3: never another session's file). A new session that starts from the handoff costs far fewer tokens per step than a long one; background agents, though, report only to the session that started them, so either wait for them or list them under *Work in flight* with how to pick up their result.

1. Collect facts from this session and the repository: `git rev-parse HEAD` (full commit), `git status --short` (clean or dirty), `git log --oneline` for commits made in this session, the files you changed, and every check you actually ran with its result. If earlier turns were compacted out of your context, recover them with `python3 -B scripts/sessions.py show ID` (Claude Code, Codex and OpenCode). Do not guess what you did not observe. Then run `git fetch` and `python3 -B scripts/sessions.py handoffs`, and read today's handoffs written by other sessions: do not list as open what they closed, and repeat their open items only where this session touched them.
2. Durable sources first: a plan, brief, task file, queue file, screenshot or decisions list the next session needs and that lives only in the session scratchpad or `/tmp` is copied into the durable run folder (`python3 -B scripts/run_progress.py save --run ID --name <file> --from <src>`, under `~/.claude-fleet/runs/<run>/`) or into `reports/<topic>/` (untracked is fine) and linked from the handoff; never leave a handoff pointing only at `/tmp` or an ephemeral scratchpad.
3. Write `docs/agent-memory/sessions/YYYY-MM-DD-<topic>.md` (today's date, short kebab-case topic). Update an existing file only if this session wrote it and you can see that in this conversation (or in `scripts/sessions.py show ID` for this session). Any other file with that name belongs to another session, even with the same topic: never overwrite it; add `-2`, `-3` to the new name instead.
4. Use exactly this structure; write `None.` for empty sections:

```markdown
# <Topic>

Date: YYYY-MM-DD
Client: <Claude Code | Codex | OpenCode | Antigravity>, <model if known>
Branch: <branch> @ <full commit SHA>
Working tree: <clean | dirty: N changed or untracked files>

## Goal

<what the user wanted, 1-3 lines>

## Work in flight

| What (agent, line, run) | Worktree / branch @ commit | Task | State | How to pick it up without this session |
|---|---|---|---|---|
| <one row per background agent, cross-check run, CI run or wait still running at handoff time> | | | | <e.g. `git log origin/<base>..<branch>`, the run folder, the progress board> |

## Branches and PRs

| # | Branch | Pushed | PR (base) | CI | Next action — who |
|---|---|---|---|---|---|
| <in merge order; every branch this session made or changed that is not merged yet> | | | | | |

## For the user

- [ ] <only actions the user takes: push command, PR or compare link with the base, merge when green, files to copy, decisions to give — each with its link or command>

## Done

- <change, with file paths or commit hashes>

## Checks

- `<command>` — <passed | failed (exit code)>; only checks run in this session

## Decisions

- <decision> — <why, and who decided>

## Open

- <one unfinished task, failing check or unanswered question per bullet, which can be closed on its own; keep task IDs or issue keys in its text>

## Unverified

- <claim in this handoff that was not checked, and how to check it>

## Next step

<the first concrete action for whoever continues>

## Resume

<a ready-to-paste first message for the next session: read this file, the linked durable sources, then the first step>

## Suggested memory notes

- <durable decision or agreement worth a docs/agent-memory/ note, or None.>
```

5. Only when the session read or changed data in a shared environment (a shared database, files on a server, an external service), not just the repository, also:
   - start every bullet of Done, Decisions, Open and Unverified with `[system]` (code, configuration, rules, how the system works) or `[data]` (the data in an environment), the `[system]` bullets first. Keep the section names and put no subheadings inside them: `scripts/sessions.py handoffs` reads these sections by name, and a subheading joins the item before it;
   - add `## Data changes` after Done: a table with one row per write — time (UTC), environment, who (the agent, or others when the session only saw it), operation with counts, approval, backup, verification, and a link to a longer record if the project keeps one;
   - add `## Data state` after Data changes: per environment what the next session must know (deployed commit, load markers, half-done work, deadlines) and when it was checked. State ages: the next session checks it again, read only, before acting on it;
   - write Next step as `System:` and `Data:`;
   - never put client records or people's names into the handoff: counts and ids only.
   A session without such work uses the structure unchanged.
6. Keep it under about 100 lines (about 120 with the data sections); the tables replace prose. Empty *Work in flight*, *Branches and PRs* or *For the user* are `None.`. Never list a check you did not run, and put an assumption under Unverified instead of Done. Link files and commits instead of pasting code, logs or transcript excerpts. Never include secrets, tokens, credentials or personal data.
7. Do not create or change docs/agent-memory/ notes yourself; list them under Suggested memory notes for the user to approve.
8. Show the user the file path, the *For the user* list and the Next step. Do not commit unless the user asks.
