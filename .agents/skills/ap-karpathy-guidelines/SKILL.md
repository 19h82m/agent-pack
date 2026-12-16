---
name: ap-karpathy-guidelines
description: Behavioral guidelines to reduce common LLM coding mistakes. Use when writing, reviewing, or refactoring code to avoid overcomplication, make surgical changes, surface assumptions, and define verifiable success criteria.
disable-model-invocation: true
license: MIT
---

# Karpathy Guidelines

Behavioral guidelines to reduce common LLM coding mistakes. Adapted from [multica-ai/andrej-karpathy-skills](https://github.com/multica-ai/andrej-karpathy-skills) (MIT). Merge with project-specific instructions as needed.

Source: https://github.com/multica-ai/andrej-karpathy-skills at commit 4f6e050640cb6039c3320774b8a7521684e135f2 (2026-01-29), the last upstream change of `skills/karpathy-guidelines/SKILL.md` and `EXAMPLES.md` (unchanged through 2c606141936f1eeef17fa3043a72095b4765b9c2, checked 2026-12-08); this file and examples.md are adapted.

The always-on rule `karpathy-guidelines` is the short version. It is `.agents/rules/karpathy-guidelines.md` here, but a project may keep its own copy under the same name in a subfolder (bootstrap then does not install the pack copy), so look for that name under `.agents/rules/`. This file is the full text. Read it, and [examples.md](examples.md), when reviewing a bloated, drive-by, or over-abstracted diff, or when applying the guidelines to a non-trivial change. Do not load it for trivial one-liners.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them — don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

A question the user has not answered is not agreement. When the user replies to something else, or not at all, go on only with a reversible default, say which default you took, and keep the question open. Never record the default as the user's decision: in a handoff it goes under Open, not Decisions.

When descriptive repository documentation conflicts with working code, verify and report the discrepancy instead of rewriting unrelated working code to match a potentially stale doc; explicit task requirements, security constraints and authoritative architectural rules still bind.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

Before writing new code, pick the first option that fully satisfies the accepted requirements:

1. Remove unnecessary scope (without dropping approved acceptance criteria).
2. Reuse an existing project implementation (helper, service, component).
3. Use the standard library or native platform feature.
4. Use an already-installed dependency.
5. Write a small, readable inline implementation.
6. Add a new abstraction or dependency only when justified.

Never simplify away correctness, security, trust-boundary validation, architectural rules or acceptance criteria.

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

When a simple implementation has a known, deliberate limit that is acceptable today, document it next to the code with an upgrade trigger:

```
# shortcut: <current limitation>; <upgrade trigger>
```

Keep long-lived architectural decisions in `docs/agent-memory/`; use `shortcut:` for local engineering tradeoffs right where the code lives.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it — don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

When the same error survives two fixes, the diagnosis is probably wrong, not the fix. Stop and list what was tried and why each attempt failed. Then find the cause from scratch, for example with a subagent that gets only the error and the code, not the earlier attempts. Do not make a third fix in the same direction.

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.

Change the short version in the rule and the full text here together.
