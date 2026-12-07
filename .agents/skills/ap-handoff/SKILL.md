---
name: ap-handoff
description: "Write a session handoff to docs/agent-memory/sessions/ so another client or model can continue the work"
disable-model-invocation: true
---

Use the user's task input as command arguments; interpret $ARGUMENTS as that input.

Write a handoff for the current session. Optional focus or topic from the user: $ARGUMENTS

When to write one (also unasked, and say so in one line): the context is at about 50 % or more (in Claude Code the pack's `scripts/context_watch.py` hook says when: at 50 % and again at 75 % of `AGENT_PACK_CONTEXT_WINDOW`); a natural boundary was reached (a batch merged, plans approved, a release); before switching client or model; before a long wait on CI, cross-checks or the user. During one session keep ONE handoff file per topic and day and update it at each such checkpoint instead of writing a new one (step 3: never another session's file). A new session that starts from the handoff costs far fewer tokens per step than a long one; background agents, though, report only to the session that started them, so either wait for them or list them under *Work in flight* with how to pick up their result.

1. Collect facts from this session and the repository: `git rev-parse HEAD` (full commit), `git status --short` (clean or dirty), `git log --oneline` for commits made in this session, the files you changed, and every check you actually ran with its result. If earlier turns were compacted out of your context, recover them with `python3 -B scripts/sessions.py show ID` (Claude Code, Codex and OpenCode). Do not guess what you did not observe. Then run `git fetch` and `python3 -B scripts/sessions.py handoffs`, and read today's handoffs written by other sessions: do not list as open what they closed, and repeat their open items only where this session touched them. Run `python3 -B scripts/sessions.py issues` too: an open item that already has an issue is written with its number (step 7), and an issue this session closed or created goes under Done.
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
- [ ] <Proposed issue (step 7): title — the Open or Unverified item it carries, labels; or None.>

## Done

- <change, with file paths or commit hashes>

## Checks

- `<command>` — <passed | failed (exit code)>; only checks run in this session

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

5. Only when the session read or changed data in a shared environment (a shared database, files on a server, an external service), not just the repository, also:
   - start every bullet of Done, Decisions, Open and Unverified with `[system]` (code, configuration, rules, how the system works) or `[data]` (the data in an environment), the `[system]` bullets first. Keep the section names and put no subheadings inside them: `scripts/sessions.py handoffs` reads these sections by name, and a subheading joins the item before it;
   - add `## Data changes` after Done: a table with one row per write — time (UTC), environment, who (the agent, or others when the session only saw it), operation with counts, approval, backup, verification, and a link to a longer record if the project keeps one;
   - add `## Data state` after Data changes: per environment what the next session must know (deployed commit, load markers, half-done work, deadlines) and when it was checked. State ages: the next session checks it again, read only, before acting on it;
   - write Next step as `System:` and `Data:`;
   - never put client records or people's names into the handoff: counts and ids only.
   A session without such work uses the structure unchanged.
6. Keep it under about 100 lines (about 120 with the data sections); the tables replace prose. Empty *Work in flight*, *Branches and PRs* or *For the user* are `None.`. Never list a check you did not run, and put an assumption under Unverified instead of Done. Link files and commits instead of pasting code, logs or transcript excerpts. Never include secrets, tokens, credentials or personal data.
7. Issues. A handoff holds the session's state and the items for the next one or two sessions; an item that will outlive them (backlog, a plan, a bug, an Unverified claim already carried by two handoffs) belongs in the project's issue tracker, so that it survives without the handoff (in a repository that ignores its handoffs, the issue is its only durable copy). Read `config/tracker.json` (defaults `kind` auto, `create` ask):
   - `create` ask: list each such item under *For the user* as a Proposed issue (title, the item, labels such as P0-P3 or bug when the tracker uses them). Create it only after the user says yes, with `gh issue create` or `glab issue create` (body: the item, why it is open, its handoff file name and date, and the facts the next person needs; no transcript excerpts). Then keep the item in Open with `-> #N` and add "created #N" under Done. `create` never, `sessions.py issues` reporting `none` or `Incomplete`, or no yes: keep the item in Open as it is.
   - Never put into an issue what must stay private: personal settings, other or private projects, people, machines, private evaluations, and anything the user kept out of Git. In a public repository (`gh repo view --json visibility`, `glab repo view`), check the draft title and body first: `python3 -B ci/check_public.py <draft file>` when the project has it, else read it for names, private paths and tokens; a private item stays in the handoff only.
   - Never close or edit an issue without the user's yes; an issue closed with the user's yes goes under Done as "closed #N" with the reason.
   - Nothing is deleted from the handoff: the item stays in Open with `-> #N`, so its history remains.
8. Do not create or change docs/agent-memory/ notes yourself; list them under Suggested memory notes for the user to approve.
9. Show the user the file path, the *For the user* list (with any Proposed issues), the Next step and the *Resume* text as one fenced block the user can copy whole. Do not commit unless the user asks.
