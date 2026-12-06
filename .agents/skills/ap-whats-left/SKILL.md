---
name: ap-whats-left
description: "Report what is left to do: the open items of every handoff (or those for a topic) with traces of what later commits closed, and uncommitted changes"
disable-model-invocation: true
---

Use the user's task input as command arguments; interpret $ARGUMENTS as that input.

Report what is left. Optional topic: $ARGUMENTS

1. Run `python3 -B scripts/sessions.py handoffs` (with a topic: `--topic 'TOPIC'`). It prints every dated handoff in `docs/agent-memory/sessions/` by date, those of one date in the order Git added them (or those whose file name, title or Goal match the topic) with its branch and commit, Goal, Open, Unverified, Done, Decisions and Next step. If no handoff matches the topic, say so; then `python3 -B scripts/sessions.py --memory search --limit 0 'TOPIC'` may name handoffs that mention the topic only in their text (results starting with `handoff:`) and earlier native sessions, as traces only. Do not open whole native sessions with `show` here; mention their IDs instead.
2. For each Open and Unverified item, look for a trace that it was closed:
   - in a later handoff: its Done names it, or its Open carries it on (then report the item once, with the newest handoff that has it);
   - in a later handoff's Decisions: "Dropped: <item>" (the user dropped it) or "Closed per user: <item>" (closed on the user's word, not checked). These are written by `ap-one-by-one` under any topic, so with a topic also run `python3 -B scripts/sessions.py handoffs` once without `--topic` and read the Decisions of every later handoff;
   - in the commits since the handoff's commit: run `git log --format='%h %ad %s%n%b' --date=short <oldest handoff commit>..HEAD` once and read the subjects and bodies (`Why:`, `Verified:`, `Not verified:` and `Handoff:` lines help). If a handoff's commit is not in this branch's history (`git merge-base --is-ancestor <commit> HEAD` fails, or the commit is unknown), say so and read the commits since its date instead (`git log --since='<Date> 00:00' --format='%h %ad %s%n%b' --date=short`; without the time git takes the current time of day on that date), as well as the later handoffs.
   Call an item "likely closed in <commit or handoff>" only with a short quote of that trace; an item without a clear trace stays open. Do not decide more than the trace shows.
3. Run `git status --short` and name uncommitted changes.
4. Run `python3 -B scripts/check_memory.py` and give its warnings for notes that concern the open items or the topic (for example "files in Paths changed after the note was last validated": the note needs checking again, it is not known to be wrong).
5. Answer with:
   - **Open:** the items without a trace, each with its handoff and date, in the order to do them;
   - **Likely closed:** each item with the commit or handoff and the quote, for the user to confirm;
   - **Dropped:** each item with the handoff that dropped it, in one line;
   - **Closed per user, to verify:** each item with its handoff and date; when a commit or a later handoff now shows it done, quote that trace and call it verified;
   - the Next step of the newest handoff (of each one, when several share the newest date), uncommitted changes and memory warnings.
   Do not start that work unless the user asks.
