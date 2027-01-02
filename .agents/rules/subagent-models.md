---
description: Pick the cheapest model that fits each subagent, and give every wait loop a deadline
alwaysApply: true
---

# Subagent models

- Pick the cheapest model that fits: Haiku for lookups, file and code search, fetching or summarising pages, listings; Sonnet for running tests and checks, docs sync, mechanical edits with clear acceptance criteria, normal-risk reviews; Opus only for design, risky or cross-cutting implementation, high-tier reviews, or when the user asks.
- Typed agents carry their own model (config/agent-pack.json: ap-explorer Haiku, ap-docs-sync, ap-test-runner and ap-verifier Sonnet, ap-reviewer and ap-security-reviewer Sonnet at effort high, ap-task-implementer Opus). Never pass a stronger `model` than the agent's own unless the user asked; a weaker one is fine. A direct `ap-task-implementer` call takes the `/ap-parallel` tiers: `model: "sonnet"` for a low or normal task (local, acceptance set by tests; a normal task gets a review after it), its Opus default only for a high one (migrations, money, auth, cross-cutting) or when the user asks; `tier_models` in config/parallel.json sets the `/ap-parallel` models. A run that fixes review or cross-check findings gets `model: "sonnet"` at every tier when each finding names the place and the expected result; when one lacks either or needs a design choice, the run takes its tier's model. Its review keeps the source task's tier.
- A general-purpose agent always gets an explicit `model`. In Claude Code, scripts/agent_model_guard.py denies calls that break these two bullets.
- Every wait loop (`until`/`while` polling) has a deadline, such as `timeout`, and does not hide the polled command's errors with `2>/dev/null`: an unsupported flag then loops forever.
