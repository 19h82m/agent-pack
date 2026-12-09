# Native history boundary

Status: approved
Created: 2026-10-26
Updated: 2026-12-09
Source: User decision 2026-10-26 in the Claude Code session that added scripts/sessions.py (commits 1415dfd, 2dce9e4); see sessions/2026-10-26-session-sync-phase-1-handoff.md
Paths: `scripts/sessions.py`

## Validation

- 2026-12-09: Checked the eight commits since 8ac294f that changed scripts/sessions.py (`resume` prints a handoff's Resume text, Antigravity CLI prompts as a fourth client read from two JSON files, type hints, null timestamps no longer crash (#124), a Claude Code session without ai-title is titled from its first typed prompt (#127)): it still only reads native histories, opens the OpenCode database with `mode=ro` and writes or copies nothing; Antigravity's protobuf replies are not opened. The decisions still hold.
- 2026-12-08: Checked 7741f45 (#83), the only commit since 968517d that changed scripts/sessions.py: `sessions.py stats` only reads this project's Claude Code transcripts (`*.jsonl`, subagent `*.meta.json` for `agentType`) and prints a Markdown table of token usage; nothing is written or copied, and other clients are refused. The boundary still holds (user allowed this entry 2026-12-08).
- 2026-11-25: Checked the change to scripts/sessions.py: the OpenCode 1.x tables are no longer read (user decision, see opencode-2-compatibility); the database is still opened with `mode=ro`, and the listed OpenCode sessions of myapp, agent-pack and ai-router are the same as before.
- 2026-11-24: User decision: `show` and `search` also print the questions, options and answers of Claude Code's AskUserQuestion, masked like messages (checked: 99 stored results in two sessions, 93 with recorded answers and 6 declined with text). No other tool input or output is printed; native histories are still only read. The question dialogs of Codex and OpenCode are not read.
- 2026-11-08: Checked the commits since e9d8929 that changed scripts/sessions.py (secret masking, OpenCode 2 tables, the root matched as given and resolved, ruff, `--memory` for notes and handoffs in 0.44.0): it still only reads native histories and copies nothing; `--memory` reads files already in Git. User decision: Cursor is no longer used, so the deferred Cursor reader is dropped.
- 2026-10-26: User approved read-only access to native histories after handoffs, deferred the Cursor reader, and approved this note.

## What exists

[scripts/sessions.py](../../scripts/sessions.py) lists, shows and searches this project's Claude Code, Codex and OpenCode sessions, masks likely secrets, and with `--memory` also the notes and handoffs here; details in [shared context](../shared-agent-context.md#memory-and-wiki).

## Decisions (why)

- Native histories are only read, never copied into Git or another store — they contain secrets and tool output, and a second copy or index would also go stale.
- No Cursor reader — the pack no longer supports Cursor ([Cursor removal](cursor-removal.md)), and the user no longer uses it.

## Working agreement

Never commit or paste `scripts/sessions.py` output into handoffs, notes or the wiki; summarize it instead.
