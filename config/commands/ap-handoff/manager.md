# The manager's handoff

Only the session that holds the manager role (`python3 -B scripts/manager.py status` marks it) adds this section, after *Goal*. Sessions, branches and questions go here once; *Open* and *For the user* do not repeat them. *Work in flight* is what runs inside the manager's own session: other sessions go on by themselves, so they do not belong there.

```markdown
## Manager

This is the handoff of the manager session <project>-Manager[-N].

Order of work: <what comes next and why, with #N>

| Session (name, pid) | Issues | Branch, folder | Its handoff | State, and what it waits for |
|---|---|---|---|---|
| <from `manager.py status`> | | | | |

Ready branches: <branch @ commit, reviewed commit and level from `review_coverage.py report`, order of the merge; or None.>

Standing permissions:
- <YYYY-MM-DD: what the user allowed without asking, in their words, and its limits; copied on until the user takes it back; or None.>

Questions for the user:
- <question, your recommendation, what waits for it; or None.>

Promises to other sessions:
- <who was told what; or None.>
```

The Resume text begins with: `You are the next manager session of <project>: first read config/commands/ap-manager.md and follow it.` (An agent cannot start `/ap-manager` itself: the command is explicit-only.) Then what step 4 asks for.
