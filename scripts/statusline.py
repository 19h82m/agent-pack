#!/usr/bin/env python3
"""Opt-in Claude Code statusline: context use against the pack's handoff marks, and the prompt-cache state.

Reads the statusline JSON from stdin and prints one line, e.g.
  ctx 37% (handoff 40) · cache 1h warm, 42m left · hit 91%
Green below the first `context.handoff_at_percent` mark (AGENT_PACK_HANDOFF_AT overrides), yellow from the
first mark, red from the second. Any field may be missing (`prompt_cache` needs Claude Code 2.1.251+).
Bad or empty stdin prints a short fallback line. Always exits 0.

Usage: python3 scripts/statusline.py   # as "statusLine": {"type": "command", "command": ...}
"""
from __future__ import annotations

import json
import sys
import time
from collections.abc import Sequence

import context_watch

GREEN, YELLOW, RED, RESET = "\033[32m", "\033[33m", "\033[31m", "\033[0m"
SEP = " · "


def number(value: object) -> float | None:
    """A finite number, or None (bool, strings and null are not numbers)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) != float("inf"):
        return value
    return None


def context_part(window: dict[str, object], marks: Sequence[int]) -> str:
    percent = number(window.get("used_percentage"))
    if percent is None:
        return "ctx ?"
    color = RED if len(marks) > 1 and percent >= marks[1] else YELLOW if percent >= marks[0] else GREEN
    return f"{color}ctx {int(percent)}% (handoff {marks[0]}){RESET}"


def cache_part(cache: dict[str, object], now: float) -> str:
    if not cache.get("warm"):
        ttl = cache.get("ttl")
        return f"cache {ttl} cold" if isinstance(ttl, str) and ttl else "cache cold"
    text = f"cache {cache['ttl']} warm" if isinstance(cache.get("ttl"), str) else "cache warm"
    expires = number(cache.get("expires_at"))  # epoch seconds
    if expires is not None:
        minutes = max(0, int((expires - now) // 60))
        text += f", {minutes}m left"
    return text


def render(data: object, now: float | None = None) -> str:
    data = data if isinstance(data, dict) else {}
    window = data.get("context_window")
    cache = data.get("prompt_cache")
    parts = [context_part(window if isinstance(window, dict) else {}, context_watch.levels())]
    if isinstance(cache, dict):
        parts.append(cache_part(cache, time.time() if now is None else now))
        ratio = number(cache.get("hit_ratio"))
        if ratio is not None:
            parts.append(f"hit {ratio * 100:.0f}%")
    return SEP.join(parts)


def main() -> int:
    try:
        data = json.loads(sys.stdin.read())
        print(render(data))
    except Exception:  # a statusline must never crash
        print("ctx ?")
    return 0


if __name__ == "__main__":
    sys.exit(main())
