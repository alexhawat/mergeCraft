# Split review rollout evaluation and decision record

**Audience:** contributor / operator · **Scope:** offline evaluation and promotion evidence for automatic split review.

This page describes how the seeded-defect comparison for automatic split review is
constructed, scored and recorded, and how an operator promotes or rolls it back. The
committed record remains pending because the paired quality evaluation has no live
results yet. Synthetic fixtures exercise only the evaluator.

## Primary reviewer sizing

In the first sample the primary reviewer completed 197 of 200 eligible parts. The
one-sided 95% Wilson lower bound was 96.31%, above the 90% requirement.
The original limits were 54 changed hunks and 2,914 diff lines per part.
These are separate observed maxima. The bound describes the pooled sample.
It does not establish a completion rate for parts at both limits or for each PR.

Two parts came from the initial trial on PR #1908. The other 198 were fresh
reviews of historical changes on 21 isolated drafts. The historical sample
favored changes that could reproduce the original filtered diff without
changing the trusted workflow or configuration. Each run used the primary
reviewer and could neither approve nor publish a review.

The [part ledger](../evals/labeled_pr_accuracy/split_sizing_2026-12-24.csv)
lists the source PR, trial PR, Actions run ID, part size, outcome and SHA-256
of each archived part file. Three unfinished parts from PR #1846 count against
completion. The operator input excludes two confirmed provider rate limits
before reduction (run 51468398686 part 7 and run 51468980523 part 5).
Both were reported as failed runs rather than structured infrastructure errors.
The ledger keeps both exclusions. Use the archived packets with the reducer
to regenerate the row. The ledger alone cannot prove coverage.

### Targeted follow-up on 2026-12-24

The primary reviewer completed 37 of 37 [additional parts](../evals/labeled_pr_accuracy/split_sizing_dense_2026-12-24.csv)
from 13 historical PRs. Before running the reviewer, we selected parts with
55–160 changed hunks and at most 2,914 diff lines. The observed range was
55–136 hunks. The drafts replayed historical file contents on isolated
branches. We omitted workflow and configuration changes to keep the trusted
review environment fixed. The ledger reports the included and original file
counts and the actual hosted partition sizes.

The combined sample has 234 completions in 237 eligible observations. Its
one-sided 95% Wilson lower bound is 96.88%. The reducer now selects
**136 hunks and 2,914 diff lines** per part. The targeted sample alone has
a lower bound of 93.19%. Parts from the same PR can share failure modes.
These estimates describe the sample and do not guarantee success on a new PR.

The previous 54-hunk limit ruled out all three large promotion replays.
With the updated row, offline planning produces the following cuts on the
original filtered diffs. The run counts include one integration pass.

| PR | Changed hunks | Parts | Largest hunk count | Largest line count | Runs |
| --- | ---: | ---: | ---: | ---: | ---: |
| #1774 | 613 | 11 | 129 | 2,761 | 12 |
| #1834 | 624 | 14 | 103 | 2,856 | 15 |
| #1799 | 1,355 | 18 | 133 | 2,488 | 19 |

These plans do not establish review quality or authorize automatic execution.

## Codex backup reviewer sizing

On 2026-12-31 the Codex backup reviewer completed 200 of 200 eligible parts with
`openai/gpt-6.1-terra` on Codex 0.179.0 and the Action image
`sha256:ef408b67f22bb4eb433623643336d8a0843864c31330c1beaa1af7d3c34e9037`.
The one-sided 95% Wilson lower bound is 98.67%, above the 90% requirement. The
observed maxima are 54 changed hunks and 2,914 diff lines per part. There were no
exclusions, retries, fallbacks or rate limits.

The parts replay historical changes from 21 source PRs on isolated drafts. The
reviews ran in local containers with a ChatGPT login and a read-only GitHub
token, so none could publish. Two reviews were suspended for about 45 minutes
and finished on their first attempt.

The [part ledger](../evals/labeled_pr_accuracy/split_sizing_terra_2026-12-31.csv)
lists each part's size, verdict, finding count and the SHA-256 of its archived
record. The ledger alone cannot prove coverage. Use the archived records with
the reducer to regenerate the row.

An earlier run of the same 200 parts, with `openai/gpt-5.6-terra` on an older
image, completed 182. Its 18 unfinished parts were first repeated as a separate
trial, which is not counted here. The model and the image both changed, so the
improvement cannot be credited to either one.

This row covers the backup reviewer only. The primary reviewer's row was measured
on an older image and does not apply to this one. The result shows that reviews
finish. It does not measure review quality or authorize automatic execution.

## Paired boundary corpus

`evals/labeled_pr_accuracy/cases/rollout_boundary_cases.yaml` extends the synthetic
labeled PR suite with 40 distinct changes, ten in each required category:

- `stale_caller` — a changed signature with a changed caller that still passes the old
  arguments;
- `removed_authorization` — a removed admin guard with the calling route in another
  part;
- `incompatible_migration` — a column rename that a changed reader still queries by
  the old name;
- `renamed_configuration` — a renamed config key that a changed consumer still reads.

The 40 cases are distinct interactions with different logic, not renamed clones;
there are no duplicate cases after digit normalization. Five incompatible migrations
also record an unchanged reader (for example an old order query or signup insert)
that the migration breaks, with that reader kept as base context rather than changed
in the diff. Each case records its seeded finding location, severity, expected
interaction and `enforced_cut` (part count, seed part, neighbor path and neighbor
part). Validation rejects fewer than 40 distinct changes, duplicate ids, diffs or
seeded locations, a missing category, a missing unchanged-reader regression, an
anchor outside the added diff lines, a changed path without base file content, a
diff that fails to apply to the recorded base files, and any defect that stays
inside one part. The enforced cut is computed with the same `scripts/split_review.py`
planner the workflow uses, so the two files genuinely land in different parts.

## Repeated arms and pairing

`evals/labeled_pr_accuracy/rollout.py` defines three repetitions per change for three
arms: ordinary single review (where a single run can finish), split without the
integration run, and the full split. Every change-repetition has a stable pairing id
(`<change>:rep<n>`). Observation validation rejects a missing arm or repetition,
duplicate observations, and any head or reviewer binding mismatch. An ordinary single
review that does not finish is preserved as a documented incomplete outcome with its
reason, counted in single-run attrition and marked `unpaired_single_incomplete`; it is
never treated as a miss or as approval. Incomplete results in the split arms are not
accepted.

Each boundary case describes one severe defect. Its severity comes from the
ground truth, so a correct diagnosis labeled Minor still counts for recall.
The scorer accepts a location on the changed contract or its consumer within
the configured line slack and the file's postimage. For unchanged readers,
the consumer is the recorded reader, never the migration registry.

One finding must name the interaction. The scorer matches at least one whole,
case-insensitive word or literal phrase from each group in `diagnosis_terms` in
the same message. A phrase contains up to three consecutive words on one line.
Inline identifiers count. Fenced code, indented excerpts,
quotes and separate evidence fields do not supply a diagnosis. This deterministic
proxy can miss paraphrases or misread negation. Audit disputed matches before
drawing conclusions. Keep the labels and term groups out of reviewer inputs.
Two findings on opposite sides can earn only one hit. Other findings count
toward reported false positives. Changes to a fixture require fresh observations
against its new base and head. Never reuse results from an older migration pair.

The paired severe
recall difference is the full split's recall minus the single review's recall over the
paired observations, with a 95% interval from a deterministic change-cluster bootstrap:
the 40 independent change clusters are resampled together with their three repetitions,
never 120 independent repeats. Repeated misses concentrated in one change therefore
widen the interval instead of being hidden by pseudoreplication.

## Quality criteria

All three conditions must hold, or the quality result is `hold`:

1. the lower bound of the 95% interval for the paired severe recall difference is not
   below minus five percentage points (the point estimate alone is not enough);
2. the full split's boundary recall is at least 90%, with its 95% change-cluster
   interval stated;
3. zero approvals with incomplete required evidence across every arm.

The report also gives per-arm denominators, single-run attrition, and false positives
per change across every arm. False positives are reported, not gated, in the first
round. Missing measurements never turn green. The evaluator is offline and read-only:
it makes no model call, dispatches no workflow, changes no repository mode, and never
treats missing data as approval.

## Decision record and stages

`evals/labeled_pr_accuracy/rollout_record.json` is the committed operator decision
record for the current binding (model `opencode-go/deepseek-v4.1-flash`, `opencode`
harness 2.6.4, Action image digest `sha256:b9cd0ece3e6d9278c0cf3cd8f0555930849b02b34bb64cbace5e533b7668f83c`,
coverage implementation `mergecraft-coverage-v1`). It records the exact binding, sizing
evidence, dates, source artifacts, per-stage eligibility and pass or hold reasons.

The two rollout stages are distinct:

- **Promotions (`test` to `main`)** become eligible for operator approval only after a
  measured sizing row matches the exact reviewer binding and recorded review results
  pass all quality criteria with their dates and source artifacts. A recorded quality
  report must include its exact binding, reviewed head, measurement date, slack,
  bootstrap settings and complete 40 changes x 3 repetitions x 3 arms observations;
  the evaluator recomputes every denominator and criterion from those observations
  and rejects a bare `criteria.pass`, forged or inconsistent reports, missing fields
  or any synthetic label. Missing sizing, synthetic fixture scores, a wrong image
  digest or a different binding keeps the record `pending`; a failed recomputed
  criterion holds it. A caller-supplied measurement date must match the recorded
  quality report date; a mismatch stays pending instead of moving the promotion window.
  Promotion enablement still needs an operator decision.
- **Ordinary pull requests into `test`** additionally need at least two weeks (14 days)
  of promotions with zero disputed approvals. The window starts at `promotion_started`,
  must not predate promotion eligibility (a pre-promotion window is not counted), must
  not be in the future, and must have complete dates; otherwise the ordinary-PR stage is
  not eligible. Even when eligible, ordinary test pull requests still require separate
  operator consent.

An operator approval is still required for both stages; the record never enables
`auto` by itself. The committed record remains `pending` until the quality evidence
is available and evaluated.

## Recovery and rollback

When the record is `pending` or `hold`, read its `reasons` list and the matching
`stages` entry. Recovery steps:

- **Missing or mismatched sizing row:** collect recorded shadow-plan and manual-split
  part results for the exact binding, regenerate `.mergecraft/split-sizing.json` with
  `scripts/measure_split_sizing.py` (at least 200 eligible parts, lower bound at least
  0.90), commit the table to the base branch and rerun the record with the new table.
- **Missing or synthetic quality results:** record actual reviews of the 40 paired
  changes for all three arms and three repetitions, then evaluate them with
  `source: recorded_live`, their measurement date and source artifacts. Never promote
  on fixture output.
- **Failed quality criterion:** fix the split reviewer or integration path, repeat the
  recorded runs and rebuild the record; do not relax the thresholds.
- **Incomplete window, pre-promotion or future dates:** supply the real promotion start
  date after eligibility, record the full two-week window without disputed approvals,
  and keep operator consent explicit for ordinary PRs.
- **Wrong image or binding:** recalibrate for the exact model, harness version, Action
  image digest and coverage implementation; rows for another image do not apply.

Rollback at any stage is one setting: set `review.splitReview.mode: manual` on the
base branch. The record always reports `rollback: {"setting": "review.splitReview.mode",
"value": "manual"}`. Rolling back stops automatic split planning and leaves manual
`split_parts` runs working as before.

## Commands

```bash
# Run the offline evaluator tests
uv run pytest tests/evals/test_split_review_rollout.py tests/ci/test_split_review.py -q

# Replay the general labeled PR suite (unchanged pipeline control)
uv run python -m evals.labeled_pr_accuracy.harness replay

# Inspect the committed pending decision record
uv run python -c "from evals.labeled_pr_accuracy.rollout import load_rollout_record; print(load_rollout_record()['status'])"
```
