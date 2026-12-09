# final-result.md — the plan after a cross-check

Written by the agent of the session that started `/ap-cross-check`, from the last results of both agents and its own check of every point that becomes a task in the sources. It is the only file of the run kept in Git, so it stands on its own: no point may need `00-…` to `NN-…` to be understood. Write it in the language of the run's files (`language` in config/cross-check.json, else English), with terms, identifiers and IDs untranslated; text quoted from the task stays as it is. What the session says to the person, including the plan it asks them to approve, is in the person's language.

Sections, in this order:

1. **Header** — the task in one line; run folder; checked commit (and whether uncommitted changes were applied); models and effort of both agents; the usage table of `status` (each agent's time, tokens, cost and steps), the run time and the points per round; why the rounds stopped (no dispute after round k, or all N rounds).
2. **Tasks** — only points this session confirmed in the sources (every point that becomes a task is checked here, agreed, disputed or marked new in the last round). Each one: ID(s) → checked scenarios → evidence (file:line at the checked commit) → defect or unresolved rule → consequences → proposed change → acceptance criteria. Who found it (which agent or both) and how this session confirmed it (file read, test run). Order them so that a task comes after the ones it depends on.
3. **Decisions and questions** — for the person or the requirements owner, with the IDs they block. Points still disputed after the last round that evidence could not settle go here too, each with both positions in one line, and points the sources contradict, with the reason.
4. **Unverified** — points this session could not confirm in the sources (including unconfirmed points marked new in the last round), and what was not run (tests, database, browser). Say how to check each.
5. **If the code has moved** — when HEAD is no longer the checked commit (the `code moved` line of `status`): the files of the tasks changed since (`git diff --name-only <commit> HEAD`); otherwise "None."
