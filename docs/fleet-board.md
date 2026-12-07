# Fleet panel (fleet-board plugin)

A side panel in Claude Code that shows every agent session on this machine, what waits for the person and why, and lets the person decide permission requests and questions from one place. It is a Claude Code plugin in `plugins/fleet-board/`, installed once per user, so it works in every project, with or without the pack.

## Install

From GitHub (or a local checkout of the pack):

    claude plugin marketplace add 19h82m/agent-pack
    claude plugin install fleet-board@agent-pack --scope user

A running session loads it with `/reload-plugins`; new sessions load it at start. In Claude Code Desktop the panel opens by itself beside the conversation when the app attaches to the session, and so it does for another remote client that reports a layout that docks a pane beside the conversation (`viewport.isFullscreen`, at attach or on its first draw of the `Fleet:` line); never unasked on a client that would show it inline over the conversation, such as the mobile app, or one that does not say. Once per session; not again in a session where the person closed it, and never with `FLEET_PANEL_AUTO=off` in the environment. Elsewhere, or after closing it, open it with `/fleet` or the **Panel** button in the `Fleet:` line above the prompt. The UI is in English by default; set `FLEET_LANG=bg` in the environment (or plugin option `lang: "bg"` in `/config`) for Bulgarian. A client that does not show that line (the mobile app, or claude.ai for a session under Remote Control) opens it with `/fleet` only; where a client does not draw card borders, a coloured rule opens each card, and the panel's last line names the client that draws it.

`/fleet` opens the pane, also when typed through Remote Control; where a client places it, the answer is only `Fleet panel opened.`. Where no client places the pane (for example Claude Code Desktop showing a session under Remote Control without its plugin panels), or with `/fleet text`, it answers with the panel as text in the conversation (shown to the person, not sent to the model): per session its state, project and name, what it asks and since when, the `claude attach` line of a blocked or lost session, `Decide in the session` for a request outside panel mode (with `claude attach ID` for a background session), and for a request in panel mode its id with the ready `/fleet-deny ID` or `/fleet-answer ID` command, or what was already sent. The panel itself shows every session on the machine, so one session with the panel, for example beside the others in split view, is enough. Remove it with `claude plugin uninstall fleet-board@agent-pack`.

## What it shows

| Source | What it gives |
|--------|---------------|
| `~/.claude/sessions/PID.json` (every 5 s; under `CLAUDE_CONFIG_DIR` when set) | Claude Code's own record of each live session: busy, idle or waiting, and while waiting what for (`permission prompt`, `input needed`, `dialog open`), for every session, with or without the plugin. See *Claude Code's session records* below |
| `claude agents --json` (every 30 s while the records can be read, else every 5 s) | Every Claude Code session on the machine, interactive and background: name, folder, start, busy/idle/blocked, and the short id the CLI takes |
| `git` and `gh` in each session's folder (every 90 s, see *Git line and collisions*) | Branch, uncommitted paths, ahead/behind, pull request and checks; collisions between worktrees |
| `~/.claude-fleet/collisions.json` (optional) | Per repository rules for collisions: the base branch, the decision log's numbers, Alembic revisions |
| `~/.claude-fleet/sessions/SESSION.json` | Written by the plugin's hook (`scripts/fleet_state.py`) in each session that has the plugin: project, last activity, what the session waits for (a permission request with the command, a question with its options, a plan, a finished turn) and since when, or the API error its turn ended on (`StopFailure`). Each tool call's step is written into the same file by the session's mod (`tool.call`), not by a hook process (see *Cost* below) |
| `~/.claude-fleet/subagents/SESSION.json` | Written by the session's mod from `agent.spawn`, `agent.report` and the subagent loops' `tool.call`: its subagents (description, type, start, end, whether its report has `NEEDS_DECISION` at the start of a line, the current step of a running one and its time), the last 20, a finished one for 3 hours; only while the session has a state file, and a record whose session has none leaves after 30 minutes |
| `~/.claude-fleet/runs/PROJECT-RUN.json` | Written by `scripts/cross_check.py` (pack 0.85.0 or newer) on every status change: `/ap-cross-check` and `/ap-parallel` review runs with Codex, Antigravity or OpenCode, their round and a usage-limit wait |
| `~/.claude-fleet/runs/PROJECT-KIND-STAMP.json` with a `kind` | Written by `scripts/run_progress.py` (pack 0.94.0 or newer), which `/ap-parallel` (both modes) and `/ap-one-by-one` call on every status change: the **Runs** block, see *Runs* below |

Cards waiting for you come first (longest wait on top); the rest are sorted by last activity, newest first (a session without a hook record by its start). A background session that started before the machine's last boot is **lost** (`✗ lost`): its process ended with the restart, but `claude agents` still lists it from its job record. Its card has no **Stop agent**; open the conversation with `claude attach ID` or delete `~/.claude/jobs/ID` yourself (the panel deletes nothing; with `CLAUDE_CONFIG_DIR` set the card names that folder instead of `~/.claude`). The boot time comes from `/proc/stat`; where it cannot be read (macOS), such a session keeps the state `claude agents` gives. The border colour is the project's; the label colour is the state. A headless `claude -p` session appears for 30 minutes after its last activity, a finished run for 30 minutes after its end. Sessions started before the plugin was installed show only what Claude Code's session records and `claude agents` know (including whether they wait for you) until `/reload-plugins`.

A session whose turn ended on an API error (the `StopFailure` hook) shows `⏸ usage limit until HH:MM` (`rate_limit`, or a text that names a limit; the time only when the text says when it resets, as `resets 3pm`: Claude Code does not document that text, so it is best effort), `✗ logged out` (`authentication_failed`, `oauth_org_not_allowed`) or `✗ API error` (any other kind), with an `Error:` line of the kind and the error text. It is ranked with the failed cards, right after those waiting for you, and stays until the session gets a prompt or makes a tool call again.

A session's card lists all its subagents, in every session's panel and in `/fleet text`: `Subagents: N running · M done`, then each one on its own line, never cut (a long description wraps): the running ones first (`● Line A: optimizer P-5`), then those waiting for a decision (`◐ … · needs decision`, in the warning colour, for a report with `NEEDS_DECISION` or `STATUS: NEEDS_DECISION` at the start of a line; a later report of the same subagent sets it anew), then the finished ones, newest first (`✓ …`, `✗ …` for a failed or stopped one). Under each line, dimmed, its facts: the agent type (when the description is not the type), the model when the Agent call named one, `bg` for one spawned in the background, then for a running one since when and how long it runs (`since 12:45 · running 18 min`), for a finished one how long it ran and when it ended (`ran 3 min · done 12:48 (9 min ago)`, `failed …`, `stopped …`), and how many tool calls it made (`34 steps`). A running one also gets `now: Bash: pytest …`, its last tool call in the short `Tool: argument` form, secrets masked, cut to the card's width (in `/fleet text` to 100 characters). The session's mod writes a subagent's calls at most every 2.5 s per subagent (those held back go out with the next write, the 5 s poll or its report): the newest as its current step, its last 5 for the opened card, and the count. A call of a loop that is no recorded subagent writes nothing. A finished subagent stays 3 hours; a record keeps the last 20. Only a session whose mod is loaded records them; the panel only shows them and cannot message or stop a subagent.

An opened card (`⋯`) lists the steps by who made them: `main session steps:` (the main conversation's last 8 calls), then `steps of subagent "description":` for each subagent with recorded calls (its last 5; `(last 5 of 34)` when it made more).

The `Fleet:` line above the prompt ends with `· subagents 3● 1◐`: running subagents and those waiting for a decision. It counts the subagents of every session the line counts (hidden cards left out), as the rest of the line counts every session, so a subagent of another session that waits for a decision shows in every session's line. A zero part is left out, and the whole part when both are zero.

**Subagent notifications** (off by default): the session that spawned a subagent tells the person when it finishes (`Subagent done: …`, `Subagent failed: …`, `Subagent stopped: …`) or reports `NEEDS_DECISION` (`Subagent needs decision: …`). Set the plugin option `subagentNotify` in `/config` (or `pluginConfigs["fleet-board"].options.subagentNotify` in settings.json) to `toast`, a line in that session, or `push`, a notification through the person's own notification channel (`preferredNotifChannel`: the terminal's notification, or the desktop app; title `Fleet`), which falls back to a toast where no channel sent it. `FLEET_SUBAGENT_NOTIFY=off|toast|push` in the session's environment wins over the option, for sessions started by scripts. Only the spawning session raises it, from its own `agent.report`: the other sessions' panels only read the record, so there are no duplicates.

## Runs

`/ap-parallel`, `/ap-parallel --queue` and `/ap-one-by-one` report their progress through `scripts/run_progress.py` (a pack script, stdlib only, copied into projects with the other scripts); the panel shows it at the top of the pane, above the cards, in every session's panel:

    Runs
    ▶ ap-parallel, queue mode · myapp           since 09:40
      myapp refactor: optimizer rules, exports and migrations
      running now: 3 tasks
      📋 31  ✅ 17  🔄 3  ⏳ 7  ✋ 2  ⏸️ 2  ❌ 0
      🔍 review 2 now · ✅ 14 passed · ⚠️ 5 with findings
      ▸ A optimizer  6/12  🔄 AT-6b  18 min
      ▸ B migrations  5/9  🔄 B-5 fix  4 min
      ▸ C exports  4/4  ✅ done

    ▶ ap-one-by-one · ai-router                 since 10:15
      running now: item 5 of 12
      📋 12  🔄 5/12 «Rate limit on /v1/chat»
      ✅ 3 done · ⏳ 1 for later · ⏭️ 1 skipped · ☑️ 0 already closed

📋 all tasks (the run's total, or more when more were reported), ✅ done, 🔄 running (`running`, `fixup`), ⏳ queued (with the tasks not reported yet), ✋ waits for a person (`needs_decision`, `blocked`, `external`), ⏸️ held (done on a held branch, waits for the person's cross-check), ❌ failed. 🔍 reviews running now, ✅ reviews done, ⚠️ done reviews with findings. A line row gives its tasks done or held of those reported on it, then its running task and for how long, else `✋ ID`, `❌ ID`, `✅ done` or `⏳`; at most 8 lines, `+N lines` for the rest. For `/ap-one-by-one`: the current item's ID of the total with its title, then the answers so far (do now done, queued for later, skipped, already closed; `❌ N failed` only when some are). Runs still going come first, newest on top. The header names the command and its mode (`queue mode` is `/ap-parallel --queue`: a way of running, not a state) and the project, with the start on the right; the run's title follows on its own row, whole (up to 240 characters, wrapped). A row under it says, in the header's colour, whether anything works on the run now: `running now: N tasks` (▶, some task running; for `/ap-one-by-one` `running now: item 5 of 12`), `paused, waiting for you: N questions` (✋, nothing running and some task waits for a person), `idle: quiet for 2 h 10 min` (⏸, its file has not changed for an hour: most likely its session ended without finishing it) or `between tasks: nothing running right now` (⏳). A finished run (`✓`, or `■` when stopped) shrinks to its header (`… · 17/31  finished 10:40`) and title 30 minutes after its end and leaves after 4 hours; a run that never finished leaves 24 hours after its last change. The emoji are the user's choice (2026-12-01); a terminal may draw some of them one column narrower or wider, so the columns are separated by two spaces rather than aligned.

The `Fleet:` line above the prompt adds the runs still going: ` · parallel 17/31 🔄3 ✋2` (done of all; running and waiting parts only when not zero) and ` · one-by-one 5/12` (the current item); at most two, then `+N`; nothing without a run going. `/fleet text` gives the same block right after its first line.

**Review count.** The panel counts only the review events the commands report (`run_progress.py review`): queue mode's reviewer subagent per task and the second-agent reviews of the default mode. It does not count reviewer subagents from the subagent records, so a review is never counted twice, and a cross-check review (which runs as a process, not a subagent) counts too.

**The helper.** `P` = `python3 -B scripts/run_progress.py`; every subcommand but `start` takes `--run ID`, the id `start` printed:

| Call | What it records |
|------|-----------------|
| `P start --kind parallel\|parallel-queue\|one-by-one --project P --title T --total N [--session S] [--run ID]` | a new run (`status` running); prints its id, by default `PROJECT-KIND-YYYYMMDD-HHMMSS` |
| `P line --run ID NAME [--title T]` | a line (a queue line or a default-mode group) |
| `P task --run ID TASK --status S [--line L] [--title T] [--note N]` | a task's status (and a short note, such as a precheck's GO or BLOCKED), one of `queued`, `running`, `fixup`, `done`, `held`, `needs_decision`, `blocked`, `external`, `failed`, `skipped`, `later`, `closed`; its `since` changes only with the status |
| `P review --run ID TASK running\|done [--findings N]` | a review: `running` starts a new one, `done` ends the task's last running one (or adds a done one) |
| `P current --run ID TASK [--title T]` | `/ap-one-by-one`'s current item (a queued or new one becomes `running`) |
| `P finish --run ID [--status done\|stopped] [--keep-days N]` | the end; prints the run folder and the date after which `clean` removes it |
| `P path --run ID` | prints the run folder `runs/ID/` and creates it: the queue file, briefs, patches, review reports and end page of `/ap-parallel --queue` |
| `P clean [--days N] [--stale-days M]` | removes the folders, with their JSON and lock files, of progress runs finished more than N days ago (default 7) and of unfinished ones idle more than M days (default 30); never a run whose lock is held or that changed in the last day, never a cross-check run; prints one line per removed run |

Each call takes a lock file per run (`runs/.ID.lock`), reads the file, changes it and writes it through a temporary file and a rename, so two calls at once lose nothing and the panel never reads half a file. A missing or broken file, a file without a progress `kind` (a cross-check run is never touched) or a folder it cannot write is one line on stderr and exit 0, so the command that called it goes on; only wrong arguments exit 2. A `${...}` value a client did not substitute (`--session "${CLAUDE_SESSION_ID}"` outside Claude Code) counts as empty. Text is one line of at most 200 characters; the commands keep titles to a few words without secrets. The panel reads only the JSON files in `runs/`; the run folders beside them are skipped. Without the script the commands skip these calls and work as before.

File: `{"kind", "run", "project", "session", "title", "status": "running|done|stopped", "total", "current", "created", "updated", "finished", "tasks": [{"id", "line", "title", "status", "since", "note"}], "lines": [{"name", "title"}], "reviews": [{"task", "status", "findings", "since"}]}`, times ISO 8601 with offset. The panel tells it from a cross-check run by `kind` (a cross-check run has none; an unknown `kind` is left out) and reads every field defensively: a missing or wrong one is empty or zero.

## Claude Code's session records

Claude Code (2.1.221 and later in the terminal) keeps a record per live session in `~/.claude/sessions/PID.json`. The panel reads it on every poll at the cost of a few file reads. The keys seen on this machine (2.1.330, 2.1.333): `pid`, `sessionId`, `cwd`, `startedAt`, `procStart` (the process's start time, field 22 of `/proc/PID/stat`), `version`, `kind`, `entrypoint`, `name`, `nameSource`, `status` (`busy`, `idle`, `waiting`), `waitingFor` (while waiting: `permission prompt`, `input needed`, `dialog open`), `updatedAt`, `statusUpdatedAt`, and others the panel does not use. The `.key` files beside them are not read.

- A record's `busy` or `idle` wins over the `claude agents` list, which may be up to 30 s old; for a background session only when the list says `busy` or `idle` too, so its job state (`blocked`, done, failed) stays.
- A `waiting` record marks the card `◐ waiting for YOU` when the plugin's hook has no request for that session (a session without the plugin, started before it was installed, or a dialog no hook sees): `approval` for a permission prompt (`Asks: permission`, `Decide in the session`), `answer` or `dialog` otherwise (`Waiting in the session: input needed`). Since: its `statusUpdatedAt`. A request the hook recorded, with its command or question, always wins.
- A session that has a record but is not (yet) in the `claude agents` list gets its own card, only where `/proc` can be read (Linux).
- A record is left out when its shape is unknown (`pid` not a positive whole number, no `sessionId`, `status`, `cwd` or `waitingFor` not text, not an object), when its process is gone (`/proc/PID` missing), or when the pid now belongs to another process (`procStart` differs from `/proc/PID/stat`; a crashed session leaves its record behind, and pids are reused). Where `/proc` cannot be read (macOS) a dead record cannot be told from a live one, so records only add their state to sessions the `claude agents` list has: no card comes from a record alone.

**Risk and fallback:** the format is Claude Code's internal one and is not documented, so it may change without notice. When the folder is missing or cannot be read, the panel runs `claude agents --json` on every poll as before; a record of another shape is ignored, and an unknown `waitingFor` text is shown as it is. While the records and `/proc` can be read, `claude agents --json` (about 0.15 s and 140 MB per call, in every session with the panel) runs every 30 s instead of every 5 s; between its calls the kept list stands in, without the interactive sessions whose process has ended. A background session is updated from that list only, so its state may be up to 30 s old.

When `claude agents --json` fails or a refresh throws, the panel keeps the last good cards and says so: `stale since HH:MM · <error>` in the panel, at the end of the `Fleet:` line (in the warning colour) and in the first line of `/fleet text`, where HH:MM is the last good read. It never shows fewer sessions waiting because a read failed. One refresh runs at a time: the 5 s poll skips a tick while `claude agents` still runs (it may take up to its 10 s timeout), and a refresh asked for meanwhile (after a button) runs once after it.

## Git line and collisions

Every 90 s (never on every poll, and after the board's own refresh, into a store of its own, so a slow git call never holds the cards) the panel runs read-only git commands in each live session's folder (not for a cross-check run, or an ended, stopped or lost session). Each card then shows its worktree's line, also in `/fleet text`:

    ⎇ refactor/held-optimizer · 3 uncommitted · ↑2 ↓0 · PR #687 ✓ CI

The branch; the paths `git status` lists (changed, staged and new files; left out when none); commits ahead and behind its upstream (`in sync with upstream`, or `no upstream`); `no base` when the collision check found no merge base with the base branch in this clone (not fetched, or a rule names a branch it lacks), so only its uncommitted paths counted; and the branch's pull request from `gh pr view BRANCH --json number,state,statusCheckRollup` (`merged`, `closed`; checks `✓ CI`, `✗ CI` when one failed, `… CI` while one runs; `no PR` when GitHub has none). The PR part is left out where `gh` is not installed or fails (not logged in, no network), for a repository without a GitHub remote, and for the base branch. A PR is looked up again after 3 minutes.

**Collisions.** Worktrees of one repository (same `git rev-parse --git-common-dir`) that each have a live session are compared. A worktree's changes are those since its merge base with the base branch (`git merge-base BASE HEAD`, then `git diff --name-status MERGE_BASE`, which takes committed and uncommitted changes) plus its new files from `git status`. The base is the rule's `base`, else the remote HEAD (`origin/main` for most repositories); without either, only uncommitted changes count. Flagged, on the cards of both worktrees, as `⚠ collision: <what> also in <sessions> (<worktree folder>)`, at most 3 lines and `+N collisions`:

- the same path changed in two worktrees (a rename or copy counts its old and its new path);
- with a rule: the same new number added to the decision log in two worktrees (the lines added since the merge base that match `decision_pattern`, its first group being the number), and two new Alembic revisions (new `.py` files under `alembic_versions`) with the same `down_revision`. These come first on a card.

The panel's summary, the `Fleet:` line (in the warning colour) and `/fleet text` add `⚠ N collisions`. Two sessions in one worktree share its files, so they are never a collision with each other.

The rules are a JSON array in `~/.claude-fleet/collisions.json` (`FLEET_HOME` moves it), one entry per repository, named by its main worktree's folder; every key but `repo` is optional:

```json
[
  {
    "repo": "myapp",
    "base": "origin/main",
    "decision_file": "DECISIONS.md",
    "decision_pattern": "^## D-(\\d+)",
    "alembic_versions": "db/migrations"
  }
]
```

Only read-only commands run: `git rev-parse`, `git status`, `git merge-base`, `git diff`, `git remote -v` and `gh pr view`, all with `--no-optional-locks` (git does not even refresh the index file); the `git diff` calls also with `--no-ext-diff`, and the decision file's `-U0` diff with `--no-color --no-textconv`, so `color.ui=always`, `diff.external` or a textconv driver cannot hide a new number. Each git call may take 5 s and `gh` 10 s; a repository whose call fails is left out of that scan, and its cards keep no line. `FLEET_GIT=off` in the session's environment turns the scan off and clears the lines an earlier scan left. The poll starts a due scan and does not wait for it, so a slow git or `gh` call never delays the next tick.

**Cost** (measured 2026-12-01 on this machine, git 2.43, the myapp repository): one worktree takes 4–5 git processes (`rev-parse` once per folder, then `status`, `merge-base`, `diff --name-status`, and `diff -U0` of the decision file when it changed), about 6 ms each; a scan of 4 myapp worktrees took 0.12 s in all. `gh pr view` takes about 1 s (a network call), once per branch every 3 minutes. Every session with the plugin scans on its own (the scan runs in each session's poll, there is no shared scanner), so the cost is multiplied by the number of sessions: 6 sessions over 4 worktrees run about 6 × 18 git processes every 90 s, and each looks up the PRs. With many sessions, set `FLEET_GIT=off` in all but one or a few.

**Hide** takes a card out of the panel and the `Fleet:` line, in every session's panel: on a finished, stopped or failed card directly, on others under `⋯`. A card that waits for the person has no such button. A hidden card comes back by itself when its session asks the person something or is active again after the hiding; **Show hidden** at the top lists the hidden cards with **Show again**. A session that is gone leaves the hidden list. Hiding does not stop anything: **Stop agent** stops a background session, and **Close session** closes an interactive or headless one (see below).

**Inactive sessions.** An idle session other than this one with no activity for 2 hours (a session without a hook record: since its start) shows as `○ inactive 3 h 10 min` in the inactive colour, and the `Fleet:` line counts it as `inactive` instead of `idle`. **Close session** shows on such a card, on a stuck one and under `⋯` of any other live interactive or headless session with a known process (from Claude Code's session record or `claude agents --json`); never for this session, a background session (it has **Stop agent**) or a cross-check run. The first press only asks: the card says `Closing: process (PID) receives SIGTERM. Conversation remains: claude --resume ID`, and **Yes, close it** or **No** follow. On yes the panel checks that the pid is still that session's (its start time matches the record's `procStart`, or, without one, `/proc/PID/cmdline` names claude) and sends `kill -TERM PID`, as closing its terminal would; the conversation stays and `claude --resume ID` opens it again. A pid that is gone or is another process gets nothing, with a toast saying so.

## Deciding from the panel

A session decides in its own dialog by default; the panel then says which session waits and for what. **Decide from panel** on its card (or `FLEET_APPROVALS=panel` in the session's environment, for workers started by scripts) switches the session to panel mode from its next request: the hook holds the request and waits up to `FLEET_WAIT_SECONDS` (default 300, at most 330: the hooks.json timeout of `PermissionRequest` and of `PreToolUse` for `AskUserQuestion|ExitPlanMode` is 360 s) for the person's decision. Without one, the session asks in its own dialog as usual. It does not wait at all when no Fleet pane touched its heartbeat in the last 60 s: while a session shows the pane, its mod's poll touches `pane-alive` in the fleet folder every 20 s, and the hook waits only when that file changed in the last 60 s, so a pane closed less than a minute ago still counts. The hook checks this once, before it waits: a pane closed during the wait does not end it; otherwise the session asks in its own dialog at once (with `/fleet text` and `/fleet-answer` alone, without a pane, a panel-mode session therefore asks in its own dialog). A hook that cannot take its session's lock within 5 s (a stuck holder) gives up and exits 0 without an answer, so it never hangs the session. **Decide in session** under `⋯` switches back from the next request, also for a session with `FLEET_APPROVALS=panel` in its environment: the switch takes precedence over the variable in the hook and in the panel, which applies the variable only while the session has no switch file. A request the hook already waits on keeps waiting until it is decided or times out.

| Request | Buttons | What the session gets |
|---------|---------|-----------------------|
| Permission | **Approve** | the call runs |
| | **Deny…** (`/fleet-deny ID [instruction]`) | denied; without text "find another way", with text the instruction |
| | **Skip task** | denied; leave this task, note it as skipped, go on with the next one |
| | **Pause** | denied and the turn is interrupted; the session waits for the person |
| Question | each option, **Other…** (`/fleet-answer ID text`) | the answer, and where to record it: **Save:** the task's handoff, a lasting rule (agent-memory note) or a project decision |
| | **Decide yourself** | the agent picks the option it recommends and says why |
| | **Skip task**, **Pause** | as for a permission |
| Plan | — | plans are approved in the session: a hook cannot approve one |

Background sessions also get **Restart** (`claude respawn`) when stuck, and **View log** (`claude logs`) and **Stop agent** (`claude stop`) under `⋯`; these, and `claude attach`, name the session by the short id from `claude agents --json`, not the full session id, which the CLI does not match. **Copy command** puts the line that opens the session's conversation in its own folder on the clipboard (`cd 'FOLDER' && claude attach ID` for a background session, `claude --resume SESSION_ID` for another one that has ended); in the terminal **Open ↗** runs it in a new window: a tmux window inside tmux, a Ghostty window on Linux (`setsid -f ghostty -e …`), Terminal on macOS, otherwise a toast with the line to copy. Both show on a lost, ended or blocked card and under `⋯`; not for this session, a cross-check run, or a folder or id a shell could misread. Every decision the panel sends is appended to `~/.claude-fleet/history.jsonl`, best effort: it records what the panel sent, not what the hook applied, and is no audit log. Only the panel writes that file, after the decision file, so a decision file written by anything else is taken by the hook without a line there, one that replaces the panel's before the hook reads it leaves the panel's line standing, a failed history write leaves none, and two panels writing at once can lose a line.

## Keys

In the terminal, after ctrl+x tab gives the pane the keyboard (the pane's last lines say so):

| Key | What it does |
|-----|--------------|
| `1`–`9` | picks a card that waits for you, numbered as listed (longest wait first; the number shows before its name, `▶` once picked); the same number again opens or closes it |
| `o` | opens or closes the picked card |
| `a` / `d` | on the picked card in panel mode with a permission request: asks `Approve for <session>: <action>?` / `Deny without note for <session>: <action>?` |
| `y` / `n` | sends that decision / drops it |

No key sends a decision by itself: `a` or `d` only asks, and `y` exists only while it asks. The question is bound to the request it showed: when the session's request changes or is decided (a click, `/fleet-deny`, another panel) before `y`, `y` and `n` go away, and a `y` that still lands sends nothing (a toast says so). Questions are answered with their buttons (Tab, Enter) or `/fleet-answer`; a denial with an instruction with **Deny…**. The keys are Buttons' hotkeys, so they work only while the pane holds the focus, never at the prompt.

## Who may decide

- Buttons are pressed only by a person. `/fleet-answer` and `/fleet-deny` are taken only when typed at the prompt or through Remote Control; from a model, a plugin or another session they are refused. Unlike the `a`/`d` keys, they do not check that the session is in panel mode or that the request is still undecided: for a request whose hook no longer waits (panel mode off, or its wait timed out while the card still shows it) they write the decision and its history line and report it as sent, though no hook reads it, and the file stays in `decisions/` (only a waiting hook deletes one).
- The hook accepts a decision file only for the request id it waits on and only with the panel's marker (`"by": "fleet-board"`). The marker tells a panel's file from a stray one; it is not a signature, and any process can write it (see the boundary below).
- In every session with the plugin, a best-effort check denies the model's tool calls that write the control files (`decisions/` and `panel/` in the fleet folder): a file tool whose `file_path` or `notebook_path` names one, and a shell command in which a writing word (`>`, `tee`, `cp`, `python3`, …) comes before the first mention of such a path. Text that only names the folder, such as a commit message or a doc, is not blocked, but a command whose text names the folder after a writing word is, even when it only quotes it. It is a text match, not a barrier: it looks only before the first mention, so a command that first reads a control file and then writes it passes; it matches only the literal path `.claude-fleet/decisions` or `.claude-fleet/panel` (with any folder before it), so a `/./` in the path, a relative path after `cd`, a path built in a script or a custom `FLEET_HOME` whose path lacks `.claude-fleet` pass; it knows a fixed list of writing words and no other tool fields; and it does not cover `sessions/` or `pane-alive`, so a model may still write those.

**Boundary (verified 2026-12-07):** the checks above stop the model's ordinary tool calls and commands typed by anything but a person; they do not stop another process of the same Linux user. The panel and the hook exchange plain files with nothing secret in them, so any process of that user (a script, another session's shell command, a model that hides the path from the check, for example by building it in a script) can:

- read the open request's id from `sessions/SESSION.json` (`request.id`, a random id the hook writes there while it waits);
- write `decisions/REQUEST.json` with that id, `"by": "fleet-board"` and `"kind": "approve"` while the hook still waits on that request: these are all the hook checks, and it answers Claude Code with `allow`, and the call runs as if the person had approved it in the panel. A forged deny, answer, skip or pause is taken the same way, and none of them leaves a line in `history.jsonl`;
- turn panel mode on for any session by writing `on` to `panel/SESSION` (the hook reads it at each request), and make the hook wait by touching `pane-alive`: keeping panel mode off for a session does not keep its requests out of reach;
- do so before the person, or in place of the person's decision: while no readable decision file is there, the hook looks again every 0.5 s, so a file written first is taken, and one that replaces the panel's within that time (up to one 0.5 s poll) is taken instead of it;
- change what the person approves without writing a decision: the card shows the request (`action`, `why`, questions) from `sessions/SESSION.json`, and the panel's decision carries only the request id, so a process that rewrites those fields and keeps `request.id` gets the real call approved when the person approves the text it put there.

Such a process cannot forge a decision before the request exists (the id is new for each request), and it gains no Linux privilege it does not have: it already runs as the user who owns the session. What it gains is the target session's approval: the call it approves runs inside that session, with that session's permissions, folder and context, which the writer itself may not have (a sandboxed command, for example). Panel mode adds a way to make a session's model run a call the person did not approve, not a new UID privilege.

Other Linux users cannot write the fleet folder while neither it nor the folder that holds it is writable for them: with write access to a parent, a group member can rename a private folder inside it and put their own in its place. The hook creates the fleet folder and its `sessions/`, `decisions/` and `panel/` folders private (0700) when they do not exist yet; it does not change a folder that already exists, so the same user's access is unchanged and only another Linux user who reached a newly created folder through its group loses that access; the missing parents of a nested custom `FLEET_HOME` get the umask's permissions. The hook is not the only creator: when `cross_check.py` or `run_progress.py` runs first (a cross-check, `/ap-parallel`, `/ap-one-by-one`), it creates the fleet folder itself, any missing parents, `runs/` and a run's folder private (0700) too, whatever the umask, through one shared helper (`private_dirs` in `scripts/sync_backups.py`); it does not change a folder that already exists either. So a fleet folder from an earlier version of the hook or of these scripts, or a custom `FLEET_HOME` whose missing parents the hook created, may be writable for a group. Check the folder, its children and, for a custom `FLEET_HOME`, its parents up to your home: none may be writable for group or other (`ls -ld "${FLEET_HOME:-$HOME/.claude-fleet}" "${FLEET_HOME:-$HOME/.claude-fleet}"/*`, plus `ls -ld` of each parent of a custom path; `chmod 700` them if so). These permissions are not checked or changed by the pack.

A sandbox protects only the processes it confines: one in which the fleet folder (with a custom `FLEET_HOME`, that folder) is read-only stops the commands that run inside it from writing decisions, the panel switch, session state or `pane-alive`, but not the processes started outside it (other terminals, scripts, sessions without the sandbox). Use the plugin (panel mode or not) only where every unconfined process of the user is trusted, and decide in the session for anything you would not want approved behind your back. **Decide in session** ends panel mode also for a session started with `FLEET_APPROVALS=panel` (see above).

## Files

| Path | Written by | Read by |
|------|-----------|---------|
| `~/.claude-fleet/sessions/SESSION.json` | the hook | the panel |
| `~/.claude-fleet/panel/SESSION` (`on` / `off`) | the panel | the hook |
| `~/.claude-fleet/decisions/REQUEST.json` | the panel | the hook, which deletes it |
| `~/.claude-fleet/history.jsonl` | the panel | the person |
| `~/.claude-fleet/hidden.json` | the panel | the panel |
| `~/.claude-fleet/pane-alive` (the time in ms) | the mod of a session that shows the pane, every 20 s | the hook (its age only) |
| `~/.claude-fleet/subagents/SESSION.json` | the session's mod; the hook removes it at the session's end, the panel one without a state file after 30 minutes | the panel |
| `~/.claude-fleet/runs/PROJECT-RUN.json` | `cross_check.py`; with a `kind`, `run_progress.py` | the panel |
| `~/.claude-fleet/collisions.json` | the person (optional) | the panel |
| `~/.claude/sessions/PID.json` | Claude Code | the panel (read only) |

`FLEET_HOME` moves the folder (the tests use it). The hook never stops a session: on any error of its own it prints a line to stderr and exits 0. The mod's writes never stop a tool call or a subagent either: a failed write is dropped.

Text that looks like a secret is masked as `***` before it reaches a state file, by the hook and the mod alike (one list in `fleet_state.py` and `register.tsx`): the value of an `Authorization:` header; a `Bearer` or `Basic` credential elsewhere when it has a digit, `+` or `/` (so "Basic validation" stays); the password in a URL (`postgresql://app:***@host`), after `curl -u user:` and attached to `-p` of `mysql`, `mysqldump`, `mysqladmin` or `mariadb` (only there: `-p` means other things to other tools); `password=`, `token=`, `secret=`, `api_key=`, `access_key=` style values (also as `"password": "…"` and `--password …`; `tokenizer=` and `max_tokens=` stay); `ghp_`, `github_pat_`, `glpat-`, `sk-`, `xox…-` and `AKIA` keys; and values of 32 or more base64-like characters with a digit after `=` (a path such as `PYTHONPATH=/…` stays). It is best effort: a secret in another form is written as it is.

## Cost

A command hook starts a process, so the hooks run only on the session's start, prompts, notifications, stops (`Stop`, `StopFailure`), permission requests, `AskUserQuestion` and `ExitPlanMode`, and the end. One run of `fleet_state.py` takes about 35 ms (measured 2026-12-01, Python 3.12: 19 ms of it the interpreter's start). Until 0.6.0 it also ran on every tool call (`PostToolUse`); now the session's mod writes the step from its `tool.call` hook (after the call, which it passes on unchanged) in the hook's own fields: `last_step`, `steps` (the last 8), `last_activity_at`, `panel_mode`, the session working again and its wait over. A call of another loop (a subagent, a teammate, the engine's fork for compaction or memory: one with `agentId`) only moves `last_activity_at`: its step goes to the subagent's own record (above), not to `steps`, and the main conversation's wait, request, error and last step stay. The hook writes the file under a lock the mod cannot take, so the mod writes only at the version it read (`$.fs.write` with `ifVersion`) and reads again when the hook wrote in between; what is left is a race of the hook's write in the moment between that check and the mod's write. The mod writes the file in place, so the hook reads a file that does not parse up to five times, 20 ms apart, before it starts from an empty state. It does not create the file: until the hook wrote it at the session's start, nothing is recorded.

A session where the mod does not load (`--bare`, `--safe-mode`, mods turned off by an organization or a remote switch) still has the command hooks, but no tool steps: its card shows its last prompt as the last step, its last activity is that of its last prompt, permission request or stop, so a long run of tool calls without a prompt can show as stuck after 15 minutes, a headless `claude -p` session leaves the panel 30 minutes after its last prompt, and a permission request answered in the session stays on its card until the turn ends. A headless `claude -p` session with the installed plugin loads its mod as an interactive one does.
