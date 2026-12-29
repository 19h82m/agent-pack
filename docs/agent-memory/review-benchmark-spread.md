# Review benchmark spread

Status: candidate
Created: 2026-12-29
Updated: 2026-12-29
Source: User decision 2026-12-29 to record this as a candidate note; the numbers are from the runs 2026-12-28, 2026-12-28-control and 2026-12-29-spread of `scripts/review_bench.py` ([docs/review-benchmark.md](../review-benchmark.md)), kept in `reports/review-benchmark/README.md` (Runs), `results.csv` and `verdicts.txt` of the maintainer's main checkout: `reports/` is git-ignored, so the counts below cannot be checked from a clone

## Validation

- 2026-12-29: Recorded from three samples of the benchmark's six fixed changes, judged by the same rules (44 real high or medium defects known after the third run). Candidate: three samples of two reviewers and two of a third, on one repository; not repeated on another set of changes.

## What exists

Real high or medium findings / wrong findings of one reviewer over its runs under the same conditions, without candidate instruction lines:

- `subagent:ap-reviewer`: 23/2, 20/3, 21/2 (a difference of 3 real findings between runs);
- `codex:ap-reviewer`: 13/0, 6/4, 8/2 (a difference of 7);
- `code-review`: 28/7, 33/6 (two runs).

Two reviews together, mean real / mean wrong over every combination of those runs: the subagent twice 27.3 / 3.7, the subagent with Codex 24.3 / 4.2, Codex twice 13.3 / 4.0. A second run of the same subagent added more real findings than a Codex review did.

## Decisions (why)

- One benchmark run says little — the spread of one reviewer between runs (3 to 7 real findings) is as large as the differences a single run shows between reviewers or between instruction variants, so one run cannot tell them apart.

## Working agreement

Proposed, not in force while this note is a candidate: before a change of reviewers, check levels or reviewer instructions is decided from the benchmark, compare at least two runs of each variant under the same conditions and give the range beside the mean. A result of one run is reported as one sample.

## Open

- 2026-12-29: Not known whether the spread is the same on another set of changes or with other judges; check with the next benchmark runs (the measurement of check levels 1, 4 and 5) and then approve or correct this note.
