---
name: ap-usage
description: "Update the project's token usage ledger in reports/usage/, break down the period since the last usage report, compare it with that report and write a new one"
disable-model-invocation: true
---

Use the user's task input as command arguments; interpret $ARGUMENTS as that input.

Write a usage report for this project. Optional focus or period from the user: $ARGUMENTS

The ledger and the reports live in `reports/usage/` and are committed in the project's repository; `reports/usage/README.md` (written by the first `update`) explains the files, the prices and the append-only rule. Conclusions are about this project only.

1. Run `python3 -B scripts/usage_ledger.py update`. It appends the complete days since the ledger's last day (never today): Claude Code in `daily.csv`, `segments.csv`, `subagents.csv` (list-price dollars, deduplicated across forked transcripts), finished `/ap-parallel` run outcomes in `runs.csv`, and Codex use and external reviews and cross-checks in `clients.csv` (tokens). One-shot reviews use `<git-common-dir>/agent-pack-review-usage.jsonl`; cross-check attempts use the run-usage records (Codex: only when the matching native usage is unavailable). Interactive OpenCode and Antigravity sessions, their runs without tokens, their cross-checks with `"records": false`, and attempts without reported usage are missing: name these limits in the report. A warning that transcripts may be gone means the first added day can be incomplete: say so in the report. Never edit or delete past rows.
2. Read the newest `reports/usage/YYYY-MM-DD-usage-report*.md` (by date, then suffix: `-2` is newer than none), if there is one: its periods, findings, the levers it proposed and what it said to measure next. Read `git log --since=<its date> --format='%h %ad %s' --date=short` for changes to the agent setup made since (rules, skills, models, the pack version in `config/agent-pack.version`), so a trend can be tied to the change that may have caused it.
3. Choose the periods: by default "since the last report" (its last day + 1 up to today, exclusive) against "the last report's period" or an earlier period of the same length; the user's `$ARGUMENTS` override this. Without an earlier report, take the whole ledger and its last 7 days. Run `python3 -B scripts/usage_ledger.py report "NAME:FIRST:AFTER_LAST" ...` once with all periods.
4. Run `python3 -B scripts/usage_ledger.py detail FIRST AFTER_LAST` once for the newest period, with the same two days as its `report` period (without AFTER_LAST it runs up to now and includes today, which the ledger leaves out) (live Claude Code transcripts; older than about 30 days are gone). It writes nothing. Read sections (a) to (k): cost by command or skill, by trigger, by context size, subagents by type and model, the most expensive subagent runs and sessions, tool calls, model families, (i) the requests after a Bash result by what the call ran, by runs in a row and repeats, (j) work vs. rework & reviews (implement, fixup, review/cross-check shares), and (k) `/ap-parallel` fleet runs when present (first-pass rate, fixup tasks, reviews and average findings).
5. Write `reports/usage/YYYY-MM-DD-usage-report.md` (today's date; when that file exists, add the next free suffix: `-2`, `-3`, never an existing name) in English:
   - **Periods**: a table of the main numbers per period ($/day main and subagents, requests/day, cents/request, average context, share over 200k, model shares, Codex, OpenCode and Antigravity tokens/day);
   - **Since the last report**: each item it said to measure, with the number now and the verdict (better, worse, unchanged, not measurable yet);
   - **Findings**: the three to five largest cost drivers from `detail`, each with dollars or a share, and what it points at;
   - **Levers**: concrete changes (a rule, a model tier, a command, a habit), each with the expected effect, for the user to choose from; propose, do not apply;
   - **Measure next time**: the numbers the next report checks.
   Quote numbers from the script output; do not estimate what it did not print. Dollars are list-price proportions, not a bill.
6. Show the user the periods table, the verdicts and the levers in a few lines, and ask which levers to take. Commit `reports/usage/` only as the project's own rules say (some projects run CI on CSV changes; ask when unsure), and never push from this command.
