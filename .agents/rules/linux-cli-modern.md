---
description: Prefer fast modern CLI tools (rg, fd, jq) over grep/find in agent shells and scripts
alwaysApply: true
---

# Linux CLI — modern defaults

- In host shells and repo scripts prefer `rg` over `grep -r`, `fd` over `find -name`, and `jq`/`yq` over grepping JSON/YAML. For the codebase, use the editor's search tool first.
- Fall back to `grep`/`find` when `command -v` fails or inside minimal containers (`kubectl exec … --`). Keep `awk`/`sed` for numeric logic and stream edits.
- Do not mass-refactor unrelated files to `rg` unless asked.
- Keep command output short, since every line stays in context: `head`/`tail`, `rg -m`, `sed -n` ranges, `gh … --json … --jq`, quiet test and lint flags. Read long logs in parts. Read a file over about 500 lines in parts (offset/limit, `sed -n`) when you know the section you need; read smaller files whole, since a second read costs a whole request.
- Every tool call is a model request that sends the whole context again, however small the command. Put commands that do not depend on each other's output into one call (`;`, `&&`, a short script): the reads and searches of one question together, not one `sed -n` range or one `rg` per call. Wait for a long run in the background (one notification at the end) or in one loop with a deadline, not in a check per call.

The commands used most, with flags and install: [ap-linux-cli-modern skill](../skills/ap-linux-cli-modern/SKILL.md).
