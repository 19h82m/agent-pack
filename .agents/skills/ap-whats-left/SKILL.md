---
name: ap-whats-left
description: "Report what is left to do: the open items of every handoff (or those for a topic) and the open issues of the project's tracker, with traces of what later commits, handoffs and closed issues closed, and uncommitted changes"
---

Use the user's task input as command arguments; interpret $ARGUMENTS as that input.

Report what is left. Optional topic: $ARGUMENTS

0. Run `python3 -B scripts/search_index.py whats-left` (add `--full` when the user asks for every line; each block is cut to 10 lines by default). It syncs the tracker and prints, in this order: **Waiting on you** (open issues labelled `waiting:user`), **Stale work** (issues in progress without a live claim and without an update for `stale_days` of `config/tracker.json`, default 7, and Unverified items that two or more handoffs carry) and **Since last time** (issues new, closed, with a changed board Status or with new comments since the previous run; the first run says so). Show these blocks first, as printed. When it fails, say so in one line and go on: it replaces nothing below.
1. Run `python3 -B scripts/sessions.py handoffs` (with a topic: `--topic 'TOPIC'`). It prints every dated handoff in `docs/agent-memory/sessions/` by date, those of one date in the order Git added them (or those whose file name, title or Goal match the topic) with its branch and commit, Goal, Open, Unverified, Done, Decisions and Next step. If no handoff matches the topic, say so; then `python3 -B scripts/sessions.py --memory search --limit 0 'TOPIC'` may name handoffs that mention the topic only in their text (results starting with `handoff:`) and earlier native sessions, as traces only. Do not open whole native sessions with `show` here; mention their IDs instead.
2. For each Open and Unverified item, look for a trace that it was closed:
   - in a later handoff: its Done names it, or its Open carries it on (then report the item once, with the newest handoff that has it);
   - in a later handoff's Decisions: "Dropped: <item>" (the user dropped it) or "Closed per user: <item>" (closed on the user's word, not checked). These are written by `ap-one-by-one` under any topic, so with a topic also run `python3 -B scripts/sessions.py handoffs` once without `--topic` and read the Decisions of every later handoff;
   - in the commits since the handoff's commit: run `git log --format='%h %ad %s%n%b' --date=short <oldest handoff commit>..HEAD` once and read the subjects and bodies (`Why:`, `Verified:`, `Not verified:` and `Handoff:` lines help). If a handoff's commit is not in this branch's history (`git merge-base --is-ancestor <commit> HEAD` fails, or the commit is unknown), say so and read the commits since its date instead (`git log --since='<Date> 00:00' --format='%h %ad %s%n%b' --date=short`; without the time git takes the current time of day on that date), as well as the later handoffs.
   - in the tracker: an item that names an issue (`#N`, or `-> #N` when a handoff moved it there) follows that issue. Run `python3 -B scripts/sessions.py issues --progress` and `python3 -B scripts/sessions.py issues --closed-since <oldest handoff Date>` once each (step 3); an issue in the closed list is a trace ("closed #N <date>"), an issue still open keeps the item open, reported once under that issue.
   Call an item "likely closed in <commit, handoff or issue>" only with a short quote of that trace; an item without a clear trace stays open. Do not decide more than the trace shows.
3. Issues: the two `sessions.py issues` runs of step 2 (without a topic, run them anyway). `--progress` adds each open issue's state from Git and the tracker: `not started`, `in progress (<branch>)`, `merged into <branch>, not in <base>` (waiting for the merge), `PR #N open (<checks>)` or `merged into <base>, issue still open` (the issue should have been closed); trust it over a claim or a handoff for where the work stands. Their `#` lines name the tracker; when one says `none` or `Incomplete`, say so in one line and go on with what was read: a missing tracker is not an empty backlog. With a topic, keep the issues whose title matches it. Do not create, edit or close issues here.
4. Run `git status --short` and name uncommitted changes.
5. Run `python3 -B scripts/check_memory.py` and give its warnings for notes that concern the open items or the topic (for example "files in Paths changed after the note was last validated": the note needs checking again, it is not known to be wrong).
6. Answer with the three blocks of step 0 first (a block that is not printed is empty; leave it out), then:
   - **Open:** the items without a trace, each with its handoff and date (and its issue when it names one), in the order to do them;
   - **Issues (backlog):** the open issues no handoff item names, one line each with number, title, state (from `--progress`) and labels, highest priority label (P0 first) first; give the count when there are more than 15 and list the first 15;
   - **Likely closed:** each item with the commit, handoff or closed issue and the quote, for the user to confirm;
   - **Dropped:** each item with the handoff that dropped it, in one line;
   - **Closed per user, to verify:** each item with its handoff and date; when a commit or a later handoff now shows it done, quote that trace and call it verified;
   - the Next step of the newest handoff (of each one, when several share the newest date), uncommitted changes and memory warnings.
   Do not start that work unless the user asks.
