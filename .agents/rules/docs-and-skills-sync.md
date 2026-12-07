---
description: Keep documentation current with every change and run the pre-push gate
alwaysApply: true
---

# Documentation synchronization

When behavior, configuration or workflows change, update existing documentation in the same change set. Do not invent product documentation trees. Shared notes under docs/agent-memory/ are separate from product documentation; a note-only edit updates the shared-note index without duplicating its content in README.

Before finishing or committing, scan the diff, update the relevant docs, rules and skills, and run the tests. Before every push or PR, follow .agents/skills/ap-docs-sync-before-push/SKILL.md and emit its gate report; write every commit message as in its "Commit message" section. Never push with known drift.

Wiki content: use the wiki skill; do not duplicate product documentation or agent configuration there.

Never commit secrets, tokens or .env files, or put them in rules, skills, memory or the wiki.
