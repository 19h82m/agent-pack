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
   next to it. A run that fails or answers nothing leaves no `.md`.

   | KIND | What runs | Effort |
   |---|---|---|
   | `code-review` | Claude Code's `/code-review` on the range | Claude Code's |
   | `subagent:NAME` | the subagent `.claude/agents/NAME.md` in Claude Code | Claude Code's |
   | `codex:NAME` | the instructions of `.codex/agents/NAME.toml` in Codex | Codex's |

   The subagent's definition is the one of the reviewed commit, so it must exist there.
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
   same review twice (A+A) against two different ones (A+B). Run the kind once more into another `OUT`, copy its
   file next to the first as `<kind>-<effort>-2.md` before `blind`, and count in `verdicts.txt` the defects that
   either review of a pair found. `show` counts single reviews only, so a pair is counted by hand.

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
