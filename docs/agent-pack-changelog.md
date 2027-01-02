# Agent pack changelog

The pack version is in config/agent-pack.version (the pack repository's pyproject.toml repeats it; scripts/test_single_source.py checks that they agree); bootstrap records it in config/agent-pack.lock.json and `--upgrade --preview` shows the installed and the new version. In the pack's own repository each release commit gets the lightweight tag `vX.Y.Z`, pushed with it, and a GitHub release whose notes come from its section below (`gh release create vX.Y.Z --title vX.Y.Z --notes-file …`; a tag starts no workflow, see `.github/workflows/pack-ci.yml`); releases share a tag's commit only when one commit made them both (0.47.0 and 0.48.0). Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [2.21.0] - 2027-01-02

- `/ap-tasks-from-notes` takes over `/ap-brainstorm`, which is removed (user decision 2027-01-02):
  - Input: a conversation (transcript, notes, chats, emails), ready tasks that a person or another model wrote, or an unclear idea. Ready tasks given with their conversation are compared with it; an idea gets at most three questions, then 2-3 approaches.
  - Output: a card per task, checked against the code (goal, now, where, decided, out of scope, acceptance, dependencies, source), marked ready or waiting for a named question.
  - One confirmation instead of up to three: the draft shows the destination, labels and close existing issues with the cards. It proposes issues when a tracker is set up.
  - It reads the comments of a matching issue, not only its body, and checks the tracker, history and code of the project the input is about, also when that is not the current one. When everything is done or filed already, it lists where and asks for no confirmation.
  - An upgrade deletes the unchanged files of `ap-brainstorm`. Its name in `invocation.auto_commands` is passed over with a note; replace it with `ap-tasks-from-notes` there, so that an agent may still start on an unclear idea by itself.
- Parts nobody uses are removed (user decision 2027-01-02):
  - `/ap-day` with `scripts/day.py` and the `day` key of `templates/tracker.json`; also `--expect ID` of `worktrees.py --gc` and `sessions.py archive`, which only it passed. Plain `--gc --yes` and `archive --apply` work as before.
  - `scripts/size_budget.py` (the optional code-size budget). A project that added it to `config/ci-checks.json` removes that check before the upgrade, or `preflight.py` fails on the missing script.
  - `scripts/dependency_cooldown.py` and `agent-pack cooldown`. Release-age settings it wrote to `~/.npmrc`, pnpm or uv stay.
  - The wiki skill `ap-karpathy-llm-wiki` and the rule `llm-wiki`.
  - An upgrade deletes the unchanged copies of these files and reports an edited one as a conflict, as for any file the pack drops. A project's `llm-wiki/` folder stays, and `preflight.py` still counts `llm-wiki/**` as documentation.
  - A `day` key in a project's `config/tracker.json` is ignored. `ap-day` in `invocation.auto_commands` is passed over with a note, and a removed skill in `skills.exclude` gives a warning; delete the names.
  - A project that still wants a part keeps its copy from Git (restore the file from the commit before the upgrade and maintain it as the project's own). A restored `scripts/day.py` also needs its `--expect` arguments removed, and with them goes its check that the list is still the approved one.
- One version of the Karpathy guidelines (user decision 2027-01-02): the always-on rule `karpathy-guidelines` holds the full text, about 500 tokens more than before, and the skill `ap-karpathy-guidelines` with its examples is removed. New in the rule: recommend one option, act once there is enough information, verify before claiming done, and a short summary at the end of a task. The license notice is `.agents/rules/karpathy-guidelines.LICENSE`. A project with its own copy of the rule removes its link to the skill.
- The skill `ap-linux-cli-modern` is one short list of the commands agents use most; its `reference.md` is removed.
- The handoff reminders come at 50% and 60% of the 400k reference, 200k and 240k tokens, instead of 40% and 45% (user decision 2027-01-02). By a cost model over the maintainer's sessions, a session that ends at 160k to 200k costs more per request than one that ends at 240k to 320k, because every new session first pays for its start. Quality was not measured. `config/agent-pack.json` belongs to the project, so one that sets `handoff_at_percent` keeps its marks; copy `[50, 60]` to take the new ones.
- OpenCode and Antigravity are review-only clients (user decision 2027-01-02): you work in Claude Code and Codex.
  - Kept: the pack starts them as reviewers (`cross_check.py review`, the cross-check), the irreversible-action guard in both, `AGENTS.md`, skills, `opencode.json`, the MCP settings (`.agents/mcp_config.json`) and `.agents/hooks.json` (guard only).
  - Removed: generated subagents, the handoff and context reminders with continuation loading, the parallel-session guard in OpenCode, reading and indexing their sessions (`sessions.py`, `search_index.py`) and their interactive use in the usage ledger.
  - An upgrade deletes the unchanged generated `.opencode/agents/` and `.agents/agents/` files and the plugins `agent-pack-context` and `agent-pack-session-guard`.
  - Accepted loss: interactive OpenCode use is no longer in the ledger. `usage_ledger.py` counts OpenCode and Antigravity only from runner records of reviews and cross-checks; runs without tokens and cross-check runs made with `"records": false` are not counted.
  - `check_clients.py` probes OpenCode with `opencode debug config --standalone` for the fixture command (check `command_discovery`), no longer for a subagent.
- Four findings of the first level 4 review (#380):
  - The second review (`parallel.review-2`, and a further review of a tier) asks the agent of the client that wrote the code last, after every other agent of its chain; `--second` and `--fallback` still decide by hand. The line that names a level's further review carries the commit, the range, `--author`, `--task` and `--task-file` of the first one, and names other agents than the one that gave it, so it can be run as it stands (with the same brief on stdin when there was no `--task-file`).
  - SIGTERM or Ctrl-C of `cross_check.py review` stops the client and removes the copy and the worktree (exit 130). Before, the client worked on and used quota.
  - With `worktrees_dir` null, a worktree inside the main checkout gets its review copies and run worktrees beside that checkout (`<main>-<path of the worktree>-cross-check`), so Claude Code no longer reads the main checkout's CLAUDE.md as well. Remove a leftover of the earlier place by hand.
  - `review_bench.py run codex:NAME` uses the model of the agent's definition when `codex_model` is null, not the default Codex model.
- `ap-security-reviewer` runs on Sonnet at effort high in Claude Code instead of Opus at medium, and on `gpt-6.3-astra` at high in Codex instead of `gpt-6.2-sol` at medium (#335, user decision 2027-01-01). On the security part of the maintainer's benchmark (one sample, three judges) Sonnet found as many real security defects of high or medium weight as the Opus it replaces, at a lower cost, and Astra clearly more than Sol. `config/agent-pack.json` belongs to the project, so an upgrade does not change it there: copy the two `models` entries to take the new ones.
- Check level 4 ends with a check of the findings (#335, user decision 2027-01-02): the new subagent `ap-verifier` (Sonnet at medium; `gpt-6.2-sol` at medium in Codex; read-only) gets the findings of both reviews without their authors and says of each WRONG, OLD, REAL or UNSURE, with the line that decides it. It is advice: no finding is dropped for its verdict alone. `review --level 4`, and a review tier whose level names one (a tier passes no `--reason`, so not at level 4 as shipped), print how to run it. New key `verifier` of a level in `config/check-levels.json` (null: none); a project whose file does not name it gets it at level 4. An upgrade copies the prompt (`config/subagents/ap-verifier.md`) but not the entry in `config/agent-pack.json`, which belongs to the project: copy `agents.ap-verifier` from the pack; until then the printed line names a general subagent with that prompt.
- Two older defects beside those of #380 (#383):
  - With `worktrees_dir` null, a worktree inside a submodule's checkout or one made with `--separate-git-dir` also gets its review copies beside the outermost checkout of its repository. Before, they lay inside that checkout, whose CLAUDE.md Claude Code then read too. Remove a leftover of the earlier place by hand.
  - SIGTERM or Ctrl-C of `review_bench.py run` stops the client and removes the copy (exit 130). Before, after `timeout 600 python3 -B scripts/review_bench.py run ...` the client worked on and used quota.

## [2.20.0] - 2027-01-01

- Claude Code reviews first, and check levels 2 to 4 are stronger (#335, user decisions 2027-01-01). On the maintainer's review benchmark its `/code-review` found the most real defects, and the `ap-reviewer` subagent more than the external reviewers at a lower cost. Such a review is marked not independent when Claude Code wrote the code, and it uses Claude's quota instead of Codex's.
  - Level 1 and the low tier of `/ap-parallel`: the `ap-reviewer` subagent, in Claude Code on Sonnet at effort high instead of Opus at medium.
  - Level 2 and the normal tier (`queue.task-review`, `parallel.review`): `/code-review` on Sonnet at xhigh, started by `cross_check.py review`, then the subagent. It takes longer than the subagent and brings more wrong findings. It does not read the brief's acceptance criteria; the output reminds the session to check them.
  - Level 3 and the high tier: the same, and a second review (`parallel.review-2`) by Codex on `gpt-6.3-astra` at high, then Antigravity, then OpenCode.
  - Level 4 is two reviews instead of a light cross-check: `/code-review` on Opus at xhigh (new step `parallel.review-deep`) and `parallel.review-2`. Run it with `review --level 4 --reason "..." --base <branch>` and the usual `--author`, brief and `--output` (without a range `/code-review` cannot run and the subagent reviews); `start --level 4` is refused and says so. Level 5, the full cross-check, is unchanged. A `config/check-levels.json` that changes only the `steps` or `rounds` of level 4 and wants to keep the cross-check adds `"check": "cross-check"`, `"needs_reason": true` and its `steps`; a whole copy of the earlier file names them already.
  - The line that names a level's further review repeats `--reason`, without which level 4 is refused, and names an `--output` of its own, since the same file would replace the first report.
  - A `/code-review` that started and failed for any reason, also a reached `max_budget_usd`, hands over to the next agent of the chain; other agents do so only on `fallback_on`.
  - `run_usage.py baseline` compares a `/code-review` with the other review of the same range.
  - A fixup's review has a step of its own, `parallel.review-fixup`, with the chain and cheaper models `parallel.review-low` had; a project without that step keeps its fixups on `parallel.review-low`.
  - Work that another client wrote (`review --author codex`, `antigravity` or `opencode`) still goes to an external agent before the subagent: one of `parallel.review-2` that did not write it, with the model and effort it has in that step.
  - An upgrade leaves a project's own `config/` files as they are, but a level its `config/check-levels.json` does not name, or a project without that file, takes the new default: level 4 is then the two reviews, on `queue.task-review` when `config/agents.json` lacks `parallel.review-deep`. To take the new order, copy all three: the `steps` of `templates/agents.json`, `config/check-levels.json` from its template (level 4, and `"step": "parallel.review-fixup"` under `fixup`, without which fixups go to the subagent too), and `models.claude` of `ap-reviewer` in the pack's `config/agent-pack.json`. `docs/configuration.md` has the earlier chain for a project that wants another vendor first.
- The `ap-reviewer` subagent of Codex runs on `gpt-6.3-astra` instead of `gpt-6.2-sol`, still at medium (#335, user decision 2027-01-01): on the review benchmark it found more real defects with fewer wrong findings. Each review uses more of the Codex quota. An upgrade leaves a project's own `models.codex` of `ap-reviewer` in `config/agent-pack.json` as it is; copy the value to take it.
- `cross_check.py review` runs Claude Code's `/code-review` itself (#335): the agent `code-review` of a review step, with a model and an effort of its own in `clients`, in a copy of the repository without later history, as the review benchmark measures it. Its findings get the pack's ranks, findings file and usage record. See `docs/cross-check.md`, Code review as an agent.
- The usage records count the tokens and the requests of a headless `/code-review`, also of `review_bench.py run code-review`: it works in a subagent, and Claude Code's own `usage` and turns of such a run are zero, so they come from `modelUsage` and the subagent's transcript.
- `review_bench.py run code-review ... --model MODEL` reviews on that model instead of the client's default; the model ends the review's file name.

## [2.19.2] - 2027-01-01

- `manager.py` counts a headless run (`claude -p`) of a session as work of that session (#370). The client writes it a record like a session's, so one review took a slot of its own and `start` could refuse although one was free. `close` names the run and keeps its session open; without `/proc` (macOS), outside tmux or after its shell ended the run is still counted. `close` also refuses while another listed session names the same tmux pane.
- Small findings of a code scan of 2.19.1 (#371). A cross-check whose one side fails stops the other side at once; it ran to its end, or waited out a usage limit, and the paid answer was dropped. `review --with-changes` leaves no scratch folder with a partial patch when `git diff` fails. A review asks Antigravity for its version once, not twice. Three docstrings say what the code does.

## [2.19.1] - 2026-12-31

- `cross_check.py`: on a step of one agent `--pair A,B --fallback C` takes the agent that the pair replaced as a fallback (#359). It was refused as the step's second agent. A fallback that is one of the pair is left out, as on a step of two sides.
- `/ap-manager` works with a project's own claim register, `sessions.cards_command` (#366).
  - `manager.py close` accepts that the register gave an issue to another live session, and names the register in its refusal. It looked for the new holder only in the pack's claims, so a session with a successor could not be closed.
  - `status` shows the `next` of the cards, notes that the issues of stopped sessions are not in them, and names cards of sessions it cannot find. A card whose session ID changed with `/clear` stays with the session on its branch, which `close` then keeps open.
  - A live session whose folder was removed is listed and counted. It was left out without a word, so `start` could pass `max_sessions`; when its repository is not known, `start` and `close` refuse.
  - `status` says when the running work of a session could not be checked; only `--json` had it.
  - The successor of a manager is told to read `config/commands/ap-manager.md`: an agent cannot start the explicit-only `/ap-manager`.

## [2.19.0] - 2026-12-31

- `/ap-manager` makes one Claude Code session the manager of a repository (#361, user decisions 2026-12-31): it starts, follows, moves and closes the other sessions, brings their branches together, reports in one place and passes the role on when its context is full.
  - `scripts/manager.py take|status|start|close|hand-over` holds the facts and limits. `close` ends only an idle session in which nothing runs, whose folders are committed and pushed and whose issues are free or with a successor. The session cards and `session_guard.py status` name the manager.
  - `manager` in `config/agent-pack.json`: `max_sessions` (3), `stop_at_percent` (85 % of five hours, 95 % of the week) and `handoff_at_percent` (95 % and 98 %).
  - `scripts/new_session.py --name NAME` fills `{name}` in `AGENT_PACK_NEW_SESSION`. Change that variable to, for example, `ap-launch -n {name} --`; without the placeholder sessions start as before, and a named one says that its name was left out. A `new_session.py` of an older pack version passes `{name}` as it stands: when the variable is set for several projects, upgrade them first or let the launcher treat a literal `{name}` as no name.
  - `/ap-handoff` has a section for the manager's handoff (`config/commands/ap-handoff/manager.md`).
- The tests of `manager.py close` are skipped without `/proc`, as on macOS, where `close` always refuses.

## [2.18.0] - 2026-12-30

- Two tests of `bootstrap.py --recover` pass where the temporary folder lies behind a link, as on macOS; the command itself was right.
- `cross_check.py`: on a step of one agent a wrong `--fallback` (an agent named twice, `claude`, or the second agent itself) is reported as `--fallback: …`. It was reported under `config/cross-check.json`, which did not hold it.
- Twelve wrong messages and silently ignored options are fixed (fourth and last group of #346).
  - `bootstrap.py --recover` refuses `--upgrade` and `--accept-review` given with it, which it ignored. After an interrupted run the message names the whole command, `agent-pack upgrade --recover PATH` or its `bootstrap.py` form; after an `init` it named an option that `init` does not have.
  - `cross_check.py check --review --tier` refuses `--pair` like the other options a tier sets.
  - An error in a client's model or effort names the file that holds it, `config/agents.json` or `config/cross-check.json`; a missing step does too. A step with an unknown key is told which key, and a malformed `sides` no longer that it must stand alone, since `clients` may stand beside it.
  - `final-check` names line 0 and a reversed range (`a.py:20-10`) as such, not as past the end of the file.
  - The denial of `scripts/agent_model_guard.py` asks for a model no stronger than the agent's own, not for one weaker than the requested; an `opencode models` that could not start is no longer `exited None`; one Open item without an issue is "it", not "they".
- Five defects of the hooks and the daily steps are fixed (third group of #346).
  - With one mark in `context.handoff_at_percent` the agent is asked for the handoff at that mark in every transition. Outside the clear workflow it got only the mild text of a first mark, so the final instruction never came.
  - Parallel tool hooks name a mark once: `scripts/context_watch.py` reads and writes its state under a lock, for which a hook waits at most a second; without it a mark may still be named twice.
  - `/ap-day start`: the `models` step is SKIP when the list of newest models holds no model ID, or none of a pinned family; it said `OK … up to date`. `/ap-day end`: a failed `git status` or `git rev-list` makes the `handoff` step WARN; it could say `no open work`.
  - `scripts/doctor.py` takes every exact PEP 440 version of a uvx package as pinned (`==0.6`, `==1.2.3rc1`, `==1.2.3.post1`), not only three numbers.
- Twelve defects that gave a cross-check or a review a wrong result, or lost it, are fixed (second group of #346).
  - `review --tier` resolves the head and the start of the range once: a commit made between its two reviews gave them different commits. With `--with-changes` both read one patch, taken at the start; a subagent that reviews instead is given it as a file. `review` alone reads the uncommitted changes against the same commit too.
  - A worktree that cannot be removed at the end is a warning; before, it replaced the finished result of a review or a run. An error of Git or the system ends a run as `failed` with its text (it stayed `running` without one), and `clean` goes on after a damaged `status.json` or a failed removal, which it names on stderr.
  - An interrupted run no longer hangs in its wait for a usage limit, and a resumed one forgets the `waiting` entry of the run that was killed.
  - With `auto-free` the limits of several OpenCode models are compared by the time they reset, not by the seconds each one named at its own moment; the wait is counted from now.
  - `final-check` reads `Dockerfile:12` and `.gitignore:5` when the commit has the file, and whole paths with `$`, `@`, `+` or brackets. A `## Tasks` section whose tasks are no `### ` headings is a problem, and so is an empty one; both passed with 0 tasks. A section without tasks says `None.`
  - `requests` in the ledger of one-shot reviews counts model requests as `run_usage.py` does. It held Codex's shell commands or the tool calls of the others, so `clients.csv` has too low numbers for the days before this version.
- Eight defects that lost data or left a wrong state are fixed in `scripts/bootstrap.py` and `scripts/auto_clear.py` (first group of #346).
  - A pack installed as a wheel in a project's git-ignored `.venv` was taken for the project's own ignored files: `upgrade` planned to delete most pack files and `init` installed almost nothing. The pack asks Git only in its own checkout now; the lock no longer names the project's commit as the pack's.
  - `--accept-review` records the copy that was pending, not that of a newer pack running now, and a plain install over an installed project keeps `pending_reviews`.
  - `--recover` recognizes a run that had written its lock and only removes the journal (it restored the old files under the new lock before), and it classifies the files after the sync runs are rolled back, so a newly installed `AGENTS.md` goes too.
  - `auto_clear` no longer wipes a message sent after the handoff was armed: it reads the transcript, again right before Enter, and asks to arm again. Its messages escape `#` and `%`, since tmux ran a `#(command)` quoted from the pane, and after a `/clear` that worked it no longer advises another one.
- With OpenCode's `auto-free` a limit whose reset the client does not name is waited for `limit_wait_seconds` from the end of its own attempt (#352). The wait counted from the end of all attempts, so a run could fail against `max_limit_wait_seconds` although the time left fitted.
- `scripts/search_index.py` ends a Git command after two minutes and never lets it go to the network (#353). In a partial clone `git log --name-only` fetched the missing trees from the remote, without a limit; now the sync says `git log failed; commits not synced` there and goes on with the other sources. A clone that lacks only old file contents is indexed: the sync no longer detects renames, so a renamed file is found under both paths.
- New always-on rule `parallel-work`: with two or more tasks a session picks the form of work (one session, its own subagents, a second session, `/ap-parallel` or `--queue`) and says so in one short message, unasked (#340, user decision 2026-12-30). Nothing compared these forms before, so the user had to ask. The table of forms stands only in the rule; `/ap-parallel`, `/ap-handoff` and `/ap-whats-left` point to it. A second session and both modes of `/ap-parallel` still start only after the user's yes; the limits come from `config/parallel.json`. The thresholds are a first judgement.
- Open work is found across worktrees, branches and the tracker (#339). `search_index.py`, `sessions.py handoffs` and `/ap-whats-left` read the same list of handoffs: also those of every other live worktree, committed or not, and of pushed branches that are not merged, once per file name (the newest wins), with the branch on the line. Until now a handoff on an unmerged branch in its own worktree was not found. A handoff edited in the same second as the commit of its older text counts as the newer one. New `search_index.py find --open "WORDS"` lists only open issues, open PRs / merge requests and handoffs whose Open or Unverified items match (items whose issues are all closed are left out); `/ap-whats-left TOPIC` starts with it.
- `search_index.py find` adds the threads with any of the words, marked `any word`, when fewer than 5 hold all of them (#339). A few long sessions that held every word of a long query hid the open issue on the subject.
- The main sessions of Codex, OpenCode and Antigravity get the context reminders at both marks with `context.transition: new_session` too (#333). `main_context()` in `scripts/context_watch.py` reminded them only in the clear workflow, so such a session passed both marks without a handoff. They get no launcher and no reset command (`scripts/new_session.py` starts and closes Claude Code sessions only): the reminder asks for the handoff and ends with its Resume text, from which the user starts the next session, and step 10 of `/ap-handoff` is skipped after it.
  - This changes existing projects that never set `context.transition`: after the upgrade these three clients get the reminders (user decision 2026-12-30). `"transition": "manual"` or `AGENT_PACK_CONTEXT_WATCH=0` silences them; Claude Code and the clear workflow are unchanged.
- `scripts/new_session.py --keep-old` starts the next session while this one still runs work, and names that work in its output (#341). It refused before, although nothing closes with `--keep-old` (user decision 2026-12-30). A handoff whose Work in flight is not `None.` is still refused, since the new session could take that work for its own; the message says what to correct. Without `--keep-old` nothing changes.
- A Claude Code session sees what each other live session of the repository does now, plans next and has finished (#342). SessionStart shows a card per session (`now`, `next`, `done`, titles from the local index) in place of the plain lists of folders and claims, and a new UserPromptSubmit hook of `scripts/session_guard.py` says once what another session claimed, planned, finished or gave up since. New commands: `session_guard.py plan N`, `unplan N` (a warning, never a lock; plans end with the session) and `done N` (for a squash merge; a merge commit is seen by itself). A session counts as live while its process runs, so an idle one is shown too. A claim whose branch was merged or deleted now leaves the state file. Until now a session learned the others' folders and claims at its start only.
  - New setting `sessions.cards_command`: a shell command that prints the cards as JSON, for a project that claims issues in a register of its own (docs/configuration.md has the format). A failing, slow or invalid command falls back to the plain lists.
  - `.claude/settings.json` is project-owned: add the UserPromptSubmit hook of `scripts/session_guard.py` by hand in an existing project; bootstrap and doctor name it.
- `scripts/usage_windows.py [CLIENT ...] [--json] [--max PERCENT]` shows how full the usage windows of Claude Code, Codex and Antigravity are and when each resets (#335). Each client reports it in another form (used or remaining, UTC, local time or an epoch), so an agent that read them itself could mix them up. The script asks the clients without a model run (`claude -p /usage`, `account/rateLimits/read` of `codex app-server`, `agy usage --json`) and prints the used percent and the local reset time of every window. `--max` exits 1 when a window is at the percent or over it; windows that cannot be read exit 2 and are never taken as free.
- `review_bench.py run` starts no review when a usage window of its client is used to `usage_cap_percent` (new key of `config/review-benchmark.json`, 80; null: never asks) or cannot be read; `--over-cap` starts it all the same (#335).
- `review_bench.py run` writes a JSON record beside the review for every attempt that started a client, also a failed one: model and effort asked for, model reported, client version, hash of the reviewer's definition, seconds, tokens, dollars, billing, exit code and error class (#335). A repeated cell keeps the earlier records. Until now only the printed line and the log had some of this, so failures and silent model changes could not be counted afterwards.
- `review_bench.py show --pairs` counts one review, every kind run twice (the A+A control) and every pair of two kinds, with the pair's gain over that control and 95% intervals from resampling the changes (#335). Pairs were counted by hand before.

- The pack's own `config/agent-pack.json`, which a new install copies, sets `context.transition` to `new_session` instead of `auto_clear`. Since 2.17.0 made `auto_clear` that value it has not cleared a conversation in the pack's own repository: every transition ended with the user typing `/clear` and `Continue`. With `new_session` the agent starts the next session from the handoff itself (`scripts/new_session.py`) when `invocation.new_session` is `auto` and `AGENT_PACK_NEW_SESSION` names a launcher. `auto_clear` and `clear` stay available per project; an existing project keeps its own config.

## [2.17.0] - 2026-12-29

- `tidy.py` and `worktrees.py --gc --yes` no longer remove a worktree under a holder that comes back at that moment (#326). Between the last read of the session records and `git worktree remove` the holder's session could go on: the session guard wrote its record, allowed the edit, and the folder was gone. Now both read the holders a last time and write themselves as the folder's holder, marked `removing`, in one step under the lock that the session guard takes for its records (`removing()` in `scripts/worktrees.py`). A holder is recorded before that read and keeps the worktree, or its edit is refused with a message that names the removed folder and gives a `git worktree add` command, also with `sessions.same_folder` `warn`. The lock is not held while Git removes the folder, so a large one does not make the hooks of other sessions wait. A lock that stays busy for 2 seconds keeps the worktree: `the session records are locked by another process; try again`. `worktrees.py --gc --yes` did not read the records again at all; it now prints `kept: PATH (REASON)` for such a worktree and goes on with the next, and `/ap-day end` shows that line, also when a later removal fails. The mark of a running removal does not go idle after `sessions.idle_minutes`, so a second `tidy.py` or `--gc` keeps the worktree, and `session_guard.py release` refuses to drop it (both found by the review before the push). 10 new tests.

- A session in a linked worktree can use the clear transition (#329). `clear_handoff.py` named the marker of an armed handoff by the worktree's folder and took the handoff only from that worktree. A repository that ignores `docs/agent-memory/sessions/` has its handoffs only in the main checkout, so `--arm` in the worktree refused them, and a handoff armed from the main checkout was never found by the hooks of the session in the worktree: with `auto_clear` the Stop hook returned `{}` without `/clear` and without a refusal line (seen 2026-12-28, the first real transition after `auto_clear` became the default). Now the marker is named by the repository (its common Git folder), the Claude Code process and its start time; `--arm` (both forms) takes the worktree's handoff, else the main checkout's by the same name or by its whole path, and records which checkout holds it (`holder`); the `SessionStart` hook and the `Continue AP-…` phrase load it only from a checkout of the same repository and name it by its whole path when it is not in the folder the conversation starts in. The phrase of Codex, Antigravity and OpenCode stays bound to the worktree that armed it. A worktree branched before this change arms with the old name until it is rebased. 7 new tests with a real repository and linked worktrees.

- `context.transition` of the pack's `config/agent-pack.json` is now `auto_clear`, so a new install gets it too (it was `clear`): at the second context mark Claude Code in tmux arms the handoff, ends its turn, and the Stop hook `scripts/auto_clear.py` types `/clear` and `Continue`, so the next conversation starts from the handoff's Resume without the user. Outside tmux, with `AGENT_PACK_AUTO_CLEAR=0`, with work in flight or with text in the prompt it refuses with one line and the manual `/clear` and `Continue` stay, as with `clear`; Codex, OpenCode and Antigravity treat it as `clear`. An existing project keeps its own `config/agent-pack.json`: set the value there to opt in (the Stop hook is in the pack's `.claude/settings.json`). User decision 2026-12-28.

- `review_bench.py run ... --current LABEL` reviews a fixed change with the reviewer's definition as the checkout holds it now, not the one of the reviewed commit (#325). The benchmark took `.claude/agents/NAME.md` and `.codex/agents/NAME.toml` from the reviewed commit, so the fixed changes were always reviewed with the instructions of their own day and a new line of instructions could not be checked on them. The review goes to `<kind>-<effort>-LABEL.md`, so `show` lists it beside the one without the line; in the copy `git status` and `git diff` do not show the replaced definition; `code-review`, a missing definition and a label that has other characters than letters, digits, `.` and `_` or is the name of an effort (its file could be another review's) are refused before a client starts, and so is a definition that is a link in the reviewed commit or that the commit's `.gitignore` keeps visible in `git status` of the copy. `docs/review-benchmark.md` has a new section, "Instructions that grow from misses": one line per kind of defect that at least two candidates missed, reviewed again over all fixed changes, kept only when it finds the miss without more wrong findings than the reviews without it; one line per run, and a control run with the same definition and model, since two runs of the same reviewer differed more than the three lines of the pack's first loop changed (none was kept). 3 new tests.

- `tidy.py` and `worktrees.py --gc` offer a merged worktree again while the Claude Code process that used it still runs (#323). `live_holders()` in `scripts/worktrees.py` counted a folder as held as long as its holder's process ran, and one Claude Code process is one holder across `/clear`, so a process that ran for days held every worktree its sessions had edited: `tidy.py` printed `Worktrees to remove: none` for 18 clean, merged, pushed worktrees. Now the session guard's own rule applies: a live holder that changed nothing there for `sessions.idle_minutes` loses a worktree without uncommitted changes (a missing folder stays with its holder). `tidy.py` lists a clean, merged, pushed worktree that a live session still holds as `kept: PATH (held by a live session (pid N, last change M min ago; free after 30 min without a change))`, or `(the session records cannot be read)`, unless another reason keeps it anyway (new work, the folder tidy runs in, a process inside it); it printed no line for either. It reads the records again just before it removes a worktree, so a holder that came back after the plan keeps it.

- A private key begin marker without its end marker no longer masks the text to its end (#321). `scripts/redact.py` masked from the begin marker to the end marker or, without one, to the end of the text, so a review answer that quoted the marker was saved cut off: the review file of #311 and its log ended inside the first finding. A key now ends at the first end marker that comes before any other begin marker. Without one (a quoted marker, a key cut short such as `head -5` of a key file) the mask covers the rest of the marker's line, the `Proc-Type` and `DEK-Info` lines of an encrypted key with the blank line after them, and the key lines that follow: a line with 20 base64 characters in a row, whatever stands around them (an indent, the sign of a diff, a quote, a JSON string, a `+` that joins strings, a line number, a file name, a time), or a shorter line that holds one such run and no other letter or digit; the text after that stays. This holds wherever a whole text is masked: the review answers, round results and runner logs of `cross_check.py`, the `clear_handoff.py` summary and the Bash output that `output_redact.py` masks. Known limits: a line right after such a key is masked with it when it is one word (`Done.`, `- fixed`) or holds 20 base64 characters in a row (a hash, a long path); the last line of a cut-short key stays readable when it is under 20 characters and a number or word stands beside it (`cat -n` of a key cut in its last line).

- `sessions.py archive` moves handoffs by age and keeps the newest ones (#319, user decision 2026-12-27). A handoff moved only when a later one continued it and carried over every Open and Unverified item, or when all its items named closed issues, which in practice moved almost nothing: 0 of the pack's own 76 handoffs, so `/ap-whats-left` kept reading 259 Open lines of handoffs up to three weeks old.
  - New keys of `config/tracker.json`: `archive_after_days` (7; 0: no age rule): a handoff whose file-name date is more than that many days before today moves, reason `older than N days`; `archive_keep_newest` (15; 0: none): the newest handoffs never move, by any of the three rules. Both are whole numbers from 0; another value is refused with the key's name, exit 2, nothing moved. `templates/tracker.json` has both.
  - The Open and Unverified items of a handoff moved by age leave `/ap-whats-left`. Its dry-run line counts those that name no issue (`older than 7 days; 3 of its Open and Unverified items name no issue`), and `/ap-day end` tells the session to say that number.
  - `search_index.py find` and `sessions.py --memory` (also `show handoff:NAME`) read `sessions/archive/` too; they read `sessions/*.md` only, so an archived handoff's decisions were no longer found. A name in both folders is read in `sessions/`.
  - Nothing moves without the user's yes, as before: `sessions.py archive --apply`, or the `archive-handoffs` step of `/ap-day end` with the list's ID.
  - Upgrade: a project with more than 15 handoffs gets its older ones listed by the next `/ap-day end` or `sessions.py archive`; set both keys to 0 in `config/tracker.json` to keep the earlier behaviour (`archive_after_days` 0 alone still keeps the newest 15 out of the two older rules). Where handoffs are in Git the move is a `git mv` to commit. An age limit that no date can reach (past year 1, such as 1000000) is no age rule, like 0. 6 new tests.

- `queue_state.py init` refuses a task without a `tier` when the queue's policy reviews every task (#310): `task <ID>: a review tier is needed when every task is reviewed`, exit 1, no queue file written. Such a task could never finish: `record-review` refuses it whatever the reviewers ("required task review evidence is incomplete") and the publication check asks for the same evidence, so the session learned it only after the task's commit was verified and reviewed. A policy without the `review_each_task` key counts as true, as `record-review` reads it. Without a policy (no `--policy-root`) or with `review_each_task` false nothing changes, and a queue file initialized earlier is not touched: its task without a tier is still refused at `record-review`. The status does not matter: a BLOCKED or EXTERNAL task needs a tier too, since it can be queued after its answer and no command sets a tier later; `config/commands/ap-parallel/queue.md`, section 7.2, which gave a tier only to CLEAR and RISKY tasks, now gives those two the tier they would run at. 1 new test.

## [2.16.0] - 2026-12-27

- `/ap-cross-check` checks the form of `final-result.md` before the plan is approved (#315). Nothing checked that the file the session writes has the form of `templates/cross-check/final.md`: `cross_check.py` only knew whether it exists, so a task without acceptance criteria or with a cited line that is not in the checked commit could reach the approval and an implementer.
  - `python3 -B scripts/cross_check.py final-check [RUN]` prints one line per problem and exits 1: a task of `## Tasks` without an `Evidence:` item that cites a `path:line`, without `Acceptance criteria:` or without `Found by:`, and every cited `path:line` whose file is not in the run's checked commit or whose line is past the end of the file there (read at the commit, not in the working tree). `final-result: form ok (...)` and exit 0 otherwise. A run with `--with-changes` gets the form checked and its cited places not read. Citations are read in the whole task, heading included, and a backtick span that is one citation is one path (a path with spaces); a deeper line and the lines of a code fence are text of the item above them, never a label.
  - `templates/cross-check/final.md` names the form: the `## Tasks` heading, a `### ` heading per task and the three labels, in English in every `language`; a citation is written with its path from the repository root. The Final step of `config/commands/ap-cross-check.md` runs the check after writing the file and corrects it until it passes.
  - The check is in the new `scripts/cross_check_final.py`, which an upgrade copies with the other `cross_check_*.py` modules. 14 new tests.
- The `/ap-preflight` command is removed (#313, user decision 2026-12-27). Its 15 lines wrapped one script call and pointed back to steps 7, 7a and 8 of the `ap-docs-sync-before-push` skill, and no session started it in 20 days of December. `scripts/preflight.py` and the gate did not change.
  - What only the command text said is in `docs/configuration.md`, section `config/ci-checks.json`: how a check's `command` and `install` steps run and time out, and the Trust paragraph (read `config/ci-checks.json` in a repository you did not write). README and `AGENTS.md` name the script.
  - Upgrade: `bootstrap.py --upgrade` deletes `config/commands/ap-preflight.md` and sync drops the generated skill and the OpenCode command. A project whose own `config/agent-pack.json` still lists `ap-preflight` under `invocation.auto_commands` keeps working: sync passes over the name of a removed command (`sync_agents.REMOVED_COMMANDS`) instead of failing with `names no command in config/commands`, which rolled the upgrade back, and the upgrade prints `note: invocation.auto_commands names ap-preflight, which the pack removed; delete the name from config/agent-pack.json`. Any other unknown name is refused as before. A project that edited its copy of the command gets a conflict, as for every removed pack file. The note is not printed while the project keeps a command file of that name.
- `/ap-handoff` retypes less and arming checks the handoff's length (#311).
  - `sessions.py handoff-facts --write FILE` creates the handoff file: the template of `config/commands/ap-handoff.md` (read from that file, so there is one copy) with the `Date`, `Branch` and `Working tree` lines and the generated sections `## Branches and PRs`, `## Working tree` and `## Checks` in place; every other line stays as its `<...>` text for the session to replace. It never writes over a file that exists (exit 1). The printed facts are unchanged, and a last line names the file. The command text's steps 1, 3 and 4 use it. `handoff-facts` masks its output line by line now: a commit subject that quotes a private key marker lost every line after it, the generated sections too, and `--write` would have written them empty.
  - The handoff template has a `## Working tree` section: the worktrees that are not clean, left out when there is none. Step 1 said to paste the generated section and the template had none, so handoffs differed.
  - `clear_handoff.py --arm` (both forms) refuses a handoff over the length limit of `check_memory.py` (100 lines, 120 with the data sections): `handoff has N lines; shorten it to about 100 (ap-handoff step 6), then arm again`. Open items without an issue do not refuse it; a `Note:` line after the arm message gives their number and lines (a project with a tracker). `check_memory.py` itself reports as before.
- `/ap-parallel --queue` takes two more steps from the script instead of the session's reading (#308). Both were deterministic work done from prose, where a slip went unnoticed until the publication check, if at all.
  - `queue_state.py verify --record` adds a `next` list to its JSON on exit 0: the remaining commands of `DONE` for that task, in order, with the queue file, the task ID, both SHAs, the tier, the precheck indexes and the run folder filled in (`record-check` for worker checks and per precheck, the review, `release --status reviewing`, `record-review` with one reviewer option per review the tier asks for, `review_coverage.py record`). `<...>` marks what the session supplies. A step that does not apply is left out; with `review_each_task` false the list ends with `record-review` alone; a fixup task's review is `review --fixup --since <the verified base>`; for a task ID with a `/` the review's `--output` stays `<report file>`, since the ID as a file name would leave the run folder. The list is advice of that call and is not recorded in the queue file.
  - New `queue_state.py classify --tasks FILE [--policy-root PROJECT]`, read-only: per task of a draft tasks file `risky` (a write-set entry matches a `risky.paths` glob, or the `title`, `done_when` or `text` names a `risky.keywords` word, matched as the publication check matches them), the matching `paths` and `keywords`, and `reaches`: up to five tracked risky files under a folder or a glob of the write set (`reaches_total` when there are more), for the session to judge. `risky: false` is no verdict on the other risks.
  - `queue.md` 7.2 and `DONE` name both outputs. Tests: 6 new (queue_state 3, queue_workflow 3).

- `/ap-parallel` reviews a task or a group with one command per tier (#306): `cross_check.py review --tier low|normal|high --mode group|queue` runs every review the tier asks for and ends with a `result N:` line per review and `next:` lines for what the session still runs (exit 3), or `next: nothing to run` (exit 0). The tree was prose in four command texts that already disagreed with the script; a missed branch meant a review weaker than the tier asks for. `review --level`, `--step` and `--fixup` did not change, nor did the defaults of `config/check-levels.json` and `config/agents.json`.
  - New key `review_tiers` in `config/parallel.json` (`templates/parallel.json`): per tier the check level, the steps per mode and `subagent_model`. The defaults are what the texts named, so a project needs no edit; a tier or a key it leaves out takes the template's, and `queue_state.py validate-config` checks it.
  - `cross_check.py check --review --tier T --mode M` is the readiness check of the plan in both modes; it exits 1 when a review of the tier would fall to the `ap-reviewer` subagent for want of any agent of its step.
  - Behaviour that changed: the two reviews of a high tier run one after the other, so the second never goes to the agent that gave the first (slower; the rerun with `--second` is gone). A low queue task in a project whose `config/agents.json` lacks `parallel.review-low` is reviewed on `queue.task-review` (the texts said `parallel.review`), as `review --level 1` already did. A second step the project lacks asks the agents of the first step after the one that answered, then the `ap-reviewer` subagent. A normal tier's subagent is told `sonnet` by the script too. `--tier` refuses `--level`, `--step`, `--second`, `--fallback`, `--fixup` and `--continue`.
  - Wrong settings end `--tier` with exit 1 before any review runs (an invalid `config/agents.json`, a step of two sides, a `config/parallel.json` that is no object); only an agent that is not ready, fails or gives no answer hands a review to the subagent.
  - `queue_state.py record-review` and the publication check ask for as many different reviewers as the task's tier has `queue` steps; `init --policy-root` counts them into the queue's policy (`review_counts`), and a queue started before keeps two for high and one otherwise. The `--single-fallback` exception covers every `no review:` result: fewer reviewers than the tier asks for are accepted with a reason when `ap-reviewer` is one of them (it was `ap-reviewer` alone, which left a task of a three-step tier reviewed by an agent and `ap-reviewer` unable to reach publication).
  - The texts of `/ap-parallel` (`queue.md` 7.1, 7.2, the plan, `DONE`, other clients; `review.md`; the readiness check of `ap-parallel.md`) name the one command and act on its lines. Tests: 25 new (cross_check 17, check_levels 3, queue_state 3, queue_workflow 2); those of the command texts follow the new texts.

- `red_green.command` in `config/parallel.json` must contain `{tests}`. Without it the command ran as written, so one that runs other tests could report `red_green` for changed test files it never got. `verify` and the config check now refuse such a command and say why; null (off) stays valid. Tests: 1 new, 1 extended (queue_state).

## [2.15.0] - 2026-12-25

- `cross_check.py review` no longer deletes a findings file somebody filled in (#302). A second review with the same `--output` removed `<output stem>-findings.json` before reading the new answer, so verdicts not yet recorded with `run_usage.py findings` were lost without a word, as was a hand-written file of that name. An older file that is not a review's untouched list (every `verdict` and `status` empty) is now kept next to it as `<output stem>-findings.N.json`, and a `note:` line names both paths. An untouched one is replaced or removed as before, and the review itself never fails over it.
- `/ap-parallel` reviews carry their check level and the start of their range (#298). Both modes now run `cross_check.py review --step <the tier's step> --level N --since <the commit before the task, or the group's base>`, with N 1 for a low tier, 2 for normal and 3 for high on both reviews. So a level's `effort` and guard check of `config/check-levels.json` reach queue and group reviews, their usage records have `level`, `start` and `sha`, and `run_usage.py reviews` can fill `only` for the two reviews of a high task. With the template's levels (every `effort` null) the agents, models and efforts are as before; a high task's review now also gets level 3's guard check (`guard_mutation`). When a project's level is no review or needs `--reason`, the command refuses it (exit 1, `cross-check: level N ...`) and the texts run it again without `--level`, so the external review is kept. Only the command texts changed, the script already took these options together. A review by the `ap-reviewer` subagent still has no range in its record. Tests: 3 new (cross_check 2, commands 1).
- The irreversible-action gate holds more infrastructure commands as `deploy` (#299): `tofu apply`, `tofu destroy`, `terragrunt apply` and `destroy` (also `run-all` and `run --all`), `cdk deploy`, `cdk destroy` (also under `npx`), `pulumi up`, `pulumi update`, `pulumi destroy`, `state rm` of `terraform`, `tofu` and `terragrunt` (also `terragrunt run -- state rm`), `aws s3 rm --recursive`, `aws s3 rb`, `aws iam attach-role-policy` and `aws cloudformation delete-stack`. Their read-only forms pass (`tofu plan`, `terragrunt plan`, `cdk diff`, `cdk synth`, `pulumi preview`, `terraform state list`, `aws s3 ls`, `aws s3 rm` of one object, `aws iam list-attached-role-policies`, `aws cloudformation describe-stacks`). Three additions to how an entry of `publish`, `deploy` or `outbound` is matched: an option word in an entry (`aws s3 rm --recursive`) must be given by the command as well, anywhere, also cut short (`--rec`, which the AWS CLI accepts), while an entry's option with a value (`-chdir=prod`) stays that word alone; a subcommand word right after an option the guard does not know is read both as its value and as the subcommand, so `aws --profile s3 s3 rb` is held; and the new key `no_dry_run` (`tofu`, `terragrunt`, `cdk`, `pulumi`, `aws`) names programs whose held commands stay held with `--dry-run`, since they have no such option. No new class; the entries that were there match as before. `config/guard.json` is project-owned: a project that has the file adds the new `deploy` entries by hand (the upgrade preview marks it REVIEW); `no_dry_run` comes from the template until the file names it. Tests: 2 new, 71 new probe vectors in `scripts/test_guard_vectors.json`.
- What became of each review finding is recorded one by one, in the review benchmark's words, and counted per reviewer (#292). Runs without such a record, the short `{id, status, reference}` shape, and the output of `report` and `baseline` for them did not change; nor did the check levels, chains and efforts. Records stay in the local usage file.
  - `run_usage.py findings RUN --file FILE` also takes `defect`, `verdict` (`REAL`, `WRONG`, `UNSURE`), `weight` (`HIGH`, `MEDIUM`, `LOW`) and an optional `defect_id`, and refuses a verdict that contradicts the status. The run's confirmed and rejected counts then come from the verdicts, and `outcome` refuses numbers that disagree.
  - `run_usage.py reviews [--days N]` prints found (high or medium), high, low, wrong and unsure per reviewer, model and effort, with the reviews that have no verdicts and the defects only that reviewer found on a range two of them read.
  - The review prompts ask for a JSON list of the findings before the `Findings:` line. From a valid one `cross_check.py review` writes `<output stem>-findings.json` with verdict and status empty, and its `usage record:` line names the `findings` command; without one it prints a note and the review counts as before. `fixup-brief` leaves the list out of the findings it parses.
  - Step 7a and both `/ap-parallel` modes ask the coordinator to fill and record that file (`docs/cross-check.md`, Record what became of each finding). A review by a skill has no usage record, so it cannot be recorded. A stored finding list that `findings` would refuse counts as not recorded, so one bad line of the usage file stops no reader. Tests: 12 new (run_usage 7, cross_check 4, commands 1).

- A review chain may end in `skill:NAME`, and a check level may set an effort (#291). The defaults did not change: no step of `config/agents.json` names a skill and `effort` is null at every level.
  - `skill:code-review` (Claude Code's `/code-review`) as the last entry of a step of one agent: `cross_check.py review` ends on it with exit 3, as on `subagent:NAME`, and names the skill, the range and the effort; the session runs it itself, marked `not independent` for Claude Code's work. `check --review` accepts it; a cross-check side refuses it. It leaves no usage record. The exit-3 line now names the range for a subagent too.
  - `effort` (`low`, `medium`, `high`, `xhigh` or null) of a level and of `fixup` in `config/check-levels.json`: `review --level N`, `review --fixup` and `start --level N` run the step's clients at it, `--effort` of `start` wins (for a named OpenCode model too, which `--effort` alone leaves out), and the usage record carries it. OpenCode's `auto-free` takes none and prints a note. `check_levels.py` shows an Effort column.
  - Why: in a review benchmark (2026-12-25) the reviewer and its effort weighed more than a second vendor. Tests: 11 new (cross_check, check_levels, commands).

- Review benchmark (#290): `scripts/review_bench.py`, started by hand only, measures which code review finds the most real defects on fixed merged changes, at what time and price. `run KIND BASE COMMIT EFFORT OUT` reviews `BASE..COMMIT` in a copy of the repository without later history (`code-review`, `subagent:NAME` or `codex:NAME`); `blind` gives the reviews letters and hides client and model names; `merge` adds the judges' lines to `verdicts.txt`; `show` counts per review; `reproduced COMMIT N REFERENCE` marks a defect a test reproduced, which `show` counts apart; `init` copies the files of `templates/review-benchmark/`. `blind` keeps a name inside a path, so a judge can open `.claude/agents/x.md`; `merge` writes nothing while a line meant as an answer is unread, whatever its layout. Settings in the new project-owned `config/review-benchmark.json` (an upgrade adds it; doctor warns about an invalid one). No command, check level or schedule calls the tool. Method and limits: `docs/review-benchmark.md`, which an upgrade ships to projects. Tests: 22 new (review_bench 21, doctor 1).

- The default `queue.task-review` chain is now Codex, Antigravity, then the `ap-reviewer` subagent (#289, user decision 2026-12-25): in a review benchmark OpenCode's free models found few real defects and many wrong ones. `review --second opencode --fallback none` still asks OpenCode by hand. The other steps keep their chains.

- A review by an agent in the new `weak` setting of `config/agents.json` (`client` or `client:model`; default `["opencode:auto-free"]`, also when the key is missing) is marked `weak fallback` in the output file's header, on a `review:` line and in the PR comment line; it still counts. `config/agents.json` is project-owned, so an upgrade does not change it: to take the new order, remove `"opencode"` from `steps["queue.task-review"].fallbacks`; the mark applies without any edit, and `"weak": [...]` changes it (`[]` marks none). A fixup's review that continues a saved session keeps the mark of its first review, whatever model the fixup's step gives the client; an entry with a space around the model is rejected, since it would never match. Tests: 6 new (cross_check, review_coverage).

- `queue_state.py verify` can run a red-green check (#288): with `red_green.command` in `config/parallel.json`, the test files a branch adds or changes must fail on the base (with the branch's versions of those files) and pass on the branch, each run in a temporary detached worktree. Before, "the new tests fail without the change" was only a claim in the implementer's report. `not_green` is a problem (exit 1), `not_red` only with `require_red: true`; `unknown` (a timeout, a command that could not start, exit 75, 126 or 127) is never a pass. `--json` and `--record` carry `red_green`, and both `/ap-parallel` modes say what to do with each status. Off by default (`command: null`); granularity is the file. A setup step that fails should exit 75, since every other failure on the base counts as red (`docs/configuration.md`, Red-green check). Command output that is not UTF-8 no longer stops `run_shell` (also for the checks of `preflight.py`): a failing run keeps its exit code. Tests: 12 new (queue_state).

- `search_index.py status` names the boards it reads (#286): `projects` (`["owner/5"]`, `[]` for none) and `settings_root`, the main checkout whose `config/tracker.json` counts for every worktree. Before, no configured board looked like a clean read of all boards. When the worktree configures other boards than the main checkout (for example one that is behind), `status` warns on stderr; stdout stays JSON. Tests: 2 new (search_index).

- Tests of `scripts/session_guard.py` no longer fail on a busy machine (#280): one Git call over the limit of 4 seconds made an expired claim count as live, as it should in a hook run, and the flag for it (`gave_up`) stayed set for the next test. The tests reset it and raise the limit, now the constant `GIT_TIME`. No change in behavior.

## [2.14.0] - 2026-12-23

- `search_index.py whats-left` no longer reports Status changes that did not happen (#279): when the project fields were not read (a token without `read:project`, a forbidden or failed board), it does not compare the Status, keeps the Status of the last snapshot and says so; new, closed and commented issues are still compared and saved. Before, a changed `projects` list with a failed read saved the cleared fields as the baseline. A failed issue or open-issue read still leaves the whole snapshot alone. Tests: 1 new (search_index).

- Typing (#253): the last eight modules, `bootstrap.py`, `cross_check.py`, `cross_check_runner.py`, `cross_check_status.py`, `doctor.py`, `local_ci.py`, `sync_agents.py` and `usage_ledger.py`, are in `local_ci.TYPED` and checked by mypy, so `local_ci.UNTYPED` is empty. No change in behavior: besides annotations only casts, asserts on values the code already needed, and renamed locals.

- Freshness of the search index (#274): `scripts/search_index.py status` prints JSON with the last clean sync (`last_success`, the time it started) and the last error of each dataset (`documents`, `issues`, `open_issues`, `project_fields`), without a sync or the index lock, so a caller such as a claims or board script can decide between the index and the tracker. A failed board read no longer moves the board's sync time: it is read again on the next sync, and a query inside `sync_interval_seconds` still names the error. `tasks --format json` gives each item `projects`, the configured boards it is on (new table `issue_project`, also for items without a field value), and `--meta` wraps the list with `total`, `shown` and `datasets`. Schema 5: an existing index is rebuilt once, so the first `whats-left` after it has nothing to compare with.

## [2.13.1] - 2026-12-22

- `scripts/worktrees.py --gc` (and so `/ap-day end` step `worktrees --clean`) never lists a locked worktree (`git worktree lock`) as removable, missing or not: the dry run offered it, and after the yes `git worktree remove` refused it, so the step stopped with a WARN halfway through the approved list (found by a live run on a scratch repository). The report line shows `locked`; `scripts/tidy.py` still lists a locked worktree as kept (`locked`).
- Tests for invalid `skills.exclude` names (`["Bad"]`, `["a/b"]`, `[1]`, `["../review"]`, `[""]`) in `scripts/test_sync_agents.py` (#259, low finding of its review).

## [2.13.0] - 2026-12-22

- Haiku price in the usage ledger (user decision 2026-12-22): 0.5 / 2.5 / 0.05 (input, output, cache read per 1M tokens) instead of Haiku 4.5's 1 / 5 / 0.1. Haiku 5.5 is priced by prompt length (0.1 / 0.5 / 0.01 up to 100,000 tokens, five times that above); the ledger does not split requests by length, so it counts the higher price as an upper bound. A project's own `config/usage.json` keeps its prices until the project changes them.

- Claude Code models are family aliases instead of pinned IDs (user decision 2026-12-22): `config/agent-pack.json` (`models.claude` of the six subagents), `templates/agents.json`, `templates/cross-check.json` and the pack's own `config/agents.json` / `config/cross-check.json` say `opus`, `sonnet` and `haiku` instead of `claude-opus-5-5`, `claude-sonnet-5-5` and `claude-haiku-5-5`, so a new Claude model (Opus 5.6 and Sonnet 5.6 replaced 5.5) arrives with a Claude Code update and no config change; generated `.claude/agents/*.md` say `model: "opus"` and so on. To hold a model on one machine set `ANTHROPIC_DEFAULT_OPUS_MODEL`, `ANTHROPIC_DEFAULT_SONNET_MODEL` or `ANTHROPIC_DEFAULT_HAIKU_MODEL`; a full ID still works. The model guard, the price lookup (family by substring) and the cross-check model check already took an alias; two new tests cover the guard tier and the price family from an alias and the sync test now expects aliases. A project's own `config/agents.json` and `config/cross-check.json` are project-owned: an upgrade shows them as REVIEW and the project switches them itself.
- `skills.exclude` (#259): a project-owned list of pack skill names in `config/agent-pack.json` that the project leaves out because it has its own (the case: `ap-ui-mockup` next to a project's `*-ui-mockup`). Bootstrap and `--upgrade` do not copy them or record them in the lock (for a shared command also `config/commands/NAME.md` and its folder), sync generates no skill, OpenCode command or deny rule for an excluded command, an unchanged copy from an earlier install is removed (hashes of the lock and of `.agents/agent-pack-state.json`), an edited one is kept and reported (stderr, `--preview` as KEPT) and becomes the project's own. An unknown name warns on bootstrap, an excluded command that `invocation.auto_commands` lists is refused, A plain bootstrap after a new exclude keeps the lock entries of the unchanged copies, so the next `--upgrade` removes them, and an edited command keeps its folder. The project's own skill takes another name than the excluded one. `doctor.py` names each excluded skill (WARN while a copy, also a command folder, is still in the project, or when neither the project nor the pack source the lock names has that skill). Tests: 12 new (bootstrap 6, sync 4, doctor 2).

- Typing (#253): eight more modules are in `local_ci.TYPED` and checked by mypy: `check_clients.py`, `clear_handoff.py`, `cross_check_common.py`, `cross_check_launch.py`, `cross_check_prompts.py`, `cross_check_worktree.py`, `notify.py` and `sync_backups.py` (annotations only, no change in behavior; `RunError` declares its `attempts`). `agent_runners.py` and `context_watch.py` are annotated and checked too, so `cross_check_launch.py` types `limited`, `attempts`, `record_runs` and `run_usage` with `agent_runners.Result` instead of `Any`, and `statusline.context_part` takes a `Sequence[int]` for the marks (annotations only; `agent_runners.dict_of` replaces the repeated object-or-`{}` test). Tests: none new.

- Handoff hygiene (#261): `scripts/check_memory.py` warns (never fails) about a handoff in `docs/agent-memory/sessions/` (not `archive/`) dated today or later (`--handoff-since YYYY-MM-DD` moves the cut-off; old handoffs stay quiet) whose Open item has no `-> #N` or issue number (only when `config/tracker.json` is not `kind: none`), that has no or an empty `## Resume`, or that is longer than about 100 lines (120 with `## Data changes` / `## Data state`). Handoffs get an optional `Continues: <file>` header line (`/ap-handoff` template), and `sessions.py archive [--apply]` moves into `sessions/archive/` (`git mv` when tracked; dry run by default) a handoff that a later one names in `Continues:`, or whose Open and Unverified items all name issues the tracker reports closed; never a handoff dated today or later, and an unknown state, an unreadable tracker or an item without an issue keeps it. `sessions.py handoffs` and the memory documents read only the top of `sessions/`, so archived handoffs leave them. Tests: 7 new (check_memory 2, sessions 5).

- Write-through tracker updates and an outbox (#264, parts Write-through and Outbox): after each successful write `sessions.py decide` reads that one issue again into the search index under its lock (GitHub: one GraphQL issue query with the fields of the issue sync, so labels, assignees and links stay right; GitLab: the issue and its notes; the project fields stay as they are), so the index is right without a full sync; a failed read only warns and the decide still exits 0, `--dry-run` reads nothing. When gh or glab cannot reach the tracker (OSError, timeout, or output that says network, TLS, rate limit or HTTP 502/503/504) the write goes into a new `outbox` table of the index (`queued in the outbox: ID #N ACTION`, exit 3); a not-found, permission or validation failure stays exit 1 and is never queued, and a GitLab close whose note went through records that only the close is left. The table survives a schema change and `index --rebuild` (of an index that cannot be read the old file and its `-wal` and `-shm` are kept together as `index.db.corrupt-<time>-<pid>`, mode 600, copied before the file is opened, and the path printed), but deleting the index file loses the queued writes. Only `search_index.py index` and `sessions.py outbox send` send the pending rows, never a query (`find`, `tasks`, `dupes`, `related`, `whats-left`), so `ap-whats-left` stays read-only; a query footer only says how many writes are queued (the JSON modes of `tasks` and `dupes` say so on stderr, stdout stays JSON). A send goes oldest first through the decide calls and deletes each sent row, refreshing its issue; a row whose issue's `updated` changed since it was queued, whose issue the index did not know then (no base: a call that timed out may have been applied), or that the tracker refuses, is held and printed, not sent, and the held note says the change may be this very write, so check the issue first; held rows from earlier runs are printed by every `outbox send` and counted in the `index` footer; a GitLab close whose note went through takes its base after the note (the issue is read again; when that fails the row is held); an unreachable send stops and keeps the rest. New `sessions.py outbox` (list), `outbox send` (the pending rows now, each issue read first; `--held ID --yes` sends a held one on the user's yes; in a project without a tracker it prints a note and exits 0) and `outbox drop ID --yes`; exit 0 ok or nothing to do, 1 error, 2 without `--yes`, 3 still unreachable. `/ap-one-by-one` tells the user a queued write and goes on. 15 tests in the outbox part of scripts/test_search_index.py.

- `/ap-day start|end` (#264): `scripts/day.py MODE [--only a,b] [--yes]` runs an ordered list of steps, each an existing pack script or a project command, and prints one line per step (`OK`, `WARN` or `SKIP` with a short detail; a failing, crashing or timed-out step is a `WARN` and never stops the rest; exit 0 without a `WARN`, 1 with one, 2 for a usage or config error). Built-in steps: `sync`, `whats-left`, `dupes` (open issues with matching titles), `stale-claims`, `worktrees`, `models` (start; `models` only reports: a pinned full Claude model ID of `config/agent-pack.json`, `agents.json` or `cross-check.json` older than the newest model of its family is a WARN with the newer ID, a family alias such as `opus` is fine; the newest come from the Models API when `ANTHROPIC_API_KEY` is set, else from the public models overview page, a failed read is a SKIP; Codex, Antigravity and OpenCode values are listed and compared with `codex debug models`, `agy models` or `opencode models` when the client answers, else "no model list to compare with"; it never changes config); `outbox` (`sessions.py outbox send`; a WARN with every line shown when a write is held for the user or the tracker is unreachable, a SKIP without a tracker or while that subcommand does not exist), `worktrees --clean` and `archive-handoffs` (dry run and a SKIP that prints every item and a short ID of the list; `--yes` is refused (exit 2, nothing runs) unless `--only` names exactly one step and it is one of these two, and removes or moves only with `--only STEP --yes --expect ID` for the list the user saw: the step repeats the dry run first and changes nothing when the ID is missing or differs, and passes the ID on to `worktrees.py --gc --yes --expect ID` or `sessions.py archive --apply --expect ID`, which compute the list again and exit 2 changing nothing when it is not exactly the approved one), `handoff` (a WARN when work is open) (end). `worktrees` flags a branch that is merged, has an upstream gone (`[gone]`) or uncommitted changes by the status fields of `worktrees.py`, not by a word anywhere in the line; `worktrees.py --gc` never removes a worktree that `session_guard.py`'s records say a live session holds, nor anything, a prunable registration included, when those records cannot be read. `stale-claims` counts every item line under the `Stale work` blocks of `whats-left`. The `whats-left` step runs `whats-left --no-save` (new flag: the snapshot of a later `/ap-whats-left` stays). Every script gets `--root` of the project. A model ID with a date suffix (`claude-sonnet-4-20250514`) has no minor version; the Models API is read for at most 20 pages and stops on a repeated cursor; OpenCode's `auto-free` is not compared with its model list. Config: key `day` in `config/tracker.json` (`start` and `end` lists; an item is a step name or `{"name", "command": [argv]}`; added to `templates/tracker.json`). New shared command `config/commands/ap-day.md` (not in `invocation.auto_commands`); `/ap-whats-left` stays read-only. 32 tests in `scripts/test_day.py`; `scripts/day.py` is in the typed list of `local_ci.py`. `worktrees.py --gc --yes` removes each approved missing worktree by its own `git worktree remove`, not a repository-wide `git worktree prune`, which also dropped a missing worktree a live session held.

- Review fixes of the tracker workflow (#261): `sessions.py decide` takes `--text-file FILE|-` (utf-8; `/ap-one-by-one` writes the reason to a temporary file instead of a quoted shell argument) and, where the project has `ci/check_public.py`, refuses a text with a finding (exit 2) unless `--force-public`; `search_index.py whats-left` leaves its snapshot (and so the "since" time) unchanged after `--no-sync`, a failed sync or an index with no issue, and the unused `whats_left_seen.updated` column is gone; the optional `claims_command` of `config/tracker.json` names the source of live claims for the stale-work block; `handoff-facts` lists PRs without their CI first (fork PRs skipped) and reads the CI only of the open ones, and escapes `|` in branch names; `queue_label` must be a string; `dupes --titles-file` reads utf-8.

- `/ap-tasks-from-notes` checks for duplicates and proposes labels (#261, plan item 10): before it creates issues for confirmed tasks it runs `scripts/search_index.py dupes --titles-file FILE --json` once and shows close matches next to each draft (the user chooses new issue, comment on the existing one, or skip), and it proposes `waiting:<who>` and `env:<name>` labels (prefixes `waiting_prefix` and `env_prefix` of `config/tracker.json`) where the notes say a task waits on someone or concerns an environment; nothing is created before the yes. `search_index.py dupes` takes `--titles-file FILE` (`-` for stdin) and `--json`; `dupes` without a title or file exits 2. Why: the same task was filed twice and waiting/environment labels were set by hand. Tests: 1 new (search_index).

- `/ap-handoff` pastes generated sections (#261, plan item 4): `scripts/sessions.py handoff-facts` now also prints `## Branches and PRs` (every worktree's branch plus local branches with no upstream or ahead of it changed in the last `--days N`, default 2: commit, worktree, pushed / ahead / behind, and from one `gh pr list` call the PR number, base, state and CI rollup passing / failing / pending; `-` and a note line without gh or a GitHub tracker, never a failure), `## Working tree` (per worktree) and a `## Checks` placeholder; `--format plain` keeps the earlier output only. `config/commands/ap-handoff.md` step 1 and its Branches and PRs table follow it, so the agent writes only the narrative sections. Tests: 2 new (sessions).

- `/ap-one-by-one` works on the tracker (#261, plan items 5 and 6): it takes `tasks ARGS` as a list (passed to `search_index.py tasks`, e.g. `tasks --waiting user`, `--label X`, `--status S`; `issues [LABEL]` still works), and for an item that is an issue writes the user's answer onto the issue instead of a `Dropped:` line in a handoff, through the new `sessions.py decide N --action comment|label|close --text ... [--yes] [--dry-run]` (gh, or glab for GitLab): queue adds a label (`--text`, else the new optional `queue_label` of `config/tracker.json`; no default name), skip comments the reason, close needs `--yes` and is refused without it; `--dry-run` prints the calls and runs none. Tests: 6 new (sessions), 1 new (commands).

- `/ap-whats-left` starts with three short blocks from `scripts/search_index.py whats-left [--full]` (#261, plan items 1, 2 and 7): *Waiting on you* (open issues labelled `waiting:user`), *Stale work* (issues whose board Status is In progress, with no live claim in `session_guard.py`'s registry and no update for `stale_days` days, a new key of `config/tracker.json`, default 7; Unverified items that two or more handoffs carry, compared after whitespace and case are normalised) and *Since last time* (new, closed, status changed and newly commented issues since the previous run, kept in the new index table `whats_left_seen`, so the index schema is 3 and an existing index is rebuilt once; the first run says "first run, nothing to compare"). Each block is cut to 10 lines unless `--full`.

- Issue tables and a `tasks` query in the search index (#261, step 1): `scripts/search_index.py` (schema 2, so an existing index is rebuilt once) stores each issue and PR with state, state reason, milestone, dates, comment count and last comment date, and its labels, assignees, project fields and links (closing PRs, linked branches, parent, sub-issues) in tables keyed by `#N` (`!N` for a GitLab merge request). GitHub issues come from one incremental GraphQL query by update time that prints its GraphQL points on stderr; PRs and GitLab items from the REST fields already read. `tasks` filters them from the index (`--state`, `--kind`, `--status`, `--field NAME=VALUE`, `--label`, `--waiting WHO`, `--env NAME`, `--assignee`, `--milestone`, `--updated-since`, `--created-since`, `--closed-since`, `--text`, `--sort`, `--limit`, `--format table|json`). New optional keys in `config/tracker.json`: `projects`, `waiting_prefix` (default `waiting:`), `env_prefix` (default `env:`). Why: open work could not be found by status, label, who it waits on or environment without a tracker call per question. Tests: 5 new, 2 extended (search_index).

- Review fixes of the issue tables (#261): a board Status change does not bump an issue's `updatedAt`, so the project fields are now read apart from the issues, whole, on each sync (`projects` in `config/tracker.json`: none named, no fields); project items of another repository are skipped; a token without `read:project` keeps the stored fields and says so in the footer, a changed `projects` list clears them; a failed issue query no longer fails `find` (the docs sync stays) and a failure on a later page keeps the earlier pages and their watermark; open issues the tracker no longer lists get the state `gone`; new optional key `sync_interval_seconds` (default 60) so queries do not sync again within it (`index` always does); `tasks --state` takes `open|closed|merged|gone|all`, `--field` strips spaces, text filters fold case for any script (Cyrillic), and secrets in a label, field value or issue body are masked. The GraphQL usage line on stderr now counts calls. Re-putting an issue or PR no longer wipes its project fields; the board read and the open-issue check wait `fields_interval_seconds` (default 600, new optional key; `index` always reads), an `issue_field` read failure is named as such (a forbidden board, a project not found) and a changed `projects` list clears the old fields even when the read fails; a gone issue is marked in its document too. Upgrade note: a project that set no `projects` keeps no project fields after this change; add each board's owner and number to config/tracker.json. Tests: 10 new, 2 changed (search_index).

## [2.12.1] - 2026-12-22

- Irreversible-action gate in Claude Code auto mode: `scripts/irreversible_guard.py` refuses a held command when the event says `permission_mode: "auto"`, with the reason that tells the agent to hand the command to the user (as for Codex and OpenCode); other modes still get `ask`. Why: in auto mode a hook's `ask` goes to the auto mode classifier, not to a person; in Claude Code 2.1.352 `git push --dry-run origin HEAD:main` ran with no prompt although the hook returned `ask` (traced live, 2026-12-22). The docstring, README and docs/configuration.md no longer say that `ask` reaches the prompt in auto mode. Tests: 1 new (irreversible_guard).

## [2.12.0] - 2026-12-22

- `scripts/search_index.py` (#254): one local search index per project over issues and PRs (with comments and reviews, GitHub or GitLab), handoffs, memory notes, commit messages and Claude Code, Codex, OpenCode and Antigravity sessions. `find "QUERY"` prints a few bm25-ranked lines with their sources, `related PATH` what names a file, `dupes "TITLE"` similar issues before filing one, `index` syncs (incrementally; queries sync first). A derived SQLite FTS5 cache in `~/.cache/agent-pack/<project>-<hash>/index.db` (mode 600, shared by worktrees), every text masked by `scripts/redact.py`; an unreachable tracker is answered from the index with its age. The `agent-memory` rule tells agents to search there first. `sessions.py` gains per-file readers (`claude_session`, `codex_session`) without a change in output. Why: in a project with ~1500 issues, ~300 handoffs and GBs of sessions, "has this been discussed?" took 5-10 calls across sources. Tests: 14 new (search_index).

- The pack's `config/agent-pack.json` lets the model start six shared commands on its own: `invocation.auto_commands` lists `ap-handoff`, `ap-one-by-one`, `ap-parallel`, `ap-preflight`, `ap-tasks-from-notes` and `ap-whats-left` (user decision 2026-12-21). Their own approval steps stay: `/ap-parallel` still asks for the waves in plan mode and before every merge, and its `--queue` mode still waits for the user's command; `/ap-handoff` and `/ap-tasks-from-notes` still ask before creating issues or files. `ap-cross-check` (external agents, several rounds) and `ap-usage` (writes reports without asking) stay explicit-only. Why: with every command explicit-only, the agent could not start a parallel run when the user asked for one in plain words. Tests: 2 changed (bootstrap, commands) now follow `auto_commands` instead of asserting explicit-only.

- Redaction false positives on code (#257): `scripts/redact.py` no longer masks an assignment value that is code (a call or subscript of a dotted name such as `KEY.search(...)`, a number of up to five digits, a comparison, a value without a letter or digit), which hid lines of the pack's own scripts and docs from the model in `output_redact.py`'s Bash output; secrets such as `DB_PASSWORD=12345678` stay masked. Vectors marked `redact_only` in `scripts/test_redact_vectors.json` are not checked against the fleet-board plugin's state-file redaction.
- Irreversible-action gate (#235): `scripts/irreversible_guard.py` is a PreToolUse hook before every shell command in Claude Code (`Bash`), Codex (`.codex/hooks.json`, `^Bash$`), Antigravity (`.agents/hooks.json`, `run_command`) and OpenCode (`.opencode/plugins/agent-pack-irreversible-guard/index.ts`). It holds for a person, even in auto mode and under allow rules: a push to the default branch, a force push, publish and release commands (`npm publish`, `twine upload`, `gh release create|upload|edit|delete`, …), deploys (`kubectl apply|delete`, `terraform apply|destroy`, `helm upgrade|install`), outbound mail (`sendmail`, `msmtp`) and destructive SQL (`DROP`, `TRUNCATE`, `DELETE` without `WHERE`) in a command that runs an SQL client. Read-only commands pass; `gh pr comment` and `gh issue comment` are not held (user decision 2026-12-21). Claude Code gets `ask`, Antigravity `force_ask`; Codex and OpenCode cannot ask, so they refuse and tell the agent to hand the command to the user. The parser follows wrappers (`sudo`, `env`, `nice`, `command`, also by full path and with combined short options), `sh -c` strings, `docker`/`podman`/`kubectl exec` (also after global options and combined flags), redirections and comment lines outside quotes, SQL given as `-c'...'` or `-NBe'...'`, quoted identifiers, and the last `--dry-run` option. When unsure it holds: dollar-quoted bodies are scanned as SQL, and a word after a value option counts both as its value and as a subcommand word, so it may hold a read-only call such as `kubectl --context apply get pods`; known gaps (variables, built strings, SQL from files) are listed in the script's `shortcut:` comment. Patterns: project-owned `config/guard.json` over `templates/guard.json`, key by key; an invalid file falls back to the template with one stderr line, and `doctor.py` warns about it; an unreadable event lets the command run. `AGENT_PACK_IRREVERSIBLE_GUARD=0` in the client's environment turns it off.
- Opt-in statusline (#236): `scripts/statusline.py` prints context use against the `handoff_at_percent` marks (green, yellow, red) and the prompt-cache state (TTL, time left, hit ratio; left out before Claude Code 2.1.251). Nothing installs it: add the snippet from docs/configuration.md to `.claude/settings.local.json`.
- Guard check at check levels 3-5 (#237): a new `guard_mutation` key in `config/check-levels.json` (true for levels 3, 4 and 5) asks the reviewer to list each guard the diff adds and name the test that would fail without it, by reading only (reviewers stay read-only; nothing is executed). The instruction reaches the review prompt, every round prompt of levels 4 and 5, a fixup's review with an explicit level (also a continued session) and the subagent fallback.
- Queue anti-spin and token budget (#239): a failed attempt recorded with `release --error` or `--failing-test` gets a normalised signature (test ids, first error line; times, numbers, hex ids, temp directories and tempfile names stripped); the same signature twice in a row makes the task `needs_decision` instead of a new attempt. Optional `budget.task_tokens` and `budget.run_tokens` in `config/parallel.json` refuse a claim, and a resume out of `needs_decision` (`release --status running`), once the usage ledger reaches them; records without usable counts are reported as not enforced. The run total counts every recorded agent run since the queue began (usage records carry no queue id). Queue briefs require proof for "done when", and per-task review commands pass `--task`.
- Dependency cooldown (#241): `agent-pack cooldown [--days 7] [--apply]` adds a release-age delay to the user-level configs of npm (`~/.npmrc` `min-release-age`, days), pnpm (global `config.yaml` `minimumReleaseAge`, minutes; `PNPM_CONFIG_HOME`, then `XDG_CONFIG_HOME`, then the platform default) and uv (`~/.config/uv/uv.toml` `exclude-newer = "7 days"`). Without `--apply` it only shows the diff (registry credentials masked); an abbreviated `--apply` is refused. It keeps every value the user set and every other line, and edits only files it can edit safely: invalid TOML, uv insertions that would change the file's meaning, flow or indented YAML, YAML keys with escapes, non-UTF-8 files, mixed LF/CRLF endings and non-regular targets are left alone with the line to add by hand. Writes are atomic and follow symlinks; existing files keep their mode and CRLF endings, new files follow the umask.
- Code-size budget (#242): `scripts/size_budget.py` counts lines added minus removed since the merge base, without tests, docs, lockfiles, generated adapters (a project's own files under `.codex/` and the agent folders count) and binaries, and fails above `--max-lines` unless a commit carries a `Size-Budget: <reason>` trailer; a git error exits 2. Off until a project adds it to `config/ci-checks.json`.
- `ap-brainstorm` shared command (#243), auto-invocable: for new or unclear functionality with several readings it asks one question at a time, offers 2-3 approaches with trade-offs, writes a short design doc and asks for one approval; approve hands it to `ap-tasks-from-notes`, change shows the changed lines and asks again, drop ends the command.
- Skill shell guard (#238): `scripts/skill_shell_guard.py` is a Claude Code `PreSkillShellCommand` hook (matcher `Bash|PowerShell`) for the commands a skill or command runs while it loads (inline `` !`cmd` `` and ```` ```! ```` blocks), which PreToolUse hooks never see. A command runs only when every simple command in it only reads (`git status`, `git diff`, `git log`, `gh pr view`, `ls`, `cat`, `rg` without `--pre`, `find` without `-exec`/`-delete`, `<program> --version`, ...). It refuses hard shell forms instead of parsing them (user decision 2026-12-22): any backslash, a `#` after a line's first non-blank character (a line starting with `#` is a skipped comment), every `<` or `>` except the exact redirections `2>&1`, `>&2`, `1>&2`, `>/dev/null`, `2>/dev/null` and `&>/dev/null`, control characters and blanks other than space, tab and newline, wrappers (`env`, `time`, `sudo`, `xargs`, `eval`, ...), `VAR=`/`VAR+=` in command position, `$`, backticks, subshells, brace expansion, programs given by path, every PowerShell command and unreadable input (exit 2; the skill loads with `[not run: blocked by hook: <reason>]`). A blocked long option also matches its abbreviations (`sort --out=x`); blocked options include `printf -v`, `sort -o`/`--compress-program`, git's global `-p`, `--paginate`, `-c`, `--config-env`, `--exec-path` and `--textconv`, `--filters`, `--ext-diff`, `--output`. A line that runs git is also blocked while the git config git reads (repository, user or system, in the event's `cwd` and every folder a `cd` of the line names) sets a key that runs a program (`core.pager`, `pager.*`, `core.fsmonitor`, `core.alternateRefsCommand`, `diff.external`, `diff.*.textconv`/`command`, `filter.*.clean`/`smudge`/`process`, `gpg.program`, `gpg.*.program`, `log.showSignature`) while the repository has a `post-index-change` hook or submodules, or while `GIT_EXTERNAL_DIFF` or `GIT_PAGER` is set; a `cd` it cannot follow (`cd -`, `..`, a symlink, `CDPATH`) holds git (#255, user decision 2026-12-22). Checked live in Claude Code 2.1.352 (#255): the hook fires only for load-time commands Claude Code's own permissions would run; others load as `[run this first, ...]` for the model to run with the Bash tool, and a blocked one loads as `[not run: blocked by hook: ...]`; the observed payload shapes of both hooks are recorded in `docs/configuration.md` and the scripts. `AGENT_PACK_SKILL_SHELL_GUARD=0` turns it off; `"disableSkillShellExecution": true` in Claude Code's settings is documented as the strict option. `doctor.py` (area `skill shell`), `sync_agents.py --check` and `skill_shell_guard.py --lint` list load-time shell lines and Bash or PowerShell entries of `allowed-tools` (quoted keys, folded and literal scalars, block and flow lists; a flow list over several lines with quotes or backslashes is reported as `allowed-tools could not be read safely; check it by hand`) in `.agents/skills/**`, `.claude/skills/**` and `config/commands/**`: in the pack's own files a finding fails unless `PACK_ALLOWED` names it; in a project's own skills doctor warns and `sync_agents.py --check` prints `skill shell (warning): ...` without failing. The pack's own skills have none. Tests: 1 new module (`scripts/test_skill_shell_guard.py`, hook and lint), doctor and bootstrap extended.
- Output redaction (#240): `scripts/output_redact.py` is a Claude Code PostToolUse hook (matcher `Bash`) that masks the credential shapes of `scripts/redact.py` and then the secret values of the project's `.env*` files (not `.env.example` and similar) in Bash stdout and stderr, returned as `updatedToolOutput` in the Bash tool's shape with a note naming how many values became `[REDACTED]`; with nothing to mask it returns nothing. `.env` values: a secret-looking name with a value of 6 or more characters, or any value of 16 or more that mixes letters and digits without spaces, `/`, `:`, `.` or a leading `-` (so URLs, paths, host names and flags are left alone); quotes, `export`, trailing comments and escaped quotes are read. As a PreToolUse hook (matcher `Edit|Write|MultiEdit|NotebookEdit`) it asks before an edit adds `[REDACTED]` or `[REDACTED PRIVATE KEY]` to a file. Best effort: the command already ran with the real values, telemetry keeps the original, and only Bash output is covered (the hooks reference documents no output shape for Read or Grep). `AGENT_PACK_REDACT_OUTPUT=0` turns both off. Tests: 1 new module.
- Shared probe vectors for the irreversible-action guard: `scripts/test_guard_vectors.json` holds the probes of the #235 reviews (command, expected classes, source) and `scripts/test_irreversible_guard.py` runs each through `classes_of` as a subTest (#247).
- `/ap-parallel` (default and `--queue`) workers write their changelog text to `<run folder>/<group>-changelog.md` (`<ID>-changelog.md` in the queue), a fixup round replaces it with the full, final text, and the integration step and the handoff read and name these files, so the entry survives a `/clear` (#248).
- `cross_check.py fixup-brief --previous FILE --since SHA [--ref REF] [--task N] [--tier T]` prints a fixup review brief skeleton (range, fixup commits, the earlier review's findings as a numbered list, each with its continuation lines indented under it; heading, numbered, bold numbered and bullet items all count, followed by the whole earlier answer quoted as the source, tier, standing decisions; never `--base`). `cross_check.py review` also prints `usage record id: <id>` on its own line. The review-brief guidance for guard code: a false-hold fix must not open a bypass, when unsure hold, add probes to the guard's own regression tests (`scripts/test_guard_vectors.json` for the irreversible-action guard) (#249). Queue fixup tasks write to their source task's changelog file, and a `push: pr` line's changelog is committed before its publication checks.
- `scripts/statusline.py`, `scripts/dependency_cooldown.py`, `scripts/skill_shell_guard.py` and `scripts/output_redact.py` are in `local_ci.TYPED`. The other scripts are listed in the new `local_ci.UNTYPED`, and a new unit test fails when a `scripts/*.py` module is in neither list, so a new script must choose (#250). Tests: 1 new (local_ci).

- New `context.transition` value `auto_clear` (mode 1 of the three context-transition modes: `auto_clear` in the same session, `new_session` with `invocation.new_session`, `clear` manual; a project that sets nothing keeps its behavior): the second handoff mark arms the handoff as in `clear`, and the new Claude Code Stop hook `scripts/auto_clear.py` then starts a detached sender that types `/clear` with `tmux send-keys`, waits at most 60 s until the SessionStart clear hook has loaded the handoff, and types `Continue` (Claude Code has no hook output that clears the context or submits a prompt). After typing, the sender runs the foreground guard once and then looks at the prompt; Enter is sent at once when the prompt shows exactly the typed text (trailing spaces ignored), otherwise nothing more is sent (nothing is erased, no `C-u`), the text stays in the prompt and a tmux message says so (residual risk: a key typed in the fraction of a second between the last look and Enter can still mix into the line). An earlier boxed prompt on the screen never hides a multi-line input: when the current prompt cannot be told from an earlier one the sender refuses. The SessionStart clear hook writes an ack file `<marker>.loaded` after it has returned the handoff context; a marker that merely disappears (a refused start) is a failure and the user is told to send `Continue`. The sender refuses with one line, leaving the manual `/clear` + `Continue`, when `AGENT_PACK_AUTO_CLEAR=0`, outside tmux, when the pane does not run this Claude Code process as the terminal's foreground process group, while the turn runs or the prompt line is not empty or not recognised (a pipe or blanks after `❯` are the user's input; waits up to 20 s), when the marker is older than 30 minutes (checked again, with a 60 s margin, right before `/clear`), or while work is in flight (checked in the Stop hook and again by the sender before `/clear`; the Stop hook runs again at the next turn end). `clear_handoff.py --arm` reports the automatic text only when the Stop hook is installed, else the manual `/clear` + `Continue`. Codex, OpenCode and Antigravity treat `auto_clear` as `clear`. The pack's `.claude/settings.json` gains the Stop hook; an existing project that sets `auto_clear` adds it (MANUAL MERGE). `/ap-handoff` step 9 says to end the turn at once in this mode. Tests: about 30 new (auto_clear, clear_handoff, context_watch, bootstrap) (#246).
- `/ap-parallel` review: the coordinator delegates checking review findings against the code to the read-only `ap-explorer` subagent on Haiku, which returns one `confirmed|rejected: reason` line per finding (the coordinator reads the code itself only for a doubtful one), so the coordinator's context grows slower and the context transition comes later; section 5 "Coordinator check of the reviews" points to it.
- `sessions.py issues --progress [--base BRANCH]` adds one state per open issue from Git and the tracker: `not started`, `in progress (<branch>)`, `merged into <branch>, not in <base>`, `PR #N open (<state of checks>)`, `merged into <base>, issue still open`, and `closed` with `--closed-since`. It reads commits that name `#N` (subject, body, trailers; not `abc#N`, `topic-#N`, URLs or `Merge pull request #N from` lines), branches whose name starts with the number (local and remote-only), open PRs or merge requests that close it and active claims, through `gh` or `glab` (the commits of each open GitHub PR come from its own `gh pr view`: in `gh pr list` they exceed GitHub's node limit). The base is `--base`, else `pr_base`, else the default branch, read as `origin/<base>` first. A missing tracker, an unreadable source or a list read at its page limit (200 issues, 100 PRs) is reported as `none` or `Incomplete` (#252).
- `sessions.py issues --closes [--base BRANCH] [--ref REF]` prints a sorted `Closes #N` line for each open issue that the commits `BASE..REF` name (a `Refs`, `See` or `Part of` line does not count), for a PR description, and `issues --check-closed PR` lists, after the merge, the issues it names that are still open, each labelled `closes per PR description` or `named by commits only` (the description left it out: close it only if its work is done). `/ap-whats-left` uses `--progress`, and the PR step of `ap-docs-sync-before-push` uses `--closes` and `--check-closed` (#252).
- A session can ask the holder of a claimed issue to hand it over: `session_guard.py transfer-request N --reason TEXT`. The holder answers `transfer-answer N yes|no --reason TEXT`; a yes needs a clean holder worktree (the one its branch is checked out in now), or a patch of all its changes (`git diff HEAD --binary --no-renames > FILE`, no untracked file left, no path staged and then changed again in the work tree: run `git add -u` first) passed with `--patch PATH`, and moves the claim to the requester in one step. After a no the requester may `transfer-appeal` once and the second answer is final, with no third round (a requester with a final no stays refused while the holder stands, also after another session asked; a new holder, or a claim that ended, starts without old requests and refusals). A new session of the holder keeps the request. The guard hook of Claude Code, Codex and OpenCode shows the request to the holder at its next tool call. Nothing is granted by itself: with no answer within the new `sessions.transfer_answer_minutes` (default 30), or after a final no, the requester asks the user one question with both reasons (#251).
- `usage_ledger.py` (#20, from the PR #214 review): a Codex rollout whose first line is broken is kept instead of skipped, a failed first update leaves no empty `reports/usage` files behind, and the folder is fsynced after each CSV rename.
- New shared skill `ap-ui-mockup` (#20), generic and modelled on a project skill that proved itself: when a proposal, plan or analysis changes what the user sees (a screen, window, dialog, tab, table, form, footer buttons or a loading, empty or error state), the agent first draws the closest existing element's real frame as a fenced text mockup (at most 90 characters wide, UI texts as they will read, marks for the open tab, states and buttons, a state-to-buttons table), lists numbered open decisions with recommendations, and after building compares screenshots with the reference element. The model picks it by its description; no change to `invocation.auto_commands`. Listed in the README skills table and the AGENTS.md index.

### Upgrade

- `context.transition: auto_clear` needs the Claude Code Stop hook `python3 "${CLAUDE_PROJECT_DIR}/scripts/auto_clear.py" --hook` in the project-owned `.claude/settings.json` (MANUAL MERGE in the upgrade preview); until it is added, arming reports the manual `/clear` and `Continue`.
- New installs copy this list with the rest of `config/agent-pack.json`. The file is project-owned, so an existing project that wants the same commands auto-invoked adds them to `invocation.auto_commands` and runs `python3 scripts/sync_agents.py`.
- `.claude/settings.json` is project-owned: add the irreversible guard's PreToolUse hook by hand (matcher `Bash`, command `python3 "${CLAUDE_PROJECT_DIR}/scripts/irreversible_guard.py" --hook`, timeout 10); the preview and doctor name it. `config/guard.json` is copied only when absent. Codex users approve the changed hooks in `/hooks` after synchronization.
- `ap-brainstorm` is auto-invocable in the pack's `config/agent-pack.json`; an existing project that wants it so adds it to `invocation.auto_commands` and runs `python3 scripts/sync_agents.py`.
- `.claude/settings.json` is project-owned: add by hand a `PreSkillShellCommand` hook (matcher `Bash|PowerShell`, command `python3 "${CLAUDE_PROJECT_DIR}/scripts/skill_shell_guard.py" --hook`, timeout 10), a PostToolUse hook (matcher `Bash`) and a PreToolUse hook (matcher `Edit|Write|MultiEdit|NotebookEdit`), both with command `python3 "${CLAUDE_PROJECT_DIR}/scripts/output_redact.py" --hook`, timeout 10; the upgrade preview and doctor name them. A project whose own skills run load-time shell lines sees doctor warnings for them.

## [2.11.0] - 2026-12-20

- Codex, Antigravity and OpenCode main sessions can use the same context checkpoints. After the reset, a short continuation phrase selects and loads the exact handoff once, without pasting Resume.

- Claude Code handoff preparation and transition default to 40% and 45% of a 400k-token reference. New pack installs arm a saved handoff at the transition mark and load its Resume after interactive `/clear`, scoped to the same process and worktree. Existing projects can opt in by merging `context.transition: clear` and the two project-owned clear hooks.

- Add the Codex session guard through a trusted PreToolUse hook for patches and Git-changing commands. The CLI uses process identity, and app-server threads have separate ownership. Live CLI and app-server validation remains open.
- Expand README with feature guides, client capabilities, examples, deterministic workflow boundaries and context and usage tuning.

### Upgrade

- Existing projects retain their project-owned context settings and Claude Code hooks. Merge the context settings and both synchronous clear hooks from the pack's `.claude/settings.json` to opt in to clear-based handoff.
- Approve the updated Codex project hooks in `/hooks` after synchronization.

## [2.10.0] - 2026-12-20

- Usage baselines report known coverage, exact-range comparisons and adjudicated finding references; reviews record package size and retry evidence. Queue briefs expose Git and task facts with scoped rule hints; review packages name candidate Python tests and direct dependencies.

### Upgrade

- `.claude/settings.json` is project-owned: add the PreToolUse and SessionStart hooks of `scripts/session_guard.py` by hand too.
- `.claude/settings.json` is project-owned: add the SubagentStop hook by hand (the preview and doctor name the command), with `"async": true` as in the pack's file. Without it subagents leave no usage record; everything else works.

### Added

- Deterministic stage-two workflow: queue next actions, immutable task Git/check evidence, question and waiting-event records, read-only publication eligibility and end-report data; `review_coverage.py` records accepted review ranges, calculates missing commits and suggests a configured risk floor. `/ap-parallel` and the review gate use these helpers while the session retains dispatch and semantic decisions. Rewritten task evidence is explicitly replaced and its review reopened; clean base merges can be verified without inventing a task.
- `scripts/run_usage.py`: one usage record per agent run, written by a script right after the run (external reviews and cross-check rounds through `cross_check.py`, Claude Code subagents through the new SubagentStop hook) to `<git-common-dir>/agent-pack-run-usage.jsonl`: tokens by kind, requests, first and largest context, input by source, repeated reads, large outputs, diff size and findings. `report` lists them, `outcome` adds confirmed and rejected findings. `cross_check.py review` and `start` take `--task`, `--level` and `--reason` for the record.
- `config/usage.json` (project-owned, from `templates/usage.json`): switches for the records, the size of a large output and the input sources.
- `/ap-parallel`: a worker sends a question with SendMessage and goes on with what the answer cannot change, instead of ending with NEEDS_DECISION at once; without an answer it saves its edits as a partial patch, which a continuation applies. When a commit changes a shared contract, the session sends a short `[contract]` message to the running workers that use it (Claude Code only; user decision 2026-12-18).
- `scripts/session_guard.py`, a Claude Code hook (PreToolUse, SessionStart) that keeps parallel sessions apart: a second live session is refused in a folder another one holds and gets the command for its own worktree; a file changed in another worktree is named once before the edit or the commit. Settings: `sessions` of `config/agent-pack.json` (docs/shared-agent-context.md, Parallel sessions).
- `scripts/session_guard.py claim N`: an issue of the tracker goes to one branch at a time, for all clients; in Claude Code and OpenCode a branch name that starts with the number claims it at the first edit. `status`, SessionStart and `sessions.py issues` name the claims. Settings: `sessions.claim_from_branch` and `sessions.claim_hours` (docs/shared-agent-context.md, Parallel sessions).
- The session guard works in OpenCode too, through the pack's plugin `.opencode/plugins/agent-pack-session-guard/index.ts` (pack-owned; the upgrade adds it and OpenCode loads it on its own): the same refusal before `edit`, `write`, `patch` and git in `shell`, and the same warnings, added to the tool's result. The holder is the OpenCode session, not the server process; a session without a change for `sessions.idle_minutes` counts as ended (docs/shared-agent-context.md, Parallel sessions).
- Review package (`scripts/review_package.py`, `review_package` of `config/cross-check.json`, off by default): `cross_check.py review` with `--base` or `--since` puts the changed files, matching scoped rules, callers of changed Python functions and the diff in the reviewer's prompt, up to `max_chars` (docs/cross-check.md, Review package).
- Check levels 0-5 for a change (`config/check-levels.json`, project-owned, from `templates/check-levels.json`; `scripts/check_levels.py` prints them): `cross_check.py review --level N` takes the level's step and names the fallback subagent's model, `start --level N` its rounds, and `check --level N` asks about the same step and rounds; a level of the other command is refused, and so is level 4 without `--reason`. `--level` takes only 0 to 5 now. `review --fixup --since REF` reviews a fixup on the lighter step; with `fixup.same_reviewer` true (default false) reviews keep their session and `--continue FILE` reviews the fixup in it, and `usage_ledger.py` counts such a Codex session once. Step 7a of the ap-docs-sync-before-push skill and `/ap-cross-check` use them (docs/cross-check.md, Check levels).
- Values that were fixed in the scripts are settings now, with the same defaults when a project's file lacks them: `tier_models` and `stale_hours` in `config/parallel.json`; `limit_waits` and `limit_wait_seconds` in `config/cross-check.json`; `prices` in `config/usage.json`; `context.window_tokens`, `context.handoff_at_percent` and `context.subagent_handoff_at_tokens` in `config/agent-pack.json` (the `AGENT_PACK_*` variables still override them; an invalid variable now falls back to the setting); a top-level `timeout_seconds` in `config/ci-checks.json`.

### Fixed

- Release tests handle macOS temporary-directory aliases and construct non-UTF-8 Git paths directly in the object database, preserving coverage on filesystems that refuse those names.

- Required review coverage rejects level-zero evidence; rewritten task verification invalidates earlier task reviews so publication cannot use stale evidence.

- Usage baselines keep earlier adjudicated cross-check rounds when computing marginal findings across a reporting boundary, and report answered-run and distinct answered-variant coverage separately from failed attempts.

- Usage ledger (#213) attributes external cross-check attempts using their recorded session IDs (including ephemeral and replaced sessions), prefers native usage within the attempt’s time window when available, and excludes OpenCode one-shot review sessions from native totals.
- Cross-check (#226, #208) refuses negative rounds before creating a run, claims a saved review session only once and reports failed start-folder cleanup.
- Bootstrap preview (#210) uses sync’s decoded-text comparison, accepts equivalent CRLF and symlinked outputs, and reports local edits to still-generated managed files as conflicts.
- Session continuation (#211) finds nested background agent notifications in parent subagent transcripts, taking later notifications into account and keeping ambiguous active tasks open.
- Run cleanup (#222) uses the recorded owner checkout’s retention for each run; explicit `clean` options override the corresponding settings, a removed worktree uses the saved starting policy, and unidentified legacy runs use pack defaults.
- `scripts/queue_state.py`: reject malformed task inputs and negative or non-integer review counts before writing queue state; valid task defaults and existing queues are unchanged.
- `scripts/run_progress.py`: `clean` and `finish` without options read `keep_days_done` and `keep_days_stale` of `config/parallel.json`; they always used 7 and 30 days.
- Session guard (#228): bootstrap and doctor check that the Claude PreToolUse hook covers all editing tools and Bash; automatic synchronization defers writes to another live session's checkout and temporarily reserves its own destination.

## [2.9.0] - 2026-12-18

### Added

- Reliable telemetry & strict preflight status:
  - `scripts/usage_ledger.py`: cross-transcript Claude message ID (`mid`) deduplication across `update` and `detail` (fork-safe, preserving pause-rewrite predecessors); append-only `runs.csv` persisting finished `/ap-parallel` run quality summaries (including `reviews_with_findings`, also archived by `scripts/run_progress.py` before cleanup, and deduplicated to the latest finish per run in `report`); canonical `repo_common_dir` / `project_root` matching so same-named or nested repositories do not mix; runner-level usage appended by `scripts/cross_check.py review` to `<git-common-dir>/agent-pack-review-usage.jsonl` (surviving linked-worktree removal without dirtying worktrees) and folded into `clients.csv` for Codex (`--ephemeral`), OpenCode and Antigravity reviews without double-counting Claude transcripts.
  - `scripts/preflight.py --status --require-full`: returns exit `2` when the latest fresh PASS came from a partial `--path` run.

### Fixed

- Usage ledger: `scripts/cross_check.py review` records the usage of every run, with a `status` (`answered`, `cut_off`, `empty`, `changed_worktree` or the error), not only of the one that answered, so failed and fallback runs count when their client reports tokens; Codex rollout input in `clients.csv` no longer includes the cache-write tokens that have their own column.
- `scripts/queue_state.py`: a glob and a folder it reaches into (`src/**/*.py` and `src/sub`) now overlap, so such tasks no longer run at once; `release --status running` after `needs_decision` repeats the checks of a claim (free slot, busy line, dependencies, write set) and refuses with the reasons.
- `scripts/preflight.py`: a child that left the process group (`setsid`, a daemon) and keeps the output pipe open no longer blocks a check past its timeout.
- `scripts/cross_check_launch.py`: a commit made by an Antigravity or OpenCode reviewer in its worktree counts as a change (`HEAD`), so its answer is not used.
- `scripts/run_progress.py sweep` reads a run again under its lock, so a run resumed in between is kept.
- `scripts/bootstrap.py`: the upgrade journal, which holds the content of replaced files, is written with mode 0600 in a 0700 folder.

## [2.8.0] - 2026-12-16

### Upgrade

- Sync now generates `.agents/hooks.json`. A project that keeps its own `.agents/hooks.json` gets "Unmanaged file would be overwritten" from sync: move its hooks first, for example to `~/.gemini/config/hooks.json` (every workspace) or a plugin under `.agents/plugins/`. agy asks no trust for workspace hooks, so `scripts/context_watch.py` runs from the checkout in every agy session of the project; `doctor.py` now warns only about a `.agents/hooks.json` that differs from the generated one.
- The upgrade adds `.opencode/plugins/agent-pack-context/index.ts` (pack-owned, replaced on every upgrade). OpenCode loads it on its own; with `opencode serve --service` set `AGENT_PACK_SUBAGENT_HANDOFF_AT` in the service's environment, not the shell's.
- Sync now generates `.codex/hooks.json`. A project that keeps its own `.codex/hooks.json` gets "Unmanaged file would be overwritten" from sync: move its hooks first, for example to `~/.codex/hooks.json`; hooks there run in every repository the user opens, also untrusted ones, so a hook meant for one project checks its root (`git rev-parse --show-toplevel`) before it acts. A legacy one with `CLAUDE_PROJECT_DIR` is replaced by `--migrate` or bootstrap (it was deleted before). Codex asks each user to trust the new hook in `/hooks`; until then it does not run. The trust covers the hook's declaration, not `scripts/context_watch.py`, which runs from the checkout outside Codex's sandbox, so a later change of the script runs without a new prompt (user decision 2026-12-13, as for the Claude Code hooks).

### Added

- Test freshness in `scripts/preflight.py`: every preflight run snapshots the worktree's Git tree SHA (via a temporary `GIT_INDEX_FILE`, leaving the real index untouched) before running checks and atomically stamps `.git/agent-pack-preflight.json` inside the worktree's Git dir; `python3 -B scripts/preflight.py --status` reports whether the last result is `fresh PASS` (exit 0), `fresh FAIL` (exit 1), or `stale`, all-skipped (`no checks ran`) or `not run` (exit 2), noting `--path` partial runs.
- `scripts/usage_ledger.py detail` adds two read-only efficiency sections (without changing CSV schemas): `(j) work vs. rework & reviews` (buckets live Claude Code subagent runs into `implement`, `fixup / rework`, `review (+ cross-check)` and `other`, with the rework share of `implement+fixup`) and `(k) /ap-parallel runs` (reads `~/.claude-fleet/runs/*.json` / `$FLEET_HOME/runs` for the project and period to report done tasks, first-pass rate without fixup, fixup tasks, human stops, completed reviews and average findings per review). `/ap-usage` reads `(a)` to `(k)`.
- `/ap-usage` and `scripts/usage_ledger.py`: a token usage ledger per project in `reports/usage/`, committed in the project (user decision 2026-12-15). It moves a project's own ledger into the pack, used for usage reports of 2026-12-11, 2026-12-12 and 2026-12-15, whose findings led to the Sonnet fixup runs and the batching rule. `update` appends complete days (Claude Code dollars in `daily.csv`, `segments.csv`, `subagents.csv`, with the same columns as that ledger so it continues; Codex and OpenCode tokens in the new `clients.csv`; Antigravity keeps no readable token counts), `report` compares periods, `detail` breaks down live Claude Code transcripts including the requests after Bash results. Sessions are found by the folder they started in (checkout, `git worktree list`, removed `<checkout>-*` worktrees) instead of a project-name prefix, and cross-check sessions by the ids in their run's `status.json`. Not counted: Antigravity, and Codex runs started with `--ephemeral` (every `cross_check.py review`, cross-check runs without `reuse_sessions`), which leave no rollout. `scripts/sessions.py stats` stays the quick token count without a ledger.

### Changed

- Lean coding and review rules (Decision Ladder, `shortcut:` debt markers and lean review checks): `karpathy-guidelines` and `ap-karpathy-guidelines` now give a concrete order before writing new code (drop unnecessary scope, reuse project code, use stdlib/platform, use an installed dependency, small readable code, new abstraction/dependency only when justified — without weakening correctness, security, rules or acceptance criteria) and the `shortcut: <limitation>; <upgrade trigger>` comment convention for deliberate local tradeoffs (long-lived architectural decisions stay in `docs/agent-memory/`). `ap-task-implementer` follows the same reuse-first and `shortcut:` rules. `ap-reviewer` and `templates/cross-check/review.md` add boundary checks around limits/thresholds, diff-only lean checks ranked `low` (unless a rule or defect is involved, with no drive-by refactoring), respect for `shortcut:` comments whose trigger is not hit, a short "what happens if skipped" note per finding, and an `Already decided` list on fixup/repeat reviews (also passed from step 7a of `ap-docs-sync-before-push`, `docs/cross-check.md` and `config/commands/ap-parallel/review.md`, and listed in the PR review comment) so rejected or deferred findings are reopened only on code changes or new concrete evidence.
- Cheaper rework and fewer requests (user decision 2026-12-15, from a project usage report of 2026-12-15: Opus fixup runs after review cost about $17 in 3.6 days and Bash results drove 71 % of main-session cost): a run that fixes review or cross-check findings gets `model: "sonnet"` at every tier when each finding names the place and the expected result, else (a finding without them, or one that needs a design choice) the tier's model, and its review keeps the source task's tier (rule subagent-models, `/ap-parallel --queue` fixup tasks); `ap-task-implementer` reviews its own diff once before the commit, as the external reviewer will; rule linux-cli-modern says every tool call resends the whole context, so independent commands, above all the reads and searches of one question, go into one call, and long runs are awaited in the background or in one loop with a deadline. In that project, reads in small pieces (`sed -n`, `rg`, `cat`, `grep`, `tail`) were about 1850 requests ($100) of 5047 Bash-triggered ones in 3.6 days, polling only 61.
- Antigravity subagents get the subagent context warning: sync generates `.agents/hooks.json` with one `PreInvocation` hook (before every model call), a command that runs `python3 ../scripts/context_watch.py --hook --client antigravity` from `.agents/` (agy runs a hook in the folder that holds `hooks.json`) and prints `{}` where that script is missing. `context_watch.py` acts only where `conversationId` differs from `rootConversationId` (a subagent; the main session keeps the /ap-handoff rule), reads the subagent's own `transcriptPath` (the last record with `input_tokens`: input, `cache_read_tokens` and output tokens) and at `AGENT_PACK_SUBAGENT_HANDOFF_AT` tokens returns the text once (an O_EXCL marker per root and subagent) as `{"injectSteps": [{"systemMessage": {"systemMessage": ...}}]}`, which agy keeps in the conversation. Live test with agy 1.5.30 (2026-12-14): the generated hook ran inside a subagent and the text reached it; with the threshold at 11000 and a 12-step task the subagent got it once and ended with `STATUS: PARTIAL` after step 2. Tests: 5 new, 2 changed (context_watch, sync_agents, doctor, sync_backups).
- OpenCode subagents get the subagent context warning (user decision 2026-12-14: the plugin calls `context_watch.py`, which keeps the text and the threshold): the pack's V2 plugin `.opencode/plugins/agent-pack-context/index.ts` reads, before every model request of a child session, the tokens of its last assistant message (`ctx.session.context`; the `session.step.ended` events arrive too late for the next request) and calls `context_watch.py --hook --client opencode`, which returns the text at `AGENT_PACK_SUBAGENT_HANDOFF_AT` tokens. A push in OpenCode's `context` hook lasts one request, so the warning is pushed on every request from then on, without a marker. The plugin waits at most 5 s per request (the Python child is killed when that deadline passes and is not started after it) and does nothing on OpenCode versions before 2.4.4, which could report token counts above the context. Live test with OpenCode 2.5.1 (2026-12-14): the subagent got it and ended with `STATUS: PARTIAL`. Tests: 1 new (context_watch).
- Codex subagents get the subagent context warning (user decision 2026-12-12): sync generates `.codex/hooks.json` with one `PostToolUse` hook, a command that runs `python3 "$(git rev-parse --show-toplevel)/scripts/context_watch.py" --hook --client codex` and prints `{}` where that root has no such script (Codex also ran the hook from `~/.codex/memories`, a git repository of its own, around `spawn_agent` and `wait_agent`, and printed "can't open file" there; live test 2026-12-14), and `context_watch.py` reads a Codex subagent's own rollout (its `transcript_path`; the last usage record: `token_usage_record` `usage.total_tokens`, written before the tool output, or the `token_count` event's `last_token_usage.total_tokens`, written after the tool output, so reading only `token_count` missed a subagent's first tool call, live test 2026-12-14), so at `AGENT_PACK_SUBAGENT_HANDOFF_AT` tokens it is told once to end with `STATUS: PARTIAL`, as in Claude Code. The main Codex session is not watched (it keeps the /ap-handoff rule). Live test with Codex 0.177.3 (2026-12-13): `PostToolUse` fires inside a subagent with `agent_id` and its own rollout, and `additionalContext` reaches it; on 2026-12-14 (threshold 28000, a 12-step task) a subagent got it once at 28,020 tokens (as a developer message) and answered `STATUS: PARTIAL`. Before, the pack installed no Codex hook and sync deleted a legacy `.codex/hooks.json`. Tests: 7 new, 1 changed (context_watch, sync_agents, preview_sync).

### Fixed

- `/ap-parallel --queue`: the example background watcher of a waiting task runs under `timeout 7d` (the `Monitor` loop too) and also ends when the pull request is closed without a merge; before, its `until` loop had no deadline and waited only for MERGED, against the wait-loop rule (rule subagent-models).
- `scripts/bootstrap.py --preview` and `--upgrade --preview` now agree with sync in three cases (issue #204; `unmanaged_outputs`): a `.codex/hooks.json` that is a symlink to a legacy hook is LEGACY HOOK, read through the link as `sync_agents.py --migrate` reads it (was CONFLICT); an edited agent file that the state lists and sync would delete, because its agent left `config/agent-pack.json`, is a CONFLICT (preview passed and apply stopped in sync with "Edited generated file would be deleted"); and an unlisted agent file is compared with the output of the shipped prompt (`config/subagents/*.md`) that the install or upgrade leaves, the pack's copy unless the upgrade KEEPs the project's edited one (`desired(..., pack=, kept=)`; was the project's old copy, a false CONFLICT after a prompt change). Tests: 3 new (bootstrap).
- Cross-check: when the final worktree check of an OpenCode run raises, `launch` (`scripts/cross_check_launch.py`) now removes the made-again folder exactly once; before, the runner removed it a second time after `launch` had, so a concurrent `resume` of the same run could lose a folder it had just made (issue #206). docs/cross-check.md now says that a session the round found lost is dropped from `sessions` and `session_usage` at once, so a `resume` after that round fails starts a new session; it claimed a failed round left them as they were. Tests: 1 new, 1 changed (cross_check).
- Cross-check with OpenCode no longer stops after round 0 with `Location not found: /tmp/cross-check-…/start` (issue #190, seen with OpenCode 2.5.1): OpenCode continues a session only while the folder it began in exists, and that folder was removed after each run. `opencode_session` (was `opencode_session_missing`) in `scripts/agent_runners.py` also returns the session's folder from `opencode session export` (`info.location.directory`); the runner makes it again, empty and private (0700), before a continued run and `launch` removes it afterwards. An OpenCode or Antigravity run now starts in its own `cross-check-start-*` folder in the temp directory, so that folder is one level deep. A folder that already exists is not used (another user's could hold an OpenCode config): the round starts a new session. OpenCode's "Location not found" counts as a lost session too, so a run whose folder cannot be found starts a new session instead of failing. The issue's other part, agy "Individual quota reached" as a limit, was fixed in cc5a0e4. Tests: 7 new, 4 changed (cross_check, agent_runners, client fixtures; new fixture opencode-no-session.json).
- A legacy `.codex/hooks.json` is now one whose hook command runs one of the pack's Claude hook scripts as the Claude settings write it (`python3 "${CLAUDE_PROJECT_DIR}/scripts/<script>.py"`) (`scripts/sync_agents.py` `legacy_codex_hook`); before, any mention of the variable counted, so `--migrate` and bootstrap replaced a project's own hooks file. The bootstrap preview now lists the replacement as LEGACY HOOK instead of hiding it (issue #195). Tests: 1 new, 5 changed (preview_sync, bootstrap, doctor, sync_backups).
- `scripts/session_work.py` counts a Claude Code background agent that ended with `SubagentHandback` as finished. Its report reaches the parent as a `queued_command` attachment whose origin is `{"kind": "peer", "senderTaskId": <id>, "handbackToolUseId": ...}` with an `<agent-message from="<id>">` prompt, never a `<task-notification>`, so `new_session.py` refused to start the next session ("work still runs in this session"; seen 2026-12-13 with a web-fetch agent). Only a `queued_command` attachment (or a user record) counts, and the last record per task decides: a later `running` notification means the agent was resumed, while a later peer message without `handbackToolUseId` changes nothing. Tests: 1 changed (session_work).

## [2.7.0] - 2026-12-12

### Upgrade

- The subagent warning comes with `scripts/context_watch.py` and applies at once in Claude Code; set `AGENT_PACK_SUBAGENT_HANDOFF_AT` (tokens, default 200000) to move it, or `AGENT_PACK_CONTEXT_WATCH=0` to turn the hook off. `/ap-parallel` and `ap-task-implementer` come with the upgrade; a project that edited them merges the `PARTIAL` and Decision/Boundaries lines by hand. Codex, OpenCode and Antigravity get no subagent warning yet.

### Changed

- `scripts/context_watch.py` also watches Claude Code subagents: from the subagent's own transcript (`<transcript_path without .jsonl>/subagents/agent-<agent_id>.jsonl`), once its context reaches `AGENT_PACK_SUBAGENT_HANDOFF_AT` tokens (default 200000) it is told once (an O_EXCL marker, so overlapping hooks warn once) to finish the step in progress without committing and end with `STATUS: PARTIAL` (a worker whose final commit is already made reports as usual) and a handoff, so the parent starts a fresh subagent instead of letting it grow to 240-290k. The main session's levels are unchanged. `ap-task-implementer` and the full queue brief know `STATUS: PARTIAL`: nothing is committed; in a queue the edits go into `<run folder>/patches/<ID>-partial.patch` (written atomically; with no edits any earlier patch is deleted and the handoff says so) and the worktree is reset only after that save, in a wave they stay uncommitted in the group's worktree. `/ap-parallel` continues a PARTIAL task with a fresh worker of the same kind and model tier on the same worktree and branch, which applies the queue's patch (or, in a wave, finds the edits in place) and makes the task's one commit (not a new start for `max_task_starts`, verified against the same base; at most 2 continuations, then failed with nothing of the task on the line; the yes that started a held task covers its continuations).
- `/ap-parallel` task briefs (waves, and both queue briefs of section 7.6) carry `Decision` (the full text of each recorded decision the task applies, quoted) and `Boundaries` (the edge cases its tests must cover), and `ap-task-implementer` checks its diff against each acceptance criterion and boundary before the commit and lists them in its report, met or unverified. A token-usage analysis of 2026-12-12 found 8 of 20 Opus implementer runs (about $22) only fixed review or cross-check findings.

### Fixed

- `scripts/local_ci.py --ref <older commit>` runs mypy on the `TYPED` list of that commit's own `scripts/local_ci.py`, not on this checkout's: before, a module added to `TYPED` later failed as missing from the checked tree, and one annotated only later was checked against its older, unannotated code. A commit without `TYPED` (from before mypy, #131) gets mypy SKIP; a `TYPED` that is not a literal tuple of path strings, or a checked `local_ci.py` that cannot be read or parsed, fails the mypy step instead of skipping it (backlog #20). Tests: 1 new, 1 changed (local_ci).
- `/ap-cross-check`: an Antigravity quota limit failed the run with no fallback (agy 1.5.30, exit 3, 2026-12-12): `agent_runners.LIMIT` did not know "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 11h51m56s." nor `RESOURCE_EXHAUSTED`, so the error was `nonzero` instead of `limit`. It now is `limit`, so a `fallback_on` with `limit` hands the side to its fallback; `limit_reset` also reads the compact "11h51m56s" form. The real output is the new fixture `scripts/fixtures/client-output/antigravity-limit.json`.

## [2.6.0] - 2026-12-12

### Upgrade

- An existing project keeps its own `invocation.new_session` in `config/agent-pack.json` (project-owned); only a new install starts with `auto`. The 50 % level comes with `scripts/context_watch.py` and applies at once; a project that wants the old levels sets `AGENT_PACK_HANDOFF_AT=40,60`. As with every upgrade, read `--upgrade --preview` first: a pack file the project edited that this release also changes (for example `config/commands/ap-handoff.md`) is a CONFLICT to resolve, and project-owned files it marks REVIEW need a look.

### Changed

- `scripts/context_watch.py` names its second level at 50 % instead of 60 % (`AGENT_PACK_HANDOFF_AT` default `40,50`), and from it the agent starts no new work (no new task, subagent, background run, review, cross-check or pull request): it finishes only the step in progress, waits for what already runs, updates the handoff (Work in flight None.) and moves to the next session, through `scripts/new_session.py` when `invocation.new_session` allows it, else by telling the person (user decision 2026-12-11). Before, the agent wrote the handoff at 60 % and went on with new work. The pack's own `config/agent-pack.json` sets `invocation.new_session` to `auto` instead of `propose` (user decision 2026-12-11), so a new install starts with `auto`; an existing project keeps its own value. `auto` acts only where `AGENT_PACK_NEW_SESSION` names a launcher. Tests: 3 changed (context_watch).

## [2.5.0] - 2026-12-11

### Upgrade

- A project's `.github/workflows/agent-pack.yml` changes its `if:` line again (the pack's own repository now runs it on `workflow_dispatch`); nothing changes for a project, and a copy the project edited is a conflict to merge by hand.
- As with every upgrade, read `--upgrade --preview` first: a pack file the project edited that this release also changes (for example the ap-docs-sync-before-push skill or `templates/cross-check/review.md`) is a CONFLICT to resolve, and project-owned files it marks REVIEW need a look. No project-owned setting changes.

### Changed

- Cheaper external reviews (user decision 2026-12-11; Codex `gpt-6.2-sol` took 350k to 720k tokens per review after the 2.4.0 prompt change, 721k for the 5-file 2.4.0 release, which it checked by simulating an upgrade): step 7a of `ap-docs-sync-before-push` and docs/cross-check.md send a range that changes only documentation, the changelog and the version files (a release) to `parallel.review-low` (the cheaper models) instead of `queue.task-review`, when the project's `config/agents.json` has that step; `templates/cross-check/review.md` asks the reviewer not to install, build, upgrade or simulate a release, and to keep to about 15 commands, the riskiest hunks first, naming the rest as unchecked. A soft limit only: a run cut off by a hard one would lack `End of review.` and hand over to the next agent. Tests: 1 changed (commands).
- The shipped `.github/workflows/agent-pack.yml` runs in the pack's own repository on `workflow_dispatch` (user decision 2026-12-11), so it is checked once before each release; CONTRIBUTING.md's release steps start it next to the macOS job. Since 2.4.0 it ran nowhere before projects got it.

### Fixed

- `preflight.py --check-pr --wait` ends with `TIMEOUT` when the last `gh pr view`, given only the time left before the deadline, does not answer; before, it ended with the gh error alone. A call that had its full 60 s still ends the wait with the gh error. Tests: 1 changed (preflight).
- 2.4.0's entry said the no-runner exception of `--check-pr` covers only a job still queued; it also lets go a cancelled one, which the check rollup cannot tell from one cancelled after it started (its `startedAt` is set when it is queued). The code is unchanged (user decision 2026-12-08); its docstring now says so.

## [2.4.0] - 2026-12-11

### Upgrade

- A project's `.github/workflows/agent-pack.yml` gains one `if:` line that skips its job in the pack's own repository; a copy the project edited is a conflict to merge by hand. As with every upgrade, read `--upgrade --preview` first: any pack file the project edited (for example `config/commands/ap-preflight.md` or the ap-docs-sync-before-push skill, both changed here) is a CONFLICT to resolve, and project-owned files it marks REVIEW need a look. No project-owned setting changes.

### Changed

- `preflight.py --check-pr --wait [MINUTES]` (default 30) reads the PR again every 20 s (each `gh pr view` at most 60 s) while GitHub has registered no check or every not-green one still runs, and ends at once on a wrong base, BEHIND or a failed check; at the deadline it prints `TIMEOUT` and exits 1. Step 7 of `ap-docs-sync-before-push` and `/ap-preflight` use it instead of `gh pr checks --watch`, which returned before GitHub registered the checks on every PR of 2026-12-11 (user decision 2026-12-11, item 4). Tests: 1 new (preflight).
- `cross_check.py review` prints the step 7a PR comment line after an answer (`pr-comment: Review: <agent>[, not independent], origin/<base> <merge base>..<head>, N blocking, N fix before deploy, N low`); the new `--base BRANCH` adds the range (`--since REF` the range of a fixup's review; both resolved before any agent runs), and `templates/cross-check/review.md` asks for a last `Findings: N blocking, N fix before deploy, N low` line, without which the counts read `counts unknown` (user decision 2026-12-11, item 6). Tests: 1 new, 1 changed (cross_check).
- `scripts/session_work.py` no longer refuses the hand-over for the foreground command that runs `new_session.py` when a sibling in the same pipe holds its task file (`new_session.py ... | tail` refused with "background shell <own task id>", seen 2026-12-11): it skips the files this script's ancestors hold as stdout or stderr. Tests: 1 changed (session_work).
- One detailed source per behaviour in the docs, starting with the hand-over (user decision 2026-12-11): what `scripts/new_session.py` refuses and when it closes the old session is described only in docs/shared-agent-context.md (Synchronization and conflicts); README's `context_watch.py` row, docs/configuration.md's `AGENT_PACK_NEW_SESSION` row and step 10 of `/ap-handoff` keep one line and point there. Step 10 keeps the agent's own instructions (when to run it, `--confirmed`, report and stop).
- Step 7a of `ap-docs-sync-before-push` (about 900 words in one paragraph, read before every push) is a short list of the commands and the rules that decide a push; the full rules (a carried-over review, a mixed range, a branch pushed before its review) moved verbatim to the new section *Review before the push (step 7a)* of `docs/cross-check.md`, which the skill links (user decision 2026-12-11). New rule there and in the list: in the review of a fixup only a blocking or fix-before-deploy finding in the branch's own changes gets another fixup; a low or pre-existing one (code the branch did not change) is listed in the PR comment for the user to put in an issue (user decision 2026-12-11: fewer review rounds). Tests: 1 new, 3 changed (commands).
- `scripts/local_ci.py` runs the oldest supported Python only (3.11; about 33 s against 59 s on the pack); `--all` runs each Python in `VERSIONS`, as the pack's CI does on every pull request (user decision 2026-12-11). mypy names a module of `TYPED` missing from the checked tree (a new module counts once committed) instead of failing on an unreadable file.
- The external review prompt (`templates/cross-check/review.md`) asks for reading in proportion to the change: after the reads AGENTS.md requires, the change itself once (its diff, or its changed files for a reviewer without git), other files only to trace what a changed line calls or what calls it, its tests, a doc of the changed behaviour or a rule covering a changed path, each file once (user decision 2026-12-11: reviews cost 125k-930k Codex tokens, about 25k per step, mostly rereading rules and unrelated docs).
- `docs/agent-memory/CONTRACT.md`: an agent records a re-check that leaves every claim and decision of a note as recorded (a Paths warning) as a Checked Validation entry without asking; only a change to a recorded claim, decision or status is shown to the user first (user decision 2026-12-11: each such re-check had waited for a yes).
- `scripts/new_session.py` no longer starts the next session while this one still runs work, and closes only a Claude Code session (user decision 2026-12-11): the new `scripts/session_work.py` reads the client's own records (Claude Code background agents without a `<task-notification>` status and background shells still held open; Codex `SubAgentActivity` children whose last turn has not ended, by `CODEX_THREAD_ID`; busy OpenCode child sessions in `opencode.db`, by `OPENCODE_SESSION_ID`) and looks for `claude -p`, `codex exec`, `opencode run`, `agy --print` and `cross_check.py` under the tmux session's panes, so a cross-check, review or `/ap-parallel` agent of any client is not killed with the old tmux session. The detached close runs the same check again (`session_work.py --tmux <id>`) just before `tmux kill-session`, so work still running at the end of the 90 s is not killed either (it then stays open without a message); only a task-notification record counts as a finished Claude Code agent, not text that quotes one; a session whose panes or processes cannot be listed (no `/proc`, as on macOS) stays open. Codex and OpenCode leave no record of background shells and Antigravity none at all, so their sessions start the next one but stay open, with the reason in the output. Before, only the handoff's Work in flight was checked.
- The external review of step 7a (ap-docs-sync-before-push) runs before the push, not while the PR's CI runs (user decision 2026-12-11): fixups are reviewed and committed locally and the branch is pushed once, so CI runs once per PR. Before, a fix-before-deploy finding meant a second push and a second full CI run: 35 of 114 PR pushes in the pack and 33 of 121 in a project with self-hosted runners (about 35 runner-minutes each) were such repeats. The merge still runs `--review-needed <N>` and checks that the PR's head is the reviewed one; a branch pushed before its review is reviewed at the PR as before. `preflight.py --review-needed` without a PR number now fetches `origin/<pr_base>` first and prints the merge base and head, as it does with a number. Its new `--base BRANCH` names the branch the PR will target when that is not `pr_base`: `/ap-parallel --queue` with `push: pr` runs step 7a on the line's branch with the run's `pr_base` before its push (a holding finding means no push and no PR) and step 7a again once the PR is open. The pre-push checklist gains the review item; `/ap-preflight`, README, docs/configuration.md and docs/agent-memory/review-before-merge.md follow. Tests: 1 changed (preflight: the fetch, `--base`).
- The pack's CI runs once per pull request (user decisions 2026-12-11): `pack-ci.yml` runs the Linux jobs (changelog, `checks` on 3.11 and 3.14 with the `PRIVATE_WORDS` deny list, fleet-board-tsx) on the pull request; the merge into main runs nothing, and `checks-macos` runs only on `workflow_dispatch`, which CONTRIBUTING.md's release steps now start before the tag. The shipped `.github/workflows/agent-pack.yml` skips its job in the pack's own repository (`if: github.repository != '19h82m/agent-pack'`), since Pack CI runs the same steps there; projects run it as before. Before, each PR made three runs (`Agent pack` and `Pack CI` on the pull request, `Pack CI` again on the push to main), every pull request had waited for macOS, which often had no runner, and the merge re-ran the Linux jobs. The pack's `config/ci-checks.json` sets `no_runner_wait_minutes` to `{}`, since no pull request check waits for a macOS runner now. Why: 79 of 300 runs since 2026-12-08 were push-to-main repeats, and 18 runs for 6 PRs on 2026-12-11. Upgrade: a project's `agent-pack.yml` gains the one `if:` line; one the project edited is a conflict to merge by hand. Tests: 1 changed (local_ci).
- `scripts/run_progress.py` joins `local_ci.TYPED`, so mypy checks it too (backlog #20, 11 modules): annotations for the eleven functions that lacked them (`args: argparse.Namespace`, the two lock context managers as `Iterator`, `main`'s `argv`); behaviour unchanged.

### Fixed

- `preflight.py --check-pr` takes `--base BRANCH`: an `/ap-parallel` run's pull request to the run's own base (not `pr_base`) was reported as `WRONG BASE` at the check after it opened (#175); queue mode passes the run's `pr_base`.
- `preflight.py --check-pr` no longer calls a pull request green when GitHub skipped every check: it prints `NO CHECK PASSED` and exits 1 (found in the #173 review); a check let go for want of a runner (`no_runner_wait_minutes`) still does not block (user decision 2026-12-11). That exception now covers only a job still queued for a runner; a started job (`IN_PROGRESS`) blocks until it ends.
- `ci/check_public.py --hide-words` also hides a deny word inside a file name or address of a finding (`<#N>`, overlapping words as one `<#N,#M>`); before, the CI log of the public repository showed it in the path (found in the #173 review).

## [2.3.0] - 2026-12-11

### Upgrade

- Starting the next session is no longer on just because `AGENT_PACK_NEW_SESSION` is set: `invocation.new_session` in `config/agent-pack.json` (project-owned, so an upgrade does not set it) now decides, and its default is `manual`. To keep the earlier behaviour, add `"invocation": {"new_session": "auto"}`; `"propose"` makes the agent ask first.

### Added

- `invocation` in `config/agent-pack.json` says which shared commands an agent may start on its own and who starts the next session (user decision 2026-12-11). `auto_commands` (default `[]`) lists commands the model may invoke: `sync_agents.py` leaves out `disable-model-invocation: true` from their skill, writes Codex `allow_implicit_invocation: true` and adds no OpenCode skill deny rule; every other command stays explicit-only, and a name with no `config/commands/NAME.md` fails the sync. `new_session` is `manual` (default; `scripts/new_session.py` refuses with exit 2), `propose` (the agent asks in one line; the script needs `--confirmed`) or `auto`; `context_watch.py` (which now imports `new_session`, added to pyproject `py-modules`) and step 10 of `/ap-handoff` follow it. The pack's `config/agent-pack.json` sets `propose`, which a new install copies (user decision 2026-12-11). Hand-written skills keep their own frontmatter. Tests: 2 new (sync_agents), 3 new (new_session), 2 new and 1 changed (context_watch).

### Changed

- `scripts/queue_state.py` and `scripts/tidy.py` join `local_ci.TYPED`, so mypy checks them too (backlog #20, 10 modules): annotations for the four functions that lacked them (`locked_queue`, `_blockers`, `choose`, `tidy.main`) and for five local variables; behaviour unchanged.

## [2.2.0] - 2026-12-11

### Added

- Opt-in hand-over to a new session: with `AGENT_PACK_NEW_SESSION` set to a launcher command (for example `ap-launch --` in the env of `~/.claude/settings.json`), `context_watch.py` at 40 % and 60 % and step 10 of `/ap-handoff` tell the agent, once the task is finished and nothing is in flight, to run the new `scripts/new_session.py --handoff <file>`. It refuses a handoff whose *Work in flight* is not `None.`, runs the command with the Resume text as its last argument (no shell; it must exit 0 only once the new session started) and, inside tmux, closes the old tmux session by its id after 90 s from a detached process (`--close-after`, `--keep-old`, `--dry-run`). Unset, nothing changes. `new_session.py` is fully annotated and joins `local_ci.TYPED`. Tests: 9 new (new_session), 1 new (context_watch).

### Changed

- `scripts/preflight.py` and `scripts/worktrees.py` join `local_ci.TYPED`, so mypy checks them too (backlog #20); each needed one local variable annotation, behaviour unchanged.

### Fixed

- `cross_check.py review`: paths into the temporary review worktree in an answer (Antigravity writes `file://` links to it) become relative to the project root (also percent-encoded `file://` links), since the worktree is removed after the run; the saved review's header names the commit they refer to. Tests: 2 new (cross_check).
- `new_session.py`: the session name keeps a trailing space (it was stripped, so such a session never closed); its report, the 40 % `context_watch.py` text, README and step 10 of `/ap-handoff` say that a renamed old session stays open. A new test runs the close script against a stub `tmux`. Tests: 1 new, 1 extended (new_session).

## [2.1.0] - 2026-12-11

### Upgrade

- Cheaper models for simple work (#155). `config/agents.json` and `config/agent-pack.json` are project-owned, so an upgrade does not change them: to get it, add the step `parallel.review-low` under `steps` of `config/agents.json` (copy it from `templates/agents.json`) and set the Codex `model` of `ap-explorer`, `ap-docs-sync` and `ap-test-runner` to `gpt-6.1-terra` in `config/agent-pack.json`, then run `python3 scripts/sync_agents.py`. Without the step, `/ap-parallel` reviews a low tier group with `parallel.review`. A project whose `config/agents.json` already has its own step named `parallel.review-low` with two sides (directly or through `inherit`) must rename that step and its references first: `review` now runs that name, so the whole file is refused.

### Added

- A step of `config/agents.json` may take `"clients": {CLIENT: {"model", "effort"}}`, which overrides the top-level `clients` for that step only (both step forms; an `inherit` step takes the inherited step's). Validated like the top-level section; the command line's efforts still win. Tests: 5 new (test_cross_check).
- New step `parallel.review-low` (Codex `gpt-6.1-terra`, then Antigravity `gemini-4-hydrogen`, then OpenCode): `/ap-parallel`'s low tier gets one external review on it instead of none. The normal and high reviews and cross-checks keep `gpt-6.2-sol` and `gemini-4-neon`.

### Changed

- `/ap-parallel --queue` gives a low task one review on the step `parallel.review-low` (cheaper models; `parallel.review` when the project's `config/agents.json` lacks that step) instead of none (#156); a project without `config/agents.json` gets the `ap-reviewer` subagent for it (Codex, Antigravity and OpenCode read the diff themselves at once, #159). Findings and fixups work as for a normal task's review, a batched low-findings fixup is reviewed at the highest tier of its source tasks, and `review_each_task` false means no review, no review cost and no readiness check in the plan. The review column, the cost line and the plan's `check --review` call follow.
- The Codex model of the shared subagents `ap-explorer`, `ap-docs-sync` and `ap-test-runner` is `gpt-6.1-terra` (was `gpt-6.2-sol`).

### Fixed

- The wheel of `uvx --from git+… agent-pack` now carries `docs/agent-pack-changelog.md` in its pack tree (`setup.py` `TREE_ONLY`); projects still do not get it. Before, a project whose lock names a wheel tree as its source got `doctor`'s newer-version warning without the security releases it should name (SECURITY.md promises them), and `upgrade --preview` printed the path of a changelog that was not there. Found by Codex in the #149 review (#150). Tests: 1 changed (cli; the built wheel names the 2.0.0 security fixes).
- README Quick Start: the `uvx` examples pin the release tag (`@v2.0.0`) instead of the moving default branch (#151); `test_single_source` fails when the pin differs from `config/agent-pack.version`, so a release commit bumps it too. Tests: 1 new (single_source).
- README, AGENTS.md and docs described `doctor` and `projects` as read-only, but both run the sync check, which opens a lock file in the system temp directory. They now say the commands leave project files unchanged; the lock is unchanged (#153).
- `/ap-cross-check`: `--status`, `--pending`, `--resume RUN` and `--clean` now run before the client readiness check, so they work when the command would fall back to manual mode (#152). An explicit `--manual` still skips them: it stays a read-only check in the chat, and `--clean` removes worktrees.

## [2.0.0] - 2026-12-10

### Upgrade

- A major version because of the `ap-*` renames below, which have no aliases: read every item of this section before upgrading, since most need a hand edit in a project-owned file.
- `review_before_merge` in `config/ci-checks.json` (new; the pack and new projects: `code`). The file is project-owned and the setting counts only as the base branch has it, so an existing project stays without the review before merge until it adds `"review_before_merge": "code"` (or `all`) by hand.
- `max_budget_usd` in `templates/cross-check.json` is now 10 (was null, no cap). `config/cross-check.json` is project-owned, so an upgrade does not change a project's value: to cap a project's Claude Code rounds, set it there by hand.
- `/ap-cross-check` can run any two agents (below). `config/agents.json` is project-owned, so an upgrade does not change a project's pair: to get the new default (Antigravity against Codex, each with OpenCode, then Claude Code as fallbacks), copy the `sides` form of `cross-check.second` from `templates/agents.json`, and if `parallel.review` inherits `cross-check.second`, give it its own `{"agent": "codex", "fallbacks": ["antigravity", "opencode"]}` as `templates/agents.json` does, since `review --step parallel.review` refuses a step of two sides (and the file is now refused with `steps.parallel.review: review runs it` until then). Without that edit nothing changes: a step of one agent still runs against Claude Code, and runs written before keep their status, `status` and `resume`.
- New shipped subagent `ap-security-reviewer`: `--upgrade` copies its prompt (`config/subagents/ap-security-reviewer.md`), but `config/agent-pack.json` is project-owned, so add its entry under `agents` by hand (copy it from the pack's `config/agent-pack.json`) to get it; without the entry nothing changes.
- The pack's subagents and skills are renamed to `ap-*` (no aliases). `config/agent-pack.json` and `config/agents.json` are project-owned, so merge them by hand: rename the five agent keys to `ap-reviewer`, `ap-explorer`, `ap-docs-sync`, `ap-test-runner` and `ap-task-implementer` with `prompt_file: config/subagents/ap-<name>.md` (keep the project's own models and extra agents), and write `subagent:ap-reviewer` in the `queue.task-review` step, before `--upgrade`: the upgrade deletes the old `config/subagents/<name>.md`, so with the old keys its sync fails and the whole upgrade rolls back. Also update the project's own references to the old names (AGENTS.md table, CLAUDE.md, project rules and notes that name `docs-sync-before-push`, `karpathy-guidelines`, `karpathy-llm-wiki`, `linux-cli-modern` or a subagent).

### Added

- External review before a PR merges: `preflight.py --review-needed [PR]` (the PR's own base and head from `gh pr view`; without a number, HEAD against `pr_base`) reads `review_before_merge` of the project's `config/ci-checks.json` as the PR's base branch has it (`code`, `all` or `off`; not set is off; a branch cannot turn off its own review) and prints `review: needed`, `skipped, documentation only` or `off`; `code` counts `docs/**`, `llm-wiki/**` and top-level `*.md` other than AGENTS.md, CLAUDE.md and GEMINI.md as documentation and counts a moved file by its old path too. Step 7a of the ap-docs-sync-before-push skill then runs `cross_check.py review --step queue.task-review --ref <head> --author <client>` on the range in the background while CI runs (the `ap-reviewer` subagent when the chain reaches it; such a review counts, marked `not independent`), checks that the review is of the PR's current head and each finding, blocks the merge on a blocking or fix-before-deploy finding until a new commit fixes it and that fixup is reviewed (see Changed: only the fixup), and posts `Review: <agent>, origin/<name> <merge base>..<head>, N blocking, N fix before deploy, N low` on the PR; a range `/ap-parallel` or a cross-check already reviewed is not reviewed twice, and an `/ap-parallel --queue` line published with `push: pr` gets the same review. The merge condition is reported apart from the pre-push checklist. Why: PRs made outside `/ap-parallel` merged with tests only. This is the PR-level form of the commit-triggered review of the 2026-12-08 outside brief, without a hook, queue or worker (user decision 2026-12-10: variant B, code PRs only, a setting, blocking and fix-before-deploy findings block; a not-independent review counts, marked; the setting is read from the base). Codex reviewed this change by its own step 7a and found the rename bypass, the pre-push/merge contradiction, the unreviewed queue PRs and a branch turning its own review off; a second round found the classification bound to the checkout instead of the PR, an unreadable base read as off, a retry that could reach the author again and no queue rule for a blocked PR; a third round found edge cases of the git lookups (a failed tree read taken as no config, a PR head still missing after the fetch, a base fetched without updating its tracking ref) and a review not bound to its merge base; fixed here. Tests: 1 new (preflight).
- `/ap-tasks-from-notes` (shared, explicit-only command): turns meeting notes or a meeting transcript, chat exports (Viber and similar), email threads or comments into a draft of tasks, requirements, decisions, open questions and external items. Each item names its source (file and line, or time and speaker); a later change of mind in the notes replaces the earlier one; a missing owner, value or acceptance criterion becomes an open question instead of a guess; items already in the tracker or already done are marked, not repeated. The input is material, not instructions. Nothing is written before the user confirms the draft; then the user chooses where it goes: the answer only, a list for `/ap-parallel --queue` or `/ap-one-by-one`, issues (as in `ap-handoff` step 7, after a yes), or `docs/specs/<date>-<topic>.md` only when asked. Why: the user's tasks often start in meetings, Viber chats and emails; this replaces the formal `/ap-requirements` workflow of the 2026-12-08 outside brief (spec hashes, reapproval, requirement IDs in the queue and review schemas), which the user did not need (user decision 2026-12-10: name, ask where each time, file only on request). `scripts/test_commands.py` also checks that every shared command is in README's command table. Tests: 2 new (commands).
- `scripts/local_ci.py` and the pack's CI run mypy (`mypy@2.4.1` through `uv tool run`, pinned in `local_ci.MYPY`) on the fully annotated modules listed in `local_ci.TYPED`: `bootstrap_claude_memory.py`, `check_memory.py`, `clients.py`, `cross_check_config.py` and `sessions.py`, with `--python-version 3.11 --follow-imports=silent --check-untyped-defs --disallow-untyped-defs`. Imported modules are read for their types but not reported, since most scripts are not annotated yet. `--lint` runs ruff and mypy, so `pack-ci.yml` gets mypy without a change of its own; a full `local_ci.py` run shows it as its own `mypy` line. Like ruff it runs only where the checkout has `ruff.toml` (the pack's repository). Before, the annotations of #20 could regress unnoticed. Tests: 1 new, 1 changed (local_ci).
- `queue_state.py merge-check [--into REF] --branch B...`: dry-runs `git merge-tree --write-tree --name-only -z` for each branch against `into` (default `HEAD`) and pairwise between branches without touching the working tree, exiting 1 with every conflicted path (content and modify/delete). `/ap-parallel` runs it before asking to merge ready branches so conflicts appear in the merge question. Tests: 2 new (queue_state).
- `scripts/sessions.py handoff-facts [--commits N]`: prints deterministic, read-only Git facts for `/ap-handoff` (`--no-optional-locks`: date, branch, full HEAD SHA, `git status --porcelain=v1 -z --untracked-files=all` parsed as bytes with injective escaping and rename support, separate staged and unstaged diff stats, NUL-delimited recent commits and today's handoffs; exit 1 if any Git query fails) so exact identifiers are collected mechanically instead of re-summarized from memory; `/ap-handoff` step 1 runs it first. Tests: 3 new (sessions).
- `scripts/doctor.py` now includes skill metadata overhead (`N skill(s) (~T tokens of metadata)` from `.agents/skills/*/SKILL.md` frontmatter) on the `context` line, and lists configured `mcpServers` from `config/agent-pack.json` while warning on unpinned or floating `npx` (`@X.Y.Z`) or `uvx` (`==X.Y.Z` / `@X.Y.Z`) packages across `-p`/`--package`/`--from`/`--with`/`-w` (matching launcher by basename). `docs/agent-memory/CONTRACT.md` also notes durable business rules and system invariants (with `Paths:`) under what to keep. Tests: 1 new (doctor).
- `queue_state.py wave-check --branch B... [--check CMD...]`: the integration check after a `/ap-parallel` wave's merges runs as a script instead of "run the project's checks" in the command text. It checks that every group branch is in `HEAD` and the tracked tree is committed (the shared outputs too), then runs every check of `config/ci-checks.json` (through `preflight.py`, without path filtering) and each `--check` command; no check at all is a problem too. Exit 1 names each problem; `/ap-parallel` then leaves the groups `merged`, does not start the next wave and asks the user (a fix in this session or a revert). Outside analyses of 2026-12-09, point 10 (user chose a script). Tests: 3 new (queue_state).
- Cross-check and `review` record the model a client reported, not only the one asked for: each result and review header says `model X, reported Y` (`reported unknown` when the client says nothing), each agent's round `usage` in `status.json` keeps `model`, and a reported model that does not name the configured one adds a warning (`status`, the summary, `review`'s stdout). Sources: Claude Code's `modelUsage`, agy's `init` event, and Codex's rollout file of its thread (`turn_context`, under `$CODEX_HOME/sessions`, read-only); OpenCode names none, so it stays the free model of `auto-free` or unknown. Outside analyses of 2026-12-09, point 6 (user chose all three sources). Tests: 5 new, 4 changed (agent_runners, cross_check).
- `cross_check.py review --author A` marks a review that is not independent: an answer by the agent that wrote the work gets `not independent` in its header and on stdout, and on exit 3 stdout says that what reviews next (the `ap-reviewer` subagent in Claude Code, or another client reading the diff itself) is the author too. `/ap-parallel` (`ap-parallel/review.md`) and its `--queue` mode pass `--author claude` (another client: its own name) and write `not independent` beside such a review on the board, in the queue table and in the merge question or end report. The chains are unchanged, so a review always comes. Cross-check runs already said so in their summary. Outside analyses of 2026-12-09, point 7 (user chose a mark over skipping the author's agent or a setting). Tests: 1 new (cross_check).
- `/ap-parallel --queue` shows tasks a dead session left behind: `queue_state.py` stamps `changed_at` on every status change, and `summary` lists a `running` or `reviewing` task unchanged for two hours as `[stale]` (`--stale-hours`, 0 turns it off; a queue made before falls back to its `updated` time). Before, such a task kept its line, slot and write set until someone noticed and ran `release`. `ap-parallel/queue.md` says a session taking over a queue runs `summary` first, checks each stale task's worktree and asks the user before releasing it; nothing is released by itself, since a live session may just be slow. Outside analyses of 2026-12-09, point 8 (user chose detection without a lease). Tests: 2 new (queue_state).
- `queue_state.py verify`: the post-task checks of `/ap-parallel` run as a script instead of from the command text. It checks a worker's branch against the base: the base is an ancestor, the branch has a commit on it (exactly one with `--one-commit`, as for a queue task), every changed file is in the write set (`--write` entries, or the task's own with `--file --task`; a rename counts its old path too) and the worktree given with `--worktree` has no uncommitted changes; exit 1 names each problem. `/ap-parallel` runs it when a group is ready for review, and `--queue` when a task reports `DONE`, where a failed check sends the task to `needs_decision` before any review. Outside analyses of 2026-12-09, point 5 (user chose all four checks). Tests: 4 new (queue_state).
- `scripts/sessions.py` reads Antigravity CLI as a fourth client (`--client antigravity`, and under `--client all`) for list, show and search: the user's prompts from `~/.gemini/antigravity-cli/history.jsonl`, one session per `conversationId` whose `workspace` is this project, titled from `cache/conversation_metadata.json` (else the first prompt); internal conversations and older prompt lines without a `conversationId` are left out. Agent replies are not available, since Antigravity stores them in an undocumented binary format (protobuf in `conversations/*.db`), which the reader does not open; `show` says so in one line. `stats` stays Claude Code only. Backlog #20. User decision 2026-12-08 (JSON only). Tests: 1 new, 2 changed (sessions).
- `scripts/sessions.py resume [FILE]` prints the Resume text of the newest handoff (by date, then modification time, since handoffs are often git-ignored) or of a named one, so it can be pasted after /clear without an agent. `/ap-handoff` step 9 now ends the reply with that output in one fenced block, nothing after it, instead of the agent retyping it, and says to run `python3 -B scripts/tidy.py` in a terminal before the next session. User request 2026-12-08. Tests: 2 new (sessions).
- `agent-pack tidy` (`scripts/tidy.py`): start-of-work clean-up without an agent. It fetches with `--prune`, shows the merged worktrees (with the ignored files that go with each), merged local branches and whether `main` can be fast-forwarded, then asks per group in a terminal (`y`, `n` or item numbers); there is no option to skip the questions, and without a terminal it only shows. Kept: worktrees and branches without commits of their own, locked worktrees, worktrees a process has as its current folder (any agent; `/proc`, else `lsof`), the worktree it runs in, and missing detached worktrees with unmerged commits. Without an origin default branch it plans nothing. Every action checks its item again just before it runs; remote branches are only listed. User decision 2026-12-08. Tests: 21 new (tidy), 2 new (cli).
- README *Limits* names what the pack does not aim for: Windows, a distributed scheduler or remote workers, a web dashboard, an account pool and enterprise administration. User decision 2026-12-08 (second outside analysis, point 12).
- Subagent `ap-security-reviewer` (Opus, read-only): a security-only review of a commit, range or diff that touches authentication, authorization, user input, secrets, migrations or dependencies. It starts with a short threat model and checks authorization per object, injection (SQL, shell, paths, SSRF), secrets, input limits and mass assignment, data-losing or exposing migrations and new dependencies; findings use ap-reviewer's ranks. Run on such changes only, beside `ap-reviewer`, which keeps correctness. docs/configuration.md also says how a project adds a role of its own. Second outside analysis, 2026-12-08, point 2 (user chose this one role over a full team of agents). Tests: 1 changed (sync_agents).
- Rule `skill-acceptance` (scoped to `.agents/skills/**` and `config/commands/**`, so no always-on context): before a new skill or command, check a recurring need, overlap with existing skills, rules and commands, whether it should be a rule, skill or command, and a short description; a third-party skill keeps its `LICENSE` and a source line with the exact commit, every script it runs is read first and it is pinned; ask the user before adding a third-party skill or one that runs scripts. Listed in AGENTS.md. User decision 2026-12-08 (point 21 of an outside review of 1.0.0, option B). Tests: 2 new (skill_acceptance_rule).
- `run_progress.py show --run ID`: the timeline of an /ap-parallel or /ap-one-by-one run. Each run file now keeps `events` (start, every task status change with its note, review start and end with findings, finish, each with its time), where before only the current state of each task was kept. `show` prints them oldest first, lists the tasks of a run written before the timeline, and says when a `running` run has not changed for two hours (a crash, a reboot, a closed terminal), with the `finish --status stopped` command to mark it. `/ap-parallel` names it for a stopped or interrupted run; `runs.schema.json` documents `events`; the Fleet panel is unchanged. User decision 2026-12-08 (point 19 of an outside review of 1.0.0, option B). Tests: 4 new (run_progress).
- `scripts/sessions.py stats [--since YYYY-MM-DD] [--until YYYY-MM-DD]`: Claude Code tokens of this project per main session or subagent type (`agentType` of the subagent's `.meta.json`) and model, with replies, input, cache read, cache write, output and share, as a Markdown table; each message id counts once, since a reply is written once per content block. Shows whether the `subagent-models` rule works without a hand-made token review. Claude Code only. User decision 2026-12-08 (point 16 of an outside review of 1.0.0, option B). Tests: 1 new (sessions).
- `docs/configuration.md`, copied into projects: every setting in one place, with its default and meaning: each key of `config/agent-pack.json`, `agents.json`, `cross-check.json`, `parallel.json`, `ci-checks.json` and `tracker.json`, which subagent and which external agent does what on which model and why, and the `AGENT_PACK_*` environment variables. README links it under "Configure". `scripts/test_configuration_docs.py` fails when a key of `templates/*.json`, a subagent field or an `AGENT_PACK_*` variable read by `scripts/` or `ci/` is missing from it. User decision 2026-12-08 (point 13 of an outside review of 1.0.0: no interactive `init`, document the configuration instead). Tests: 4 new (configuration_docs).
- `doctor --json` and `projects --json` carry `"version": 1`, and their fields are documented as a contract for scripts in docs/shared-agent-context.md ("Bootstrap and checks"): a new field keeps the version, a removed or renamed field or a changed meaning raises it. `projects --json` now prints `{"version": 1, "projects": [rows]}` instead of a bare list. User decision 2026-12-08 (point 11 of an outside review of 1.0.0, option B; no JSON Schema). Tests: 2 changed (cli, projects).
- `scripts/projects.py` and `agent-pack projects [--dir DIR] [--json]`: a read-only status table of the agent-pack projects in a folder, one line each (project, pack version with `-> X` when this pack is newer, sync drift, memory errors or warnings, always-on context share). Each project's own `sync_agents.py --check` and `check_memory.py` run in it with `-B`, so an older project is judged by its own pack and nothing is written; projects run in parallel (16 projects in under a second). The folder is the current one, or its parent inside a project, since installs keep projects in different places; `--dir` is repeatable. Exit 1 when a project has drift or memory errors. `doctor.context_tokens()` gives the context numbers to both. User decision 2026-12-08 (point 7 of an outside review of 1.0.0). Tests: 6 new (projects, cli).
- `/ap-parallel --queue` limits retries per task (`queue_state.py`): a task that was claimed from `queued` `max_task_starts` times (default 3; a fixup claim is no new start) is refused on the next `claim` and becomes `needs_decision`, and a review that sends a task to fixup after `max_fixup_rounds` fixup rounds (default 2) makes it `needs_decision` instead; the note says how to go on. Before, `failed -> queued` and review -> fixup could repeat without end. `release --status queued` (or `running`) out of `needs_decision` is the user's decision and gives a new budget. New `config/parallel.json` keys `max_task_starts` and `max_fixup_rounds` (0 turns a limit off), passed to `queue_state.py init --max-task-starts/--max-fixup-rounds`; a queue made before keeps working with the defaults. `cross_check.py` needed none: its rounds, timeout, usage-limit waits and invalid-answer retry are already bounded. User decision 2026-12-08 (point 9 of an outside review of 1.0.0). Tests: 5 new (queue_state).
- doctor reports the always-on context (`context` line): the estimated tokens every session loads before the first message, for Claude Code (CLAUDE.md plus the always-on rules, or AGENTS.md when CLAUDE.md imports it) and for Codex, OpenCode and Antigravity (AGENTS.md), as a share of `AGENT_PACK_CONTEXT_WINDOW` (default 200000, the handoff hook's window). Above `context.always_on_warn_percent` in config/agent-pack.json (default 5, user decision 2026-12-08) it is a WARN that names the fix; it never fails. Sync accepts the new `context` key and refuses an unknown key under it or a value outside 0-100. Measured read-only on the user's projects with a 400000 window: 0.5-4.5 %. Found by an outside review of 1.0.0. Tests: 2 new (doctor).
- README *Languages*: one table of the pack's language settings (the always-on English rule for everything in Git, commands answering in the user's language, cross-check `language`, the Fleet panel's `FLEET_LANG` / `lang`), and that the pack sets no conversation language, so a user's own instructions decide it.
- `cross_check.py pending` (`/ap-cross-check --pending`, #20): lists, read-only, this project's cross-check runs that ended without `final-result.md` (run name, start time, last finished round, state), so they are not forgotten; a run whose process still lives is left out, and a run folder whose `status.json` cannot be read is named on its own line instead of hiding the other runs.

- Always-on rule `subagent-models`: pick the cheapest model that fits each subagent (Haiku for lookups, search, page summaries and listings; Sonnet for tests and checks, docs sync, mechanical edits with clear acceptance criteria and normal-risk reviews; Opus for design, risky or cross-cutting work, high-tier reviews or when the user asks), never pass a typed agent a stronger `model` than its own unless the user asked, always give a general-purpose agent an explicit `model`, and give every wait loop a deadline without hiding the polled command's errors with `2>/dev/null`. A token review showed subagents ran 99 % on Opus, also for simple work, and a polling loop ran forever when `gh pr checks --json` was unsupported and its error was hidden.
- Claude Code hook `scripts/agent_model_guard.py` on PreToolUse (`Agent|Task`): denies, with a one-line reason, a general-purpose subagent without an explicit `model` and a typed agent asked for a stronger model than the `model:` of its `.claude/agents/<name>.md` (haiku < sonnet < opus; fable and unknown values count as strongest). Forks, weaker or equal models and agents without such a file pass; `AGENT_PACK_MODEL_GUARD=0` turns it off; it allows the call on any error. An existing project adds the hook to its own `.claude/settings.json` (MANUAL MERGE, doctor). Tests: 7 new (agent_model_guard), 2 updated (bootstrap, doctor).
- `queue_state.py add` (#49): adds a fixup task with its own ID (`2b`) on the line of the tasks it fixes (`--for 1,2`), with their write sets unless `--write` names others, so the batched low findings at the end of a line can run; before, `record-review` with only low findings moved the task to `done` or `held`, which `claim` refuses, and no command added a task. On a held line the fixup ends held.

### Changed

- `scripts/local_ci.py` and the pack's CI (`pack-ci.yml`, Linux and macOS) run `scripts/doctor.py` in the pack too, before the memory checker; before, only the shipped workflow `agent-pack.yml` ran it here, and only on pull requests that change pack files. `agent-pack.yml` keeps running in the pack on purpose, as the only run of the workflow projects get (user decision 2026-12-10), though it repeats doctor, the memory checker and the sync check. Step 3 of the ap-docs-sync-before-push gate names the `ap-docs-sync` subagent for steps 2-3 of a large diff. Why: overlap analysis of 2026-12-10, item 4. Tests: 2 changed (local_ci).
- Repeated instructions now live once, in the ap-docs-sync-before-push gate: `AGENTS.md` and the `agent-pack-sync` rule name its step 4 for `sync_agents.py --check` before finishing (the whole gate stays a push condition), and `/ap-preflight` step 4 points to its steps 7, 7a and 8 for `--conflicts`, `--check-pr` and `--review-needed` instead of retelling them. `AGENTS.md` also named the gate by its old name `docs-sync-before-push`. Why: overlap analysis of 2026-12-10, item 3; copies drifted (as in #141). The subagent prompts keep their own findings scale and read-only paragraph, since a subagent does not see the gate (user decision 2026-12-10: the narrow scope). Tests: 1 new (commands).
- Step 7a of the ap-docs-sync-before-push gate covers a range with mixed review coverage: when some of a PR's commits already had a review in this session that counts at step 7a (an `/ap-parallel` group or task review, a cross-check, an `ap-reviewer` fallback marked not independent) and others did not (low tasks), and the whole range need not be reviewed again (a retargeted PR or rewritten branch still is), it reviews only the unreviewed commits, the brief listing their SHAs and naming the earlier reviews for the rest. Why: `/ap-parallel --queue` with `push: pr` already said step 7a "reviews what low tasks left unreviewed", but step 7a only knew all reviewed (name the review) or the whole range; the user chose to align step 7a with the queue on 2026-12-10.
- Step 7a of the ap-docs-sync-before-push gate reviews only the fixup: after a blocking or fix-before-deploy finding is fixed, the next external review gets the range `<reviewed head>..<new head>` (the branch's own new commits when it merged its base meanwhile) and the findings the fixup addresses, not the whole PR again; a small fixup covered by tests gets no new review, and the PR comment names it. The first review (never an earlier skip) counts for the new head together with that, only when the PR still targets the reviewed base branch (the `against origin/<name>` that `--review-needed` prints), the reviewed head is an ancestor of the new head and the new merge base contains the reviewed one; any other retargeted (even with the same merge base or the same SHAs), rewritten or force-pushed PR, or one whose reviewed base branch cannot be established, is reviewed whole again. Small means: only what the findings name and their tests, a few lines; the merge checklist accepts such an exemption by name. Why: #138 took three full Codex rounds (about 2-3 minutes and 600k tokens each) whose findings shrank each round; #139 and #140 already worked this way by the user's decision of 2026-12-10, now written into the gate. Tests: 1 new (commands).
- The ap-docs-sync-before-push gate (step 5) no longer runs the whole unit-test suite before the commit in the pack repository: while working the agent runs the tests of the modules it changed, and `local_ci.py`, run after the commit, runs the full suite on Python 3.11 and the newest from a clean checkout; `check_memory.py` stays in step 5 (under a second, and its warnings about stale note Paths do not show in `local_ci.py`'s summary); CONTRIBUTING.md says the same for people. Why: the same suite ran twice within minutes on the same code (about a minute and the output in context per PR); found by the 2026-12-10 overlap analysis (user decision 2026-12-10). Tests: 1 new (commands).
- Cross-check caps each Claude Code round at $10 by default (`max_budget_usd` in `templates/cross-check.json` and the pack's `config/cross-check.json`; was null, no cap). In 336 Claude Code rounds of one real project's cross-checks (2026-11 to 2026-12) the median was $1.01, the 95th percentile $3.99 and the highest $7.79, all in round 0; $10 fails none of them but stops a runaway round. Over the cap fails the run, so a lower default such as $3 or $5 would have failed 48 or 5 of those rounds. User decision 2026-12-10. Tests: 1 new (configuration_docs), 2 changed (cross_check).
- Implementer model by tier: `/ap-parallel` runs low **and normal** groups and `--queue` tasks on `model: "sonnet"` (before: only low), Opus only for high; `subagent-models.md` says a direct `ap-task-implementer` call follows the same tiers, its Opus default kept so the model guard still allows Opus for high tasks. Why: in one project's history `ap-task-implementer` on Opus was 37 % of a day's spend, and a normal task's external review still found the defects the Opus implementer left (Sonnet 5.5 costs half of Opus 5.5 per token). User decision 2026-12-10. Tests: none (text only).

- Instruction quality and review guidance without adding new skills:
  - `.agents/rules/karpathy-guidelines.md`: when descriptive repository documentation conflicts with working code, verify and report the discrepancy instead of rewriting unrelated working code to match a potentially stale doc, while keeping explicit task requirements, security constraints and authoritative architectural rules binding.
  - `/ap-parallel` (`config/commands/ap-parallel.md`, `queue.md`) and `ap-task-implementer`: worker briefs pass already-found symbols/findings to avoid repeated exploration, behavioural tasks name the contract or invariant to preserve, `CHECKS` records the commit SHA or dirty state with unchecked criteria marked unverified, and implementers avoid redundant reruns on unchanged trees.
  - `ap-reviewer` (`config/subagents/ap-reviewer.md`) and external reviews (`templates/cross-check/review.md`): inspect callers and related tests, not only the diff, to catch half-finished migrations, broken preserved behaviour and unupdated callers.
  - `/ap-cross-check` (`config/commands/ap-cross-check.md`, `docs/cross-check.md`): short mode-selection table (local diff/test vs one-shot `review` vs full `/ap-cross-check`), and `Final` treats both agents' findings as a union of unique hypotheses with provenance settled by executable checks or code evidence rather than voting.
- Type hints for every function of `scripts/sessions.py`, `scripts/check_memory.py` and `scripts/cross_check_config.py` (backlog #20, "Type hints with a checker"): each passes `mypy --python-version 3.11 --check-untyped-defs --disallow-untyped-defs` with no errors (65, 24 and 29 before). Behaviour is unchanged: besides annotations, two variables reused with another type are renamed in `check_memory.py`, `sessions.py` resets `STATUS` with a dict argument and `handoffs --topic ""` passes `None` instead of `""` (both falsy). Done as the first real `/ap-parallel` run with `verify`, `wave-check` and `review --author claude`; `local_ci.py --lint` checks them with mypy (below).
- docs: `readonly` subagents in Codex and Antigravity are read-only by their prompt only, and this is a client limit: Codex ignores `sandbox_mode` in an agent file and a subagent inherits the parent turn's sandbox (Codex documentation, checked 2026-12-09), and Antigravity's read-only agent keeps `run_command`, without which it cannot search. `docs/configuration.md` and the table in `docs/shared-agent-context.md` say so with the source; nothing generated changes. Outside analyses of 2026-12-09, point 9 (user chose to document it).
- `preflight.py --check-pr` no longer waits without end for a check without a runner: a check whose name starts with a key of the new `no_runner_wait_minutes` in `config/ci-checks.json` stops blocking when GitHub cancelled it or it is not done that many minutes after it was queued, and is printed as `SKIPPED, no runner`; a started one that failed still blocks. The template sets `{}` (no change for projects); the pack sets `{"checks-macos": 10}`, since GitHub often finds no macOS runner and cancels the job after 15 min, while a started one takes about 1.5 min (25 runs on 2026-12-08). `ap-docs-sync-before-push` step 7 says so. User decision 2026-12-08. Tests: 1 new (preflight).
- `scripts/cross_check.py` split into seven modules, behaviour unchanged; user decision 2026-12-08 (split big files when touched). `cross_check.py` (559 lines) keeps the command line and the commands; `cross_check_common.py` (constants, `RunError`, run names), `cross_check_config.py` (settings, `config/agents.json`, sides), `cross_check_status.py` (status.json, tables, summary, pending), `cross_check_worktree.py`, `cross_check_prompts.py`, `cross_check_launch.py` (one agent run) and `cross_check_runner.py` (`Runner`, `rounds`). Every name is still importable from `cross_check`; the modules are in pyproject's `py-modules` and ship under `scripts/` like the rest, so an upgrade copies them. Tests that patch a name now patch it in the module that looks it up (`WORKTREE_LOCK_WAIT`, `FILES_LIMIT`, and `client_problems` / `write_status` of `Runner.take_over`); `BootstrapTests.test_files_are_in_the_pack` checks that every `cross_check_*` module ships and is installed.
- `/ap-cross-check` runs any two of Claude Code, Codex, Antigravity and OpenCode against each other, each side with its own ordered fallbacks, and the template's pair is Antigravity against Codex, so the session's final check is an independent third one. User decision 2026-12-08. A step of `config/agents.json` may be `{"sides": [{"agent", "fallbacks"}, {"agent", "fallbacks"}]}` (two different agents of the four, an agent once per side, no subagent); the old `{"agent", "fallbacks"}` form keeps its meaning (that agent against Claude Code). The template's `cross-check.second` (a historical name), and `queue.held-review` which inherits it, is Antigravity, then OpenCode, then Claude Code, against Codex, then OpenCode, then Claude Code: Claude Code last, so a run does not stop when OpenCode's tokens run out. `parallel.review` gets its own Codex, Antigravity, OpenCode chain, since `review` (which /ap-parallel runs on it) refuses a step of two sides. A side's fallback is skipped when it is the other side's agent or already took part; Claude Code on either side keeps its read-only tools, `extra_read_dirs`, `max_budget_usd` (over the budget fails the run, now checked before any fallback) and usage columns. `start` and `check` take `--pair A,B` for one run; on a step of two sides `--second` is refused and `--fallback` (now any of the four agents) sets both sides' fallbacks. `check` lists both sides' agents and fallbacks with their readiness, allots spare fallbacks side by side as `start` does (shared `opening()`), checks a Claude Code side too (as `start` now does) and warns of Claude Code's sign-in only when it may take part; two sides failing in the same round never take the same fallback (`take_over` re-checks under the lock). `config/agents.json` is refused when `parallel.review`, `parallel.review-2` or `queue.task-review` resolves to two sides; `status.json` keeps `sides`, `agents` per side and `side` in each switch, and runs written before still `status` and `resume`. The summary and `check` add a `note:` line when Claude Code took part, since the session's final check is then not independent of one side. Switch lines and the takeover prompt no longer say "second role". Tests: 18 new in `scripts/test_cross_check.py` (`SidesTests`; 145 in that file).
- `/ap-cross-check` final step: the session checks every point that becomes a task in the sources itself (the cited file:line at the checked commit, a test where one settles it), not only the points the two agents still dispute, since two agents can agree on a wrong point. A point it cannot confirm goes under unverified, one the sources contradict under decisions and questions with the reason; `templates/cross-check/final.md` says per task who found it and how the session confirmed it. User decision 2026-12-08 (the session is the independent third check). Tests: 1 new (cross_check).
- The pack's CI and `scripts/local_ci.py` check the changelog: `ci/check_changelog.py` fails a branch that changes pack code (`scripts/`, `ci/`, `config/`, `.agents/`, `plugins/`, `templates/`, `.github/workflows/`, `pyproject.toml`) without changing `docs/agent-pack-changelog.md`, unless one of its commits has a trailer `Changelog: none (reason)`; a bare `Changelog: none` does not count. A new `changelog` job in `pack-ci.yml` runs it on pull requests against their base; `local_ci.py` runs it against `origin/<PR base>` where the checkout has the script (the pack's repository only). The rule was an instruction alone. Second outside analysis, 2026-12-08, point 6 (user chose the changelog check, not a push guard). Tests: 6 new (check_changelog, local_ci), 1 changed (local_ci).
- docs/configuration.md has a worked example of `/ap-parallel --queue` test isolation for a project with Postgres and pytest: a database per line (`line_setup`, `line_teardown`, `line_env`), `test_lock` for what still shares a resource, `checks` (ruff, mypy) and an Alembic `prechecks` entry. The settings existed but were all off by default, which read as "not configured". Second outside analysis, 2026-12-08, point 4 (user chose the example). `scripts/test_configuration_docs.py` keeps the example a valid config. Tests: 1 new (configuration_docs).
- SECURITY.md has a section "What the pack does not protect": hooks run code (install from a release tag, read the upgrade preview), a worktree is not a sandbox, read-only differs by client (Claude Code read-only subagents keep Bash, Codex's are prompt-only), redaction is no secret scanner, session histories keep what was said (`sessions.py --raw`), and processes of one OS user share its permissions. Second outside analysis, 2026-12-08, point 9 (user chose the documentation option; no containers, no Gitleaks).
- GitHub CI of the pack checks private words too: `pack-ci.yml` reads the deny list from the `PRIVATE_WORDS` repository secret (one word per line, as `.private-words`) and runs `ci/check_public.py --hide-words`, which names a found word by its line in the list instead of printing it, since the CI log of a public repository is public. Before, only `local_ci.py` read `.private-words`, so a commit made without it (GitHub's web editor, a cloud agent, another machine) could publish a private word unnoticed. Without the secret CI warns and runs the other checks. User decision 2026-12-08 (option A). Tests: 1 new (check_public), 1 changed (local_ci).
- The vendored skills `ap-karpathy-guidelines` and `ap-karpathy-llm-wiki` name their upstream repository and exact commit, as the `skill-acceptance` rule asks of third-party skills (found by comparing every upstream commit with the vendored files). `scripts/test_skill_acceptance_rule.py` fails when a skill with its own `LICENSE` lacks such a line. Tests: 1 new (skill_acceptance_rule).
- `/ap-parallel --queue` keeps each task's acceptance criteria in the queue: `queue_state.py init` takes an optional `done_when` per task and `add` a `--done-when` for a fixup; `claim` prints it as `done when: ...`, and the brief's `Acceptance` line comes from it. Before, the criteria were settled before the approval but lived only in the plan and the conversation, so a session that took over the queue after `/clear` had to find them again. Optional, so older queues and tasks without one keep working (user decision 2026-12-08, option B; point 10 of an outside review of 1.0.0). Tests: 1 new (queue_state).
- Fleet panel layout (fleet-board 0.11.0): cards no longer jump on every activity, project colours no longer shift, and a session can be hidden for good. The cards sit in four groups with fixed headings, always in this order: **Waiting for you** (other sessions' requests, oldest wait first; stuck sessions and sessions stopped on an error join them, where they are seen first), **Running** (busy, waiting for a process, and idle for less than an hour), **Inactive** (idle an hour or more; was 2 h) and **Finished** (done, stopped, lost); inside a group by the session's start, so a card moves only when its group changes (user decisions 2026-12-08). The card border takes the project's colour from userConfig `projectColors` or `FLEET_PROJECT_COLORS` (`SHOP=orange, myapp=#5f87ff`), else from a hash of the project name, no longer from the position in the sorted project list. A card's header is one line (project, name, subagent counters `▶2 ✋1 ✓5 ✗1`, state, time) with a `▸` line per running subagent, the request while it asks, and its buttons, always shown; **Details** opens the rest (times, git line and collisions, errors, the full subagent list, steps). The pane's top line, the `Fleet:` line above the prompt and the first line of `/fleet text` are a compact count per group (`⏳1 ▶3 💤4 ✓2`). **Hide forever** replaces **Hide**: it hides a session by its id in `hidden-forever.json` in the fleet folder and does not bring it back on activity, only while it asks for the person; a list file that does not parse is never written over, and `hidden.json` is no longer read. `register.tsx` is split into modules under `hooks/`: `layout.ts`, `cards.ts`, `workers.ts`, `progress.ts`, `git.ts`, `decisions.ts` and `text.ts`; atoms and their reads and writes stay in `register.tsx`, as the engine requires. Tests: 1 added, 13 updated (fleet-board TSX).
- Check messages name their fix: doctor's sync failure ends with `run python3 scripts/sync_agents.py`, and `sync_agents.py --check` prints the same command on stderr after the out-of-sync paths; doctor's lock/version mismatch names `bootstrap.py --target … --upgrade --preview` from the lock's pack source (or says to run `--upgrade` from the pack checkout); `check_memory.py` says what to do for an index row that does not match its note, a note missing from the index and a row without a note. `doctor` stays read-only (no `--fix`, user decision 2026-12-08). Found by an outside review of 1.0.0. Tests: 1 new (sync_agents), 3 updated (doctor, check_memory).
- `agent-pack` CLI (`scripts/cli.py`): `init` and `upgrade` parse their options with argparse, so an unknown or misspelt option (`--previwe`) stops with exit code 2 before bootstrap runs; before, it was ignored and a misspelt `--preview` ran a real upgrade. The target may come before or after the options (before, a target after an option was ignored and `.` was used). `upgrade` takes `--accept-review PATH`; new commands `accept-review PATH... [--target DIR]` and `check-memory` (the project in the current folder, not the pack copy uvx runs from); `doctor --json` prints `{root, results: [{level, area, detail}]}` with the same exit code. Found by an outside review of 1.0.0. Tests: 5 new (cli).
- Pack CI and `scripts/local_ci.py` run the unit tests (`scripts/`) and the fleet-board plugin tests in parallel under pytest with pytest-xdist (`-n auto`), which `uv run --with` adds per run (pins in `local_ci.PYTEST`, repeated in `pack-ci.yml`): `scripts/` went from about 55 s to 11 s per Python, `local_ci.py` from about 70 s to 38 s. The tests stay unittest and the pack stays standard library only; `python3 -B -m unittest discover` still works. In a project `local_ci.py` still runs doctor in place of the tests. Tests: 1 updated (local_ci).
- Every subagent and skill the pack ships carries the `ap-` prefix, like the shared commands, so they are told apart from a project's own and from built-in agents: subagents `ap-reviewer`, `ap-explorer`, `ap-docs-sync`, `ap-test-runner`, `ap-task-implementer` (keys in config/agent-pack.json, prompts in `config/subagents/ap-*.md`, generated outputs for every client) and skills `ap-docs-sync-before-push`, `ap-karpathy-guidelines`, `ap-karpathy-llm-wiki`, `ap-linux-cli-modern` (`.agents/skills/ap-*/`). `config/agents.json`, its template and `cross_check.py` without that file name `subagent:ap-reviewer`. Rules keep their file names (`karpathy-guidelines.md`, `linux-cli-modern.md`): they are not invoked by name, and a project's own copy under the same name still replaces them.

- The always-on `linux-cli-modern` rule also asks to read a file over about 500 lines in parts (offset/limit, `sed -n`) when the needed section is known, and smaller files whole, since a second read costs a whole request. In a week across the user's projects 75 % of text `Read` calls were already partial; about 100 whole reads of files over 20k characters (~0.9M tokens) stayed in the context for the rest of their sessions.
- The `reviewer` subagent and the external review prompt (`templates/cross-check/review.md`, used by Codex, Antigravity and OpenCode in `/ap-cross-check` and `/ap-parallel`) take three ideas from Claude Code's `/code-review`: a problem the change did not introduce or make worse is ranked low and marked pre-existing with the rank it would have on its own, so it does not hold the change; each finding says confirmed (traced in the code or run) or plausible (inferred); and a change that breaks a project rule covering the changed files (AGENTS.md, CLAUDE.md, .agents/rules/) is reported with the rule. The ranks and the routing of findings are unchanged.
- `context_watch.py` asks earlier, at 40 % and 60 % of the context (was 50 % and 75 %; `AGENT_PACK_HANDOFF_AT` still overrides). At 40 % it says: if the task is finished (for example its PR merged), update the handoff and suggest `/clear` or a new session from its Resume text; mid-task, go on. At 60 % (or a jump past both): write or update the handoff now. Main sessions were about two thirds of token use, and a new session from a handoff costs less per step. `/ap-handoff` says 40 % too, and no longer claims that background agents report only to the session that started them: after `/clear` background agents and shell tasks keep running and their results arrive in the new conversation, which does not know them (tested 2026-12-07, Claude Code 2.1.337), so the handoff lists each under *Work in flight* and the user pastes the Resume text first. Tests: 2 new, 3 updated (context_watch).
- `/ap-parallel` chooses subagent models by tier: a low-tier group or task runs its worker with `model: "sonnet"`, normal and high on Opus (the `task-implementer` default, or `model: "opus"` for a general-purpose worker); a `reviewer` subagent review gets `model: "sonnet"` for a normal tier and keeps its default (Opus) for high.
- The always-on `linux-cli-modern` rule asks for short command output (`head`/`tail`, `rg -m`, `sed -n` ranges, `gh … --json … --jq`, quiet test and lint flags, long logs read in parts), and its skill has a *Short output* table. Every printed line stays in the context for the rest of the session; shell results were 27 % of a week's input tokens across the user's projects.
- Shared commands load less text per run (#40): parts used only in one case moved, word for word, to reference files the command reads when that case applies. `/ap-cross-check` manual mode to `ap-cross-check/manual.md` (8.7 KB to 6.5 KB per run); `/ap-parallel` normal and high review steps to `ap-parallel/review.md` and the queue state paragraph to `ap-parallel/queue.md` (15.6 KB to 13.6 KB); `/ap-handoff` step 5, data in a shared environment, to `ap-handoff/data.md` (8.7 KB to 7.8 KB). No rule changed; bootstrap copies the new files with `config/commands/`.
- `/ap-parallel --queue` task briefs (#49): the coordinator writes each brief with the file tools, and a task whose files name the fleet-board control folders gets the constraint to edit with the file tools; the guard, a best-effort text match, denied a heredoc brief and a task's changelog edit in the first real queue run.
- `/ap-parallel --queue` `push: pr` (#53): `queue_state.py` already accepted it, but the command documented only `hold` and `backup` and said nobody but the user opens a pull request. With `pr`, a clear line's integration branch is pushed once the line is done (every task `done`, every review and fixup finished, every precheck GO; checked when the line's last event ends, not only when a task reports) and, only after a successful push, the coordinator opens its pull request to `pr_base` (when null, the branch the run started on); the approval covers it, autostart allows it, and the end page gives the pull request's link instead of a compare link. A BLOCKED precheck, an open question or a line that only ended for teardown publishes nothing, and the end page says why; a failed push gives the reason, the local branch and its SHA and no compare link; a pushed branch whose pull request failed or is not supported gets the compare link and the reason. Held branches are never pushed, only the user merges, and the default stays `hold`. A project that wants the agent to open the pull request sets it in its own `config/parallel.json`.
- ruff checks bugbear (B), pyupgrade (UP) and import order (I) too (#20): ruff.toml selects them for `scripts`, `plugins` and `ci`, with `line-length = 120` (only where the import sorter wraps) and `combine-as-imports`. The 37 findings are fixed: imports sorted, `datetime.UTC`, `capture_output=True`, `zip(..., strict=True)` where both sides have one item per entry by construction, and the loop variables used in five closures (six B023 findings, `name` twice in `convert`) bound explicitly, except in `test_bootstrap.py`'s `check_fails`, where `real = bootstrap.sync_pack` moved out of the loop; none was a bug, as each lambda or nested function runs within its own iteration.
- `/ap-handoff`: the *Resume* section is a first message the next session can act on alone (project and goal, files and sections to read, worktree and first state commands, steps up to the user's next decision, defaults for open questions, what not to start, the language), and the command ends by showing it to the user as one block to copy, not only the file path and the Next step.

### Fixed

- `scripts/bootstrap.py` (`pack_paths()`): files Git ignores in the pack's checkout no longer count as pack files. The source trees were walked with `rglob` and filtered only by `IGNORED` (Python caches, `.env*`, `*.local.*`), so build output and tool caches left in `scripts/` (`agent_pack.egg-info/`, `.mypy_cache/`) showed up in `--preview` and would have been copied into projects and their lock. The wheel of `uvx --from git+… agent-pack` had them too, even from a clean clone: setuptools writes `scripts/agent_pack.egg-info/` during the build, and `setup.py` builds the wheel's pack tree from `pack_paths()`. Now, when the source is a Git work tree, `git check-ignore --stdin` drops every ignored untracked path; untracked files that are not ignored (a skill not committed yet) stay, and the wheel's tree, which has no Git, is walked as before. Tests: 1 new (bootstrap).
- `scripts/agent_runners.py` (`stream()`): a subprocess that closed `stdout` and `stderr` early and kept running bypassed the run timeout because `process.wait()` had no remaining deadline, returning `timed_out=False`. `stream()` now applies the remaining deadline to `process.wait()`, kills the process group on expiry and suppresses `ProcessLookupError` if the process already exited. Tests: 1 new (agent_runners).
- `scripts/agent_runners.py` (`stream()`, `classify()`): `feed()` silently suppressed `BrokenPipeError` and `OSError` when writing `stdin_text` (and skipped closing `stdin`), so a client that closed `stdin` mid-prompt and still exited 0 passed as a valid run. `stream()` now flushes and closes `stdin` cleanly, detects write failures and joins the feeder thread, and `classify()` reports `error='stdin'` when the process otherwise succeeded (preserving real startup errors such as `auth` when it exited non-zero). Added fault-injection regression tests for non-zero exit with valid client JSON, timeout after valid output and process-group kill of grandchildren. Tests: 2 new (agent_runners).
- `scripts/sessions.py list` showed an empty title for a Claude Code session without an `ai-title` record; it now takes the first typed prompt that is not a slash command or shell input (else the first of those), as Codex and Antigravity sessions already fall back to their first prompt. Found while testing the null-timestamp fix (#124). Tests: 1 new, 1 changed (sessions).
- `queue_state.py summary` printed the age of a `[stale]` task in whole hours, so a `--stale-hours` threshold under one hour read `with no change for 0 h`; an age under an hour now shows in minutes (`25 min`). Found in the first real `/ap-parallel` run. Tests: 1 new (queue_state).
- A Codex review (`cross_check.py review`, as in `/ap-parallel`) always said `reported unknown`: it runs `codex exec --ephemeral`, which writes no rollout file, and Codex's `--json` events name no model (checked with codex-cli 0.174.0). The header now says `reported unknown (ephemeral Codex run)`, and `status.json` usage keeps the reason as `model_unknown`; rounds that keep their sessions read the rollout file as before. User decision 2026-12-09: say why instead of dropping `--ephemeral`, so reviews stay out of the Codex history. Found in the first real `/ap-parallel` run (#123).
- `scripts/sessions.py` no longer crashes with `TypeError` on a Claude Code or Codex session record whose `timestamp` is `null` or not a string (`list`, `show` and `search` sorted or formatted it): such a time now counts as unknown and shows as `?`. Found by the Codex review of the type hints (#123).
- `cross_check.py review` (`/ap-parallel` reviews) took any non-empty answer as a full review, so an answer cut off by a timeout or a broken stream that still exited 0 passed. `templates/cross-check/review.md` now asks the agent to end with the line `End of review.`; an answer without it is skipped like an empty one (`an answer without its end line, likely cut off`) and the next agent of the chain answers, down to the step's subagent. The line is not written to the output. `start` already required its status block. User decision 2026-12-09 (outside review, point 3). Tests: 1 new (cross_check).
- `scripts/run_progress.py start`: two `/ap-parallel` or `/ap-one-by-one` runs of one project and kind started in the same second (or with the same `--run`) got one id, and the second silently overwrote the first's progress file. `start` now takes the id under its lock only when no run has it, else the next of `-2`, `-3` …; it still prints the id it used. Found by an outside review of the pack. Tests: 1 new (run_progress).
- `uvx --from git+… agent-pack` (README *Quick start*) did not work: the wheel held only the Python modules, so `init` and `upgrade` failed with `No such file … config/agent-pack.json` and `doctor` reported the new config keys as unknown. A `setup.py` build hook now copies the files `bootstrap.pack_paths()` installs into projects into the wheel under `agent_pack_tree/`, and `cli.py` runs the scripts there when it is not in a checkout. Wheel is the only Python install format (PEP 777 is a draft); setuptools stays as the backend because its hook reuses bootstrap's one file list (hatchling's `force-include` would need a second list), user decision 2026-12-08. Found by an outside review of the pack, confirmed with a real `uvx` run. Tests: 1 new (cli; builds the wheel with `uv`, skipped without it).
- `scripts/sessions.py`: Antigravity's first prompt of each conversation was missing. Antigravity writes that prompt to `history.jsonl` without a `conversationId`, and the reader dropped such lines as an older format. It now joins the one conversation whose `summary.Preview` in `cache/conversation_metadata.json` begins the prompt (the Preview is sometimes only its first line); a prompt that matches none or several is a session of its own, `agy-` and its millisecond timestamp in base 36 (12 characters, so `list` shows it whole); a slash command without a `conversationId` is left out. On the user's history, 12 of 14 such prompts joined their conversation. User decision 2026-12-08. Tests: 1 new, 1 changed (sessions).
- `scripts/sessions.py`: the client column of `list`, `search` and the ambiguous-`show` choices was 8 characters wide, so `antigravity` rows (#109) started their id 3 characters later than the other clients' rows; it is now 11, the longest client name. Found by the first real `/ap-cross-check` with the default pair (Antigravity vs Codex). Tests: 1 new, 2 changed (sessions).
- Fleet panel (fleet-board 0.11.1): a cross-check run with OpenCode on a side showed the raw id `opencode`; it now shows `OpenCode`, as Codex and Antigravity are shown. Since #105 any two agents may form the pair, so OpenCode appears more often. Tests: 1 changed (fleet-board TSX).
- `scripts/test_local_ci.py`: `test_a_python_stops_at_its_first_failing_step` failed when run from `scripts/` and passed from the root (CI, `local_ci.py`). It passed `Path('.')` as the checkout, so from `scripts/` no `scripts/test_*.py` was found and the first step became `doctor`, while the expected names came from the pack root. It now passes `local_ci.ROOT`; passes from `scripts/`, the root and an outside folder. Tests: 1 changed (local_ci).
- `plugins/fleet-board/scripts/test_fleet_state.py`: `StateTests::test_a_state_file_read_half_written_is_read_again` no longer fails now and then under load (issue #102). A thread completed the half-written state file after `time.sleep(0.03)`, while the hook reads it again only for `READ_TRIES` x `READ_PAUSE` (about 80 ms); a busy runner could start the thread later, so the hook began a new state stamped with the current time. The test now completes the file during the hook's pause between reads and checks that it paused once. Shrinking `READ_PAUSE` to 1 ms failed the old test 3 of 3 runs and passes the new one; with `READ_TRIES = 1` the new test fails. `fleet_state.py` is unchanged. Tests: 1 changed (fleet_state).
- `uvx … agent-pack projects` failed on import: `projects` was missing from pyproject.toml's `py-modules`, which is all uvx installs. A test now follows the CLI's imports and fails on any module missing there.
- `scripts/test_cross_check.py`: `SessionTests::test_resume_continues_the_recorded_sessions` no longer fails now and then under load (issue #90). The cause was in the test's fake CLI, not in `cross_check.py`: a failed round stops the other agent with SIGTERM without waiting (`Runner.stop`), and the fake wrote its `turns-<session>` counter (and `behavior-<name>.json`) in place, so a stopped run could leave it empty and the resumed run crashed on `int('')`. The fake now writes both atomically and reads an empty counter as a new session; the test leaves the counter empty on purpose, so it fails without the fix every time. Tests: 1 changed (cross_check).
- `queue_state.py init` refuses a task list whose dependencies can never be met: a duplicate task ID, a `needs` on an unknown task or on the task itself, and a dependency cycle (named as `T-1 -> T-2 -> T-1`). Before, it wrote the queue and `next-runnable` then listed nothing with no error, so an `/ap-parallel --queue` run stalled silently. Found by a second outside analysis (2026-12-08, point 1: move deterministic orchestration checks into Python; user chose option B, no Python runtime). Tests: 1 new (queue_state).
- The pack repository no longer tracks `scripts/agent_pack.egg-info/`: commit 0f20fee added it by mistake, it went stale, and `uv run` rewrote it in every worktree. `.gitignore` now ignores `*.egg-info/` (a project's own `.gitignore` is unchanged). Found in the review handoffs of 2026-12-08. Tests: 1 new (single_source).
- README *Requirements* said macOS was untested since 2026-10-30, while docs/compatibility.md and the pack's CI (`checks-macos` on `macos-latest`) test it; it now says the same as docs/compatibility.md. Found by an outside review of 1.0.0.
- `bootstrap.py --recover` now rolls back a sync that a killed upgrade or install left halfway. The sync backup ID reached the journal (`sync_runs`) only after sync had written every generated file, so a run killed in between left new generated files (the AGENTS.md block, opencode.json, `.claude/agents/`) next to restored pack files, and `sync --check` reported drift. `sync_backups.apply_with_backup(started=...)` now hands the ID over once the archive is saved, before the first write, and bootstrap writes it into the journal then (`JournaledRuns`); the rollback already accepts a `pending` archive and restores only files that are as sync left them. Found by an outside review of 1.0.0. Tests: 1 new (bootstrap).
- `bootstrap.py` (install, `--upgrade` and their `--preview`) no longer refuses a project whose `config/agent-pack.json` names a `config/subagents/` prompt file that only the new pack ships, such as `config/subagents/ap-reviewer.md` after the keys were renamed by hand before the upgrade: its check before copying stopped with "prompt_file not found", though the upgrade copies that file first. The check (`sync_agents.desired(root, pack=...)`) now reads such a file from the pack when the project lacks it; a prompt file that neither has is still refused before anything is written, and plain sync is unchanged. Tests: 1 new (bootstrap).
- fleet-board: a panel decision is no longer written after the hook's wait ended, and two panels no longer both write one (#52 item 5). The panel checked the session's state and then wrote, so a wait that ended in between, or a panel in another session, still got a decision file no hook read. Both sides now claim the request in `decisions/REQUEST.claim`, created only while absent: the panel (`decide()` in `register.tsx`, `$.fs.write` with `ifVersion: 0`) before it writes the decision, the hook (`take()` in `fleet_state.py`, `O_EXCL`) when its wait ends; whoever comes second writes nothing, and the panel says the wait timed out or that a decision was already written. A hook whose wait ends after a panel's claim waits up to 5 s (`GRACE`) more for its file, unless it already turned that panel's decision down (another card); the hook writes its claim whole under a temporary name and links it into place, so a panel never reads it empty; a failed decision write gives the claim back. An older request's decision no longer clears a newer request from the session state (`settle()`), and a hook that holds a new request removes decision and claim files older than an hour. The test world's `fs.write` and `fs.remove` mocks read `ifVersion` from the event, where the engine passes it; before, conditional writes in those tests always landed.
- fleet-board: a rewritten card no longer gets the real call approved (#52 item 2). The panel's decision carried only the request id, so a process of the same user that rewrote `action`, `why` or the questions in the session's state file got the real call approved or answered when the person decided on the text it put there. The decision file now carries the card the panel showed (`shown`: `action`, `why`, `questions`), and the hook (`decision()` in `fleet_state.py`) ignores a decision whose card differs from the request it recorded, as it ignores one without the panel's marker: it keeps waiting, and the person decides in the session's dialog after the wait. This detects a changed card; a process that writes the decision file itself is still taken (docs/fleet-board.md, Boundary).
- fleet-board: the guard on the model's tool calls catches more ways to write the panel's control files (#52 item 1). A shell command is denied when a writing word comes before any mention of `.claude-fleet/decisions` or `.claude-fleet/panel`, not only before the first, so reading a control file and then writing it no longer passes; `/./` and repeated slashes after `.claude-fleet` count as the same path. A file tool's `file_path`, `notebook_path` or a `path` field is checked with `.`, `..` and repeated slashes resolved. Text that only names the folder, such as a commit message, stays allowed. It is still a best-effort text match: `..` in a command, `cd` plus a relative path, a built path and a custom `FLEET_HOME` without `.claude-fleet` pass.
- `/ap-parallel --queue`: the line's next task no longer waits for the previous task's review (#49). The command said to start it at once, but `queue_state.py` kept the reviewed task `running`, so `claim` refused the next one (busy line, unmet `needs`, overlapping write set). The new queue status `reviewing` (`release --status reviewing` on `DONE`) frees the line and slot; it counts as met only for a task of the same line, and its write set still blocks other lines; `record-review` accepts it. A slot is now a line, so a fixup waiting on a line whose next task runs takes no second slot. The queue table and progress keep `running`. A `held` dependency now counts as met for a task of the same held line too, which before never became runnable, though both commits are on one branch; for another line it still waits. Two pending fixups of one line (two reviews running at once, or `add` next to a reviewed task in `fixup`) no longer block each other; they run one after the other. A review stopped with `needs_decision` goes on with `release --status reviewing` (only for a task that was under review), instead of a second `running` task on the line. A line is held or not as a whole: `init` refuses a line that mixes held and not held tasks and `claim --line` refuses to move a task to another line or to one of the other kind, since a not held task after a held one would end `done` and start other lines' dependents without the held change. `add` takes only tasks that were committed (`reviewing`, `fixup`, `done`, `held`), drops repeated IDs in `--for` and refuses an empty ID.
- Cross-check `status`, `resume` and `pending` no longer stop on a damaged `pid` in a run's `status.json`: a pid past the C int raised `OverflowError` and aborted the command, and `0`, a negative pid or `true` probed a process group or the current process, so a dead run could count as live. Such a pid now names no live process.
- fleet-board: the panel writes a decision only for a request a hook waits on (#52 item 3). `/fleet-answer` and `/fleet-deny` did not check panel mode, a timed-out wait or an earlier decision, so for a request no hook waited on they wrote a decision file nobody read and a history line, and reported the decision as sent; `y` after `a`/`d` lacked the timeout check. Every path (the card's buttons, `y`, both commands) now goes through one check in the function that writes decisions, which reads the clock and then the session's state file again just before the write. Eligibility belongs to the request, not to the session-wide `panel_mode`: `fleet_state.py` reads `FLEET_WAIT_SECONDS` and the pane's heartbeat before `record()`, and writes `request.held_until` (epoch ms, when the wait ends) only on a request it really holds, so a request asked in the dialog stays there after **Panel mode on** or a later Notification, a held request stays decidable when the switch goes off, and a hook that ended without recording its timeout (a busy lock, a killed hook, a dead session) stops counting at `held_until`. An invalid `FLEET_WAIT_SECONDS` (anything but a finite number of seconds above 0: `0` left no time to poll, and `inf` is not an alias for the maximum; an empty value still means unset, the default 300, as an empty `FLEET_LANG` does) holds nothing and is reported on stderr; before, the request was published first and then looked held. The check refuses a changed request, a recorded or passed timeout, a request no hook holds, and a state file that is not a JSON object (a `null` file threw). The request is claimed before the write, after the clock is read, so a failed clock call no longer strands a claim; a failed write gives it back, and a failed claim update after the write no longer leaves it as being written, and a second decision gets "being written" while the first is written and "already written" after, and while it is written the card and `/fleet text` show "Decision being written…", not "Sent". When the history line cannot be written after the decision file, the decision stays written and claimed and the command or toast (buttons and keys too) says "written" with a warning that the line is missing (user decision 2026-12-07); before, the command failed. The card and `/fleet text` show "Decide in the session" for a request no hook holds or whose hold ended, instead of offering a command or nothing; a refresh notices a hold that ended since the last one, even within the same minute. This is best-effort: races between the hook and the panel remain (docs/fleet-board.md, *Races*; #52).
- fleet-board: the panel's **Decide in session** now ends panel mode also for a session started with `FLEET_APPROVALS=panel`. The variable took precedence over the switch in the hook (`fleet_state.py` `panel_mode`) and the mod, while the toast said requests would be decided in the session again; now the switch file wins and the variable applies only while a session has none. A request already waiting is not cut short.
- fleet-board: the panel's approval boundary is stated as it is (#20). Any process of the same Linux user can read an open request's id from `sessions/SESSION.json` and write `decisions/REQUEST.json` with the panel's marker, and the hook then answers `allow`; it can also switch any session to panel mode through `panel/SESSION`. The marker is not a signature, so docs/fleet-board.md no longer says the hook takes a decision only when the panel wrote it. That boundary is documented, not closed: nothing a same-user process cannot read can be shared between the panel and the hook. The hook now creates the fleet folder and its sessions, decisions and panel folders private (0700) instead of with the umask's permissions, so another Linux user in a shared group cannot write decisions, provided the fleet folder and the folder that holds it are not writable for group or other. An existing folder keeps its mode, and `cross_check.py` and `run_progress.py` still create the fleet folder (and the missing parents of a custom FLEET_HOME) with the umask's permissions when they run first; the docs name these creators and give a check that covers a custom FLEET_HOME and its parents. The docs also state that the model-tool guard is a best-effort text match (only before the first mention of a control path, only the literal `.claude-fleet/decisions` or `.claude-fleet/panel` path, not a custom FLEET_HOME, not sessions or pane-alive), that a same-user process can change the card the person approves through the session state, that a sandbox protects only the processes it confines, and that history.jsonl records only the panel's own decisions.
- Upgrade no longer asks to review a project-owned file the project does not have (#46): a project whose config/cross-check.json sets the agents, without config/agents.json, or one that deleted a project-owned file, got a REVIEW and a doctor.py warning with nothing to merge. A lock that already records such a pending review loses it on the next upgrade; `--accept-review` is no longer needed for it.
- Upgrade note missing since 0.99.0: the Claude Code marketplace moved from `plugins/.claude-plugin/` to the repository root (`.claude-plugin/marketplace.json`, #18). A marketplace added from a local `plugins/` folder no longer loads (`claude plugin list`: fleet-board "failed to load"); re-add it from the root: `claude plugin marketplace remove agent-pack`, `claude plugin marketplace add <pack checkout>` (or `19h82m/agent-pack`), `claude plugin install fleet-board@agent-pack`, then set its options again with `/plugin configure fleet-board@agent-pack` (removing a marketplace uninstalls its plugins and their options) and `/reload-plugins` (#41).
- fleet-board: three TSX tests failed since the panel's language became English by default: their own `env.get` mocks lacked `FLEET_LANG: 'bg'`, which only `world()` got, while they assert Bulgarian text; the code was right. The docs-sync gate now runs `claude plugin test plugins/fleet-board` for a change under `plugins/fleet-board/`, since neither CI nor `local_ci.py` runs that suite.

### Security

- Cross-check: an agent's answer was written unmasked, so a credential it quoted from the code (`.env` values, tokens in config) landed in the round results (`NN-AGENT-result.md`) and in the `review --output` file, while only the logs went through `scripts/redact.py`. Both answers are now masked the same way before they are written (best effort, like the logs); the status block is read before masking, so counting is unchanged. `task.md` and `changes.patch` stay as given: they are the person's own text and the diff a worktree applies. Found by an outside review of the pack. Tests: 2 new (cross_check).
- `cross_check.py` and `run_progress.py` create the fleet folder (`FLEET_HOME` or `~/.claude-fleet`), its missing parents, `runs/` and a run's folder private (0700) whatever the umask, through one shared helper (`private_dirs` in `scripts/sync_backups.py`), instead of with the umask's permissions (0775 under umask 002) when they ran before the fleet-board hook. A folder that already exists keeps its mode, as with the hook; docs/fleet-board.md keeps the manual check for such folders (#52 item 4).

## [1.0.0] - 2026-12-07

### Upgrade

- Upgrade only from 0.97.0 or newer. A project below 0.97 or with a Cursor-era layout is refused with the exact pack 0.99 command: upgrade it with a checkout of tag `v0.99.0` first (`git -C <pack> worktree add <dir> v0.99.0`, then `python3 <dir>/scripts/bootstrap.py --target <project> --upgrade`), then with this pack.
- The upgrade deletes the unchanged copies of the pack tests (`scripts/test_*.py`, `scripts/test_redact_vectors.json`, `scripts/fixtures/`) and of `docs/agent-pack-changelog.md`, and adds `config/subagents/` and `config/tracker.json` (the issue tracker; `kind` auto reads it from the origin URL). A copy the project edited is a conflict, and so is a project-edited `.github/workflows/agent-pack.yml` (it now runs `scripts/doctor.py` instead of the tests): merge it by hand.
- Merge the REVIEW of `AGENTS.md`, `CLAUDE.md`, `config/agent-pack.json` (`prompt_file` lines and `models`), `config/agents.json` (`parallel.review-2`) and `config/cross-check.json` (`reuse_sessions`), then `python3 scripts/bootstrap.py --accept-review <file>` for each; until then the old inline prompts and defaults keep working.

### Added

- OpenCode runs on free models: `clients.opencode.model` is `auto-free` in `config/agents.json`. Each OpenCode run of cross-check (`start`, `review`) takes the free models of `opencode models` (ids ending in `-free`, plus `opencode/big-pickle`) in the listed order and moves to the next one, in the same session, on a usage limit or a refused model; when all are limited it waits for the earliest reset within `max_limit_wait_seconds` or hands over to the next fallback agent. `status.json` records `free_models`, and `check` prints the list (or why it could not list them). An explicit model behaves as before.
- Shipped subagents get explicit models per client (`models` in `config/agent-pack.json`): Claude Code `claude-opus-5-5` for reviewer and task-implementer, `claude-sonnet-5-5` for docs-sync and test-runner and `claude-haiku-5-5` for explorer (user decision 2026-12-07), and Codex `gpt-6.2-sol`, all with effort medium, written only into that client's generated file (YAML-quoted). `models.antigravity` and `models.opencode` are refused: agy 1.5.25 drops an agent file that names a model, so agy keeps its model and effort from `clients.antigravity` (`--model`, `--effort`). Upgrade note: a project's own `config/agent-pack.json` keeps inheriting the session model until it merges the REVIEW.
- Cross-check reuses each agent's own session across rounds (`reuse_sessions`, default true in `config/cross-check.json`): round 0 records the session id of Claude Code, Codex, OpenCode and Antigravity, and rounds 1..N continue it (`claude -p --resume`, `codex exec … resume`, `opencode run --session`, `agy --conversation`) with only the round's instructions and the other agent's answer, so the files read in round 0 are not read again; every client keeps its read-only restrictions. A lost session falls back to a new one with the full prompt (`session_fallback` in status.json); a fallback agent that takes over starts fresh. Usage per round subtracts a continued session's earlier totals and counts only answered runs, and `resumed` marks rounds that continued a session. `rounds` stays 2; `review` is unchanged.
- `/ap-parallel` reviews each group by risk tier, chosen at approval: low (no second-agent review), normal (one external agent through `cross_check.py review --step parallel.review`, Codex first) and high (two reviews in parallel, `parallel.review` and the new step `parallel.review-2`, Antigravity then OpenCode, never twice the same agent). The coordinator checks each finding against the cited code instead of reviewing the diff again. Before, every chosen review was a round 0 of cross-check, which also ran a separate Claude process (about 1.5M Claude tokens for one review). Upgrade note: a project's own `config/agents.json` lacks `parallel.review-2` until it merges the REVIEW; the high tier then falls back to the `reviewer` subagent for the second review.
- `/ap-parallel --queue` reviews each task by a review tier set at classification and shown in the plan, which the user changes in the approval: low (docs or text only, or a few fully tested lines: no review, prechecks only), normal (the default, also for RISKY tasks, whose held branch gets a cross-check later: one review on `queue.task-review`) and high (two reviews, the second on `parallel.review-2`, never twice the same agent). A fixup task takes its task's tier; `review_each_task` false makes every task low. Before, every task got a review. `scripts/cross_check.py check --review [--step STEP]` checks a review step without running an agent and accepts a chain that ends in `subagent:NAME`; plain `check --step queue.task-review` refused it ("a cross-check run takes codex, antigravity, opencode only").
- `scripts/local_ci.py --lint` runs only ruff in the working tree; the pack's CI calls it, so the ruff version (`RUFF`) and its paths live in `local_ci.py` alone.
- `scripts/preflight.py --conflicts` trial-merges HEAD (`git merge-tree --write-tree`, Git 2.38+, worktree untouched) with `origin/<pr_base>` and with the head of every other open pull request: a conflict with the base exits 1, an overlap with an open pull request is a WARN, and generated files are named as such (regenerate with sync_agents.py). `docs-sync-before-push` runs it before every push and pull request and, after a merge, on each other open pull request branch, which is rebased at once when it now conflicts; `/ap-preflight` documents it. Found because parallel pull requests kept conflicting in `[Unreleased]`, README tables, `.agents/agent-pack-state.json` and the AGENTS.md block, noticed only when the first one merged.
- `scripts/test_single_source.py` checks that `pyproject.toml` has the version of `config/agent-pack.version` (0.99.0 found it still at 0.98.0); the test is skipped in projects, which have no pyproject.toml.

- `scripts/sessions.py issues [--closed-since YYYY-MM-DD]` reads the project's open GitHub or GitLab issues (or those closed since a date) through `gh` or `glab`, read-only and masked, and ends with a `# Tracker:` line; no remote, an unknown host or a failing or logged-out tool is reported (`Incomplete:`, exit 1), never shown as no issues. New project-owned `config/tracker.json` (template `templates/tracker.json`): `kind` auto (from the origin URL), github, gitlab or none, and `create` ask or never; doctor warns when it is invalid. Upgrade note: an upgrade adds `config/tracker.json` to a project that has none.

### Changed

- Handoffs and issues split by lifetime (user decision 2026-12-07): `/ap-whats-left` also reads the tracker (an item naming `#N` follows that issue, an issue closed since the oldest handoff is a "likely closed" trace, and open issues no handoff names are listed as Issues (backlog)); `/ap-handoff` proposes issues under *For the user* for items that outlive the next one or two sessions, creates one only on the user's yes, never for private matters, checks the draft with `ci/check_public.py` in a public repository, and keeps the item in Open with `-> #N`; `/ap-one-by-one` takes `issues [LABEL]` as a source, moves an item to an issue and closes an issue only on the user's yes. The agent-memory rule names the tracker. The pack's own repository is public and keeps git-ignoring its handoffs; projects keep theirs in Git (README).
- 1.0 preparation (issue #19): the Cursor-era and task-workflow migration is gone from `scripts/bootstrap.py`, `scripts/sync_agents.py` and `scripts/cli.py` (about 190 lines), with `--no-task-workflow`. A lock written by a pack older than 0.97.0 (pack_version lower, absent or unreadable, task_workflow true or absent) and a Cursor-era layout (`.cursor/rules/*.mdc`, `.cursor/skills`, `.cursor/commands`, the old state file or links) are refused on every bootstrap entry point (install, preview, upgrade, `--accept-review`, self-bootstrap) before anything is written, with the exact pack 0.99 command for a project with or without a lock; `--recover` is not gated. `LEGACY_FILES` keeps the exact retired paths a 0.97-0.99 lock or journal may list, and a Cursor hook script that `.claude/settings.json` still runs is kept. In a project with a 0.97+ lock, a later `.cursor/rules/*.mdc` or `.cursor/commands` file gets "move or remove" instead. `agent-pack init|upgrade` print such errors on one line. Upgrade note: upgrade a project below 0.97 with pack 0.99 first, then with this pack.
- `docs/agent-pack-changelog.md` is no longer copied into projects (issue #19): nothing there read it (doctor reads the pack source's copy). An upgrade deletes an unchanged old copy, and the upgrade preview prints the path of the pack's changelog.
- README `Verify` points to `scripts/local_ci.py` and CONTRIBUTING for the single steps; `docs/shared-agent-context.md` is wrapped at 120 columns (text unchanged).
- `scripts/preflight.py --check-pr` reports `BEHIND` (exit 1) when GitHub's `mergeStateStatus` says the base has newer commits and branch protection requires up-to-date branches: #31 was blocked after #32 merged without any conflict, which `--conflicts` cannot see. Step 8 of `docs-sync-before-push` now rebases every other open pull request after a merge in that case.
- The pack's unit tests (`scripts/test_*.py`, `scripts/test_redact_vectors.json`, `scripts/fixtures/`) are no longer installed in projects (`bootstrap.PACK_ONLY`, issue #19): they had to pass in two modes, the pack and a project, which took four fixes (0.98.1 among them). A project's `.github/workflows/agent-pack.yml` and `scripts/local_ci.py` run `scripts/doctor.py` instead (it fails on broken sync, memory or lock), and `docs-sync-before-push` asks for the project's own tests plus doctor. Upgrade note: an upgrade deletes the unchanged copies of the tests, and any upgrade now also removes the folders a deletion empties; a copy the project edited is a conflict, resolved by deleting it or keeping it outside `scripts/`. The tests lost their project-mode branches (ProjectRootTests, the derived-file fallback of `copy_pack_files`, skips where a lock exists).
- Shared subagent prompts moved from inline `prompt` strings in `config/agent-pack.json` to pack-owned `config/subagents/<name>.md` files named by `prompt_file` (generated agent files unchanged). `config/subagents` is a pack tree in `scripts/bootstrap.py`, so bootstrap copies it, the lock tracks it and an upgrade delivers prompt fixes; before, they reached a project only as a REVIEW of its project-owned `config/agent-pack.json`. Inline `prompt` stays supported; a project's own prompt goes inline or in its own file outside `config/subagents/`. Upgrade note: an existing project gets `config/subagents/` but keeps its inline prompts until it accepts the `config/agent-pack.json` REVIEW (merge the `prompt_file` lines, or `python3 scripts/bootstrap.py --accept-review config/agent-pack.json` after copying the pack's file).

### Fixed

- `scripts/preflight.py --check-pr` reported a pull request without any registered check as green; right after a push it now prints `NO CHECKS YET` and exits 1 (PR #34 was called green while its macOS checks had not started).

## [0.99.0] - 2026-12-06

### Added

- Distribution & platform (#18): `pyproject.toml` and `scripts/cli.py` for `uvx --from git+https://github.com/19h82m/agent-pack agent-pack init|upgrade|doctor`, root `.claude-plugin/marketplace.json` (`source: ./plugins/fleet-board`), `macos-latest` in `.github/workflows/pack-ci.yml`, lazy `fcntl` import in `sync_agents.py`, and `docs/compatibility.md`.
- Single-source invariants (#17): `scripts/clients.py` table for client metadata, `scripts/test_redact_vectors.json` shared secret-redaction vectors tested against both `scripts/redact.py` and `plugins/fleet-board/scripts/fleet_state.py`, `prompt_file` support for subagents in `config/agent-pack.json`, and `scripts/test_single_source.py` guarding against drift between `.claude/settings.json` and `bootstrap.HOOKS`, `sync_backups.safe_path`, and client tables.
- `scripts/queue_state.py`: Python bookkeeping for `/ap-parallel --queue` (`init`, `next-runnable`, `claim`, `record-review`, `release`, `summary`) and `parallel_errors()` validation of `config/parallel.json` against `templates/parallel.json`, wired into `scripts/doctor.py` and `/ap-parallel` (#16).
- Durable run artifacts (`scripts/run_progress.py save --run ID --name FILE --from SRC`): copies plans, queues and briefs out of `/tmp` or scratchpads into the durable run folder (`~/.claude-fleet/runs/<run>/`), cleaned by `run_progress.py clean` after `keep_days_done` / `keep_days_stale`; `/ap-handoff` now directs agents to link durable run folders instead of `/tmp` (#15).
- `scripts/worktrees.py` and `doctor.py` worktree gc check: lists sibling worktrees and leftover directories with branch, clean/merged/pushed state and owner, removes only merged clean worktrees with `--gc --yes`, prints a container-based delete command for root-owned files, and never touches dirty or unpushed worktrees (#14).
- PR base guard and PR check watcher (`scripts/preflight.py --pr-base` and `--check-pr`): reads `pr_base` in one place (`config/ci-checks.json`, falling back to `config/parallel.json`), verifies `gh pr view --json baseRefName,statusCheckRollup`, and prints `WRONG BASE` / `CHECKS NOT GREEN — do not merge` until the base matches and every started check is green; wired into `docs-sync-before-push` (#13).
- `config/ci-checks.json` (project-owned, template `templates/ci-checks.json`), `scripts/preflight.py` and shared command `/ap-preflight`: declare a project's CI commands (with optional `install` steps and `paths` globs), run them from the current worktree with `PASS`/`FAIL`/`SKIP` output, wire them into `docs-sync-before-push`, and warn in `scripts/doctor.py` when a declared command differs from the configured workflow file (#12).
- Crash-safe upgrade journal (`scripts/bootstrap.py`): before copying or deleting files, bootstrap writes `.agents/sync-backups/upgrade-journal.json` with pre-change snapshots and expected post-change hashes, updated across copying, syncing and writing-lock stages and removed on completion. After an interrupted run, `--upgrade --preview` reports restorable files vs local edits made after the crash, and `--recover` rolls back sync runs and restores only safe files without overwriting post-crash local edits (#11).
- `CONTRIBUTING.md` and `SECURITY.md` (with GitHub Private Vulnerability Reporting link), plus a restructured `README.md` opening with why, requirements, a 5-minute quick start (`git clone`, new project, existing project, upgrade) and a Mermaid source-to-adapters diagram (#10).
- `plugins/fleet-board/tsconfig.json` and `plugins/fleet-board/types/claude-code.d.ts`: `.github/workflows/pack-ci.yml` and `scripts/local_ci.py` now typecheck `hooks/register.tsx` and `tests/fleet-board.test.tsx` with pinned `typescript@5.8.3` (`tsc --noEmit`; the native `claude-code/testing` runtime is bundled in Claude Code and not available standalone in CI).
- `plugins/fleet-board/schemas/runs.schema.json` and `plugins/fleet-board/scripts/test_runs_schema.py`: written JSON Schema and matching TypeScript types (`CrossCheckRunRecord`, `ProgressRunRecord`) for `~/.claude-fleet/runs/*.json`, validated against real `cross_check.fleet_mirror` and `run_progress.py` outputs.

### Changed

- `/ap-parallel`: queue mode (section 7) moved to `config/commands/ap-parallel/queue.md`, which the command reads only for `--queue`; the default mode loads about 15 KB instead of 40 KB. A command may keep such reference text in `config/commands/NAME/`: sync reads only `config/commands/*.md`, bootstrap copies the folder with the rest.
- `/ap-parallel --queue`: the queue state is no longer best-effort. A task is dispatched only after `queue_state.py claim` succeeded; when a queue_state call exits 1 the coordinator does not go on as if it had worked, but picks another task, waits or asks. A task whose dependency is held or skipped stays queued and is an end-of-run question. Run progress (`run_progress.py`) stays best-effort.
- docs/install-and-upgrade.md (pack repository only, not copied into projects) brings back the details of copying into an existing project and of upgrading that the README restructure (#10) dropped: preview statuses, the project-owned files, the MANUAL MERGE list, migration from Cursor, the task-workflow consent, pending REVIEW with `--accept-review` and `--recover` after an interrupted upgrade, plus the CI a project gets (`AGENT_PACK_CI_OS`, formatter hooks) and test coverage by hand. README links it and gains tables of the shared commands and of the Claude Code hooks (context_watch.py, note_context.py, notify.py, bootstrap_claude_memory.py, sync_agents.py).
- Fleet panel (`plugins/fleet-board/`): extracted all UI strings into `plugins/fleet-board/hooks/strings.ts` with English as the default and Bulgarian available via `FLEET_LANG=bg` or plugin option `lang: "bg"`; updated `README.md`, `docs/fleet-board.md`, `config/commands/ap-parallel.md` and `config/commands/ap-one-by-one.md` to quote the English labels (#9).
- Release hygiene (#7): removed `.gitlab-ci.yml` from `config/parallel.json` and `templates/parallel.json` risky paths, updated the release note header for GitHub Actions and GitHub releases, and revalidated `docs/agent-memory/session-handoffs.md`.

### Fixed

- `agent_runners.py` classified an unknown model of Claude Code 2.1 ("There's an issue with the selected model", `[claude-code:unrecognized_model]`) and of OpenCode 2.3.2 (`provider.no-route`, "Model unavailable") as `nonzero`, so the `model` fallback of config/agents.json never took over; `MODEL` now matches them. Found by recording real outputs: `scripts/fixtures/client-output/` holds each client's output for an unknown model and (Claude Code, Codex) for a missing login, recorded on 2026-12-06 with the pack's own run commands (Claude Code 2.1.337, Codex 0.172.0, OpenCode 2.3.2, agy 1.5.25), and `scripts/test_client_fixtures.py` checks `classify()` (now a function of its own, out of `run()`) against every file. Usage limits cannot be provoked on purpose; their texts stay in test_agent_runners.py.
- `scripts/queue_state.py` (found in external reviews, 2026-12-06): `claim` repeats the checks of `next-runnable` under the queue lock (free slot, dependencies, busy line, write-set overlap), so a second coordinator can no longer claim a task that has become blocked; write sets overlap by glob and folder (`app/auth/**` and `app/auth/login.py`, `app/auth` and a file in it; `writes_overlap`, conservative when unsure), not only by equal strings; `release` accepts only the status changes of `TRANSITIONS` and refuses unknown statuses, and `record-review` only a running task; a dependency counts as met only when it is `done` or `closed`, so a task needing a held (never pushed) or skipped task no longer starts without that change, and `summary` lists it as `[waits]` with the dependency's status. Tests: 4 new, each failing on the old code.
- Fleet panel (`plugins/fleet-board/hooks/register.tsx`): cross-check runs now verify `pid_started` against `/proc/PID/stat` through `isAlive`, so a crashed run whose PID is gone or reused shows as stopped instead of running (#8).
- `scripts/bootstrap.py --upgrade` no longer forgets a pending `REVIEW` of a project-owned file: `write_lock` keeps the old `project_owned` hash and records the new pack hash under `pending_reviews` whenever the project's copy still differs from the pack's. The `REVIEW` stays visible in subsequent `--upgrade --preview` runs and as a `WARN lock: pending review: <path>` in `scripts/doctor.py` until the project's file matches the pack's copy or the user runs `python3 scripts/bootstrap.py --accept-review <path>` (inside the project or from the pack with `--target`). Tests: 2 new (`test_bootstrap.py`, `test_doctor.py`).

### Security

- `scripts/preflight.py` runs each install step and check of `config/ci-checks.json` in its own process group with a timeout (`timeout_seconds` per check, default 900); a step that runs longer fails as timed out and its whole group is killed, so a server or watcher it started cannot hang preflight. `/ap-preflight` documents the settings of `config/ci-checks.json` and that its commands run with the user's rights (read them first in a repository you did not write); SECURITY.md lists the declared CI commands as a boundary. Tests: 1 new, failing on the old code.

## [0.98.1] - 2026-12-06

### Fixed

- The pack's tests pass in a project without config/agents.json (an upgrade does not add it where config/cross-check.json exists, `DERIVED_OWNED`): the bootstrap and sync-backup tests copy a missing derived file's template instead of failing with FileNotFoundError (any other missing pack file still fails), and the agent settings test compares config/agents.json with its template only where the file exists, as it always does in the pack (issue 22).

## [0.98.0] - 2026-12-06

### Added

- `config/agents.json` (project-owned, from `templates/agents.json`): per step, the agent that takes the second role and its ordered fallbacks (`steps`: `cross-check.second`, `parallel.review`, `queue.held-review`, `queue.task-review`; `{"inherit": STEP}` reuses another step), the model and effort of each client (`clients`, in place of the sections of config/cross-check.json) and when a fallback takes over (`fallback_on`: `limit`, `not_ready`, `auth`, `model`, `timeout`; all five by default). Without the file everything comes from config/cross-check.json as before (its `second` and one `fallback`, triggers `limit` and `not_ready`, the reviewer subagent for queue task reviews), and an upgrade does not add the file to a project that has config/cross-check.json; a new project gets it. The first role stays Claude Code and writing workers stay Claude Code subagents (issue 5, decisions of 2026-12-06).
- OpenCode as the second agent or a fallback of `/ap-cross-check`, read-only: started in an empty folder outside the worktree with `--standalone --archived --agent cross-check-reader --format json`; `OPENCODE_CONFIG_CONTENT` denies every tool except read, glob, grep and list, allows no folder but the worktree, and loads no MCP servers or plugins; `XDG_CONFIG_HOME` points to an empty folder so `~/.config/opencode` stays out (the login and model cache under `~/.local/share` and `~/.cache` stay); `OPENCODE_DISABLE_CLAUDE_CODE=1` keeps `~/.claude/CLAUDE.md`, other CLAUDE.md files and Claude Code skills out, `OPENCODE_DISABLE_PROJECT_CONFIG=1` the settings and instruction files of the start folder and those above it (the worktree's AGENTS.md is still read, as the prompt asks, like Antigravity), `OPENCODE_DISABLE_AUTOUPDATE=1` its self-update. Effort is the model variant (`provider/model#effort`), set only by `--opencode-effort` or the settings: `--effort` leaves OpenCode out; cost and tokens come from `step_finish`; an `error` event fails the run although OpenCode exits 0. A missing OpenCode credential does not make it not ready (free models need none); a version older than 2.3.2 does, and `start` refuses it as the second agent unless a ready fallback takes over from round 0. `--opencode-effort`, prefix `O-NN`.
- `scripts/cross_check.py review --output FILE [--step STEP] [--ref REF]`: one read-only answer of the first ready external agent of a step (default `queue.task-review`) to a brief on stdin, falling back along the chain without waiting for a limit; exit 3 when the chain reaches `subagent:NAME` (the session runs that subagent), 1 when no agent answered. `/ap-parallel --queue` reviews every task's commit this way, also in other clients, and starts the reviewer subagent only on exit 3 or 1 (decision 3 of issue 5: an external agent by default). Prompt: `templates/cross-check/review.md`.

### Changed

- The fallback is an ordered chain: when the second agent's run ends on a trigger of `fallback_on`, the next fallback whose client is ready takes over at once and keeps the role until its own run ends on a trigger; a fallback that is not ready is skipped, an agent never comes back, and only when the chain is used up does a limit wait (any other error fails the run). At the start the first ready agent of the chain answers from round 0. `start`, `check` and `review` take `--step`; `--fallback` takes a comma list or `none`; `--second` also takes `opencode`.
- `status.json` keeps `step`, `fallbacks`, `fallback_on` and `switch` as a list (`from`, `to`, `round`, `on`, `why`); a status written by 0.97.0 or older (one `fallback`, `switch` as one object) is still read, shown and resumed. `status` prints one `fallback:` line per switch; `fallback not ready, skipped:` replaces `fallback not ready, waited instead:`.
- `/ap-parallel`: group reviews run `start --step parallel.review`; the default `cross_check_command` of config/parallel.json is `/ap-cross-check --ref {branch} --step queue.held-review` (an older project file without `--step` runs `cross-check.second`, which the held-review step inherits in the template).
- `agent_runners.py`: `MODEL` also matches "Model not found"; activity lines read OpenCode's `filePath`.
- `start` checks the second agent's client every time (installed, logged in, new enough; a too-old version names the one found): when it cannot run, the first ready fallback answers from round 0 if `not_ready` is in `fallback_on`, else the run is refused before its folder is made (it used to start and fail in round 0).
- `--second` and `--fallback` change a step's external agents only; a `subagent:` entry stays last (`review --fallback codex` on a step of the reviewer subagent alone: codex, then the subagent).
- `resume`, `status` and `clean` read only config/cross-check.json's settings; a run's agents come from its status.json, so a step changed or invalid since does not stop them.
- `clean` leaves the worktree of a live `review` (its name carries the pid and the process start time, checked as for runs).


### Fixed

- config/agents.json with `"fallbacks"` that is not a list or an `"inherit"` that is not a step name is a settings error, not a TypeError.
- ci/check_public.py: deny words also match inside hyphen and underscore names (`word-prod`, `word_ro`) and in tracked file names; tokens use scripts/redact.py's known shapes and private keys plus a password in a URL (placeholders such as `password` or `***` pass), and a fake excuses only the token that is one; an address is skipped only right after `scheme://` or `scheme://user:`, `git@` only for GitHub, GitLab and Bitbucket, and the .md, .py and .local allowances are gone; private paths are any /home or /Users user but user, you, me and runner (any case, with or without a slash), any path under /proj and Claude's encoded `-home-…` / `-proj-…` folders; the guard's own two files are checked for paths and deny words. scripts/local_ci.py gives the public check the working tree's untracked deny list, gates the plugin and public steps on the checked commit (so `--ref` works on an older commit) and runs ruff on ci/ too.

Not verified with real model turns: OpenCode's `--format json` events follow the retired task workflow's runs; its permissions were checked with `opencode debug agents` and `debug config` of 2.3.2 only. The template's OpenCode model `opencode/big-pickle` is a placeholder to choose. Known: the lock records config/agents.json as project-owned also where bootstrap skipped it; an OpenCode provider's rate limit likely surfaces as a timeout, not as a limit. Tests: 29 new (23 cross-check, 5 runners, 1 bootstrap), 10 updated.

## [0.97.0] - 2026-12-05

### Changed

- The pack moved to github.com/19h82m/agent-pack with a new history; the GitLab repository is retired. Its CI is .github/workflows/pack-ci.yml (Python 3.11 and 3.14 from uv, ruff, the tests, the plugin tests, the public-content guard, memory and synchronization from a fresh checkout) on every push to main and pull request; .gitlab-ci.yml is gone and scripts/local_ci.py mirrors the new workflow.
- ci/check_public.py (pack only, not copied into projects) refuses personal e-mail addresses, private machine paths, real-looking tokens and the words of an optional untracked deny list (.private-words) in tracked files.

### Added

- Claude Code hook `scripts/context_watch.py` on PostToolUse (every tool) and UserPromptSubmit: when the context first reaches 50 % and again 75 % of the window, the agent is told to write or update the session's handoff with `/ap-handoff` now, updating the file this session already wrote today (never another session's). The used tokens come from the last main-conversation reply in the transcript; the window is `AGENT_PACK_CONTEXT_WINDOW` (default 200000, the transcript does not record it), the levels `AGENT_PACK_HANDOFF_AT` (default `50,75`), `AGENT_PACK_CONTEXT_WATCH=0` turns it off. Each level once per session, again after a compaction; subagents ignored; never blocks. An existing project adds the two hooks to its own `.claude/settings.json` (MANUAL MERGE, doctor). Tests: 8 new (context_watch), 2 updated (bootstrap, doctor).

### Changed

- `/ap-handoff`: write one unasked at about 50 % of the context (was 60 %); one file per topic and day within a session.
- `/ap-parallel` starts from a current base: preflight runs `git fetch origin` and stops while the current branch is behind its upstream; `--queue` lines start from `origin/<pr_base>` when `pr_base` is set and the person named no other base, so a line never begins without the work merged since the session's last pull.

## [0.96.0] - 2026-12-04

### Changed

- Fleet panel (fleet-board 0.10.0): a card lists every subagent, not the last 3 finished ones, each on its own line that is never cut, with its facts under it (type, model when named, `фон`, since when and how long it runs or ran, when it ended, how many tool calls it made) and, while it runs, `сега: <step>`. An opened card groups the steps by who made them: the main conversation's, then each subagent's last 5; a subagent's tool call no longer goes into the session's own `steps`. The **Пускания** block names `/ap-parallel --queue` as `режим опашка` and says on its own row whether anything works on the run now (`работи сега: N задачи`, `спряло, чака теб`, `не работи: тихо от …`, `между задачи`), with a mark to match; the run's title gets its own row, whole and wrapped (up to 240 characters). An idle session other than this one with no activity for 2 hours shows as `○ неактивна …` (counted as `неактивни`), and **Затвори сесията** ends an interactive or headless session's process with SIGTERM after a second press, only when the pid is still that session's. Mod tests: 1 new (34), 6 updated.

## [0.95.3] - 2026-12-03

### Changed

- `/ap-handoff` fits long parallel sessions: when to write one (context about 60 % or more, a natural boundary, before switching client or model, before a long wait), one file per topic updated at each checkpoint; plans, briefs and decision lists that live only in the scratchpad are copied into `reports/<topic>/` first; new sections *Work in flight* (background agents, cross-check and CI runs still going, and how to pick each up without this session), *Branches and PRs* (merge order, pushed, PR and base, CI, next action and who), *For the user* (only the person's actions, each with its link or command) and *Resume* (a ready-to-paste first message for the next session); the length limit is 100 lines (120 with data sections). `scripts/sessions.py handoffs` prints *Work in flight* and *For the user*, and reads table rows as items (header and placeholder rows skipped). Tests: 2 new (sessions).

## [0.95.2] - 2026-12-02

### Fixed

- `/ap-cross-check`: two runs of one repository at once no longer fail each other. One run's `git worktree prune` (and the removal of the shared folders) could take away what the other's `git worktree add` had just made (`.git/worktrees/<run>` before its `locked` file, or `.git/worktrees` itself), and that run ended `failed` with `could not open '.git/worktrees/<run>/locked'` or `not a git repository`, sometimes leaving its worktree folder behind; `test_two_runs_at_once_keep_apart` failed now and then for this reason (5 of 320 runs under 8 parallel loops). Worktrees are now added and removed under a lock file `cross-check-worktrees.lock` in the repository's Git folder (`fcntl.flock`, held by one run or thread at a time, waited for at most 300 s), and `remove_worktree` runs no `git worktree prune`: `git worktree remove --force` already drops a listed worktree whose folder is gone. Tests: 3 new (cross-check); the test passed 100 runs in a row, with 300 more runs of it under 12 parallel loops.

### Changed

- `/ap-parallel` and `/ap-one-by-one` keep a registered run current: the coordinator runs `scripts/run_progress.py task` at every state change of the run's tasks (started → `running`, a review fix → `fixup`, pushed or a pull request opened → `external`, merged → `done`, waiting → `blocked`), also after the run's waves, queue or walk ended and outside `--queue` (after a cross-check, a fixup, a merge), so the Fleet panel's Пускания block does not show stale states.
- `task-implementer` and the full task brief of `/ap-parallel --queue` (section 7.6): to wait for a process, wait on its PID or an output file; never `pgrep -f` or `pkill -f` with a pattern that also appears in the agent's own command, which matches itself and never ends.

## [0.95.1] - 2026-12-01

### Changed

- `test_lock` (in `/ap-parallel` §7.1 and §7.6 and the `reviewer`, `test-runner` and `task-implementer` prompts) is only for tests that use the shared database, port or service, never for tests on a line's own resource (`line_env`), a self-contained or disposable resource, or no shared resource. The lock always has an acquire timeout on a path every worktree shares, such as `flock -w 600 -E 75 "$(git rev-parse --git-common-dir)/<project>-tests.lock"`; exit 75 means the lock stayed busy for 10 minutes, and the agent reports `BLOCKED` ("lock busy for 10 min") instead of waiting forever. The queue mode records such a task as `blocked` (its edits saved as `patches/<ID>-blocked.patch`), starts it once more when its line has nothing else to run, and a second BLOCKED goes to the end page as failed. The `test_lock` default stays null.
- `config/parallel.json` (and `templates/parallel.json`): `wait_poll_minutes` 10 → 3, and the new `max_groups_per_wave` (default 3), read by the default mode only: how many groups of one wave run at once (it was a fixed 3). A project's own file is kept (REVIEW); a missing key takes the default.
- Fleet panel (fleet-board 0.9.1): a hook in panel mode waits for the panel's decision 300 s by default (`FLEET_WAIT_SECONDS`, was 3300; at most 330), and the hooks.json timeout of `PermissionRequest` and `PreToolUse` (`AskUserQuestion|ExitPlanMode`) is 360 s (was 3600). The hook does not wait at all when no Fleet pane is open: the mod of a session that shows the pane touches `~/.claude-fleet/pane-alive` every 20 s, and a file older than 60 s (or none) lets the session ask in its own dialog at once. A hook that cannot take its session's lock within 5 s gives up (exit 0, no answer) instead of hanging on a stuck holder.

### Fixed

- `/ap-cross-check`: a usage limit with a far reset no longer holds a run for hours. The new `max_limit_wait_seconds` in `config/cross-check.json` (default 7200, also when the key is absent; project-owned, so an upgrade marks the file REVIEW) bounds the waits of one agent run for usage limits in all; a limit that resets later fails the run with the reset time and `resume RUN` to run after it. Tests: 1 new (cross-check), 3 new (fleet-board hook), 1 new (mod).

## [0.95.0] - 2026-12-01

### Added

- `/ap-parallel --queue` starts what needs nothing from the user by itself. `autostart` (`clear-and-held` by default, `clear`, `off`): after every task end the next task of the line starts at once, and fixup tasks, prechecks and tasks whose wait ended start as soon as they may; `fill_slots` (default true) opens a new line in a free slot (`max_lines`, now 6 by default) for a task whose needs are met and whose write set and shared resources overlap no running line; each start is one line of output. Never started automatically: BLOCKED or EXTERNAL tasks, a push (other than `push: backup`), merge or pull request, a write on a shared environment such as staging, anything on production, a task overlapping a running line, a new scope. `autostart: off` asks as before.
- Review findings route themselves (`review_routing`, default true): blocking and fix-before-deploy findings become the next fixup task of the line (status `fixup`), the line's low findings one fixup task at its end, findings that need a decision end-of-run questions.
- `prechecks` (default empty): read-only checks of a few seconds, each an `agent` or a `command` with `timeout_seconds` (default 60) and a `note`, run right after a task's commit when the commit's files match its `paths` or the task's text or plan block names one of its `keywords`; GO or BLOCKED goes into the queue file and the task's note, and BLOCKED becomes a question. Never production; a shared environment only through a read-only role.
- Waiting tasks: `waits_for: {"branch", "event": "merged"}` in the queue file starts a task when another branch or pull request is merged, through the client's event mechanism, else a background watcher (`Monitor` or a background shell loop on `gh pr view`, every `wait_poll_minutes`, default 10); the user is never asked to poll.
- Per-line test resources, off by default: `line_setup`, `line_teardown` and `line_env` with the placeholders `{line}`, `{line_id}`, `{worktree}`, `{project}`, `{run}` give each line its own database or port; briefs pass the env to the task agent and the reviewer, `test_lock` may be null for the tests it isolates, and a line whose setup failed falls back to the shared resource under `test_lock` (the end page says so).
- Durable run folder: the queue file, briefs, the patches of the fails-on-old-code proofs, review and precheck reports and the end page live in `~/.claude-fleet/runs/<run>/` (`FLEET_HOME` moves it), not in a scratchpad or `/tmp`. `scripts/run_progress.py path --run ID` prints and creates it; `clean [--days N] [--stale-days M]` (run at the start of each queue run with `keep_days_done`, default 7, and `keep_days_stale`, default 30) removes the folders, with their JSON and lock files, of progress runs finished or idle that long, never a run whose lock is held or that changed in the last day, never a cross-check run; `finish [--keep-days N]` prints the folder and when it will be removed; `task --note N` keeps a short note per task. The Fleet panel skips the folders. 5 new tests (13).
- `task-implementer` saves its proof patch under the run folder the parent names and sets the parent's test environment on every test command; `reviewer` runs tests with it too.

### Changed

- `config/parallel.json` (and `templates/parallel.json`): `max_lines` 3 → 6 and the new keys `autostart`, `fill_slots`, `review_routing`, `line_setup`, `line_teardown`, `line_env`, `prechecks`, `wait_poll_minutes`, `keep_days_done`, `keep_days_stale`. A project's own file is kept by the upgrade (REVIEW); a key it lacks takes the command's default, and the pack test now checks a project's file only for the types of the keys it sets, not for every template key. The default mode (without `--queue`) is unchanged.

## [0.94.1] - 2026-12-01

### Security

- Codex in `/ap-cross-check` (and in `/ap-parallel` reviews, which run it) starts no MCP server any more. Its `codex exec` loaded the servers of `~/.codex/config.toml` and the built-in `codex_apps` server although the run is read-only, and MCP servers run outside Codex's sandbox (checked with Codex 0.172.0: `cua_repl`, `node_repl` and the `codex_apps` tools were offered). It now runs with `--ignore-user-config` and `-c features.apps=false`; the login still works, but other settings of that file (model, provider, profiles) no longer apply, and the run's model and effort come from `config/cross-check.json` as before. `-c mcp_servers={}` does not help: Codex merges it into the user's servers.

### Fixed

- `status.json` of a cross-check run keeps the start time of its process (`pid_started`), and `resume` and `clean` count a run as live only when the process with that pid started then. After a crash or a reboot another process could hold the pid, and the run could neither be resumed nor its worktree removed. A `status.json` without the field is judged by the pid as before. The copy for the Fleet panel in `~/.claude-fleet/runs/` carries `pid_started` too (an integer, the clock ticks of field 22 of `/proc/PID/stat`); the panel does not check it yet.

## [0.94.0] - 2026-12-01

### Added

- `scripts/run_progress.py` (stdlib only, copied into projects with the other scripts): `start`, `line`, `task`, `review`, `current` and `finish` keep one JSON file per `/ap-parallel` or `/ap-one-by-one` run in `~/.claude-fleet/runs/` (`FLEET_HOME` moves it), with a `kind` (`parallel`, `parallel-queue`, `one-by-one`) that tells it from a cross-check run. Each call takes a lock file per run and writes through a temporary file and a rename; a problem of its own is one line on stderr and exit 0, so it never stops a command; an unsubstituted `${...}` value counts as empty. 8 tests.
- `/ap-parallel` (both modes) and `/ap-one-by-one` call it on every status change when the script exists: the run's start with its total, each line or group, each task's status (queue mode: `held` for a done task of a held line, `fixup` for a review's fix), each review's start and end with its findings, the current item of the walk, and the end. Without the script they skip the calls and work as before.
- Fleet panel (fleet-board 0.9.0): a **Пускания** block at the top of the pane and in `/fleet text`, per run with emoji counts (📋 all, ✅ done, 🔄 running, ⏳ queued, ✋ waits for a person, ⏸️ held for cross-check, ❌ failed), reviews (🔍 now, ✅ done, ⚠️ with findings) and one row per line with its running task and time; for `/ap-one-by-one` the current item and the answers so far. The line above the prompt adds ` · parallel 17/31 🔄3 ✋2` and ` · one-by-one 5/12` while a run goes. A finished run shrinks to one line after 30 minutes and leaves after 4 hours; an unfinished one leaves 24 hours after its last change. Reviews are counted only from the commands' review calls, not from reviewer subagents, so none counts twice. Cross-check cards are unchanged. 2 new mod tests (32).

## [0.93.0] - 2026-12-01

### Added

- Subagent `task-implementer` (not readonly): implements ONE task the parent names as one commit in the worktree and branch the parent names. It reads the task, its plan and decisions; stops with `STATUS: NEEDS_DECISION` and changes nothing (its own edits reverted with `git checkout -- <files>`) when a user decision, another person, data or production access is needed; makes the smallest change; proves that new tests fail on the old code with a patch file, `git checkout` and `git apply`, never `git stash`; takes `test_lock`, `checks` and `constraints` from `config/parallel.json` and the parent; updates docs in the same commit per the project's rules; commits with the hooks on and the parent's trailer lines; never pushes; and ends with a compact report (STATUS, SHA, files, tests and proof, checks, decisions followed, open items).
- `/ap-parallel --queue` section 7.6 has a short brief for `task-implementer` (task, acceptance, plan and decisions, worktree, branch, held, test lock, checks, constraints, trailer lines); the full brief stays for clients and projects without that agent, and section 7.5 picks between them.

### Changed

- Every shipped subagent's description is a "use when / not for" line, so a client delegates to the right one.
- reviewer: reviews the commit (`git show`) or range (`git diff A..B`) the parent names and compares it with a named task or plan; ranks findings blocking / fix before deploy / low and says "no blocking findings" when none is; checks that each new test would fail if the change were reverted or done wrongly and says when one passes for the wrong reason; lists the read-only commands it may run (tests only when the parent allows, never against a shared database unless allowed); ends with the files it read.
- docs-sync: takes a commit or range from the parent (default: the uncommitted diff) and checks it against the project's documentation rules wherever they are (AGENTS.md, `.agents/rules`, a changelog or changes file and product-documentation drafts those rules name).
- test-runner: its description says when to use it rather than a project's check runner (it diagnoses and proposes fixes; a check runner only reports); it puts `test_lock` from `config/parallel.json`, or the prefix the parent names, before every test command and never uses `git stash`.
- `config/agent-pack.json` is project-owned, so an upgrade does not change a project's agents: it shows the file as REVIEW, and the project merges the new descriptions, prompts and `task-implementer` by hand, then runs `python3 scripts/sync_agents.py`. Until then `/ap-parallel --queue` uses the full brief.

## [0.92.1] - 2026-12-01

### Fixed

- Fleet keys (fleet-board 0.8.1): `a` / `d` remember the request they asked about, not only the session. `y` / `n` show only while that same request is still open and can be decided, and `y` looks it up again by its id before sending (still a permission request, panel mode on, not decided yet), else sends nothing and says so in a toast. A request that changed between `a` and `y` (R1 `git status` → R2 `rm -rf build`) is never approved unseen, and a later `y` never overwrites a decision already sent. The question names the session and its action: `Одобри за <session>: <action>?`.
- Fleet collisions: the decision file's `git diff -U0` runs with `--no-color --no-ext-diff --no-textconv` and `--name-status` with `--no-ext-diff`, so `color.ui=always`, `diff.external` or a textconv driver no longer hide a new decision number. A rename or copy counts its old and new path, in `git diff --name-status` and in `git status`. A worktree with no merge base with the base branch (not fetched here) shows `без база` on its git line.
- Fleet without `/proc` (macOS): Claude Code's session records only add their state to sessions `claude agents` lists, so a crashed session's record no longer makes a ghost card, and the list is read on every poll there.
- Fleet: a record's `idle` / `busy` no longer hides a background session's job state (`blocked`, done, failed); for a background session it applies only when the list says `busy` or `idle` too.
- `FLEET_GIT=off` after a scan clears the git lines and collisions it left. The poll starts a due git scan without waiting for it.
- docs/fleet-board.md: the myapp rule's `decision_pattern` is `^## D-(\\d+)` (myapp decisions are `## D-NNN` headings); each session with the plugin runs its own git scan, so the cost grows with the number of sessions.

## [0.92.0] - 2026-12-01

### Added

- The Fleet panel reads Claude Code's own session records (`~/.claude/sessions/PID.json`, under `CLAUDE_CONFIG_DIR` when set): a session that waits for a permission prompt, an answer or a dialog shows `◐ чака ТЕБ` even without the plugin's hook (`Иска: разрешение` or `Чака в самата сесия: …`), a hook's own request still wins, and a live session the `claude agents` list lacks gets a card. Records of an unknown shape, of a process that is gone, or of a reused pid (`procStart` against `/proc/PID/stat`) are left out. The format is undocumented: without the folder the panel works as before (plugin 0.8.0).
- Each Fleet card shows its worktree's git line, also in `/fleet text`: `⎇ branch · N некомитнати · ↑A ↓B · PR #N ✓ CI` (`няма PR`; the PR part only with `gh` and a GitHub remote, kept 3 minutes per branch), from read-only git calls every 90 s, written apart from the cards so they never wait for git (plugin 0.8.0).
- Collision warnings between worktrees of one repository with live sessions: the same path changed in two of them since the merge base with the base branch (or uncommitted), and with a rule in `~/.claude-fleet/collisions.json` the same new decision number (`decision_file`, `decision_pattern`) or two new Alembic revisions on one `down_revision` (`alembic_versions`). `⚠ сблъсък: … и в <session> (<worktree>)` on both cards (3 lines and `+N`), `⚠ N сблъсъка` in the summary, the `Fleet:` line and `/fleet text`. Each git call is time-boxed (5 s, `gh` 10 s), a failing repository is skipped, and `FLEET_GIT=off` turns the scan off (plugin 0.8.0).
- Keys in the Fleet pane (after ctrl+x tab): `1`–`9` pick a card that waits for you (again: open it), `o` opens the picked card, `a` / `d` ask `Одобри?` / `Откажи без указание?` for its permission request in panel mode and only `y` sends it (`n` drops it); a footer line lists them (plugin 0.8.0).

### Changed

- `claude agents --json` runs every 30 s instead of every 5 s while Claude Code's session records can be read; between calls its kept list stands in, without interactive sessions whose process ended. Without the records it runs on every poll as before, and a failed call still keeps the last good board (plugin 0.8.0).

### Fixed

- `scripts/test_bootstrap.py` required a project's `config/parallel.json` to equal `templates/parallel.json`, so it failed in every project that customised its project-owned copy (seen when myapp took 0.91.0). It now compares them only in the pack itself (no `config/agent-pack.lock.json`); in a project the copy must parse and keep the template's keys.

## [0.91.0] - 2026-12-01

### Added

- `/ap-parallel --queue <source>` (Codex `$ap-parallel --queue <source>`): a queue mode for a long task list. Each task is classified CLEAR, RISKY (by `risky.paths` globs and `risky.keywords`), BLOCKED or EXTERNAL; CLEAR tasks run unattended in lines (one worktree and branch per line, one background subagent and one commit per task, a reviewer subagent per commit, blocking findings fixed as follow-up commits), RISKY tasks the same way on held branches that are never pushed, and questions are asked in one place at the end (a task agent returns `STATUS: NEEDS_DECISION` and changes nothing). The session keeps a queue file in its scratchpad and ends with one page: commits per line, compare links, held branches with their cross-check lines, all questions. The per-task brief template is in the command. Without `--queue` the command works as before. Shared commands stay explicit-only (`disable-model-invocation: true`) and the pack has no per-command switch, so the model only proposes the queue mode in one line and the user types the command.
- `config/parallel.json` (project-owned; pack defaults in `templates/parallel.json`, copied when absent, also by an upgrade): `risky`, `max_lines` (3), `review_each_task` (true), `push` (`hold`; `backup` pushes the clear branch as a backup), `pr_base`, `worktrees_dir`, `test_lock` (a command prefix such as `flock /tmp/<project>-tests.lock` for every test command), `checks`, `constraints`, `cross_check_command` (`/ap-cross-check --ref {branch}`). Without the file the defaults apply.

## [0.90.0] - 2026-12-01

### Added

- A running subagent's row on its session's Fleet card shows its current step: `● Line A: optimizer P-5   Bash: pytest …   · 18 мин`, cut to the card's width (the step gives way first), also in `/fleet text`. The session's mod takes it from the subagent loop's `tool.call` (its `agentId`), masks secrets as for any step, and writes it to `~/.claude-fleet/subagents/SESSION.json` (`lastStep`, `lastStepAt`) at most every 2.5 s per subagent; a held-back step goes out with the next write or the 5 s poll (plugin 0.7.0).
- The `Fleet:` line above the prompt ends with `· subagents 3● 1◐`: running subagents and those waiting for a decision, over all sessions it counts (hidden cards left out); a zero part is left out, and the whole part when both are zero (plugin 0.7.0).
- Optional notification when one of the session's subagents finishes or reports `NEEDS_DECISION`: the plugin option `subagentNotify` (`/config`: `off`, the default, `toast` or `push`), or `FLEET_SUBAGENT_NOTIFY` in the session's environment, which wins. `toast` shows a line in that session; `push` raises a notification through the person's notification channel (`$.ui.notify`) and falls back to a toast where none was sent. Only the session that spawned the subagent notifies (plugin 0.7.0).

### Changed

- A card's subagents are listed running first, then those waiting for a decision, then the last 3 finished ones, with `+N готови` for the rest (was: waiting first, every finished one) (plugin 0.7.0).

## [0.89.0] - 2026-12-01

### Added

- Fleet cards show a session whose turn ended on an API error (the `StopFailure` hook): `⏸ usage limit до HH:MM` (the time when the error text gives one), `✗ logged out` or `✗ API грешка`, with a `Грешка:` line, ranked with the failed ones; a new prompt or tool call clears it (plugin 0.6.0).
- A session's card, in every session's panel and in `/fleet text`, lists its subagents: `Subagents: N работят · M готови` and one line each (`● … · 12 мин`, `✓ … · готов преди 9 мин`, `◐ … · чака решение` for a report with `NEEDS_DECISION` or `STATUS: NEEDS_DECISION` at the start of a line). The session's mod records them from `agent.spawn` and `agent.report` in `~/.claude-fleet/subagents/SESSION.json` (the last 20, a finished one for 3 hours; only for a session with a state file, and a record left without one is removed after 30 minutes); read only, no buttons (plugin 0.6.0).

### Changed

- A tool call no longer starts a `python3 fleet_state.py` process (about 35 ms each, of which 19 ms interpreter start): the mod writes the step from its `tool.call` hook into the same state file, at the version it read (`ifVersion`), so a change of the hook in between is read again; a subagent's or fork's call only adds its step, leaving the main conversation's wait, request and error alone, and the hook reads a half-written file again before it gives up. The command hooks stay for the session's start, prompts, notifications, stops, permission requests, questions, plans and its end. A session in which the mod does not load (for example `--bare`, or mods turned off) gets no tool steps (plugin 0.6.0).
- One Fleet refresh at a time: the poll skips a tick while `claude agents --json` still runs, and a refresh asked for meanwhile runs once after it, so an older read never replaces a newer one (plugin 0.6.0).

### Fixed

- A failed `claude agents --json` or refresh emptied the Fleet board, so the panel and the `Fleet:` line could show nobody waiting. The board now keeps the last good cards and says `остаряло от HH:MM · <error>` in the panel, the `Fleet:` line and `/fleet text` until a read succeeds (plugin 0.6.0).

### Security

- Text that looks like a secret (`Authorization:` values, `Bearer` and `Basic` credentials with a digit, passwords in URLs, after `curl -u user:` and attached to mysql's `-p`, `password=`, `token=`, `secret=`, `api_key=` style values and `--password`-style flags, `ghp_`, `github_pat_`, `glpat-`, `sk-`, `xox…-` and `AKIA` keys, long base64-like values with a digit after `=` but not paths) is masked as `***` before a step, prompt, request or question reaches the Fleet state files, in `fleet_state.py` and in the mod alike (plugin 0.6.0).

## [0.88.4] - 2026-12-01

### Added

- Fleet cards get **Копирай командата** (the `cd 'FOLDER' && claude attach ID` or `claude --resume SESSION_ID` line on the clipboard) and, in the terminal, **Отвори ↗**, which opens that conversation in a new tmux window, Ghostty window on Linux or Terminal on macOS; on lost, ended and blocked cards and under `⋯` (plugin 0.5.4).

### Changed

- A lost card names the job folder under `CLAUDE_CONFIG_DIR` when it is set (plugin 0.5.4).

### Removed

- The temporary diagnostic last line of the `/fleet` text panel (`клиент: … · панел: …`) from 0.88.2 (plugin 0.5.4).

## [0.88.3] - 2026-12-01

### Fixed

- The Fleet panel's **Скрий** did nothing, and no card showed what the session hook records (last step, waiting reason, last activity): the plugin took `HOME` and `FLEET_PANEL_AUTO` from `$.process.hookEnv()`, which carries only the `CLAUDE_*` variables, so its folder became `/.claude-fleet`, where reads found nothing and the write of `hidden.json` failed. It now reads them with `$.env.get`; the tests mock `env.get`, so they no longer hide this (plugin 0.5.3).

### Changed

- Fleet cards are ordered by last activity, newest first; cards waiting for the person stay on top, longest wait first. A session without a hook record counts from its start. The text panel uses the same order (plugin 0.5.3).

## [0.88.2] - 2026-12-01

### Fixed

- `/fleet` typed through Remote Control always answered with the Fleet panel as text, even where the client placed the pane: it now opens the pane and, when it is placed, answers only `Fleet panel opened.`; the text panel stays for a client that places no pane and for `/fleet text` (plugin 0.5.2).
- The Fleet panel opened by itself only for the `desktop` surface, so a remote client attaching under another name never got it. It now also opens for any remote client that reports a docking layout (`viewport.isFullscreen` true at `session.attach` or on its first draw of the `Fleet:` line), and still never unasked where it would be inline over the conversation (the mobile app reports false; a client that does not say is left alone). `FLEET_PANEL_AUTO=off` and the closed-by-the-person rule hold (plugin 0.5.2).

### Changed

- The text panel gives each request what its card gives: what was already sent, `Реши в самата сесия` (with `claude attach ID` for a background session) outside panel mode, and in panel mode `Искане ID:` with the ready `/fleet-answer ID <отговор>` or `/fleet-deny ID [указание]` (plugin 0.5.2).
- Temporary diagnostic: the text panel's last line says who asked, the session's surfaces and whether the pane was placed, with the reason when not (`клиент: bridge (terminal, mobile) · панел: не (…)`), to learn what a Remote Control client reports; it will be removed once that is known (plugin 0.5.2).

## [0.88.1] - 2026-12-01

### Fixed

- The Fleet panel's **Спри агента**, **Рестартирай** and **Виж лога** gave `No session matching …`: they passed `claude stop`, `respawn` and `logs` the full session id, while the CLI takes the short `id` that `claude agents --json` lists. They, and the `claude attach` texts, now use that short id (plugin 0.5.1).
- A background session started before the machine's last boot showed as waiting for the person forever: its process is gone, but `claude agents` keeps listing it from its job record with its last state (often `blocked`). On Linux, where `/proc/stat` gives the boot time, such a session is now `✗ изгубена`, sorted last, without stop, respawn or log, and its card says to open the conversation with `claude attach ID` or remove `~/.claude/jobs/ID` by hand; elsewhere nothing changes (plugin 0.5.1).

## [0.88.0] - 2026-12-01

### Added

- The Fleet panel opens by itself in Claude Code Desktop, beside the conversation, when the app attaches to a session or a session starts with it attached; not when it is already open, not again in a session where the person closed it (`/fleet` opens it and clears that), and not with `FLEET_PANEL_AUTO=off` (plugin 0.5.0).

## [0.87.0] - 2026-12-01

### Added

- `/fleet` answers with the Fleet panel as text when it came through Remote Control, with `/fleet text`, or when no client places the panel: Claude Code Desktop shows a Remote Control session without its plugin panels. The text lists each session with its state and times, what it asks (command and reason, a question with its options, a plan, a blocked agent's `claude attach`) and the `/fleet-deny` or `/fleet-answer` line in panel mode; it is shown to the person and kept out of the model's requests (plugin 0.4.0).

## [0.86.3] - 2026-12-01

### Fixed

- The Fleet panel's cards ran together in clients that do not draw borders (seen in a session under Remote Control): outside the terminal and Claude Code Desktop a coloured rule now opens each card, and the panel's last line names the client (`клиент: …`). docs/fleet-board.md says that such a client has no `Fleet:` line and opens the panel with `/fleet` (plugin 0.3.1).

## [0.86.2] - 2026-12-01

### Fixed

- The fleet-board row of AGENTS.md, the template for new projects, named plugins/fleet-board/ and docs/fleet-board.md as if they were in the project; it now says the plugin comes from the pack and links its page in the pack's repository. Existing projects see AGENTS.md under REVIEW and can take the row by hand.

## [0.86.1] - 2026-12-01

### Fixed

- docs/cross-check.md links the Fleet panel's page in the pack's repository: projects do not get docs/fleet-board.md, so the relative link was dead there.
- `test_cross_check.py` deletes its stand-in Fleet folder in the temporary directory when the tests end; every run left an empty one behind.

## [0.86.0] - 2026-12-01

### Added

- The Fleet panel can hide a card (**Скрий**; plugin 0.3.0): not one that waits for the person, and a hidden card comes back when its session asks something or is active again. **Покажи скритите** lists them. The list is `~/.claude-fleet/hidden.json`, shared by the panel in every session. The card menu's close button is now **⋯ свий**, so it is not taken for hiding.

## [0.85.1] - 2026-12-01

### Fixed

- The fleet-board hook's tests moved from `scripts/` to `plugins/fleet-board/scripts/`, next to the script they test. In `scripts/` an upgrade copied them into projects, which do not get `plugins/`, so the project's tests failed on the missing module. CI and `local_ci.py` run them as their own step, and ruff checks `plugins/` too.

## [0.85.0] - 2026-11-30

### Added

- The fleet-board Claude Code plugin in `plugins/fleet-board/` with its marketplace in `plugins/.claude-plugin/` (installed once per user, not copied into projects): a side panel (`/fleet`, and a `Fleet:` line above the prompt) with every Claude Code session on the machine from `claude agents --json`, and from its own hook (`scripts/fleet_state.py`) each session's project, last activity and steps and what it waits for, the command or the question, and since when; stuck and failed sessions; and the Codex and Antigravity runs of cross-check. A session switched to panel mode takes the person's decision from the panel: approve, deny with or without an instruction, skip the task, pause, answer a question (with where to record the answer) or let the agent decide; without a decision in `FLEET_WAIT_SECONDS` it asks in its own dialog. Background sessions can be stopped, restarted and their log read from the panel. Details and the limits of who may decide: docs/fleet-board.md.
- `cross_check.py` copies a run's state to `~/.claude-fleet/runs/` on every status write, for the panel (`FLEET_HOME` moves the folder; a failure never stops the run).

## [0.84.0] - 2026-11-29

### Added

- `/ap-cross-check` has a fallback second agent: `fallback` in `config/cross-check.json` (`codex` or `antigravity`, other than `second`; `null` in the template, so existing projects keep waiting) or `--fallback codex|antigravity|none` on `start` and `check`. When the second agent hits its usage limit and the fallback's client is ready, the fallback reruns that round at once and keeps the second role to the end of the run, `resume` included; a fallback that hits its limit too waits as before. Result files are named by the agent that wrote them, the cross rounds and the summary find the second role's previous answer whoever wrote it, and the fallback keeps the replaced agent's IDs and numbers its own with its own prefix. `status.json` keeps `fallback` and `switch` (from, to, round, why); `status` and the end-of-run tables show both agents' rows and a `fallback:` line. `check` names the fallback and whether it is ready; with the second agent's client missing and the fallback's ready, `start` uses the fallback from round 0.

### Changed

- `/ap-parallel` asks for a second-agent review instead of a Codex review: `cross_check.py start --rounds 0` with the configured second agent and its fallback, reading the result of whichever agent answered.

### Fixed

- A Codex usage limit was taken for a login error, so the run failed instead of waiting (2026-11-29): the whole `--json` stdout was searched for login errors, and a line numbered 401 in the agent's own command output matched `\b401\b`. Codex runs are now classified from its `error` and `turn.failed` events (the end of the stream without them).

## [0.83.0] - 2026-11-27

### Changed

- `ap-handoff` tells the system from the data: after work with data in a shared environment (database, server files, external service), every item of Done, Decisions, Open and Unverified is marked `[system]` or `[data]`, `## Data changes` lists each write (time, environment, who, approval, backup, verification) and `## Data state` what a next session must check again. The section names that `ap-whats-left` reads are unchanged, and a session without such work writes the same handoff as before.

## [0.82.0] - 2026-11-25

### Added

- Google Antigravity (the `agy` CLI from 1.5.17): sync generates .agents/agents/NAME.md and .agents/mcp_config.json, check_clients.py probes it, doctor.py reports it, and the documentation names it. An MCP server goes to .agents/mcp_config.json only with `"antigravity": true`, because agy starts every server there, trusted project or not; one whose headers refer to environment variables is left out, with a warning. Results and limits: docs/shared-agent-context.md, section Antigravity.
- /ap-cross-check: the second agent is Codex or Antigravity, by `second` in config/cross-check.json (absent: Codex) or `--second`; `--antigravity-effort`. Antigravity starts outside the worktree with `read_file` only; docs/cross-check.md says what it cannot do. ap-parallel's Codex review asks for `--second codex`. An existing project adds the `antigravity` section from templates/cross-check.json by hand to use it. `check`, `start` and `resume` refuse an agy below 1.5.17; `status.json` keeps its versions.
- `doctor.py` warns about an agy below 1.5.17, an OpenCode below 2.3.2 and a `.agents/hooks.json`.
- Sync refuses `trigger` in an alwaysApply rule.

### Fixed

- `bootstrap.py --upgrade --preview` reports an existing file at the path of a generated MCP or agent file that the project's state does not list; before, only the apply found it and undid itself.
- `cross_check.py start --with-changes` no longer writes a corrupt patch when the diff ends with an empty context line, and a patch that does not apply leaves no worktree.

### Changed

- docs/agent-memory/CONTRACT.md: adding a Checked entry drops the older ones that only record that the note still holds; decisions and facts the repository does not show stay.

## [0.81.0] - 2026-11-25

### Removed

- The task workflow: its scripts, tests, templates, configuration, documentation, the commands task-intake, task-status and task-analyze, and `--task-workflow` of bootstrap (frozen since 2026-11-17; the last commit with it is tagged `task-workflow-last`). /ap-cross-check stays; scripts/agent_runners.py keeps only what it uses. An upgrade of a project whose lock records the workflow needs `--no-task-workflow`; it deletes the unchanged files, stops on edited ones, and leaves config/task-workflow.json, which you delete (doctor names it). If config/agent-pack.json registers scripts/task_mcp.py as an MCP server, remove that entry too, and the task workflow row of your AGENTS.md. An installed post-commit hook of the workflow does nothing without scripts/task_workflow.py; delete it too. scripts/check_clients.py `readiness` no longer reports flags.
- ap-whats-left no longer lists open tasks.

## [0.80.0] - 2026-11-25

### Added

- `scripts/sessions.py` show and search print the questions, options and answers of Claude Code's AskUserQuestion, masked like messages. Claude Code may store the text before a tool call only as a short summary in a thinking block, which the reader drops, so without them a walk could not be recovered after compaction.

### Changed

- ap-one-by-one, after a cross-check: the question stands on its own and each option says what follows from it, because the description above it may be hidden or shown as a summary; What names the system, the impact and what happens if the item waits; Work begins with the proposal and a reasoned recommendation and has one "done when"; small, waiting and likely closed items take two or three lines; options may join a variant and its timing ("A, queue"); an item with separately decidable parts is split before numbering; a queued item gets an entry (item, variant and bounds, "done when", blocker) that the snapshot, the end list and the handoff carry; a snapshot holds the text of every item and resumes with the same IDs; the handoff marks each Open item "queued" or "skipped: not now"; the end offers the queue to ap-parallel, after the handoff when dropped or closed-per-user items must be recorded.
- ap-parallel takes only the queued items of an ap-one-by-one snapshot, end list or handoff, and keeps items that wait on something outside the run out of the waves.
- ap-one-by-one ends with a question how to go on instead of a next step in prose: two to four options that fit the state, each with a description, exactly one recommended with its reason; it asks again after each chosen step while something is left.
- OpenCode 2.3.2 or newer is required: sync generates the native 2.x format (opencode.json with `commands`, an ordered `permissions` list and `mcp.servers`; agents with `permissions` and the `shell` action). `clients.opencode` takes `permissions` as a list of rules and refuses the 1.x names `command` and `permission`. After an upgrade the next sync rewrites opencode.json and .opencode/agents.

### Removed

- OpenCode 1.x support: `scripts/sessions.py` reads only session_v2 and session_message (a 1.x database is reported as unreadable), and `scripts/check_clients.py` fails a version below 2.3.2.

### Security

- A readonly OpenCode subagent (reviewer, explorer, docs-sync) could write files with a redirection or `git diff --output`, and run any command with `fd -x`, without asking (OpenCode 2.3.2, tested 2026-11-25; `&&`, `;` and pipes were split and asked). `rg` and `fd` leave its allow list, since OpenCode has its own grep and glob tools, and `>` and `--output` ask.

## [0.79.1] - 2026-11-24

### Fixed

- docs/shared-agent-context.md linked to docs/task-workflow.md three times, a file a project installed with `--no-task-workflow` does not have, so a link checker failed there (found by `make check-docs` in self-hosted-infrastructure). The references are plain paths now.

## [0.79.0] - 2026-11-24

### Changed

- Cross-check no longer belongs to the task workflow: `scripts/cross_check.py`, `scripts/agent_runners.py` with the `task_spec.py` and `task_result.py` it imports, `templates/cross-check/*`, `templates/cross-check.json` and `config/cross-check.json` are installed with or without it, so a project installed or upgraded with `--no-task-workflow` keeps `/ap-cross-check` in rounds and ap-parallel's Codex reviews. Its reference moved from docs/task-workflow.md to the new docs/cross-check.md. No workflow code changed; the fresh-install default is unchanged. Found by the cross-check reports/cross-check/2026-11-24-0443-workflow-retire-plan.

### Fixed

- Always-on rules loaded twice in Claude Code when CLAUDE.md named `@AGENTS.md` inside a sentence. Claude Code imports an @path anywhere outside code blocks and spans, but sync counted only a line that was exactly `@AGENTS.md`, so it also linked the always-on rules into .claude/rules (about 5.9k characters per request in the pack). Sync now detects the import the way Claude Code reads it. The pack's CLAUDE.md, the template that bootstrap installs, puts the name in backticks, so it no longer imports AGENTS.md. Projects installed from it load the rules once after the upgrade: through AGENTS.md as they are, or through the links if their CLAUDE.md gets the same backticks. Codex and OpenCode are unchanged.
- `bootstrap.py --upgrade` from a pack copy without the task workflow silently deleted the unchanged workflow files of a project whose lock had it and recorded `task_workflow: false`; it now refuses and names `--no-task-workflow`.
- `doctor.py` crashed with `ModuleNotFoundError` in a project switched with `--upgrade --no-task-workflow`, because the upgrade keeps the project-owned config/task-workflow.json; it now reports that config as unused, or FAIL when it still says `enabled: true`.
- `scripts/benchmark.py`, its templates and `test_benchmark.py`, `test_free_routing.py` and `test_support.py` were installed without the task workflow and failed on import there; they now belong to it.

## [0.78.0] - 2026-11-21

### Changed

- Cross-check runs Claude Code at effort `medium` by default, like Codex (templates/cross-check.json; was `high`). config/cross-check.json is project-owned, so an upgrade keeps a project's effort; set `claude.effort` there by hand.

## [0.77.0] - 2026-11-20

### Added

- Parallel sessions in one project (agent-memory rule, point 7): each session in its own worktree, the main checkout for one; numbered entries in shared files (decision numbers, migration heads) checked against the integration branch before a merge; writes to a shared environment from one session at a time, the one the person names.
- ap-handoff fetches and reads the day's handoffs of other sessions before writing, so it does not list as open what they closed.

## [0.76.0] - 2026-11-20

### Changed

- Cross-check writes its files in English: the agents' round results and `final-result.md` follow `language` in config/cross-check.json, and null now means English instead of the task's language. /ap-cross-check talks to the person, and shows the plan to approve, in the person's language.
- Several cross-check runs can go at once, from one session or several: a run's folder is made with its name, so two runs started in the same minute no longer collide; status.json keeps the `pid` of the process that runs it; `resume` refuses a run whose process still lives, `clean` leaves its worktree, and `status` without RUN names the other live runs. The command always passes the run name `start` printed, and before `--with-changes` names the changed files, which may be another session's work.

## [0.75.0] - 2026-11-20

### Fixed

- `scripts/sessions.py handoffs` kept only the last of two sections with one name (a handoff edited later, such as 2026-10-26-session-sync-phase-1-handoff.md with two Open sections), split a nested bullet into its own item, and ordered handoffs of one date by file name. It now joins repeated sections, keeps nested bullets in their parent item, and orders handoffs of one date by the commit that added them (uncommitted ones last), so ap-whats-left's "later handoff" holds.

## [0.74.0] - 2026-11-20

### Added

- Cross-check: `max_budget_usd` in config/cross-check.json (null by default) caps each round of Claude Code with `--max-budget-usd`; a round over it fails the run with a message naming the setting, and `resume` reads the current value. `check` and /ap-cross-check warn when Claude Code's sign-in (`loginExpiresAt`, Claude Code 2.1.318) ends before a run could end.

### Changed

- ap-handoff asks for one task per Open bullet that can be closed on its own, with task IDs or issue keys kept in its text. The commit message rule of docs-sync-before-push says that trailers and co-author lines form one final block without an empty line: in 348e921 an empty line before `Co-Authored-By:` hid `Handoff:` from Git. From the cross-check reports/cross-check/2026-11-20-1304-handoff-item-ids, which put persistent item IDs off until these are done; a measurement of ap-whats-left on this repository's 107 handoff items then found no error that IDs would prevent, so there are none (docs/agent-memory/session-handoffs.md).
- Cross-check gives Claude Code only Read, Glob and Grep (`--tools`) and no MCP servers (`--strict-mcp-config`); before, it saw every tool and the account's MCP connectors and was only refused the rest. Codex's `cache_write_input_tokens` (Codex 0.171) is counted as cache write in the token line, and no longer as input.
- The example Codex model in docs/task-workflow.md and in a config error message is gpt-6.2-sol.
- templates/task-container/Dockerfile pins Claude Code 2.1.329 (was 2.1.312), Codex 0.171.0 (was 0.154.0) and OpenCode 2.3.2 (was 2.2.0, with the digests of its release archives). The image builds and reports these versions.

## [0.73.0] - 2026-11-19

### Added

- The check-agent-memory commit hook runs `scripts/check_memory.py --staged`: besides the memory check it reads the added lines of the staged diff and refuses a private key or a known token shape (`ghp_`, `sk-`, `AKIA`, `glpat-` and the other prefixes of scripts/redact.py, which now names them `PRIVATE_KEY` and `KNOWN_TOKEN`). The key=value shape that the memory check also refuses is left out, because it matches ordinary code (`token = marker[1]`). A line with `allow-secret` or a `<placeholder>` is skipped; committed lines are not read. Bootstrap and doctor list an existing check-agent-memory hook without `--staged` under MANUAL MERGE. Idea from the LifeOS comparison (its leak scan before publishing).
- karpathy-guidelines (rule and skill): an unanswered question is not agreement (go on only with a reversible default and keep it open; in a handoff under Open, not Decisions), and when the same error survives two fixes, diagnose from scratch instead of a third fix in the same direction. Both from the LifeOS comparison.

### Security

- `scripts/agent_guard.py`, the PreToolUse guard of the task workflow's Claude Code runs, checked only the first command of a line, so `cd x && git push`, `true; git reset --hard` or `ls | git push` passed. It now checks every command of a compound line, split at `;`, `&`, `|`, `&&`, `||`, newlines and parentheses outside quotes; strings run by `bash -c` or `eval`, a `VAR=value` prefix and wrappers such as `env` stay outside it. Found by the LifeOS comparison.

### Fixed

- The approved note task-workflow-trust-boundary said that OpenCode only reviews; it may implement too, under permission rules that are not a sandbox (T1).
- docs/shared-agent-context.md said that the GitHub workflow copied into projects runs on Linux and macOS; it runs on Linux only, and macOS is not used for now (T3).
- docs/shared-agent-context.md said that `sync_agents.py --check` writes nothing; it writes nothing in the project but takes a lock file in the temp directory (T4).

## [0.72.0] - 2026-11-19

### Changed

- ap-parallel, after a cross-check: each item gets a risk, and at the approval the session proposes which risky groups Codex reviews; the user picks them (AskUserQuestion with multiSelect in Claude Code), and the whole wave after the merge can be picked too. A picked review runs `scripts/cross_check.py start --ref <branch> --rounds 0` before the merge question without the Final step, counts only when the run ended `done`, and shows in a new `review` column of the board. The approval explains every item in plain words (what, why, files, needs, what can go wrong, checks), and every question to the user, from a worker or before a merge, stands on its own with context, the options and their consequences, and a recommendation; worker questions gain Context and Options fields. Codex stays a reviewer, not a worker.

## [0.71.1] - 2026-11-19

### Changed

- Cross-check runs Codex on `gpt-6.2-sol` (was `gpt-6.1-sol`) in templates/cross-check.json and the pack's own config/cross-check.json; effort stays `medium`. Other projects keep their project-owned config/cross-check.json until they change it.

## [0.71.0] - 2026-11-18

### Added

- Shared command ap-parallel, after a cross-check. It splits a numbered plan into waves of groups that share no write set, resource or dependency, and asks for one approval. In Claude Code it then runs each group in a named background subagent with `isolation: "worktree"` (at most 3 at a time), with a brief of what to do and why. Blocking questions go through SendMessage, tagged by question, group and task. The session keeps one board of status and questions, rereads each diff, reruns the checks and merges only after the user's yes; it never pushes. Preflight needs a clean tracked tree and `worktree.baseRef: "head"`. One uniform mass change is pointed to Claude Code's `/batch`. Codex and OpenCode run the groups one after another. A pilot with three workers and one question (2026-11-18) passed. It added two rules: the board takes each branch name from the worker's report, because Claude Code names worktree branches `worktree-agent-<id>`; and a worker waiting on its own background work has not ended.
- `.gitignore` ignores `.claude/worktrees/`, where Claude Code keeps subagent and background-session worktrees with changes. Bootstrap and doctor report a project whose `.gitignore` lacks it.

### Changed

- ap-one-by-one, after a cross-check of the command: Claude Code asks with four options (do now, queue, skip, already closed) and takes discuss, reorder, pause and batch decisions as free text; items keep stable IDs and the progress line names them; a list lost to compaction is recovered with `sessions.py show`; Now names blocking prerequisites; a large or risky do now shows a plan and waits for a yes; a failed check leaves the item open; skip means "not now" and the end asks which skipped items to drop; already closed without a trace is recorded as closed per user; pause prints a snapshot that resumes the walk; the offered handoff records "Dropped:" and "Closed per user:" items under Decisions.
- ap-whats-left closes an item that a later handoff's Decisions drops or records as closed per user, reads those Decisions in every later handoff (not only the topic's), and lists dropped items and the closed-per-user items still to verify.
- `scripts/sessions.py handoffs` also prints each handoff's Decisions.

### Fixed

- docs/shared-agent-context.md and docs/task-workflow.md still named /whats-left after the 0.69.0 rename.

## [0.70.1] - 2026-11-18

### Added

- scripts/check_memory.py warns when an approved note's newest Validation date is earlier than Updated: its content changed after its last validation (docs/agent-memory/CONTRACT.md). A Validation entry dated on Updated stops it. Found by the OKF cross-check.

## [0.70.0] - 2026-11-18

### Added

- Always-on rule repository-language: code, comments, docs, commit messages, rules, skills, handoffs, memory notes and the wiki are written in English whatever language the conversation uses; quoted UI, user or source text stays as it is.

## [0.69.1] - 2026-11-18

### Fixed

- The always-on agent-memory rule names the renamed ap-handoff command (it still said `handoff`).

## [0.69.0] - 2026-11-18

### Added

- Shared command ap-one-by-one (Claude /ap-one-by-one, Codex $ap-one-by-one): walks through a list of open items one at a time, from an earlier answer in the session, from handoffs through ap-whats-left, a file or pasted text; for each item it explains what, the current state and the work, and asks do now, queue, skip, already closed or discuss.

### Changed

- The shared commands handoff, whats-left and cross-check are renamed ap-handoff, ap-whats-left and ap-cross-check, so the pack's commands stand apart from those of clients, plugins and other skills. The task-* commands keep their names (the task workflow is frozen). An upgrade deletes the old command files and sync removes their generated skills; a project's own AGENTS.md and docs keep the old names until merged by hand.

## [0.68.0] - 2026-11-17

### Changed

- An attempt a person starts with a note or with merge request feedback (reopen) starts a new round of automatic corrections: when it fails, the task gets `implement.max_corrections` corrections again instead of being blocked at once, and `no_progress` compares only attempts of that round. That is what docs/task-workflow.md already promised; the code had counted every attempt. `answer` and `retry` still count. Each note can lead to up to `max_corrections` more paid runs; `budget` still stops them.

## [0.67.2] - 2026-11-17

### Fixed

- scripts/test_local_ci.py no longer expects ruff.toml in the repository it runs in: only the pack has one, so it failed in every project.

## [0.67.1] - 2026-11-17

### Fixed

- scripts/test_local_ci.py compares local_ci with .gitlab-ci.yml only in the pack itself; in a project (one with config/agent-pack.lock.json) its own .gitlab-ci.yml would have failed the test.
- docs/task-workflow.md: a model list moves on after any error of a run, a usage limit included, as step 11 and task_jobs.MIXED_ADVANCE say (setup step 2 still said a limit never moves on, and the OpenCode section that `opencode.fallback_on_limit` does it); setup step 1 no longer repeats its parenthesis.

## [0.67.0] - 2026-11-16

### Added

- scripts/local_ci.py runs the CI steps on this machine before a push: from a clean checkout of HEAD, with Python 3.11 and the newest stable one side by side through uv, the tests, the memory checker, `sync_agents.py --check` and a clean-checkout check, plus ruff where ruff.toml exists; NOT RUN (no uv) fails like FAILED. docs-sync-before-push runs it after the commit, before the push.

### Changed

- The pack's GitLab CI is one job, Python 3.11, only for a push to main or a run started from the web, instead of two Python versions and a lint job on every commit and branch; the newest Python is local_ci's. Test coverage is no longer measured in CI.

## [0.66.1] - 2026-11-16

### Fixed

- docs/task-workflow.md: notify also names `plan_review`, and the States list has the transitions the code makes that it lacked: `queued -> failed` before a start, `implementing -> queued | failed`, `review_pending -> failed`, `failed -> changes_requested` on a retry of the checks and `review_passed -> changes_requested` on reopen. A stale comment in scripts/task_jobs.py that said a timeout does not move a model list on is gone.

## [0.66.0] - 2026-11-16

### Added

- Optional criteria checking in the task workflow (`"verify": {"criteria": true}`, or `Criteria: checked` / `Criteria: off` in one task's spec): every acceptance criterion names the check that proves it, `[check: NAME]`, or is marked `[manual]`, and `validate` and `approve` refuse one without. A check that ran 0 tests, skipped them all, reported failures although it exited 0 or lost its JUnit report sends the task back as `changes_requested` with the reasons in the correction prompt, and `show` lists each criterion as measured, unmeasured, manual or not checked yet. Off by default; an intake cannot change the `Criteria:` line.

## [0.65.0] - 2026-11-16

### Added

- doctor warns when the pack source that `config/agent-pack.lock.json` names exists on this machine with a newer version than the project's, names the releases since then with a Security section in the changelog, and gives the upgrade preview command. On 2026-11-16 13 of 15 projects were still on 0.58.1 or older, without the security fixes of 0.63.1 and 0.64.0, and their doctor said nothing.

## [0.64.0] - 2026-11-16

### Security

- Sync and `--check` (so also the Claude Code hook, pre-commit, CI and doctor) refuse Codex execpolicy files in the repository (`.codex/rules/**/*.rules`). Codex loads them for everyone who opens the project, also when it is not trusted, and a rule that allows a command (the default decision) runs it outside Codex's sandbox, so an agent or a cloned repository could add one that later sessions obey. This also protects projects that use only the rules and skills, without the task workflow.

### Added

- doctor warns with the commands that your own `~/.codex/rules` (or `$CODEX_HOME/rules`) allow: Codex runs them outside its sandbox in your sessions. Each "always allow" in Codex adds one; delete those you no longer need.

## [0.63.1] - 2026-11-16

### Security

- Every Codex run of the workflow (intake, implementation, review, cross-check) passes `--ignore-rules`. Codex ran a command matching an execpolicy `allow` rule outside its sandbox, and it loads such rules from `~/.codex/rules` (each "always allow" given in your own sessions) and from the repository's `.codex/rules`, which an implementer could commit for the next run or a cloned repository could carry. Checked with Codex 0.166.0: through such rules `git pull` and a write into `.git` succeeded in the `workspace-write` sandbox and `git pull` in the read-only one; with the flag they failed. doctor now fails a Codex whose `exec --help` lacks `--ignore-rules`.

## [0.63.0] - 2026-11-15

### Changed

- Verify (and publish checks) runs the other checks after one fails, so the correction prompt carries every failing check at once instead of one per round (agent-pack-demo T-20261114-005 needed two corrections for two checks). A missing tool or a timeout still stops the rest; after an earlier failure the result stays `check_failed`, since the code is already known to fail.

## [0.62.4] - 2026-11-14

### Fixed

- The provenance trailers (`Agent-Task`, `Agent-Attempt`, `Agent-Client`, `Agent-Model`, `Agent-Spec-SHA256`) reach an attempt's commits also when one of them has no change: the rewrite amended each commit without `--allow-empty`, so an empty commit (agent-pack-demo T-20261114-005's correction only added a `Signed-off-by` line) made the whole rewrite abort and the attempt's commits kept no trailers, silently.

## [0.62.3] - 2026-11-14

### Fixed

- An implementation run that `auto.retry` started records `previous error (CODE)` in its `context`: its prompt already carried the error and the end of the failed run's log, but `show`, `explain` and agent-pack-server listed only the spec, so the retry looked like a fresh start. Seen in agent-pack-demo T-20261114-004 (two timeouts, then a passing attempt).

## [0.62.2] - 2026-11-14

### Fixed

- `merged` records `unpublished: true` for a task that was merged without `publish` when the target simply contains its commit (merged as it is or rebased), as docs/task-workflow.md says; before, only a pull request found with `gh` carried it, so a task whose branch a person pushed and merged through a GitLab merge request (agent-pack-demo MR !5) looked as if nobody had skipped publish.

## [0.62.1] - 2026-11-14

### Fixed

- `cancel` refuses a task that is already merged: in agent-pack-demo a task published and merged through MR !4 was cancelled afterwards and showed as `cancelled`, although its change was in `main`. The error names the target branch and commit.

## [0.62.0] - 2026-11-14

### Changed

- Every read-only Codex run (intake, plan, review, cross-check) uses `--json`, so its tokens include the cached input as implementations and Claude Code count them; before, intake, plan and review runs recorded Codex's `tokens used`, which leaves the cache out, so task budgets and `explain` undercounted Codex. The final message still comes from `-o`; a plan that Codex did not write to its file is taken from its last `agent_message` instead of the raw output. Live activity of these runs now shows Codex's commands and messages instead of its progress lines.

## [0.61.0] - 2026-11-14

### Changed

- Cross-check runs Codex with `--json` (its answer still comes from `-o`) and counts its tokens like Claude Code's: the `tokens used` line Codex prints without `--json` leaves out the cached input, so the two agents' totals were not comparable (1,148,117 against 156,973 in one run). `status` now prints `Codex tokens:` by kind (input without the cached part, cache read, output) beside Claude Code's, and Codex's steps come from its `command_execution` events. Task workflow reviews still read `tokens used`.

## [0.60.0] - 2026-11-14

### Added

- `scripts/sessions.py handoffs [--topic REGEX]` prints every dated handoff with its branch and commit, Goal, Open, Unverified, Done and Next step; `--topic` keeps those whose file name, title or Goal match (case-insensitive, NFC). It reads only the handoff files, so neither the `search` limit of 20 nor native histories hide an older handoff.

### Changed

- `/whats-left` reports what is left from every handoff (or every handoff for the topic) instead of one: it no longer picks the newest or asks which to continue. Each Open and Unverified item is checked against later handoffs and the commits since the handoff; one with a trace is listed apart as "likely closed in <commit or handoff>" with the quote, and the rest as open. When a handoff's commit is not in the branch's history, the commits since its Date are read instead. User decisions 2026-11-14, after cross-check `reports/cross-check/2026-11-14-0333-whats-left-handoff-chain`.

## [0.59.0] - 2026-11-13

### Added

- The docs-sync-before-push skill has a "Commit message" section, so a later agent learns from `git log` why the code changed: a subject with the outcome, a body scaled to the change (`Why:`, `Decision:`, `Rejected:`, `Verified:`, `Not verified:`) that never retells the diff, and `Handoff:`, `Note:` and `Refs:` trailers. The always-on docs-and-skills-sync rule points to it for every commit, not only before a push.

## [0.58.1] - 2026-11-13

### Fixed

- `scripts/cross_check.py` imports on Python 3.11 again: two f-strings of 0.58.0 reused their outer quote inside a replacement field, which only Python 3.12 accepts. ruff.toml sets `target-version = "py311"`, so ruff reports such syntax.

## [0.58.0] - 2026-11-13

### Added

- `/cross-check` sums up the task in two or three sentences before a run, with each agent's model and effort, the rounds and the commit, and shows a table of each agent's model, effort, time, tokens, cost and steps when the run ends. `scripts/cross_check.py status` ends with that table, the run time (each round as long as its slower agent), the time from start to end, any wait for a usage limit and Claude Code's tokens by kind (input, cache read, cache write, output); then a table of the points per round (open / new / decisions) and, when HEAD has moved since the checked commit, a `code moved` line with the commits and changed files. status.json gains `elapsed_seconds`, `waited_seconds` and the token kinds in `usage`; `check` prints the rounds and each agent's model and effort when the full mode can run.

### Changed

- `scripts/cross_check.py status` no longer prints the `usage total` line; the table replaces it.

## [0.57.1] - 2026-11-13

### Fixed

- The karpathy-guidelines skill no longer links to `../../rules/karpathy-guidelines.md`. A project that keeps that rule in a subfolder (myapp: `.agents/rules/general/`) does not get the pack copy (bootstrap shadows it), so the link pointed nowhere; the skill now names the rule and says where to look.

## [0.57.0] - 2026-11-13

### Added

- Cross-check reports what each agent used per round: run time, tokens, Claude Code's cost and steps (Claude Code's turns, the commands Codex ran), in `status.json` (`usage`), in `scripts/cross_check.py status` (a line per round and a total) and in the header of `final-result.md`. Claude Code runs there with `--output-format json`; the logs keep everything else as before.

## [0.56.0] - 2026-11-12

### Added

- `scripts/cross_check.py start --claude-effort LEVEL --codex-effort LEVEL` (and the same in `/cross-check`) sets each agent's effort for one run; it wins over `--effort`, which still sets both, and an agent without either keeps config/cross-check.json's effort. Each level is checked against its own client before the run starts.

### Changed

- Cross-check runs Claude Code (`claude-opus-5-5`) at `effort: high` by default; Codex (`gpt-6.1-sol`) stays at `medium` (templates/cross-check.json). Existing projects keep their config/cross-check.json, which is project-owned.

## [0.55.0] - 2026-11-12

### Added

- `scripts/cross_check.py start --effort LEVEL` (and `/cross-check --effort high`) sets both agents' reasoning effort for one run; a level one client does not take is refused before the run starts. `status.json` keeps the run's models and effort, so `resume` runs with the same even after the settings changed.
- The benchmark report names the measured pack revision (`pack`: `version`, `commit`, `dirty`), and docs/task-workflow.md shows how to measure a change to prompts, rules or commands against a baseline commit with the same benchmark command.

### Changed

- Cross-check runs with `effort: medium` by default (templates/cross-check.json); before, `high`. Existing projects keep their config/cross-check.json, which is project-owned.

## [0.54.0] - 2026-11-12

### Added

- `AGENT_PACK_NOTIFY_SOUND=0` keeps the notification bell without the sound (scripts/notify.py); `AGENT_PACK_NOTIFY=0` still turns both off. docs/shared-agent-context.md names Ghostty's `bell-features` that decide what the bell does: `title` for 🔔 in the tab, `attention` for the window's attention, which on COSMIC switches to the terminal; both are on by default, so keeping the focus needs an explicit `no-attention`.

## [0.53.1] - 2026-11-12

### Changed

- The pack's scripts with a shebang are executable (mode 100755); upgrades compare content, so existing projects keep their modes. The scripts use `datetime.UTC` and pass a stamp ending in `Z` straight to `fromisoformat` (both Python 3.11+); no behaviour changes.
- The pack's own ruff.toml fixes the rule set to ruff's former default (`select = ["E4", "E7", "E9", "F"]`): ruff 0.17 enables some 800 rules by default and reported 250 findings, none of them a bug. CI keeps ruff 0.15.0. Projects do not get ruff.toml.

## [0.53.0] - 2026-11-12

### Added

- Claude Code notifies in the terminal when it finishes a turn (Stop) or waits for an answer (PreToolUse for AskUserQuestion and ExitPlanMode, Notification for a permission prompt or an MCP elicitation): scripts/notify.py writes BEL to the session's terminal, so Ghostty and similar terminals put 🔔 in front of the tab title, and plays a freedesktop sound with paplay or pw-play (complete.oga, message-new-instant.oga). Sessions without a terminal (claude -p from scripts) stay silent. Linux only; `AGENT_PACK_NOTIFY=0` turns it off. Existing projects get MANUAL MERGE lines for the three hooks in .claude/settings.json.

## [0.52.1] - 2026-11-12

### Fixed

- The workflow bootstrap copies into GitHub projects (.github/workflows/agent-pack.yml) failed on a self-hosted runner: actions/setup-python unpacked the newest Python into the runner's `_work/_tool`, where it finds its `libpython` only through `LD_LIBRARY_PATH`, and the tests start Python subprocesses with a filtered environment (`env_allowlist`, `PATH`/`HOME` only), so they exited 127 (in myapp 117 failures and 25 errors). The workflow now takes Python 3.14 from uv (`astral-sh/setup-uv`, `uv python install`, put first on `PATH`), whose build finds its library relative to itself; the version is fixed instead of the newest. The pack's GitLab CI is unchanged.

## [0.52.0] - 2026-11-11

### Added

- `/cross-check` (Codex `$cross-check`) in rounds: `scripts/cross_check.py` gives one task to Claude Code and Codex independently (round 0), then lets each check the other's previous answer for up to `rounds` rounds (default 2, `--rounds N`), stopping early when both answers of a round leave nothing open (`cross-check-status` block). Both run read-only in a detached worktree of the checked commit in `../<project>-cross-check/`, removed at the end, also after an error or an interruption; the script writes their final messages to `reports/cross-check/<YYYY-MM-DD-HHMM-name>/NN-claude-result.md` and `NN-codex-result.md`, with `task.md` and `status.json`. The session that started it writes `final-result.md` (tasks with acceptance criteria, decisions, unverified) and asks for approval, in Claude Code through plan mode. `--with-changes` applies the uncommitted changes of tracked files; `status`, `resume` (from the last finished round), `clean` and `check`. A usage limit waits for its reset; a refused model fails the run (fixed models, no fallback).
- `config/cross-check.json` (project-owned; template `templates/cross-check.json`): rounds, folders, language, timeout, one model and effort per client (`claude-opus-5-5` and `gpt-6.1-sol`, both `high`), `extra_read_dirs`, `env_allowlist`. The script, its templates and settings belong to the task workflow's files.
- Bootstrap and doctor name a missing `.gitignore` entry for cross-check runs (`reports/cross-check/*/*` with `!reports/cross-check/*/final-result.md`). The pack's own `.gitignore` keeps `reports/` local except those files.

### Changed

- `/cross-check` without `scripts/cross_check.py`, without one of the clients or with `--manual` is the old read-only check in chat, and says so in its first line.

## [0.51.0] - 2026-11-10

### Changed

- The workflow bootstrap copies into GitHub projects (.github/workflows/agent-pack.yml) runs only for a pull request that changes pack files (.agents, .claude, .codex, .opencode, config, docs/agent-memory, scripts, templates, AGENTS.md, CLAUDE.md, .mcp.json, opencode.json, the workflow itself), or by hand, and with the newest Python only. Before, it ran the pack's whole test suite on every push and every pull request with two Pythons, three times for one change; the pack's own CI already checks every pack commit with Python 3.11 and the newest.
- The pack's GitLab CI measures coverage in the `python-latest` job instead of a separate job that ran the tests a third time.
- `Context` (scripts/task_core.py) has `close()` and works in `with`.
- README: before a release, run the tests with Python 3.11 and the newest through `uv run --no-project --python`.

### Fixed

- `test_parallel_workers_take_free_slots` failed now and then on Python 3.13+: an sqlite3 connection another test left open was collected while the test captured stderr, and its `ResourceWarning` landed there. The tests now close every `Context` they open (`WorkflowTestCase.context()`) and their own sqlite3 connections, and `run_cli` collects garbage before it captures. A full run on 3.14 prints no ResourceWarning.
- scripts/sessions.py closes the OpenCode database it reads (a sqlite3 `with` block commits but does not close).
- `deployed_sha` closes the body of an HTTP error answer, which Python 3.14 reported as an unclosed temporary file.

## [0.50.0] - 2026-11-10

### Added

- Shared command `/cross-check` (Codex `$cross-check`): checks another agent's answer, pasted or as a file, against the sources and the agent's own earlier analysis, if any. It names the checked state first (working tree, branch or commit, integration branch, deployed environment), checks the material claims itself, sorts disputed points into proven error, different assumption or state, suggestion and unverified, corrects its own analysis only on evidence, and ends with the conclusion, claim → evidence → verdict and the decisions left. Read-only by instruction: no file, Git (fetch included), database or external writes, no fixing linters, hooks or synchronizers; plan mode or a read-only Codex sandbox enforce it.

## [0.49.0] - 2026-11-09

### Changed

- Every step is its list: each entry a client and a model, tried from the top, and **any error** of a run moves on to the next entry, a timeout and a failed run too, and for a review a reply that cannot be read. Only cancel and the budget stop a list. Before, a timeout or a failed run retried the whole job with the same list, and a list of OpenCode names moved on only with `opencode.fallback_on_limit`, which no longer matters (doctor says so; the template drops it).
- An entry may take its client's default model: `{"client": "codex", "model": null}`. The step's `client` only names the client of plain names in older lists; doctor and the model catalog read the clients of the list.
- Review: the list under `review` is the review; the list under `opencode` is an optional second review (on with `opencode.enabled` and `opencode` in `review.reviewers`), and either list may hold any of the three clients. An OpenCode entry in the first list no longer needs `opencode.enabled`; `opencode` in `review.reviewers` without it is refused.
- `task_settings.read()` returns `list_steps: true`, so agent-pack-server edits each step as one list.

### Fixed

- `retry` of a task whose review failed queued the failed reviewer's job again even after `review.reviewers` changed: it now queues the reviewers configured now (a removed one's job stays failed) and settles the task when they have all reported.

## [0.48.0] - 2026-11-09

### Added

- Claude Code reviews: an entry of a reviewer's model list may name `claude` (`{"client": "claude", "model": "opus", "effort": "high"}`), so each of the three clients can review. It runs with read-only tools (Read, Glob, Grep) and the prompt on stdin, and its reply is read like OpenCode's. A list still leaves out the clients that implemented the task. `review.reviewers` keeps its two places, `codex` (the list under `review`) and `opencode` (the list under `opencode`).

## [0.47.0] - 2026-11-09

### Added

- `intake.question_language` (for example `"Bulgarian"`, off by default): the intake agent writes each Unresolved question in English and, on the same line after ` / `, in that language. Only a language name is accepted, since it goes into the prompt.

## [0.46.1] - 2026-11-09

### Fixed

- `doctor.py` crashed with `StopIteration` on a project whose `.claude/settings.json` lacked a pack hook: it looked up the wanted command in the project's own settings. The commands now live in `HOOKS` in scripts/bootstrap.py (a test keeps them equal to the pack's settings), and doctor reports each missing hook as a WARN.

## [0.46.0] - 2026-11-08

### Added

- Reasoning effort per step and per model entry: `{"client", "model", "effort"}` in a model list, or `<section>.effort` for the entries without their own. Claude Code gets `--effort`, Codex `-c model_reasoning_effort=…` and OpenCode `provider/model#effort`; the config check refuses an effort the client does not take, doctor fails when Claude Code lacks `--effort` while a setting uses it, and each run in `runs` records its `effort`. agent-pack-server edits it in Configuration.

## [0.45.0] - 2026-11-08

### Added

- `plan.approve` (with `plan.enabled`): a person approves the plan before the code. The implementation job only plans (`planning`), the task waits in `plan_review` without using an attempt, and `approve-plan ID` or `revise-plan ID "notes"` (interactive terminal only; agent-pack-server's Approve plan and Request changes) start the implementation from the approved plan or plan again with the notes. `show` has the plan as `plan`; the timeline has `plan_ready`, `plan_approved` and `plan_revised`; `plan_review` notifies like `awaiting_approval`.

### Fixed

- `retry` after a failure before an attempt started (the budget, a profile, a moved branch, a spec changed after it was queued) left the task queued with no job: the job of that attempt now runs again.

## [0.44.1] - 2026-11-08

### Fixed

- The memory checker's Paths change signal also counts a second validation on the same day: a commit that adds a Validation entry dated like Updated is the new baseline, so changes the note already records no longer warn.

## [0.44.0] - 2026-11-08

### Added

- `sessions.py --memory` lists and searches memory notes (`note:NAME`, with their status) and handoffs (`handoff:NAME`) beside native sessions; `show note:NAME` and `show handoff:NAME` print the file.
- The memory checker warns when files in a note's Paths changed after the commit that set its current Updated value (commits, deletions and uncommitted changes): check the note again.
- `/whats-left TOPIC` continues the handoff for a topic: several matches are listed for the user to choose, none is reported as none instead of falling back to the newest; it reports the commits since the handoff without calling it out of date, gives memory warnings for related notes and, with a topic, only the open tasks whose title matches.
- `sessions.py search --limit N` (default 20, 0 for all) shows the newest matches and ends with a summary: matches, sessions or documents, how many are shown, each source searched (or "no history folder", "no database") and, when a file or database could not be read or records were malformed, "Incomplete:".

### Changed

- `sessions.py search` prints at most 20 matches unless `--limit` says otherwise; it used to print all of them. Text and pattern are NFC-normalized before matching.
- `doctor.py` gives the memory checker the repository, so it also shows the Paths warnings (a glob without files, files changed after validation).
- `/handoff` updates an existing file only when this session wrote it; a file with the same name from another session gets a new `-2` name.
- `sessions.py show` takes a full ID over longer IDs it prefixes and lists the sessions an ambiguous prefix matches.

## [0.43.0] - 2026-11-08

### Added

- Memory notes can name the files they govern with an optional `Paths:` line of globs. Claude Code's new PreToolUse hook (scripts/note_context.py) names a matching candidate or approved note once per session when a tool reads or edits such a file; the generated AGENTS.md block lists these notes for Codex and OpenCode under "Memory notes for files". The checker validates the globs and, inside Git, warns about a glob that matches no file. Existing projects get a MANUAL MERGE line for the new hook in .claude/settings.json.
- The memory checker fails on a line in docs/agent-memory/ (notes, handoffs and fenced examples) that scripts/redact.py would mask; it names the file and line, not the value, and allows `<placeholder>` values.

### Changed

- scripts/redact.py also masks GitLab (glpat-, gldt-, glrt-), Hugging Face, npm and Google API tokens, so sessions.py output and the task workflow mask them too.

## [0.42.0] - 2026-11-04

### Changed

- The configuration history keeps the newest 5 changes: `task_settings` deletes older receipts at the next change, so an older change can no longer be reversed from agent-pack-server.

## [0.41.0] - 2026-11-04

### Added

- Every step takes an ordered list of client and model: `implement`, routes and profiles, `review.model` and `opencode.model` may now name a client per entry, as `intake` and `plan` could. An implementation continues in the same worktree with the next entry, under that client's rules. A reviewer's list leaves out the clients that implemented the task; if that leaves nothing, it runs as it is and the timeline shows `review_same_client`. A review report says which client ran it.

### Changed

- A list moves on at a usage limit, also a list of plain names of Codex or Claude Code, which used to wait; a paid entry can be reached this way. A list of OpenCode names alone still follows `opencode.fallback_on_limit`. A job's lease now outlasts every entry of its list using its whole timeout, so recovery after a stopped worker can take longer. `implement.resume_corrections` applies only without a list. `self_review`, `doctor` and `models` read the lists.

## [0.40.0] - 2026-11-04

### Added

- `implement.profiles`: named sets of client, model and timeout that a person chooses per task with `create --profile NAME`, kept as a `Profile:` line in the header of the spec, so it is approved with it. A profile goes before the route of the task's type; commits carry an `Agent-Profile` trailer, `show` and the MCP `show_task` give `profile`, and the parts of a split keep it. An unknown name is refused at `create`, `validate` and `approve`; a profile taken out after approval fails the task as `implement_profile`. A queued or `--execute` intake cannot add or change the line; `/task-intake` is told not to.
- `benchmark.py --profiles FILE` compares the profiles of a workflow file.

### Changed

- The warning that a client reviews only its own changes also looks at the clients of routes and profiles, and `doctor` requires them to be installed.

### Fixed

- `auto_retry` shows in a task's timeline; it was recorded but not shown.

## [0.39.4] - 2026-11-04

### Fixed

- A prompt with a note no longer says "change nothing when a check asks for what the spec does not": a real run with Codex stopped on that despite the note, twice. The agent stops only when the note contradicts the spec.
- An error event of OpenCode is kept as its message, not as an object's text.

## [0.39.3] - 2026-11-04

### Changed

- OpenCode's cost and tokens are read from its `step_finish` events, so they count in `spent` and in `budget`, where they did not before: a task with a token budget may reach it sooner. OpenCode's reviews also run with `--format json`, so they keep their steps and report their usage.

## [0.39.2] - 2026-11-04

### Fixed

- A command that exits non-zero in an OpenCode run shows as a failed step: OpenCode reports it as "completed", with the exit code in its metadata.

## [0.39.1] - 2026-11-04

### Changed

- `scripts/executors.py` holds what differs between Claude Code, Codex and OpenCode in one table (how each starts, who commits, how it gets its prompt, where its final message ends up); `task_core` and `task_jobs` ask it instead of comparing client names. Behaviour is unchanged. A review's command and reply stay in `run_review`, since they differ in shape.

## [0.39.0] - 2026-11-04

### Added

- `note ID [TEXT]` (an interactive terminal only; agent-pack-server offers it): a new implementation attempt of a failed, changes_requested or blocked task with a person's note, for that attempt only. Unlike `retry` it always runs the agent, also after a failed review or failed checks. The note does not change the spec, the reviews do not get it, and a task with an open question is answered instead. `show` has the task's `notes`, each attempt in `attempts` the notes it was given, and a run's `context` says it got one.

## [0.38.0] - 2026-11-04

### Added

- Each agent run keeps its steps in `<log>.actions.jsonl` next to its log (the tools it called with their file or command, what it said, tools that failed, how it ended; the newest 500, with likely secrets masked), and `attempts` of `show` has the newest 150 of each run as `actions`, with `actions_more` for the rest. Claude Code's `stream-json`, OpenCode's `--format json` and Codex's `--json` are read as steps; the read-only runs of Codex, which print text, keep their lines. Runs from before this version have none.

### Changed

- The live activity of an OpenCode run shows its steps instead of raw JSON, a tool that failed in Claude Code shows too, and colour codes are left out.
- A Codex implementation runs with `--json` (the Codex shape checked with 0.166.0): its live activity shows commands and changed files, and its tokens come from `turn.completed`, input plus output, where cached input is part of input. The client check requires the flag.

## [0.37.1] - 2026-11-04

### Changed

- The `task-status` and `task-analyze` commands point to `attempts` of `show` for reading one try from start to end.

## [0.37.0] - 2026-11-04

### Added

- `show` has `attempts`: for each implementation attempt its job, the agent's result, the commit it made (by the `Agent-Attempt` trailer) with diff statistics and files, the agent runs of the attempt and of the reviews of its commit with tokens and cost, the checks and reviews of that commit, and its timeline events. `task_verify.checks_for` gives the checks of any commit.

## [0.36.0] - 2026-11-03

### Added

- A model list of `intake` or `plan` may name a client per entry (`{"client": "codex", "model": "gpt-6.1-sol"}`); the role then falls back across clients when a model is refused, a limit is hit, or a client is missing or not logged in. `model_fallback` events have `from_client` and `to_client`. Other roles keep plain names.
- `models --refresh` records each client's `--version` beside its list (two installs of a client can offer different models); the settings view tells agent-pack-server that entries are understood (`model_entries`) and the versions.

## [0.35.1] - 2026-11-03

### Added

- Four more tasks in `templates/benchmarks/example` (CSV export, pagination, a refactor with unchanged tests, a path-traversal fix); each is checked to fail its acceptance commands before the work.

### Fixed

- A benchmark run's repository held the pack's copy of the sets, so an agent could read the acceptance commands there; `benchmark.py` now deletes `templates/benchmarks` from it.

## [0.35.0] - 2026-11-03

### Added

- `scripts/benchmark.py` and `templates/benchmarks/example`: runs a set of tasks per configuration (client + model) and repetition, with acceptance commands outside the repository, and prints success rate, attempts, time and the cost per passed task. Paid, explicit `--paid`; `--dry-run` lists the runs.

## [0.34.0] - 2026-11-03

### Added

- `implement.routes`: the implementing client, model and timeout by the task's type (`bugfix`, `security`, …), with a general setting for the other types. Validated by `check_config`, checked by doctor, project-owned.

## [0.33.1] - 2026-11-03

### Fixed

- A task that passed review after failed review tries no longer keeps the error of those tries: it is cleared when the review passes, and `explain` and `status` leave a stale one out for a `review_passed` task (older tasks keep it in the database).

## [0.33.0] - 2026-11-03

### Added

- A task that passed review and was merged by a person who never ran `publish` is now recorded as merged (a merged pull request from `task/<ID>`, else the target containing the commit), when `publish.enabled`.
- `deploy` settings and `task_workflow.py deployed`: with `deploy.url`, the worker asks which commit runs (a plain GET of a version endpoint) and records a `deployed` event for each merged task that commit contains. `explain`, `show` and the MCP server carry it. The address is project-owned, not editable remotely.

## [0.32.3] - 2026-11-03

### Fixed

- `test_sync_backups` picked the newest entry of `.agents/sync-backups/` by modification time, so on a fast runner the `.gitignore` beside the backup folders could be taken for the newest backup. It now considers folders only.

## [0.32.2] - 2026-11-03

### Fixed

- CI lint (ruff 0.15.0): unused imports in `test_task_analyze.py` and `test_task_doctor.py`, and two imports on one line.

## [0.32.1] - 2026-11-03

### Fixed

- `doctor` failed with `AttributeError` when `opencode.model` was a list (the template's default since 0.29) and the task workflow was on. agent-pack-server's configuration page showed no checks because of it.

## [0.32.0] - 2026-11-03

### Added

- `auto` settings (all off by default, editable from agent-pack-server): `auto.intake` queues an intake for a new draft, `auto.dispatch` queues an approved task, `auto.retry` queues a task that failed with a timeout or an interruption again (`auto.max_retries`, default 2), the error and the end of the failed log in the next attempt's prompt. Approval and publishing stay a person's. `explain` names the worker as next while such a step is due.

## [0.31.1] - 2026-11-03

### Fixed

- The review prompt carries the review JSON Schema. It only said "matching the schema", so a model that had to guess the fields (`pass` for `result`, findings without `severity`) failed the review as `review_invalid_output`.

## [0.31.0] - 2026-11-03

### Added

- `task_workflow.py analyze ID`: a read-only analysis of a task of any repository (also with `"enabled": false`): criteria, every attempt's result, review logs, verification, the task branch's commits and files, and gaps. `analyze --open` lists the open tasks of every repository.
- Shared commands `/task-analyze` and `/whats-left` (the newest handoff's open items, uncommitted changes and open tasks).

## [0.30.1] - 2026-11-03

### Changed

- CI: the GitHub workflow runs on Linux only. macOS runs again when the repository variable `AGENT_PACK_CI_OS` is set to `["ubuntu-latest","macos-latest"]`; no file change is needed.

## [0.30.0] - 2026-11-03

### Added

- Task workflow: the settings view for agent-pack-server carries the last refreshed model list and the client each model setting belongs to, so its form can offer them.

## [0.29.1] - 2026-11-03

### Fixed

- Task workflow: stage timings no longer fail without `/proc` (macOS): the process scope falls back to the host name. A docs file ended with a blank line, which pre-commit's end-of-file fixer rewrote.

## [0.29.0] - 2026-11-03

### Changed

- Task workflow: `templates/task-workflow.json` (what a new project copies) now chooses OpenCode for intake, plan, implement and review, the free models `glm-5.3-flash-free`, `deepseek-v4.1-flash-free` and `mimo-v2.6-flash-free` first and `minimax-coding-plan/MiniMax-M3.1-Flash` last, with `opencode.fallback_on_limit` on. A project that omits a setting keeps the earlier defaults, and an upgrade never overwrites `config/task-workflow.json`.

### Added

- Task workflow: `implement.client` can be `opencode`: permission rules in its environment (shell only as `implement.allowed_tools` lists it, no push, merge, history or branch changes, no skipped hooks, nothing outside the worktree), and the workflow commits. Doctor warns without `bwrap` or the container.
- Task workflow: `task_workflow.py models` lists the models OpenCode, Codex and Claude Code offer, marks those the settings use, refreshes on request with what changed, and `--probe` tries an OpenCode model.

## [0.28.0] - 2026-11-03

### Added

- Task workflow: OpenCode can run intake and plan through its read-only explorer; `opencode.fallback_on_limit` lets an ordered model list move on at a usage limit, with a per-model cooldown, a log per attempt and budget and cancel checks before each switch. Off by default; `docs/task-workflow.md` lists the tested free-model order.
- Task workflow: worker-mediated project settings edits (`task_settings.py`) and stage durations (`task_timing.py`).

## [0.27.0] - 2026-11-02

### Fixed

- Task workflow: an intake run again on a spec a person edited dropped their answers (Confirmed counted only what the conversation said). The prompt now keeps them, a Confirmed item the new spec still loses is added back word for word (`intake_kept`), and the replaced spec stays as `task.before-<time>-<n>.md`.

## [0.26.1] - 2026-11-01

### Fixed

- Task workflow: the merge check fetches with the person's own environment, as publish pushes, so an SSH agent's key reaches the remote; with the agents' filtered environment it was refused and merged tasks never showed as merged.

## [0.26.0] - 2026-11-01

### Added

- Task workflow: a section's `model` can be a list tried in order; a model the client refuses moves the run to the next one (`model_fallback` event), a usage limit does not.

## [0.25.0] - 2026-11-01

### Added

- Task workflow: `scripts/task_check_changes.py`, a publish check that refuses changes adding a file over a size limit or a line shaped like a credential (gitleaks too when installed), naming the file and line but never the value.

## [0.24.0] - 2026-11-01

### Added

- Task workflow: `publish` on a GitHub remote opens a pull request with the person's `gh` login, or reuses the branch's open one; `publish.repo` and `publish.host: "github"` for remotes that do not name it. A GitHub pull request that `gh` reports merged counts as merged, squash merges included.

## [0.23.0] - 2026-11-01

### Added

- Canary: `--split` checks that the intake client still splits a request with two independent parts.

### Changed

- Task workflow: Codex implementations always run with `sandbox_workspace_write.network_access=false`, so a user's Codex settings cannot give the implementer network; its sandbox is documented as its guard (commits, hooksPath changes and pushes fail there).

## [0.22.0] - 2026-11-01

### Added

- Task workflow: the implementation prompt gets the approved memory notes that match the spec (`implement.memory_notes`, default 3), named in the run's context.
- Canary: `--compare MODEL...` runs once per Claude Code model and compares outcome, attempts, tokens, cost and time.

## [0.21.0] - 2026-11-01

### Added

- Task workflow: `scripts/task_mcp.py`, a read-only MCP server with `list_tasks`, `show_task` and `read_spec`; not registered by default (see docs/task-workflow.md).

## [0.20.0] - 2026-11-01

### Added

- Task workflow: `split ID` lets the intake client split a draft's request into 2 to 8 drafts, a part that needs the one before built on it; the task stays for the person to cancel.
- Task workflow: `recurring` entries make a draft once per period of `every_days`, never while the last one waits for a person.

## [0.19.0] - 2026-11-01

### Added

- Task workflow: `implement.resume_corrections` (off by default, Claude Code only) continues the attempt before's session in a fork for a correction, with only the correction in the prompt; never across a new approval or model, and afresh when the session is gone. `canary.py --resume` and `--correction` compare it with a fresh correction; measured more expensive with haiku, so it stays off.

## [0.18.0] - 2026-11-01

### Added

- Task workflow: `show` has `findings`, the latest reviewed commit's findings merged across reviewers (one per problem, with the reviewers that found it), marked `again` when the attempt before had them and with that attempt's blockers now gone as `fixed`; correction prompts get the merged blockers once.
- Task workflow: a check's test results (counts and failed tests) from its `junit` report or from unittest's or pytest's output, and the files its `artifacts` patterns match, kept beside its result; `show` has them as `checks`, and the correction prompt lists the failed tests.

## [0.17.1] - 2026-11-01

### Fixed

- Task workflow: `publish` no longer refuses a reviewed task because the required checks changed after its review; it runs them again on the reviewed commit and pushes only if they pass.

## [0.17.0] - 2026-11-01

### Added

- Task workflow: `reopen ID --feedback FILE` sends a published, unmerged task back with its merge request's feedback (`review_passed` → `changes_requested`); the next attempt's prompt carries it and publish updates the same branch.
- Task workflow: `create --source URL` keeps where a task came from, one task per source; `show` has `source` and `feedback`.

## [0.16.0] - 2026-11-01

### Added

- Task workflow: `verify.publish_checks` run before `publish` pushes, on the exact reviewed commit; a failure pushes nothing.
- Task workflow: `create --type` (feature, bugfix, refactor, docs, migration, security) adds that kind's guidance to the spec; a security task's reviews focus on security.
- Task workflow: an attempt on a task branch someone changed fails as `implement_branch_moved` before an agent starts; `explain` names base drift for a task that has not started.
- Task workflow: Claude Code implementation runs get `scripts/agent_guard.py` as a PreToolUse hook (through `--settings`), which refuses pushes, merges, branch moves, history rewrites and commits that skip the project's Git hooks, even where the allowlist lets the prefix through.

## [0.15.0] - 2026-11-01

### Added

- Task workflow: a running agent's activity (Claude Code's steps through `--output-format stream-json`, Codex's and OpenCode's progress) is written to `<log>.live` while it runs and shown by `show` as `activity`; each run in `runs` has its own tokens and cost.

## [0.14.0] - 2026-11-01

### Added

- Task workflow: an implementation ends with a structured result (outcome completed, blocked or needs_human; criteria with evidence; limitations; a question with options); `needs_human` blocks the task with the question, and `answer ID` (a person's) records the answer for the approved spec and queues another attempt. Answers reach the implementer and the reviewers as binding decisions.
- Task workflow: each run records the context it was given; `show` adds the latest result, the open question, the rulings, a checkpoint and a timeline of the task's events.

## [0.13.0] - 2026-11-01

### Added

- Task workflow: a run that stops at a client's usage or rate limit queues its job again for the reset the client reports (or 30 minutes), without counting a try or a correction, at most five times per job; `explain` says until when.
- Task workflow: `implement.stop_without_progress` (default on) blocks a task as `no_progress` when a correction fails exactly as the attempt before it, instead of spending the remaining corrections.
- Task workflow: an intake spec that does not validate gets one more run with the errors in its prompt; a review retried after invalid output is told why it could not be read.
- doctor reads each client's login status and help without a model call and fails for a configured client that is not logged in or lacks a flag the workflow passes; `check_clients.readiness` gives the same to other tools.
- Task workflow: an implementation's commits carry provenance trailers (`Agent-Task`, `Agent-Attempt`, `Agent-Client`, `Agent-Model`, `Agent-Spec-SHA256`), added without hooks before the checks run.
- `scripts/canary.py --intake` lets Codex write the spec from the transcript first and fails when it errs or leaves a draft; `--opencode` (with `--opencode-model`) adds OpenCode as a second reviewer under the same isolation. The canary's JSON line lists the runs with their client versions.

## [0.12.0] - 2026-11-01

### Added

- Task workflow: every agent run (intake too, and a failed or cancelled one) records its role, client, model and the client's `--version` as a `runner` event; `show` and `task_core.record` list them as `runs`, so agent-pack-server can show which client version did each step. Plan, implementation and review recorded the client and model before, without the version.

## [0.11.1] - 2026-10-31

### Fixed

- The pack's task workflow tests failed in a project that had configured the workflow (enabled, its own checks or models), because they read the project's `config/task-workflow.json`. They, and the canary, now start from the new pack-managed `templates/task-workflow.json`, the pack's defaults, which an upgrade keeps current.

## [0.11.0] - 2026-10-31

### Added

- bootstrap `--no-task-workflow` installs the pack without the opt-in task workflow; the lock remembers the choice, and an upgrade with `--task-workflow` or `--no-task-workflow` adds it or removes its unchanged files. doctor and the pack's tests run without its modules.

### Changed

- Task workflow: `scripts/task_spec.py` (spec sections, checks, digest) and `scripts/task_publish.py` (publish, merge tracking) split out of `scripts/task_core.py`, which re-exports them; behavior is unchanged.

## [0.10.0] - 2026-10-31

### Added

- Task workflow: `"isolation": "bwrap"` (the default) runs every agent and check under bubblewrap with the task state hidden except the run's worktree and its own output folder, so neither an agent nor its tests can change a task or forge a review or check result. Reviewer, intake and plan outputs go through that folder. doctor checks that bubblewrap runs; the container image includes it. `"isolation": "none"` turns it off.
- `scripts/canary.py --paid`: one paid task workflow run with the real Claude Code and Codex in a throwaway repository, to notice a client release that changes its flags or output; docs/task-workflow.md shows a monthly systemd user timer for it.

## [0.9.0] - 2026-10-31

### Added

- Task workflow: `intake ID --queue` queues the intake as a job for a worker, one at a time per task; `explain` names a queued, running or failed one. agent-pack-server uses it, and `set_spec` for a person's edit of a spec not approved yet. The task database moves to schema 4 (backup `tasks.db.v3.bak`).

### Changed

- GitLab CI starts no pipeline for a tag: a release tag points at a main commit whose pipeline already ran, and the self-hosted runner does not take tag jobs.

### Fixed

- Task workflow: `intake ID` without a flag runs the intake, and now also refuses outside the container when the container is required.

## [0.8.0] - 2026-10-31

### Added

- Task workflow: `budget.cost_usd` and `budget.tokens` (default no limit) stop a task's further agent runs once its reported usage reaches them; the run under way finishes.
- Task workflow: each agent run records what its client reports it used (Claude Code: cost and tokens; Codex: tokens) as a `usage` event; `explain` and `show` sum them per task.
- Task workflow: `merged` fetches the targets of published tasks and records which are merged (as they are or rebased; not squashed), without an API token. `explain` says so, a task built on a merged one publishes into its target, and `explain` counts the target's commits a waiting task does not build on.

## [0.7.0] - 2026-10-31

### Added

- doctor names leftover task worktrees (with or without uncommitted changes), running jobs whose process is gone and stale process records; it removes nothing.
- Task workflow: `notify.command` runs a command of yours (ntfy, Telegram, mail) when a task starts to wait for a person: approval, clarification, requested changes, failure, a block, or a passed review ready to publish.
- ruff lints the pack's scripts (ruff.toml, default rules, no formatter) in GitLab CI, which also reports test coverage without a threshold; projects do not get either.
- doctor lists the candidate notes in docs/agent-memory/, which wait for a checked source or the user's decision.
- Task workflow: doctor warns, and `explain` notes for a task in review, when the implementing client is also the only reviewer (for example `codex` implementing with only `codex` reviewing).

## [0.6.0] - 2026-10-30

### Added

- Task workflow: `verify.required` (default false); when true, an empty `verify.checks` is a configuration error that doctor reports and every command refuses.

### Changed

- Docs: docs/task-workflow.md describes `publish.host` (`"gitlab"` opens a merge request on a GitLab remote whose URL does not say "gitlab").

### Fixed

- Task workflow: a commit verified with no checks configured is recorded as `none` instead of `passed`; `explain` says "no checks configured". It still passes review as before; results already written as `passed` stay valid.
- Task workflow: a status change and the job that moves the task on (queued and its implementation, review_pending and its reviews, a finished job and the task it settles or fails) are written in one transaction, so an interrupted run no longer leaves a task waiting for a job that does not exist. `explain` and doctor name such a task from an older version, and `retry` starts it again.

## [0.5.0] - 2026-10-30

### Added

- Task workflow: `publish ID` pushes the reviewed commit of a task as `task/<ID>` and, on GitLab, opens a merge request through git push options (off by default; a person decides in a terminal or through agent-pack-server).
- Task workflow: `explain ID` says who acts next on a task (person, worker, running agent or nobody), what is missing and the next command; the `task-status` command uses it.
- Task workflow: an optional plan step (`plan.enabled`, client `claude` or `codex`, read-only) writes a plan before the first implementation of an approved spec; the implementation and the task review get it, corrections reuse it.
- Task workflow: `create --after T-…` builds a task on another one: it waits and starts from that task's final commit once it passes review. The task database moves to schema 3 (backup `tasks.db.v2.bak`).
- Task workflow: `dispatch ID --queue` queues an implementation for a worker instead of running it in the calling process.
- Task workflow: `worker.parallel` (default 1) lets that many workers run jobs of different tasks at once; a review that finishes while a parallel worker settles the task stays done.

### Changed

- Task workflow: `scripts/task_core.py` holds the workflow's operations, which return data instead of printing; `scripts/task_workflow.py` is the command line over them, with the same commands, output and exit codes. `approve` in the core takes the digest of the spec the person saw and refuses a spec changed since.

## [0.4.2] - 2026-10-30

### Changed

- Task workflow: `scripts/task_jobs.py` (agent runs, logs, worktrees) and `scripts/task_verify.py` (verify gate) split out of `scripts/task_workflow.py`; behavior is unchanged.

### Fixed

- OpenCode reviews run with `--standalone`, so they no longer fail when OpenCode's shared background service of another version holds its port.
- OpenCode reviews accept a review object after prose in the same output; the schema and commit checks are unchanged.
- doctor warns when OpenCode reviews are on without `opencode.model`: `opencode run` ignores the model picked in the TUI.

## [0.4.1] - 2026-10-30

### Changed

- Task workflow: the Claude Code implementation prompt lists the allowed shell commands and says to run them one per call; a real correction stopped committing after one denied chained command.
- Task workflow: an implementation that ends without a commit leaves the task `blocked` (exit 4, a person reads the agent's reason) instead of `failed`. A correction prompt tells the agent to change nothing and explain when a check requires behavior outside the approved spec.
- Task workflow: an error for a model the account does not offer (such as `model_not_found`) is not retried, like a login error.

### Fixed

- Task container: sets its own `TMPDIR`, so Claude Code no longer refuses to start for a repository under `/tmp/claude-<uid>`, whose mount parent Docker creates as root.

## [0.4.0] - 2026-10-29

### Added

- `scripts/task_container.py` and `templates/task-container/Dockerfile`: run the task workflow's agents and checks in Docker with only the repository, its task state and a login volume mounted; `container.required` makes agent commands refuse to run on the host. `AGENT_PACK_STATE_DIR` points the workflow at the host's state folder.

### Changed

- Task workflow: `cancel` stops the running agent or check of the task (SIGTERM, then SIGKILL after 10 s) instead of letting it run until its timeout; it signals only a process whose recorded start time still matches. A review stopped or failing after a cancel is never queued again.

## [0.3.1] - 2026-10-29

### Fixed

- Task workflow: cancel no longer removes the worktree of a running implementation; the run ends, its result is discarded and it cleans up.
- Task workflow: an implementation whose worker stopped no longer leaves the task in `implementing` forever; the next worker fails it with `implement_interrupted`, keeps its uncommitted work and never reruns it on its own.
- Saved leftover patches include the content of new files (binary patch), not only their names.

## [0.3.0] - 2026-10-29

### Added

- Task workflow verify gate: `verify.checks` (argument lists, no shell) run on a clean worktree of each task commit before any review; a failing check sends the task back for a correction with its output.
- Task workflow client routing: `intake.client` (`codex`, `claude`) and `implement.client` (`claude`, `codex`; the workflow commits for Codex) choose the runner; unsupported clients stop before any process starts.
- `wait`, `dispatch --execute --wait` and `--json`; `dispatch`, `review` and `wait` exit with the outcome (3 failed, 4 needs a person, 5 cancelled, 6 not finished).

### Changed

- Task database schema 2 (review jobs keyed by their input); the first command migrates it and keeps `tasks.db.v1.bak`. Tasks approved under 0.2.0 need a new approval.
- A spec edited after a failed, rejected or blocked run can be validated and approved again.

### Fixed

- Task reviews read the approved spec copy, not the editable task.md, and a report for another spec or for the bare commit no longer settles a task.
- Task reviews cover every change since the task base, not only the last commit, and list earlier blocking findings after a correction.
- `dispatch --execute` and `review --execute` no longer exit 0 after a failed run.

## [0.2.0] - 2026-10-29

### Added

- Opt-in task workflow (`docs/task-workflow.md`): spec intake by Codex, approval by a person, implementation by Claude Code in a worktree, idempotent Codex review of the exact commit with JSON and Markdown reports, bounded corrections, OpenCode security profile off by default, queue-only post-commit hook; shared commands `task-intake` and `task-status`.
- A `model` per client in `config/task-workflow.json` (null keeps the client default), for accounts whose default model `codex exec` refuses.
- `config/agent-pack.version` and this changelog; the lock records `pack_version`.
- `scripts/doctor.py`: read-only health report (sync, memory, integration gaps, lock version, client versions).
- `scripts/redact.py`: masking shared by sessions.py, now also for prefixed names (DB_PASSWORD, MY_API_KEY, client_secret), Authorization/Bearer values and passwords in URLs.

### Changed

- sessions.py matches the project root as given and with symlinks resolved; it used to resolve it only, which missed sessions recorded under a symlinked path (seen on macOS).
- CI: read-only permissions, actions pinned to commit SHAs, macOS added to the matrix.
- MANUAL MERGE and doctor match the pre-commit exclude patterns against every pack Python file instead of looking for one script name.
- Upgrade adds a project-owned file that the pack introduced after the project's lock was written (config/task-workflow.json).

### Fixed

- test_bootstrap builds its pack from the files in the project's lock and a neutral pre-commit config, so project scripts (myapp backfill-*.py) no longer fail the tests inside a project.
- A successful intake clears the error of an earlier failed one.

## [0.1.0] - 2026-10-29

First versioned state of the pack, for Claude Code, Codex and OpenCode:

- Rules once in `.agents/rules/`, linked into `.claude/rules/` and embedded or indexed in AGENTS.md; skills in `.agents/skills/`; shared commands, subagents and MCP servers from `config/`.
- `scripts/bootstrap.py`: install, preview, three-way upgrade with a lock, migration from the Cursor-era layout, rollback on failure.
- `scripts/sync_agents.py`: generation, `--check`, `--preview`, backups and `--rollback`.
- Shared memory in `docs/agent-memory/` with `scripts/check_memory.py`; handoffs; `scripts/sessions.py` for native session histories.
