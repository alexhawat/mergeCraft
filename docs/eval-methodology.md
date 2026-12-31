# Eval methodology

How mergeCraft measures review quality. **This page does not replace #140.**
Issue #140 owns publishing precision, recall, and F1; this page documents the
wider metric set and the corpora those numbers are computed against.

Scores are **not** published on the landing `README.md` (file 7 RD4 /
`test_no_eval_scores_on_landing_readme`). Live-provider numbers belong here
or in machine-readable result sets under `evals/results/` once a run exists.
Until a result set is recorded, treat every quality claim as unmeasured.

## Corpora

[Language coverage](language-coverage.md) lists which languages the corpora cover
and the public pull requests sourced for the rest.

Three banks, kept separate on disk:

| Bank | Path | What it is |
|------|------|------------|
| Human-reviewed golden PRs | `evals/cases/golden/` | Reference cases across languages and frameworks |
| Synthetic mutation | `evals/cases/mutation/` | Generated defects; never mixed into golden |
| Adversarial | `evals/cases/adversarial/` | Prompt-injection and hostile shapes — **out of scope for #384** |

Golden categories: correctness, security, API breakage, concurrency, migration,
performance, dependency, and **clean** PRs (expected empty blocker set).

Extra benchmark kinds (also packaged): historical PR, cross-repo (`xrepo`),
requirements, large-PR, and incremental-review.

Run the `mergecraft eval` examples from a source checkout with `uv run`.

**Incident-derived structural cases** (`category: incident_derived`) live in the
main bank under `evals/cases/`. Seed them with `mergecraft eval add-incident`
from the incident PR, the revert or fix-forward PR, and a confirmed bug path plus
line range. Provenance uses the same tier vocabulary as flywheel ingest; rows
without location or provenance are refused fail-closed. This path does not claim
detection quality — it records postmortem evidence for structural replay only.

**Base-vs-head rescore delta** (`mergecraft eval rescore-delta`, `make
eval-rescore-delta`) compares two structural replay result sets (typically merge-base
vs PR head) and reports keep/drop flips plus gate metric deltas under
`evals/results/`. CI posts the delta advisedly on PRs that touch the reviewer
surface; it is not live-provider rescoring unless you opt into a separate bench run.

**History retrieval** (`evals/history_retrieval/`) is a separate set. It scores the
search over past reviews, not the reviews: a frozen snapshot of this repository's
public review records and labelled questions about them. Its
[README](../evals/history_retrieval/README.md) holds the layout, the labelling rule
and the numbers. The first baseline has an overall Recall@10 of 0.75. It is provisional:
an agent drafted the labels and no person has checked them. A person checks them one
record at a time in HITL; the README's
[steps](../evals/history_retrieval/README.md#check-the-labels) load the screen and import
the answers.

APIs: `mergecraft.evals.corpora`, `mergecraft.evals.quality_metrics`.

### Authoring and packaged copies

`evals/cases/` is the only authoring tree for the package-backed `golden/`,
`mutation/`, and `skill/` corpora. After editing or adding a case, run
`make eval-cases-sync`, review both the authoring file and its copy under
`src/mergecraft/evals/cases/`, then run `make eval-cases-sync-check`. The sync
is one way and does not delete stale packaged-only files; deleting a case
requires an explicit reviewed deletion from both trees.

At runtime, `mergecraft.evals.corpora` loads an explicit cwd-relative
`evals/cases/<kind>` directory first, packaged wheel resources second, and the
checkout-relative authoring tree last. `mergecraft eval adjudicate` changes
only the path passed by the operator. It does not infer or update another copy,
an installed wheel, or an unrelated custom corpus.

### Human adjudication review packets

The [batch 001 review sheet](../evals/adjudication/golden-batch-001-review.md)
lists the nine original claims tracked by
[#780](https://github.com/alexhawat/mergeCraft/issues/780), which the maintainer
closed as not planned on 2026-11-23. Batch 001 will not be adjudicated. Its
[manifest](../evals/adjudication/golden-batch-001.json) names `alexhawat` as
the intended adjudicator. On 2026-11-19 the operator stated that they had not
adjudicated the batch. The previous attribution of nine abstentions is
withdrawn; historical git records and the
[earlier issue comment](https://github.com/alexhawat/mergeCraft/issues/780#issuecomment-5811216475)
remain preserved. The manifest still reads 9 pending, 0 confirm, 0 correct,
0 abstain, with null decision identities and timestamps. Closing the issue
recorded no decision.

All nine original rows still have `evidence_status: missing`. Commit
`3ff1bb39d6a5c2035c19c793131c493b591cf98d` introduced their descriptive
metadata without a source patch, originating repository, PR, or immutable
code snapshot. That history does not establish the claimed defects. Render
the manifest with `make eval-human-batch`.

The [batch 002 review packet](../evals/adjudication/golden-batch-002-review.md)
and [manifest](../evals/adjudication/golden-batch-002.json) prepare nine new,
agent-proposed findings for human review. Each links a merged introducing PR
and fixing PR, full commit pins, an explicit upstream causal statement, and
bounded code evidence. The [fixtures](../evals/fixtures/golden/) retain source
excerpts, actual upstream patches, licenses, attribution, and artifact hashes.
The packet records which upstream tests were inspected and whether they were
run locally. `alexhawat` confirmed all nine on 2026-11-25, with no corrections
and no abstentions; the manifest holds the decisions. Each case has a row under
[`evals/cases/golden/`](../evals/cases/golden/) with human provenance written by
`mergecraft eval adjudicate`. Batch 002 is tracked
in [#1551](https://github.com/alexhawat/mergeCraft/issues/1551).

The review tool recorded the answers under its own user id, `Alex`, as its
[export](../evals/adjudication/golden-batch-002-hitl/golden-batch-002.export.json)
shows. `alexhawat` [stated on #1551](https://github.com/alexhawat/mergeCraft/issues/1551#issuecomment-7163609820)
that those answers are theirs, and the manifest records them as `alexhawat`. Decision times are the review tool's; the time inside a
case row is when the command ran.

Batch 002 therefore supplies nine independent labels from one human rater. It
supplies no judge calibration, no human-human agreement, and no held-out split.
Batch 001 supplies no labels, and its nine rows remain in the golden corpus
without provenance, so `calibration_status` over all 18 golden cases reports
`eligible=False` (9 of 18 below the `independent` bar). The nine batch 002 rows
alone report `eligible=True`, which says only that their provenance clears the
bar. Preparing or publishing evidence does not create human provenance.
Confirmations and corrections require the intended adjudicator's actual
response and inspectable evidence.

### Judge calibration

Label provenance only determines whether labels are eligible for scoring. It
does not establish that the verifier judge is calibrated. A judge-calibration
report requires frozen, disjoint calibration and held-out splits containing
saved verifier verdicts paired with independent human references.

```bash
make eval-judge-calibration \
  JUDGE_CALIBRATION_PROTOCOL=/path/to/protocol.json \
  JUDGE_CALIBRATION_CASES=/path/to/cases.json \
  JUDGE_CALIBRATION_SEAL=/path/to/candidate-seal.json
```

The command is keyless and reads saved verdicts only. It verifies case hashes,
judge/model/rubric pins, deterministic checks, human provenance, split class
coverage, and every explicit threshold. Without an externally created seal it
returns a provisional calibration-only report and does not score the held-out
split. There is currently no qualifying human-labelled dataset in this
repository, so the real held-out run remains pending. Test fixtures exercise
the protocol without being presented as human decisions.

### Trajectory auditor scoring

`mergecraft eval trajectory-score --labels PATH --json` scores the eight
deterministic trajectory checks against a strict, versioned label set. Matching
uses exact `(rule_id, path)` multiplicities. Predictions attached to an
`unknown` label stay in the raw report but do not enter confusion counts or
run-level exact match. Undefined precision and recall remain JSON `null`.

The committed rows under `evals/trajectories/development/` are explicitly
`agent-seeded`. They include positive, negative, and unknown examples for every
check and exercise the offline scorer through `make eval-trajectory`; they are
not an independently labelled quality baseline. The report therefore remains
advisory with `quality_eligible: false`, even when a separate input contains
human provenance. Quality eligibility needs a maintainer-approved manifest
that freezes sample minimums, split membership, and tolerances before held-out
scores are viewed. The golden finding metadata prepared for #780 does not
contain tool-call trajectories and cannot supply these labels.

## Metric set

Computed by `mergecraft.evals.quality_metrics.compute_quality_metrics` against
a locality-matched baseline (`mergecraft.evals.scoring.score_findings`):

| Metric | Meaning |
|--------|---------|
| Blocker precision | Fraction of Critical-severity findings that hit a baseline issue. `None` when the run reported no blockers — not published, never a fabricated number |
| Severity accuracy | Fraction of locality matches whose severity agrees with the baseline. `None` when there are no matches (including zero findings) — not published, never a fabricated 1.0 |
| Duplicate rate | Fraction of findings that repeat an earlier overlapping finding |
| Unsupported-finding rate | Fraction of findings that did not hit the baseline (unadjudicated on an open-world corpus) |
| Contradiction rate | Fraction of findings that overlap an earlier finding at a different severity |
| Time to first useful finding | Wall time to the first baseline-matching finding, or unset |
| P50 / P95 latency | Percentile review latency; an empty sample is an error, never a fabricated `0.0` |
| Cost per review | USD attributed to the review |

The [history retrieval](../evals/history_retrieval/README.md#metrics) set is scored
separately, by `evals.history_retrieval.harness`:

| Metric | Meaning |
|--------|---------|
| Recall@5, Recall@10, nDCG@10, MRR | How many of a question's relevant past records come back, and how high |

Empty findings yield `0.0` rates (honest-zero), never NaN. Blocker precision
and severity accuracy stay `None` when there is nothing to score.

Release *targets* (not yet measured here): blocker precision above 95%, a
materially higher recall than a strong single-agent baseline, a low duplicate
rate, and a demonstrable verifier/judge contribution. Those targets are
hypotheses until a live result set fills them.

## What this page will not do

- Publish precision / recall / F1 as a product claim — that is #140.
- Put scores on `README.md`.
- Claim a ranking against other tools without a number on the same line as
  the claim, backed by a recorded result set.

## Reproducible live campaign

### Case selection protocol

Case selection is frozen before the first provider call, so nobody — not the
operator, not an agent — can choose the cases after seeing the results.

**Pool.** Public GitHub repositories are fixed in advance, covering at least
four languages. mergeCraft, `sevn-bot/tripll`, and every repository whose pull
requests mergeCraft has reviewed are excluded: a case the reviewer has already
seen is contamination. The licence is read from GitHub's licence API at the
pinned commit and must be permissive — MIT, Apache-2.0, BSD-2-Clause,
BSD-3-Clause, ISC or MPL-2.0. Copyleft licences are excluded because the
campaign redistributes patches and pre-patch context.

**Window and size.** Merged pull requests in a fixed date window, 5–400 changed
lines, at most 10 files, and not documentation-only, lockfile-only, generated
or vendored.

**Defective case.** A merged pull request P with a later commit F (within 180
days) that repairs lines P added or changed. The repair is identified by a
revert of P, or by a `Fixes`/linked issue describing the bug plus `git blame` of
F's removed lines pointing at P. The defect is the location in P's diff.

**Clean case.** A merged pull request with no revert and no later commit
touching its changed lines within 180 days.

**Sampling and exclusions.** Candidates are enumerated by a recorded query and
sampled with a recorded seed. Every exclusion is decided and written with a
reason before any review run. After the first run receipt no case is added,
dropped or relabelled; a defect discovered later belongs to the next campaign.

## Live detection eval (off gate)

The live detection eval measures whether `mergecraft review` finds real
defects when replayed at a merged PR's merge commit, using cases under
`evals/live_detection/cases/` (YAML). It reuses labeled-PR accuracy semantics
(file match within line slack; closed-world false positives on clean cases).
Results land in `evals/results/live_detection_*.json` with a short markdown
summary. This workflow is **not** part of `make eval-gate` or PR CI.

**Mining.** `mergecraft eval detection mine` classifies recent merged PRs using
the defective/clean window from the reproducible live campaign section below
(default 30 days, configurable). `mergecraft eval detection add-case` records a
single case. Bug rows store merge and fix/revert SHAs plus file/line locations;
`human_confirmed` stays false in automation (operators may set it by hand in
YAML only).

**Dry vs live.** `mergecraft eval detection run` is model-free by default: it
exercises mining/replay plumbing with stub findings from
`evals/live_detection/stub/`, enforces the leakage guard (the replay workspace
must not reach the fix commit), and prints the cost estimate a live run would
require. Live detection is not available in this build: `--live` always refuses with `live mergecraft review integration is not enabled in this build`.

**Split and compare.** A seeded hold-out (~⅓ of cases) is excluded from the
default run; use `--include-holdout` for a final check.
`mergecraft eval detection compare` runs a duplicated baseline to estimate the
noise floor, then accepts exactly one `.mergecraft` learnings change only when
recall rises more than that floor and clean PR false positives do not rise.

`make eval-gate` and `make eval-replay` check structural case integrity and
replay expected decisions without a provider. They do not measure live detection.
Use `make bench-detect BENCH_DETECT_ARGS='--model PROVIDER/IMMUTABLE_MODEL_ID --model-pin PROVIDER/IMMUTABLE_MODEL_ID --detection-corpus PATH --results-dir PATH --json'`
once per chosen model against the same frozen, patch-bearing corpus. Record its
Git tree SHA, exact model, rubric/source pins, expected case count, executed
case count, errors, latency and cost alongside each result. A missing detection
section or zero executed cases is not benchmark acceptance. Failures must remain
visible, not be scored as clean reviews.

Start with a small corpus containing a labelled defect and a clean case. Obtain
a spend ceiling and provider/model choices before expanding to the full bank.
`MERGECRAFT_RUN_TIMEOUT_S` and `MERGECRAFT_COST_BUDGET_USD` bound each review.
`MERGECRAFT_TOKEN_BUDGET` is an advisory usage target; exceeding it does not
fail the review. The campaign's `per_review_token_limit` is likewise an advisory
target: overages warn, retain the completed case's score, and record actual
tokens and the target in `journal.jsonl`. Timeout, per-review cost, and total
campaign cost ceilings remain enforced. The operator must also cap total campaign size. Preserve raw
case results for adjudication. Unmatched findings remain unadjudicated when
the reference labels are incomplete. Publish measured
results here or under `evals/results`, with a README link rather than unsupported
landing-page scores; reconcile #140's publication contract before closure.

After two complete saved runs exist, the keyless publication command verifies
the independently adjudicated label receipt, validated judge-calibration
receipt, current corpus hashes, immutable execution identities, raw finding
hashes, per-case scores, shared protocol pins, and configured cost ceilings:

```bash
make eval-publish-benchmark \
  BENCHMARK_CAMPAIGN_MANIFEST=/path/to/campaign.json \
  BENCHMARK_CAMPAIGN_RESULTS='/path/to/provider-a.json /path/to/provider-b.json' \
  BENCHMARK_CAMPAIGN_OUTPUT=evals/results
```

Older result sets remain readable but lack the execution receipts required for
publication. Unknown provider cost stays `null`; the report records the
approved conservative reservation without presenting it as measured spend.
The model pin is explicitly operator-declared and must equal the requested
slug; this runner does not prove that a provider alias resolved to a particular
backend revision. A floating slug is therefore not suitable for a publication
manifest, with one exception. If the provider publishes no versioned identifier
for a model, name it in the manifest's `unversioned_models`. The report then
states that its version is not fixed, and the release gate refuses a detection
summary that leaves this out. Never use the exception when a versioned
identifier exists. No independently labelled campaign manifest or live result is
committed yet.

`make test-wheel-corpus` installs the built wheel in a temporary target and
runs convergence outside the source checkout. This verifies packaging only.
The E2E workflow's optional real-harness smoke requires the trusted repository
variable `MERGECRAFT_E2E_LIVE_MODEL` and that model's credential. It permits one
180-second review with a 400,000-token (`LIVE_SMOKE_TOKEN_BUDGET` in
`scripts/live_image_smoke.py`, the authoritative value), 30-tool-call and $1
reported-cost budget.
It runs the actual installed image harness and requires a terminal verdict;
it is not a quality score or a substitute for the two-provider campaign.

The initial two-case smoke selection is frozen in
`evals/bench/smoke-manifest.json` with SHA-256 hashes of each patch and label file.
Copy only those named case directories into the campaign corpus directory.
It contains one seeded boundary defect and one clean documentation change.
These are agent-seeded labels, not independent ground truth; independent
adjudication and model/rubric pins remain prerequisites for comparison claims.
No provider, spend authorization, or measured result is implied by this manifest.

The live image smoke accepts `openai/`, `anthropic/`, `google/` or `gemini/`
model prefixes and passes only the selected provider credential into the container.
Unknown providers or a missing selected credential fail before starting Docker.
