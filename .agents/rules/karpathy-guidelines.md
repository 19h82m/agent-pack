---
description: Behavioral guidelines to reduce common LLM coding mistakes. Use when writing, reviewing, or refactoring code to avoid overcomplication, make surgical changes, surface assumptions, and define verifiable success criteria.
alwaysApply: true
---

# Karpathy behavioral guidelines

Behavioral guidelines to reduce common LLM coding mistakes, adapted from [multica-ai/andrej-karpathy-skills](https://github.com/multica-ai/andrej-karpathy-skills) (MIT). Bias toward caution over speed; for trivial tasks, use judgment. License notice: [karpathy-guidelines.LICENSE](karpathy-guidelines.LICENSE).

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them — don't pick silently.
- When evaluating a choice, recommend one option and why; do not only list options.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.
- When you have enough information to proceed, act; do not stall in extra research.
- A question the user has not answered is not agreement: go on only with a reversible default, say which, and keep the question open (in a handoff under Open, not Decisions).
- When descriptive repository documentation conflicts with working code, verify and report the discrepancy instead of rewriting unrelated working code to match a potentially stale doc; explicit task requirements, security constraints and authoritative architectural rules still bind.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- Do not add features, refactors, or extra edits the user did not ask for.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- Before writing new code, pick the first option that fully meets the accepted requirements: remove unnecessary scope, reuse existing project code, use the standard library or platform API, use an installed dependency, write a small readable implementation, or add a new abstraction/dependency only when justified — never simplifying away correctness, security, architectural rules or acceptance criteria.
- When taking a deliberate, bounded shortcut, mark it next to the code as `shortcut: <current limitation>; <upgrade trigger>` (long-lived architectural decisions stay in `docs/agent-memory/`).
- If you write 200 lines and it could be 50, rewrite it.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently. Prefer existing patterns and architecture.
- If you notice unrelated dead code, mention it — don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

Every changed line should trace directly to the user's request.

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

- "Add validation" → write tests for invalid inputs, then make them pass
- "Fix the bug" → write a test that reproduces it, then make it pass
- "Refactor X" → ensure tests pass before and after

For multi-step tasks, state a brief plan with verify steps per step.

When the same error survives two fixes, stop: list what was tried, then diagnose from scratch (for example a subagent that has not seen the attempts) instead of a third fix in the same direction.

Every proven finding (a review, a failing test, a CI failure, an incident, a wrong assumption) also gets its prevention in the same change set: a test or check, or a line in an existing rule or skill; the report names which. Prefer the place the next agent will read at that moment over a new rule.

Verify imports, types, tests, and edge cases for the change scope. Before claiming done, point to evidence (command + outcome, test name, or UI check). Report only what you can show; if unverified, say so.

## 5. End-of-task summary

- What changed
- Files modified
- Validation performed (commands run, or "not run" with reason)
- Remaining risks
