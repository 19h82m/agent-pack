#!/usr/bin/env python3
"""Claude Code PreToolUse hook (Agent|Task): make every subagent call choose its model on purpose.

Denies, with a one-line reason that says what to pass:
- a general-purpose agent (no subagent_type, or "general-purpose") without an explicit `model`;
- a typed agent asked for a stronger `model` than the one in its .claude/agents/<name>.md frontmatter
  (haiku < sonnet < opus; fable and unknown values count as strongest).
Everything else is allowed: forks (they ignore `model`), a weaker or equal model, and agents without a
project file or `model:` line. AGENT_PACK_MODEL_GUARD=0 turns it off. On any problem it prints {} and exits 0.

Usage:
  python3 scripts/agent_model_guard.py --hook   # stdin: the hook's JSON input
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TIERS = ("haiku", "sonnet", "opus")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def strength(model: str) -> int:
    value = model.lower()
    return next((rank for rank, tier in enumerate(TIERS) if tier in value), len(TIERS))


def configured_model(name: str, root: Path) -> str | None:
    """The `model:` of .claude/agents/<name>.md in root, or None."""
    if not NAME.fullmatch(name):
        return None
    try:
        lines = (root / ".claude/agents" / f"{name}.md").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, _, value = line.partition(":")
        if key.strip() == "model":
            return value.strip().strip("\"'") or None
    return None


def reason(event: dict[str, Any], root: Path | None = None) -> str | None:
    """Why this Agent call is denied, or None to allow it."""
    if os.environ.get("AGENT_PACK_MODEL_GUARD") == "0":
        return None
    tool_input = event.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    agent = tool_input.get("subagent_type") or "general-purpose"
    model = tool_input.get("model")
    if not isinstance(agent, str) or agent == "fork":
        return None
    if agent == "general-purpose":
        if isinstance(model, str) and model:
            return None
        return ("A general-purpose agent needs an explicit model: pass model haiku (lookups, search, summaries), "
                "sonnet (tests, checks, docs, mechanical edits) or opus (design, risky or cross-cutting work).")
    if not (isinstance(model, str) and model):
        return None
    own = configured_model(agent, root or ROOT)
    if own is None or strength(model) <= strength(own):
        return None
    return (f"The {agent} agent runs on {own}; omit model or pass one no stronger than {own}. If the user "
            f"asked for {model}, say so and use a general-purpose agent with that model.")


def main() -> int:
    if sys.argv[1:] != ["--hook"]:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    output = {}
    try:
        event = json.loads(sys.stdin.read() or "{}")
        text = reason(event) if isinstance(event, dict) else None
        if text:
            output = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": text}}
    except Exception:  # a hook must never break the tool call
        output = {}
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
