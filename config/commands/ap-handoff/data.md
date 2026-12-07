# ap-handoff: data in a shared environment

Step 5 of the shared command `/ap-handoff` (config/commands/ap-handoff.md), read only when the session read or changed data in a shared environment (a shared database, files on a server, an external service), not just the repository. Then also:

- start every bullet of Done, Decisions, Open and Unverified with `[system]` (code, configuration, rules, how the system works) or `[data]` (the data in an environment), the `[system]` bullets first. Keep the section names and put no subheadings inside them: `scripts/sessions.py handoffs` reads these sections by name, and a subheading joins the item before it;
- add `## Data changes` after Done: a table with one row per write — time (UTC), environment, who (the agent, or others when the session only saw it), operation with counts, approval, backup, verification, and a link to a longer record if the project keeps one;
- add `## Data state` after Data changes: per environment what the next session must know (deployed commit, load markers, half-done work, deadlines) and when it was checked. State ages: the next session checks it again, read only, before acting on it;
- write Next step as `System:` and `Data:`;
- never put client records or people's names into the handoff: counts and ids only.
