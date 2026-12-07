---
description: Prefer fast modern CLI tools (rg, fd, jq) over grep/find in agent shells and scripts
alwaysApply: true
---

# Linux CLI — modern defaults

- In host shells and repo scripts prefer `rg` over `grep -r`, `fd` over `find -name`, and `jq`/`yq` over grepping JSON/YAML. For the codebase, use the editor's search tool first.
- Fall back to `grep`/`find` when `command -v` fails or inside minimal containers (`kubectl exec … --`). Keep `awk`/`sed` for numeric logic and stream edits.
- Do not mass-refactor unrelated files to `rg` unless asked.
- Keep command output short, since every line stays in context: `head`/`tail`, `rg -m`, `sed -n` ranges, `gh … --json … --jq`, quiet test and lint flags. Read long logs in parts. Read a file over about 500 lines in parts (offset/limit, `sed -n`) when you know the section you need; read smaller files whole, since a second read costs a whole request.

Substitution table, flags and install: [ap-linux-cli-modern skill](../skills/ap-linux-cli-modern/SKILL.md).
