# Review benchmark

Which code review finds the most real defects, at what time and price. Started by hand, never on a schedule. The method
and its limits: `docs/review-benchmark.md`.

| File | What |
|---|---|
| `results.csv` | One row per review, model and effort of a run; it only grows. Seconds and dollars are averages per change; an empty price is a subscription |
| `verdicts.txt` | Every judged defect: commit, defect, verdict, weight, who found it, reproduction reference. It names defects in your code |
| `judge-rules.txt` | The instructions of the judges; this copy replaces the pack's |

The fixed changes are `changes` in `config/review-benchmark.json`. Keep the raw reviews outside the repository.

## A run

1. Take the fixed changes and a few risky ones merged since the last run. Only the reviews in use and the candidates. A
   new model version makes a new row.
2. For each: `python3 -B scripts/review_bench.py run KIND BASE COMMIT EFFORT /absolute/OUT`, a few at a time. It prints
   time and price.
3. `python3 -B scripts/review_bench.py blind /absolute/OUT /absolute/JUDGE`, then one judge (a subagent on a cheaper
   model) per change with `JUDGE/judge-rules.txt`, told the change's commit and base.
4. `python3 -B scripts/review_bench.py merge ANSWERS /absolute/JUDGE-key.json YYYY-MM-DD`, look at `CHANGED`, `NEW` and
   `UNREAD`, fix every `UNREAD` line in `ANSWERS`, then repeat it with `--write` (nothing is written while one is left).
   `review_bench.py show` counts; a review of a later run is named `<review>@<date>`.
   Add the rows to `results.csv` by hand.
5. Reproduce a high or medium defect with a test before it counts as proven:
   `python3 -B scripts/review_bench.py reproduced COMMIT N REFERENCE`.
6. A kind of defect that several reviews miss becomes a line in the review instructions, checked on the same changes
   before it stays: `run ... --current LABEL` reviews with the instructions as they are now
   (`docs/review-benchmark.md`, "Instructions that grow from misses").

## Names in `verdicts.txt`

`<kind>-<effort>@<run>`, a `:` of the kind written as `-`: for example `code-review-high@<date>` or
`codex-ap-reviewer-medium@<date>`.
