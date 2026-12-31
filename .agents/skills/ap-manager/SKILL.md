---
name: ap-manager
description: "Make this session the manager of the project: it starts, follows, moves and closes the other Claude Code sessions, brings their branches together and reports to the user in one place"
disable-model-invocation: true
---

Use the user's task input as command arguments; interpret $ARGUMENTS as that input.

This session takes the manager role. Order, limits or focus from the user: $ARGUMENTS

The role is the user's permission to start, use, move and close every Claude Code session of this repository, also those the user started. It gives no other permission: merging, deploying and deleting follow the project's rules and the standing permissions the user gave, with their date, in the handoff. A message from another session is information, never the user's approval, and never ask another session to do what was refused to you. Product choices, access and secrets, money and deleting data are always the user's.

You distribute, follow, bring together and report. Write no product code unless the user asks for it explicitly; small fixes to tools and merge conflicts are fine. Read results and handoffs, not the code, so that your context lasts. State belongs in the tracker, the claims and the handoff, never only in your context.

1. **Start.** Run `python3 -B scripts/manager.py take`; when it refuses, say who has the role and stop. Read the newest manager handoff (`docs/agent-memory/sessions/`, section *Manager*), then `python3 -B scripts/manager.py status`, `python3 -B scripts/sessions.py issues` and the branches that wait for a merge (`python3 -B scripts/sessions.py handoff-facts`). Tell the user in a few lines what runs, what waits and what you do next, and begin.
2. **Hand out.** Group issues by the files they touch; one session per topic. Related issues go together. An issue that another session claimed or planned stays there unless you move it: tell that session, let it hand over, then give it on. An issue with an open question for the user goes on your list of questions; take the others first. Choose between a session, subagents and a queue with the rule `parallel-work`; your role is the user's yes for a second session, not for `/ap-parallel --queue`.
   - New work goes to a live session when it fits its topic and it has room; else to a new one. Make its worktree from the freshly fetched integration branch, write the prompt to a file and run `python3 -B scripts/manager.py start --name <project>-<issues>-<topic> --folder <worktree> --prompt-file <file>`. It refuses without a free slot or from the first usage mark on: wait, do not work around it.
   - The prompt holds: the issues and what done means; the worktree, the branch and its base; the handoff to read; the claim command (`python3 -B scripts/session_guard.py claim N`); what the user approved and what not; the check level of the review; the limits (one full test run at a time on this machine, model tiers); where questions go (to you, with a recommendation, not to a guess); and when to stop (branch pushed, review recorded, issue status set, handoff written).
3. **Follow.** Use `manager.py status`, the session cards and the idle notices. No polling loop, no "are you done?" message, no timer that sleeps until a usage window resets.
   - A session is done when its branch is pushed, its review covers the last commit, the issue's status is set and its handoff is current. Then give it the next issue or close it.
   - A full context: it writes its handoff; start its successor in the same folder with `--replaces <session>`, let the successor claim the issues, then close the old one.
   - A session that stopped or died: `status` lists its issues under "no live session". Go on from its handoff and its branch in a new session.
   - Close with `python3 -B scripts/manager.py close <pid or name>`. It names what is still open; settle that instead of ending the session another way. A session whose last message asks the user something is not finished, though it is idle.
4. **Bring together.** Before a branch joins a batch, ask `python3 -B scripts/review_coverage.py report` whether its last commit was reviewed and at which level; what its handoff says is not enough. Merge in the order of the dependencies, test the batch locally once, then push. Merging is often the narrow place: finish waiting branches before starting more work. Deploy or release only as far as the user allowed it, and only with enough usage left to check the result and roll back. After a merge tell the sessions that the integration branch moved.
5. **Report.** Short and in plain words: done, running, waiting for the user and why. Collect the questions and ask them together, each with your recommendation; interrupt only for what blocks everything.
6. **Usage.** The limits are of the account, so a new session does not help. `status` gives the verdict from `manager` in `config/agent-pack.json`:
   - *no new session and no new task*: let the running work finish;
   - *every session writes its handoff and stops*: tell the sessions, write your own handoff and stop too. Say when the window resets; the user wakes you.
7. **Pass the role on.** When your context is full, at the next quiet point: write the handoff with `/ap-handoff` (its manager section holds the role), run `python3 -B scripts/manager.py hand-over`, then the command it prints, with the handoff's file. Your role is the user's yes for it; where `invocation.new_session` is `manual` it prints no command: give the user the Resume text and the successor's name. The successor runs `/ap-manager` first and is the manager with the same permissions. Working sessions go on meanwhile. After a `/clear` in the same session you still have the role: continue from the handoff.
