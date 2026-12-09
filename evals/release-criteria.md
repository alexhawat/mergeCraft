# mergeCraft 1.0 exit criteria

All criteria must be met before tagging 1.0.

1. Verify on main that revision identity, checkout and findings remain tied to
   the reviewed head. Composed regression tests exercise stale heads, finding
   provenance, verdict integrity and fail-closed delivery together.
2. Publish a reproducible detection report with at least two distinct providers,
   immutable model pins, and at least three complete recorded runs per provider
   on the same frozen, independently human-adjudicated held-out corpus. Every
   case must carry repository context and a closed-world baseline. Report
   deduplicated precision, recall and F1, case-clustered intervals, between-run
   variance, the clean-case false-positive rate, incomplete attempts, median
   latency and median cost with measurement coverage. The clean-case target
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
independent two-rater human adjudication and on recorded live runs. Judge
calibration ([#736](https://github.com/alexhawat/mergeCraft/issues/736),
[#735](https://github.com/alexhawat/mergeCraft/issues/735)) gates judge-scored
claims only; a campaign scored by the deterministic location scorer on
closed-world, two-rater labels needs no judge receipt. [#780](https://github.com/alexhawat/mergeCraft/issues/780), the first
adjudication batch, was closed as not planned on 2026-11-23. Batch 002's
nine candidates were confirmed by one human rater on 2026-11-25
([#1551](https://github.com/alexhawat/mergeCraft/issues/1551)); they supply no
judge calibration. No qualifying detection result has been produced.

## Release workflow check

The release workflow's `Eval regression gate` job runs
`mergecraft eval gate --require-published-detection` against the published
result at `evals/results/campaigns/published`, with its sealed campaign inputs
at `evals/campaigns/published`. Neither path exists yet: no published result
has been produced, so the check fails today. What it does with that failure
depends on the version being released. A prerelease (a PEP 440 `a`, `b`, `rc`
or `dev` version) is published with a warning annotation. Any other version,
or a version that cannot be read, is refused until a campaign run by the
operator publishes a result that passes the check at those paths.
