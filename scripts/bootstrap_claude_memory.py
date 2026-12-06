#!/usr/bin/env python3
"""Create Claude Code's private memory pointer to ``docs/agent-memory/`` (idempotent).

Claude's auto-memory lives outside git (``~/.claude/projects/<slug>/memory/``).
This writes ``shared-project-notes.md`` there and adds its line to ``MEMORY.md``
if missing. Existing files are never overwritten.

Usage:
  python3 scripts/bootstrap_claude_memory.py          # run by hand
  python3 scripts/bootstrap_claude_memory.py --hook   # SessionStart hook: fail-open, prints {}
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOTE_NAME = "shared-project-notes.md"
NOTE = """---
name: shared-project-notes
description: Pointer to the shared in-repo agent memory
metadata:
  type: reference
---

Project notes live in the repo: `docs/agent-memory/README.md` (index). Read it at session start; keep new project facts there, not here.
"""
INDEX_LINE = f"- [Shared project notes]({NOTE_NAME}) — pointer to docs/agent-memory."


def claude_projects_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "projects"


def project_slug(root: Path) -> str:
    # Claude Code replaces every character except ASCII letters and digits.
    return re.sub(r"[^A-Za-z0-9]", "-", str(root))


def memory_dir(root: Path, projects: Path) -> Path:
    return projects / project_slug(root) / "memory"


def bootstrap(root: Path, projects: Path) -> list[Path]:
    """Return the files written."""
    target = memory_dir(root, projects)
    written: list[Path] = []
    note = target / NOTE_NAME
    index = target / "MEMORY.md"
    target.mkdir(parents=True, exist_ok=True)
    if not note.exists():
        note.write_text(NOTE, encoding="utf-8")
        written.append(note)
    current = index.read_text(encoding="utf-8") if index.exists() else ""
    if NOTE_NAME not in current:
        sep = "" if not current or current.endswith("\n") else "\n"
        index.write_text(f"{current}{sep}{INDEX_LINE}\n", encoding="utf-8")
        written.append(index)
    return written


def main(argv: list[str]) -> int:
    if "--hook" in argv:
        try:
            sys.stdin.read()
            bootstrap(ROOT, claude_projects_dir())
        except Exception:  # noqa: BLE001 — hooks fail open
            pass
        sys.stdout.write("{}\n")
        return 0
    for path in bootstrap(ROOT, claude_projects_dir()):
        sys.stdout.write(f"wrote: {path}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
