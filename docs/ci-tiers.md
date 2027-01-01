# CI tiers

mergeCraft sorts its CI jobs into four tiers (#1493). Each job below belongs to
exactly one tier. The tier says which question a job answers; the "Runs on"
column says where it runs today.

| Tier | Question | Where it runs |
|------|----------|---------------|
| 1 — Rules | Do the edits follow the repo's rules? | pre-commit locally, then the first PR job |
| 2 — This change | Does this change work? | every PR push |
| 3 — Main works | Is the whole product healthy with this change in? | every PR push, `merge_group`, and pushes to `main` |
| 4 — Release | Is this SHA releasable? | `release.yml` |

## Current state

- **Promotion checks run in parallel.** The rules job runs lint, type and
  lockfile checks. Unit, integration and coverage jobs can start as soon as the
  change classifier finishes. The coverage gate waits for its three shards.
- **Promotions run full units.** Python 3.11 runs two shards and Python 3.14
  measures coverage. On eligible non-main pull requests an extra fast-feedback
  job runs a narrowed selection when possible.

- **One coverage-delta measurement per PR.** `Verify (coverage gate py3.14)` owns
  both the changed-line check ("Patch coverage") and the check against the base
  branch ("Coverage delta vs main"). `integration.yml` no longer measures the
  delta a second time on the merge ref; it keeps the advisory Ruff families and
  the OTLP collector check.
- **A push to `main` reuses the promotion's tested tree.** Each `ci.yml`
  pull-request run into `main` uploads a `ci-tree-proof` artifact naming the
  tested tree id (`git rev-parse HEAD^{tree}`) and the unit and coverage job
  results. On a push to `main`, `scripts/ci_tree_reuse.py` looks for a
  successful `pull_request` run of this repository's `ci.yml` whose head branch
  is `test` and whose proof names the same tree. When one matches, the unit
  shards and the coverage gate skip their work with a notice and the coverage
  gate re-uploads that run's `mergecraft-coverage-json` artifact; a different
  tree, a fork, a failed or unreadable run runs the jobs as usual. That push
  still publishes the coverage baseline every later PR reads.
  [Promotion evidence](#promotion-evidence) lists the other jobs a push reuses.
- **Tier 3 still runs on every code PR.** `ci.yml` listens for `merge_group`,
  but the repository has no merge queue yet, so nothing would run or require
  these jobs there. They stay on PRs, and stay required through
  `Verify (static + build …)`, until a merge queue requires them. Moving them
  off PRs is a follow-up that has to land together with the ruleset change.
- **A push to `main` starts delivery when CI completes.** `ci-cd.yml` no longer
  starts on a push to `main`; its `workflow_run` trigger starts it when the
  `CI` workflow completes for a push to `main`, and `verify` requires that
  result to be a success instead of holding a runner while polling or running
  `make ci` a second time. Other branch pushes still wait for their `ci.yml`
  run; only a tag or a `workflow_dispatch` (the release path, which dispatches
  this workflow on the prepared branch) runs the full gate there.
  `Action-image E2E (release gate)` runs on tags and dispatches only: on a
  branch push the required `action-e2e` in `ci.yml` is part of the result
  `verify` waits for, so `build-images` accepts `e2e-gate` as skipped. Every later
  job requires each of its direct needs to have succeeded, so the skipped gate does
  not skip the scan, signing, verification or promotion.
- **Mutation testing is blocking where it matters.** `Mutation (approval gate
  py3.14)` scores the approval gate on a pull request when the gate or its mapped
  test packages change (and always on a `merge_group` or dispatch, and on a push
  to `main` without a reusable promotion result). It is
  a prerequisite of `Verify (static + build …)`, so it blocks the merge without
  adding a new required context. The nightly `Verify (mutation advisory py3.14)`
  keeps scoring the other decision modules at a 30% escape threshold and stays
  non-blocking. A change to the gate is responsible for killing the mutants it
  leaves alive; raising the module's ceiling is not the remedy.
- **A PR's dependency audit follows the change.** `pip-audit` and `npm audit` read
  a live advisory database, so on `pull_request` they run only when the diff
  touches a dependency input (a lockfile, `pyproject.toml`, a package file, the
  scanner waivers, or `ci.yml`). The classifier is read from the base blob, so a
  pull request cannot classify itself out. Bandit, semgrep, trufflehog and the
  waiver checks still run on every one, and `push`/`merge_group`/dispatch keep the
  full audit. Advisories on unchanged dependencies arrive through the daily
  `security-sweep.yml`, which now covers `npm audit` as well.
- **The platform matrix runs nightly and for platform changes.** `ci-matrix.yml`
  has no `push` trigger; the nightly schedule covers `main`. A pull request runs
  `compat-unit` and `macos-unit` only when the diff touches
  `.github/workflows/ci-matrix.yml`, the toolchain bootstrap action, or the
  `requires-python` line in `pyproject.toml` — `uv.lock` and `Makefile` changes
  no longer widen it. A schedule, a dispatch or a diff it cannot read runs the
  full matrix.
- **The `dep_test` staging branch runs the same tiers as `main`.** `ci.yml`,
  `integration.yml` and `codeql.yml` list it in both their `pull_request` and
  `push` branch filters, and `ci-matrix.yml` lists it in its `pull_request`
  filter, so their tier 1–3 jobs run on a pull request into `dep_test` and the
  CI workflows run on a push to it as they do for `main`. The
  `mergecraft.yml` review jobs do not run for `dep_test`, and nothing on it is
  released or published (`ci-cd.yml` and `release.yml` do not run for it); see
  [The `dep_test` staging branch](workflows.md#the-dep_test-staging-branch).
- **Pull requests into `test` use the lighter tier retained on 2026-12-29.**
  The change classifier feeds two jobs. Static checks include docs checks and
  tests on every change, plus lint, types, bandit, workflow lint, evals and
  the test ratchets on code changes. A lockfile change triggers the dependency
  audit. Changed tests run on Python 3.14 for code changes. The selector maps
  paths and follows Python imports without executing the modules. An unmapped
  input or failed selection runs the full unit suite. The job summary explains
  the selection. Documentation-only changes skip unit work.
  `Verify (test tier)` aggregates these jobs. Promotion can still find failures
  in skipped tests, Python 3.11, coverage or the approval-gate mutation run.
- **Early compatibility and nightly checks.** The static job compiles and
  collects on Python 3.11 in a separate environment. `test-nightly.yml` runs
  at 02:17 UTC or on demand from main. It pins the current test commit, runs
  3.11 units, 3.14 units under coverage and approval-gate mutations. Only a
  successful previous run for the same commit permits a skip. Failures retry
  on the next run. The test tier summary links the latest failure or
  timeout among the last 30 completed runs when the API is available.
  Nightly checks are advisory and cannot replace promotion results.
- **Tier 4 requires a passing tier 3.** After Craft prepares the release
  branch, the release workflow dispatches full CI on that branch, verifies the
  run ID belongs to the prepared SHA, and waits for success before publishing.
  GitHub retains the run URL and SHA in the release job summary.

## What gates a merge

`require-ci-on-main` is what lets a pull request into `main` merge. It requires
these twelve checks on the head commit, all green, on an up-to-date branch
(`strict_required_status_checks_policy`), and it has no bypass actor:

- `Merge source (test only)`
- `Verify (rules py3.14)`
- `Verify (coverage gate py3.14)`
- `Verify (security audit py3.11)`
- `Verify (security audit py3.14)`
- `Verify (static + build py3.11)`
- `Verify (static + build py3.14)`
- `Verify (tests py3.11 1/2)`
- `Verify (tests py3.11 2/2)`
- `Verify (tests py3.14 1/2)`
- `Verify (tests py3.14 2/2)`
- `mergecraft review`

`protect-main` requires a pull request and resolved review threads. No approving
review is required (`required_approving_review_count: 0`,
`require_code_owner_review: false`), and the repository's **admin role can still
bypass** that pull-request requirement (`bypass_mode: always`) by the operator's decision
of 2026-12-28 for occasional administrative use. The twelve checks above,
which have no bypass, are what actually gate a merge.

`Merge source (test only)` comes from `merge-source.yml`. It passes only when
the pull request's head is the `test` branch of this repository, so `test` is
the only branch that can merge into `main`: a pull request from any other
branch, or from a fork, has to change its base to `test`. Merges into `test`
are gated by `protect-test`, which requires a pull request, a passing
`mergecraft review` and a passing `Verify (test tier)`, both from GitHub
Actions, on a branch that need not be up to date, and no approving review.
`protect-test` has no bypass actor, so an administrator cannot merge into `test`
past a failed check. The committed `.github/rulesets.policy.json` requires
`protect-test` and `protect-main` to allow merge only. Only `protect-main`
allows a bypass, exactly the admin role in `always` mode.

`scripts/check_ruleset_drift.py --check` compares the expectation's allowed
merge methods against that policy and, when the API returns `bypass_actors`,
the live payload too.

The scheduled `ruleset-drift.yml` job compares each live ruleset's enforcement,
target, refs and rules (required checks included) with the committed file, and
fails on a difference. It **cannot see bypass actors**: the API returns them only
to a caller with write access, and the job has a read-only token. It then adds a
warning annotation and a summary line saying the bypass list was not checked, and
stays green. It is not a required check. An operator checks the bypass lists with
`scripts/check_ruleset_drift.py --check --require-bypass`, which exits 2 when the
token cannot read them, or reads one ruleset with
`gh api repos/<owner>/<repo>/rulesets/<id>`.

## Job inventory: `ci.yml` and `ci-test.yml`

The workflow job IDs and display names below are generated before matrix expansion.

<!-- BEGIN:ci-jobs -->
| Workflow | Job ID | Name |
|---|---|---|
| `ci-test.yml` | `changes` | `changes` |
| `ci-test.yml` | `changed-tests` | `Changed tests (py3.14, test tier)` |
| `ci-test.yml` | `static` | `Lint and static checks` |
| `ci-test.yml` | `verify` | `Verify (test tier)` |
| `ci.yml` | `changes` | `changes` |
| `ci.yml` | `verify-rules` | `Verify (rules py3.14)` |
| `ci.yml` | `deployment-candidate` | `Verify changed deployment candidates` |
| `ci.yml` | `toolchain` | `Verify (toolchain py${{ matrix.python }})` |
| `ci.yml` | `test` | `Verify (tests py${{ matrix.python }} ${{ matrix.group }}/2)` |
| `ci.yml` | `changed-tests` | `Changed tests (py3.11, fast feedback)` |
| `ci.yml` | `coverage-gate-shard` | `Coverage shard (py3.14 ${{ matrix.group }}/3)` |
| `ci.yml` | `coverage-gate` | `Verify (coverage gate py3.14)` |
| `ci.yml` | `deterministic-integration` | `Required integration (py${{ matrix.python }})` |
| `ci.yml` | `privileged-proofs` | `Privileged boundary proofs` |
| `ci.yml` | `slim-image` | `Build slim image (shared)` |
| `ci.yml` | `action-e2e` | `action-e2e` |
| `ci.yml` | `image-scan-slim` | `image-scan-slim` |
| `ci.yml` | `image-scan-analyzers` | `image-scan-analyzers` |
| `ci.yml` | `static-checks` | `Static checks (py${{ matrix.python }})` |
| `ci.yml` | `static` | `Verify (static + build py${{ matrix.python }})` |
| `ci.yml` | `security` | `Verify (security audit py${{ matrix.python }})` |
| `ci.yml` | `privilege-root` | `Verify (root container privilege py3.14)` |
| `ci.yml` | `mutation-gate` | `Mutation (approval gate py3.14)` |
| `ci.yml` | `mutation-advisory` | `Verify (mutation advisory py3.14)` |
| `ci.yml` | `eval-gate` | `Eval gate (structural replay, not live detection)` |
| `ci.yml` | `eval-rescore-delta` | `Eval rescore delta (advisory, reviewer surface)` |
| `ci.yml` | `shadow-comparison` | `Shadow fixture replay (advisory, keyless)` |
<!-- END:ci-jobs -->

| Job | Tier | Runs on | Reason |
|-----|------|---------|--------|
| `changes` | 1 | All CI events | Classifies code and image-only changes |
| `Verify (rules py3.14)` | 1 | PR, merge group, push | Early lint, type and lock checks |
| `Verify (toolchain py*)` | 2 | PR, merge group, push | Lockfile and toolchain match on both Pythons |
| `Verify (tests …)` | 2 | PR, merge group, push | Full unit lane on py3.11 |
| `Changed tests (py3.11, fast feedback)` | 2 | PR (not base `main`) | Early signal from the tests mapped to the changed paths; not required |
| `Verify (coverage gate py3.14)` | 2 | PR, merge group, push | Full unit suite, coverage floors, and the one patch/delta check per PR |
| `Verify (security audit …)` | 2 | PR, merge group, push | Secret scans always; the dependency audit only when the change touches dependencies |
| `Static checks (py*)` | 2 | PR, merge group, push without a reusable promotion result | Build, docs and workflow lint |
| `Verify changed deployment candidates` | 2 | PR, merge group, push | Checks an `action.yml` image pin when one changes |
| `Privileged boundary proofs` | 2 | PR, merge group, push | Security-sensitive; must stay required on PRs |
| `Eval gate` | 2 | PR, merge group, push | Structural replay of the review evals for the change |
| `Eval rescore delta` | 2 | PR | Advisory; reviewer-surface comparison |
| `Shadow fixture replay` | 2 | PR, merge group, push | Advisory |
| `Verify (static + build …)` | 2 | PR, merge group, push | Final gate: fails unless every required job above and below succeeded |
| `Required integration (py*)` | 3 | PR, merge group, push without a reusable promotion result | Keyless integration suite |
| `Build slim image (shared)` | 3 | PR, merge group, push | Image the scans and E2E consume |
| `Action-image E2E` | 3 | PR, merge group, push | End-to-end run of the built action image |
| `Image scan (slim)` / `Image scan (analyzers)` | 3 | PR, merge group, push | Non-required Trivy scans; blocking in the release pipeline's `sbom-scan` and nightly |
| `Verify (root container privilege py3.14)` | 3 | PR, merge group, push | Root-container proof against the built image |
| `Verify (mutation advisory py3.14)` | 3 | schedule | Nightly escape score over the decision modules; threshold 30%, non-blocking |
| `Mutation (approval gate py3.14)` | 2 | PR when the gate changes, merge group, push without a reusable promotion result | Blocking mutation run for the approval gate |

Docs-only PRs skip the work in the code-only jobs, and image-only PRs (a sole
`action.yml` image pin) skip everything but the deployment-candidate check; the
final gate knows which skips each of those allows.

## Other workflow jobs

Reusable jobs inherit the caller's event. Each row names the job IDs as declared
in the workflow so that changes can be checked against this inventory.

| Workflow | Job IDs | Tier | Purpose |
| --- | --- | --- | --- |
| `merge-source.yml` | `merge-source` | 1 | Require promotions to come from this repository's test branch |
| `dependabot-approve.yml` | `candidates`, `approve` | 2 | Find and approve eligible Dependabot pull requests |
| `deps-lowest.yml` | `lowest` | 3 | Audit and test the minimum dependency versions on Python 3.11 |
| `test-nightly.yml` | `resolve`, `verify`, `record` | 3 | Resolve the test commit, run advisory checks and record success for that commit |
| `classify-pr.yml` | `changes` | 1 | Identify the paths that need checks |
| `ci-test.yml` | `changes`, `changed-tests`, `static`, `verify` | 1 | Python 3.14 selected tests and static checks feed the test tier aggregate |
| `ci-matrix.yml` | `changes`, `scope` | 1 | Select compatibility checks |
| `ci-matrix.yml` | `compat-smoke`, `extras` | 2 | Check installation and optional dependencies |
| `ci-matrix.yml` | `compat-unit`, `macos-unit` | 3 | Exercise the supported runtime matrix when platform files change, and nightly |
| `integration.yml` | `changes` | 1 | Select integration jobs |
| `integration.yml` | `security-scope`, `otlp-collector-e2e` | 2 | Check Ruff rules and telemetry |
| `integration.yml` | `random-order` | 3 | Find suite order dependencies |
| `integration.yml` | `integration-live` | 4 | Exercise live providers |
| `e2e.yml` | `e2e-pr` | 3 | Exercise the built Action image and security boundary |
| `e2e.yml` | `e2e-nightly` | 4 | Run broad and live release scenarios |
| `docker.yml` | `build` | 3 | Build the image on demand |
| `image-security.yml` | `scan` | 3 | Scan the actual image |
| `codeql.yml` | `changes` | 1 | Select CodeQL jobs |
| `codeql.yml` | `analyze` | 2 | Analyze code for security defects |
| `mergecraft.yml` | `changes` | 1 | Identify changes for review |
| `mergecraft.yml` | `split-plan`, `split-part`, `split-integration`, `split-verdict` | 2 | Plan split reviews, review each part and combine the results |
| `mergecraft.yml` | `image-review`, `wait-for-ci`, `history`, `review`, `review-codex`, `review-backstop`, `approval-gate` | 2 | Review each PR and enforce its verdict |
| `ci-cd.yml` | `verify`, `e2e-gate`, `build-images`, `sbom-scan` | 3 | Start on `CI` completion for a push to `main` or wait for it on another branch push; verify and scan images |
| `ci-cd.yml` | `build-dist`, `sign-attest`, `verify-images`, `publish-canonical`, `promote` | 4 | Package and promote verified artifacts |
| `release.yml` | `prepare`, `dispatch-build`, `tier-three`, `eval-gate`, `publish` | 4 | Bind the release to the prepared, tested revision |
| `agents-sdk-smoke.yml` | `smoke` | 2 | Run the SDK and MCP integration tests on changes |
| `agents-sdk-smoke.yml` | `model-access` | Manual evaluation | Check access to model endpoints without inference |
| `agents-sdk-smoke.yml` | `harvest` | Manual evaluation | Collect public failure candidates under a single $10 allowance |
| `auto-close-fixed-issues.yml` | `close-referenced-issues` | 2 | Reconcile issue state after a PR merges |
| `changelog-preview.yml` | `changelog-preview` | 2 | Render release notes for a PR |
| `findings-carryover.yml` | `carryover` | 2 | Carry review findings to the next revision |
| `history-restore.yml` | `restore` | 2 | Restore and check the review history index without secrets; called by `mergecraft.yml` and `history-index.yml`, and off in reviews until an operator enables it |
| `history-index.yml` | `restore`, `index` | 3 | Update the review history index in the Actions cache; the schedule is off until an operator enables it |
| `ruleset-drift.yml` | `drift` | 3 | Compare the live rulesets with the committed expectation; bypass actors are not visible to it |
| `security-sweep.yml` | `python-audit`, `image-scan`, `report` | 3 | Check dependencies (pip and npm) and images on a schedule |
| `test-durations.yml` | `durations` | 3 | Measure the full suite, validate the 95% rule, and save the shard cache on `main` |
| `action-pin-staleness.yml` | `staleness` | 3 | Check the deployed reviewer's age |
| `catalog-pins.yml` | `catalog-pins` | 3 | Check the catalog's generated copies of locked tool versions on `main` |
| `bump-action-pin.yml` | `prepare` | 4 | Prepare deployment of a signed image |
| `quickstart-smoke.yml` | `keyless` | 4 | Install the local wheel and verify setup without credentials |
| `quickstart-smoke.yml` | `smoke` | 4 | Validate the source or published install against a real scratch PR |

## Baseline before enabling a merge queue

On 2026-11-30, the final successful `ci.yml` run on the PR head took
**9.4 min p50 and 10.2 min p90** across 20 merged PRs. Pull-request workflows
used **180.1 runner-minutes per PR** on average. The sample contains
334 `pull_request` and `pull_request_target` runs on those head branches between
PR creation and merge, including repeated pushes. Wall time runs from workflow
creation to completion. Runner-minutes sum actual job start-to-finish durations
over all attempts and operating systems, before billing multipliers or rounding.
Repeat the same sample selection after 20 PRs merge with the queue active.

| PR | Final CI wall time (min) | Runner-minutes across PR workflows |
| --- | ---: | ---: |
| [#1618](https://github.com/alexhawat/mergeCraft/pull/1618) | 9.4 | 347.4 |
| [#1613](https://github.com/alexhawat/mergeCraft/pull/1613) | 9.0 | 321.1 |
| [#1615](https://github.com/alexhawat/mergeCraft/pull/1615) | 9.7 | 257.3 |
| [#1614](https://github.com/alexhawat/mergeCraft/pull/1614) | 10.0 | 61.6 |
| [#1607](https://github.com/alexhawat/mergeCraft/pull/1607) | 8.0 | 55.9 |
| [#1606](https://github.com/alexhawat/mergeCraft/pull/1606) | 8.2 | 68.5 |
| [#1604](https://github.com/alexhawat/mergeCraft/pull/1604) | 8.5 | 69.7 |
| [#1603](https://github.com/alexhawat/mergeCraft/pull/1603) | 8.7 | 93.1 |
| [#1600](https://github.com/alexhawat/mergeCraft/pull/1600) | 11.0 | 272.7 |
| [#1599](https://github.com/alexhawat/mergeCraft/pull/1599) | 9.4 | 449.0 |
| [#1598](https://github.com/alexhawat/mergeCraft/pull/1598) | 7.8 | 143.4 |
| [#1597](https://github.com/alexhawat/mergeCraft/pull/1597) | 11.2 | 204.7 |
| [#1582](https://github.com/alexhawat/mergeCraft/pull/1582) | 9.6 | 139.9 |
| [#1581](https://github.com/alexhawat/mergeCraft/pull/1581) | 10.1 | 186.2 |
| [#1580](https://github.com/alexhawat/mergeCraft/pull/1580) | 8.1 | 142.7 |
| [#1579](https://github.com/alexhawat/mergeCraft/pull/1579) | 9.4 | 214.4 |
| [#1577](https://github.com/alexhawat/mergeCraft/pull/1577) | 9.7 | 90.8 |
| [#1575](https://github.com/alexhawat/mergeCraft/pull/1575) | 8.7 | 175.7 |
| [#1578](https://github.com/alexhawat/mergeCraft/pull/1578) | 10.2 | 140.7 |
| [#1576](https://github.com/alexhawat/mergeCraft/pull/1576) | 9.0 | 166.3 |

### Runner minutes after removing the duplicate runs

Sum of job durations, before billing multipliers or rounding. The "after"
column is an estimate from the job changes above, not a new measurement:

| Event | Before | After (estimate) | What changes |
|---|---:|---:|---|
| One code-PR push (CI, Integration, CI matrix, CodeQL; review excluded) | 53.4 | ≈ 47.5 | the removed `integration-pr` delta run; audits only when a dependency changes; a small classifier step |
| One push to `main` | ≈ 99 | ≈ 73 | the platform matrix runs only for a platform-file change (still nightly); `ci-cd.yml` waits for `ci.yml` instead of re-running `make ci` and the Action E2E |

A push to `main` now runs the unit suite on 3.11 (two shards) and with coverage on
3.14, in `ci.yml`; the other interpreters run only when platform files change, and
nightly. `ci-cd.yml` adds no second suite run for a branch push.

## Agents and contributors

Before pushing from a cloud agent or locally, run:

```bash
make lint && make typecheck
uv run pre-commit run --all-files
```

On PRs, tier 1 (`Verify (rules py3.14)`) must pass before the expensive jobs start.

## Promotion evidence

The promotion review waits up to 20 minutes for the required CI checks.
Once the checks finish, the review can use their pass or fail results and
fetch available SARIF reports from seven tools to locate diagnostics. If the
wait times out, review continues without CI context.

On a push to main, the tree lookup also checks each promotion job and its work
step. The slim build, Action E2E, both image scans, the static checks, the
integration suite and the approval mutation gate can each reuse a successful
result for the same tree. The static checks and the integration suite are reused
only when both of their Python legs passed. A skipped work step supplies no
evidence, with one exception: the mutation gate's verdict that no approval-gate
file changed also counts, because it holds for the same tree. Scans expire after
24 hours to keep vulnerability data fresh. Merging later repeats the image scan.
If the slim artifact cannot be restored, CI rebuilds it for the
downstream jobs. CodeQL, the security audit and the root-container proofs run
again on every push. Published images still undergo independent scanning,
signing and verification in `ci-cd.yml`.

**Let a promotion's CI run finish before you merge it.** Only a finished,
successful run is evidence. When a promotion merges earlier, the push to `main`
finds no result for its tree and repeats every job, which costs about as much as
the promotion itself. The summary of `Verify (rules py3.14)` on the push names
the run it reuses, or says why every job runs.

## Download limits

Every step that downloads an artifact has a time limit: 5 minutes, or 15 for the
slim image. A failed or stalled download is tried once more. The exception is the
manually started `split-plan` job in
`mergecraft.yml`, which has a time limit and no second attempt. The base coverage lookup in
`Verify (coverage gate py3.14)` makes up to six attempts of one minute each, and
a miss is a warning.
