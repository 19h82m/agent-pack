# Native history boundary

Status: approved
Created: 2026-10-26
Updated: 2027-01-02
Source: User decision 2026-10-26 in the Claude Code session that added scripts/sessions.py (commits 1415dfd, 2dce9e4); see sessions/2026-10-26-session-sync-phase-1-handoff.md
Paths: `scripts/sessions.py`, `scripts/search_index.py`

## Validation

- 2027-01-02: user: OpenCode and Antigravity are review-only clients; `sessions.py` and `search_index.py` no longer read their sessions.
- 2026-12-30: Checked the five commits 2aaef3a..e5caaf5 on these paths (#339, #346, #353): the new readers of `sessions.py` (`handoff_files`, `branch_handoffs`) read the project's own handoffs of other worktrees and of pushed branches through Git, without a fetch; the search index stays a local cache and keeps those handoffs under the same masking. Its Git calls allow no transport and end after 120 s. No native history is copied into Git, and no reader was added. The decisions still hold.
- 2026-12-27: Checked 1b07d90 and 1535009 (#311), the only commits since e290fb7 that changed scripts/sessions.py: `handoff-facts --write FILE` creates a handoff from what `handoff_facts` reads (Git state, the tracker's PR columns, the names of today's handoffs), masked line by line unless `--raw`; no native history is read, copied or written. The decisions still hold. The Working agreement says "`scripts/sessions.py` output" without excepting `handoff-facts`, whose sections have gone into handoffs since a1e8d73 (#129); its wording is left for the user.
- 2026-12-22: User decision (#254, confirmed 2026-12-22): sessions also go into a local search index (scripts/search_index.py), a derived cache outside Git (`~/.cache/agent-pack/`, mode 600), masked by redact.py, user and assistant text only, rebuildable; the first version indexes all four clients' sessions. sessions.py gained per-file readers (claude_session, codex_session) without a change in output.
- 2026-12-08: Checked 7741f45 (#83), the only commit since 968517d that changed scripts/sessions.py: `sessions.py stats` only reads this project's Claude Code transcripts (`*.jsonl`, subagent `*.meta.json` for `agentType`) and prints a Markdown table of token usage; nothing is written or copied, and other clients are refused. The boundary still holds (user allowed this entry 2026-12-08).
- 2026-11-25: Checked the change to scripts/sessions.py: the OpenCode 1.x tables are no longer read (user decision, see opencode-2-compatibility); the database is still opened with `mode=ro`, and the listed OpenCode sessions of myapp, agent-pack and ai-router are the same as before.
- 2026-11-24: User decision: `show` and `search` also print the questions, options and answers of Claude Code's AskUserQuestion, masked like messages (checked: 99 stored results in two sessions, 93 with recorded answers and 6 declined with text). No other tool input or output is printed; native histories are still only read. The question dialogs of Codex and OpenCode are not read.
- 2026-11-08: Checked the commits since e9d8929 that changed scripts/sessions.py (secret masking, OpenCode 2 tables, the root matched as given and resolved, ruff, `--memory` for notes and handoffs in 0.44.0): it still only reads native histories and copies nothing; `--memory` reads files already in Git. User decision: Cursor is no longer used, so the deferred Cursor reader is dropped.
- 2026-10-26: User approved read-only access to native histories after handoffs, deferred the Cursor reader, and approved this note.

## What exists

[scripts/sessions.py](../../scripts/sessions.py) lists, shows and searches this project's Claude Code and Codex sessions, masks likely secrets, and with `--memory` also the notes and handoffs here; details in [shared context](../shared-agent-context.md#memory-and-wiki).

## Decisions (why)

- Native histories are only read and never copied into Git — they contain secrets and tool output. The only other copy is the masked, rebuildable search index cache of scripts/search_index.py, which stays local and syncs before each query, so it does not go stale.
- No Cursor reader — the pack no longer supports Cursor ([Cursor removal](cursor-removal.md)), and the user no longer uses it.

## Working agreement

Never commit or paste `scripts/sessions.py` output into handoffs, notes or the wiki; summarize it instead.
