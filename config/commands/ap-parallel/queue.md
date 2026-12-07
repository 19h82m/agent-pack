# ap-parallel: queue mode

Section 7 of the shared command `/ap-parallel` (config/commands/ap-parallel.md), read only for `--queue`; the command's opening paragraphs (progress) and the queue state below apply too, and "section 2", "section 3" and "section 5" mean the sections of that file.

**Queue state (`--queue` mode, when `scripts/queue_state.py` exists).** Unlike progress, the queue state decides what runs, so it is not best-effort. Keep it with `python3 -B scripts/queue_state.py` (`init`, `next-runnable`, `claim`, `record-review`, `release`, `add`, `summary`) against the queue JSON in the durable run folder (`run_progress.py path --run ID`), never by hand-editing. Dispatch a task only after `claim` for it succeeded; when a task that gets a review reports `DONE`, run `release --status reviewing` (it frees the line for its next task; the task counts as met only for the next tasks of its own line, and its write set still blocks other lines); record the review with `record-review` on that task and every other status change with `release`. `reviewing` is a queue state only: the queue table and progress keep `running`, and `P review` shows the review. When a call exits 1, do not dispatch or move on as if it had worked: its message names the reason (no free slot, an unmet or held dependency, a busy line, an overlapping write set, a status change that is not allowed). Pick another runnable task, wait for the blocker, or put the question to the user. A task whose dependency is skipped, or held on another line, stays queued and `summary` lists it under `[waits]` (a held dependency on the task's own line is met: its commit is on that branch); it is an end-of-run question, not something to start. Without the script, keep the queue table by hand as below.

## 7. Queue mode (`--queue`)

Run a long numbered task list unattended: clear tasks one commit each on an integration branch, risky tasks on held branches for a later cross-check, and every question collected for the end. Who starts it: only the user, by typing `/ap-parallel --queue <source>` (Codex `$ap-parallel --queue <source>`). Shared commands are generated as explicit-only skills, so a model cannot start this mode by itself; when a long list would fit it, the model proposes it in one line (number of tasks, lines, how many look risky, roughly how many agents) and waits for the user to type the command. Never start it unasked, and never treat silence as a yes.

### 7.1 Settings

Read `config/parallel.json` when it exists (the pack's defaults are in `templates/parallel.json`); a missing file or key takes the default below, so a project file written by an older pack works unchanged and gains each new setting at its default. Name the settings used in one line.

- `risky.paths` (globs) and `risky.keywords` (whole words, any case): a task whose write set matches a glob, or whose text names a keyword, is RISKY. Default: migrations, SQL, CI workflows, Dockerfiles, compose files, deploy scripts; keywords `migration`, `schema`, `deploy`, `security`, `permission`, `secret`, `authentication`. A project adds its own areas (money, an optimizer, billing).
- `max_lines` (default 6): lines that run at the same time.
- `autostart` (default `clear-and-held`): what starts without asking after the approval (section 7.5, *Autostart*). `clear-and-held`: the next task of every line, fixup tasks, prechecks, new lines in free slots and tasks whose wait ended, on clear and held lines; `clear`: the same on clear lines only, while each held line's next task, fixup or new held line waits for a yes; `off`: every new line, fixup task and task whose wait ended waits for a yes (the approved lines still run their tasks in order).
- `fill_slots` (default true): when a line runs dry or a slot is free, open a new line for an independent task that is waiting (section 7.5, *Autostart*). False: only the lines of the approved plan run.
- `review_each_task` (default true): every task's commit is reviewed by its review tier (section 7.2): low none, normal one review by the first ready external agent of the step `queue.task-review` in `config/agents.json` (`cross_check.py review`; the template: Codex, then Antigravity, then OpenCode), else the `reviewer` subagent, which is all a project without that file uses; high that plus a second review on the step `parallel.review-2` (section 7.5, `DONE`). False: every task is low.
- `review_routing` (default true): the reviewer's findings route themselves (section 7.5, *Review findings*). False: blocking findings become a fixup task and everything else goes to the notes, as before.
- `push`: `hold` (default) pushes nothing; `backup` pushes the clear integration branch after each reviewed task, as a backup only; `pr` pushes the clear integration branch when its line is done (every task committed, its reviews, fixups and prechecks finished) and opens its pull request to `pr_base` (GitHub: `gh pr create --base <pr_base> --head <branch>`; where that fails or the remote is not on GitHub, the end page gives the compare link and the reason). Held branches are never pushed by this mode. Nobody but the user merges; with `hold` and `backup` the user also opens the pull request.
- `pr_base` (default null: the branch the run started on): the base of the compare links in the end page and of the pull requests `push: pr` opens, and the branch a `waits_for` event is checked against.
- `worktrees_dir` (default null: next to the project, `../<project>-q-<line>`): where line worktrees go.
- `test_lock` (default null): a command prefix for the test commands that use the project's one shared database, port or service. Never for tests on a line's own resource (`line_env`), on a self-contained or disposable resource (a temporary folder, an in-memory or throwaway database) or that touch no shared resource: those run without it. The prefix always has an acquire timeout, so no agent waits forever, and its lock file is under `$(git rev-parse --git-common-dir)`, which every worktree of the repository shares (a path inside one worktree locks only that worktree): `flock -w 600 -E 75 "$(git rev-parse --git-common-dir)/<project>-tests.lock"`. A test command that exits 75 found the lock busy for 10 minutes: the agent reports BLOCKED with "lock busy for 10 min" instead of waiting longer. A line whose `line_setup` failed uses it for the tests its `line_env` would have isolated.
- `line_setup` (default null): a shell command the session runs in the line's worktree right after creating it, to make the line its own test resource (a database, a port, a cache folder). `line_teardown` (default null): the command that removes it when the line ends. `line_env` (default `{}`): environment variables every test command of the line runs with, such as the name of the line's database. All three take the placeholders `{line}` (the line name), `{line_id}` (the line name with every character other than a letter or digit replaced by `_`, for database and other identifiers), `{worktree}` (the line worktree's absolute path), `{project}` (the repository folder name) and `{run}` (the run id). Default: off; every line shares the project's test resources under `test_lock`.
- `checks` (default empty): commands each task runs before its commit, besides the tests it writes, such as a linter or a type checker.
- `prechecks` (default empty): read-only checks of a few seconds that the session runs right after a task's commit (section 7.5, *Prechecks*). Each entry: `paths` (globs matched against the files the commit changed), `keywords` (whole words or phrases, any case, matched against the task's text and its plan block, such as `"data check"` or `"§4"`), `agent` (a read-only subagent's name) or `command` (a shell command, run in the line's worktree), `timeout_seconds` (default 60) and `note` (what it checks, shown in the results). An entry applies when any of its `paths` or `keywords` matches; it has an `agent` or a `command`, not both.
- `constraints` (default empty): free-text rules every brief carries, such as "never migrate the shared database; test migrations only in a disposable one" or "docs in the same commit".
- `cross_check_command` (default `/ap-cross-check --ref {branch} --step queue.held-review`): the line the end page gives for each held branch; `{branch}` is replaced. Without `--step` the run takes the step `cross-check.second`.
- `wait_poll_minutes` (default 3): how often a fallback watcher checks a `waits_for` event (section 7.5, *Waiting tasks*).
- `max_groups_per_wave` (default 3): read by the default mode only (without `--queue`): how many groups of one wave run at once (section 3); the queue mode uses `max_lines`.
- `keep_days_done` (default 7) and `keep_days_stale` (default 30): the run folder (section 7.5, *Run folder*) of a finished run is removed this many days after its end; that of an unfinished run after this many days without a change.

### 7.2 Take and classify the list

Take the list as in section 1 and keep its IDs. For each task read what it touches and write one line: ID, write set, needs, and one class:

- **CLEAR:** nothing below applies; runs unattended.
- **RISKY:** matches `risky` (path or keyword), or touches what section 2 calls risky (schema or migration, security, permissions or secrets, a public API or contract, CI or deployment). Implemented on a held branch, never pushed, until the user's cross-check.
- **BLOCKED:** needs a user decision that the source or the project's recorded decisions do not answer. Not started; its question goes to the end.
- **EXTERNAL:** needs another person, data not in the repository, or access to production or another shared environment. Not started; goes to the end.

Give each CLEAR and RISKY task a review tier, as in section 2's tiers, from its own risk:

- **low:** a change of docs, comments or text only, or a few lines that its tests fully cover: no review, only the prechecks;
- **normal** (the default, also for RISKY tasks, whose held branch gets the user's cross-check later): one review on `queue.task-review`;
- **high** (a CLEAR task with a risk of section 2 that `risky` did not catch: a large diff, code the tests hardly cover, a public API or contract): two reviews, by two different agents.

A fixup task takes the tier of the task whose findings it fixes. With `review_each_task` false every task is low.

A task that needs a BLOCKED or EXTERNAL task's result is BLOCKED too. A task that needs another branch or pull request merged first (one outside this run) keeps its class and gets `waits_for: {"branch": "<branch>", "event": "merged"}` (with `"pr": <number>` when known) in the queue file; it starts when the event fires (section 7.5, *Waiting tasks*).

### 7.3 Lines

A line is one worktree and one branch; its tasks run one after another, one commit each, in the list's order. CLEAR tasks go to one integration line; split them into a few independent lines only when their write sets and shared resources (as in section 2) do not overlap. RISKY tasks go to held lines, one per risk area (such as `held-migrations`), split the same way; a held line holds only RISKY (held) tasks, and `queue_state.py init` refuses a line that mixes them. At most `max_lines` lines run at once; the rest wait. Line names use lowercase letters, digits and `-`. Shared outputs that every task touches (a changelog, a list of changes) are written by each task in its own line; say that the user resolves their merge conflicts when the lines meet.

### 7.4 Preflight and approval

Preflight as in section 3, except that `worktree.baseRef` does not matter: this session creates the line worktrees itself. The tracked tree is clean; run `git fetch origin`; the base is `origin/<pr_base>` when `pr_base` is set and the person named no other base (the current branch otherwise, which must not be behind its upstream); record the base commit and branch; each branch name is free (`git rev-parse --verify` fails) and each worktree folder is absent.

Show the plan in the user's language: the classification table (ID, class, review tier, line, why), the lines (branch, worktree, tasks in order), the BLOCKED and EXTERNAL tasks with the question each one waits on, the waiting tasks with their event, the settings used (with `autostart`, `fill_slots`, `review_routing`, the `line_setup` / `line_teardown` commands and `line_env` filled in for one line, and the prechecks), and the cost: one background agent per task plus its tier's reviews (none for low, one for normal, two for high: an external agent of `queue.task-review` or `parallel.review-2`, or a reviewer subagent) and one per agent precheck, at most `max_lines` lines at once. Run `python3 -B scripts/cross_check.py check --review --step queue.task-review` when a task is normal or high, and also `--step parallel.review-2` for high; it names the agent review would use, or the subagent the chain ends in. If it fails, say why. The user changes any tier in the approval. Ask for approval once (Claude Code: plan mode and ExitPlanMode; other clients: wait for a yes). The approval allows: creating the worktrees and branches, running `line_setup` and `line_teardown`, task agents committing on their line's branch, the reviews and prechecks, what `autostart` and `fill_slots` start, the watchers of waiting tasks, pushes of the clear integration branch only when `push` is `backup` or `pr`, and with `pr` one pull request per clear line to `pr_base` when the line is done. Nothing is merged, no held branch is pushed, and no other pull request is opened.

### 7.5 Run

**Run folder.** All bookkeeping of the run lives in one folder that survives a reboot: `$FLEET_HOME/runs/<run>/` (default `~/.claude-fleet/runs/<run>/`), never `/tmp`, the session's scratchpad or the repository. First run `P clean --days <keep_days_done> --stale-days <keep_days_stale>` (it removes the folders of old runs, never one that is running, and prints one line per removed run), then `P start --kind parallel-queue --project <repository folder name> --session "${CLAUDE_SESSION_ID}" --title "<source, a few words>" --total <number of tasks>`, then `P path --run ID`, which prints the folder and creates it. Without the script create `${FLEET_HOME:-$HOME/.claude-fleet}/runs/<project>-parallel-queue-<YYYYMMDD-HHMMSS>/` yourself. In it: `queue.md` (the queue file), `briefs/<ID>.md` (each brief as sent), `patches/` (the patches of the "fails on the old code" proofs), `reviews/<ID>.md` (each reviewer's and agent precheck's report) and `end.md` (the end page). Print the folder's path.

**Lines.** Create each line: `git worktree add <worktrees_dir>/<project>-q-<line> -b <branch> <base>`. Never use `git stash`: the stash list is shared by all worktrees. With `line_setup`, run it in the new worktree with the placeholders filled in; on success the line's test commands run with `line_env` (and without `test_lock` for the tests it isolates); on failure record the error in the queue file, give the line `test_lock` and the shared resources instead, and go on: the end page says so. When the line ends (every task done, failed or waiting on a question, its reviews, fixups and prechecks finished), run `line_teardown` with the same placeholders, only when its `line_setup` succeeded; a failure there is a note on the end page, not a failed line.

**Queue file.** `queue.md` holds the source, the brief's settings, the run id, the lines (with their test resources: own or shared), the waiting tasks with their event and watcher, and one table that is updated after every event (a dispatch, a report, a review, a precheck, a fixup, a question, an event that fired):

| line | ID | class | tier | status | commit | review | precheck | notes |
|---|---|---|---|---|---|---|---|---|

Statuses: queued, running, done, fixup, needs_decision, failed, blocked, external. Review: `—` for a low task, else the agent of each review and its findings. After each update print one progress line, such as `[queue] A 3/10 · B 2/6 · C done · questions 2`.

Progress (bookkeeping): write the run id into the queue file; then `P line --run ID <line> --title "<risk area or a few words>"` for each line and `P task --run ID <task ID> --line <line> --status <status> --title "<a few words>"` for each task (`queued`, with `--note "waits for <branch> merged"` for a waiting task; `blocked` or `external` for those classes, without `--line`). Every status change of the queue table also runs `P task --run ID <task ID> --status <status>`, with one difference: a task of a held line that is DONE gets `held` (done, waits for the user's cross-check), not `done`. In progress a fixup task is a new task ID (such as `AT-6b`) on its line with status `fixup`, then `done`. In the queue state only the batched low fixup is a new task (`add`); a blocking or fix-before-deploy fixup keeps the reviewed task's ID there (`record-review` moves that task to `fixup`; claim it again). When a review stopped for a decision (`needs_decision`) may go on, `release --status reviewing` and record the review. Each review (external or a reviewer subagent) runs `P review --run ID <task ID> running` when it starts and `P review --run ID <task ID> done --findings <number of blocking and fix-before-deploy findings>` when it reports. These review calls are the only review count the panel shows; it does not count reviewer subagents itself.

**Claude Code.** For the next task of each running line call the Agent tool in the background, without `isolation` (the line's worktree already exists), named `<line>: <ID>`, with the brief of section 7.6: the `task-implementer` subagent with the short brief when the project defines that agent, otherwise a general-purpose agent with the full brief. When it reports:

- `DONE`: check that the commit is on the line's branch (`git -C <worktree> log --oneline <prev>..HEAD`); record it. Run the matching prechecks (below). Unless the task is low, review the range `<prev>..<commit>` in the background by its tier. First the external review: pipe a brief (the range, the task's text and acceptance criteria, the line's `line_env`, and the request to rank findings blocking, fix before deploy or low, with the findings that need the user's decision apart) to `python3 -B scripts/cross_check.py review --step queue.task-review --ref <commit> --output <run folder>/reviews/<ID>.md` (it reads the commit, not the worktree, and goes along the step's chain by itself). Exit 0: the report is in `reviews/<ID>.md`, and stdout names the agent that wrote it; say which agent reviewed in the queue table. Exit 3 (the chain reached `subagent:reviewer`, or a project without `config/agents.json`) or 1 (no external agent answered; note why): start the `reviewer` subagent in the background on the same range in `<worktree>` with the same brief and the path `reviews/<ID>.md` for its report. A high task also gets, at once, the same command with `--step parallel.review-2 --output <run folder>/reviews/<ID>-2.md`; if both answers came from one agent (the first chain fell back to it), rerun the second with `--second` set to the next agent of `parallel.review-2` that the first did not use; when none is left, or it exits 3 or 1, the `reviewer` subagent gives the second review. Never two reviews by the same agent: if both would be the subagent, run it once and say so. Each review counts in `P review`; route the findings of both. Run `P review --run ID <task ID> running` when the review starts and `P review --run ID <task ID> done --findings <N>` when its report is read. Start the line's next task at once (after `release --status reviewing`); the review and the prechecks read committed history only. A fixup from that review waits until the line's running task ends and then goes before the line's next task. Route the findings (below). With `push: backup`, push the clear line's branch after its review; with `push: pr`, push it and open its pull request once the line is done (section 7.1).
- `NEEDS_DECISION`: record the question; the line goes on with tasks that do not need it. Ask at once only when the line has nothing left to run; otherwise the question waits for the end.
- `BLOCKED` ("lock busy for 10 min": `test_lock` stayed busy past its acquire timeout; nothing was committed; its edits may be saved as `patches/<ID>-blocked.patch`): record it as `blocked` with the reason; start the task once more, naming that patch in its brief, when its line has nothing else to run; a second BLOCKED goes to the end page as failed with the reason.
- `FAILED`: record why; go on with tasks that do not need it.

**Autostart.** With `autostart` other than `off`, never wait for the user between tasks: after every task end the next task of that line starts at once, and a fixup task, a precheck or a task whose wait ended starts as soon as it may. With `fill_slots`, when a line runs dry or fewer than `max_lines` lines run, open a new line (worktree from the run's base, or from `origin/<pr_base>` after a `git fetch` for a task whose wait ended) for a waiting task that is independent: its needs are met, and its write set and shared resources do not overlap any running line (as in section 2). Report each start in one line, such as `[queue] started E-3 on new line E (slot 4/6; no overlap with A, B, C)`. Never start automatically, whatever the setting: a BLOCKED or EXTERNAL task; anything that needs a push or a pull request (other than the clear line's push with `push: backup` and its push and pull request when the line is done with `push: pr`), or a merge; a write on a shared environment such as staging, or anything on production; a task whose write set or shared resources overlap a running line; a new scope the source does not hold. These wait for a yes or for the end. With `autostart: clear`, held lines are started and continued only after a yes; with `off`, every new line, fixup task and task whose wait ended waits for a yes.

**Review findings.** With `review_routing` the reviewer's findings route themselves: each blocking or fix-before-deploy finding becomes a fixup task, the next one in the same line (status `fixup`), briefed with the findings and the reviewer's report path; the low findings of the line's tasks are batched into one fixup task at the end of the line (after the line's last review: `add <ID>b --for <IDs> --title "low findings"`, `--write` when it touches files outside their write sets; it takes status `fixup` on their line and ends held on a held line); a finding that needs a user decision becomes an end-of-run question. A fixup task's commit is reviewed like any task, and a fixup is never started for a finding the user has to decide. Without `review_routing`, a blocking finding becomes a fixup task, a decision becomes a question and the rest go to the notes.

**Prechecks.** After each task's commit, and before the line counts as done, run every entry of `prechecks` that applies: one of its `paths` matches a file of `git -C <worktree> diff --name-only <prev>..<commit>`, or one of its `keywords` appears in the task's text or its plan block. A `command` runs in the line's worktree with the line's `line_env`, under `timeout <timeout_seconds>`; exit 0 is GO, anything else (a timeout too) is BLOCKED with the last lines of its output. An `agent` runs as a background subagent told the commit range, the worktree, the entry's `note`, the time limit and to end with `PRECHECK: GO | BLOCKED` and the reason; its report goes to `reviews/<ID>-precheck.md`. Prechecks are read-only: they never change files, commit, push or write to a database or service, and never touch production; a shared environment (staging) only through a read-only role, and only when the entry says so. Record the result in the queue table's precheck column and with `P task --run ID <task ID> --status <its status> --note "precheck <note>: GO|BLOCKED"`. A BLOCKED result turns the task into `needs_decision` with the reason as its question: the line goes on with tasks that do not need it, and the question waits for the end unless the line has nothing else to run.

**Waiting tasks.** A task with `waits_for` starts by itself when its event fires; never ask the user to poll. Watch it in this order: (1) the client's event mechanism, when it has one (Claude Code: a pull request subscription or GitHub notification the session can receive); (2) a background watcher that re-invokes this session when it ends: Claude Code's `Monitor` with an until-loop, else a background `Bash` command, such as `until [ "$(gh pr view <pr or branch> --json state -q .state)" = MERGED ]; do sleep <wait_poll_minutes * 60>; done` (without a pull request: `git fetch -q && git merge-base --is-ancestor origin/<branch> origin/<pr_base>`); (3) a client without either checks the event after every other event of the run and at the end. Write the watcher (kind, command, started at) into the queue file. When the event fires, the task starts as *Autostart* allows, from `origin/<pr_base>` after a `git fetch`; one that needs a running line's result also waits for that line, and one whose branch was closed without a merge becomes a question.

**Other clients.** Run the tasks one after another in this session, in the line worktrees, with the same brief, queue file and prechecks; review each commit by its tier with `cross_check.py review` as above, and only when it exits 3 or 1 by reading the diff yourself.

### 7.6 Task brief

Fill one of the two briefs for each task, save it as `briefs/<ID>.md` in the run folder; leave out a line whose setting is empty. `Test env` is the line's `line_env` with its placeholders filled in, and only while the line's `line_setup` succeeded (or there is none); `Test lock` is left out for the tests that env isolates, and applies only to tests that use the shared resource. Write each brief with the file tools, not a shell heredoc: with fleet-board installed, its guard denies a shell command whose text names the fleet control folders after a writing word, even when the file goes elsewhere. When a task edits text that names them (a changelog, the fleet-board docs), add the constraint "edit files with the file tools, not the shell".

**With the `task-implementer` subagent** (the pack ships it in config/agent-pack.json; a project with its own copy of that file has it once it merged the agent in). The agent carries the rules of the full brief, so the brief names only the task and its frame:

```
Task <ID> (from <source>): <task text>
Acceptance: <the task's criteria>
Plan and decisions: <paths or sections>
Worktree: <worktree>   Branch: <branch>
<held line only:> This branch is HELD: it is reviewed by a cross-check later and is never pushed.
Run folder: <run folder> (save the patch of the "fails on the old code" proof as patches/<ID>.patch there)
Test env: <NAME=value ...> (set them on every test command)
Test lock: <test_lock> (only for tests that use the shared resource; exit 75 = lock busy for 10 min: report BLOCKED)
Checks: <checks>
Constraints: <each constraint>
Commit trailer lines: <commit trailer lines from this session's instructions>
```

**Full brief**, for a client or project without that agent, and for tasks run in this session:

```
You implement ONE task as ONE commit on branch <branch>, in the worktree <worktree>; work only there. Earlier tasks of
this line may already be committed on it. Other agents work in parallel in other worktrees.
<held line only:> This branch is HELD: it is reviewed by a cross-check later and is never pushed.

Task <ID> (from <source>): <task text>
Acceptance: <the task's criteria>

Read first: the task's source and its decisions; the project's AGENTS.md and the rules for the files you touch.
File and line references in the task may be stale: check the current code.

Stop and report STATUS: NEEDS_DECISION with the question, changing nothing (revert your own uncommitted edits with
git checkout -- <files>), when the task needs a user decision nothing recorded answers, another person's answer or
data, access to a shared or production environment, or a prerequisite that is not there. Never guess.

Shared resources:
- Run every test command with these environment variables set: <line_env NAME=value ...>.
- Run every test command that uses the shared database, port or service as: <test_lock> <command>; tests on the line's own
  resource, on a disposable resource or on no shared resource run without it. Exit 75 means the lock stayed busy for
  10 minutes: stop and report STATUS: BLOCKED with "lock busy for 10 min", never wait longer.
- Never use git stash. Do not touch other worktrees or the main checkout. Do not push.
- To wait for a process, wait on its PID or an output file; never pgrep -f or pkill -f with a pattern that also appears
  in your own command (it matches itself and never ends).
- <each constraint>

Rules: the smallest change that meets the acceptance criteria, in the existing style. Tests that fail on the old code
and pass on the new: prove it by setting your change aside with a patch file saved as <run folder>/patches/<ID>.patch
and git apply, not stash. Run the checks: <checks>. Update the documentation the change makes stale in the same
commit. Commit with the hooks on, the message per the project's commit rules, ending with: <commit trailer lines from
this session's instructions>.

Report: STATUS: DONE | NEEDS_DECISION | BLOCKED | FAILED; commit SHA and subject; files changed; tests added and the proof they
failed before; checks run with results; assumptions and recommendations followed; anything left open.
```

### 7.7 End

When every line is finished, or waits only on questions or events, write one page in the user's language and save it as `end.md` in the run folder:

- per line: branch, worktree, each commit (SHA, ID, subject), review state, precheck results, notes, and its test resources (own, or shared after a failed `line_setup` with the error; a failed `line_teardown`);
- what started automatically, in one line per start;
- clear lines: pushed or not; for a line whose pull request this run opened (`push: pr`), its link, for the user to merge; otherwise a compare link from `git remote get-url origin` to `pr_base` (GitHub `<repo>/compare/<pr_base>...<branch>`, GitLab `<repo>/-/compare/<pr_base>...<branch>`), and the user opens the pull request;
- held lines: the ready line `cross_check_command` with the branch filled in, for the user to run;
- every question in one place, each standing on its own as in section 5: the task, what blocks, options with their consequences, a recommendation; the BLOCKED and EXTERNAL tasks, the decisions from reviews and the BLOCKED prechecks among them;
- tasks still waiting for an event, with the event and the watcher that will start them;
- tasks failed or not started, with the reason, and the path of the run folder with its queue file.

Offer a handoff with the shared `ap-handoff` command that carries the queue table. Do not remove the worktrees; list them (`git worktree list`). Progress: once no watcher is left, `P finish --run ID --keep-days <keep_days_done>` (`--status stopped` when tasks are left not started); it prints the run folder and the date after which `clean` removes it (the next queue run's `clean` does that); put that line on the end page. While a watcher is left the run stays open: when it fires, start the task, update the queue file and the end page, and finish the run after its last task.
