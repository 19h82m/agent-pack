# Native history boundary

Status: approved
Created: 2026-10-26
Updated: 2026-12-23
Source: User decision 2026-10-26 in the Claude Code session that added scripts/sessions.py (commits 1415dfd, 2dce9e4); see sessions/2026-10-26-session-sync-phase-1-handoff.md
Paths: `scripts/sessions.py`, `scripts/search_index.py`

## Validation

- 2026-12-23: Checked 3e3c6b7 (#286) in scripts/search_index.py: `status` also prints the configured boards and reads config/tracker.json of the worktree; native histories are not touched. The decisions still hold.
- 2026-12-23: Checked the commits df563a5 and f8f2348 (#279), the only ones since 01b2cb9 that changed scripts/search_index.py: they change only which Status `whats-left` compares and saves in the local index cache (schema 5); no native history is read differently or written. The decisions still hold.
- 2026-12-23: Checked the commits 8675db3..a98ca0d that changed scripts/sessions.py and scripts/search_index.py: native histories are still only read (the OpenCode database with `mode=ro`); the new writes go to the tracker (`decide`, outbox), to handoffs (`archive` moves them) and to the search index cache, which stays outside Git, mode 600 and masked. The decisions still hold.
- 2026-12-22: User decision (#254, confirmed 2026-12-22): sessions also go into a local search index (scripts/search_index.py), a derived cache outside Git (`~/.cache/agent-pack/`, mode 600), masked by redact.py, user and assistant text only, rebuildable; the first version indexes all four clients' sessions. sessions.py gained per-file readers (claude_session, codex_session) without a change in output.
- 2026-12-08: Checked 7741f45 (#83), the only commit since 968517d that changed scripts/sessions.py: `sessions.py stats` only reads this project's Claude Code transcripts (`*.jsonl`, subagent `*.meta.json` for `agentType`) and prints a Markdown table of token usage; nothing is written or copied, and other clients are refused. The boundary still holds (user allowed this entry 2026-12-08).
- 2026-11-25: Checked the change to scripts/sessions.py: the OpenCode 1.x tables are no longer read (user decision, see opencode-2-compatibility); the database is still opened with `mode=ro`, and the listed OpenCode sessions of myapp, agent-pack and ai-router are the same as before.
- 2026-11-24: User decision: `show` and `search` also print the questions, options and answers of Claude Code's AskUserQuestion, masked like messages (checked: 99 stored results in two sessions, 93 with recorded answers and 6 declined with text). No other tool input or output is printed; native histories are still only read. The question dialogs of Codex and OpenCode are not read.
- 2026-11-08: Checked the commits since e9d8929 that changed scripts/sessions.py (secret masking, OpenCode 2 tables, the root matched as given and resolved, ruff, `--memory` for notes and handoffs in 0.44.0): it still only reads native histories and copies nothing; `--memory` reads files already in Git. User decision: Cursor is no longer used, so the deferred Cursor reader is dropped.
- 2026-10-26: User approved read-only access to native histories after handoffs, deferred the Cursor reader, and approved this note.

## What exists

[scripts/sessions.py](../../scripts/sessions.py) lists, shows and searches this project's Claude Code, Codex and OpenCode sessions, masks likely secrets, and with `--memory` also the notes and handoffs here; details in [shared context](../shared-agent-context.md#memory-and-wiki).

## Decisions (why)

- Native histories are only read and never copied into Git — they contain secrets and tool output. The only other copy is the masked, rebuildable search index cache of scripts/search_index.py, which stays local and syncs before each query, so it does not go stale.
- No Cursor reader — the pack no longer supports Cursor ([Cursor removal](cursor-removal.md)), and the user no longer uses it.

## Working agreement

Never commit or paste `scripts/sessions.py` output into handoffs, notes or the wiki; summarize it instead.
