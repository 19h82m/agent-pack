---
name: ap-day
description: "Start or end the day: run the configured list of steps (sync, whats-left, duplicate and stale scans, worktrees, outbox, archive, handoff check), one status line each"
disable-model-invocation: true
---

Use the user's task input as command arguments; interpret $ARGUMENTS as that input.

Run the day steps. Mode and options: $ARGUMENTS (`start` or `end`, optionally `--only a,b`)

`ap-whats-left` stays a read-only report; `/ap-day` is where things change, and only after a yes.

1. Run `python3 -B scripts/day.py MODE [--only a,b]`. It runs the steps of `day.MODE` in `config/tracker.json` (default start: `sync`, `whats-left`, `dupes`, `stale-claims`, `worktrees`, `models`; end: `outbox`, `worktrees --clean`, `archive-handoffs`, `handoff`; a project may add its own commands) and prints one line per step: `OK`, `WARN` or `SKIP`, with a short detail. A failing step is a `WARN` and never stops the others. Exit 0: no `WARN`; 1: at least one; 2: a usage or config error (say it and stop).
2. Show the lines as printed (and the short lists printed under a line). Do not summarise them away.
3. A `SKIP` line says what the step would change (`worktrees --clean`: remove merged, clean worktrees; `archive-handoffs`: move finished handoffs and those older than `archive_after_days` of `config/tracker.json` to `sessions/archive/`, never the newest `archive_keep_newest`; a line that ends in `items name no issue` moves open items out of `/ap-whats-left`, so say that number), lists every item and gives a list ID with the exact rerun command. Show the user that list and ask once for all such steps, naming what each would do. On a yes run only that step again with the ID the user saw: `python3 -B scripts/day.py MODE --only "STEP" --yes --expect ID`. `--yes` is refused (exit 2, nothing runs) unless `--only` names exactly one such step; the applying script checks the ID again and changes nothing when the list differs; if the ID is missing or differs (the list changed), nothing is changed and the new list and ID are printed as a `SKIP`: show it and ask again. Without a yes leave it; do not rerun with `--yes` on your own.
4. For a `WARN`, say in one line what it needs: `handoff` means run `/ap-handoff`; `outbox` that the tracker was unreachable and the writes are kept, or that writes are held for the user (show each held line; check the issue on the tracker before `outbox send --held ID --yes`); a worktree, duplicate or stale-work list is for the user to decide, so name it and change nothing. Do not fix a `WARN` without being asked.
5. The `models` step only reports and never changes config. When it warns that a pinned Claude model ID is behind, the user decides whether to switch it (a full ID to a newer one, or to the family alias that follows Claude Code); name the lines and change nothing.
