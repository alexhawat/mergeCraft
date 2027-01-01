# mergeCraft 1.0 exit criteria

All criteria must be met before tagging 1.0.

1. Verify on main that revision identity, checkout and findings remain tied to
   the reviewed head. Composed regression tests exercise stale heads, finding
   provenance, verdict integrity and fail-closed delivery together.
2. Publish a reproducible detection report with at least two distinct providers,
   immutable model pins, and at least three complete recorded runs per provider
   on the same frozen, independently labelled held-out corpus. Every
   case must carry repository context and a closed-world baseline. Report
   deduplicated precision, recall and F1, case-clustered intervals, between-run
   variance, the clean-case false-positive rate, incomplete attempts, median
   latency and median cost with measurement coverage. A model whose provider
   publishes no versioned identifier may take part only if the campaign
   configuration names it in `unversioned_models` before the draw. The report
   must then state that its version is not fixed and give the dates of the
   runs. The clean-case target
   is at most one deduplicated finding per ten adjudicated zero-issue review
   attempts for each provider. Report the number of distinct cases and the
   confidence intervals with the point estimates. Use at least 30 distinct
   clean cases and 30 distinct defect-bearing cases for a comparative claim.
   Repeated runs increase measurement of model variability within those cases.
3. Ship draft-aware review triggers, a read-only review discussion mode and
   a learning workflow that requires maintainer approval before applying
   dismissals, resolutions or reactions to future reviews.
4. Freeze `schemaVersion: 1` and ship `mergecraft config migrate`. Document a
   deprecation policy that emits warnings for at least one minor release
   before removing the deprecated contract.
5. Make the default update path install a released version and verify the
   consumer pin-update automation against a release candidate.
6. Back every configuration advertised as supported in the support matrix
   with a CI lane. Mark community-configured entries separately.
7. Document the CLI commands, Action inputs, MCP tools and exit codes covered
   by the 1.0 stability promise. Mark experimental surfaces explicitly and
   contract-test the supported surface.

The [repeated detection harness](README.md#repeated-held-out-detection-campaign)
implements the campaign and credential-free rescore. Publication depends on
independent two-rater human labelling and on recorded live runs. Independently
labelled means each of two raters labels every case alone and blind; each
disagreement is then settled in writing either by the two raters together
(`label_status: jointly_adjudicated`) or by a third person
(`independently_adjudicated`); when both label sets agree on every case the
receipt records `label_status: unanimous`. The gate accepts all three. Joint
settlement is weaker evidence than an independent third person, and the
published report states the method (or that there were no disagreements) and
the agreement before discussion (raw agreement and Cohen's κ). The operator may
keep the private campaign files or run the labelling server while also labelling only
if the campaign configuration sets `operator_custody` before the draw and the report says so. Judge
calibration ([#736](https://github.com/alexhawat/mergeCraft/issues/736),
[#735](https://github.com/alexhawat/mergeCraft/issues/735)) gates judge-scored
claims only; a campaign scored by the deterministic location scorer on
closed-world, two-rater labels needs no judge receipt. [#780](https://github.com/alexhawat/mergeCraft/issues/780), the first
adjudication batch, was closed as not planned on 2026-11-23. Batch 002's
nine candidates were confirmed by one human rater on 2026-11-25
([#1551](https://github.com/alexhawat/mergeCraft/issues/1551)); they supply no
judge calibration. No qualifying detection result has been produced.

## What the published-detection gate checks

`mergecraft eval gate --require-published-detection <campaign dir>` reads the
campaign directory (`summary.json`, `runs/`, `seals.json`, `attempts.jsonl`)
and the sealed inputs beside the manifest. Besides the artifact hashes, the
pinned execution identity, three complete runs per provider and the 30 clean and
30 defect-bearing cases, it refuses a campaign on any of these four rules:

1. **Recomputed numbers.** The gate rescores every case of every kept run from
   its raw-findings record and the frozen baseline, and recomputes every number
   the summary states for each provider: the counts, precision, recall, F1, the
   two verdict rates, the case-clustered intervals, the per-run values and their
   spread, latency and cost. A count that differs at all, or a ratio that
   differs by more than 1e-9, is refused. Each record is listed in its run's
   result set with its SHA-256 (the result set is itself pinned by the summary
   and the run receipt); a missing record or one whose hash differs is refused.
   The gate scores with the campaign's own line slack, not the one a result set
   states: 3 lines (the scorer's default) unless the manifest declares
   `line_slack`, which may not exceed 5. A run whose `line_slack` pin differs is
   refused, and so is a case whose baseline is not scored closed-world.
2. **Sealed labels and resolution.** Before its first review attempt the
   campaign records a seal for each rater's label set and for the written
   resolution in `seals.json`: the SHA-256 of the file's canonical content
   (JSON with sorted keys and compact separators) and `sealed_at`. The gate
   refuses a seal that does not match the file, a `sealed_at` that is not
   before the first attempt and the first run, and a resolution for a case that
   is not under the seal. A disagreement settled after sealing is accepted only
   from one second sealed file whose `amends` names the sealed resolution's
   hash and which settles only cases where the two sealed label sets differ
   (`python -m evals.repeated_detection seal-addendum`). Every time the gate
   orders (`sealed_at`, `labeled_at`, each attempt's `at`, each run's
   `recorded_at`) must carry a timezone; a time without one is refused, and the
   refusal names the field.
3. **The recorded draw.** Every case's `selected_by` is
   `sample:<seed>:<population-sha256>:<n>`, naming one of the manifest's
   `samples`. Each sample holds its population (pull-request URLs), the seed,
   the size and any drawn candidate excluded with a written reason. The seed is
   not chosen: it is `int(sha256("<population-sha256>:<campaign_id>")[:16], 16)`
   (the first 16 hex digits of the SHA-256 of the population hash, a colon and
   the manifest's `campaign_id`), so it is fixed before anything is drawn;
   `python -m evals.repeated_detection draw` (`make -C evals detection-draw`)
   writes the sample, and the gate refuses any other seed. The gate re-draws `random.Random(seed).sample(sorted(population), n)` and refuses a
   case list that is not that draw minus the listed exclusions. The population
   hash is the SHA-256 of the sorted population as compact JSON. All cases of
   one class come from a single sample. Clean and defect-bearing cases use
   distinct samples. Each sample is drawn from at least 60 candidates and draws at most
   half of them: 30 cases of a class need a population of 60 or more. A
   sample may exclude at most a tenth of its draw (at least one candidate), and
   each exclusion reason starts with `unavailable`, `not-a-pull-request`,
   `duplicate` or `labelling-impossible`, optionally followed by `: ` and free
   text.
4. **Every attempt.** The campaign appends a line to `attempts.jsonl` before
   each case's review starts and another when it ends (`completed`, `failed`,
   or `discarded` with a reason for an interrupted attempt). A completed
   attempt has exactly one end. Discarding it for a rerun appends a separate
   `discard` event with the operator's reason. The manifest
   declares `max_attempts_per_case`, which may not exceed 3 (the runner refuses
   a larger value too). The gate refuses a missing log, a case whose kept run is
   not its last logged attempt, an earlier attempt dropped without a reason, and
   a case attempted more often than the maximum. The summary states each
   provider's `discarded_attempts` (every logged attempt that was not kept) and
   the published report shows it; the gate recounts it from the log and refuses
   a different number.

The operator runbook for the campaign is
[`docs/live-captures-and-campaign.md`](../docs/live-captures-and-campaign.md).

## Release workflow check

The release workflow's `Eval regression gate` job runs
`mergecraft eval gate --require-published-detection` against the published
result at `evals/results/campaigns/published`, with its sealed campaign inputs
at `evals/campaigns/published`. What a refusal means depends on whether the
sealed inputs directory exists and on the version being released. While
`evals/campaigns/published` does not exist, a prerelease (a PEP 440 `a`, `b`,
`rc` or `dev` version) is published with a warning annotation, and any other
version, or a version that cannot be read, is refused. Once
`evals/campaigns/published` exists, a refusal fails every release version,
prereleases included, with an error annotation: the release script receives
the directory with `--published-inputs` and binds prereleases as soon as a
published campaign input is present. Only the gate's refusal (exit 30, what
`mergecraft eval gate` exits with when it refuses a result) counts as "no
passing result". Any other failure of the check, such as a crash or a command
that cannot start, fails the release step for every version, prereleases
included (`scripts/release_detection_gate.py`).
