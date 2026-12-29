# Benchmark Lab: repository audit

Phase 0 of the Benchmark Lab plan (2026-12-29), checked against `b251d68`. No model was run and no setting, review step
or routing was changed. The agreed scope and the measuring are in issue #335.

## Result

The pack already has a working benchmark: `scripts/review_bench.py` with fixed changes, blind judges, a record that only
grows, a repeat-run control and bootstrap intervals ([review benchmark](../review-benchmark.md)). The lab extends it.
A second runner, store or matcher would duplicate it.

The main gaps are traceability of a run (which model, version, tokens and why it failed) and isolation of foreign
repositories. They come before new experiments, because results without them cannot be compared later.

The proposed first change is a JSON record per `run` attempt, also a failed one: requested and reported model, effort, client
version, tokens, seconds, error class and a hash of the reviewer's instructions.

## What exists and is reused

| Need of the plan | Existing code | State |
|---|---|---|
| Runner, one review of a commit range | `review_bench.py run` | works for Claude Code and Codex |
| No later history in the copy | `make_copy` | works; the copy is not a sandbox |
| Blinding | `blind` | works |
| Matching to known defects, new defects | the judges' lines and `merge` | works; semantic, checked in the code |
| Ground truth | `verdicts.txt` | works; one file per benchmark folder, not versioned |
| Counts, pairs, intervals by change | `show`, `show --pairs` | works; no recall, precision, F1 or F2 |
| Proof by a test | `reproduced` | works |
| Client commands, error classes, limits, tokens, reported model | `scripts/agent_runners.py` | works for four clients; `review_bench.py` uses only part of it |
| Usage windows, cap before a run | `scripts/usage_windows.py`, `usage_cap_percent` | works for three clients |
| Usage records of daily reviews | `scripts/run_usage.py` | separate from the benchmark on purpose |
| Findings as JSON | `cross_check.py review` | works; the benchmark does not read it |
| Review levels and routing | `config/check-levels.json`, `config/agents.json` | production; the lab must not write them |
| Settings, doctor check, tests | `config/review-benchmark.json`, `doctor.py`, `test_review_bench.py` | in place |

## Constraints

- [Orchestration boundaries](../agent-memory/orchestration-boundaries.md) (approved): no orchestration runtime, no durable
  worker, no configurable sandbox profiles. The plan's Kubernetes workers and execution infrastructure conflict with it.
- [Review before merge](../agent-memory/review-before-merge.md) (approved): levels and reviewers change only by the user.
- A person starts every benchmark run. Results stay in the git-ignored `reports/`; this repository is public.
- Scripts use the Python standard library only and ship to other projects through `bootstrap.py`.
- Spread between runs of one reviewer is large ([candidate note](../agent-memory/review-benchmark-spread.md)): one run
  cannot rank two reviewers.
- Issue #335 is the agreed, narrower scope of the same plan and is being measured now
  (for example without GPT-6.2 Astra, control models, low and max).

## Check of the plan's public claims

Checked 2026-12-29 on the publisher's own page. "Confirmed" means the page states the number, not that the
measurement was repeated. All four publishers sell or build a review product.

| Claim in the plan | Result | Source |
|---|---|---|
| GPT-6.3 Astra: 57.6% recall, 74.2% precision, highest recall in Kodus | confirmed; 95% interval of recall 48.9-67.3 | [Kodus](https://kodus.io/en/gpt-astra-code-review/) |
| Nine specialists (Heavy): recall 65.2%, precision 60.4%, $4.21 to $9.49 | confirmed; the nine run beside the generalist, so ten agents | same |
| Claude Fable 5.2: 82.5% precision, 45.2% recall, best precision of the first five | confirmed; run at the vendor's default effort | [Code Review Bench](https://codereviewbench.com/leaderboard) |
| Kodus uses 30 pull requests | confirmed; 250 bugs, judge Claude Opus 5.5 | same |
| GPT-6.2 Astra finds the most defects per pull request at xhigh | confirmed: 3.97 | [Capy](https://capy.ai/resources/ai-code-review-benchmark) |
| GPT-6.1 Terra: 3.05 defects, $0.26, 78.5% precision | confirmed, at xhigh | same |
| GPT-6.2 Sol: good balance | numbers confirmed: 2.70, 81.8%, $0.42 at xhigh | same |
| Capy uses 60 pull requests | confirmed; Rust, Go, TypeScript, JavaScript, no Python | same |
| Opus 5.6 and Sonnet 5.6 do well in Capy and Macroscope | numbers confirmed: Capy 2.23 and 2.02 (places 7 and 9); Macroscope score 83.5 and 83.7 at xhigh | Capy, [MacroscopeBench](https://macroscope.com/benchmark) |
| Macroscope is a vendor benchmark | confirmed; proprietary data, LLM judges without human adjudication | [method](https://macroscope.com/blog/macroscopebench) |
| Gemini 4 Neon does well in Capy | confirmed: 2.72, place 4 | Capy |
| Gemini 4 Neon does well in OpenQodex | **not confirmed**: its benchmark page names no Gemini model | [OpenQodex](https://openqodex.com/benchmark) |
| Gemini 4 Carbon is proven as second reviewer with Astra | **partly**: measured with GPT-6.2 Astra, not 6.3 as in the plan's pairs. 66 of 74 known bugs against 60 for the best single run, but 65 for GPT-6.2 Astra with GPT-6.2 Sol | Capy |
| Carbon has no evidence as a single reviewer | **not correct**: 2.37 defects, 75.9% precision, place 6 | Capy |
| A subscription does not include API usage | confirmed for OpenAI: API-key sessions are billed at API prices. Not checked for Anthropic and Google | [Codex pricing](https://learn.chatgpt.com/docs/pricing) |

Two readings matter for the design:

- **The rankings disagree.** GPT-6.3 Astra leads Kodus, but at high effort its Macroscope recall (73.1%) is below that of
  Sonnet 5.6 (78.0%) and Opus 5.6 (74.5%) at the same level. No public table can pick a reviewer for the pack.
- **Capy has no A+A control.** Its best pair beats one run, not two runs of the same model. `show --pairs` counts that
  control.

## Models and efforts

Names are confirmed in the vendors' documentation. Availability is what the installed clients list (Claude Code 2.1.358,
Codex CLI 0.180.0, agy 1.6.5); no model was called, so "listed" is not "answers on this account".

| Model | ID | Documented or listed efforts | Listed by the client |
|---|---|---|---|
| GPT-6.3 Astra | `gpt-6.3-astra` | low to max, ultra, persistent | yes |
| GPT-6.2 Astra | `gpt-6.2-astra` | low to max, ultra | yes; OpenAI calls it an earlier model |
| GPT-6.2 Sol | `gpt-6.2-sol` | low to max, ultra | yes |
| GPT-6.1 Terra | `gpt-6.1-terra` | low to max, ultra | yes |
| Claude Opus 5.6 | `claude-opus-5-6` | low to max | no model list; `--effort` takes low to max |
| Claude Sonnet 5.6 | `claude-sonnet-5-6` | low to max | same |
| Claude Fable 5.2 | `claude-fable-5-2` | low to max | same |
| Gemini 4 Neon | `gemini-4-neon` | low to xhigh, **no max** | yes |
| Gemini 4 Carbon | `gemini-4-carbon` | low to high, **no xhigh or max** | yes |
| GPT-6.1 Sol (control) | `gpt-6.1-sol` | low to max, ultra | yes |
| Claude Opus 5.5 (control) | `claude-opus-5-5` | low to max | in agy, low to high; Claude Code has no list |
| Claude Sonnet 5.5 (control) | `claude-sonnet-5-5` | low to max | in agy, low to high; Claude Code has no list |

"low to max" is low, medium, high, xhigh, max. Sources: [Claude models](https://platform.claude.com/docs/en/models/overview),
[Claude effort](https://platform.claude.com/docs/en/build-with-claude/effort),
[Gemini thinking](https://ai.google.dev/gemini-api/docs/thinking), [Codex models](https://learn.chatgpt.com/docs/models),
`codex debug models`, `agy models`. OpenAI says the visible models and efforts depend on plan and rollout.

The pack's own table `EFFORTS` in `scripts/agent_runners.py` is per client, not per model, and differs from this: for
Codex it has `minimal`, which no listed model has, and lacks `max`; for Antigravity it accepts `max` and, for Carbon,
`xhigh`. What agy does with such an effort was not tested.

## Public data sets

| Set | Checked | Note |
|---|---|---|
| [ReviewBench](https://github.com/review-bench/ReviewBench) (GitHub) | 219 pull requests, 41 Python and 68 TypeScript; test set of 25 with 4 and 5; MIT | golden findings and commits are public; the finding counts per severity in #335 were not recounted |
| [Validation Bench](https://github.com/greptileai/validation-bench) (Greptile) | 168 pull requests, 1,046 bugs; code Apache-2.0, data CC BY 4.0 | Greptile says that earlier versions of its own product found many of the bugs |

Both are public, so a model may know them from training. That cannot be excluded, only reported.
