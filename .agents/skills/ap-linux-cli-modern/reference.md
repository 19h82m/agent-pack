# Linux CLI modern — reference

## ripgrep (`rg`)

| Flag | Meaning |
|------|---------|
| `-n` | Line numbers |
| `-l` | Files only |
| `-c` | Count per file |
| `-i` | Case insensitive |
| `-F` | Fixed string (no regex) |
| `-w` | Whole word |
| `-A` / `-B` / `-C` | Context lines |
| `-o` | Only matching part |
| `-v` | Invert match |
| `--type py` | Limit by type (uses types list) |
| `-g '*.yaml'` | Glob filter |
| `--no-ignore` | Search ignored paths |

**Piped filtering (host-side):**

```bash
kubectl logs deploy/foo --tail=100 | rg -i 'error|timeout'
curl -s localhost:8000/metrics | rg '^http_'
ss -tn | rg ':443'
git show origin/main:path/file.yaml | rg key
```

## fd

| Example | Meaning |
|---------|---------|
| `fd TODO` | Name contains TODO |
| `fd -e md docs` | Extension under docs |
| `fd -H secret` | Include hidden |
| `fd -t f` | Files only |
| `fd -t d` | Directories only |
| `fd -x rg pattern {}` | Exec per match |

Binary on Debian is often `/usr/bin/fd` from package `fd-find`.

Fedora: `sudo dnf install ripgrep fd-find jq`. macOS: `brew install ripgrep fd jq`. Debian/Ubuntu: see [SKILL.md](SKILL.md).

If `rg` is missing in a script, degrade with `command -v rg >/dev/null || RG=grep`. A repo script that requires ripgrep should exit when `command -v rg` fails, with the Debian install line from [SKILL.md](SKILL.md).

## jq (structured JSON)

| Example | Meaning |
|---------|---------|
| `curl -s URL \| jq .` | Pretty-print |
| `curl -s URL \| jq '.total'` | Single field |
| `curl -s URL \| jq '{status, git_sha}'` | Subset |
| `kubectl get pod -o json \| jq '.items[].metadata.name'` | Array field |

Prefer `jq` over `grep` when output is JSON. Use `yq` for YAML (`kubectl get -o yaml | yq '.spec…'`).

## Optional interactive tools

| Tool | Replaces | Notes |
|------|----------|-------|
| `bat` | `cat` | Pager + syntax; scripts still use `cat` |
| `eza` | `ls`, `tree` | `eza -la`, `eza --tree` |
| `dust` / `dua` | `du` | Directory size summaries |
| `tldr` | `man` | Short examples |
| `delta` / `difft` | `diff` | Readable diffs |

Install (optional): `sudo apt install bat eza` or `brew install bat eza dust`.

## When to keep POSIX

- Numeric compares and formatting: **awk**
- In-place stream edits in bash: **sed**
- **`grep`** inside `kubectl exec` on minimal container images
- **`ls`** inside pods without extra packages (e.g. nginx asset listing)
- **`head -1`** on `curl -sI` smoke tests
- POSIX-only CI without `rg` installed
- One-liners inside Docker images that lack extra packages
