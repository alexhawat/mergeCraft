# Optional automatic split review

Status — proposed. The first two independent changes harden fresh approvals and
collect native read evidence. The settings below describe future work. They do
not enable automatic splitting today.

## 1. Establish trustworthy evidence before sizing reviews

- A fresh approval requires a trusted, successful review, an accepted approval
  for the reviewed head, no blocking findings and complete changed-line evidence.
  Preserve proven promotion credit, policy exclusions and trusted reapproval.
  A warning-only execution can finish without earning a green approval check.
- Replay [#1700](https://github.com/alexhawat/mergeCraft/actions/runs/48425756189)
  (0/318), [#1622](https://github.com/alexhawat/mergeCraft/actions/runs/49133215241)
  (1/743) and [#1680](https://github.com/alexhawat/mergeCraft/actions/runs/48285282388)
  (58/146) through the check publisher. These are reconstructed coverage shapes.
  Verify absent mode, missing packets, cached outcomes and incremental runs.
- Compare [Sonnet #1821](https://github.com/alexhawat/mergeCraft/actions/runs/50689531509)
  (0/66 with two findings) against [#1669](https://github.com/alexhawat/mergeCraft/actions/runs/48276515608)
  (85/85). Check successful tool results against normalized ranges in the EU
  Logfire project `mergecraft-dev` when read access is available. The logs alone
  cannot establish which ranges Sonnet actually saw.
- Require adapter tests for native and MCP reads, failed tools, partial results,
  duplicates, deletion-only hunks and scope changes with tracing on and off.
  Cloud providers without observable reads must stay inconclusive.
  Pin the tested Action image before measuring production results.

## 2. Add opt-in settings and shadow planning

Example of the proposed base-branch settings for an opt-in repository.

```yaml
review:
  splitReview:
    enabled: true
    mode: shadow
    modelAware: true
    maxParts: 20
    concurrency: 4
    integration:
      required: true
    incremental:
      enabled: false
```

Off by default. Reject manual and automatic split requests when disabled.
Migrate this repository to explicit manual mode before enforcing the switch.
Shadow mode records plans without changing checks. Auto mode chooses one review
or multiple parts. Optional fallback can recover from budget exhaustion within
the same PR-wide cap. Never retry away findings. Keep advisory file-group
fan-out separate and avoid duplicate dispatch.

## 3. Calibrate per model and harness

Replay the same 30–50 labeled changes per model and repeat a subset. Hold the
diff, prompt, role, tools and budget constant. Segment results by model version,
harness version, coverage implementation, role and budget. Exclude superseded
runs and classify infrastructure failures separately. A completed change request
counts as completion. Measure severe defect recall, false positives, coverage,
latency and tokens separately. Historical fallback and advisory records are
biased samples and cannot establish capacity limits.

Use files, changed lines, hunks and dependency boundaries to predict completion.
Pick the smallest feasible part count meeting the configured reliability target
with a safety margin. Use conservative repository targets on sparse data. Reserve
budget for integration and publication before dispatch. Include retries and
earlier attempts in the cap. Return inconclusive when no safe plan fits.

## 4. Review dependencies across parts

1. Reuse the authoritative diff and coverage index in `scripts/split_review.py`.
   Keep deletion hunks intact. Group definitions, callers, schemas, migrations
   and tests. Assign each hunk one owner and supply adjacent context as needed.
2. Share a change manifest. Generate checks for edges crossing parts from
   static analysis and reviewer questions. Record both endpoints, expected
   behavior, evidence and resolution. A changed API must be checked against
   callers, including unchanged consumers and deployment compatibility.
3. Run an independent integration reviewer with source access and a reserved
   budget. Require a verdict on each required interaction. If dependencies
   cannot be resolved, expand scope or return inconclusive.
4. Bind read-only workers to the same repository, PR, base, head, diff and
   policy. Use trusted planner and publisher code. Only the publisher writes.
   Validate all parts and union coverage independently. Retain all blockers.
   Missing evidence, unresolved required checks or a stale head prevent approval.
5. Reuse approvals only with matching evidence and policy. Invalidate changed
   files and affected dependents, then repeat integration on every new head.

## 5. Roll out and verify

Seed defects across boundaries, including changed signatures, missing auth
checks, incompatible migrations and stale configuration. Compare full review,
consecutive splits, dependency groups and integrated splits on identical heads.
Require all seeded critical boundary cases detected, no loss of severe finding
recall on the labeled set and zero approvals with incomplete required evidence.
Publish the plan, per-part coverage, reused evidence, unresolved checks and cost.
Start in shadow on test, opt into promotions next, then offer general opt-in.
Roll back to manual or disabled mode if evidence or quality regresses.
