---
name: linux-cli-modern
description: >-
  Prefer fast Linux CLI tools (ripgrep rg, fd, jq/yq, optional bat/eza) over
  grep/find for search and discovery. Use when running shell commands,
  searching logs or repos, writing bash scripts, or the user mentions grep,
  find, ripgrep, fd, or terminal performance.
---

# Linux CLI — recipes

The always-on rule is the short policy: [linux-cli-modern.md](../../rules/linux-cli-modern.md). This skill holds the details.

## Substitution (agent shell and repo scripts)

| Task | Prefer | Not |
|------|--------|-----|
| Search file contents | `rg PATTERN [PATH]` | `grep -r` |
| Files with matches | `rg -l PATTERN` | `grep -rl` |
| Filter piped text (logs, metrics, curl) | `… \| rg -i 'pat'` | `… \| grep -i` |
| Find files by name | `fd NAME [PATH]` | `find -name` |
| JSON/YAML fields | `jq` / `yq` | `grep` on structured output |
| Codebase search | Editor search (Claude Code Grep/Glob, Codex and OpenCode search tools); shell uses `rg` | raw `grep -r` in the repo |

- **Host shell** (kubectl/docker pipes, git, curl, local files): `rg`, `fd`, `jq`.
- **Inside `kubectl exec … --` or a minimal image**: keep `grep` / `ls` when the container lacks `rg`.
- **Keep classic tools**: `awk` / `sed` for numeric logic and portable one-liners, `head -1` on `curl -sI` smoke tests.

Install: `sudo apt install ripgrep fd-find jq` (Debian/Ubuntu; `fd` from `fd-find`). Optional interactive tools: `bat`, `eza`, `dust`, `tldr`, `delta`.

Flags, host-side examples, Fedora and macOS install, and the `command -v rg` fallback: [reference.md](reference.md).
