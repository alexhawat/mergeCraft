# Release process

How mergeCraft cuts a **release candidate**, soaks it, and promotes a stable
version. Contributor Craft mechanics (`craft prepare`) and the workflow publish live in
[.github/CONTRIBUTING.md](../.github/CONTRIBUTING.md#releases-craft). This page is the
process gate around those commands.

**Audience:** contributor.

Config schema versioning and migrations are **out of scope** here (separate
issue). Behavioural migration notes for a cut still belong in that release's
changelog section.

Releases are cut from `main` only. Changes reach `main` through the `test`
integration branch ([Integration branch](../.github/CONTRIBUTING.md#integration-branch));
a release does not wait for a promotion of `test`, with one exception: the
previous release's [merge-back](#merge-back) must have been promoted. The
`dep_test` staging branch
([Staging branch](../.github/CONTRIBUTING.md#staging-branch)) is never a release
source, and a release never waits for a `dep_test` promotion: changes still on
`dep_test` ship in the next release after they are promoted.

## Release candidate (RC)

1. `craft prepare` (or the Release workflow) cuts `release/<version>`. It
   generates a version section and inserts it **above** `CHANGELOG.md`
   `## [Unreleased]`, which it leaves in place. `tests/docs/test_changelog_structure.py`
   requires `## [Unreleased]` to be the first release block, so a prepared branch
   must move that block back above the new section, and
   `tests/docs/test_gen_agent_packages_blob_ref.py` requires
   `tests/docs/fixtures/agent_package_documentation.json` to name the tag being
   released, because it records the documentation blob ids. `make release-normalize`
   does both. It also folds the hand-written `[Unreleased]` entries into the section
   being released and leaves `[Unreleased]` empty: `scripts/release_publish.py`
   builds the GitHub release notes from that section alone, so entries left under
   `[Unreleased]` never reach the release. The fold merges same-named `###`
   sections and rewrites no entry, which keeps one heading per type and stops a
   change being listed as both unreleased and released.
   Craft also bumps
   `pyproject.toml`, `server.json`, and `uv.lock` in step. The same transaction
   updates `docs/consumer-release.json`, consumer install pins, and matching
   release documentation links. `llms-full.txt` is built and attached by the
   release job, not tracked or bumped. It does **not** regenerate the generated
   Agent Skills packages. The bump rewrites the install pins and the
   `tree/v<release>/docs` links, while `scripts/gen_agent_packages.py` also
   resolves the `{{DOCUMENTATION_REF}}` prose and every `blob/v<release>/` docs
   link, so a prepared branch keeps the previous tag there and fails its own
   `agent-packages-check`. Run `make agent-packages` too, and commit both results
   before pushing; the Release workflow's `prepare` job runs both and pushes the
   normalized commit before it dispatches CI/CD.
   Candidate-branch docs name the release being prepared; publish that candidate
   before recommending its install version. The post-release development bump
   retains the published release pin, never the next unpublished `.dev` version.
   Docs gates reject drift against this metadata and the package release version.
2. CI/CD on that branch must be green: `make ci`, image build, SBOM + Trivy
   CRITICAL/HIGH, eval regression gate. That run is also what builds the Python
   dist: its `build-dist` job installs the wheel outside the checkout, attests its
   provenance and uploads `artifact-python-dist`, which the publish job reads.
   See [Where the dist artifact comes from](#where-the-dist-artifact-comes-from).
3. Tag the candidate as an RC (Craft/`pre-0.0.1` promotes images to `:rc`). CI/CD
   owns `:latest`/`:analyzers` and promotes them from `main` only; `.craft.yml`
   deliberately carries no `*-latest` targets, because Craft's `docker` target has
   no preview detection and copies every configured target unconditionally
   (`src/targets/docker.ts`, `publish()` → `copy()`, pinned `getsentry/craft`
   `3f2abdc5`). A release moves only `:<version>` and `:analyzers-<version>`. Do
   **not** call the cut stable yet.

## First prerelease through the release path

The new release path has not yet carried a prerelease end to end. Use this
checklist for the first `a` prerelease after the test-tier and review changes
are promoted.

**Preconditions**

- The promotion gates and review changes are merged and promoted to `main`
  (both the CI/test-tier change and the review change), and `main` is green.
- `.github/rulesets.policy.json` is satisfied on the live `protect-main` and
  `protect-test` rulesets (the operator checklist in
  [.github/CONTRIBUTING.md](../.github/CONTRIBUTING.md#operator-branch-protection)).

**Dispatch**

1. Dispatch **Release** (`release.yml`) with the next prerelease `a` version
   (for example `0.1.0a9`), either from the Actions UI or with
   `gh workflow run release.yml -f version=<version>`.
2. Watch these jobs and record what each shows:
   - **Prepare release branch** — creates `release/<version>`, normalizes the
     changelog and generated agent packages, and reports the prepared branch
     and normalized SHA.
   - **Dispatch CI/CD on the release branch** — dispatches `ci-cd.yml` on that
     branch; GitHub does not start workflows from the preparation push itself.
   - **Require full CI on the prepared release SHA** — dispatches full CI on
     the prepared branch and requires success on the prepared SHA.
   - **Eval regression gate** — runs the published-detection check. For a
     prerelease with no published detection inputs yet, the detection step
     emits its warning annotation and lets the prerelease continue; a refusal
     or crash is an error and blocks publish.
   - **Publish release** — waits for the `pypi` environment approval, then
     creates the tag `v<version>`, the GitHub release marked **prerelease**,
     the PyPI distributions by Trusted Publishing, the GHCR version tags, and
     the merge-back pull request into `test`.

**After the run**

- Confirm the tag, GitHub prerelease, PyPI files, GHCR tags and the merge-back
  pull request exist; record the workflow run URL, the prepared SHA, the
  version, the `pypi` approval, and the merge-back pull request URL in the
  release tracking issue or pull request.
- Merge the merge-back pull request with a merge commit, then promote `test`
  into `main` with a merge commit before cutting the next release.

Before handing the checklist to the operator, dry-run every step an agent can:
`uv run python scripts/release_detection_gate.py --version <next a version>`,
`make test-wheel-corpus`, and `actionlint` over the workflows. A failure caused
by the tree is fixed before handover; anything else is a finding.

## Where the dist artifact comes from

The publish step needs the `artifact-python-dist` artifact, and only the CI/CD
workflow's `build-dist` job produces it. That job runs for a **push** to
`release/**` or a `v*` tag, and for a **`workflow_dispatch`** on such a ref. It
never runs for an ordinary branch, so `main` does not start producing a dist.

The two ways of cutting a release reach the same artifact:

- **Local path.** `craft prepare` pushes the release branch from contributor
  credentials. A push by a person starts CI/CD, which builds the dist.
- **Workflow path.** The Release workflow's `prepare` job pushes the branch with the
  workflow's own `GITHUB_TOKEN`. GitHub does not start workflows from a
  `GITHUB_TOKEN` push, so CI/CD would never run. `prepare` first regenerates the
  per-harness agent packages on that branch and pushes the commit (see step 1), then
  reports the regenerated head as the release SHA. The workflow's `dispatch-build`
  job therefore dispatches CI/CD on that branch (a `workflow_dispatch`
  event created with `GITHUB_TOKEN` is the one event GitHub does start). It holds
  only `actions: write` and reads no secret.

Either way the publish step is the same: dispatch **Release** with the version,
then approve its `pypi` deployment. The workflow is the only publisher.

### Publishing from the workflow

The `publish` job runs in the `pypi` environment, whose required reviewers are the
approval. After approval it:

1. Downloads the wheel and sdist from the successful CI/CD run on the release SHA and verifies their version.
2. Verifies the signed slim image for that SHA, records its digest in `action.yml` and tags the manifest commit.
3. Retags the slim and analyzer images. Registry readback must match the source digests, and the published slim digest must match `action.yml` at the Git version tag.
4. Creates the GitHub release with the changelog notes and publishes the distributions to PyPI using Trusted Publishing (OIDC).
5. Opens the merge-back PR against `test` with the App token. Merge it with a merge commit; see [Merge-back](#merge-back).

A rerun verifies the existing tag and image digests before continuing. PyPI skips distributions already uploaded for the release.

### Merge-back

The merge-back branch holds the release commits, including the commit tagged
`v<version>`, plus the next-development-version bump. Its pull request targets
`test`, because only `test` merges into `main`: a pull request from the
merge-back branch into `main` fails the required `Merge source (test only)`
check. A pull request into `test` requires both the mergeCraft review and
the test-tier CI check.

1. Merge the merge-back PR into `test` with a merge commit.
2. Promote `test` into `main` with a merge commit. The promotion runs the full
   CI. Neither merge rewrites a commit, so the tagged commit keeps its SHA and
   ends up in `main`'s history.
3. Cut the next release only after that promotion. Until then `main` still has
   the previous version number, and its `## [Unreleased]` block still lists the
   entries that were just released.

Changelog entries that exist only on `test` at the cut sit under the
`## [Unreleased]` heading the release emptied, so the merge-back can conflict
with them in `CHANGELOG.md`. Keep those entries under `## [Unreleased]` when
resolving: they were not released. Cutting right after a promotion, while `test`
is level with `main`, avoids the conflict.

**One-time setup:** the PyPI project has a Trusted Publisher for
`alexhawat/mergeCraft`, workflow `release.yml`, environment `pypi`; the repository
has the `pypi` environment with required reviewers.

## Soak period

An RC soaks before a stable GitHub/PyPI/GHCR promotion:

- Keep the RC published long enough for at least one scheduled **Integration**
  live-provider job and one scheduled **E2E** nightly security slice to pass
  (same preconditions as .github/CONTRIBUTING.md).
- Collect **real-world adoption evidence** sufficient to validate production
  behaviour (dogfood on this repo plus any consumer reports against the RC
  tag). Promote only when that evidence does not contradict the candidate.
- If soak finds a blocker, cut a new RC; do not retag a failed candidate as
  stable.

## Changelog

Every user-visible change lands under `CHANGELOG.md` `## [Unreleased]` before
the cut (Keep a Changelog). Craft copies that block into the version section
at prepare time. Skip only with `#skip-changelog` or the `skip-changelog`
label.

## Migration notes

When a release changes defaults, removes a flag, or otherwise requires a
consumer action, add a **Migration** subsection in that version's changelog
entry (and keep a one-line pointer here if the note is long). Do not invent a
second schema-migration system on this page.

## See also

- [.github/CONTRIBUTING.md](../.github/CONTRIBUTING.md) — Craft prepare/publish
- [CHANGELOG.md](../CHANGELOG.md)
- [support-matrix.md](support-matrix.md) — generated support matrix
- [SECURITY.md](../SECURITY.md) — security-response and disclosure

## Action manifest and consumer pin lifecycle

A source revision and an Action reference have different roles. Let **S** be
built source, **D** its signed image digest, **C** the later commit whose
`action.yml` names D, and **P** the consumer workflow update that pins C.
The deployed path is `uses@C → action.yml@C → D → S`. Pinning S immediately
after its image builds still runs the older digest already stored at S.

CI/CD explicitly requests its required security E2E slice on push and manual
runs. Only approved main, pre-release, release-branch, or version-tag refs can
publish. Images are scanned by digest, signed and attested, then independently
verified before canonical source-tag and mutable-tag promotion. New builds use
run/attempt-specific staging tags, so failed scanning or signing leaves no
unsigned canonical tag that blocks a fresh attempt. Existing source tags are reused only
when the same source and trusted provenance verify; an unsigned collision or
registry outage fails rather than overwriting an immutable tag.

A push to `main` starts CI/CD when its CI run succeeds, and that run scans, signs,
verifies and publishes the images without a manual dispatch. When the built commit
is still the tip of `main`, it also moves `:latest` and `:analyzers`. The
certificate of such a run names the tip of `main` at the time CI finished. If
`main` moved while CI was running, that differs from the built commit, so
`verify-images` fails and nothing is published for the older commit; the run for
the newer commit publishes its own images.

After an approved CI/CD run completes, prepare **two separate reviewed changes**:

1. In a clean isolated worktree checked out at S, set `SOURCE_REVISION` to that
   full commit and `IMAGE_DIGEST` to the verified slim digest, then run
   `make action-manifest-prepare`. This verifies provenance and changes only
   `action.yml`. Review, commit and merge this change into `test`. Record its
   resulting manifest commit C; if squash merging, record the actual merged commit.
   For the post-release cycle, check the worktree out at S rather than at the
   default branch's tip even when the trees are equal: the command refuses any
   commit that changes more than `action.yml` relative to the image source.
2. Fetch the target branch. In a clean isolated worktree based on that branch,
   set `MANIFEST_COMMIT` to C and `RELEASE_BASE_BRANCH` to `test`, then run
   `make action-pin-prepare`. This requires C to be in the fetched target branch
   and in the checkout, verifies C's image, and updates consumer references to
   C. Review and merge this second change P into `test`. `RELEASE_BASE_BRANCH`
   also accepts `main` and `pre-0.0.1`, for a C that is already on that branch.
3. Promote `test` into `main` with a merge commit; see
   [Reaching `main` through `test`](#reaching-main-through-test).
4. Run `make action-image-digest-check` against the updated consumer checkout.
   Successful output records the manifest commit, image digest and built source.
   Observe an actual Action run at C before declaring deployment verified.

Preparation never commits, pushes, creates a PR, or claims checks ran. Repeating
an already satisfied phase reports that state without creating new changes.
An exact, unstaged preparation patch can be repeated; staged files, unrelated
changes, and **any** untracked file are rejected — `_prepared_state` tests the
whole checkout with `git ls-files --others --exclude-standard`, so a single
untracked scratch file makes the preparation refuse. Run phase 2 (`make
action-pin-prepare`) only in a clean isolated worktree for that reason. An
uncommitted manifest reports `manifest_commit: null`; an already committed
manifest reports its actual C.
Consumer preparation supports both literal `uses` references and
`MERGECRAFT_ACTION_SHA` markers, including marker-only workflows.
C may differ from S only in `action.yml`'s `runs.image`; changing entrypoint,
arguments, source, dependencies or build files requires a new built source.
Do not combine C and P into a squash-merged change that discards the referenced C.

`make lint` performs a source image-syntax check and explicitly reports its
provenance as **UNVERIFIED**. It does not depend on publishing the code being
validated. Both CI and CI/CD run a read-only candidate gate over immutable base
and head Git objects: changing `runs.image` verifies the complete new manifest;
changing consumer references verifies every resulting C. Source-only Action
metadata changes can build with the existing image field, but do not endorse
that commit as a deployment manifest. Pinning such a commit still requires its
complete runtime behavior to match the verified built source.
The strict deployment checker fails on missing registry
content, missing tools, invalid signatures, absent tracing, or an unverified
source mapping. Optional offline inspection exits with an unverified status;
it never reports cryptographic verification. Verification requires authenticated
`gh` registry access and `cosign`, with repository, workflow, source revision,
GitHub-hosted runner and issuer constraints.

The image records S in its build metadata. C and D are reported by the external
verifier after publication; they cannot be baked into the image that creates D.
Local contract tests do not establish that production images have been signed
or deployed. Required live acceptance remains a successful release run with
E2E, build, scan, signing, attestation, verification and promotion, followed by
an observed consumer Action run resolving C to D.

### Reaching `main` through `test`

Only `test` merges into `main`, so C and P are both pull requests into `test`
and reach `main` with a promotion. `.github/workflows/bump-action-pin.yml` opens
both:

- **Manifest stage.** It checks out `main` and takes its tip as S. CI/CD
  publishes images for commits on `main`, never for `test`, so S is always a
  commit on `main`. The manifest branch is S plus the one `action.yml` commit C,
  and its pull request targets `test`.
- **Pin stage.** It starts when the manifest pull request merges. C is then on
  `test` and not yet on `main`, so the stage checks out `test`, requires C to be
  in `origin/test` and in the checkout, and opens the pin pull request against
  `test`. P therefore descends from C, and no promotion can carry P to `main`
  without C.

The manifest merge, the pin merge and the promotion are all **merge commits**.
A squash at any of the three rewrites C, and P would then name a commit that is
not in `main`'s history.

The new pin takes effect when the promotion merges. `mergecraft.yml` runs on
`pull_request_target`, so GitHub reads it, and the pin in it, from `main`.

Two checks read the pin on the way:

- **Freshness, on the promotion pull request.** `make action-pin-check` requires
  `main`'s current pin to be an ancestor of the new one and at most
  `MERGECRAFT_MAX_ACTION_PIN_DRIFT` commits behind it (250). The limit is waived
  for a pin that is already on `main`, and for a manifest commit C cut directly
  from a commit on `main` whose only change is the image digest in `action.yml`.
  The second case is the normal cycle, where C and P are promoted together. If C
  was prepared any other way, the limit applies: promote `test` after the
  manifest pull request merges, then merge the pin pull request and promote
  again, so that C is on `main` by then.
- **Staleness, on each push to `main`.** The lag is counted from C to `main`'s
  tip, so product changes promoted together with the pin count against
  `MERGECRAFT_MAX_ACTION_PIN_PRODUCT_LAG`. Start the manifest stage right after
  a promotion, and hold product-side merges into `test` until the pin has been
  promoted.

### Recovery and pending pin automation

Canonical publication serializes both image kinds by source revision, verifies
both before writing either tag, and checks that registry readback preserves D.
Concurrent runs producing different digests for one S fail instead of overwriting
it. If only one tag was published before a transient failure, retrying accepts
that identical digest and completes the other. The release tooling currently
requires both image kinds in `ghcr.io/alexhawat/mergecraft`; differing
`IMAGE_SLIM` or `IMAGE_ANALYZERS` repositories are explicitly rejected.

For ordinary failed staging builds, rerun all jobs or the failed downstream jobs;
canonical tags have not been written before successful scan/sign/verification.
A legacy unsigned or partially attested canonical source-S tag still deliberately
fails reuse. Recover its original downstream jobs with the captured digest, or
prepare a new source revision; never overwrite it or trust its revision label.

Pending PR #578 combines App identity with older pin automation. Its pin
portion must be reconciled with this two-phase C/P lifecycle before enabling
it: automation that pins the built source S directly would reintroduce the
previous-image defect. App identity remains separate work; this release change
does not register an App, install credentials, or enable that pending workflow.
