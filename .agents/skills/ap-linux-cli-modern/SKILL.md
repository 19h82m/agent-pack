---
name: ap-linux-cli-modern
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

## Short output

Each line a command prints stays in the agent's context for the rest of the session. Ask for what you need:

| Task | Prefer | Not |
|------|--------|-----|
| First or last lines | `… \| head -50`, `tail -50 FILE` | printing a whole log |
| A file range | `sed -n '120,180p' FILE`, editor read with offset and limit | the whole file to see one function |
| Search hits | `rg -n -m 5 PAT`, `rg -c PAT`, `rg -l PAT` | every match in a large tree |
| GitHub CLI | `gh pr view N --json state,mergeable --jq .state`, `gh run view ID --log-failed \| tail -80` | full `gh … view` or `--log` |
| Tests and linters | `pytest -q --tb=short`, `ruff check -q`, the project's check runner | verbose runners on a passing suite |
| Long command output | redirect to a scratch file, then `rg`/`tail` it | re-running the command to see another part |

Install: `sudo apt install ripgrep fd-find jq` (Debian/Ubuntu; `fd` from `fd-find`). Optional interactive tools: `bat`, `eza`, `dust`, `tldr`, `delta`.

Flags, host-side examples, Fedora and macOS install, and the `command -v rg` fallback: [reference.md](reference.md).
