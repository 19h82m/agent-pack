# Review benchmark

`scripts/review_bench.py` measures which code review finds the most real defects in your project, at what time and
price. A person starts a run; no command, hook, check level or schedule calls it, and it is not a review step before a
merge.

## Method

- A few merged changes stay fixed (`changes` in `config/review-benchmark.json`), so runs are comparable. A run adds a few
  risky changes merged since the last one.
- Every candidate reviews every change in a copy of the repository without later history, so it cannot read the fix.
- Judges get the reviews under letters, without client and model names, and check each finding in the code as of that
  commit. Known defects are matched, new ones are added. The record only grows.
- A judge only reads code. A defect also reproduced by a test is the firm part, and is counted apart.

## Files

| File | What |
|---|---|
| `scripts/review_bench.py` | the tool |
| `config/review-benchmark.json` | the settings ([keys](configuration.md#configreview-benchmarkjson)) |
| `templates/review-benchmark/` | the judges' instructions, an empty `results.csv` and a README for the folder |
| `<dir>/verdicts.txt` | every judged defect: commit, defect, verdict, weight, who found it, reproduction reference (`-`: none) |
| `<dir>/results.csv` | one row per review, model and effort of a run, added by hand |
| `<dir>/judge-rules.txt`, `<dir>/README.md` | the project's copies; its `judge-rules.txt` replaces the pack's |

`<dir>` is `reports/review-benchmark` by default. Commit it to keep the results; if your `.gitignore` leaves `reports/`
out, add an exception or choose another `dir`. `verdicts.txt` names defects of your code, so think about who can read the
repository.

## A run, step by step

1. Once: `python3 -B scripts/review_bench.py init` copies the README, `judge-rules.txt` and `results.csv` into `<dir>`
   (a file that is there stays). Fill `changes`, and optionally `project` and `decisions`.
2. One review per change and candidate, a few at a time:

       python3 -B scripts/review_bench.py run KIND BASE COMMIT EFFORT /absolute/OUT

   `OUT` is an absolute folder outside the repository (so is the system's temporary folder, where the copy goes): it
   holds the raw reviews. `BASE` is an ancestor of `COMMIT`. It prints the kind, commit, effort,
   exit code, seconds, price (or `subscription`), length and the copy's folder. The review goes to
   `OUT/<commit>/<kind>-<effort>.md` (a `:` becomes `-`), the client's output, with likely secrets masked, to the `.log`
   next to it. A run that fails or answers nothing leaves no `.md`. Ctrl-C, SIGTERM (such as from `timeout`) or SIGHUP (unless already ignored, as under `nohup`) stops the
   client, removes the copy and ends with exit 130 (a second signal during clean-up is ignored); such a run leaves no `.md` and no record, though it used quota.

   Every other attempt that started a client, also a failed or timed-out one, leaves a record beside them:
   `<kind>-<effort>.json`, then `<kind>-<effort>~2.json` and so on when the cell runs again, so the records also count
   the failures. It holds the start time, kind, label, base, commit and the commit of the checkout that ran it; the
   model and effort asked for, the model the client reported and the client's version; the SHA-256 of the reviewer's
   definition as it was used; seconds, tokens, dollars and `billing` (`api` when an API key reaches the client,
   `subscription` when its usage windows were read); exit code, error class and length of the review. A value nobody
   reported is null, with the reason under `unknown`. No prompt, output, path or variable gets in.

   Before it starts, `run` asks the client how full its usage windows are and refuses (exit 2) at `usage_cap_percent`
   (80) or when they cannot be read; `--over-cap` starts it all the same. `python3 -B scripts/usage_windows.py` shows
   all clients' windows and when they reset, to plan a batch.

   | KIND | What runs | Effort |
   |---|---|---|
   | `code-review` | Claude Code's `/code-review` on the range, on the client's default model or `--model MODEL` | Claude Code's |
   | `subagent:NAME` | the subagent `.claude/agents/NAME.md` in Claude Code | Claude Code's |
   | `codex:NAME` | the instructions of `.codex/agents/NAME.toml` in Codex | Codex's |

   The subagent's definition is the one of the reviewed commit, so it must exist there. With `--current LABEL` it is
   the one this checkout holds now, uncommitted edits included (`.claude/agents/NAME.md` or `.codex/agents/NAME.toml`;
   in the copy `git status` and `git diff` do not show it), and the review goes to `<kind>-<effort>-LABEL.md`, beside the
   one without it. `LABEL` has letters, digits, `.` and `_` and is not the name of an effort, so the file name cannot
   be another review's. `--model` is for `code-review` only and ends its file name (`code-review-xhigh-opus.md`).
   `code-review` is Claude Code's own command and takes no `--current`; a subagent's definition
   that is a link in the reviewed commit (the file or a folder above it), or that the commit's `.gitignore` keeps
   visible in `git status`, is refused, since it would be written elsewhere or shown to the reviewer as a change. See
   [Instructions that grow from misses](#instructions-that-grow-from-misses).
3. `python3 -B scripts/review_bench.py blind /absolute/OUT /absolute/JUDGE`. `JUDGE` must not exist; the key is written
   next to it as `JUDGE-key.json`, outside the folder the judges read, and a key of an earlier run is never replaced. `--seed N` repeats a shuffle. It removes a
   header comment and replaces client, vendor and model names (with a version after them, and those of `hide_names`)
   with "reviewer". A name inside a path stays (`.claude/agents/x.md`, `CLAUDE.md`), since the judge opens the paths
   a finding names; so does a name next to a `/`.
4. The session starts the judges as subagents, one per change, on a cheaper model. Each gets `JUDGE/judge-rules.txt`,
   the change's commit and base, and only the files of that change. Save their answers in one file.
5. `python3 -B scripts/review_bench.py merge ANSWERS /absolute/JUDGE-key.json YYYY-MM-DD` prints `CHANGED`, `NEW` and
   `UNREAD` lines and writes nothing. `UNREAD` is every line meant as an answer that cannot be taken as written, with
   the reason for some: another layout (a list bullet, a table row, backticks, a hash shorter than 9 characters, no
   spaces around `|`), a letter outside the key, a `K` number the change does not have, two `K` numbers on one line,
   `REAL` without a weight, a `NEW` defect whose text the change already has. Fix those lines in `ANSWERS`, then
   repeat it with `--write`: nothing is written while one is left. A second write of the same answers is refused,
   since its `NEW` defects are there already. The run name (`YYYY-MM-DD`) has letters, digits, `.`, `-` and `_` only.
6. `python3 -B scripts/review_bench.py show [COMMIT ...]` counts per review: high or medium defects found, how many of
   those are reproduced, high, low, wrong and unsure. A `COMMIT` may be a prefix; one without a line in
   `verdicts.txt` is an error (exit 2), not a row of zeros. Add the rows to `results.csv`.
7. Reproduce a high or medium defect with a test, then
   `python3 -B scripts/review_bench.py reproduced COMMIT N REFERENCE`: `N` is the defect's number among the lines of that
   commit (the `K` number the judges saw), `REFERENCE` the test's path or an issue, `-` clears it.
8. Before reading "two reviews of different vendors find more than one" from the numbers, measure its control: the
   same review twice (A+A) against two different ones (A+B). Run the kind once more into another `OUT` and judge it as
   a run of its own; `show --pairs` then counts one review, every kind run twice and every pair of two kinds, as means
   over all combinations of their runs. `gain` is what a pair finds beyond the better of its two kinds run twice. The
   95% intervals resample the changes: a gain whose interval holds 0 is not shown by these changes. The kind is the
   review's name before the `@`, so reviews on two models need two names (`--current LABEL`), and a run counts as
   having reviewed every change shown. A run without one line in `verdicts.txt` is not counted.

## Instructions that grow from misses

A miss is a real high or medium defect of `verdicts.txt` that a candidate did not name. A kind of defect that at least
two candidates missed may become one line of a reviewer's instructions; the benchmark then shows whether the line earns
its place. It is not a way to a general checklist: every line costs attention on every later review.

1. Write one line that would have led a reviewer to the defect, in words that fit other code: it names neither the file
   nor the defect. In the pack the instructions are `config/subagents/NAME.md`; `python3 scripts/sync_agents.py` writes
   the definitions the clients read. Do not commit yet. Try one line per run: lines tried together share one row, so
   wrong findings they add cannot be laid on one of them.
2. Review the fixed changes again with it, into a new `OUT`:
   `python3 -B scripts/review_bench.py run KIND BASE COMMIT EFFORT /absolute/OUT2 --current LABEL`, for every change,
   not only the one with the miss: the price of a line is what it does to the other reviews. Review them once more
   the same way before the line is written (another `OUT` and label): that is the control, with the same definition
   and model. A reviewed commit's own subagent definition may name another model than the current one: the line
   `run` prints names the model of a Claude Code review. A Codex review takes `codex_model`, else the model of
   the definition it uses, else the `codex` model of `config/agents.json`; its record names it (`model_asked`).
3. `blind`, the judges and `merge` as in a run. The judges get the defects known so far, and `show` lists
   `<kind>-<effort>-LABEL@<run>` beside `<kind>-<effort>@<earlier run>`.
4. Keep the line when the review with it names the missed defect and has no more wrong findings and no fewer real ones
   over all changes than the reviews without it; take it out otherwise. Say in the commit message which miss the line
   comes from and what the second run showed.

Limits: the line is checked on the changes it came from, so the next run's new changes are its real test; and one review
per cell differs from run to run, so one row without the line is not a baseline. On the pack's first loop (2026-12-28,
six changes, `medium`) two runs of the same reviewer without a new line differed by 3 real findings and 1 wrong one for
the Claude Code subagent and by 7 and 4 for Codex, which is more than three lines tried together changed; none was
kept.

## The daily reviews beside it

`python3 -B scripts/run_usage.py reviews [--days N]` counts the findings of the daily reviews in the columns of `show`, from
the verdicts the coordinator [recorded](cross-check.md#record-what-became-of-each-finding), one line per reviewer (client
or subagent), model and effort:

| Column | Meaning |
|---|---|
| `reviews` | reviews with recorded verdicts, a review without findings (`[]`) included; all other columns count these |
| `unrecorded` | reviews of that line without verdicts: the larger it is, the less the counts say |
| `found`, `high`, `low`, `wrong`, `unsure` | as in `show`: real high or medium, high, low, wrong, unsure; `-` when no review of the line has verdicts |
| `only` | real high or medium defects that no other line named, among the ranges (same start and head) which at least two lines reviewed with recorded verdicts; `-` when there is none. Only defects with a `defect_id` count; a review older than the days shown is still the other line of its range |

Read the two side by side, not as one number. In the benchmark every candidate reviews the same changes and blind judges
decide; here each reviewer gets other changes, more or fewer of them, and the coordinator who decides sees who wrote the
finding. Compare per review, and trust `only` more than `found`, since it compares equal ranges. A review run without
`--base` or `--since`, with `--with-changes` or by a subagent has no recorded range, so it never enters `only`; the
external reviews of `/ap-parallel` pass `--since`. There is no
`reproduced` column, a missed defect shows only as another line's `only` or as a finding with status `escaped`, which is
not counted as found, and a review by a skill leaves no usage record. The rounds of a cross-check are left out.

## What a review may use

- `code-review` and `subagent:NAME`: Claude Code in `dontAsk` mode with `Read`, `Grep`, `Glob` and `git diff`, `log`,
  `show`, `status`, `blame`, `merge-base` and `rev-parse`; `code-review` also `Agent`. Your own permission settings and
  the reviewed commit's still apply, so an allow rule there adds to this list. These Git commands are not read-only
  by themselves (`git diff --output=FILE` writes a file); see Limits.
- `codex:NAME`: `codex exec` in its read-only sandbox, without subagents, web search, user settings or `.rules` files.

Each client gets only the variables of `env_allowlist` in `config/cross-check.json`.

## Limits

- Few changes and one run per cell: two or three defects of difference mean little.
- The judges are models that read code and run no tests, and they may all come from one vendor.
- **The copy is not a sandbox.** It borrows the repository's objects, so a commit whose hash is known can still be read,
  and Claude Code runs the hooks and settings the reviewed commit holds. Use it only on changes already merged.
- The copies stay in the system's temporary folder; delete them when a run is done.
