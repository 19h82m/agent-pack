---
description: With two or more tasks, pick the form of parallel work and propose it before starting
alwaysApply: true
---

# Form of parallel work

When a session starts with two or more tasks, a handoff leaves several or an added task brings the open ones to two or more, the main session picks the form and says it in one short message, unasked. Use what the issues and the handoff already say; do not explore the code only for this. A form the user already named stands. Subagents skip this rule.

Group first: tasks that share files or need each other's result are one group, built in order. Leave out tasks that wait for a decision. Then take the first form that fits:

| Form | When | Start |
|---|---|---|
| One session | 1-2 small tasks, or all in one group | without asking |
| Subagents of this session | clear, separate tasks beside the session's own work, at most `max_groups_per_wave` | without asking |
| A second session with its own handoff | a long group built in order, or one that needs drawings or answers from the user, while this session has other work | after the user's yes |
| `/ap-parallel --queue` | 10 or more clear tasks, and the user wants them done unattended | only when the user types the command |
| `/ap-parallel` | 3 or more clear groups of one plan, no decisions on the way | after the user's yes |
| One session, the groups in order | none of the above | without asking |

- Limits come from `config/parallel.json`: `max_groups_per_wave` (subagents and `/ap-parallel`), `max_lines` (`--queue`).
- A proposal names the form, which group goes where, why, and the cost: each subagent, worker or session has a context of its own, and reviews come on top.
- With two sessions, each handoff names its own tasks and the other's worktree; one session alone integrates and writes to shared environments.
- `/ap-cross-check` (a second opinion on one task) and `/ap-one-by-one` (decisions with the user) do not split work.
