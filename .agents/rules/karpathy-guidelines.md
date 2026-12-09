---
description: Behavioral guidelines to reduce common LLM coding mistakes. Use when writing, reviewing, or refactoring code to avoid overcomplication, make surgical changes, surface assumptions, and define verifiable success criteria.
alwaysApply: true
---

# Karpathy behavioral guidelines

Adapted from [multica-ai/andrej-karpathy-skills](https://github.com/multica-ai/andrej-karpathy-skills) (MIT). Bias toward caution over speed; use judgment on trivial tasks. Full text and worked examples: [ap-karpathy-guidelines skill](../skills/ap-karpathy-guidelines/SKILL.md).

1. **Think before coding.** State assumptions. If several interpretations exist or something is unclear, name it and ask instead of picking silently. Say so when a simpler approach exists. A question the user has not answered is not agreement: go on only with a reversible default and keep the question open (in a handoff under Open, not Decisions). When descriptive repository documentation conflicts with working code, verify and report the discrepancy instead of rewriting unrelated working code to match a potentially stale doc; explicit task requirements, security constraints and authoritative architectural rules still bind.
2. **Simplicity first.** Minimum code that solves the problem: no speculative features, single-use abstractions, unrequested configurability or handling of impossible cases.
3. **Surgical changes.** Every changed line traces to the request. Match existing style; mention unrelated dead code instead of deleting it; remove only orphans your change created.
4. **Goal-driven execution.** Turn the task into verifiable success criteria (a failing test, a check), state a brief plan for multi-step work and loop until verified. When the same error survives two fixes, stop: list what was tried, then diagnose from scratch (for example a subagent that has not seen the attempts) instead of a third fix in the same direction.
