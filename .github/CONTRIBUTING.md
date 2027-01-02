# Contributing

Contributor setup, make targets, and PR expectations for mergeCraft itself.

**Audience:** contributor

## Setup

```bash
make setup
```

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/) ([`docs/python-version-floor.md`](../docs/python-version-floor.md)).

`make setup` and all Makefile targets use a dedicated project virtualenv at
`.venv-dev` (via `UV_PROJECT_ENVIRONMENT` in the Makefile). This keeps the dev
venv separate from the default `.venv` that `uv sync` would create at the repo
root, so subprocess test helpers that invoke `uv run` do not mutate the
environment the test runner itself is using (AG8 / MCB-23).

## Checks

```bash
make lint
make typecheck
make test
make ci
```

`make lint` includes **test honesty** checks (`make lint-test-honesty`) that block
fixed sleeps, flake masking, conditional-only assertions, broad
`pytest.raises(Exception)` / `BaseException` calls, and related patterns in
`tests/`. The test-honesty, text-only-test and pyright-test-error baselines only
shrink; `make lint` checks them against the base, and `make test-honesty-prune`
drops stale entries (it never adds). See
[`docs/test-honesty.md`](../docs/test-honesty.md).

`make test` runs the unit and mocked-integration suite — **no API keys or secrets required**.
Live-provider tests are excluded by default (`-m "not integration"`).

`make coverage-gate` enforces the native coverage.py combined line-and-branch
``fail_under`` floor on every CI event. Critical module and package-prefix
floors separately enforce pure line coverage from line counts and branch
coverage from branch counts; [`docs/coverage-issue.md`](../docs/coverage-issue.md)
records the defect that made them separate. The merge-base **lowering guard** that blocks
undeclared ``fail_under`` drops runs only on pull requests, because on ``push``
/ ``workflow_dispatch`` the merge-base comparison is self-referential.

### Config path resolution (#573)

``load_repo_settings()`` resolves ``.mergecraft/config.yaml`` through this
ladder (first hit wins):

1. explicit ``root=`` argument
2. ``MERGECRAFT_CONFIG`` when the file exists
3. ``<workspace-root>/.mergecraft/config.yaml``

**Workspace root** (the base for step 3 when no explicit path is set):

| Situation | Root used |
|-----------|-----------|
| No ``GITHUB_WORKSPACE`` | process ``cwd`` |
| ``cwd`` inside ``GITHUB_WORKSPACE`` (normal CI) | ``GITHUB_WORKSPACE`` |
| ``cwd`` in a **sibling git worktree** of the same repo | the **cwd** worktree (#573) |
| otherwise | ``GITHUB_WORKSPACE`` |

The coverage gate's base measurement runs inside a detached worktree and
**re-exports ``GITHUB_WORKSPACE`` at that worktree** before calling
``make coverage-measure``. Each tree therefore reads its own config even
when Actions still has the PR checkout as the outer workspace.

### Coverage gate contract (#432 / #536)

On ``pull_request``, ``ci.yml`` ``Verify (coverage gate py3.14)`` is the one
coverage-delta check:

1. ``make coverage-gate`` runs on the **PR checkout** (hard gate — always)
2. ``Patch coverage`` bounds the changed ``src`` lines
3. ``Coverage delta vs main`` compares against the base branch's published
   artifact when the base run produced one

| Step | On failure |
|------|------------|
| ``make coverage-gate`` | Run **fails** — the floors and the ratchet stay on |
| Patch coverage | Run **fails** on an unexercised changed line |
| Coverage delta | A missing base artifact is a **warning** (floors, ratchet and patch coverage still gate); a regression fails |

No workflow calls ``scripts/ci_coverage_delta_gate.sh`` any more; it is kept only
because its wrapper tests pin the non-PR ``make coverage-gate`` path, and the PR
merge-base worktree measurement it used to orchestrate is gone.

### Coverage shards

The default `make coverage-measure` and `make coverage-gate` remain complete,
unsharded runs. To diagnose one isolated shard, give it a split count and group:

```bash
MERGECRAFT_TEST_SPLITS=2 MERGECRAFT_TEST_GROUP=1 make coverage-measure
```

The command prints its unique artifact directory. Run every group with the same
explicit directory, then validate the manifests, combine the raw databases, and
apply the complete coverage gates:

```bash
MERGECRAFT_TEST_SPLITS=2 MERGECRAFT_TEST_GROUP=1 MERGECRAFT_COVERAGE_RUN_DIR=/tmp/mergecraft-cov make coverage-measure
MERGECRAFT_TEST_SPLITS=2 MERGECRAFT_TEST_GROUP=2 MERGECRAFT_COVERAGE_RUN_DIR=/tmp/mergecraft-cov make coverage-measure
MERGECRAFT_TEST_SPLITS=2 MERGECRAFT_COVERAGE_RUN_DIR=/tmp/mergecraft-cov make coverage-combine-gate
```

For one atomic CI stage, set only the split count. The gate runs bounded groups,
validates their exact test collection, combines them, and enforces all floors:

```bash
MERGECRAFT_TEST_SPLITS=2 make coverage-gate
MERGECRAFT_TEST_SPLITS=2 make ci-resume
```

[`docs/coverage-shards.md`](../docs/coverage-shards.md) records the design and
its stop conditions.

A partial shard never writes `coverage.json` or invokes a floor. Missing,
overlapping, modified, stale, or incompatible manifests fail before combination.

### Live slice

The scheduled Integration workflow's live-provider matrix runs the one leg
this repository can authenticate: `github` (`GITHUB_TOKEN`). The `anthropic`, `openai` and `gemini` HTTP-API legs are
**not exercised** — no Anthropic, OpenAI or Gemini API key is configured, and a
subscription cannot call those HTTP endpoints. Real-harness live coverage runs
as the nightly E2E live slice on the provider named by
`vars.MERGECRAFT_E2E_LIVE_MODEL` (OpenCode Go, secret `OPENCODE_GO_API_KEY`). It
no longer consumes the ChatGPT/Codex subscription, so it cannot retire the
self-review's session.

### Blocking PR scanners and waivers

On a code PR these fail the required checks, not just a side job:
actionlint and zizmor (`Static checks (py3.14)`, which
`Verify (static + build py3.14)` requires), and npm audit, semgrep
and trufflehog (`Verify (security audit py3.14)`). The Trivy image scans
(`image-scan-slim`, `image-scan-analyzers`) still run and fail their own check
on an unwaived HIGH or CRITICAL finding, but they are not required by
`static`; the release pipeline's `sbom-scan` job and the nightly
`image-security.yml` schedule are the blocking image gates. Docs-only PRs skip
the image builds and scans. To accept a semgrep, trufflehog or npm-audit finding,
add a `[[waiver]]` entry to `.github/scanner-waivers.toml` with a justification
and an expiry at most 90 days out; image CVEs go in `.trivyignore` as before.
Expired or incomplete entries fail the PR. zizmor and actionlint findings are
fixed or ignored in `.github/zizmor.yml` (those ignores do not expire).

### Scheduled security sweep (#1069)

`security-sweep.yml` runs daily (and on `workflow_dispatch`) on `main`:
`make lockcheck`, `make security` (bandit + pip-audit against OSV) and a Trivy
scan of the published `:latest` and `:analyzers` images, with the same Trivy
pin, policy and `.trivyignore` as the PR image scan. Findings go to one
tracking issue, *Security sweep: advisories on main*, which a later run with
the same findings updates and a clean run closes. It adds no PR check; the
required `Verify (security audit …)` and image-scan gates are unchanged.

**Runbook:** when the sweep files that issue, the fix is a lockfile bump PR
(`uv lock --upgrade-package <package>` for each package the issue lists),
with `make lockcheck` and `make security` green before you push. An image-only
OS-package advisory clears once a rebuilt image is promoted. Where the issue
says no fixed version is published, record that on the issue rather than
waiving the finding.

### Decision record: the Codex subscription credential (#970)

`CODEX_AUTH_JSON` holds a ChatGPT-subscription login. Codex refreshes it while it
is in use and retires the previous refresh token, so any consumer that refreshes
it spends the copy stored in the secret, and nothing writes the new one back. The
next run that needs a refresh fails with "refresh token was already used" until
someone re-authenticates.

What is decided and shipped:

- The nightly E2E live slice moved to OpenCode Go (#975). It does not touch the
  subscription.
- The self-review's first rung is OpenCode Go (#988). The Codex subscription rung
  is a fallback, not the primary reviewer.
- Every job that receives `CODEX_AUTH_JSON` joins the `codex-subscription-auth`
  concurrency group with `cancel-in-progress: false`, so two consumers never
  refresh the same login at once (#882). In the self-review that is only the
  `review-codex` job, which runs the Codex rung alone (#1026): the OpenCode Go
  rung and the job that records the verdict run outside the group. GitHub
  keeps one running and one pending job per group, so a third queued *Codex*
  fallback still replaces the pending one, but reviews that never reach Codex
  no longer queue on it.
- An expired credential is named instead of buried in a log: the run ends as
  `infra_error` with *reviewer credential expired — re-authenticate*, in the check
  summary and the run record (#922).
- There is **no scheduled canary**. Exercising the credential on a schedule
  refreshes it and spends the stored refresh token, which is the failure being
  prevented.

What is still open (the issue stays open until the maintainer chooses):

| Option | What it buys | What it costs |
| --- | --- | --- |
| Run the OpenAI rung on an API key | No rotating credential in CI at all | A paid key, and a different billing path from the subscription |
| Write the refreshed credential back to the secret after each run | The stored copy never goes stale | A token allowed to write repository secrets inside a review job: a significant permission to hand a job that runs on pull-request content |
| Hold and refresh the login in one place outside CI (a small broker), CI receiving only short-lived access tokens | The subscription stays in use and nothing in CI can spend it | A service to run, secure and keep available |

**Recommendation:** keep the subscription out of review-job secret writes — no
write-back token, ever. Revisit a broker only if the Codex fallback rung becomes
load-bearing. Until then the cost of the credential dying is one named, recoverable
infrastructure outcome on a rung that is not the primary reviewer.

To recover when the credential is retired, re-mint it locally and store it:

```bash
mergecraft auth codex
gh secret set CODEX_AUTH_JSON
```

To run the live slice locally (requires the matching provider secret):

```bash
MERGECRAFT_LIVE=1 make test-integration-live
```

`MERGECRAFT_LIVE=1` is the opt-in gate: without it, the live modules skip
collection. With the flag set but secrets absent the suite still fails loudly
(fail-closed).

## Operator: branch protection

Before retiring remote branches, use the [branch hygiene guide](../docs/branch-hygiene.md)
to check protection, open pull requests and merge status against both base branches.

The required `Verify (static + build py3.11)` and `py3.14` contexts are
lightweight final gates. The `Static checks (py3.11)` and `py3.14` jobs run
lint, typechecking, builds, workflow lint, wheel acceptance, docs checks and
SARIF publication in parallel with images and acceptance tests, after path
classification. The final gates retain the existing required names, so branch
protection and the self-review CI wait need no settings changes.

Both final gates require the complete static matrix, test shards, security
matrix, coverage gate, lock/toolchain, deployment candidate verification,
structural evaluation, root-container privilege, privileged proofs, keyless
integration on both Python versions and Action E2E. Failure, cancellation, or
an unexpected skip fails the gate, even if static checks pass. The image scans
report separately as non-required checks.

The existing skip policy is unchanged: documentation-only PRs run docs checks
and skip image builds, image scans, structural evaluation, root-container
privilege, keyless integration and Action E2E. Image-only PRs also skip the
toolchain and privileged proofs, but still require deployment candidate
verification. Static, test, security and coverage jobs keep reporting their
existing path-specific results; the final gates require them to succeed.

Live-provider and mutation advisory jobs remain outside this required graph.
They provide different evidence and are not a substitute for deterministic
acceptance. Keep the existing required static check names in branch protection.

What gates a merge to ``main`` today is ``require-ci-on-main``: ten ``Verify (…)``
checks and ``mergecraft review``, strict and without a bypass. ``protect-main``
requires a pull request and resolved review threads, but no approving review is
required (``required_approving_review_count: 0``, ``require_code_owner_review:
false``); the repository's admin role can still bypass that pull-request
requirement (``bypass_mode: always``) by operator decision for occasional administrative use.
The required checks still apply. See ``docs/ci-tiers.md`` § What gates a merge.

A workflow that fails at startup (`startup_failure`) may produce no check
runs, for example when reusable-workflow permissions are incompatible. Missing
required contexts must block merges too. Workflow changes do not install or
replace GitHub branch-protection rules; maintain those required context names
in the repository ruleset.

### Ruleset drift check (#1298)

`.github/rulesets.expected.json` is the committed expectation of the repository
rulesets (`protect-main`, `require-ci-on-main`, `protect-test`,
`protect-dep-test`): per ruleset its enforcement,
target, ref include/exclude, and every rule with its parameters (required
status-check contexts, the strict up-to-date policy, pull-request review
settings, `deletion`, `non_fast_forward`). Lists are sorted, so ordering never
counts as drift; ids, timestamps, links and bypass actors are left out of the
expectation file (bypass actors are only returned to callers with write access).
Read them with ``gh api repos/<owner>/<repo>/rulesets/<id>``.

`.github/rulesets.policy.json` records the merge policy: `protect-test` and
`protect-main` must allow `merge` only. Only `protect-main` allows a bypass,
exactly the admin role with mode `always`.
`scripts/check_ruleset_drift.py --check` checks the expectation's allowed merge
methods against the policy and, when the API returns `bypass_actors`, the live
payload too. The API returns that field only to a caller with write access. For
any other token, the script reports "bypass list not readable with this token;
not checked" and does not fail that part.

The scheduled job runs with a read-only token, so it **cannot see bypass
actors**. It adds a warning annotation and a line in the run summary, and it
stays green even when a live ruleset has a bypass actor the policy forbids. To
check the bypass lists, an operator runs the script with their own token.
`--require-bypass` turns an unreadable list into exit code 2:

```bash
GH_TOKEN="$(gh auth token)" uv run python scripts/check_ruleset_drift.py --check --require-bypass
```

`.github/workflows/ruleset-drift.yml` runs
`scripts/check_ruleset_drift.py --check` on push to `main`, daily, and on
demand. It is not a PR check and not a required context. It fails with the
diff in the job summary when the live rulesets differ from the file, and when a
required context names a job no workflow produces (such a check would block
every PR). GitHub documents the ruleset read endpoints as needing only Metadata
read and as usable anonymously for public resources; anonymous reads of this
repository are verified. Whether the default `GITHUB_TOKEN` (`contents: read`) is
accepted is not verified before merge, so the script sends it, retries once
anonymously on 401/403/404, and logs which path worked. Exit code 1 is drift;
exit code 2 means the rulesets could not be read (rate limit or permission), not
drift. No admin secret is involved.

After an intentional ruleset change, update the expectation in the same breath:

```bash
uv run python scripts/check_ruleset_drift.py --write   # anonymous read works on this public repo
git add .github/rulesets.expected.json && git commit
```

Also update `scripts/ci_required_verify_checks.txt` if the Verify contexts
changed.

### Ruleset policy: operator checklist

The operator retained the admin bypass on 2026-12-28. Check it with
`--require-bypass` using a token that can read the field.

After an operator changes live rules, regenerate the snapshot with
`uv run python scripts/check_ruleset_drift.py --write` and review the diff.
The stale Dependabot job for `/meat_python_plus` remains a separate operator task.

`protect-dep-test` is the operator's choice and is not in the policy. The
scheduled `ruleset-drift.yml` job cannot verify bypass actors.

`make lint` now includes ``scripts/check_called_workflow_permissions.py`` to catch
the permissions mismatch at authoring time.

### Dependabot code-owner approval

`protect-main` no longer requires a code-owner approval on a pull request: the
review rule needs a pull request and resolved threads, with no approving review
required. `.github/workflows/dependabot-approve.yml` is retained for branches
that still require one; it approves Dependabot pull requests with a code-owner
user account's token, hourly and on demand, and an App review never counts as a
code-owner approval (`.github/CODEOWNERS`).

It approves only a pull request whose net diff is exactly Dependabot's own signed
commit. A maintainer's "Update branch" merge is fine; any other commit is not.
`scripts/approve_dependabot_prs.py` lists every condition.

Required checks, conversation resolution and the human merge are unchanged. To
hold a pull request back (a major whose changelog needs reading, say), request
changes. Every push dismisses the approval (`dismiss_stale_reviews_on_push`),
and the next run approves the new head.

Merging the workflow configures nothing. One-time operator setup:

1. As a code-owner user account (one named in `.github/CODEOWNERS`), create a
   token that can submit reviews on this repository. Prefer a fine-grained token
   limited to this repository, with **Pull requests: read and write** and
   **Contents: read**. A fine-grained token only reaches repositories owned by
   its resource owner. If the account is a collaborator and cannot select this
   repository, use a classic token with only the `public_repo` scope.
2. In **Settings → Environments**, create the environment `dependabot-approval`.
   Under **Deployment branches and tags**, choose **Selected branches and tags**
   and add `main` only. Add the token as the environment secret
   `DEPENDABOT_APPROVER_TOKEN`. Do not make it a repository secret: a
   repository secret reaches every workflow on every branch, including one a
   pull request adds.
3. In **Actions → Dependabot approve → Run workflow**, run it on `main` with
   **dry_run** checked. The log lists each open Dependabot pull request as
   "would approve" or "skipped" with the reason. After that, the schedule takes
   over.

The approving account must not push to Dependabot branches.
`require_last_push_approval` ignores an approval from whoever pushed last, so
the sweep skips a pull request whose head commit that account authored. Without
the secret the workflow only logs a notice. An expired or revoked token fails
the run, with exit code 2.

## CLI startup

The installed `mergecraft --version` and `mergecraft -v` forms report the
package version and build commit without loading repository `.env` files or
initializing command logging. Other argument combinations use the regular CLI
parser, including `version --format json` and global formatting options.

Root help and root shell completion use the import-free command catalog in
`src/mergecraft/cli/command_catalog.py`. Adding a root command requires a catalog
entry with its existing help summary; the implementation is imported only when
selected. Tools that enumerate all commands, including the reference generator,
must use Click's `list_commands` and `get_command` APIs to resolve lazy groups.

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org/): `feat:`, `fix:`,
`docs:`, `chore:`, `test:`, `ci:`, `refactor:`. Subject ≤ 72 characters.

### Bisecting `main`

Pull requests land on `main` as merge commits; some older ones were squashed.
CI gates the pull request as a whole, not each commit on its branch, so a plain
`git bisect` can stop on a commit from inside a branch that fails for reasons
unrelated to the bug you are hunting. Bisect along `main`'s first-parent line
instead. It visits only the commits that landed on `main` itself: merge results,
or the single commit of a squashed pull request.

```bash
git bisect start --first-parent <bad> <good>
# or: git bisect start --first-parent, then git bisect bad / git bisect good
```

`--first-parent` needs Git 2.29 or newer.

For authors: the pull request as a whole must pass CI; the commits on your
branch need not each pass on their own. If you want every commit on your branch
to stand alone, squash or rework them locally before you push.

## Integration branch

Open every pull request against `test`, not `main`. `test` is the only branch
that can merge into `main`: a pull request into `main` from any other branch
fails the required `Merge source (test only)` check.

- **What runs on your pull request.** The mergeCraft review, and
  `Verify (test tier)`: two parallel work jobs. The static job covers
  `make docs-check` and the docs tests, `make lint`, `make typecheck`,
  `make security-bandit`, `make workflow-lint`, `make evals-check`,
  `make pyright-new-tests` against the pull request's base, and
  `make security-deps` when `uv.lock` changed. The other job runs changed
  tests on Python 3.14 with a full fallback for unmapped inputs. The summary
  lists the selection. Documentation-only changes skip unit work. The
  aggregate requires both jobs on code changes. Run `make ci` locally.
  Promotion adds full unit coverage, Python 3.11 and the mutation gate, so
  it can find failures missed here.
- **A new document needs a reader.** `make hygiene-check` fails for a tracked
  markdown file that nothing reachable names. Link it from a page a reader can
  reach from `README.md`, or name its path in the code that loads it. The
  changelog, `llms.txt`, the generated docs index and tests do not count.
- **What lets it merge.** The `protect-test` ruleset: a pull request, a
  passing `mergecraft review` and a passing `Verify (test tier)`. No approving
  review is required and the branch need not be up to date. The ruleset has no
  bypass actor, so nobody, an administrator included, merges past a failed
  check.
- **How it reaches `main`.** A maintainer opens a promotion pull request from
  `test` into `main`. It runs every check, is merged with a merge commit once its
  CI run has finished (merging earlier makes the push to `main` repeat it), and
  `test` is then brought level with `main`.

[The `test` integration branch](../docs/workflows.md#the-test-integration-branch)
lists which workflows run for it.

## Staging branch

`dep_test` is a long-lived branch for dependency updates and mechanical
refactors. It is `main` plus the changes of that kind not yet promoted.

- **What goes there.** Dependabot's version updates open against `dep_test`
  (`.github/dependabot.yml`). A refactor pull request with the `refactor` label
  is moved there too. Everything else, features and fixes included, targets
  `test` ([Integration branch](#integration-branch)).
- **Who merges.** Nobody pushes to `dep_test` directly; its ruleset blocks it.
  Pull requests into it run the same CI as `main` but get no mergeCraft review
  and need no approval. The maintainer's lane automation (my-ci, which runs
  outside this repository) merges them once the required `Verify (…)` checks
  pass.
- **How it reaches `main`.** Through `test`, the only branch that can merge
  into `main`. A promotion pull request from `dep_test` into `test` gets the
  mergeCraft review, and its changes reach `main` with the next promotion of
  `test`, which runs every check. Promotions are merged with a merge commit,
  and `main` is then merged back into `dep_test` so the two stay level.

Dependabot **security** updates ignore its target branch and still open against
`main`. They cannot merge there: a `dependabot/*` head fails the required
`Merge source (test only)` job. Change the pull request's base to `test`, or to
`dep_test` to have CI run on it first. Nothing in this repository does that for
you; the lane automation (my-ci) moves them only if it is set up to.
[The `dep_test` staging branch](../docs/workflows.md#the-dep_test-staging-branch)
lists which workflows run for it.

## Layout

- `src/mergecraft/` — package (src layout)
- `tests/` — mirrors package areas
- `tests/harness/` — deterministic provider-harness RED/GREEN suites (no live API keys on `make test`)
- `Makefile` — single command surface (sevn-style)
- Docker Action via root `docker/Dockerfile` + `action.yml`
- `integrations/` — host-facing, **non-Python** assets, one directory per host, each
  with a `README.md`. Shipped Python that mergeCraft imports at runtime stays in
  `src/mergecraft/integrations/` (it ships in the wheel); the two names are the split
  between assets and code. A host that dictates where its files live keeps them
  there (`.claude-plugin/` and `commands/` at the repository root for Claude Code,
  `.github/skills/` for Copilot) and its `integrations/<host>/README.md` points at
  them. The generated Agent Skills package is `skills/shared/mergecraft/SKILL.md` and is
  never edited by hand; OpenCode and Hermes packages are built only as release assets
  (`mergecraft-skill-<harness>.tar.gz`). See [`integrations/README.md`](../integrations/README.md) for where a
  new integration goes.

## Notes

- Application code uses **loguru** only (no stdlib `logging` outside `src/mergecraft/logging/`).
- This is a standalone BYOK port — do not add proprietary SaaS clients.
- Config-failure policy: security/runtime settings fail closed;
  optional features warn-and-disable. See [`docs/config-failure-policy.md`](../docs/config-failure-policy.md).

## Naming (S1)

| Surface | Spelling |
|---------|----------|
| GitHub repo | `mergeCraft` (camelCase) |
| Python package / import | `mergecraft` (lowercase) |
| CLI binary | `mergecraft` (not `mc` — Midnight Commander collision) |
| PyPI distribution | `mergecraft-action` (published via [Craft](https://github.com/getsentry/craft)) |
| Container image | `ghcr.io/alexhawat/mergecraft` (lowercase, hardcoded) |
| MCP server | `mergecraft` → `mcp__mergecraft__*` / `mergecraft_*` |
| Config directory | `.mergecraft/` |

Never interchange repo spelling with package spelling in code.

## Releases (Craft)

Releases are managed with [Sentry Craft](https://github.com/getsentry/craft). Configuration
lives in `.craft.yml` at the repo root.

### Prerequisites

- Craft CLI: `npm install -g @sentry/craft` (or download a [binary release](https://github.com/getsentry/craft/releases)) — used by `craft prepare` only
- `GITHUB_TOKEN` with `repo` scope for a local prepare (or supplied by Actions)
- **No PyPI token.** The `publish` job uses Trusted Publishing (OIDC). The PyPI
  project needs a Trusted Publisher for `alexhawat/mergeCraft`, workflow
  `release.yml`, environment `pypi`, and this repository needs the `pypi`
  environment with required reviewers.

### Cut a release

1. **Prepare** (creates `release/<version>`, bumps `pyproject.toml` and `server.json`, cuts `CHANGELOG.md`, pushes):
   ```bash
   craft prepare auto   # or: craft prepare 0.1.0
   ```
2. **CI/CD** on the release branch (build-once → promote digest):
   - runs `make ci`
   - builds `dist/*`, install-checks the wheel with `make test-wheel-corpus`, and
     attaches build provenance before uploading `artifact-python-dist`
   - builds each GHCR image **once**, pushes immutable `:${GITHUB_SHA}` /
     `:analyzers-${GITHUB_SHA}` tags, and captures the digests
   - generates an SBOM (syft) + Trivy scan per image (CRITICAL/HIGH gate on
     `release/**` and `v*` tags); uploads `image-scan-reports-slim` and
     `image-scan-reports-analyzers`
   - cosign keyless-signs both digests and attaches build-provenance + SBOM
     attestations
   - on `main`, promotes `:latest` / `:analyzers` by **retagging the same
     digests** (no second rebuild); on `pre-0.0.1`, promotes to `:rc` /
     `:analyzers-rc` instead, so a pre-release build can never win the
     `:latest` / `:analyzers` tags just by finishing later

**Release preconditions** (must be green or an explicit documented skip before
the publish deployment):

- Scheduled **Integration** workflow live-provider job
  (`.github/workflows/integration.yml` → `make test-integration-live`) with at
  least one provider secret present
- Scheduled **E2E** nightly security slice (`.github/workflows/e2e.yml`)
- Image SBOM + Trivy CRITICAL/HIGH gate on the release branch

Local mirrors: `make test-integration`, `make test-integration-live`,
`make coverage-gate`, `make npm-audit`, `make workflow-lint`.

3. **Publish** — dispatch **Release** in GitHub Actions
   (`.github/workflows/release.yml`) with `version: auto` or an explicit semver,
   then approve the `pypi` deployment when the run pauses. The workflow publishes
   PyPI via Trusted Publishing, creates the GitHub release, retags the signed GHCR
   digests to the version tags, and opens the merge-back PR against `test`.
   Merge it, then promote `test` into `main` before the next release
   ([Merge-back](../docs/release-process.md#merge-back)).

That workflow prepares the release branch and
then dispatches CI/CD on it, because a branch pushed with the workflow's own token
does not start CI/CD by itself; CI/CD's `build-dist` job then builds the dist for
that dispatch. After Craft's version bump, `prepare` runs `make release-normalize`
and `make agent-packages`, pushes that commit, and reports the normalized head as
the release SHA the publish job waits on. A local `craft prepare` has to do the same
by hand: run both and commit before pushing, or the branch fails its own
`test_changelog_structure.py`, `test_gen_agent_packages_blob_ref.py` or
`agent-packages-check`. Step 3 publishes:
the `publish` job runs only after the `pypi`
environment's required reviewers approve it. The jobs are least-privilege (no
`secrets: inherit`); image signing stays in CI/CD. The publish job then commits
`scripts/post-release.sh`'s next-development-version bump on the merge-back branch;
see [Release process](../docs/release-process.md).

Dry-run locally: `craft prepare auto --dry-run`.

The first release has no prior git tag — use an explicit version (e.g. `craft prepare 0.0.1`)
instead of `auto`. GitHub releases are created by the publish job at the release SHA
(not by CI/CD).

Changelog previews post on pull requests via `.github/workflows/changelog-preview.yml`.
Skip entries with `#skip-changelog` or the `skip-changelog` label.

### Verify a published image

For the exact consumer `uses:` pin, run `make action-image-digest-check`.
It reads the pinned commit’s manifest and verifies its signed image against
the built source, rather than comparing the working tree to a mutable tag.
The two-phase preparation flow is documented in
[Action manifest and consumer pin lifecycle](../docs/release-process.md#action-manifest-and-consumer-pin-lifecycle).


Replace `<digest>` with the digest from the CI/CD run (or `crane digest
ghcr.io/alexhawat/mergecraft:<tag>`):

```bash
# Cosign keyless signature (Sigstore)
cosign verify \
  --certificate-identity-regexp='https://github.com/alexhawat/mergeCraft/' \
  --certificate-oidc-issuer=https://token.actions.githubusercontent.com \
  ghcr.io/alexhawat/mergecraft@sha256:<digest>

# GitHub build-provenance attestation
gh attestation verify \
  oci://ghcr.io/alexhawat/mergecraft@sha256:<digest> \
  --owner alexhawat

# SBOM attestation (when attached)
gh attestation verify \
  oci://ghcr.io/alexhawat/mergecraft@sha256:<digest> \
  --owner alexhawat \
  --predicate-type https://spdx.dev/Document
```

SBOM and Trivy SARIF reports are attached to the CI/CD run as the
`image-scan-reports-slim` and `image-scan-reports-analyzers` artifacts.

## See also

- [docs/README.md](../docs/README.md) — generated documentation index
- [docs/REVIEW-CHECKS.md](../docs/REVIEW-CHECKS.md) — review checks mergeCraft applies on PRs
- [Landing README](../README.md) — consumer install and feature overview

## CI jobs by workflow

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
