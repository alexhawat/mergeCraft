# Workflow examples and placement

Advanced workflow patterns, local review, and `pull_request_target` gotchas moved off the landing README.

Require the starter workflow's `mergecraft` job in branch protection. On same-repository
pull requests it checks `mergecraft-approval` on the head commit and fails unless
it succeeds, including when the result is neutral, missing or unreadable after retries.
Fork pull requests skip enforcement because reviewer secrets are unavailable.

<details>
<summary><b>Trust tiers & comment authorization</b> (click to expand)</summary>

```mermaid
flowchart TD
    E[GitHub event] --> Q{Event type}
    Q -->|pull_request, same repo| T1[trusted]
    Q -->|pull_request from fork| T3[untrusted]
    Q -->|pull_request_target| T3
    Q -->|issue_comment / review_comment| Q2{author_association}
    Q2 -->|CONTRIBUTOR / FIRST_TIME / NONE / missing| X[refused — no run]
    Q2 -->|OWNER / MEMBER / COLLABORATOR| Q3{PR head it would check out}
    Q3 -->|same-repo head| T1
    Q3 -->|fork head| X
    Q3 -->|no head| NT[not trusted — fail closed]
```

The authorization decision reads `comment.author_association` from the event
payload — **never** the comment body — so writing `author_association: OWNER`
into a comment changes nothing. Who commented is only half of it: a
comment-triggered run is classified from **the code it would check out**, not
just who commented. The run binds the pull request it will review and reads the
head from the SCM API; a comment-triggered run with no PR head is not trusted,
and one on a fork PR is refused. Details:
[Comment-trigger authorization](#comment-trigger-authorization).

</details>

## Comment-trigger authorization

Only `OWNER`, `MEMBER`, and `COLLABORATOR` may start a run from an
`issue_comment` or `pull_request_review_comment`. The gate reads
`comment.author_association` from the GitHub event payload — never the
comment body. Under `pull_request_target`, comment triggers also require
`allow_pr_target_comments: true` on the Action input (default off). See
[`allow_pr_target_comments`](action-reference.md) in the action reference.

The run also binds the pull request it will check out **before** any trust or
credential decision, and reads the head from the SCM API rather than the comment.
A comment with no resolvable PR head is not trusted, and a comment-triggered run
on a fork PR is refused rather than downgraded. `checkout_pr` then refuses any PR
number other than the bound one, and refuses a fork head on a run trusted for
execution or authority.

## Discuss an inline review finding

Copy [the Discuss workflow](../examples/workflows/mergecraft-discuss.yml) to
`.github/workflows/mergecraft-discuss.yml`. Replace
`REPLACE_WITH_DISCUSS_CAPABLE_SHA` with a full Action commit SHA whose
metadata declares `discuss` and whose pinned runtime image supports it.
The example uses the same reviewer App that posted the
original finding. A dedicated review account's PAT with pull requests write
permission also works when that account posted the finding. The shared
`github-actions[bot]` identity cannot establish who posted a finding.

Set `discuss: enabled` only in the separate workflow triggered by
`pull_request_review_comment` with `types: [created]`. Keep the review workflow
on its existing events so discussion runs have their own job name and
concurrency group. The Discuss job needs neither a checkout nor a review prompt.

GitHub runs this event from the PR's merge ref. Enable the workflow where
same-repository branch writers are trusted with the workflow's credentials.

On an open, same-repository PR, a human with repository write access and a
trusted author association can reply to a mergeCraft inline thread with
`@mergecraft` in the comment. Discuss reads the finding, diff hunk, and a bounded
portion of the thread up to that comment, then posts one reply in the same
thread. Reruns recognize an existing reply from the reviewer identity. Discuss
does not submit reviews, resolve threads, change checks, or update learnings.

The example uses `OPENCODE_GO_API_KEY` and the OpenCode Go subscription
endpoint. You can instead set an `openai/...` model with `OPENAI_API_KEY`, or
choose a provider/model and supply both `MERGECRAFT_CUSTOM_PROVIDER_BASE_URL`
and `MERGECRAFT_CUSTOM_PROVIDER_API_KEY` in the workflow for an HTTPS
OpenAI-compatible Chat Completions endpoint. The provider receives the fenced
thread context in one tool-free request. Review CLI subscription bundles and
provider settings from the PR checkout are unused.

## Other workflow patterns

### Example 2 — hardened, review as a required check

When the review gates merges, use `pull_request_target` with trust-aware
restrictions — [`examples/workflows/mergecraft-hardened.yml`](../examples/workflows/mergecraft-hardened.yml)
ships wait-for-CI, same-repo guards, and an enforce step that flips a `neutral`
approval check to blocking.

For private repositories, keep `contents: read`, `fetch-depth: 0` and
`persist-credentials: false`. The workflow uses the local base ref when
available. If it is missing, a single fetch authenticates with the job token
without saving credentials in Git configuration. The gate reads evidence
only after a successful review step with a nonempty packet.

### Example 3 — local review before you push

```bash
mergecraft review                                        # uncommitted + branch changes vs origin/main
mergecraft review --base origin/main                     # this worktree vs that GitHub branch
mergecraft review --cwd ../feature-wt --base origin/main # linked worktree vs origin/main
mergecraft review --repo .                               # explicit local checkout
mergecraft review --repo owner/repo --head feature --base main   # public GitHub repo at a branch
mergecraft review --repo owner/repo --head pull/42/head --base main  # open or past GitHub PR
mergecraft review --repo https://github.com/o/r # private repo, reads GH_TOKEN
mergecraft review --staged                               # staged changes only
mergecraft review --diff changes.patch --dry-run         # inspect the prompt, no LLM call
gh pr diff 42 > /tmp/pr-42.diff && mergecraft review --diff /tmp/pr-42.diff
mergecraft review --json findings.json                 # machine-readable Finding[] for scoring
mergecraft review --output-format sarif --output report.sarif.json
mergecraft review --output-format jsonl --output stream.jsonl
mergecraft review --agent                              # JSONL agent protocol on stdout
mergecraft review 2> review.md                         # human text is on stderr
```

Human-readable review text (default mode) is written to **stderr** so stdout stays free
for `--agent` JSONL and other machine payloads. Redirecting stdout (`mergecraft review > review.md`)
captures nothing useful — use `2>` instead (`mergecraft review 2> review.md`). Structured
findings still go to `--json` / `--output` paths as documented above. Root `--format json`
selects JSON output when `--output-format` is omitted (same pattern as `findings export`).

Process exit codes: `0` clean pass; `10` non-blocking findings; `11` blocking severities;
`12` review failed (no findings); `20` inconclusive; `30` configuration error; `40` infra error;
`50` timed out; `2` usage / invalid CLI input. Full table: [`docs/EXIT-CODES.md`](EXIT-CODES.md).


**Auth precedence for private clones:** `--token` → `GH_TOKEN` / `GITHUB_TOKEN` →
`gh auth token` → anonymous (public repos only). Cloned third-party repositories
review at **untrusted** tier unless you pass an explicit `--trust trusted` override.

### Example 4 — multi-model with fallback

```yaml
# .mergecraft/config.yaml
models:
  - anthropic/claude-sonnet
  - openai/gpt-5.3-codex
  - google/gemini-3.1-pro-preview
modelFallbacks:
  anthropic/claude-sonnet:
    - anthropic/claude-opus
push: restricted
shell: restricted
staticChecks:
  - name: lint
    command: make lint
```

Add `model: <slug>` to the workflow `with:` block to pick the **head** of
the chain (default chain head is the first `models:` entry); the configured
fallbacks are walked on credential miss or retryable failure. See
[Chain semantics in authentication.md](authentication.md#chain-semantics--model) for the contract.

### Example 5 — SARIF upload to code scanning (opt-in)

Publish analyzer findings as GitHub code-scanning alerts — off by default,
requires `security-events: write`:

```yaml
permissions:
  contents: read
  pull-requests: write
  security-events: write   # required — without it GitHub answers 403

jobs:
  review:
    steps:
      - uses: alexhawat/mergeCraft@ed2987f083efb4db735b19dc01755a67e61caa52 # v0.1.0a10
        with:
          sarif_upload: enabled
```

Only findings admitted by the run's trust tier, `shell:` policy and
`analyzers:` mode are uploaded, after secret redaction — agent narrative is
never uploaded. Details: [docs/ANALYZERS.md](ANALYZERS.md).

Full config reference: [`examples/config.yaml`](../examples/config.yaml).

### Example 6 — Tracing with Logfire (opt-in)

Every run can emit a per-request span tree — to local JSONL, to
[Logfire](https://logfire.pydantic.dev/), or to any OTLP collector — off by
default:

```yaml
- uses: alexhawat/mergeCraft@ed2987f083efb4db735b19dc01755a67e61caa52 # v0.1.0a10
  with:
    tracing: enabled
    tracing-to: logfire
  env:
    LOGFIRE_TOKEN: ${{ secrets.LOGFIRE_TOKEN }}
```

One `trace_id` groups every span from a run into a single tree, so a
Logfire trace view of a real review reads top to bottom as:

```
mergecraft.run
└── agent.attempt          (per fallback entry: model.id, status, ...)
    ├── provider.call      (once per upstream API request)
    │   ├── http.client.request
    │   └── llm.call       (model.id, cost.*, gen_ai.usage.*)
    └── tool.call           (tool.name, tool.server)
```

`gen_ai.*` attrs on `llm.call` / `provider.call` follow the GenAI
semantic-convention keys, so Logfire's built-in AI panels group and render
them without extra config. Full config schema, the redaction guarantee, and
the payload/span-count caps: [docs/TRACING.md](TRACING.md).

<!-- Asset pending: a screenshot of this trace tree for a real review,
committed under docs/assets/ and linked here — operator-captured, see the
issues-showcase-readiness follow-up. -->

<span id="security-model"></span>

## 🔒 Security model

- **BYOK by design** — reviews call your configured model provider directly,
  with no mergeCraft-operated service in the path. If `jev.enabled: true` and
  `TYPESAFE_API_KEY` are set, Jev also sends review content to TypeSafe without
  redaction; see [Data sent to TypeSafe](jev-gate-patterns.md#data-sent-to-typesafe).
  This includes the GitHub Action's PR review: every run that writes its run
  record (full, lite, or with no accepted verdict, and untrusted runs too)
  sends the PR diff, the findings and the claims in the review body; the answer
  is advisory and never changes the approval.
- **Comment triggers are authorized, not authenticated-by-content** — only
  `OWNER`/`MEMBER`/`COLLABORATOR` associations can invoke; the body is never
  consulted. Two opt-in knobs (`allow_pr_target_comments`,
  `commentInvocationAllowlist`) each widen exactly one axis.
- **Learnings are fail-closed** — entries land in `## Staging`; only
  maintainer-associated authors promote to `## Active`, and active entries are
  nonce-fenced before the model reads them.
- **The approval check is structural** — `success` requires a completed trusted
  run with no Critical/Major findings **and an accepted review verdict for the
  reviewed commit**; `failure` on any blocker; `neutral` for crashes, timeouts,
  untrusted tiers, and runs that accepted no verdict (including Plan mode, no
  selected mode, a summary-only incremental review and the shadow protocol). The
  agent's narrative approval is advisory only. This check is the merge gate; a
  formal APPROVE review needs `trust.selfReview: full` plus `prApproveEnabled` —
  see [trust policy](trust-policy.md).
- **Analyzers under low trust run untrusted-only** — no secrets, no network, no
  PR-authored command construction; exclusions are reported as named skips.
- **Agent subprocess env is an explicit name list, not a prefix allowlist** —
  agent CLIs never inherit the full process environment. GitHub Actions and
  runner metadata reach child processes by explicit documented name, so a
  lookalike credential variable cannot pass the default-deny filter. Stripped by
  default: ``GIT_ASKPASS``,
  ``GITHUB_TOKEN``/``GH_TOKEN``, ``ACTIONS_ID_TOKEN_*``, and every non-active
  provider API key. Git authentication for agent operations is brokered
  per-invocation via MCP git's ``http.extraHeader`` injection, not ambient
  askpass. Retained askpass files (entrypoint bookkeeping only) live at
  ``0o600`` inside a ``0o700`` credentials directory the agent cannot read.
  Run temp dirs and registered leak-surface paths are removed on success and
  failure; a cleanup that fails is logged as a warning naming the residual path
  and never the secret, and ``wipe_runner_leak_surface`` only unlinks
  mergeCraft-owned paths.
- **`push` / `shell` value semantics are defined in the action-inputs
  table** — see [Action inputs (`with:`) in action-reference.md](action-reference.md#action-inputs-with)
  for the `disabled` / `restricted` / `enabled` vocabulary both inputs share. `push` is
  **review-only** in production: mergeCraft refuses commit and push whatever its value, and no
  value grants write access.
- **Containment hardening** — ``safe.directory`` is scoped to
  ``$GITHUB_WORKSPACE`` and registered cross-repo checkout roots (no wildcard).
  Git hooks run only when ``shell: enabled``; ``restricted`` and ``disabled``
  neutralize hooks via ``core.hooksPath``. ``cwd`` and MCP shell
  ``working_directory`` must resolve inside allowed workspace roots. Agent CLI
  subprocesses **and the MCP shell** drop to the unprivileged ``mergecraft`` user
  via ``setpriv`` — and on a root orchestrator the analyzers drop to it too —
  while the action entrypoint stays root for GitHub file commands.
- **Network isolation depends on the sandbox backend** — on CI hosts that
  support it, untrusted MCP shell spawns with ``unshare --pid --net`` so the
  child has an empty network namespace. On macOS, ``sandbox-exec`` applies
  ``(deny network*)``. Where neither backend can isolate the network
  (restricted containers, missing CAP_SYS_ADMIN, no ``sandbox-exec``), shell
  egress is not kernel-isolated; the credential allowlist (no ambient
  ``GITHUB_TOKEN`` / provider keys / askpass) remains the binding control.
  Trusted-tier shell does not force ``--net`` so provider CLIs can still
  reach their APIs.
- **The review job restores no cache, and no job here saves one.** In this repository
  `mergecraft.yml` sets `cache-mode: read`. With the `HISTORY_INDEX_ENABLED` variable
  set, a separate `history` job without secrets restores and checks the review history
  index that `history-index.yml` saves, never for a fork pull request. The review job
  takes it as one plain file whose SHA-256 must match. What that trusts is in
  [Review history](review-history.md#who-may-write-it).

Report vulnerabilities via [SECURITY.md](../SECURITY.md). What a review does and
never does: [docs/REVIEW-CHECKS.md](REVIEW-CHECKS.md).

## ⚙️ Workflow-placement gotchas (`pull_request_target`)

GitHub resolves `pull_request_target` workflows from the **default branch** —
the workflow file *and* the checked-out commit, whatever base the PR targets
([Nov 2025 policy](https://github.blog/changelog/2025-11-07-actions-pull_request_target-and-environment-branch-protections-changes/),
effective 2025-12-08). Three consequences:

- **A copy on a non-default trunk is inert.** If `main` is a stub and real work
  lands on a staging branch, this workflow still has to live on `main`.
- **`GITHUB_REF` / `GITHUB_SHA` point at the default branch**, not the PR base —
  so a bare `actions/checkout` lands on default-branch tip and
  `.mergecraft/config.yaml` is read from there. Environment branch-protection
  rules also now evaluate against the default branch; update environment
  filters if you gate secrets that way.
- **A PR that edits this workflow is still reviewed — by the default-branch
  copy.** Its own edits apply to the *next* PR, after merge. (That much was
  always true of `pull_request_target`; what Nov 2025 changed is base branch →
  default branch.)

If the review is **not** a required check, prefer plain `pull_request` — simpler,
and no secrets in scope. The case for accepting `pull_request_target` is narrower
than it looks: GitHub cannot build `refs/pull/N/merge` for a conflicted PR, so
`pull_request` runs are skipped and a *required* review check sits unreported
for as long as the conflict lasts. `pull_request_target` still fires on
`synchronize` in that state, so the review lands — and its verdict is visible —
while the PR is still conflicted.

That is the whole of the benefit, and it is worth stating plainly: pushing the
conflict fix to the PR branch fires `synchronize` and clears a `pull_request`
check too, so the gap is the conflicted window, not a permanent block. It
outlasts the conflict only when the conflict disappears *without* a push to the
head branch — the base moved, say — because nothing then re-triggers the run.
A conflicted PR is unmergeable on its own account anyway, so weigh this against
running with secrets in scope rather than treating it as decisive.

## The `test` integration branch

Every change to this repository lands on the long-lived `test` branch first.
`test` is the only branch that can merge into `main`.

**Pull requests into `test` run the mergeCraft review and the light CI tier.**
`mergecraft.yml` provides `mergecraft review` and `mergecraft-approval`.
In `ci-test.yml`, `changes` classifies the paths. `static` checks documentation
on every change and runs lint, types, bandit, workflow lint, evals and test
ratchets on code changes. Lockfile changes trigger a dependency audit.
`changed-tests` runs selected tests on Python 3.14 for code changes, with a
full fallback when the selector cannot map a path. `Verify (test tier)`
aggregates those jobs. A new push cancels the previous run.
No other full CI workflow with a `pull_request` or `push` trigger selects
`test`: `ci.yml`, `integration.yml`, `codeql.yml` and `ci-matrix.yml` do not
list it, and `agents-sdk-smoke.yml` ignores it. The path-filtered
`deps-lowest.yml` also runs for a `test` pull request when `pyproject.toml` or
`uv.lock` changes, as listed below. A test in `tests/ci/` fails if another
workflow starts selecting `test` outside the allow-list.

The full matrix runs on promotion. The review normally waits for the required
`Verify (…)` jobs of `main` so it can read their results. For a `test` base it
does not wait when none exist on the head commit.

These pull request triggers select `test`. Individual jobs may still be skipped.

<!-- BEGIN:test-workflows -->
| Workflow | Event | Activity types | Changed paths |
|---|---|---|---|
| `auto-close-fixed-issues.yml` | `pull_request_target` | closed | any |
| `bump-action-pin.yml` | `pull_request` | closed | any |
| `changelog-preview.yml` | `pull_request_target` | opened, synchronize, reopened, edited, labeled, unlabeled | any |
| `ci-test.yml` | `pull_request` | opened, synchronize, reopened | any |
| `deps-lowest.yml` | `pull_request` | opened, synchronize, reopened | pyproject.toml, uv.lock |
| `findings-carryover.yml` | `pull_request_target` | closed | any |
| `mergecraft.yml` | `pull_request_target` | opened, synchronize, reopened, ready_for_review | any |
<!-- END:test-workflows -->

On close, merged pull requests can close linked issues before promotion.
The carryover workflow files unresolved review findings. The pin workflow
opens a pull request only for a merged `chore/action-manifest-*` branch.
The changelog preview job waits for promotion.

For an evaluation of disposable runners, see the
[Railway sandbox evaluation](railway-sandbox-evaluation.md).

**What gates a merge into `test`** is the `protect-test` ruleset: a pull
request, a passing `mergecraft review` and a passing `Verify (test tier)`, both
required from GitHub Actions. A documentation-only pull request still reports
`Verify (test tier)`, so it can merge. No approving review is required, and the
branch need not be up to date, so a pull request is not reviewed again each time
another one merges. `protect-test` has no bypass actor: an administrator cannot
merge past a failed check or push to `test` directly. The committed
`.github/rulesets.policy.json` requires `protect-test` and `protect-main` to
allow merge only. Only `protect-main` permits the admin role to bypass its
pull request requirement. The drift check compares the
expectation's merge methods and, when the API returns them, the live bypass
actors against that policy. The scheduled job's token cannot read them, so that
job only warns that the bypass list was not checked. Read the live bypass actors with
`gh api repos/<owner>/<repo>/rulesets/<id>`.

**Promotion into `main` is a pull request whose head is `test`.** It runs every
workflow a pull request into `main` runs: the full CI, the review, and
`merge-source.yml`. That last workflow reports `Merge source (test only)`, which
`require-ci-on-main` requires. It passes only when the head is the `test` branch
of this repository, so a pull request into `main` from any other branch, or from
a fork, cannot merge; change its base to `test` instead. GitHub rulesets cannot
restrict the head branch of a pull request, which is why a required check does
it. The workflow uses `pull_request_target` so that its definition is read from
`main`: a pull request cannot edit the file to pass its own check. It checks out
nothing, holds no permission and receives no secret.

Merge a promotion with a **merge commit**, then bring `test` level with `main`
through a pull request from `main` into `test`, merged with a merge commit; it
needs the same two checks as any other. Both `test` and `main` take merge commits
only, enforced by the ruleset (`protect-test` and `protect-main`). A direct push
to `test`, such as
`git push origin origin/main:test`, is refused because `protect-test` has no
bypass actor. `require-ci-on-main` is strict, so the next promotion cannot merge
until `test` contains the tip of `main`.

The workflows in this repository that open pull requests open them against
`test`: the release workflow's merge-back pull request, and the manifest and
action-pin pull requests from `bump-action-pin.yml`. Their commits reach `main`
with the next promotion; see [Merge-back](release-process.md#merge-back) and
[Reaching `main` through `test`](release-process.md#reaching-main-through-test).
A test in `tests/ci/` fails if a workflow opens a pull request against another
base.

Dependabot security updates still open against `main`. Retarget those pull
requests to `test` so they can pass the merge-source guard on promotion.
Open dependency staging pull requests from `dep_test` into `test`.

### Promotion credit

The coverage gate asks the reviewer to read every changed hunk. A promotion is the sum
of pull requests that were each reviewed on their way into `test`, and one run cannot
read that sum again, so a large promotion ends `inconclusive`. `review.promotionCredit`
lets the gate count the reviews that already happened. It is **off by default**, and
only the target branch's configuration can turn it on:

```yaml
review:
  promotionCredit:
    enabled: true
    headBranches: [test]
    trustedCheckApps: [your-mergecraft-app]
```

Add this only after the Action image the workflow pins contains the feature. An older
image does not know the key, rejects the configuration, and fails every review.

It applies only when the pull request's head is a listed branch of the same
repository. mergeCraft then walks the first-parent history from the target branch to
the promotion head. A merge vouches for the files it changed when both hold:

- git rebuilds exactly the merge commit's tree from its two parents, so nothing was
  edited or resolved by hand in the merge;
- the newest `mergecraft-approval` check on the merged head, from a listed GitHub App,
  passed and is stamped for that branch. A merge of commits the target branch already
  has needs no check.

A file that any other commit touched (a direct push, a squash or rebase merge, a
resolved conflict, a merge with no passing approval) must still be read. `checkout_pr`
lists those files for the reviewer and asks it to spend the rest of the review on how
the separate changes interact. The status line shows both counts, for example
`Coverage: 12/984 hunks read, 972 credited from 14 reviewed pull request(s)`.

**What it does not do:** the review still runs and must submit a verdict, and a Critical
or Major finding still fails it. A run that read nothing gets no credit. When the history
or the checks cannot be read, the clone is shallow, the promotion has more than 200
merges, or content no review passed was later moved or deleted, nothing is credited and
the normal gate applies.

**What you accept by turning it on:** a file is trusted because an earlier review passed
it. A problem that exists only in the combination of two pull requests is found only if
the reviewer looks for it, not because the gate made it read both files. The
`github-actions` App is never accepted, because any workflow can publish checks as it.

## The `dep_test` staging branch

This repository stages dependency updates and mechanical refactors on a
long-lived `dep_test` branch, then promotes them to `main` together. The branch
gets CI but no mergeCraft review.

**A pull request into `dep_test`, or a push to it, runs:**

- `ci.yml`: every required `Verify (…)` job, with the same tiers as `main`
  ([CI tiers](ci-tiers.md)). A push publishes the `mergecraft-coverage-json`
  artifact that a later `dep_test` pull request's coverage-delta step uses as its
  baseline.
- `integration.yml` and `codeql.yml` (on pull requests and pushes), and
  `ci-matrix.yml` (on pull requests).
- Workflows with no branch filter, as for any base: `agents-sdk-smoke.yml`
  (when its paths change), and `bump-action-pin.yml` when a pull request is
  closed (its job is skipped unless the merged head branch is
  `chore/action-manifest-*`).

`dep_test` is listed by name in each of those trigger lists, not matched by a
pattern.

**The review workflow does not run.** `mergecraft.yml` is a
`pull_request_target` workflow, so it runs with repository secrets, and its
branch list leaves `dep_test` out on purpose. A pull request into `dep_test`
gets no `mergecraft review` and no `mergecraft-approval` check, and costs no
model call. A test in `tests/ci/` fails if any `pull_request_target` workflow's
branch list names `dep_test` or has a pattern that matches it.

Three `pull_request_target` workflows have no branch filter, so they also run
for `dep_test` pull requests. None of them checks out or runs pull-request
code:

| Workflow | When it runs | What it does for a `dep_test` pull request |
|---|---|---|
| `changelog-preview.yml` | opened, synchronized, edited, labelled | Posts a changelog preview comment and status. It receives no repository secrets and is not a required check |
| `auto-close-fixed-issues.yml` | on close | When the pull request is merged, it closes every issue its body references with a closing keyword (`Closes #N`, `Fixes #N`) and comments that the fix was merged into `dep_test`. This happens before the change reaches `main`, so leave closing keywords out of `dep_test` pull requests that should not close an issue yet |
| `findings-carryover.yml` | on close | Files an issue for each mergeCraft review finding the pull request left unresolved. A `dep_test` pull request is not reviewed, so it has no findings and the sweep files nothing |

**Promotion goes through `test`.** Only `test` can merge into `main`
([The `test` integration branch](#the-test-integration-branch)), so a
`dep_test` promotion is a pull request from `dep_test` into `test`, which gets
the mergeCraft review, and it reaches `main` with the next promotion of `test`.
What gates that one is `require-ci-on-main`: ten `Verify (…)` checks,
`mergecraft review` and `Merge source (test only)`, strict and without a bypass. `protect-main` requires a pull request and resolved review
threads; no approving review is required, and the admin role can still bypass
that requirement; see [What gates a merge](ci-tiers.md#what-gates-a-merge).

## Action pin and evidence artifacts

Pin `uses: alexhawat/mergeCraft@…` to a full commit SHA or a release tag
([distribution](distribution.md)). `uses:` accepts no expressions, so it cannot
read an `env:` value; write the literal ref on every step. If a workflow uses
the Action in several steps, you can record the canonical ref in a
workflow-level `env:` entry and have a CI check compare each literal `uses:`
against it.

After each review rung, the workflow persists the `evidence_packet` action output
to disk and uploads it as an artifact (`if: always()`):

```yaml
- name: Persist evidence packet
  if: always()
  env:
    PACKET: ${{ steps.mergecraft_codex.outputs.evidence_packet }}
  run: printf '%s' "$PACKET" > packet-codex.json

- uses: actions/upload-artifact@<full-sha>
  if: always()
  with:
    name: mergecraft-evidence-codex
    path: packet-codex.json
    retention-days: 30
    if-no-files-found: ignore
```

The `env:` indirection is mandatory — interpolating the packet directly into a
`run:` body puts it in the process table and re-renders it into the log. The
packet is also written to `$GITHUB_OUTPUT` by the Action and consumed in-process
for fallback routing; the artifact is what survives after the runner is recycled.

The review history index lives in the Actions cache, which `history-index.yml` updates
once a day, with read permissions only. When it is enabled, each run that uses it also
has a copy as the artifact `mergecraft-history-index.sqlite3`, kept for one day, to
carry it from the job that restores it to the job that needs it
([Review history](review-history.md#keeping-the-index-in-github-actions)).

With `review.precedent.mode: shadow` on the base, the `review` job also uploads
`mergecraft-precedent-shadow-<head sha>` and keeps it for 14 days. It lists earlier
findings like the published ones, for the operator only. No step reads it, and a failed
upload does not fail the job. A pull request from a fork gets none
([Precedent in shadow mode](review-history.md#precedent-in-shadow-mode)).

When you gate pin copies against each other, read the workflow side from the
**default branch** (`git show origin/main:.github/workflows/mergecraft.yml`), not
the working tree. Bump order is default branch first, local pin second.

Since [June 2026](https://github.blog/changelog/2026-06-18-safer-pull_request_target-defaults-for-github-actions-checkout/)
`actions/checkout` refuses to check out fork PR code under `pull_request_target`
unless you pass `allow-unsafe-pr-checkout` (v7 GA 2026-06-18, backported to all
supported majors 2026-07-20). mergeCraft's shipped workflows are unaffected —
they check out the default branch with no `ref:` and reach PR content through
`checkout_pr` and the API, never by executing PR-authored code with secrets in
scope.

Full rationale in the collapsible sections of
[documentation index](README.md).

### Approval

mergeCraft posts a COMMENT review plus the `mergecraft-approval` check when
`status_checks` is enabled; the check is the merge gate. A formal APPROVE needs both authority trust (`trust.selfReview: full`) and
`prApproveEnabled: true`. See [trust policy](trust-policy.md#approval-and-the-merge-gate)
and [App setup](authentication.md#reviewer-app-identity). How this
repository runs its own self-review is in
[`docs/self-review.md`](self-review.md).

GitHub refuses `APPROVE` and `REQUEST_CHANGES` from the account that opened the
pull request, which happens when the review is published with that person's
token. mergeCraft then posts the same review as a COMMENT. A refused change
request keeps its inline comments, its first line says that changes were
requested, and the `mergecraft-approval` check blocks exactly as it does for a
published `REQUEST_CHANGES`. A refused approval is posted as a comment and the
run does not pass. To publish the review event itself, publish with a reviewer
App or another account's token.

When a run passes and `mergecraft-approval` concludes `success`, mergeCraft
withdraws its own earlier change-request reviews on the pull request: each
review whose state is `CHANGES_REQUESTED`, whose body carries the mergeCraft
marker, and whose author is the same account that published this run's review
is dismissed with the message `mergeCraft: a later run on <short sha> passed;
this change request is withdrawn.` A human's review, a review from another
account, an approval or comment, and this run's own review are never dismissed.
If GitHub refuses a dismissal (`403` or `422`), the refusal is logged and
recorded in the run trajectory; the run's outcome and checks do not change.

## Ignoring paths

Two layers, and you usually want both. A workflow-level `paths-ignore` skips the
run when **every** changed file matches; the `ignore_paths` input trims a **mixed**
pull request, so the reviewer never reads eval data or changelogs it has no
opinion on. Changes to the [README example](../README.md#example-1--auto-review-every-pr):

```yaml
on:
  pull_request:
    types: [opened, ready_for_review, synchronize]
    # Skip the whole run when only these files change.
    paths-ignore:
      - "host/evals/**/*.jsonl"
      - "CHANGELOG.md"
# ...
      - uses: alexhawat/mergeCraft@ed2987f083efb4db735b19dc01755a67e61caa52 # v0.1.0a10
        with:
          # Leave these out of the diff the reviewer sees on a mixed PR.
          # Newline- or comma-separated globs; `**` crosses directories.
          ignore_paths: |
            host/evals/**/*.jsonl
            CHANGELOG.md
```

Ignored files appear under "Not reviewed (ignored by config)". With other files in
scope, review proceeds without the ignored files. When every file is ignored,
a change to a dependency lockfile raises a Major finding and fails
`mergecraft-approval` for human review. Other entirely ignored changes, including
changelog-only and minified-only changes, still skip review with neutral approval.

Defaults cover `CHANGELOG.md`, minified files and these dependency lockfiles at
any depth: `uv.lock`, `poetry.lock`, `Cargo.lock`, `yarn.lock`, `Gemfile.lock`,
`composer.lock`, `pnpm-lock.yaml`, `package-lock.json`, `Pipfile.lock` and `go.sum`.
Other names such as
`notes.lock` stay in scope. `review.ignorePaths` in `.mergecraft/config.yaml` adds
globs, and `review.ignorePathDefaults: false` reviews the defaults again. A
renamed file is ignored only when both its old and new names match. The
config is read from the base branch only, so a pull request cannot opt its own
files out of review. Instruction and skill files, a review skill's `references/`
files, agent configuration (`.claude/`, `.cursor/`, `.codex/` and the like) and
`.mergecraft/` are never ignored, whatever glob names them: a pull request that
changes one is always reviewed. If `mergecraft` or `mergecraft-approval` is a required check,
rely on `ignore_paths` alone: a run that `paths-ignore` skips never reports either check.

## GitHub merge queue

GitHub waits for required checks on the merge group's synthetic commit SHA. If
your branch rules require the `mergecraft-approval` check, add the
`merge_group` trigger with `types: [checks_requested]` and the queue Action
step in the existing `mergecraft` job from the [init workflow example](../examples/workflows/mergecraft.yml).
Use a mergeCraft Action commit that includes merge queue support for both the PR
review and queue steps. The older release pin shipped in the example does not
support this event. The `mergecraft` workflow job also runs on the queue
and fails if approval cannot be verified. The Action publishes the custom
`mergecraft-approval` check on the group SHA. A separate custom `mergecraft`
completion check or the hardened `mergeCraft review` job needs its own queue
reporting if required. [GitHub merge queue documentation](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue#triggering-merge-group-checks-with-github-actions).

Configure an operator-managed GitHub App to publish the PR review check. Use
its installation token as the mergeCraft `token` input in a trusted
`pull_request_target` workflow with `status_checks: enabled`, following the
checkout restrictions in the [hardened example](../examples/workflows/mergecraft-hardened.yml).
Put the PR review and queue steps in the same workflow file. When adapting
the init example to `pull_request_target`, update the job and PR step
conditions to match that event and use the hardened example's safe checkout.
This setup supports queues targeting the default branch, where both the
`pull_request_target` run SHA and workflow SHA match the PR base SHA.
Scope the App credential to a protected environment that only the trusted
workflow can access, or keep it in an external integration. A repository
secret would also be accessible to other workflows that can run on queued
changes. In the target branch's `.mergecraft/config.yaml`, allowlist the App
slug:

```yaml
review:
  mergeQueue:
    trustedCheckApps: [your-mergecraft-app]
```

Commit the workflow as a regular file on the target branch. The `.mergecraft`
tree must contain only regular files and directories; symlinks and submodules
cannot bind the effective policy to that tree. A PR review using
a `MERGECRAFT_CONFIG` override does not produce a merge queue review stamp.
Run a fresh review with the updated Action and configuration before enqueuing
the PR. The queue needs the latest successful approval to include mergeCraft's
review stamp for that PR, workflow, policy, and merge baseline. Queue approval
reuse is disabled when the allowlist is empty. A check from the shared
`github-actions` App is insufficient evidence of a trusted PR review.

On a queue event, the job runs only the queue Action step. The step uses the
GitHub API and needs no checkout or model credentials.
It reports `mergecraft-approval` on the group SHA only after checking the
approval and exact before-and-after Git entries (file modes and object IDs)
for each PR represented in that group. The queue must build on the current
target revision. If the target advances, GitHub needs to rebuild the group.
If the target or a preceding PR changes the same file and the resulting entries
differ from those reviewed, update the PR, run a fresh review, and requeue it.
Missing approval, changed policy, or an ambiguous merge group also blocks
the queue check.

The queue step's token must be able to publish the check under an issuer
accepted by the branch rule. The example uses `GITHUB_TOKEN`, which publishes
under GitHub Actions. If the rule requires your dedicated App issuer, supply
that App's token only from a workflow whose definition and credentials you
control independently of queued changes. Protect changes to workflow files
with independent review when relying on the shared GitHub Actions issuer.

## Manual review of a promotion in this repository

This repository's own `mergecraft.yml` can be started by hand on a branch with an
open pull request. Set `read_full_diff` to ask the reviewer to read the whole diff:

```bash
gh workflow run mergecraft.yml --ref test -f read_full_diff=true
```

The run uses the workflow and `.mergecraft/config.yaml` of the branch it is started
on, not those of `main`. Start it only on a branch whose changes are protected by
review, such as `test`: whoever can change the branch can change the gate. The
`mergecraft review` job passes only when the run's own evidence packet approves the
exact commit the run was started on. A custom `prompt` replaces the standard
instructions and is held to the same rule.

### Split review (experimental)

A split review cuts a pull request that no single run can finish into parts,
reviews each part in its own run, checks the connections between the parts in one
more run, and publishes one review. It is off by default (`off`) and experimental:
its [review quality](split-review-rollout.md) has not been measured yet.

The published Action, the CLI and the example workflows do not split a review.
The jobs that do are in this repository's own
[workflow](../.github/workflows/mergecraft.yml) and run `scripts/split_review.py`
from its source tree. In a repository without those jobs, every mode below is
accepted and changes nothing: a large pull request gets the ordinary review.

Where the jobs are present, set the mode on the branch that pull requests target.
The setting on the pull request's own branch is not read.

```yaml
review:
  splitReview:
    mode: manual
```

| Mode | What it does |
|------|--------------|
| `off` | Refuses split runs. |
| `manual` | Lets someone with write access start a split run with the `split_parts` input. Nothing splits on its own. |
| `shadow` | As `manual`, and records how a large pull request would be cut. The plan makes no model call and posts nothing. |
| `auto` | As `manual`, and splits large pull requests on its own once a reservation service and its key are configured. Without them the ordinary review runs. |

Each part and the final check is a paid review run. The sections below give the
[settings](#preparing-split-review-settings), the
[runs](#splitting-a-pull-request-no-single-review-can-finish) and the
[automatic route](#automatic-split-route-and-reservations).

### Preparing split review settings

The configuration loader accepts the following settings under `review`.
Upgrade the pinned reviewer image before adding the block to a repository.
Older images reject unknown review keys. The settings alone do not install
split jobs or start reviews.

```yaml
review:
  splitReview:
    mode: "off"
    threshold:
      hunks: 400
    maxParts: 20
    concurrency: 2
    maxRuns: 24
    carry: "off"
    sizing: .mergecraft/split-sizing.json
```

The example shows the defaults. The mode accepts `off`, `manual`, `shadow`
and `auto`. The carry policy accepts `off` or `unchangedFiles`. Quote `off`
for YAML readers that interpret it as a boolean. The sizing file must be
relative to the repository root. The threshold is 1–50,000 hunks, the part
limit is 2–20, concurrency is 1–20 and the per-head run budget is 1–41.
Setting `auto` enables the automatic split route described below; nothing runs
automatically unless the base policy also has a trusted reservation endpoint
configured.

### Splitting a pull request no single review can finish

The workflow reads `review.splitReview` from the pull request’s pinned base
commit. A missing policy or mode `"off"` rejects split dispatches and skips
split verdict reuse on promotions. Ordinary review still applies. To keep
manual splits available, install a compatible Action image and set
`mode: manual` on each target branch (including `main` for promotions)
before deploying this workflow. Set `carry: unchangedFiles` to allow
`split_carry`. After changing policy, start a new run against the updated base.

The modes `manual`, `shadow` and `auto` allow explicit requests. In `auto` an
eligible pull request can also take the automatic route below. Choose between
2 and `maxParts` parts for an explicit request. A `split_only` trial can never
approve, even when carry leaves only one part.

#### Automatic split route and reservations

With `review.splitReview.mode: auto` on the pull request's pinned base, the
trusted `pull_request_target` review job first decides whether to run an
automatic split, entirely from base-owned workflow and code and from the pinned
base policy, sizing table and ignore rules. The pull request head remains data.
A same-repository, non-fork pull request above `threshold.hunks`, with the
reviewer credential configured and an exact valid sizing row that yields a
plan fitting `maxParts`, `maxRuns` and `concurrency`, takes the split route
only after the review job has durably reserved its cost. A fork, missing
credential, missing row, below-threshold diff, infeasible budget, absent
endpoint or unavailable/uncertain reservation service selects the ordinary
single-review route before any split part starts. Nothing in the head-side
settings, diff content or reviewer output can change the route or widen its
requirements.

Reservation is opt-in and default off. Configure the repository variable
`MERGECRAFT_SPLIT_RESERVATION_URL` to a trusted HTTPS origin (443 only, no
userinfo, path, query or fragment), configure the repository secret
`MERGECRAFT_SPLIT_ADMISSIONS_KEY` with at least 32 characters, and optionally
`MERGECRAFT_SPLIT_RESERVATION_AUDIENCE` (default
`mergecraft-split-reservations`). A missing or short admissions key fails
closed to the ordinary review before any reservation is requested. The
repository ships a runnable reference service,
`scripts/split_reservation_service.py`, backed by SQLite transactions:

```bash
python scripts/split_reservation_service.py serve \
  --db /var/lib/mergecraft/split-reservations.sqlite3 \
  --repository alexhawat/mergeCraft \
  --audience mergecraft-split-reservations \
  --workflow-ref alexhawat/mergeCraft/.github/workflows/mergecraft.yml@refs/heads/main
```

No deployment is included. Only the existing review job's OIDC identity token
authenticates the plan reservation; the service verifies its RS256 signature
via GitHub's JWKS and requires the exact issuer, audience, repository, workflow
reference and `pull_request_target` event, and matches the token's run id and
attempt to the reservation request. Split worker and integration jobs do not
request OIDC and gain no permission or credential. The review job receives
limited single-use opaque admission bearer tokens tied to the reservation,
head, purpose, part and execution attempt; the service stores only their
hashes and accepts no OIDC or GitHub credentials on the begin, complete or
throttle endpoints. The admissions bundle is encrypted with Fernet from the
explicitly declared `cryptography` dependency under
`MERGECRAFT_SPLIT_ADMISSIONS_KEY` (a missing, short, malformed or tampered
bundle is refused) before it crosses the job-output boundary. Split jobs install
a trusted isolated interpreter under the runner home, outside the workspace and
`RUNNER_TEMP`, with that pinned dependency before the reviewer step runs; after
the reviewer starts they run only the staged trusted script through that
interpreter, with no new pip install or workspace code execution. The key and
plaintext tokens are scoped only to trusted host steps; they never enter logs,
artifacts, plan files, model environments or pull request content. An admission can admit exactly one
execution and complete only the reservation it was issued for; a stale, reused,
mismatched or unknown admission is refused. Completion claims always require
the matching admission token.

The plan is reserved atomically before any model call: the initial parts and
the integration run count immediately against the per-head ceiling, and a
second launch for the same head only fits when the remaining ceiling pays for
it. Ceilings persist across workflow attempts and reruns; a later launch cannot
raise the stored ceiling or concurrency. One retry admission is held per part,
usable at most once only when the first in-run attempt ended unfinished, a
retry fits the remaining ceiling and concurrency, and the part has not finished
with findings or an objection. The part job completes the first reservation,
then consumes the retry admission in the same workflow run attempt and runs
one bounded retry step. A part that recorded a change request, or a Critical or
Major finding or draft note, exits `check-part` successfully even when some of
its lines are unread, so the retry step cannot run and replace that record; the
unread lines still keep the combined review from approving. A new workflow attempt cannot
replay the plan's admissions; a full workflow rerun goes through the review
job again and must fit the remaining ceiling without resetting spend. Runner
loss or cancellation never releases spent budget; a lease left active keeps
the concurrency slot occupied, so remaining work waits safely or fails closed
instead of overrunning the ceiling. Automatic matrix concurrency starts at the
reserved limit and waits on the service lease if throttling lowers it mid-run.

Automatic work always uses the pull_request_target event head, never
`GITHUB_SHA` (which is the base/default-branch commit for that event): planning,
part checks, integration input and recording, verdict publication and the
approval gate all compare the same event head; manual `split_parts` dispatches
keep their own dispatch SHA. Integration payloads use the pull request number
from the automatic review output when no manual plan output exists. The verdict
job reports actual runs including an in-run retry and the reserved count in the
single published review, verifies the head again immediately before
publication (neutral when it moved), and keeps a missing or malformed
reservation state neutral. It reuses the existing approval route: the required
`mergecraft review` gate reads the split verdict outputs on both manual and
automatic split routes, with no new job permission or check-run publication by
the verdict job. Manual `split_parts` dispatches, `off`, `manual` and `shadow`
modes keep their existing routing: manual dispatches still use `split-plan`
and the manual approval-gate path, `off` still refuses explicit splits,
`shadow` remains planning-only, and forks still use the ordinary single
review.

With `review.splitReview.mode: shadow` on a pull request's pinned base, a
trusted same-repository pull request with more than `threshold.hunks` changed
hunks (the default is 400; 400 itself does not qualify) also gets a read-only
planning result and nothing else changes. The planner reads the base snapshot's
policy, ignore rules and `runBounds.maxDiffLines`, computes the authoritative
merge-base diff with the same ignore rules as the Action, and binds a versioned
result to the pull request, base and head commits, merge base, diff digest and
counts, resolved configuration, and reviewer binding. The binding records the
model, the harness resolved from the base model routing, the harness CLI version
and Action image digest resolved from the pinned `MERGECRAFT_ACTION_SHA` commit
that split parts run (never from a newer or older base tree), and the coverage
implementation. An unavailable or mismatched Action pin rejects the binding
rather than recording a guessed one.

The result lists candidate partitions for measurement at the allowed part
counts. They are not runnable plans. Every qualifying shadow plan also records the
deterministic crossing manifest and reports its import edge count and parsing cost
(files and bytes parsed) in the artifact and step summary; the import-edge rule is
always evaluated and never silently dropped. A runnable plan is recorded only when a
valid sizing row matches the exact reviewer binding and a fitting partition
plus the reserved integration run fits within `review.splitReview.maxRuns`;
without a valid row there is no runnable plan. Predicted part count, completion
rate and cost in USD carry units and provenance; missing or invalid measurements
are recorded as explicit unknown values with the reason, with no invented
prediction.

For a trusted same-repository pull request, the existing review job records the
plan and the operator reads a step summary plus a head-bound artifact named
`mergecraft-split-shadow-plan-<head-sha>` (retained for 14 days). The summary
separates **Observed** fields (changed hunks against the threshold, added lines,
diff digest and ignored paths) from **Predicted** fields (part count, completion
rate and cost with units and provenance), lists candidate partitions as
measurement only, and shows the runnable plan or why there is none. Both the
summary and artifact hold planning metadata only: no secret, raw diff text or
model output. Shadow planning makes no model call, posts no review and adds no
check; forks, manual dispatches, manual split runs and image-only review routes
behave as before.

Setup, planning or artifact-upload failures are reported as warnings in the job
log and step summary without changing the existing review, check or approval
verdict. Rerun the workflow after correcting the base configuration, the review
policy or the Actions artifact permission. A denied upload leaves the summary
but no artifact; a new head is a new plan.

#### Measured part sizing

`scripts/measure_split_sizing.py` reduces recorded split-review part results
into the committed sizing table named by `review.splitReview.sizing`
(`.mergecraft/split-sizing.json` by default). It is deterministic and offline:
it never calls a model or the network, and shadow estimates or candidate plans
alone supply no observations. Only recorded part evidence counts.

Each part is judged from its evidence packet. A complete read plus a terminal
verdict counts as completed, including an objection such as `request_changes`
or a blocking finding. An unfinished review counts against completion. Attempts
are deduplicated by their evidence identity; a conflicting copy of the same
identity is rejected rather than merged. Superseded runs, infrastructure
outcomes such as a provider outage, and historical fallback or advisory runs are
excluded and counted separately.

Eligible parts are grouped by the exact reviewer identity: model id, harness
and version, Action image digest and coverage implementation id. For each
candidate changed-hunk and diff-line limit the reducer uses all eligible parts
within both bounds. A row is written only when at least 200 parts match the
bounds and the one-sided 95% Wilson score lower confidence bound of their
completion rate is at least 0.90. The row records the largest qualifying pair
of bounds, the sample size, completed count, lower bound, method and
measurement date. No row is invented for a reviewer without enough evidence.

The committed table is read from the pull request's pinned base commit, never
from the pull request head. A row is used only when the model id, harness and
version, Action image digest and coverage implementation all match the
reviewer binding exactly. The planner tries part counts from 2 through
`maxParts` against the actual largest changed-hunk and diff-line ranges of each
candidate cut and reserves one additional integration run inside `maxRuns`; the
first feasible count wins. If no row matches, the table or row is malformed, or
no cut fits within `maxParts` and `maxRuns`, the shadow result records an
explicit no-plan reason and there is no runnable plan. The ordinary single
review path is unchanged.

When no observed cohort qualifies, `.mergecraft/split-sizing.json` ships as a
valid table with an empty `rows` list; synthetic fixture rows never enter the
committed file. To regenerate a measured row after collecting recorded part
evidence, run the offline reducer with the measurement date and write the
table:

```bash
python scripts/measure_split_sizing.py \
  --input <recorded-evidence-input.json> \
  --out .mergecraft/split-sizing.json \
  --date YYYY-MM-DD
```

Commit the regenerated table to the base branch. A changed binding — a
different model id, harness or harness version, Action image digest or coverage
implementation — requires recalibration for that exact binding: existing rows
do not apply and the reducer must observe at least 200 eligible parts for the
new binding before a row is written. To recover from a missing, stale or
malformed table, read the explicit reason in the shadow plan summary, restore
or regenerate the table at the pinned base and rerun the workflow; until then
there is no runnable plan and ordinary review still runs.

A promotion with more than about a thousand changed hunks can exhaust every reviewer
before it has been read once. Set `split_parts` to review it in parts:

```bash
gh workflow run mergecraft.yml --ref test -f split_parts=12
```

The run cuts the reviewer's diff into at most that many consecutive line ranges and
starts one review per range, four at a time, with the OpenCode Go reviewer. It replaces the usual
reviewers for that run. A file's diff section stays in one part when it fits the part size;
larger files are cut only between hunks, never inside a hunk. Deletion-only and mixed hunks
stay whole with their coverage rows, so every hunk has exactly one owner. The planner checks
the union and pairwise disjointness of the part ranges against the filtered diff, including
renamed files and files removed by `review.ignorePaths`, and refuses a plan that leaves a
changed hunk unowned or owned twice. When a single hunk exceeds a configured part size limit
(`max_part_diff_lines`) it cannot be split, so the planner reports no safe plan instead of
making a part over the limit.

Each plan also carries a deterministic crossing manifest. It parses the base and head
trees as data and never imports or executes the reviewed code. Required edges connect
changed test files to the changed source files they name by path convention, changed
Python modules to changed modules that import them (including imports present only in
the base tree), changed settings models under `src/mergecraft/config/` to changed files
that name a renamed or removed field, and changed workflow or `action.yml` inputs to
changed files that name them. Every edge names its stable owner pair, both endpoints
and the question to answer. A file type the planner cannot analyse is recorded with
`edges: unknown` for the integration run to review against the rest; unknown alone
never blocks a plan. Changed public symbols whose callers are unchanged are listed so
the integration run checks those callers. A part may raise further questions as
findings: they are recorded separately as additional questions and can never remove a
required edge. To recover from an invalid base config, an over-large hunk or a missing
sizing row, correct the base policy or limits, or let the pull request take the ordinary
single-review route; unsupported files stay marked unknown until the integration run
reviews them. `mergecraft review` passes only when all of these hold:

- every part approved, with no Critical or Major finding;
- every part reviewed the commit the run was started on, and the same diff;
- every part read all the changed lines it was given;
- no changed line is listed as unread by every part;
- the integration evidence is present, matches the request, head, manifest and pull
  request, and answers every required edge, unchanged consumer and unknown file with
  `ok` or a non-blocking typed finding, never `cannot_tell`;
- the integration run did not request changes or report a Critical or Major problem.

The parts' reviews do not finish a large change alone: one further read-only
integration run follows them. Its prompt receives the trusted manifest, every part's
findings, the required edges, each unchanged consumer and each unknown file as a
request bound to the pull request, head commit and manifest digest. It is asked to
use Plan mode with source access and return one structured answer through
`set_output` without submitting or publishing a review; it runs with a read-only
token and disabled status checks, so it cannot post a review or check. The Action's
evidence packet must also be present and agree with the request: a matching change
id and reviewed head, a neutral decision, no terminal review verdict, no draft notes
and a successful `set_output` call. The integration run answers every required edge
with `ok`, `problem` (with a typed Critical, Major, Minor or Trivial finding) or
`cannot_tell`. It performs the same check for every unchanged consumer and every
file marked `edges: unknown`. Answers keyed to another manifest, head or pull request,
duplicates, malformed or foreign answers, a stale or partial packet, a monitoring
failure fallback, or an unanswered check leave the combined verdict `neutral`; they
never approve. A `problem` at Critical or Major severity or a `request_changes`
integration verdict is an objection and fails the combined verdict; a Minor or
Trivial problem is kept as a non-blocking finding. Integration reads never count
toward a part's coverage, and the integration run cannot reverse a part objection or
fill a part's read gap.

The integration run is reserved before the parts start: `review.splitReview.maxRuns`
must fit the requested parts plus that one integration run, or the split is refused.
On the automatic route the reservation service atomically enforces that ceiling,
concurrency and retry allowance as described above. A `split_only` trial skips the
integration run and can never approve. The combined
verdict is also `neutral` whenever the current integration job is missing, skipped,
cancelled or failed, even if an older artifact for the same head and manifest is
present; only the current job's `success` together with matching, complete evidence
can approve.

To recover from an incomplete split verdict, read the step summary's unresolved
checks and the reasons printed with the verdict. A part that failed or left lines unread
gets one bounded in-run retry on the automatic route through its single-use retry
admission when the remaining ceiling and concurrency allow it; if it is still
unfinished or the retry admission is exhausted, stale or refused, the run fails closed.
Do not retry a completed part or its findings. A full new workflow run is required after
a stale/failed automatic attempt; it reserves a fresh attempt within the same per-head
ceiling rather than resetting spend. On a provider rate-limit response the automatic
route lowers the effective concurrency for the rest of the head's run instead of
oversubscribing, and waiting parts continue safely when a lease frees. A missing, failed,
stale, malformed, contradictory or `cannot_tell`
integration result is never approval: correct the cause (including a missing provider
credential or an over-large request) and start a new run. A moved pull request head or a
push to the branch also needs a new run. Do not approve around an unresolved check.

The pull request gets one review. The parts and the integration run post nothing:
their token cannot write to pull requests. When every part and the required
integration evidence are complete, the run merges findings, drops duplicates while
keeping every blocker, and publishes a single comment review. The review lists each
part's coverage, the analyzers that did not finish, what was carried over, every required edge with its answer, the
unresolved checks, the run count against the ceiling and the recorded cost when
known; reviewer findings on a changed line get inline comments and the rest appear
in its body. If a part or the integration run objected, that review says so and the
check fails.

A part that did not finish reading its lines fails the run, and nothing is published yet.
`gh run rerun <run-id> --failed` repeats those parts, then runs the integration step and
publishes the review. A missing, failed, stale or incomplete integration result is never
approval: start a new run after correcting the cause. A push to the branch makes the
result worthless, so start a new run.

The parts are planned with the `review.ignorePaths` of the pull request's base, the same
rule the Action uses, so a pull request cannot hide its own files from the review.

Everything in such a run comes from the branch it was started on, including the workflow
file. That gives nobody new power: starting it needs write access to the repository, and
pull request events never start one.

A diff longer than `runBounds.maxDiffLines` (50,000 lines by default) stops the run before
any review starts: the Action leaves whole files out of such a diff, so no part could read
them. Raise the limit or promote less at once.

Add `-f split_only=3` to run part 3 alone as a trial before paying for all of them. Its
job shows whether a part can finish; `mergecraft review` stays red, because the other
parts are missing.

Each reviewer sees one part of the diff. It can open any file, but no reviewer reads
the whole change, so a problem that only shows when two distant parts are compared can
be missed. Use it for promotions of changes that were each reviewed on the way in, not
as a replacement for a normal review of a large new change.

#### Counting a split review for the required check

GitHub does not count the checks of a run started by hand for a pull request. The
automatic review of the promotion also stays red, because it cannot finish the diff. Once
the split review has passed, re-run the failed `mergecraft review` job of the automatic
run. It passes when all of these hold:

- the pull request merges this repository's `test` into `main`;
- the automatic review ended without a verdict or with a neutral one. If it requested
  changes, the split review does not overrule it;
- the newest split review of exactly this head approved.

Only `test` is believed: a manual run uses the workflow file of its own branch, and
`test` takes changes only through reviewed pull requests. The rule is read from `main`.

#### Keeping earlier approvals

By default every run reads the whole diff again, also after a small fix. To review only
what is new, name an earlier split run of the same pull request:

```bash
gh workflow run mergecraft.yml --ref test -f split_parts=20 -f split_carry=<run-id>
```

The earlier run may have failed, but it must have ended. A file keeps its approval only
when all of these hold:

- its whole section of the diff is the same as in the earlier run;
- every line of that section was in a part that finished and approved;
- no part of the earlier run reported a Critical or Major finding against it;
- no required crossing edge connects it to a file that changed in the new run.

A file whose required crossing edge reaches a changed neighbor is reviewed again rather
than reused: the new plan rebuilds part ownership for the changed and invalidated files
and the integration run answers the new manifest. Every other file is reviewed again,
in fewer parts of about the same size. The published review says how many files kept an
approval, from which run and commit, and repeats the minor findings made there. A later
run can name this run in turn.

This is a trade: an approved file gets no second look, even when a change in another file
affects it. Leave `split_carry` empty for a full review. Run records are kept for 14 days.

## Drafts and automatic review frequency

The workflow generated by `mergecraft init` sends `opened`, `synchronize`, and
`ready_for_review` events to the Action. On `pull_request` its checkout step
checks out the pull request's base commit (`ref: ${{ github.event.pull_request.base.sha }}`)
rather than the merge commit, so no file of the pull request — including its
`CLAUDE.md`, `AGENTS.md` or `.claude/settings.json` — is on disk when the
reviewer CLI starts; `workflow_dispatch` keeps the default checkout. By default,
the Action skips drafts, reports neutral checks when status checks are enabled,
and reviews a PR when it becomes ready. Ready PRs receive a review on every push
by default.

Configure the policy in the base branch's `.mergecraft/config.yaml`:

```yaml
review:
  drafts: skip
  triggers:
    frequency: everyPush
```

- `review.drafts` accepts `skip`, `lite`, and `full`. Lite uses the capped
  `review.fastPath.lite` provider configuration and never grants approval.
  Enable and configure that provider to run lite on drafts. If the diff or
  capped call is unavailable, the Action skips the draft without escalating.
  A draft lite run does not skip policy: before anything else, the
  repository's policy rules are evaluated on the complete changed-path list,
  read for the event's head and base commits. A blocking rule fails
  `mergecraft-approval` and the `mergecraft` check, also when the draft then
  stops (lite disabled or without a model, a moved revision, an unavailable
  diff or capped call). When policy cannot be evaluated (a listing that cannot
  be pinned or is truncated, a head that moved, an evaluation error), the
  draft is skipped without the capped call and stays inconclusive.
  The draft run fetches nothing: the normal review fetches the base commit
  during its own checkout, which a draft lite run does not do. So on a
  `pull_request` workflow whose checkout does not hold the base commit (the
  default `actions/checkout` depth of 1), every draft lite run is skipped as
  inconclusive, even in a repository without a policy file: without the base
  commit the run cannot tell that no policy applies. Use `fetch-depth: 0` on
  that checkout, or `pull_request_target`, whose base-side policy snapshot
  needs no base commit.
- `review.triggers.frequency` accepts `everyPush`, `oncePerPr`, and
  `onRequest`. With `oncePerPr`, a push is skipped only after a verified
  mergeCraft review has completed. Formal approvals and requests for changes
  count as completed. Reviews posted as comments require a successful
  deterministic run record. Opening, reopening, and marking the PR ready
  still trigger a review if the workflow sends those events. Missing or
  unverifiable review history allows a review.
  `onRequest` suppresses automatic PR reviews, including ready events.
- Whatever the frequency, a run on a head SHA whose newest verified mergeCraft
  review requested changes does not review it again. It links that review and
  reports a failing `mergecraft-approval` check, so a re-run cannot clear or hide
  the request. A head whose newest review passed is reviewed again: carrying a
  pass over needs the proof `review.fastPath.reapproval` checks
  ([review checks](REVIEW-CHECKS.md)). Push a commit or use an
  authorized manual dispatch to get a new review of a blocked head.

The Action reads these settings from the base checkout for
`pull_request_target` and the pinned base commit for `pull_request`. If it
cannot read the base settings, it uses the defaults. Authorized manual
dispatches and comment requests follow their existing authorization and
bypass automatic draft and frequency policy. Comment triggers remain opt-in.

Policy applies when the workflow invokes the Action. The hardened example
filters drafts before invoking it. To use lite or full draft reviews with
that workflow, adjust its draft filter. An explicit policy skip records a
neutral evidence packet for the event's head and an attributable check. The
hardened workflow gate reports that result as not reviewed and leaves approval
to a human. An unavailable lite review remains inconclusive and does not
qualify for the policy skip exception.

## Repository instruction files

mergeCraft reads the repository's own guidance into the review prompt:
`AGENTS.md`, `CLAUDE.md`, `GEMINI.md` and `SKILL.md` files, Copilot
instructions, Cursor and Windsurf rules, and the repository-root names listed in
`review.instructionExtraFilenames`. A file in a subdirectory
(`services/api/AGENTS.md`) is read too.

Only guidance the repository wrote for itself is read. The walk skips:

- hidden directories other than `.github`, `.cursor` and `.windsurf`;
- dependency, vendored, environment and build-output directories, such as
  `node_modules`, `vendor`, `third_party`, `external`, `deps`, `venv`, `env`,
  `dist`, `build`, `out` and `generated`, under any spelling of the name (case,
  `_`, `-` and `.` do not count);
- `fixtures`, `examples`, `samples` and `templates` directories, whose files
  are specimens rather than guidance for this repository;
- everything below a test tree's own directory: `tests/AGENTS.md` is read,
  `tests/unit/AGENTS.md` is not;
- nested repositories and submodules (a directory holding `.git`) and nested
  environments (`pyvenv.cfg` or `conda-meta`), whatever they are called.

A symbolic link is read only when it ends at an instruction file the walk reads
under that file's own path, so `CLAUDE.md -> AGENTS.md` works and a link to any
other file does not. To give guidance for a path the walk skips, move the file
to a directory it reads or use `review.pathInstructions` below.

A change to any of these files gets the full review. `review.fastPath` never
gives it a `skip` or `lite` tier, an ignore glob never removes it from the
reviewer's diff, and `review.fastPath.reapproval` never carries a pass over
it. The same holds for a review skill's `references/` files, agent
configuration and `.mergecraft/`.

## Path-scoped review instructions

On a pull request, mergeCraft prioritizes discovered guidance from the changed
files' nearest ancestor directories when filling the instruction bundle. Review
skills and their references retain first priority. When changed paths are
unavailable, discovery keeps its default order.

Add a `review.pathInstructions` entry to provide guidance for changes that
match a repository-relative glob. A rule is included only when a changed path
matches. The prompt labels the glob so the reviewer can apply the guidance to
the matching paths.

```yaml
review:
  pathInstructions:
    - glob: "packages/payments/**/*.py"
      text: Check that changes to payment retries preserve idempotency.
```

Action reviews load these rules from the PR's base configuration. A local
`mergecraft review` uses the local configuration and paths from the materialized
diff. Configured rules share the instruction bundle byte cap with discovered
files and use the same trust-tier handling.

## Fix hand-off

mergeCraft reviews code; a separate coding agent applies fixes. The Action's
`fix_brief` output provides a versioned JSON snapshot of the reviewed commit and
eligible findings. Deferred findings stay explicitly non-blocking. The brief
excludes run-health observations and Trivial-severity findings. It is a set of hypotheses to
verify against current code, not permission to run commands, edit every named
path, or apply suggested patches blindly.

Use a mergeCraft Action and CLI commit containing this feature. Older release
pins do not emit `fix_brief` or provide `findings brief`; the existing example
review pins are unchanged. Save the `fix_brief` output as a JSON file in a
consumer workflow step, or use the adjacent brief file from a local Action run.
Only transfer that file, not the whole evidence directory or private judge
transcripts. The compact Action output is limited to 48 KiB; larger complete briefs remain
in the adjacent `<packet stem>-fix-brief.json` file (up to 8 MiB). Empty output
can therefore mean either no usable brief or a brief too large for step output.
Findings are never truncated to fit.

### Validate and read a brief

In the checkout where you intend to make the fix, validate the selected brief
against the repository, PR, and current commit before giving it to an agent:

```bash
# experimental command
mergecraft findings brief fix-brief.json --format json \
  --expect-change-id owner/repo#42 --expect-head "$(git rev-parse HEAD)"
mergecraft findings brief fix-brief.json --format markdown \
  --expect-change-id owner/repo#42 --expect-head "$(git rev-parse HEAD)" > fix-brief.md
mergecraft findings brief-schema > fix-brief.schema.json
```

Validation checks the schema and supplied identifiers. It does not authenticate
who wrote the JSON or establish that a finding is correct. Select a brief from
a review you trust; re-review after the PR changes. A matching commit does not
account for uncommitted edits, so use a clean worktree and inspect the changes
made by the coding agent before committing or pushing. Finding paths are display
data; keep the agent's file access and edits inside the intended worktree.

For the existing [OpenCode integration](opencode.md#agents), open the intended
checkout in OpenCode and run:

```text
/mergecraft/apply-findings Read fix-brief.md. Verify each finding against current code, fix only still-valid issues, keep deferred findings non-blocking, and validate. Do not commit or push.
```

The external `mergecraft/fixer` owns edits and re-review. You can instead attach
the same brief to your own coding agent with that instruction. Neither exporting
nor validating a brief invokes a model or writes to the reviewed repository.

### Optional workflow

Copy [`examples/workflows/mergecraft-fix.yml`](../examples/workflows/mergecraft-fix.yml)
to `.github/workflows/mergecraft-fix.yml` in the consumer repository. This is a
separate, manually dispatched workflow; `mergecraft init` does not install it.
Set the repository variable `MERGECRAFT_FIX_CLI_SHA` to a reviewed, full mergeCraft
commit SHA containing this feature. The workflow installs that exact CLI commit
without checking out PR code.

Select **mergeCraft fix handoff** in Actions, run it from the default branch,
and enter the PR number and the JSON from `fix_brief`. From the CLI, use:

```bash
gh workflow run mergecraft-fix.yml --repo owner/repo --ref main \
  -f pr-number=42 -F fix-brief=@fix-brief.json
```

Use your repository's default branch in place of `main`. The workflow requires an
open PR, checks the brief against its current head and repository, and uploads
only validated `fix-brief.json` in the `mergecraft-fix-brief` artifact. It has
read-only PR access, no model credentials, and no commit, push, or merge step.
The artifact is retained for one day. Download it from that specific run and
follow the local agent hand-off above.

The dispatch form is for small briefs within GitHub's input-size limit. Use the
local file path for larger briefs. The workflow checks identifiers but cannot
authenticate pasted JSON; the maintainer selecting the source review remains
responsible for that choice. It prepares a hand-off, not an unattended fix.

## Learn from review feedback

A full GitHub Actions review targeting the default branch looks for recurring
feedback on mergeCraft inline findings. It reads the current PR and recent open,
closed, and merged PRs targeting the same branch, up to 12 PRs in total. The
review needs an attributable publisher, such as a dedicated reviewer App or a
PAT identity. For an App whose installation token cannot identify its publisher,
set
`MERGECRAFT_REVIEWER_BOT_LOGIN` to the App's `<slug>[bot]` login in the trusted
workflow. The shared `github-actions[bot]` identity cannot establish authorship.
Feedback lookups are time-bounded and the review can proceed without them.

To dismiss a finding with a reason, start a reply on its inline thread with
`@mergecraft dismiss by_design`. The supported reason codes are `false_positive`,
`wont_fix`, `by_design`, `duplicate`, `out_of_scope`, `accepted_risk`, and
`superseded`. A dismissal reply must come from an `OWNER`, `MEMBER`, or
`COLLABORATOR` with current repository write access. A thumbs-down on the root
comment or a resolved thread also supplies evidence if GitHub identifies the
actor as a user with write access. These observations say the user reacted or
closed the thread. Whether the finding was valid or fixed still needs review.

The **Review feedback proposals** section of the Actions job summary contains
copyable JSON. Two different PRs must supply the same reason for the same
fingerprint and exact file path. Repeated runs, comments, or findings on one PR
count once. For a thread with multiple types of feedback, a reason-coded
dismissal takes precedence over a resolution, which takes precedence over a
reaction. Conflicting reasons for the same finding on one PR leave that PR out.
GitHub threads retain the evidence across runs. The report names the examined
and incomplete PRs and indicates when the history or proposal list was capped.
`complete` means the bounded scan finished. It is scoped to that scan window.

To approve a proposal, a maintainer should open each source discussion using
`/pull/<pull>#discussion_r<comment>` in the repository, check that the pattern
recurs, and copy the selected item from `staged` into `entries` in
`.mergecraft/approved-feedback.json`. Add `guidance` in your own words. Keep the
proposal's ID, exact path, fingerprint, reason, and evidence unchanged. The ID
binds the repository, fingerprint, exact path, and reason.

```json
{
  "version": 1,
  "repository": "owner/repo",
  "entries": []
}
```

Merge the approval file into the default branch through your maintainer review
process. It must be a regular UTF-8 JSON file up to 32 KiB with at most 32
entries. Each entry needs guidance of 1–500 characters and at least two different
source PRs. On subsequent runs, mergeCraft reads approval only from the verified
PR base commit on that branch. It shares the guidance as advisory context when
its exact path appears in the current change. The reviewer still verifies the
current diff, and the usual evidence and verdict rules apply. Proposals and
reply text do not enter the review prompt. `autopromoteLearnings` has no effect
on review feedback approval. Remove the entry from the default branch to revoke it.
