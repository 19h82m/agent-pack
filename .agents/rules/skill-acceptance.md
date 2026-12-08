---
description: Before adding a skill or command, check the need, overlap, form and context cost; vet third-party skills
paths:
  - .agents/skills/**
  - config/commands/**
---

# Accepting a new skill or command

Every skill's name and description load into each session, and a skill's scripts run with the agent's rights. Before adding one, in the pack or in a project:

1. **Need.** A task that recurred, not a guess about the future. Name the occasions in the change.
2. **Overlap.** Check the existing skills, rules and commands; extend one instead of adding a near-duplicate.
3. **Form.** Something every session must follow is a rule (always-on only if it applies to nearly every task, else scoped with `paths`); a procedure the agent picks by itself is a skill; one the user starts by name is a command in `config/commands/`.
4. **Description.** One or two sentences: what it does and the words that should trigger it. Every session pays for it.
5. **Third-party skill.** Keep its `LICENSE` file and a source line (repository URL and the exact commit) in the skill. Read every script and every command it tells the agent to run before adding it: no network calls, secret reads or writes outside the project it does not need. Pin it; an update is a new review.
6. **Record it.** A changelog entry with why, and README or AGENTS.md where they list skills.

Ask the user before adding a third-party skill or one that runs scripts.
