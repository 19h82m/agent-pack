---
name: ap-linux-cli-modern
description: >-
  The shell commands agents use most, with the flags that keep output short:
  rg, fd, jq/yq, sed, head/tail, git and gh. Use when searching logs or repos
  from the shell or writing bash scripts.
---

# Linux CLI: the commands used most

The policy is the always-on rule [linux-cli-modern.md](../../rules/linux-cli-modern.md). Every printed line stays in the context, so ask only for what you need.

| Task | Command |
|------|---------|
| Search contents | `rg -n 'a\|b' PATH`; `-i` ignore case, `-F` fixed string, `-w` whole word |
| Only files, counts, first hits | `rg -l PAT`, `rg -c PAT`, `rg -n -m 5 PAT` |
| Limit the files | `rg PAT -g '*.py' -g '!tests/**'`, `rg PAT --type py` |
| Dotfiles and ignored files | `rg --hidden -g '!.git' PAT`, `rg --no-ignore PAT` |
| Lines around a hit | `rg -n -A12 PAT FILE` (`-B` before, `-C` both) |
| Find files by name | `fd NAME PATH`, `fd -e md`, `fd -t d NAME`, `fd -H NAME` with dotfiles |
| Part of a file | `sed -n '120,180p' FILE`, `head -50`, `tail -50` |
| Long lines | `… \| cut -c1-300`, `… \| head -c 5000` |
| JSON, YAML | `jq -r '.items[].name'`, `jq -c '{status, sha}'`, `yq '.spec'` |
| Logs and web output | `kubectl logs deploy/x --tail=100 \| rg -i 'error\|timeout'`, `curl -s URL \| jq .total` |
| Git | `git diff --stat`, `git log --oneline -10`, `git show REF:PATH \| rg -n PAT` |
| GitHub | `gh pr view N --json state,mergeable --jq .state`, `gh run view ID --log-failed \| tail -80` |
| Tests and linters | `pytest -q --tb=short`, `ruff check -q` |
| A long run | write it to a scratch file, then `rg` or `tail` that file |

(`\|` in the table is a plain `|` in the shell.)

- `rg` searches folders on its own; its `-r` means replace, not recursive.
- Inside `kubectl exec … --` or a minimal image use `grep`, `find` and `ls`; a script that may run there checks `command -v rg` first.
- `awk` and `sed` stay for numbers and stream edits.
- Install: `sudo apt install ripgrep fd-find jq` (on Debian and Ubuntu `fd` is named `fdfind`), `sudo dnf install ripgrep fd-find jq`, `brew install ripgrep fd jq`.
