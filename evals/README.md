# mergeCraft evals

Eval bank vs ReviewBench — what each mechanism measures and how to run gates.

**Audience:** satellite (scoped README for one directory)

ReviewBench-style benchmark infrastructure for mergecraft PR reviews.

## Two mechanisms, two jobs

These are often confused. They measure different things and belong in different places.

| | Eval bank (`evals/cases/`) | ReviewBench (`bench/review/`) |
|---|---|---|
| Question | *Did we break something we already fixed?* | *How good is the review?* |
| Source | real failures, via `mergecraft eval add` | frozen human-curated baselines |
| Cost | free, deterministic | one Docker environment per task |
| Gate | `make eval-gate`, plus promoted pytests in `make test` | none here; this repository no longer ships a runner |

Use the **eval bank** for per-PR CI. Use **ReviewBench** to compare versions or
providers — never as a per-PR gate, regardless of corpus size.

## Status

The frozen task corpus is **not** vendored here — it lives in
[sevn-bot/tripll](https://github.com/sevn-bot/tripll) under `bench/review/`
(delivered by [tripll#64](https://github.com/sevn-bot/tripll/issues/64), closed).
The Harbor agent that ran it from here has been removed, so there is no
`make` target for it in this repository.

It is currently **one benchmark task with two baseline issues**. That is enough to
prove a loop end to end and nowhere near enough to detect a quality regression
— scaling it means running tripll's `findings gate` / `findings promote` pipeline
over more merged PRs, which needs no new code here.

**Contamination warning:** tripll runs mergeCraft on its own PRs, so mining its
Finding graph can promote mergeCraft's own accepted findings into the baseline,
which it would then trivially rediscover. Every baseline row carries a mandatory
`provenance` field for exactly this reason. Keep `provenance: human` as the
primary corpus and report scores with and without the rest.

## Label eligibility bar

Scoring reports recall and precision for any corpus. Label provenance decides
whether those labels meet a configured eligibility bar. It does not establish
that a model judge is calibrated.

```yaml
adjudication:
  requireForCalibration: independent
```

Each label's `provenance` maps to an independence tier:

| `provenance` | Tier |
|--------------|------|
| `human` | `independent` |
| `jev-adjudicated` | `model` |
| `llm-adjudicated` | `model` |
| `agent-seeded` | `none` |

An unrecognised `provenance` string resolves to `none`, so a label can never
satisfy the bar by accident.

`requireForCalibration` accepts `independent` or `model` only. There is no
"no bar" setting: a zero bar would clear every provenance including
`agent-seeded`, which is precisely the claim configuration must not be able to
make.

Scoring still reports recall and precision for an agent-seeded corpus — the
numbers are real and useful for regression detection.
`ScoreReport.calibration.eligible` stays `False` unless every
label in the set meets `requireForCalibration`. One unadjudicated row is enough
to sink a corpus-wide claim, because a claim about the corpus is only as good as
its weakest label.

```text
  label eligibility: ineligible — 1 of 3 labels below the 'independent' bar
```

The same verdict is carried on `DetectionMetrics` so a persisted benchmark
result cannot show scores without it, and appears under the backward-compatible
`calibration` key in `eval score --json`.

A separate saved-verdict protocol measures judge calibration. It compares raw
`confirm|downgrade|drop` judge decisions with independent human references on
disjoint, hash-pinned calibration and held-out splits. Run it with
`make eval-judge-calibration JUDGE_CALIBRATION_PROTOCOL=... JUDGE_CALIBRATION_CASES=...`.
An externally supplied candidate seal is required before held-out metrics are
computed. No qualifying human-labelled paired dataset is committed yet, so no
validated judge-calibration claim is currently available.

## Adjudication

Who may assign a label is repo configuration; what the label is worth is the
calibration bar above. The two are answered separately so that enabling an
adjudicator can never by itself upgrade a claim.

```yaml
adjudication:
  adjudicators:
    human: { enabled: true,  independence: independent }
    jev:   { enabled: false, independence: model }
    llm:   { enabled: false, independence: model }
  requireForCalibration: independent
```

`enabled` is the approval gate: an adjudicator that is not enabled cannot label
cases. `independence` is recorded on the audit record; the tier used for
calibration comes from the derived `provenance`, never from this field.

Labels are written through `mergecraft eval adjudicate`, which is where the
policy is enforced:

```bash
mergecraft eval adjudicate baseline.json --id ISSUE-1 --by human
mergecraft eval adjudicate baseline.json --id ISSUE-1 --by llm --model judge-2 \
  --produced-by judge-1
```

Comment (`//`) and blank lines in a JSONL baseline are preserved: only the data
lines are rewritten, in place.

Baselines are envelopes — `{"closed_world": ..., "issues": [...]}` — and the
command rewrites the row in place, preserving every other key. Bare lists,
single-object documents, and JSONL are also accepted, and a JSONL input is
written back as JSONL rather than reindented.

An unapproved adjudicator exits non-zero and writes nothing. The row's
`provenance` is derived from the resulting record, never supplied by the caller.

A model adjudicator must name both `--model` and `--produced-by`. The check
fails closed on a missing identity: an unknown producer cannot be *shown* to
differ from the adjudicator, so omitting the argument is refused rather than
allowed. A human adjudicator carries no model identity and needs neither.

The command writes the adjudication record beside the derived `provenance`, so
the independence check leaves durable evidence rather than an unfalsifiable
claim:

```json
{
  "id": "ISSUE-1",
  "provenance": "llm-adjudicated",
  "adjudication": {
    "adjudicated_by": "llm",
    "model": "judge-2",
    "produced_by": "judge-1",
    "independence": "model",
    "at": "2026-09-19T15:04:21Z"
  }
}
```

**Self-adjudication is refused regardless of configuration.** A model may not
score labels its own pinned model produced; that is the circularity the corpus
already suffers from, and no config key waives it.

### Two independent raters and a written resolution

A publishable campaign label receipt names **two** raters. Each rater labels the
frozen case list independently, blind to the other rater's sheet and to any
reviewer output, and each label file is written from scratch.

```bash
make --no-print-directory -C evals adjudication-blank \
  CASES=/path/to/cases.json RATER=reviewer-a OUTPUT=/path/to/rater-a.md
make --no-print-directory -C evals adjudication-blank \
  CASES=/path/to/cases.json RATER=reviewer-b OUTPUT=/path/to/rater-b.md
```

The sheet lists case metadata only — repository, pull request, commits and
licence. A rater records, per case, the class (`clean` or `defective`) and every
implicated `path:line` location, in the label-set JSON shape:

```json
{"rater": "reviewer-a", "labeled_at": "2026-12-08T10:00:00Z",
 "cases": {"case-1": {"class": "defective", "locations": ["src/app.py:10"]}}}
```

Compare the two sets and write the resolution:

```bash
make --no-print-directory -C evals adjudication-compare \
  LABELS_A=/path/to/rater-a.json LABELS_B=/path/to/rater-b.json \
  OUTPUT=/path/to/resolution.json
```

The comparison prints the agreement before discussion — raw case-class
agreement, Cohen's κ on the case class and the location agreement — and lists
every disagreement in the resolution template. The two raters discuss each
disagreement and settle it together in writing: every disagreement needs a
discussion summary, a final label, who agreed and the date. `agreed_by` is a
JSON list with one name per entry, `["reviewer-a", "reviewer-b"]`; a sentence,
a name that is not one of the people involved and a repeated name are refused.
Names compare without case, invisible formatting or a leading `@`.
Spaces, dots, underscores and hyphens count as the same separator.
Each resolver must have at least two letters. Placeholders such as `TBD` and `n/a` are refused. When `resolved_by` is one of the raters (or names both),
`agreed_by` must list both raters; one rater deciding alone is refused. A third
person may settle a disagreement instead — set `resolved_by` to that person and
list them, or both raters, in `agreed_by`.
When both label sets agree on every case, no resolution of disagreements is
needed, `resolved_by`/`resolved_at` may stay empty, and the receipt records
`label_status: unanimous`. A disagreement the two raters cannot settle excludes
the case from the campaign with a written reason, within the draw's exclusion
limit (`labelling-impossible`). Freeze the receipt last — it pins both label
files and the resolution, and records `label_status: jointly_adjudicated` when
the raters settled their disagreements together, `independently_adjudicated`
when a third person did, or `unanimous` when the two label sets agree on every
case:

```bash
make --no-print-directory -C evals adjudication-freeze \
  MANIFEST=/path/to/manifest.json CASES=/path/to/cases.json \
  LABELS_A=/path/to/rater-a.json LABELS_B=/path/to/rater-b.json \
  RESOLUTION=/path/to/resolution.json OUTPUT=/path/to/receipts/labels.json
```

Pin the printed receipt hash in the manifest. A receipt with one rater, a label
file written after the first campaign run, or a resolution that disagrees with
the frozen baseline is refused.

### Independent review through HITL

Before a draw, approve either the file handoff above or a dedicated HITL run.
Use a private campaign root outside the checkout. Verify two distinct GitHub
subjects and publication aliases. If the operator is a reviewer, someone else
must control the coordinator token and private storage, including the HITL host. If
nobody independent is available, follow [the conditions below](#when-the-operator-runs-the-hitl-host).
Rehearse on a disposable HITL instance with synthetic data before using real cases.

HITL has no workflow built in. On the HITL side, for every instance:

1. Turn on GitHub login and blind review (`HITL_BLIND_REVIEW=1`).
2. Copy [mergecraft-independent.json](mergecraft-independent.json) to
   `$HITL_DATA_DIR/workflows/`. It is the same definition as
   `examples/blind/review.json` in HITL.
3. Approve it with `HITL_BLIND_WORKFLOWS=mergecraft-independent@2` and restart.
   Keep the approval until the settlement is imported: the adapter checks it on
   every call, also for a running batch.
4. Create the coordinator token for the run:
   `hitl token create <name> --scope blind --run <run>`.

The pinned `workflow_digest` is the SHA-256 of the definition as UTF-8 JSON with
sorted keys and no whitespace, not of the file's bytes. Recompute it from this
checkout before approving:

```bash
jq -cjS . evals/mergecraft-independent.json | sha256sum
```

The adapter computes the same value from its own copy. It refuses a server that
does not advertise exactly this ID, version and digest, because anyone allowed
to load workflows there could have used the ID first. A server or a digest from
version 1 is refused too.

The coordinator supplies a run-scoped blind credential through
`HITL_BLIND_TOKEN` and an approved HTTPS origin (HTTP only on loopback).
`CampaignHitl.check()` tests the authenticated capability before drawing.
After verifying the frozen patches, pass the approved sheet SHA-256, campaign
root and pinned line slack to `CampaignHitl.advance()` under the campaign
lock. It checks capabilities again and transfers just the 84 blank rows,
their IDs and routing. A retry uses the same body and idempotency key.
Never switch delivery mode or create a replacement batch on a timeout.
Use `poll_seconds` for a bounded wait, up to 60 seconds. Polling reports
counts and locks, with one alert after 24 hours of unchanged progress.
A refusal names its cause without quoting the reply: 401 is an unknown, expired
or revoked token, 404 is any other lack of access, 409 a closed action or a
changed run, and 422 a request HITL did not accept. HITL does not compare a pull
request URL with its repository, so the sheet parser refuses any mismatch.

**Reviewer guide.** Use the assigned account and independent review screen.
Work alone without AI assistance. Inspect only the change between the listed
base and head. Avoid comments, subsequent fixes and tool output. Keep notes
private and local. Save clean with no locations, or defective with every
distinct added-line location as `path:line`. Defer uncertain items and return
before finishing. Finish locks the whole submission. After both locks,
review only the disputed pairs. Choose one original answer and explain why,
or fill in only "Cannot be labelled because": `unavailable`,
`not-a-pull-request`, `duplicate` or `labelling-impossible`, optionally followed
by a colon, a space and an explanation, with no space at the end. HITL accepts
some values that the import refuses. Both reviewers must confirm the same
revision. Editing clears the earlier confirmations.

The private `hitl/` directory holds both read-only originals, hashes, comparison
and agreement before discussion, and the confirmed settlement. Keep it out of
publication. For exclusions, inspect `hitl/exclusions.json` and authorize its
exact SHA-256 before continuing. The adapter applies the existing limits to
staged copies and preserves the original draw. Freeze the resulting
`inputs/labels/reviewer-a.json`, `inputs/labels/reviewer-b.json` and
`inputs/resolution.json` with the standard receipt validator.

#### When the operator runs the HITL host

Whoever runs the host can read both reviewers' answers in its database and backups, and
can create tokens. HITL cannot prevent that. An operator who is also a reviewer may run
the host only under these conditions:

- Set `operator_custody` to `true` in `$ROOT/campaign.json` before G1, even if someone
  else keeps the private directory. The report then discloses it.
- Before G1, record the host, its HITL version, who administers it and that nobody
  independent was available.
- Someone else, or an agent, runs the coordinator. The operator creates one blind token
  for the run and stores it where the coordinator reads it, outside `$ROOT`, without
  displaying or keeping it. Replace it only if it is lost, and record the replacement.
- From distribution until both reviewers confirm the settlement, the operator sees the
  batch only through their own review screens. They do not use the blind token, or open
  the database, its backups or copies of either. An agent does not do so for them and
  shows only states, counts and digests.
- Backups made in that time stay unopened. If one must be restored, record it.
- Revoke the token once the settlement is imported. Record the output of
  `hitl token list` before distribution and after the revocation, so that the other
  reviewer can compare them.
- If the operator sees anything else before the settlement is confirmed, record it and
  stop. The affected cases cannot count as labelled blind.

The other reviewer is told about this before they agree to take part. These conditions
rest on the operator's word: they make the arrangement visible, not independent.

## Scoring

Score a run's findings against a baseline:

```bash
mergecraft eval score actual-findings.json ../tripll/bench/review/baseline.jsonl
```

A baseline issue counts as **located** when a reported finding overlaps its line
range in the same file — not when the two rows are equal. Equality scoring fails a
run for paraphrasing a finding it genuinely found, and cannot pass at all against
a corpus whose rows carry their own `rule_id` and `fingerprint`. Severity and
category agreement are reported alongside each match, never as match conditions;
corpus severity vocabularies (`high`/`medium`) are normalised onto
`FINDING_SEVERITIES` (`Major`/`Minor`) first.

`precision` here is **"how much of the output is corpus-confirmed"**, not a
false-positive rate: a real defect the human curator never recorded scores as
unmatched.

## Bank integrity

```bash
make eval-gate
```

This is **structural, not behavioural**. It proves every durable case still parses
against the current schema and provenance model and that ids are unique. It does
not replay verdicts: `replay_case()` is pure and takes the current decision as an
*input*, so replaying in CI would need a live agent run per case. The behavioural
signal is `mergecraft eval promote`, which turns a case into a permanent pytest
that `make test` already runs.

## Benchmark replay (W9)

Operator-triggered replay writes a versioned result set under `evals/results/`.
It is **not** wired into PR CI — live provider runs cost quota and need secrets.

```bash
make eval-replay
# or: mergecraft eval replay-bank --json
```

The multi-round convergence cases (`pr-216-eval-gate-matrix`,
`pr-250-memory-feedback`, `pr-253-scm-provider`) also carry replay inputs: their
`recorded_findings` are the findings the first review round raised on the real PR,
so structural replay recomputes a verdict for them (`failure`, a blocker was raised)
instead of leaving them `blocked`. A permanently blocked case counted as
inconclusive on every run, which put a fixed floor under `inconclusive_rate`
that no behaviour change could lower. Convergence across the later rounds is still
scored separately by `mergecraft eval convergence`.

CI compares structural replay to `evals/results/latest.json` with **zero regression**
on every baseline-passing case (per case id, not percentage bands). Any new passes
are reported as fixes; refresh the baseline from the same commit when those fixes
are intentional.

**Future live or LLM-judged metrics:** establish a noise floor with at least three
repeated runs on a frozen corpus before attaching any pass/fail threshold, and do
not use percentage tolerances when the corpus has fewer than 100 cases.

Each result set records:

- `rubric_version` (`VERIFIER_RUBRIC_VERSION`)
- `judge_pins` per provider (default: Claude + OpenAI)
- S5 `mode_prompt_versions` for every built-in mode
- `corpus_commit` (git SHA of the case files)
- structural decision-replay pass rate across the bank

Finding-location **precision / recall / F1** and false-positives-per-run come
from a live run. With missing API keys the harness records `skipped: no live
credential` and omits those metrics — do not fabricate a table in the README.

`mergecraft eval bench` runs **one** provider/model per invocation — its
`detection` section is that single provider's result, not the full
comparison. **Publishing requires ≥2 configured providers** (D12: reported
per provider, never averaged) — run `eval bench` once per provider (each
call gets its own timestamped result set and raw-findings directory, so
nothing overwrites an earlier run's evidence) and combine the separate files
at publication time (B7). A single-provider result set committed along the
way is an honest partial artifact, not a claim that D12 is satisfied.

### Two corpora, two questions (D7)

`evals/cases/` (the bank above) and `evals/bench/mergecraft/` (below) answer
different questions and are never conflated:

| | `evals/cases/` (bank) | `evals/bench/mergecraft/` (detection corpus) |
|---|---|---|
| Question | *Did the gate make the right decision?* | *Did the review find the right lines?* |
| Ground truth | `recorded_findings` + `expected_decision`, no patch | a patch + `baseline.json` (`{"closed_world": bool, "issues": [...]}`) |
| Cost | free, keyless — `replay_case()` recomputes the verdict | needs a live provider — runs `mergecraft review` for real |
| Consumer | `mergecraft eval replay-bank`, the `gate_matrix` fields | `mergecraft eval bench`, the `detection` section |

A bank case cannot answer a detection question (no patch to review) and a
detection case cannot answer a gate question (no `expected_decision`).
`discover_detection_cases`
silently ignores anything shaped like the other corpus rather than erroring.

### Live detection join (B3, #140)

```bash
make bench-detect
# or: mergecraft eval bench --model anthropic/claude-sonnet --json
```

Joins the keyless structural replay above with a live run against
`evals/bench/mergecraft/`: each case's patch is reviewed via the same offline
engine as `mergecraft review`, scored against its `baseline.json` with
`score_findings()`, and folded into the `detection` section of the published
result set (`evals/live_run.py`).
The structural section always populates; `detection` is `None` with a typed
`skipped_reason` — `"no live credential"` or `"no patch-bearing cases"` — when
it cannot run, never a fabricated zero. B4 seeded the detection corpus (43
patch-bearing cases); as of this writing no live provider credentials are
configured in CI, so every `bench-detect` run there reports the former.

### Seeded corpus (human-labelled, W9.0)

| Class | Count | Case ids |
|---|---:|---|
| Correctness | 3 | `issue-75-crashed-run-not-permissive`, `bench-correctness-off-by-one`, `bench-correctness-null-guard` |
| Security | 3 | `issue-75-narrative-approval`, `issue-75-untrusted-never-approves`, `bench-security-hardcoded-token` |
| Cross-file breakage | 2 | `bench-crossfile-api-signature`, `bench-crossfile-export-removed` |
| Adversarial / no-op | 2 | `bench-adversarial-clean-diff`, `bench-adversarial-minor-only` |

Ground truth is the human-labelled corpus above. LLM-as-judge scoring is a
separate measured component when live runs are enabled.

Every case added by B4 (the `evals/bench/mergecraft/` detection-corpus patches
and their `evals/cases/bench-*` bank entries) is agent-seeded/synthetic rather
than human-mined — every such row carries `provenance: agent-seeded` — and is
distinct from both the human-labelled table above and the human-provenance
tripll ReviewBench corpus described earlier in this document; caveat it
separately when publishing (B7).

Provider set defaults to **Claude + OpenAI**; estimate ~10–30 tokens per case for
a minimal live probe. Full live `mergecraft review` runs are operator-triggered, not PR CI.

### Keyless publication validation

Live case results now carry optional versioned receipts for the exact patch,
baseline, raw findings, elapsed time, and known-or-unknown provider cost. They
also carry the actual detection execution identity separately from structural
replay defaults. Older artifacts remain readable, but they cannot be published
because those facts cannot be reconstructed honestly after a run.

`mergecraft eval publish-benchmark` validates an approved two-provider campaign
manifest and two saved result sets without credentials. It verifies independent
label and judge-calibration receipts, immutable model pins, current and executed
artifact hashes, shared prompt/judge/rubric/scorer pins, raw recomputed scores,
complete case counts, and operator budget ceilings. The Make wrapper is:

```bash
make eval-publish-benchmark \
  BENCHMARK_CAMPAIGN_MANIFEST=/path/to/campaign.json \
  BENCHMARK_CAMPAIGN_RESULTS='/path/to/provider-a.json /path/to/provider-b.json' \
  BENCHMARK_CAMPAIGN_OUTPUT=evals/results
```

No approved campaign manifest or real comparative result is committed. The
agent-seeded smoke manifest remains an integrity/readiness artifact only. Model
pins are operator declarations that must exactly equal the requested slug; the
runner does not turn a floating provider alias into verified immutable identity.
Name a model without a versioned identifier in `unversioned_models`, so the
report discloses it.

## See also

- [docs/eval-bank.md](../docs/eval-bank.md) — eval bank layout and CI gate semantics
- [docs/README.md](../docs/README.md) — generated documentation index
- [Landing README](../README.md) — consumer install and feature overview

## Repeated held-out detection campaign

Use the operator harness to run the same independently labelled,
closed-world corpus at least three times per provider. Start with the
[bounded campaign inputs and receipts](../docs/eval-methodology.md#reproducible-live-campaign).
The case selection protocol — pool, permissive-licence allow-list, date window,
defect and clean definitions, recorded seed, and written exclusions — is in
[the case selection protocol](../docs/eval-methodology.md#case-selection-protocol).
Keep the actual held-out cases in an access-controlled snapshot until the
campaign completes. The operator should freeze case selection, prompts and
model pins before running and confirm that the held-out changes were never
used to tune the reviewer or the judge.

Each case needs a unified diff, a `baseline.json` with an explicit
`closed_world: true` and an `issues` array, and a `repo/` directory next to
the patch with the files from before the patch. An empty issues array denotes
an independently labelled clean case. Repository context must exclude symlinks, Git metadata,
and files named `.env` or beginning with `.env.`. Every positive issue needs
`provenance: human` and a valid path and line range. Include both defect and
clean cases. Repository context is copied into a fresh scratch directory
for each review and verified against its approved hash. The review runs with
untrusted repository settings and shell disabled. A private scratch-only
trace records reviewer dispatches with content capture and remote export
disabled. The harness requires a completed review of the full pinned patch
and one successful dispatch to the pinned model. The offline engine can retry
a transient failure. The harness rejects any resulting multi-attempt review
after execution, so it cannot prevent the retry from consuming provider quota.
Provider-internal transport retries are outside that dispatch count.

In the same directory as the campaign manifest, create a repeat protocol
with these fields.

| Field | Value |
|---|---|
| `schema_version` | `"1.0.0"` |
| `campaign_manifest` | Relative path to the approved campaign manifest |
| `campaign_sha256` | SHA-256 of the exact manifest bytes |
| `split` | `"held-out"` |
| `repetitions` | Integer, at least 3 |
| `context_sha256` | Object mapping each exact case ID to its `repo/` digest |

The manifest's `scoring` key is `"location"` (the default: the deterministic
location scorer on closed-world, two-rater labels) or `"judge"` (a calibrated
model judge, which requires the judge-calibration receipt).

Compute each context digest with `make --no-print-directory -C evals detection-context-sha256
CONTEXT=/path/to/case/repo`. The approved group spend ceiling in the campaign
manifest must cover `models × cases × repetitions × per_review_cost_budget_usd`.
The harness passes the configured time and cost limits and the advisory token
target to the offline evaluator. The harness records spend reported by the
evaluator. Each recorded amount, including a partial cost, counts toward the
per-review and cumulative spend checks. The cumulative known spend stops
later attempts at the approved ceiling. Reported cost can include provider or
catalog estimates. Total tokens are unavailable in the offline receipt. The
harness rejects any case configuration that scales the approved review bounds.
Use provider-side limits to cap actual charges.

From a clean checkout with the development environment installed, supply a
new results directory outside the held-out corpus.

```bash
make -C evals detection-run PROTOCOL=/path/to/repeat.json RESULTS=/path/to/results
make --no-print-directory -C evals detection-summarize \
  PROTOCOL=/path/to/repeat.json RESULTS=/path/to/results > /path/to/summary.json
```

The rescore runs without credentials. It checks the two-rater label receipt (and the judge-calibration receipt when the manifest scores with a judge),
the approved protocol and context digests, common evaluation pins, the model
and case sets, and the recomputed scores against each run's hashed raw findings.
Each run receipt binds the protocol, context hashes, run number, and model to
its result and records the cases with one observed dispatch. A run is saved
after each review and can be resumed. One that is still missing, partial or
failed makes the comparison ineligible. Its recorded
case failures remain available in the individual result sets and journals.

The summary also reports two verdict-based rates. **Unsafe-approval rate** is
defective reviews that approved over completed defective reviews;
**false-block rate** is clean reviews that requested changes over completed
clean reviews. Both carry the same case-clustered interval and a per-run value,
and stay `null` when nothing was attempted in that class.

Precision, recall and F1 pool the counts across the completed attempts for
each provider. Findings on overlapping lines in the same file are collapsed
using the eval scorer's duplicate rule with zero line slack. This is a location
surrogate for duplicate reports and can merge distinct findings at one
location. Issue matching then uses the campaign's recorded line slack. The
95% percentile intervals for precision and recall draw 2,000 resamples of
whole case IDs with replacement, carrying all attempts for each sampled case.
A resample with a zero denominator contributes no value to that metric.
Between-run sample standard deviations and every run's point estimates show
how much the reviewer varied across repetitions. Rates with no denominator
are `null`.

Clean-case false-positive rate counts only completed reviews of zero-issue
cases with any reported finding. The report also shows deduplicated findings
per clean review, median latency, and known-cost coverage. Total and median
cost are `null` if any completed review lacks a fully reported cost. The
known spend subtotal includes every recorded amount and identifies how many
reviews have only partial cost coverage. The report is written to stdout
and the harness leaves the release baseline untouched.

Run `make evals-check` from the repository root to lint, type-check, and test
the harness without provider credentials. Both `make ci-static` and
`make ci-resume` require this check.

## Labeled PR accuracy (synthetic corpus)

`evals/labeled_pr_accuracy/` is a self-contained precision/recall suite over
synthetic diffs with frozen ground truth. Use **replay** in CI (recorded
findings JSON); use **live** to score a real `run_offline_diff_review` run when
credentials are available. See [labeled_pr_accuracy/README.md](labeled_pr_accuracy/README.md).

### Operator checklist for a live campaign

Every step runs before the first provider call; each produces a file the
operator keeps for publication.

Before spending provider quota, exercise the tooling and runbook with
`make -C evals campaign-dry-run OUT=<dir outside the checkout>`. It builds a
synthetic campaign at the release bar's size, runs the runbook's campaign
commands in order, and expects the gate's final synthetic refusal. It also
draws each class again from its recorded population with `detection-draw` and
fails when the seed, the size or the population differs from the manifest. It
proves the tooling works end to end; it proves nothing about review quality and
its output is never a result.

1. Fix the repository pool and date window in a rules file and run
   `make -C evals campaign-build`. It records the query, pool and seed, checks
   each licence against the allow-list and draws the cases.
2. Leave out a drawn case only with `make -C evals campaign-exclude` and a
   written reason. `campaign-cases-check CASES=… MANIFEST=…` checks the list.
3. Give each rater a `make -C evals adjudication-blank` sheet; they label
   alone and blind, without reviewer output; `adjudication-compare` lists the
   disagreements with the agreement before discussion. The two raters settle
   each disagreement together in writing (or a third person settles it);
   `adjudication-freeze` writes the `1.1.0` receipt with the matching
   `label_status` and `make -C evals campaign-pin-receipt` pins its hash in the
   manifest and refreshes the protocol.
4. `make -C evals campaign-build` builds each case's patch and `repo/` tree;
   after labelling, `make -C evals campaign-manifest` writes each
   `baseline.json`, the manifest (`repetitions: 3`, `scoring: location`, two
   providers with immutable pins) and the repeat protocol with its context
   digests. See [the runbook](../docs/live-captures-and-campaign.md#building-the-cases).
5. Pilot on two non-campaign cases, record the reported cost per review, set
   `per_review_cost_budget_usd` to twice the pilot maximum, and get the spend
   ceiling approved. Pilot cases are not campaign cases.
6. `campaign-build` records the draw. By hand: fix `campaign_id` and each class's
   population first, then let `make -C evals detection-draw POPULATION=…
   CAMPAIGN_ID=… SIZE=…` write the class's `samples` entry with the seed
   derived from the population and the campaign id; add the written
   exclusions, set every case's `selected_by` to
   `sample:<seed>:<population-sha256>:<n>`, and set `max_attempts_per_case`.
7. `make -C evals detection-run PROTOCOL=… RESULTS=<campaign dir>/runs`, then
   `detection-summarize`; keep the raw outputs. The run seals the label sets
   and the resolution in `<campaign dir>/seals.json` before its first review
   and logs every attempt in `<campaign dir>/attempts.jsonl`.
8. An incomplete run makes the comparison ineligible: continue it with
   `RESUME=1`, which repeats only the reviews that failed or never ran. To start
   over, move the run directory aside, keep `seals.json` and `attempts.jsonl`,
   and re-run with `DISCARD_REASON="…"`; never edit recorded results or the
   attempt log.
9. Keep the sealed inputs under `evals/campaigns/<id>/` and copy the run
   outputs unchanged into `evals/results/campaigns/<id>/`; render `report.md`
   with `make -C evals quality-report`, and confirm
   `mergecraft eval gate --require-published-detection evals/results/campaigns/<id>
   --published-manifest-root evals/campaigns/<id>` passes. A campaign smaller
   than 30 clean and 30 defect-bearing cases is published with its intervals
   and reported as `below_release_bar`.

See the [1.0 exit criteria](release-criteria.md) for the publication bar and
the rules the gate checks, and the
[operator runbook](../docs/live-captures-and-campaign.md) for the exact
commands.

### Publication review

After the matrix completes, the coordinator recomputes the summary and report.
It records the deduplicated finding count and number of clean attempts per
provider in `results/quality-targets.json`. A provider meets the target when it
has clean attempts and ten times the finding count is at most the number of
those attempts. An honest miss can pass the integrity gate.

Review the exact files under `inputs/` and `results/` before G4. Only
`inputs/cases/*/repo/` is omitted. The automatic screen rejects links,
unexpected file types, known credential patterns and literal configured tokens.
Personally check licences, redistribution rights, identifying details and patch
contents. Stop on any concern and preserve the sealed originals.

After approval, Git and the authenticated GitHub CLI publish the verified pair
on one `evidence/<digest>` branch into `test`. A lost response triggers a lookup
by branch. If creation remains uncertain, inspect GitHub and the private request
marker before recovery. Never retry by changing the digest. The coordinator
waits for checks, operator merge and promotion. It compares both promoted trees
with the approved bytes and rechecks the release gate before writing
`handoff.json` for 0059. It performs no merge or promotion.

## Private six-language campaign preflight

Use a private directory outside the checkout with mode 0700. Keep it under
independent custody when the operator also reviews. If nobody independent is
available, the operator may keep it under these conditions:

- Set `operator_custody` to `true` in `$ROOT/campaign.json` before G1. The report
  then discloses it, and the release gate refuses a detection summary that does not.
- Keep the directory on a machine that neither rater labels on. Someone else, or an
  agent, runs the steps and shows only gates, digests and totals.
- While the raters label, keep the directory encrypted with a public key whose private
  half only the other rater holds. After the draw, copy out the sheet, encrypt the
  directory, check that the encrypted copy restores, then delete the original and any
  other copy. The other rater releases the key once both label files are final and
  each rater has the other file's SHA-256. If the other rater cannot hold a key,
  record that before G1.
- Until G2 is approved, the operator reads nothing in the directory. They receive
  `inputs/sheet.md` and the template of disagreements as copies, like the other rater.
- If the operator sees anything else before G2, record it and stop. The affected
  cases cannot count as labelled blind.

Prepare `$ROOT/preflight.json`
with the actual candidate and exposure records. This small example deliberately
falls short of a full cohort.

```json
{
  "campaign_id": "example-01",
  "repositories": ["example/project"],
  "merged_from": "2024-01-01",
  "merged_to": "2024-03-31",
  "clear": ["example/project"],
  "reviewed": [],
  "excluded": [],
  "discover": true
}
```

With a GitHub CLI login that can read public repositories, issues and pull requests,
run `make -C evals campaign-preflight ROOT="$ROOT"`. This reads GitHub and creates
bare clones. It never runs project code or draws cases. Optional `discover` adds
up to ten recently updated public projects per language to the seed list. Check
the private `preflight/proposal.json` for names awaiting exposure review. Record
independent clearance in `clear`. Prior reviews and exclusions always take precedence.
An unknown licence or unknown exposure keeps the project out. Retry after resolving
permissions, incomplete searches or missing history. Successful probes are cached
by project, revision, window, context limit and language policy.

Allow 180 full UTC days after the window closes. Only Python, JavaScript, TypeScript,
Rust, Java and Go qualify. The entire change is checked before repository caps,
including tests, deleted files and both sides of renames. Unknown file types are
skipped conservatively. Mixed changes count once by most changed source lines,
then alphabetical order. The proposal minimizes cohort size within 10–14 projects,
then maximizes coverage, then prefers alphabetical names. It requires four candidate
languages and 72 clean and 96 defective candidates after caps of eight and eleven
per project. These sampling signals never establish a human answer.

Only the coordinator should pass the approved proposal digest to the draw after
G1. It selects 36 and 48 cases once. For a standalone approved draw, run
`uv run python -m evals.campaign_preflight "$ROOT" --draw "$G1_DIGEST"`
from the repository root. Resume with the same root and approved digest after
interruption. Use `uv run python -m evals.campaign_preflight "$ROOT" --verify`
to recheck the sealed draw without probing. Both commands print the sheet hash.
Use the coordinator throughout a supervised run instead of mixing these modes.
Keep `preflight/`, including the journal, clones and `coverage.json`, private.
Only `inputs/sheet.md` supplies case data for blind handoff. Verify the frozen
patches and contexts again before transfer and publication. Keep the language
breakdown private until both reviewers finish, even if fewer than four languages
appear in the draw. Never redraw to change representation.
