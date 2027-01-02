# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Maintainers can inventory remote branches with `scripts/branch_hygiene_report.py` and explicitly opt into guarded cleanup batches.
- The `get-installation-token` action accepts a GitHub App client ID for keyless OIDC as an alternative to PEM authentication (#1815).
- Maintainers can compare per-model Jev confidence floors on held-out human labels with the offline [calibration tool](docs/jev-gate-patterns.md#offline-calibration-protocol) (#1645, #736).

### Changed

- Direct access to enterprise submodules now loads them on demand, and `dir(mergecraft.enterprise)` lists all six exports before first use.

### Fixed

- Hardened workflows can fetch missing base refs in private repositories without saving credentials. Quickstart smoke checks now validate public and private scratch targets and report skipped live checks (#2050, #1336).
- Trusted Action reviews that exhaust a hard budget can publish validated findings from lines already read. The run remains inconclusive and cannot approve.

## 0.1.0a10
### Removed

- Removed the `traces` command; read local JSONL trace files directly under `MERGECRAFT_TRACE_DIR`.
- Removed the `cache` command; the run cache still obeys `MERGECRAFT_CACHE_DIR` and its byte ceiling.
- Removed the `plan` command; use `mergecraft review --dry-run` to preview the prompt, analyzers, and token estimate.
- Removed the `describe` command; use `mergecraft review` for the review output.
- Removed the `explain` command; read the finding's evidence packet or use the public MCP `explain_finding` tool.
- Removed the `analyzers` command; analyzers run inside `mergecraft review` and the catalog is in `docs/ANALYZERS.md`.
- Removed the `support-bundle` command; the enterprise audit log it exported is no longer written.
- Removed the enterprise audit log writer, its module and the `MERGECRAFT_AUDIT_ROOT` setting. mergeCraft no longer writes `.mergecraft/audit.jsonl`, and the documentation no longer promises one. `mergecraft init` still ignores the legacy path so existing files are never touched.
- Removed the `trust` command; edit `trust.agentSandbox` and `trust.selfReview` in `.mergecraft/config.yaml`.
- Removed the `policy` command; review enforces `.mergecraft/policy/rules.yaml` and its rules are edited directly.
- Removed the `lens` command; the bundled lens registry serves `mergecraft review` and is documented with the review lenses.
- Removed the `jev` command; configure `jev.enabled`, `jev.packs`, and `jev.thresholds` in `.mergecraft/config.yaml`.
- Removed the `profile` command; named profile bundles remain available on the `mcp` command.
- Removed the `learnings` command; edit `.mergecraft/learnings.md` directly.
- Removed the `memory` command; edit `.mergecraft/learnings.md` directly (or through the `friend` editor).
- Removed the `run` command; inspect stored review artifacts and JSONL traces directly.
- Removed the `replay` command; use `mergecraft eval replay` for eval cases and read stored review artifacts directly.
- Removed the `evidence` command; inspect the evidence packet written to the review artifacts.
- Removed the `report` command; read the evidence packet JSON files directly.
- Removed the `context` command; review still retrieves repository context and records it in the evidence packet.
- Removed the `requirements` command; requirements are ingested during `mergecraft review`.
- Removed the `xrepo` command; linked-repo review runs inside `mergecraft review` from `.mergecraft/linked-repos.yaml`.
- Removed the `audit` command; the enterprise audit log is no longer written.
- Removed the `ask` command; use the read tools during `mergecraft review`.
- Removed the `capabilities` command; read `docs/mcp-tools.md` or call the public MCP `get_capabilities` tool.
- Removed the `health` command; use `mergecraft doctor` for diagnostics.
- Removed the `watch` command; no replacement is provided.
- Removed the `verify-behavior` command and its `--verification-report` offline review option; no replacement is provided. A `verifyBehavior` setting left in `.mergecraft/config.yaml` is ignored with a warning.
- Removed the `diff-review` alias; use `mergecraft review`.
- Removed the `mergecraft.yes` package with the `watch` command.
- Removed the `mergecraft.browser` package with the `verify-behavior` command.
- Removed the `mergecraft.verify` package with the `verify-behavior` command and the offline review verification-report integration.
- Removed the `mergecraft.harbor` package with the `harbor` extra and the `make bench-review` target.
- The pre-cut command and package code is archived privately in `alexhawat/mergeCraft-archive` (tag `pre-cli-cut-2026-12-18`, commit `400c3338`) for later import.

### Security

- The MCP `git` tool forwards `-C`, `--git-dir` and `--work-tree` as resolved paths of a
  registered checkout, refuses one given without a value, and checks before each spawn that the
  subcommand git runs is the requested one.
- MCP git spawns override diff and merge driver programs named in a repository's own config (and
  filter drivers in local review), and refuse remote subcommands when the repository names its
  own transfer program. The hosted Action keeps its existing filter behavior.
- `git ls-remote` through the MCP tool always names its repository: `origin` when none is given,
  and an absolute path when used with `-C`, `--git-dir` or `--work-tree`.
- The shared credential-path denylist covers the config files of every git directory, including
  submodule and worktree git directories, and credential store files. `upload_file` resolves a
  relative path against the checkout and reads the file it checked. The shell credential-path
  check expands braces, known variables and unspaced redirections, reads continued lines,
  comments and escaped spaces as the shell does, and refuses content-reading
  commands given a git directory.
- Finding ledger rows are read only from a review's ledger block, and only when `recorded_at` is
  in the `YYYY-MM-DDTHH:MM:SSZ` form the writer emits; rows are ordered by that instant. A body
  is cleared of ledger rows, row prefixes and the omission note in one bounded pass before the
  block is appended, as are the run record and the progress text merged into the progress
  comment. A row is written only for a lowercase-hex fingerprint and a known state, and the block
  is rebuilt after an inline comment is demoted into the review body.
- The Gemini run `settings.json` references the MCP bearer by environment variable name and is
  created owner-only. One shared list names the private run directories (each harness's config,
  login and session directory, and the git credential helper directory); the OpenCode, Claude and
  Codex review rules deny all of them, including a relocated Codex home. The refreshed Codex login
  export, `config.toml` and instructions file are created as fresh owner-only files.
- On the untrusted tier, analyzer selection and settings (`analyzers.*`, including the pattern
  backend and the ast-grep opt-in) come from pinned settings, the base revision or built-in
  defaults, and a change to `.mergecraft/config.yaml` or `.mergecraft/config.local.yaml` is
  reported as `scanner-config-changed`. osv-scanner and trivy compare each manifest with its copy
  in the pull-request base the event names; companion base files count only where git names no
  base revision, and never on the untrusted tier. Impact extraction pins ast-grep's root config, and an untrusted run with no pinned learnings copy reads the
  withdrawn-findings list from the base revision.
- Tool span payload bodies are kept only when the run's review context reports the trusted tier;
  spans closed without a review context are reduced to size and hash, and the MCP server thread
  runs in a copy of the context that started it. A remote sink built without a bound review
  context ignores `endpoint`, `tokenRef` and otel `region` from repository config;
  operator-supplied endpoints are kept.
- On non-trusted runs, enterprise telemetry, the residency allow-list and retention are resolved
  from the pull-request base of the bound event or, for Action events without one, from the
  commit the workflow ran from. When no operator-side config can be established, remote telemetry
  is off; this includes a local review of an untrusted clone.
- Instruction discovery decides its scope by rule: hidden directories other than `.github`,
  `.cursor` and `.windsurf`, dependency, vendored, environment and build-output directories
  (matched without regard to case or separators), fixture, example, sample and template trees,
  nested repositories and environments, and anything below a test tree's own directory are not
  read. An instruction file reached through a symbolic link is read only when the link ends at a
  file mergeCraft would read as an instruction file under its own path, and a review skill's
  linked reference must end inside that skill's `references/` directory. **Fix:** move an
  instruction file that lived in a skipped directory to a path the walk reads, point a link at an
  instruction file in scope, or use `review.pathInstructions`.
- Instruction and skill files, a review skill's `references/` files, agent configuration and
  `.mergecraft/` are never given a `skip` or `lite` review by `review.fastPath`, are never carried
  over by re-approval, and are never removed from the reviewer's diff by ignore globs.
  Re-approval honours `review.instructionExtraFilenames`.

### Breaking Changes

#### CLI

- Remove the last unsupported commands (part 6 of 6) by @alexhawat with @claude in [#1830](https://github.com/alexhawat/mergeCraft/pull/1830)
- Remove the remaining unsupported commands (part 5 of 6) by @alexhawat with @claude in [#1827](https://github.com/alexhawat/mergeCraft/pull/1827)
- Remove the first nine commands outside the supported surface (cut, part 4/6) by @alexhawat with @claude in [#1823](https://github.com/alexhawat/mergeCraft/pull/1823)

### Added

#### CI

- Count a split review for the promotion check by @alexhawat with @claude in [#1813](https://github.com/alexhawat/mergeCraft/pull/1813)
- Keep split review approvals of unchanged files by @alexhawat with @claude in [#1812](https://github.com/alexhawat/mergeCraft/pull/1812)

#### Evals

- Disclose operator custody of a campaign by @alexhawat with @claude in [#2158](https://github.com/alexhawat/mergeCraft/pull/2158)
- Check history retrieval labels through HITL by @alexhawat with @claude in [#2109](https://github.com/alexhawat/mergeCraft/pull/2109)
- Measure how well review history search finds records by @alexhawat with @claude in [#2107](https://github.com/alexhawat/mergeCraft/pull/2107)
- Resume supervised campaigns through verified publication by @alexhawat in [#2093](https://github.com/alexhawat/mergeCraft/pull/2093)
- Collect and reconcile independent HITL campaign reviews by @alexhawat in [#2092](https://github.com/alexhawat/mergeCraft/pull/2092)
- Preflight and seal the six-language campaign draw by @alexhawat in [#2091](https://github.com/alexhawat/mergeCraft/pull/2091)
- Build detection campaign cases by rule by @alexhawat with @claude in [#2001](https://github.com/alexhawat/mergeCraft/pull/2001)
- Resume a campaign without repeating kept reviews by @alexhawat with @claude in [#2000](https://github.com/alexhawat/mergeCraft/pull/2000)

#### History

- Record precedent for each review in shadow mode by @alexhawat with @claude in [#2110](https://github.com/alexhawat/mergeCraft/pull/2110)
- Search past reviews from the CLI and over MCP by @alexhawat with @claude in [#2108](https://github.com/alexhawat/mergeCraft/pull/2108)
- Keep the review history index between runner jobs by @alexhawat with @claude in [#2106](https://github.com/alexhawat/mergeCraft/pull/2106)
- Index past reviews with mergecraft history sync by @alexhawat with @claude in [#2105](https://github.com/alexhawat/mergeCraft/pull/2105)

#### Review

- Credit promotions for already reviewed files by @alexhawat with @claude in [#1802](https://github.com/alexhawat/mergeCraft/pull/1802)
- Publish review artifacts prototype by @alexhawat with @claude in [#1769](https://github.com/alexhawat/mergeCraft/pull/1769)

#### Split Review

- Reserve automatic split runs durably by @alexhawat in [#1897](https://github.com/alexhawat/mergeCraft/pull/1897)
- Add rollout boundary evaluation and pending decision record by @alexhawat in [#1894](https://github.com/alexhawat/mergeCraft/pull/1894)
- Collect and combine one integration verdict by @alexhawat in [#1891](https://github.com/alexhawat/mergeCraft/pull/1891)
- Preserve file ownership and build crossing manifest by @alexhawat in [#1871](https://github.com/alexhawat/mergeCraft/pull/1871)
- Record read-only shadow split plans by @alexhawat in [#1866](https://github.com/alexhawat/mergeCraft/pull/1866)

#### Other

- Integrate visual editor and protect hosted and laptop drafts by @alexhawat in [#1937](https://github.com/alexhawat/mergeCraft/pull/1937)
- Add the repository hygiene gate to ci-static by @alexhawat in [#1883](https://github.com/alexhawat/mergeCraft/pull/1883)

- `mergecraft history sync` (experimental) gathers past reviews, their findings and what
  became of each one into a local SQLite file. It only reads GitHub and redacts secrets
  before it stores anything. No review reads the file to decide anything.
- `mergecraft history search`, `show` and `similar` (experimental) answer from that file
  without a network call: past findings by path, outcome, date or text, one pull request's
  rounds and verdicts, and earlier findings like one with how they ended. Every record is
  cited, and stored text comes back marked as untrusted. The public MCP profile offers the
  same as `search_history`, `get_pr_history` and `similar_findings`, nine tools in all.
- `mergecraft history check` (experimental) says whether an index restored from a cache
  can be used, and deletes it if not. In this repository a daily workflow can keep the
  index between runs. It is off until `HISTORY_INDEX_ENABLED` is set. The index is
  restored and checked in a job without secrets, and the review job takes it only when its
  SHA-256 matches. The check also rejects computed columns in the search tables and files
  that use write-ahead logging.
- `review.precedent.mode: shadow` records earlier findings like the ones a review
  published, and how they ended, in `precedent-shadow.json`. It is for the operator only:
  no reviewer or author sees it, and no finding, verdict or check changes. Off by default.
- Codex reviews with GPT-6.1 Terra now record a cost, estimated from the token counts at
  OpenAI's list prices and marked as an estimate. Codex reports no cost itself. A
  configured review cost budget now counts these reviews too.
- A detection campaign can name a model that has no fixed version in
  `unversioned_models`. The report says so and gives the run dates, and the release gate
  refuses a summary that leaves either out or states other dates.
- An operator who is also a rater can keep a detection campaign's private files or run
  its labelling server by setting `operator_custody` before the draw. The report discloses it, and the release
  gate refuses a summary that leaves it out.
- GPT-6.1 Terra is in the model catalog as `openai/gpt-6.1-terra`, so it can be set as
  the judge model. mergeCraft previously ignored that setting as an unknown model.
- Detection campaigns can collect two independent reviews through a pinned HITL
  workflow, preserve the original labels and import jointly confirmed decisions.
  The existing file handoff remains available for separately approved runs.
- A private campaign preflight checks six-language eligibility, reports population
  shortfalls and resumes a single approved draw after interruption.

- The Quickstart now runs in CI without provider credentials. The exit code,
  credential file and redaction tables track the rules used by the CLI.

- The test honesty checker flags additional vacuous assertions and unchecked collections.
  It catches always-true literal comparisons and one-line guards that skip the first
  assertion based on the result under test. Renaming a rule no longer grants a fresh baseline.

- Every summary of a review names the analyzers that did not finish and why: the review
  body, the step summary, the check runs, the combined review of a split run (names only),
  and the text and JSON output of `mergecraft review`. The JSON envelope gains
  `unfinished_analyzers` and is at `schema_version` `1.2.0`. The notice changes no verdict,
  conclusion or exit code.
- A detection campaign can continue after a failed review or an interruption. It
  repeats only the reviews without a kept result (`make -C evals detection-run …
  RESUME=1`) instead of all of them.
- Reviewers without a file-read tool, such as Codex in the Action image, can now read
  every changed line: `read_diff` returns lines of the pull request diff, and `git show
  <rev>:<path>` takes `offset` and `limit`. Before, a change past line 120 of a file
  could leave an approval inconclusive.
- Pull requests to test check documentation and audit changed lockfiles. Main
  builds can reuse successful promotion jobs for the identical Git tree.
- A [configuration reference](docs/config-reference.md) lists YAML keys, defaults and descriptions. The [workflow guide](docs/workflows.md) now lists the pull request triggers for `test`, including dependency checks.
- `make -C evals campaign-build` selects a detection campaign's pull requests by
  rule, draws them and builds their cases, so nobody picks a case and raters can
  stay blind. `campaign-exclude` and `campaign-manifest` finish the inputs.

- Automatic split review can now run from the trusted base-owned review workflow
  when base `review.splitReview.mode` is `auto` and a trusted HTTPS reservation
  endpoint plus the encrypted-admissions repository secret are configured. The
  review job plans, validates and atomically pre-reserves parts, the integration
  run and bounded per-part retries for the pull request head before any model
  call, using its existing GitHub Actions OIDC identity and a runnable
  SQLite-backed reference service (`scripts/split_reservation_service.py`) whose
  strict issuer, audience, repository, workflow, event and run binding defaults
  off when absent. Automatic work uses the pull_request_target event head rather
  than `GITHUB_SHA`, including part checks, integration input/recording, verdict
  and approval. Split workers and integration jobs remain read-only with no new
  permission scopes; encrypted single-use admission bundles are decrypted only
  in trusted host steps, never appear as plaintext in logs, artifacts, plan files
  or job outputs, lower concurrency on provider rate limiting while waiting
  safely on leases, perform one bounded in-run retry for unfinished parts only
  (never findings or objections), refuse stale admissions or exhausted ceilings
  across reruns, fall back to the ordinary review before a split starts when
  service state or the key is missing or uncertain, and fail closed after it
  starts. The verdict publishes one review and reuses the existing approval gate
  route without adding a check-run permission; manual `split_parts` dispatches
  and `off`, `manual` and `shadow` modes keep their existing routes and this
  repository runs in `shadow`.

- Split review adds one read-only integration run after its parts. The run receives the
  trusted crossing manifest, every part's findings, required edges, unchanged consumers
  and files marked `edges: unknown`, and must return structured `ok`, `problem` (with a
  typed finding) or `cannot_tell` answers through `set_output` in Plan mode without
  posting a review. Integration evidence is bound to the pull request, head, manifest
  and request digest; missing, stale, malformed, foreign, duplicate, partial,
  contradictory or fallback evidence leaves the combined verdict `neutral`. Blocking
  problems and `request_changes` fail the combined verdict, while integration reads never
  count as part coverage. The per-head run ceiling reserves the integration run, a
  carried approval whose required edge reaches a changed file is reviewed again, and the
  single published review now lists per-part coverage, carry provenance, every edge and
  answer, unresolved checks, run count against the ceiling and recorded cost when known.

- Split review rollout evaluation adds a synthetic paired boundary corpus of 40
  distinct changes across stale callers, removed authorization, incompatible
  migrations and renamed configuration (including unchanged readers broken by a
  migration), each crossing the enforced split cut and recording its seeded location,
  severity, interaction and cut. The offline evaluator
  validates three repetitions across single review, split without integration and full
  split, preserves documented single-review noncompletion, scores repeated cases with a
  deterministic 95% change-cluster bootstrap, and holds readiness on the paired five-point
  criterion, 90% boundary recall and zero incomplete approvals while reporting false
  positives without gating them. The committed operator record stays pending with the
  exact reviewer binding until a measured sizing row and recorded review results exist;
  recorded evidence must carry complete 40 x 3 x 3 observations and is recomputed
  rather than trusting a bare pass field, promotions become eligible for operator
  approval first, ordinary test pull requests need two undisputed weeks plus separate
  consent, and rollback is `mode: manual`.

- Split review planning keeps a file section whole when it fits the part size and cuts
  larger files only between hunks. Deletion-only and mixed hunks stay whole, every hunk has
  one owner, and the planner rejects a plan whose part ranges leave the filtered diff
  uncovered or overlap. A hunk larger than a configured sizing limit reports no safe plan
  rather than splitting the hunk.

- Split review plans and qualifying shadow plans carry a deterministic crossing manifest:
  required edges between part owners for changed test/source path conventions, changed
  Python imports parsed from base and head trees as data (including deleted imports),
  renamed or removed config fields and their changed readers, and changed workflow or
  `action.yml` inputs and the changed files naming them. Each edge records its stable
  owner pair, endpoints and question; changed public symbols with unchanged consumers
  and unsupported files marked `edges: unknown` are recorded for the integration run.
  Additional reviewer questions stay separate and never remove required edges, and the
  shadow plan reports import-edge count and parsing cost. Reviewed code is never
  imported or executed.

- In `review.splitReview.mode: shadow`, trusted same-repository pull requests with more
  than the configured changed-hunk threshold record a versioned, read-only split plan in
  a step summary and a head-bound `mergecraft-split-shadow-plan-<head-sha>` artifact
  (retained 14 days). The summary separates Observed counts from Predicted part count,
  completion and cost with units and provenance, or explicit unknown values and reasons;
  candidate partitions for measurement are distinct from runnable plans, which require a
  valid sizing row and fit within `maxRuns`. Setup, planning and artifact-upload failures
  are reported without changing the existing review, check or verdict, and shadow
  planning makes no model call.

- Split-review part sizing is measured from recorded part evidence with the
  deterministic offline `scripts/measure_split_sizing.py` reducer and the
  committed `.mergecraft/split-sizing.json` table. Rows are keyed to the exact
  reviewer binding, require at least 200 eligible parts with a one-sided 95%
  Wilson lower bound of at least 0.90, and count completed objections while
  counting unfinished reviews against completion and excluding superseded,
  infrastructure, fallback and advisory runs. The shadow planner reads the
  pinned base table, requires exact reviewer identity and both changed-hunk and
  diff-line bounds, chooses the first feasible part count with an integration
  slot reserved, or records an explicit no-plan reason. No synthetic production
  row is shipped when no cohort qualifies; the committed table starts empty and
  operators regenerate measured rows with the offline reducer.

- The configuration loader accepts a bounded `review.splitReview` policy. Its mode defaults to `off`.

- `review.promotionCredit` (off by default): on a pull request that promotes an
  integration branch, the coverage gate no longer asks the reviewer to re-read files that
  only clean merges of already approved pull requests touched. Directly pushed,
  hand-resolved and unapproved changes must still be read. The evidence packet
  (`1.25.0`) records `coverage.hunks_credited` and `coverage.credited_pulls`.
- This repository's own review workflow takes a `read_full_diff` input on manual runs. It asks
  the reviewer to read the whole pull request, which a re-review otherwise does not do.
- This repository's own review workflow takes a `split_parts` input on manual runs. It reviews
  a pull request that no single review can finish in 2 to 20 parts and passes only when every
  part approved and all changed lines were read between them. The parts' findings are
  published as one review. The optional `split_carry` input names an earlier split run whose
  approvals are kept for files that have not changed since. For a promotion of `test` into
  `main`, an approving split review stands in for an automatic review that ended without a
  verdict.
- `scripts/isolation_canary.py` plants instruction, settings, hook, MCP and skill files in a
  scratch repository, runs Claude Code, Codex or OpenCode with mergeCraft's isolation
  arguments and reports pass (exit 0), a leaked marker (exit 1) or an inconclusive run
  (exit 2) without printing a key or a raw log. `--model` picks the OpenCode model, and an
  unexpected error or a scratch folder that cannot be removed no longer looks like a leak.

- Hosted templates and lens creation open on demand with a roster preview and missing-model checks.

- The hosted review editor now wraps long model and missing-key text, keeps
  arrows attached as cards grow, and supports keyboard navigation, visual
  spacing and undoable reviewer insertion alongside the graph.

- The hosted analyzer library filters the packaged catalog and edits individual overrides.

- The [campaign coordinator](docs/live-captures-and-campaign.md#supervised-campaign-automation)
  rehearses offline, resumes approved reviews, tracks spend and prepares paired
  evidence for human publication review.

### Fixed

#### CI

- Use a Codex backup model ChatGPT logins support by @alexhawat with @claude in [#2090](https://github.com/alexhawat/mergeCraft/pull/2090)
- Classify both paths of a rename before skipping checks by @alexhawat in [#2084](https://github.com/alexhawat/mergeCraft/pull/2084)
- Clear the checks that block the next promotion by @alexhawat with @claude in [#1963](https://github.com/alexhawat/mergeCraft/pull/1963)
- Publish images from automatic main runs by @alexhawat with @claude in [#1905](https://github.com/alexhawat/mergeCraft/pull/1905)
- Address the latest promotion review findings by @alexhawat with @claude in [#1814](https://github.com/alexhawat/mergeCraft/pull/1814)
- Name the pull request in split review parts by @alexhawat with @claude in [#1807](https://github.com/alexhawat/mergeCraft/pull/1807)
- Enforce the verdict on manual review runs by @alexhawat with @claude in [#1804](https://github.com/alexhawat/mergeCraft/pull/1804)
- Skip automatic mergeCraft review on empty PRs by @alexhawat in [#1791](https://github.com/alexhawat/mergeCraft/pull/1791)

#### CLI

- Report config errors on every command, refuse empty dry-run output by @alexhawat with @claude in [#2005](https://github.com/alexhawat/mergeCraft/pull/2005)
- Refuse ignored flags and report config errors by @alexhawat in [#1921](https://github.com/alexhawat/mergeCraft/pull/1921)

#### Config

- Validate known fields and keep their values out of errors by @alexhawat in [#2062](https://github.com/alexhawat/mergeCraft/pull/2062)
- Bound YAML loading everywhere and revoke the token before cleanup by @alexhawat with @claude in [#2004](https://github.com/alexhawat/mergeCraft/pull/2004)

#### Enterprise

- Fail closed when the CA bundle has no safe directory by @alexhawat with @claude in [#1961](https://github.com/alexhawat/mergeCraft/pull/1961)
- Create the CA bundle directory with its mode by @alexhawat with @claude in [#1955](https://github.com/alexhawat/mergeCraft/pull/1955)

#### Evals

- Adopt version 2 of the HITL blind review by @alexhawat with @claude in [#2157](https://github.com/alexhawat/mergeCraft/pull/2157)
- Record Codex cost and disclose unversioned models by @alexhawat with @claude in [#2155](https://github.com/alexhawat/mergeCraft/pull/2155)
- Validate campaign settlements before sealing them by @alexhawat with @claude in [#2104](https://github.com/alexhawat/mergeCraft/pull/2104)
- Require a named person as campaign resolver by @alexhawat in [#2058](https://github.com/alexhawat/mergeCraft/pull/2058)
- Recognize equivalent split review diagnoses by @alexhawat in [#2024](https://github.com/alexhawat/mergeCraft/pull/2024)
- Preserve valid imports in split review fixtures by @alexhawat in [#2023](https://github.com/alexhawat/mergeCraft/pull/2023)
- Compare rater names exactly and document split review by @alexhawat with @claude in [#2008](https://github.com/alexhawat/mergeCraft/pull/2008)
- Score boundary diagnoses on either side of the cut by @alexhawat in [#1986](https://github.com/alexhawat/mergeCraft/pull/1986)
- Document live detection is unavailable in this build by @alexhawat in [#1919](https://github.com/alexhawat/mergeCraft/pull/1919)
- Support two-rater campaigns and report missing data by @alexhawat in [#1912](https://github.com/alexhawat/mergeCraft/pull/1912)

#### Friend

- Skip pending graph previews after navigation by @alexhawat in [#2078](https://github.com/alexhawat/mergeCraft/pull/2078)
- Answer bad input with 4xx on every route by @alexhawat in [#2063](https://github.com/alexhawat/mergeCraft/pull/2063)
- Preserve newer edits across hosted save replies by @alexhawat in [#1929](https://github.com/alexhawat/mergeCraft/pull/1929)
- Limit YAML expansion and stop echoing input by @alexhawat in [#1915](https://github.com/alexhawat/mergeCraft/pull/1915)

#### Opencode

- Restart a review that stops before it starts by @alexhawat with @claude in [#2100](https://github.com/alexhawat/mergeCraft/pull/2100)
- Resume split reviews that stop before checkout by @alexhawat in [#1997](https://github.com/alexhawat/mergeCraft/pull/1997)

#### Review

- Deliver mode guidance and enforce approval gates by @alexhawat in [#2159](https://github.com/alexhawat/mergeCraft/pull/2159)
- Keep finding line ranges; check campaign run dates by @alexhawat with @claude in [#2162](https://github.com/alexhawat/mergeCraft/pull/2162)
- Advisory round cap; accept advertised line ranges by @alexhawat with @claude in [#2143](https://github.com/alexhawat/mergeCraft/pull/2143)
- Verify BSD and GNU nl padding for empty lines by @alexhawat in [#2086](https://github.com/alexhawat/mergeCraft/pull/2086)
- Credit only lines that were returned, by one rule by @alexhawat in [#2068](https://github.com/alexhawat/mergeCraft/pull/2068)
- Align CLI and Action review input, match credential files by pattern by @alexhawat in [#2071](https://github.com/alexhawat/mergeCraft/pull/2071)
- Split diff text on newlines only by @alexhawat in [#2061](https://github.com/alexhawat/mergeCraft/pull/2061)
- Credit reads by one parser and at the reviewed commit by @alexhawat in [#2060](https://github.com/alexhawat/mergeCraft/pull/2060)
- Scope split preflight to assigned diff ranges by @alexhawat in [#2046](https://github.com/alexhawat/mergeCraft/pull/2046)
- Point local reviews to the diff, not to HEAD by @alexhawat with @claude in [#2014](https://github.com/alexhawat/mergeCraft/pull/2014)
- Credit no commit read when the reviewed one is unknown by @alexhawat with @claude in [#2013](https://github.com/alexhawat/mergeCraft/pull/2013)
- Credit head reads only and report every textless file by @alexhawat with @claude in [#2003](https://github.com/alexhawat/mergeCraft/pull/2003)
- Let reviewers without a file tool read every changed line by @alexhawat with @claude in [#2009](https://github.com/alexhawat/mergeCraft/pull/2009)
- Report scans and files that were not checked by @alexhawat in [#1923](https://github.com/alexhawat/mergeCraft/pull/1923)
- Keep a split part's objection when it could be retried by @alexhawat with @claude in [#1907](https://github.com/alexhawat/mergeCraft/pull/1907)
- Close four gaps in review completeness by @alexhawat with @claude in [#1892](https://github.com/alexhawat/mergeCraft/pull/1892)
- Require a read of the change itself for hunkless diffs by @alexhawat with @claude in [#1850](https://github.com/alexhawat/mergeCraft/pull/1850)
- Insist on unread removed files before a verdict by @alexhawat with @claude in [#1847](https://github.com/alexhawat/mergeCraft/pull/1847)
- Require complete evidence for fresh approvals across modes by @alexhawat with @claude in [#1833](https://github.com/alexhawat/mergeCraft/pull/1833)
- Count completed Claude and Gemini native reads by @alexhawat with @claude in [#1832](https://github.com/alexhawat/mergeCraft/pull/1832)

#### Scripts

- Keep the isolation check's verdict on clean-up errors by @alexhawat with @claude in [#1983](https://github.com/alexhawat/mergeCraft/pull/1983)
- Record Codex with a ChatGPT sign-in by @alexhawat with @claude in [#1975](https://github.com/alexhawat/mergeCraft/pull/1975)
- Hand OpenCode its key and isolation in captures by @alexhawat with @claude in [#1972](https://github.com/alexhawat/mergeCraft/pull/1972)

#### Security

- Name opaque files, tighten Cursor dispatch, widen redaction by @alexhawat in [#2069](https://github.com/alexhawat/mergeCraft/pull/2069)
- Refuse Cursor on pull request mentions, widen redaction by @alexhawat with @claude in [#2006](https://github.com/alexhawat/mergeCraft/pull/2006)
- Refuse Cursor on pull requests, widen redaction by @alexhawat in [#1918](https://github.com/alexhawat/mergeCraft/pull/1918)

#### Split Review

- Align retries and rollout evidence with the Action pin by @alexhawat in [#1903](https://github.com/alexhawat/mergeCraft/pull/1903)
- Plan parts from the diff reviewers see by @alexhawat with @claude in [#1898](https://github.com/alexhawat/mergeCraft/pull/1898)

#### Other

- Scan new manifests and name unfinished scans everywhere by @alexhawat with @claude in [#2007](https://github.com/alexhawat/mergeCraft/pull/2007)
- Update npm's bundled node-tar to 8.1.12 by @alexhawat with @claude in [#2103](https://github.com/alexhawat/mergeCraft/pull/2103)
- Fail on provider errors at any exit code; wait for GitHub resets by @alexhawat in [#1767](https://github.com/alexhawat/mergeCraft/pull/1767)
- Use one verdict entry point for advisory PR reviews by @alexhawat in [#1985](https://github.com/alexhawat/mergeCraft/pull/1985)
- Accept GPT-6.1 Terra as a judge model by @alexhawat with @claude in [#2098](https://github.com/alexhawat/mergeCraft/pull/2098)
- Expose Refuse type alias at runtime (D79) by @alexhawat in [#1824](https://github.com/alexhawat/mergeCraft/pull/1824)
- Validate release-only packages and correct install paths by @alexhawat with @claude in [#1882](https://github.com/alexhawat/mergeCraft/pull/1882)
- Harden review boundaries across git tool, ledger and analyzers by @alexhawat with @claude in [#2057](https://github.com/alexhawat/mergeCraft/pull/2057)
- Address the findings of the third promotion review by @alexhawat with @claude in [#1810](https://github.com/alexhawat/mergeCraft/pull/1810)
- Address the findings of the second promotion review by @alexhawat with @claude in [#1809](https://github.com/alexhawat/mergeCraft/pull/1809)
- Address the findings of the promotion review by @alexhawat with @claude in [#1808](https://github.com/alexhawat/mergeCraft/pull/1808)
- Cap operator inputs on the Action path; flush trace sinks by @alexhawat in [#1793](https://github.com/alexhawat/mergeCraft/pull/1793)

- Keep inline comments when GitHub rejects a range and drop replacements tied to the old range.
- Accept stored findings without a suggested replacement in verification and verdict calls.
- Include Pipfile.lock and go.sum in lockfile review policy. Preserve suggestion ranges
  during verification and keep the finding marker intact on GitHub comment recovery.
- Require human review when every changed file is ignored and a dependency lockfile changed.
- Fail the starter job when same-repository pull requests lack verified approval.
- Allow discovered checks without a verdict and identify exhausted provider outages.
- Align review instructions with verdicts and publish suggestions only on unchanged anchors.
- Deliver mode selection and fenced review context to every reviewer harness.
- `submit_review_verdict` accepts the `start_line` and `end_line` it advertises. The tool
  listed both in its schema and then refused them as unknown fields, so a finding that
  followed the schema failed the whole submission. A finding over a range is now published
  as a multi-line review comment. The range also survives `verify_agent_findings` and the
  merge of findings from other reviewers. A range that leaves its diff hunk becomes a
  comment on one line.
- A detection campaign checks the human settlement and its exclusions before it asks
  for approval or seals them. Invalid input previously blocked the run for good.
- Detection campaigns work with the current HITL blind review again. They now use version 2
  of the `mergecraft-independent` workflow, which the HITL operator loads and approves
  (see [the steps](evals/README.md#independent-review-through-hitl)). The new digest covers
  the definition's content instead of the file's bytes, so update `workflow_digest` in
  `campaign.json`. A refused transfer now says whether the token, access, run state or
  request was the cause.
- The Action images ship node-tar 8.1.12 inside npm. This clears two high-severity
  advisories (CVE-2026-162048 and CVE-2026-162092) and stops the image scan failing.
- An OpenCode review that stops before doing anything is now told once to start. Such
  a review previously ended without a verdict and needed a manual re-run.
- A review on macOS keeps credit for lines after an empty row in the output
  of `nl` when the text matches the reviewed commit.

- Detection campaigns now reject resolver placeholders such as `TBD!`,
  `not applicable` and `unassigned` when freezing or loading label receipts.
- CI checks both paths of a rename so moving code into documentation cannot
  skip code checks. Filenames retain whitespace and embedded newlines.

- The local pipeline editor offers draft recovery after files change, asks for
  confirmation before replacing newer edits and refuses saves during a run.
- Leaving the pipeline editor cancels pending graph previews so they cannot
  request files again from the save screen.
- Source and diff reads now use the same shell operand rules. Pull request
  reviews verify the checkout before accepting a verdict and report when
  source reads can no longer be trusted.
- Pull request reviews now match the lines a tool returns against the reviewed
  commit or stored diff. A shortened line leaves the change incomplete.
- Campaign receipts reject placeholder resolvers and compare rater names consistently across spelling variants.

- Configuration, workflow, policy, saved-pipeline and other YAML files are read
  with fixed limits: at most 64 levels of nesting and a bounded size once aliases
  and merge keys are expanded. A value YAML cannot represent, such as an invalid
  date or an oversized integer, is a configuration error (exit `30`) that names the
  file, line and column. mergeCraft now requires PyYAML 6.0.5 or newer.
- Local and hosted reviews now preserve Git line boundaries when reading and saving
  patches. The review shows inline carriage returns as `\r` and names the affected
  files. Windows line endings stay intact.
- The CLI and Action report invalid agent roles and registry indices by field without
  printing the rejected value. Unreadable workflow text and unavailable models in
  `agent show` now produce configuration errors.
- The local editor answers an unreadable YAML document with a `422` and a fixed
  message, lists every saved pipeline and marks the ones it cannot read, never
  overwrites a configuration it cannot parse, and applies the same timeout, lens
  and required-flag rules to a save as to an edit.
- With `enterprise.caFile`, a run revokes its GitHub App tokens before it removes
  the CA bundle, and then restores the trust variables it had changed. A revocation
  that fails is named in the step summary.
- Codex and OpenCode review runs now parse the recorded CLI streams: OpenCode
  authentication, rate-limit and server errors are classified from the error's
  HTTP status, Codex reports its final failure instead of an earlier reconnect
  notice and surfaces `agent_message` output, cached input tokens are recorded
  without inflating input totals, and a stream that ends with an unfinished step
  or before `turn.completed` fails instead of passing at exit 0 (an already
  accepted verdict still stands).
- Changed-line coverage counts a read only for the lines it showed of the reviewed
  version. `git show REV:path` counts when `REV` is the reviewed commit; a read of
  the base version, a command with two line counts or an option such as `--version`,
  and a read that returned an error cover nothing. In a local review, whose diff may
  hold uncommitted changes, no `git show REV:path` counts and the reviewer is told to
  use `read_diff`.
- Every changed file that shows no readable text is reported as not reviewed, in the
  Action and in `mergecraft review`, unless its type is on a short
  [list of media, archive and compiled types](docs/REVIEW-CHECKS.md). Pickles,
  databases, PDF files and compiled programs without a suffix are reported now. So is
  every large-file (Git LFS) pointer that replaces a file's content, images included,
  and a run with such a file is not complete.
- Local reviews withhold more newly added credential files and identify each
  omitted path. Hosted and local reviews now report text encoding replacements
  consistently.
- Review rejects ignored input flags, uses the default branch for head comparisons,
  and excludes more new credential files. Dry runs report no verdict outcome and the
  CLI JSON preview envelope moves to `schema_version` `1.1.0`. Doctor reports invalid
  settings and broken workflows without printing rejected values.
- Every command that loads an invalid `.mergecraft/config.yaml` or
  `config.local.yaml` now exits 30 and prints one line per problem: the file, the
  key and the reason. The rejected value is never printed.
- A local review leaves out more new credential files and names them:
  `service_account*.json`, `serviceAccountKey*.json`, `credentials` as YAML or
  CSV, `secret` as JSON or YAML, `.claude/.credentials.json`, `.mylogin.cnf` and
  `rclone.conf`. Example, sample, template and source files are still reviewed.
- `mergecraft review` no longer stops at a changed file that is not UTF-8. It
  reviews the file, shows the bytes it cannot decode as replacement characters and
  names the file as a limitation.
- A late hosted preview can no longer replace the selected pull request’s
  plan. The preview distinguishes unknown paths from blocked reviews and the
  save page can reset each destination independently.

- The editor refuses YAML documents whose aliases expand past the size limit or
  that reference themselves, returning a 422 fixed message on every loader and
  route and leaving the file unchanged. Validation errors on the editor's routes
  return the field location and message without repeating submitted input, and a
  launch from a subdirectory opens the git root.
- `osv-scanner` and `trivy` scan the dependency manifests, lockfiles, Dockerfiles and
  Terraform files that a pull request adds, and report every finding in them as new.
  `oasdiff` and `buf` no longer skip a whole run because one file was added. The earlier
  version of a file is read from the base revision only.
- A differential analyzer whose base cannot be resolved, or that scanned none of its
  matching files, is reported as incomplete instead of passed.
- An analyzer that reports findings and then exits with an error code keeps the findings and
  is also reported as incomplete.
- A configured enterprise `caFile` now reaches git and the trusted client stack
  through a generated bundle in a protected root-owned directory outside the
  agent-writable run directory (the default CAs plus the configured
  certificate), while `NODE_EXTRA_CA_CERTS` keeps the configured file alone.
  The bundle is removed with the run, also in a process that creates no run
  directory. An unreadable CA file, a bundle that cannot be written, or a
  privileged run without a protected directory for it ends the run as a
  configuration error; the CA is then not bound.
- The evaluation methodology page and `mergecraft eval detection run --live` help now say live detection is not available in this build, matching the command's refusal.
- Review coverage flags source files replaced by Git LFS pointers and patchless
  source renames whose content changed or could not be compared. Analyzer
  summaries name missing reports, timeouts and findings on withheld paths.
  Malformed analyzer output no longer counts as a clean scan. Valid locationless
  SARIF and Biome diagnostics remain body-only findings instead of invalidating
  the report, cargo-audit warnings without an advisory are still parsed, and
  project-level findings on withheld changed paths are listed metadata-only.
- Detection campaigns can now be settled by the two raters together: a resolution
  that names a rater must list both raters in `agreed_by`, one rater alone is
  refused, and the receipt records `label_status: jointly_adjudicated` with the
  raw agreement and Cohen's κ in the published report. Identical label sets
  need no resolution and record `label_status: unanimous` instead of claiming a
  third person settled them. The gate accepts `jointly_adjudicated`,
  `independently_adjudicated` and `unanimous` campaigns, and the campaign
  runbook no longer requires a third person.
- Live detection evaluation reports `null` rates and intervals and prints
  "no data" when there are no clean or defect-bearing cases to measure, and it
  counts human-confirmed cases as measured while showing unconfirmed cases
  separately. The comparison gate refuses missing rates instead of treating
  them as zero.
- Local setup and installation now include tracing dependencies. Exporter
  tests skip with a reason when those dependencies are absent locally, and
  CI treats a missing OTLP exporter as a failure. CLI tests no longer change
  how later tests redact log messages.
- The automatic retry of a split-review part no longer replaces a record that holds a
  change request, or a Critical or Major finding or draft note, when that part also left
  lines unread. The combined review stays incomplete and cannot approve.
- The split-review rollout check reports an invalid recorded measurement date as pending
  instead of stopping with an error.
- A merge to `main` publishes its images again. The automatic CI/CD run built them but skipped
  the scan, signing, verification and promotion and still ended green, so `:latest` and
  `:analyzers` moved only after a manual run. They now move after each merge to `main` whose
  checks pass.

- Review diffs, in the Action, in split review plans and in `mergecraft review`, contain the
  text of every readable changed file, also when Git prints the file as binary, and every
  submodule change. Source that has no readable text is reported as not reviewed.

- Changed-line coverage counts only the lines a read returned. Output that was cut, a failed
  read and a background command no longer count as reading the whole file, for the MCP
  tools and for Claude Code, Codex and OpenCode. A reviewer that printed a large file in
  one command now has to read it in ranges that fit.

- An analyzer stopped at its time limit is reported as a tool error, so the scan is
  incomplete instead of clean.

- A Codex review that recovers from a dropped connection no longer fails.

- The mergeCraft skill's install text names the shared package and the OpenCode and Hermes release
  assets instead of per-harness directories that no longer exist, and `make agent-packages-check`
  validates the OpenCode package again before a release builds it.
- An OpenCode review no longer stops when the model asks to search the web. The review
  configuration now denies web search up front, so the request is refused at once instead of
  waiting for an answer a CI run cannot give, which failed the attempt or held it until the job
  timed out.
- A change with nothing to read line by line (a rename, a mode change, a binary file) can no longer
  be approved after the reviewer read only some unrelated file. It needs a read of the diff or of a
  changed file.
- A review of a pull request that mostly removes files no longer ends inconclusive without being
  told what it missed. The check before the verdict now counts unread removed lines, asks a re-review
  for the whole pull request, and also runs when the review is posted directly. What the coverage
  gate requires is unchanged.
- A successful run with missing or partial changed-line evidence can no longer approve a fresh
  review, even when the reviewer skipped mode selection. A change with no hunk to read (a rename, a
  binary file) needs one observed read of the diff.
- A manual run of this repository's review workflow no longer reports `mergecraft review` as
  passed whatever the review said. It passes only when the review approved the exact commit the
  run was started on.
- A provider's JSON error on stderr with a 429 or 5xx `statusCode` moves the review to the next
  model again, also when the reported message does not name the outage.
- A publication stopped after its last re-send reports how long it had already waited, not the
  next wait GitHub asked for.
- Operator inputs on the Action path (`.mergecraft/learnings.md` and
  `.mergecraft/xrepo-learnings.md`) are capped at the 100,000-character review limit at a line
  boundary with the same warning as the CLI path, and the resolved copies written for the run are
  capped too; the 1 MiB per-file resolver refusal is unchanged.
- Each run now flushes its trace sink once when the root span closes, for offline reviews and
  Action runs alike; a flush failure is logged and never changes the run outcome.
- Corrected eight stale documentation statements and tied each to the code with a test: a
  withdrawn-finding `drop` is durable only when its learnings file is committed to the base
  branch; the merge gate is the `mergecraft-approval` check run, not a `mergecraft review` status
  check; `llms.txt` says check run; fork pull requests get no secrets, no review, and no passing
  check; the eight `action.yml` descriptions drop internal issue markers and state that the
  tracing extra is installed in the Action image; the `docs/TRACING.md` driver CLI versions are
  generated from `docker/agent-clis/package.json`; and `docs/workflows.md` names the merge methods
  the committed ruleset expectation still allows.
- Provider errors now fail an attempt at any exit code, for every CLI harness. A Codex
  `turn.failed`/`error` stream event at exit 0 and a Claude Code `result` with an `error*`
  subtype (even with `is_error: false`) no longer count as success, and the model-chain decision
  for the same error kind (`auth`, `rate_limit`, `quota`, `server`, `other`) is the same at
  exit 0 and exit 1.
- A GitHub primary rate limit now waits for `x-ratelimit-reset` when the reset fits the run's
  wait budget (capped at 900 s and leaving 120 s before the deadline, or 60 s with no deadline)
  and re-sends once after the reset plus one second; otherwise the write stops at once with a
  `GitHubRateLimitExceeded` naming the reset time in UTC, recorded in the run record and step
  summary. Read retries stop above their 60 s cap instead of waiting the cap and re-sending.
- Claude Code and Gemini CLI native reads now count toward changed-line coverage, like OpenCode's:
  the numbered lines a Claude Code read returned, and for Gemini CLI a file returned in full or the
  line range it reports. A request alone, a failed read, a search and a subagent's read earn nothing.
- Cursor Cloud runs on pull requests are refused before a cloud client is created, on every trust
  tier, and when the pull request binding or trust tier cannot be determined; runs without a pull
  request continue to start.
- Cursor Cloud is also refused when the prompt or a workflow-dispatch input names a pull
  request by number, as `PR 7`, as `pull/7` or by its URL on any host. A dispatch about a
  branch or a file still runs.
- Password arguments are redacted for every client of the MySQL, MariaDB, MongoDB and Redis
  families and for every registry login, including inside quoted scripts, code spans and
  quoted argument lists. `Authorization: Bearer` and `Basic` values are redacted whatever
  their length. Port and directory options such as `docker run -p 80:80` stay readable.
- Credential redaction now covers command-aware password options (bundled `curl` short flags,
  `mysql`/`mysqldump`/`mariadb -p<value>`, `docker`/`podman`/`helm registry`/`az login -p`,
  `sshpass -p`, `redis-cli -a`, `mongosh -p`, `smbclient -U`, piped `--password-stdin` and
  `Authorization: Basic`) and lone URL userinfo values, whatever the command-line flag order or
  path prefix. Ordinary options such as `mkdir -p`, `docker run -p`, `cp -p`, `ssh -p`, `git@host`
  and `mysql -p` without a value stay readable, as do the `git` and `x-access-token` URL user names.
- The local editor rejects invalid pipeline shapes and excessively nested requests
  before writing. It preserves unreadable configurations and keeps rejected lens
  and dependency values out of errors. YAML integer literals are limited to 512 characters.

- Dependency-scanner findings keep their manifest path after output redaction: osv-scanner and
  trivy scan a base copy under the manifest's own path, so advisories already present at base are
  no longer reported as introduced.

### Changed

- Bound shadow planning and index consumer references by @alexhawat in [#1909](https://github.com/alexhawat/mergeCraft/pull/1909)
- Rename the manifest check by @alexhawat with @claude in [#1896](https://github.com/alexhawat/mergeCraft/pull/1896)

- The review round cap (`review.maxReviewRounds`) now posts its "reconsider the approach"
  finding as `Minor` instead of `Major`. Past the cap, every later push used to fail
  `mergecraft-approval` whatever the code looked like. The finding is still posted once per
  run; the approval now depends only on the findings about the code.
- Tests generated by `mergecraft eval promote` now require a successful replay
  and the recorded expected verdict. A blocked replay fails the test.
- CI reports changed-test selections and falls back to the full unit suite for unmapped inputs.
- Test-branch pull requests also compile and collect on Python 3.11. A nightly workflow
  checks the integration branch and reports its result separately from promotion gates.

- A detection campaign's resolution names people exactly. Rater and resolver names are
  compared without regard to letter case or surrounding spaces, and `agreed_by` is a JSON
  list with one name per entry: both raters, or the third person who resolved. A sentence,
  an unknown name or a repeated name is refused. A resolution addendum follows the same
  rules with its own `resolved_by`.
- `make -C evals campaign-dry-run` also runs `detection-draw` on each recorded population
  and fails when the printed sample differs from the manifest.
- The [workflow guide](docs/workflows.md#split-review-experimental) now says what split
  review is, that it is experimental and off by default, and where it can be turned on.
- `test` and `main` accept merge commits only: the committed ruleset expectation for
  `protect-test` and `protect-main` now allows `merge` alone, which is what
  `.github/rulesets.policy.json` already required, so the ruleset drift check stops failing
  on the merge methods. `protect-dep-test` still allows squash merges.
- `mergecraft review --dry-run` exits 2 when it is asked for an output that needs
  findings: `--json`, `--evidence-packet`, `--output-format sarif`, `jsonl` or
  `hunk`, `--output-format json` with `--output`, and `--agent` with `--output`.
  No review runs in a dry run, so these files were empty or missing. The JSON
  envelope and the agent stream on stdout stay; both say `"dry_run": true`.
- Manual splits and promotion reuse require opt-in on the target base. Trial reviews cannot approve, even when only one part remains.

- `review.coverage.onIncomplete: warn` no longer lets an incompletely read change be approved. The
  run still ends as it would have, but `mergecraft-approval` concludes `neutral` and an `approve`
  verdict is published as a comment instead of an APPROVE review until every changed hunk is read.
- Process documents and historical test plans no longer live in the tracked tree. Process documents are archived privately and the remaining contributor records moved under `docs/`.
- `.test_durations` and `llms-full.txt` no longer live in the tracked tree: the weekly test-durations workflow validates and saves an untracked shard cache on `main`, release builds attach `llms-full.txt` and harness-specific skill packages, and seven identical harness skills share `skills/shared/mergecraft/SKILL.md`.
- `make hygiene-check` in `ci-static` keeps orphan documents, duplicate skills, process artefacts and oversized files out of the repository, including on docs-only pull requests.
- The supported command surface is the 21-command operator cut list; every kept experimental command now says "experimental" wherever a consumer doc or shipped skill names it, and the removed commands' docs, generated rows, and tests are gone.
- Test honesty ratchets now only fall: `scripts/lint_test_honesty.py` rejects
  `pytest.raises(Exception)` / `BaseException` (including tuple and alias spellings), treats a
  guarded `for` loop as unconditional, refuses stale baseline entries, and no longer accepts
  `--write-baseline`. `make lint` checks the test-honesty, text-only-test and
  pyright-test-error baselines and the `# honesty: allow` count against the pull request's base;
  `scripts/count_text_only_tests.py --summary` reports the deterministic text-only counts and
  `--prune` only lowers its baseline; `make pyright-tests-ratchet` enforces the pyright test
  baseline; and `MERGECRAFT_TEST_TYPE_SCOPE=touched` makes `make pyright-new-tests` cover
  modified test modules as well as added ones.
- `make pyright-new-tests` now checks modified test modules by default, with
  `MERGECRAFT_TEST_TYPE_SCOPE=added` narrowing it back to newly added modules. The ratcheted
  text-only test baseline was lowered from 378 to 295 by replacing source-reading checks with
  runtime checks against the production code they cover and removing duplicated static
  assertions whose behaviour another named test already proves.
- A wheel built from a tree with a tracked change or an untracked, not-ignored file records
  `__dirty__ = True`; `mergecraft --version` prints `(<short-sha>, dirty)`, `version --format json`
  reports `"dirty"`, and the release workflow refuses a dirty or unstamped wheel. The wheel ships
  only the import closure of the installed entry points: `mergecraft.evals` modules no installed
  command imports and the unused eval force-included data are left out, enforced by
  `make wheel-contents-check`. Runtime dependencies are declared as bounded ranges `>=L,<U`;
  `uv.lock` still pins exact versions, and the new `Lowest dependencies (py3.11)` workflow
  installs every runtime dependency at its declared lower bound on Python 3.11, runs
  `pip-audit`, and executes the unit suite via `make test-lowest`.
- Capture tooling supports a deterministic nonexistent-model provocation for every provider's
  `error_exit0` scenario, an object-form 422 review scenario, a complete fixture index row for
  every source and scenario, and sanitisation of Codex/OpenCode session, message, item/call and
  request identifiers plus organisation and project ids with placeholders and counts. The
  operator runbook documents the capture commands and the corpus's remaining limits. The corpus
  now holds Codex 0.179.0 and OpenCode 2.6.4 recordings of a normal run, a refused key and a cut
  stream; neither CLI reports an unknown model at exit 0.
- `scripts/capture_external_shapes.py` hands OpenCode its key as `OPENCODE_API_KEY`, the variable
  the CLI reads (it used `OPENCODE_ZEN_API_KEY`, which the CLI ignores), and runs it with the
  product's isolation, apart from the operator's config, plugins and stored sign-ins.
  `CAPTURE_MODEL_OPENCODE` picks the model for a key that does not cover the default one.
  For Codex it accepts the ChatGPT sign-in in `CODEX_AUTH_JSON` instead of an API key, and it
  retries the removal of the temporary Codex home, which failed while a plugin download was
  still writing into it.

### Docs

#### Evals

- Allow a disclosed operator-run labelling server by @alexhawat with @claude in [#2179](https://github.com/alexhawat/mergeCraft/pull/2179)
- Note live detection refusal in live README by @alexhawat in [#1922](https://github.com/alexhawat/mergeCraft/pull/1922)

#### Other

- Check the workflow inventory against declared jobs by @alexhawat in [#2082](https://github.com/alexhawat/mergeCraft/pull/2082)
- Generate exit codes, credential and redaction lists and run the Quickstart by @alexhawat in [#2081](https://github.com/alexhawat/mergeCraft/pull/2081)
- Generate the config reference and correct two statements by @alexhawat in [#1920](https://github.com/alexhawat/mergeCraft/pull/1920)
- Repair links in the moved changelog archive by @alexhawat with @claude in [#1864](https://github.com/alexhawat/mergeCraft/pull/1864)
- Move process documents and update path references by @alexhawat in [#1861](https://github.com/alexhawat/mergeCraft/pull/1861)
- Remove archived process records (batch 1) by @alexhawat in [#1845](https://github.com/alexhawat/mergeCraft/pull/1845)
- Remove archived process records (batch 2) by @alexhawat in [#1846](https://github.com/alexhawat/mergeCraft/pull/1846)
- Stop documenting commands outside the supported surface (cut, part 4a) by @alexhawat with @claude in [#1825](https://github.com/alexhawat/mergeCraft/pull/1825)

### Internal

#### Action

- Pin self-review to verified manifest 4ac1d847 by @mergecraft-reviewer and @github-actions in [#2117](https://github.com/alexhawat/mergeCraft/pull/2117)
- Prepare verified image manifest ef408b67 by @alexhawat with @mergecraft-reviewer and @github-actions in [#2116](https://github.com/alexhawat/mergeCraft/pull/2116)
- Pin self-review to verified manifest e383142d by @mergecraft-reviewer and @github-actions in [#2112](https://github.com/alexhawat/mergeCraft/pull/2112)
- Prepare verified image manifest b107b8ec by @alexhawat with @mergecraft-reviewer and @github-actions in [#2111](https://github.com/alexhawat/mergeCraft/pull/2111)
- Pin self-review to verified manifest b5d4f0d8 by @mergecraft-reviewer and @github-actions in [#2055](https://github.com/alexhawat/mergeCraft/pull/2055)
- Prepare verified image manifest f9c032ed by @alexhawat with @mergecraft-reviewer and @github-actions in [#2054](https://github.com/alexhawat/mergeCraft/pull/2054)
- Pin self-review to verified manifest 185c95c3 by @mergecraft-reviewer and @github-actions in [#2021](https://github.com/alexhawat/mergeCraft/pull/2021)
- Prepare verified image manifest b68a714f by @alexhawat with @mergecraft-reviewer and @github-actions in [#2020](https://github.com/alexhawat/mergeCraft/pull/2020)
- Pin self-review to verified manifest a4fe3753 by @mergecraft-reviewer and @github-actions in [#2010](https://github.com/alexhawat/mergeCraft/pull/2010)
- Prepare verified image manifest 7d491a15 by @alexhawat with @mergecraft-reviewer and @github-actions in [#2002](https://github.com/alexhawat/mergeCraft/pull/2002)
- Pin self-review to verified manifest 19dfc9b0 by @mergecraft-reviewer and @github-actions in [#1991](https://github.com/alexhawat/mergeCraft/pull/1991)
- Prepare verified image manifest 48c4b002 by @alexhawat with @mergecraft-reviewer and @github-actions in [#1990](https://github.com/alexhawat/mergeCraft/pull/1990)
- Pin self-review to verified manifest ffe74747 by @mergecraft-reviewer and @github-actions in [#1901](https://github.com/alexhawat/mergeCraft/pull/1901)
- Prepare verified image manifest b9cd0ece by @alexhawat with @mergecraft-reviewer and @github-actions in [#1900](https://github.com/alexhawat/mergeCraft/pull/1900)
- Pin self-review to verified manifest 3f6f3030 by @mergecraft-reviewer and @github-actions in [#1873](https://github.com/alexhawat/mergeCraft/pull/1873)
- Prepare verified image manifest 8701d9a5 by @alexhawat with @mergecraft-reviewer and @github-actions in [#1872](https://github.com/alexhawat/mergeCraft/pull/1872)
- Pin self-review to verified manifest a6c6abab by @mergecraft-reviewer and @github-actions in [#1857](https://github.com/alexhawat/mergeCraft/pull/1857)
- Prepare verified image manifest 238279f9 by @alexhawat with @mergecraft-reviewer and @github-actions in [#1856](https://github.com/alexhawat/mergeCraft/pull/1856)
- Pin self-review to verified manifest cbdb6904 by @mergecraft-reviewer and @github-actions in [#1838](https://github.com/alexhawat/mergeCraft/pull/1838)
- Prepare verified image manifest 3ccbb75a by @alexhawat with @mergecraft-reviewer and @github-actions in [#1837](https://github.com/alexhawat/mergeCraft/pull/1837)

#### Deps

- Bump types-jsonschema from 4.26.0.20261006 to 4.26.0.20261224 by @dependabot and @claude in [#2096](https://github.com/alexhawat/mergeCraft/pull/2096)
- Bump the github-actions-patch-minor group across 1 directory with 2 updates by @dependabot and @claude in [#2097](https://github.com/alexhawat/mergeCraft/pull/2097)
- Bump the python-patch-minor group with 8 updates by @dependabot and @claude in [#2095](https://github.com/alexhawat/mergeCraft/pull/2095)
- Bump the agent-clis-patch-minor group in /docker/agent-clis with 4 updates by @dependabot and @claude in [#2094](https://github.com/alexhawat/mergeCraft/pull/2094)
- Bump ruff from 0.17.7 to 0.17.8 in the python-ruff group by @alexhawat with @dependabot in [#1877](https://github.com/alexhawat/mergeCraft/pull/1877)
- Bump the github-actions-patch-minor group across 2 directories with 3 updates by @alexhawat with @dependabot in [#1880](https://github.com/alexhawat/mergeCraft/pull/1880)
- Bump the agent-clis-patch-minor group in /docker/agent-clis with 4 updates by @alexhawat with @dependabot in [#1878](https://github.com/alexhawat/mergeCraft/pull/1878)
- Bump python from `b295aff` to `4d84f2a` in /docker by @alexhawat with @dependabot in [#1876](https://github.com/alexhawat/mergeCraft/pull/1876)
- Bump golang from `d428728` to `d545147` in /docker by @alexhawat with @dependabot in [#1875](https://github.com/alexhawat/mergeCraft/pull/1875)
- Bump logfire from 6.2.0 to 6.3.0 in the python-tracing group by @alexhawat with @dependabot in [#1874](https://github.com/alexhawat/mergeCraft/pull/1874)
- Bump the python-patch-minor group with 13 updates by @alexhawat with @dependabot in [#1879](https://github.com/alexhawat/mergeCraft/pull/1879)
- Update katex to 0.18.2 in the local analyzers by @alexhawat with @claude in [#1816](https://github.com/alexhawat/mergeCraft/pull/1816)

#### History

- Restore the review history index in a job without secrets by @alexhawat with @claude in [#2170](https://github.com/alexhawat/mergeCraft/pull/2170)
- Remove orphaned LOOKUP_BUDGET_S docstring (D87) by @alexhawat in [#2114](https://github.com/alexhawat/mergeCraft/pull/2114)

#### Review

- Record Codex backup split sizing by @alexhawat with @claude in [#2156](https://github.com/alexhawat/mergeCraft/pull/2156)
- Remove the advisory Claude Sonnet reviewer by @alexhawat with @claude in [#2088](https://github.com/alexhawat/mergeCraft/pull/2088)
- Drop the Claude Sonnet backup from the self-review by @alexhawat with @claude in [#2053](https://github.com/alexhawat/mergeCraft/pull/2053)
- Align promotion coverage and split range inventory by @alexhawat in [#2049](https://github.com/alexhawat/mergeCraft/pull/2049)
- Calibrate split sizing with dense historical parts by @alexhawat in [#1971](https://github.com/alexhawat/mergeCraft/pull/1971)
- Record measured primary split sizing by @alexhawat in [#1950](https://github.com/alexhawat/mergeCraft/pull/1950)
- Enable shadow planning on test by @alexhawat in [#1908](https://github.com/alexhawat/mergeCraft/pull/1908)
- Raise the review token budget to 24M by @alexhawat with @claude in [#1828](https://github.com/alexhawat/mergeCraft/pull/1828)
- Review a large promotion in parts by @alexhawat with @claude in [#1806](https://github.com/alexhawat/mergeCraft/pull/1806)
- Raise this repository's review token budget to 16M by @alexhawat with @claude in [#1789](https://github.com/alexhawat/mergeCraft/pull/1789)

#### Other

- Parse recorded Codex and OpenCode streams by @alexhawat in [#1984](https://github.com/alexhawat/mergeCraft/pull/1984)
- Remove the temporary promotion check by @alexhawat with @claude in [#1818](https://github.com/alexhawat/mergeCraft/pull/1818)
- Remove tests of commands outside the supported surface (cut, part 1/6) by @alexhawat with @claude in [#1805](https://github.com/alexhawat/mergeCraft/pull/1805)
- Turn on promotion credit for test by @alexhawat with @claude in [#1841](https://github.com/alexhawat/mergeCraft/pull/1841)
- Make trace_sink_region module-private (D84) by @alexhawat in [#2051](https://github.com/alexhawat/mergeCraft/pull/2051)
- Remove dead private constants \_PACKET_DIR_ENV and _REVIEW_MODES (D83) by @alexhawat in [#2011](https://github.com/alexhawat/mergeCraft/pull/2011)
- Add Codex and OpenCode recordings by @alexhawat with @claude in [#1980](https://github.com/alexhawat/mergeCraft/pull/1980)
- Drive the editor in a browser and pin the draft rule by @alexhawat in [#2073](https://github.com/alexhawat/mergeCraft/pull/2073)
- Cover approval mutation survivors from promotion by @alexhawat in [#1989](https://github.com/alexhawat/mergeCraft/pull/1989)
- Drop unused e2e_proof glob helpers (D81) by @alexhawat in [#1884](https://github.com/alexhawat/mergeCraft/pull/1884)
- Hoist trufflehog resolve_repo_relative_path import by @alexhawat in [#2174](https://github.com/alexhawat/mergeCraft/pull/2174)
- Drop unused DEFAULT_PREP_TIMEOUT_S from types \__all__ (D85) by @alexhawat in [#2079](https://github.com/alexhawat/mergeCraft/pull/2079)
- Merge 0.1.0a9 back by @alexhawat with @mergecraft-reviewer, @github-actions and @claude in [#1792](https://github.com/alexhawat/mergeCraft/pull/1792)
- Untrack generated artefacts and share skill packages by @alexhawat in [#1865](https://github.com/alexhawat/mergeCraft/pull/1865)
- Record durations for the tests added since the last run by @alexhawat with @claude in [#1820](https://github.com/alexhawat/mergeCraft/pull/1820)
- Run the live collector checks again by @alexhawat with @claude in [#2115](https://github.com/alexhawat/mergeCraft/pull/2115)
- Drop unused re-exports from utils/__init__ (D86) by @alexhawat in [#2099](https://github.com/alexhawat/mergeCraft/pull/2099)
- Deduplicate YAML loading in auth_manifest (D82) by @alexhawat in [#1953](https://github.com/alexhawat/mergeCraft/pull/1953)
- Wait for the editor to display the save conflict by @alexhawat in [#2087](https://github.com/alexhawat/mergeCraft/pull/2087)
- Issue loopback certificates with explicit key identifiers by @alexhawat in [#2080](https://github.com/alexhawat/mergeCraft/pull/2080)
- Run the pinned Chromium shell on supported Ubuntu 24.04 by @alexhawat in [#2077](https://github.com/alexhawat/mergeCraft/pull/2077)
- Require explicit collection outcomes in reviews and integrations by @alexhawat in [#2076](https://github.com/alexhawat/mergeCraft/pull/2076)
- Check analyzer, CI and CLI collections explicitly by @alexhawat in [#2075](https://github.com/alexhawat/mergeCraft/pull/2075)
- Check 3.11 early and run the full integration suite nightly by @alexhawat in [#2070](https://github.com/alexhawat/mergeCraft/pull/2070)
- Enforce permanent case replay and guard checks by @alexhawat in [#2072](https://github.com/alexhawat/mergeCraft/pull/2072)
- Exercise malformed commit patches through the real writer by @alexhawat in [#2066](https://github.com/alexhawat/mergeCraft/pull/2066)
- Exercise workflow, evaluation and SARIF contracts and lower test ratchets by @alexhawat in [#2074](https://github.com/alexhawat/mergeCraft/pull/2074)
- Bind terminal review fixtures to real clean checkouts by @alexhawat in [#2067](https://github.com/alexhawat/mergeCraft/pull/2067)
- Count Git preview rows by line feed in coverage checks by @alexhawat in [#2064](https://github.com/alexhawat/mergeCraft/pull/2064)
- Flag near variants of vacuous asserts and pin rule names by @alexhawat in [#2065](https://github.com/alexhawat/mergeCraft/pull/2065)
- Explain changed tests and fall back for unmapped inputs by @alexhawat in [#2059](https://github.com/alexhawat/mergeCraft/pull/2059)
- Settle the asserts recorded in the honesty baseline by @alexhawat with @claude in [#2018](https://github.com/alexhawat/mergeCraft/pull/2018)
- Flag the family of conditional asserts and settle the half-run ones by @alexhawat with @claude in [#2016](https://github.com/alexhawat/mergeCraft/pull/2016)
- Run security checks on test, warn on unreadable bypass, bound downloads by @alexhawat with @claude in [#2015](https://github.com/alexhawat/mergeCraft/pull/2015)
- Make conditional asserts always check something by @alexhawat in [#1925](https://github.com/alexhawat/mergeCraft/pull/1925)
- Run docs checks on test and reuse promotion results by @alexhawat in [#1924](https://github.com/alexhawat/mergeCraft/pull/1924)
- Expect merge commits only on test and main by @alexhawat with @claude in [#1911](https://github.com/alexhawat/mergeCraft/pull/1911)
- Cut text-only tests and type-check modified test files by @alexhawat in [#1887](https://github.com/alexhawat/mergeCraft/pull/1887)
- Clear the leftovers the promotion review found by @alexhawat with @claude in [#1835](https://github.com/alexhawat/mergeCraft/pull/1835)
- Sync main into test and finish the cut cleanups by @alexhawat with @claude in [#1831](https://github.com/alexhawat/mergeCraft/pull/1831)
- Remove tests of the packages outside the supported surface (cut, part 3/6) by @alexhawat with @claude in [#1822](https://github.com/alexhawat/mergeCraft/pull/1822)
- Remove the other tests of commands outside the supported surface (cut, part 2/6) by @alexhawat with @claude in [#1819](https://github.com/alexhawat/mergeCraft/pull/1819)
- Make conditional asserts unconditional in group C2 by @alexhawat in [#1803](https://github.com/alexhawat/mergeCraft/pull/1803)
- Make conditional asserts unconditional in group C1 by @alexhawat in [#1801](https://github.com/alexhawat/mergeCraft/pull/1801)
- Make conditional asserts unconditional in group B by @alexhawat in [#1798](https://github.com/alexhawat/mergeCraft/pull/1798)
- Make conditional asserts unconditional in group A by @alexhawat in [#1796](https://github.com/alexhawat/mergeCraft/pull/1796)
- Remove fixed sleeps and swallowed exceptions by @alexhawat in [#1795](https://github.com/alexhawat/mergeCraft/pull/1795)
- Ratchet test honesty and refuse broad raises by @alexhawat in [#1794](https://github.com/alexhawat/mergeCraft/pull/1794)
- Dirty stamp, wheel from the import closure, dependency ranges by @alexhawat in [#1779](https://github.com/alexhawat/mergeCraft/pull/1779)

- This repository's Codex backup review works again. It now uses GPT-6.1 Terra, because
  Codex no longer accepts GPT-5.6 Terra with a ChatGPT login.
- Claude no longer reviews this repository's pull requests. DeepSeek V4.1 Flash runs
  first and Codex is the only backup. When neither reaches a verdict, the
  `mergecraft review` check fails closed. The advisory Claude Sonnet 5.5 review of
  pull requests into `main` is gone, and `ANTHROPIC_OPUS_API_KEY` is no longer read.
- `make lint` finds more tests that can pass without checking anything: an `or` that may skip
  its check, a `return` before a later assert, an assert after a `raise` or in a helper that
  is never used, a check of every item of a possibly empty collection, and a guarded
  `pytest.fail()` as the only check. 106 such places now check their result in every case.
  The remaining ones are listed in `scripts/test_honesty_baseline.json`, which can only
  shrink. See [Test honesty lint](docs/test-honesty.md).
- Pull requests into `test` run bandit, actionlint, zizmor and changed tests
  on Python 3.14. The approval-gate mutation run is part of promotion.
- The ruleset drift check says when it could not read a bypass list: a warning on
  the run and a line in its summary. `--require-bypass` makes that exit code 2.
- Artifact downloads in the workflows have a time limit and one retry, except one
  manually started job that has only the limit. A push to `main` also reuses the
  promotion's static checks, integration suite and "mutation run not needed"
  verdict for the identical tree, and its summary says why when it cannot.
- `make hygiene-check` counts a document as read only when a file reachable from
  `README.md` or from code names its path. The changelog, `llms.txt`, shared file
  names and documents that only name each other no longer count.
- Reviews of this repository may use 24M tokens per run instead of 8M (`runBounds.tokenBudget` in
  `.mergecraft/config.yaml`). Larger pull requests ran out just before full coverage and ended
  without a verdict. The default for other repositories is unchanged.

### Other

- Flag always-true literal comparisons and skips before the first assertion by @alexhawat in [#2085](https://github.com/alexhawat/mergeCraft/pull/2085)
- Reject punctuated placeholders in campaign resolver names by @alexhawat in [#2083](https://github.com/alexhawat/mergeCraft/pull/2083)
- CI speedup: lighter test tier and sharded promotion coverage by @alexhawat in [#2019](https://github.com/alexhawat/mergeCraft/pull/2019)
- Remove obsolete x/net image waivers for #1885 by @alexhawat in [#1888](https://github.com/alexhawat/mergeCraft/pull/1888)
- Resolve #1885 conflicts in pyproject.toml and uv.lock by @alexhawat with @claude and @cursoragent in [#1886](https://github.com/alexhawat/mergeCraft/pull/1886)
- split-review: select part counts from measured completion by @alexhawat in [#1870](https://github.com/alexhawat/mergeCraft/pull/1870)
- opencode: deny web search during reviews by @alexhawat with @claude in [#1867](https://github.com/alexhawat/mergeCraft/pull/1867)
- Enforce split review policy from the pinned target base by @alexhawat in [#1859](https://github.com/alexhawat/mergeCraft/pull/1859)
- Restore manual split review opt-in on test by @alexhawat in [#1858](https://github.com/alexhawat/mergeCraft/pull/1858)
- docker: replace npm bundled http-cache-semantics with 4.3.0 by @alexhawat with @claude in [#1853](https://github.com/alexhawat/mergeCraft/pull/1853)
- Remove redundant \_resolved_within_root wrapper in instruction_discovery by @alexhawat in [#1851](https://github.com/alexhawat/mergeCraft/pull/1851)
- P1a · Add default-off split review settings by @alexhawat in [#1842](https://github.com/alexhawat/mergeCraft/pull/1842)
- action: keep main's image digest for the promotion by @alexhawat with @claude in [#1800](https://github.com/alexhawat/mergeCraft/pull/1800)

## 0.1.0a9

### Deprecated

- Import `AXIS_ORDER`, `AttentionAxis`, `AttentionLevel`, `AxisVerdict`, `MergeAttentionSection`
  and `VerdictSource` from `mergecraft.merge_attention.types`. The package-level imports
  remain available until the next major release.

### Security

- Reviews identify opaque files with no readable text while preserving approval
  and coverage decisions. Cursor Cloud declines workflow and repository dispatch.
  Diagnostics mask more credential options and preserve unrelated arguments.
- The Action and analyzer images replace the http-cache-semantics 4.2.0 bundled with npm
  11.19.1 by the fixed 4.3.0, pinned by checksum, which clears CVE-2026-93750 from the image
  scans. npm's own range accepts it, and the replacement goes once the pinned npm bundles the
  fix.
- Local diff materialization and remote `--repo` acquisition run no repository-selected filter
  command, and the hosted editor's outbound my-ci client's refusals (address and loopback rule,
  no redirects, no proxy environment, 2 MiB answer cap, 10 second timeout, and `--my-ci` refused
  with `--hosted`) are recorded with enforcing tests in `docs/THREAT-MODEL.md`.
- Local review's working-tree status reporting, dependency-prep check and analyzer baseline
  checkout, and the reviewer's git, checkout and cross-repository tools run no repository-selected
  filter command. The hosted Action keeps its existing filter behavior.
- Brokered Codex runs now hand the per-run throwaway bearer to the CLI as
  `CODEX_API_KEY`, the environment variable Codex 0.174 uses for API-key
  sign-in, instead of `OPENAI_API_KEY`. The live key stays out of the Codex
  process, its `$CODEX_HOME` files and the logs; `CODEX_API_KEY` is stripped,
  redacted, rejected on fork heads and listed wherever credentials are, and
  the written `shell_environment_policy` keeps commands Codex starts from
  inheriting either variable. Subscription logins and non-brokered paths are
  unchanged.
- CLI credential options (`curl -u`/`--user`/`--proxy-user`, `wget --password=`/`--http-password=`/`--proxy-password=`) and URL userinfo passwords (`scheme://user:password@host`, for any scheme) are redacted by `redact_secrets` even when a shell word joins quoted and unquoted pieces, carries backslash-escaped characters, or a URL password contains quotes; the option, scheme, user and host stay readable, and scp-style git remotes, passwordless URIs, emails and package ids stay untouched.
- The repo-native `npm install` now uses mergeCraft's fixed npm registry, empty user/global configuration files in the run temp directory and an allow-listed environment without runner tokens or `npm_config_*`; it runs in a scratch directory holding only `package.json` and the lockfile and moves `node_modules` into the checkout, so a checkout `.npmrc` cannot choose a registry, and manifests or lockfiles whose dependency sources resolve outside that registry are skipped.
- Gemini reviews run again with the pinned Gemini CLI, and the reviewed tree cannot instruct or
  configure the run. The CLI refused every run in a folder it did not trust. mergeCraft now
  passes the CLI's flag for that and closes what a trusted folder would otherwise allow:
  project env files, skills, hooks and extra MCP servers are switched off in the settings
  mergeCraft writes, the built-in write, shell and web tools are excluded under the setting
  the pinned CLI reads (the earlier one was no longer honoured), files named in `.gitignore`
  or `.geminiignore` are not hidden from the reviewer, and the instructions go on stdin with
  `@` escaped, so the CLI pulls no file into the prompt. The CLI loads a `GEMINI.md` and a
  `.gemini/` folder as its own instructions and configuration, and that cannot be switched
  off, so the Gemini reviewer is not used on a tree that holds them: a run is refused, and the
  review falls to the next configured reviewer, when the repository holds a `GEMINI.md`
  anywhere, the working directory a `.gemini/`, or the working directory or a parent a
  `.gemini/.env`. The same rule is applied before mergeCraft checks out another commit during
  a Gemini run and again when the run ends: a result from a run in which such a file was on
  disk is discarded, a refused run cannot publish, and other reviewers on the same checkout
  are not held back. A Gemini run is also refused when the installed CLI is not the verified
  version (0.70.0). See [Review checks](docs/REVIEW-CHECKS.md) and
  [Troubleshooting](docs/troubleshooting.md).
- With the Action's `cwd:` input set to a subdirectory, an instruction file the pull request
  changed there is shown to every reviewer as evidence, never as an instruction. The list of
  changed files is repository-relative and was compared with paths relative to the
  subdirectory, so such a file was rendered as a repository instruction, and a change to a
  file of the same name at the repository root fenced the unchanged one in the subdirectory.
- A run that names a pull request it could not load treats every instruction file as
  evidence.
- An instruction or skill file reached through a symbolic link is treated as changed by the
  pull request when the link, any link on the way, the file it points to or a directory that
  holds one of them (a submodule, say) is changed. Its text is then shown to the reviewer as
  evidence, never as an instruction. A link that leaves the checkout or does not resolve is not
  read.
- A model-chain attempt that fails no longer leaves its secondary reviewers' findings and runs
  behind. The next attempt publishes only what it produced, and a required reviewer must run in
  the attempt whose verdict is published.
- An analyzer that fails while the base commit is analysed no longer stops the analyzer
  pipeline. Only that analyzer loses the comparison with the base, the run says the comparison
  is incomplete, and every analyzer's findings on the pull request are still reported.
  Analyzer output that cannot be parsed is reported as a tool error, not as a clean scan.
- `mergecraft review` withholds more credential files from the diff it sends to the provider:
  `.netrc`, `.npmrc`, `.pypirc`, `.git-credentials`, SSH private keys, key and keystore files
  (`.pem`, `.key`, `.p12`, ...) and `id_rsa*`-style key names, cloud and container credential
  files, `service-account*.json` and `secrets.*` data files (`secrets.prod.yaml` too), whatever
  trailing spaces or dots the name carries. A file with such a name is withheld when it is
  untracked, staged or added on the branch under review; one already present at the comparison
  base is reviewed as before. A file whose name is not valid UTF-8 is withheld too, since its
  name cannot be checked. The review names each withheld path. `mergecraft auth` refuses to
  write a `.env` or a `.gitignore` that is a symbolic link.
- A pull request whose every changed file is ignored by `review.ignorePaths` is still judged by
  the repository's policy. The agent review is skipped as before; a blocking policy rule is
  reported and fails the `mergecraft-approval` check. When the policy cannot be read from the
  pull request's base commit there, the review runs instead.
- A pull request that `review.fastPath` skips or sends to the `lite` tier is still judged by the
  repository's policy: a blocking rule fails the `mergecraft-approval` check. When the policy
  cannot be evaluated on the pull request's complete file list, the full review runs instead.
- A re-approval and a draft `lite` run evaluate the repository's policy on the complete list
  of changed paths before they finish without a full review. A re-approval is used only when
  the policy was evaluated and matched nothing; otherwise the pull request gets the normal
  review. A draft with a blocking rule fails both checks, also when the capped review is
  switched off or unavailable. A draft whose policy cannot be evaluated ends inconclusive; on
  a `pull_request` event this includes the default shallow checkout, which `fetch-depth: 0`
  or `pull_request_target` avoids.
- Reviewer CLIs no longer load instruction, settings, hook or skill files from the reviewed tree.
  Claude Code runs with `--setting-sources user` and `--strict-mcp-config`; Codex writes
  `project_doc_max_bytes = 0`, `skills.include_instructions = false` and `model_instructions_file`
  into its isolated config and refuses a CLI older than 0.174.0; OpenCode already disables project
  configuration. The minimal workflow checks out the pull request's base commit on `pull_request`.
- A `workflow_dispatch` run takes the trust tier of the pull request it names: a bound fork head or
  an unbound named pull request is untrusted, a bound same-repository pull request is trusted, and
  a dispatch naming none stays trusted; analyzer egress policy follows the same rule.
- The SSRF guard refuses the shared address space `100.64.0.0/10`, non-global addresses and their
  IPv4-mapped and abbreviated numeric forms; the threat model moves the range to the refused list
  and records the remaining DNS-shared-address limitation as a known gap.

### Added

#### Evals

- Campaign dry run; bind prereleases once a result exists by @alexhawat in [#1750](https://github.com/alexhawat/mergeCraft/pull/1750)
- Live detection eval (mining, replay, scoring, compare) by @alexhawat in [#1743](https://github.com/alexhawat/mergeCraft/pull/1743)
- Constraint-based trajectory checks and false-block reporting by @alexhawat in [#1724](https://github.com/alexhawat/mergeCraft/pull/1724)

#### Friend

- Ranked Needs a decision view for my-ci queues by @alexhawat in [#1729](https://github.com/alexhawat/mergeCraft/pull/1729)
- Contract 2 with full-roster my-ci pipelines and preview by @alexhawat in [#1696](https://github.com/alexhawat/mergeCraft/pull/1696)
- Connect the local editor to a my-ci installation by @alexhawat in [#1695](https://github.com/alexhawat/mergeCraft/pull/1695)

- `make -C evals campaign-dry-run OUT=<dir>` exercises the operator detection-campaign runbook
  end to end on a synthetic campaign at the release bar's size outside the checkout and stops on
  the gate's synthetic refusal. The campaign runner accepts `--synthetic-review` only for a
  protocol, campaign id and case ids marked synthetic, and the runbook pins the frozen label
  receipt hash in the manifest and refreshes the protocol after adjudication.

- Pull request review artifacts (prototype, GitHub public preview): opt in with
  `review.artifacts: true` or the `review_artifacts` Action input and each
  published review is attached to the pull request's Artifacts tab as one
  self-contained, escaped `embedded_html` document named `mergecraft-review`,
  pinned to the reviewed head commit via `commit_oid`. It renders the verdict,
  callout tier, pre-merge checks, all findings grouped by severity, analyzer
  findings and disposition ledger, CI-sourced findings, coverage and run
  details from the existing evidence packet. CI failure clusters and mutation
  evidence are not in the packet schema and are named as gaps. Off by default;
  publishing is best effort after formal review publication and any HTTP or
  render failure is skipped without changing the review or its checks. See
  `docs/pr-artifacts.md`.

- Hosted editor, contract 2: a my-ci pipeline can hold reviewers in parallel as well as in
  sequence, each with a lens, a "required" flag and a timeout; pipelines stored in the earlier
  shape are read unchanged. The page gets a catalog of models, lenses and starter templates; a
  template applied to a my-ci repository asks for a credential name per slot. A preview shows
  whether my-ci would skip a pull request and which reviewers would run, in which order and with
  which model first, without a model call, and my-ci can be asked to run the saved pipeline. A
  pipeline that starts with a free-tier model shows a warning. A host must speak contract 2.

- `mergecraft friend --my-ci URL`: connects the local editor to a my-ci installation with an
  agent token, read from `MERGECRAFT_MY_CI_TOKEN` or a prompt and kept in memory only.
  Repositories my-ci reviews are marked **runs on my-ci** and open with the pipeline my-ci will
  run; my-ci settings and reviewers are saved through my-ci's agent API, base-config changes
  through the existing save targets. Keys are shown as stored or missing and are set in my-ci's
  own tab.

- `jev.thresholdsByModel`: Jev confidence floors can be set per decision model, beside the
  shared `jev.thresholds`. A model without an entry reads the shared value, the map is empty
  by default, and the pinned `jev.model` is unchanged, so existing configs behave as before.
  `mergecraft jev set thresholdsByModel.<model-id>.<name> <value>` writes one entry and
  `mergecraft jev status` lists them. No per-model value is calibrated yet (#1645).

### Fixed

#### CI

- Accept a manifest commit promoted together with its pin by @alexhawat with @claude in [#1787](https://github.com/alexhawat/mergeCraft/pull/1787)
- Unblock the promotion: evals type check, a macOS-only test failure, a code-scanning false positive by @alexhawat with @claude in [#1731](https://github.com/alexhawat/mergeCraft/pull/1731)

#### Friend

- Read the preview's key state from my-ci's blockers by @alexhawat with @claude in [#1773](https://github.com/alexhawat/mergeCraft/pull/1773)
- Keep hosted drafts and say what a save did by @alexhawat with @claude in [#1772](https://github.com/alexhawat/mergeCraft/pull/1772)
- Accept my-ci's preview pull without paths by @alexhawat with @claude in [#1738](https://github.com/alexhawat/mergeCraft/pull/1738)
- Keep exception text out of contract refusals by @alexhawat in [#1703](https://github.com/alexhawat/mergeCraft/pull/1703)
- Accept my-ci contracts 1 and 2 and unlink the hosted socket by @alexhawat in [#1701](https://github.com/alexhawat/mergeCraft/pull/1701)
- Drop the redundant chmod on the hosted socket by @alexhawat with @claude in [#1702](https://github.com/alexhawat/mergeCraft/pull/1702)

#### Review

- Withdraw own stale change requests; foreign checks never block by @alexhawat in [#1777](https://github.com/alexhawat/mergeCraft/pull/1777)
- Count a directly posted verdict as a review run by @alexhawat with @claude in [#1776](https://github.com/alexhawat/mergeCraft/pull/1776)
- Protect local review tools and checks from repository filters by @alexhawat in [#1759](https://github.com/alexhawat/mergeCraft/pull/1759)
- Make completeness signals fail closed by @alexhawat in [#1760](https://github.com/alexhawat/mergeCraft/pull/1760)
- Evaluate policy before re-approval and draft lite runs by @alexhawat with @claude in [#1720](https://github.com/alexhawat/mergeCraft/pull/1720)
- Ignore an earlier pull request's runs on a reused head branch by @alexhawat with @claude in [#1715](https://github.com/alexhawat/mergeCraft/pull/1715)
- Publish refused change requests; unblock init by @alexhawat with @claude in [#1707](https://github.com/alexhawat/mergeCraft/pull/1707)

#### Security

- Preserve Codex responses and refuse WebSocket upgrade by @alexhawat in [#1771](https://github.com/alexhawat/mergeCraft/pull/1771)
- Isolate reviewer CLIs from the reviewed tree by @alexhawat in [#1751](https://github.com/alexhawat/mergeCraft/pull/1751)
- Close review-input gaps found by verification by @alexhawat with @claude in [#1706](https://github.com/alexhawat/mergeCraft/pull/1706)

#### Other

- Bind checkout to the head a pull request run was started for by @alexhawat with @claude in [#1709](https://github.com/alexhawat/mergeCraft/pull/1709)
- Go 1.27.5 rebuild, login/passwd pins, gh x/net waivers by @alexhawat with @claude in [#1775](https://github.com/alexhawat/mergeCraft/pull/1775)
- Trace and audit Claude Code runs from the stream the CLI sends by @alexhawat with @claude in [#1732](https://github.com/alexhawat/mergeCraft/pull/1732)
- Harden local diff path and editor safety by @alexhawat in [#1764](https://github.com/alexhawat/mergeCraft/pull/1764)
- Bump python base and pin util-linux for OS CVEs by @alexhawat with @claude in [#1710](https://github.com/alexhawat/mergeCraft/pull/1710)
- Mine all changed paths and cover live detection surface by @alexhawat in [#1745](https://github.com/alexhawat/mergeCraft/pull/1745)
- Run Gemini reviews again without taking instructions from the reviewed tree by @alexhawat with @claude in [#1737](https://github.com/alexhawat/mergeCraft/pull/1737)
- Render score questions with SDK-required criteria key by @alexhawat in [#1770](https://github.com/alexhawat/mergeCraft/pull/1770)
- Redact joined shell words and quoted passwords by @alexhawat in [#1763](https://github.com/alexhawat/mergeCraft/pull/1763)
- Keep catalog-pins exit 1 for stale copies only by @alexhawat with @claude in [#1697](https://github.com/alexhawat/mergeCraft/pull/1697)
- Drop unfinished-review drafts from findings; per-model Jev floors by @alexhawat with @claude in [#1714](https://github.com/alexhawat/mergeCraft/pull/1714)
- Derive Dependabot-moved tool pins from their source by @alexhawat with @claude in [#1693](https://github.com/alexhawat/mergeCraft/pull/1693)

- Hosted editor: the preview reads a my-ci reviewer's key as missing only when my-ci reports it
  missing, so a stored key no longer reads `missing` there while the pipeline page says it is
  stored.
- Hosted editor: cancelling **Set key** no longer throws the unsaved draft away, and storing a
  key keeps it. A save names what it did (with the pull request's number and address) instead of
  reporting the page's own write as a change made elsewhere, and the host is told when nothing is
  unsaved any more. A refused my-ci setting keeps the typed value with the reason beside the
  field. The preview lists the verifier and says so when the configuration names no reviewer, and
  an agent card is tall enough for every line on it.

- A review run that never picked a mode and posted its verdict with `create_pull_request_review`
  is recorded as a Review, as one that used `submit_review_verdict` already was. Its accepted
  approval now counts for `mergecraft-approval`, which used to read `neutral` with "no accepted
  review verdict for this commit" beside a review that approved.
- A documentation-only or image-only promotion pull request no longer uploads a `ci-tree-proof`
  artifact without a coverage artifact, and tree reuse requires the matching promotion run's
  non-expired `mergecraft-coverage-json` artifact. The promotion guard compares the built
  commit rather than `GITHUB_SHA` (the default-branch tip on `workflow_run`), and the
  `workflow_run` candidate check resolves the built commit's first parent as its base.
- Claude Code reviews are traced and audited from the stream the CLI really sends. A run now
  opens one `provider.call` / `llm.call` pair per model message and one `tool.call` span per
  tool call (a failed tool result marks its span failed; sub-agent messages sit under the Task
  call that started them), and every Read, Glob or Grep the reviewer makes reaches the
  read-boundary audit. Before, the handler waited for streaming-API events that
  `claude --print --output-format stream-json` does not send, so a real run produced no such
  spans and the audit saw no reads. A Grep search pattern is no longer taken for a path, and a
  read of the run's own saved tool results (the CLI writes large results to its config
  directory and the model reads them back) is recorded but not reported as outside the
  checkout; anything else there, another session's results included, still is. Token totals
  and cost are unchanged for a run that ends with a `result`; a run cut short now reports the
  usage of the messages it did receive.
- The `mergecraft-approval` conclusion has one source: `decide_approval` owns both the re-approval carry-over and the merge-group proof, so no other path can write an approval `success`. A run resets `mergecraft-approval` to `in_progress` on its bound head before triage (the merge-group job does the same on its layer head), then updates that same pending check-run to its terminal conclusion instead of leaving it pending; a failed reset post is logged and recorded in the run record without changing the final check-runs.
- A review scope binding is valid for one head only: `establish_review_scope` refuses a different head, naming both short SHAs, clears the earlier binding and fails closed as unbound instead of publishing an approval on a superseded commit.
- Read coverage counts lines: a changed hunk counts as read only when every added line in it lies in an observed read range, and a partly read hunk is reported with its unread added-line spans; hunks without added lines still use their diff section.
- Analyzer output at exit 0 that cannot be parsed by any parser exception is a `tool-error` with a generic reason and makes the scan `incomplete`, never clean; empty output, clean scans and non-zero exits keep their existing classification.
- An object-form review anchor 422 (`pull_request_review_thread.line`) keeps every anchorable inline comment and demotes only the ones that cannot anchor; a second refusal falls back to a body-only review with `publicationIncomplete`. A run whose published review is missing recorded findings inline now ends `inconclusive` (exit 20), with a neutral completion check and no approval `success`.
- A review that stops before the reviewer states a result (a token budget ran out, the
  provider failed) no longer reports what the reviewer had drafted as findings. Those entries
  were listed under "Change-scoped findings" with a severity and a location, counted by the
  approval decision, and handed to publishers in the evidence packet and in the incomplete
  `--json` report; one of them named line 13244 of a 1275-line file. They now go to a separate
  `draft_notes` list (evidence packet `1.24.0`, and a `draft_notes` key in the incomplete
  report). The run record says the review did not finish and has to be run again, and shows
  the notes in a collapsed block as plain sentences with no severity, location or suggested
  fix. Analyzer, CI and policy findings are unchanged, and so is a review that recorded a
  verdict. A publisher that reads the packet no longer finds the drafts in `findings`.
- Blocking findings are no longer lost when the reviewing account opened the pull request.
  GitHub refuses a change request from that account; the review is now posted as a comment
  with the same body and inline comments, under a first line saying that changes were
  requested. The tool result reports the changed event as `eventDowngraded`, and the
  `mergecraft-approval` check blocks exactly as it does for a published change request. No
  other 422 changes a change request's event.
- Local review's diff materialization, local-source git probes, review-result cache identity and
  remote `--repo` acquisition run on the fixed git tier: they ignore global and system git config,
  `GIT_CONFIG_*`, `GIT_DIFF_OPTS` and `GIT_EXTERNAL_DIFF` overrides, pin blank-line and
  abbreviation output, and make attribute-selected clean, smudge and process filter drivers inert
  so those operations never run a configured filter. The hosted Action path is unchanged; other
  local-review helpers keep their existing git behavior. Read-only object lookups such as
  `rev-parse`, `cat-file`, `ls-tree` and `show` keep `git_argv`'s safe configuration pins and do not
  run filters.
- `mergecraft review` withholds new Terraform and Packer variable and state files
  (`terraform.tfvars`, `terraform.tfvars.json`, `terraform.tfstate`, `terraform.tfstate.backup`
  and names ending in `.tfvars`, `.tfvars.json`, `.auto.tfvars`, `.auto.tfvars.json`,
  `.tfstate`, `.tfstate.backup` or `.pkrvars.hcl`) from the review input and names each one;
  example and sample files and files already present at the comparison base stay reviewable.
- Conflicting review flags exit `2` and name both flags: `--range` with `--staged`, `--unstaged`,
  `--base` or `--head`, and `--diff` with `--range`, `--staged`, `--unstaged`, `--base`,
  `--head` or `--repo`; `--staged --unstaged` still reviews every uncommitted change.
- `mergecraft review --cwd <subdirectory>` resolves the repository that contains it, including a
  linked worktree, and reviews the whole repository. The printed diff path is readable relative
  to the invocation directory or with the home directory shown as `~`.
- The editor catalog route refuses a linked `config.yaml` with the same `409` as the pipeline
  route and leaks nothing from the target, and maps a missing saved library pipeline to its
  structured `404`. A save that fails with any exception between its two file replaces restores
  both files, removes temporaries and answers a structured `500`; an interrupt is rolled back and
  re-raised.
- Local review's working-tree status reporting (primary and extra roster reviewers), MCP git,
  checkout and cross-repository tools, dependency-prep dirty-path check and baseline worktree
  checkout run on the fixed git tier: they ignore global and system git config, `GIT_CONFIG_*`,
  `GIT_DIFF_OPTS` and `GIT_EXTERNAL_DIFF` overrides, pin blank-line and abbreviation output, and
  make attribute-selected clean, smudge and process filter drivers inert so those operations never
  run a configured filter. The hosted Action keeps its existing git behavior for these calls,
  including repository smudge/clean filters such as Git LFS. Read-only object lookups such as
  `rev-parse`, `cat-file`, `ls-tree` and `show` keep `git_argv`'s safe configuration pins and do not
  run filters.
- The first pull request after `mergecraft init` is no longer blocked by a self-silencing
  finding on the empty `.mergecraft/learnings.md` that `init` wrote. Adding the file with
  anything but the lines `init` writes, editing it or deleting it is reported as before.
- `SECURITY.md`, `docs/workflows.md` and `docs/jev-gate-patterns.md` said the Action's PR
  review does not call Jev. It does when `jev.enabled` is on: every run that writes its run
  record, including lite runs, runs with no accepted verdict and untrusted runs, sends the
  diff, the findings and the review's claims. The pages now say so, and
  `docs/architecture.md` no longer says the Jev gate runs before the reviewer.
- A `pull_request` or `pull_request_target` run no longer reviews a newer head when the pull
  request moves after the run starts reviewing (#1704). The 0.1.0a8 skip compared heads only
  before the agent started; `checkout_pr` still followed the pull request, so an agent, or a
  fallback agent, that checked out later reviewed the newer commit and posted the
  `mergecraft` and `mergecraft-approval` checks there. The run that was started for the older
  commit then had no checks of its own. `checkout_pr` now refuses any head but the one the run
  was started for, and the run ends with the same neutral `supersededHead` skip, posted on its
  own commit. Runs started by a comment or a dispatch still review the pull request as it is.
- A pull request opened from a head branch that an earlier, merged pull request also used no
  longer inherits that pull request's review checkpoint. GitHub lists a workflow run under the
  pull requests currently open on its head branch, so the earlier runs were read as reviews of
  the new pull request: its first review covered every commit since the merged head instead of
  its own diff, could overrun the diff budget and end `neutral`, and counted the earlier runs
  as its own review rounds. A run created before the pull request is now ignored.
- Codex reviews using an `OPENAI_API_KEY` no longer fail with `The encrypted content for item rs_... could not be verified`. The credential broker ran full secret redaction over model response streams, rewriting Codex's `encrypted_content` and other long random-looking text to `<redacted>`; it now passes answers through byte for byte and removes only the configured API key, including across stream chunk borders. It also refuses Codex's websocket upgrade locally with HTTP 426 after the bearer check, so the CLI falls back to HTTP instead of reporting upstream 401 retries. Logs and broker error texts still use full redaction.
- The Gemini CLI's `stream-json` output is read as the CLI sends it: tool calls and their results
  (`tool_id`, `tool_name`, `parameters`) open tool spans, token usage is taken from `result.stats`
  (cached input tokens are counted once), and a `result` with `status: "error"`, which is how an
  invalid key arrives, fails the run with the provider's message. Before, tool calls and usage were
  missed and such a result at exit 0 counted as a success. A failed tool call inside a run that
  succeeds is not a provider error; its tool span is marked failed. Tokens the model spent
  thinking are charged as output (`total_tokens` minus `input_tokens`, when that exceeds
  `output_tokens`), so a Gemini run's cost no longer leaves them out and a run near a token or
  cost limit reaches it sooner, and assistant text sent in several chunks is joined instead of
  keeping only the last chunk.
- A passing run whose `mergecraft-approval` check concludes `success` now withdraws mergeCraft's own
  earlier change-request reviews on the pull request: a `CHANGES_REQUESTED` review marked as
  mergeCraft's and authored by the account that published this run's review is dismissed with a
  message naming the later passing run. A human's review, another account's review, an approval
  or comment, and this run's own review are never touched; a permission refusal is recorded in
  the trajectory without changing the run's outcome or checks.
- A failed workflow run or check run from outside the repository's own workflows and not a
  required status-check context of the base branch is reported as a `Minor` finding with
  `introduced_by_pr: "false"` instead of blocking approval. Required contexts and an unavailable
  rules listing keep the existing conservative classification.

### Changed

- Drop unused NativeRule re-export by @alexhawat in [#1711](https://github.com/alexhawat/mergeCraft/pull/1711)
- Drop unused rules_dir override from load_native_rules by @alexhawat in [#1739](https://github.com/alexhawat/mergeCraft/pull/1739)
- Drop unused package re-exports by @alexhawat in [#1722](https://github.com/alexhawat/mergeCraft/pull/1722)
- Drop unused package re-exports by @alexhawat in [#1622](https://github.com/alexhawat/mergeCraft/pull/1622)
- Drop unused package exports by @alexhawat in [#1649](https://github.com/alexhawat/mergeCraft/pull/1649)
- Drop unused DEFAULT_PREP_TIMEOUT_S re-export by @alexhawat in [#1655](https://github.com/alexhawat/mergeCraft/pull/1655)
- Drop unused package re-exports by @alexhawat in [#1601](https://github.com/alexhawat/mergeCraft/pull/1601)
- Drop test-only resolve_red_green_declaration wrapper by @alexhawat in [#1727](https://github.com/alexhawat/mergeCraft/pull/1727)

- Local review's diff path runs git on the hardened fixed tier and does not read the global
  configuration, so a global `safe.directory` entry is no longer read as an ownership exemption.
  A repository git refuses for ownership exits with the configuration-error code and a message
  naming `safe.directory` and the path.
- `mergecraft review --repo` now fetches and checks out with the fixed hardened git environment,
  keeps attribute-selected filters inert during acquisition, and no longer reads the user's
  global or system git configuration (configured credential helpers, HTTP proxy and CA settings,
  and URL rewrites are ignored) or SSH and askpass overrides from the environment (`GIT_SSH`,
  `GIT_SSH_COMMAND`, `GIT_PROXY_COMMAND`, `GIT_ASKPASS`, `SSH_ASKPASS`). A private repository
  needs a token from `--token`, `GH_TOKEN`, `GITHUB_TOKEN`, or `gh auth token` (after
  `gh auth login`); saved git credentials are not used, and `GIT_CURL_VERBOSE` is dropped so
  verbose curl output cannot expose the token in an error.
- Pull requests into `test` now run the promotion gates before `test`: the unit suite on
  Python 3.11 and Python 3.14, plus `make lint`, `make typecheck`, `make evals-check` and
  `make pyright-new-tests` against the pull request's base. `Verify (test tier)` is the
  aggregate required check and fails unless every work job succeeded (or was skipped for a
  documentation-only change).
- Promotion pull requests run the unit suite once on Python 3.11 and once on Python 3.14; a
  push to `main` reuses a successful promotion run for the same tested tree, skips the unit
  and coverage jobs with a notice and re-uploads that run's coverage artifact. `ci-cd.yml`
  starts delivery when CI completes for a push to `main` instead of holding a runner polling,
  `ci-matrix.yml` no longer runs on push, and `changed-tests` does not run for a base of
  `main`. `make ci-cost-report` reports runner-minutes per head and the test-tier p90 from the
  Actions API.
- Trivy image scans on pull requests are standalone non-required checks: a HIGH or CRITICAL
  finding still fails the scan job, but `Verify (static + build …)` no longer needs it. The
  release pipeline's image scan and the nightly image scan remain blocking.
- The ruleset drift check enforces `.github/rulesets.policy.json`: `protect-main` and
  `protect-test` must allow merge only and have no bypass actor; when the API does not return
  `bypass_actors` it prints "bypass not verifiable with this token". The contributor guide and
  release process document the operator steps for the ruleset change and the first prerelease
  through the release path.
- A prerelease release is refused once the published campaign inputs directory exists and the
  published-detection gate refuses, instead of shipping with a warning; the release workflow
  passes that directory to the release gate script. The README's review-quality note is now
  generated from the published campaign by `make docs`, with 95 percent intervals for precision,
  recall, unsafe-approval rate and false-block rate, or remains "not yet measured" until a
  passing campaign is published.

### Internal

#### Action

- Pin self-review to verified manifest 0bb94bda by @mergecraft-reviewer and @github-actions in [#1785](https://github.com/alexhawat/mergeCraft/pull/1785)
- Prepare verified image manifest 27f0e3a4 by @alexhawat with @mergecraft-reviewer and @github-actions in [#1784](https://github.com/alexhawat/mergeCraft/pull/1784)
- Pin self-review to verified manifest 19b32e59 by @alexhawat in [#1748](https://github.com/alexhawat/mergeCraft/pull/1748)
- Prepare verified image manifest b145df0e by @alexhawat in [#1746](https://github.com/alexhawat/mergeCraft/pull/1746)
- Type the lite status so the promotion's new-test type gate passes by @alexhawat with @claude in [#1733](https://github.com/alexhawat/mergeCraft/pull/1733)

#### Deps

- Bump ruff from 0.17.6 to 0.17.7 in the python-ruff group by @alexhawat with @dependabot in [#1753](https://github.com/alexhawat/mergeCraft/pull/1753)
- Bump the agent-clis-patch-minor group in /docker/agent-clis with 4 updates by @alexhawat with @dependabot in [#1754](https://github.com/alexhawat/mergeCraft/pull/1754)
- Bump the python-patch-minor group with 7 updates by @alexhawat with @dependabot in [#1755](https://github.com/alexhawat/mergeCraft/pull/1755)
- Bump the github-actions-patch-minor group across 1 directory with 2 updates by @alexhawat with @dependabot in [#1758](https://github.com/alexhawat/mergeCraft/pull/1758)
- Bump websockets from 15.0.1 to 17.4 by @alexhawat with @dependabot in [#1757](https://github.com/alexhawat/mergeCraft/pull/1757)
- Bump langfuse from 4.18.0 to 5.3.0 by @alexhawat with @dependabot in [#1756](https://github.com/alexhawat/mergeCraft/pull/1756)
- Bump golang from 1.27.4-bookworm to 1.27.5-bookworm in /docker in the docker-patch-minor group by @alexhawat with @dependabot in [#1752](https://github.com/alexhawat/mergeCraft/pull/1752)
- Bump urllib3 from 1.26.18 to 2.8.0 in /tests/analyzers/fixtures/repo by @alexhawat with @dependabot in [#1735](https://github.com/alexhawat/mergeCraft/pull/1735)
- Bump minimatch and markdownlint-cli in /scripts by @alexhawat with @dependabot in [#1632](https://github.com/alexhawat/mergeCraft/pull/1632)
- Bump the python-patch-minor group across 1 directory with 8 updates by @alexhawat with @dependabot in [#1691](https://github.com/alexhawat/mergeCraft/pull/1691)
- Bump astral-sh/setup-uv from 10.4.0 to 10.4.2 in /.github/actions/bootstrap in the github-actions-patch-minor group across 1 directory by @alexhawat with @dependabot in [#1659](https://github.com/alexhawat/mergeCraft/pull/1659)
- Bump the agent-clis-patch-minor group across 1 directory with 4 updates by @alexhawat with @dependabot in [#1624](https://github.com/alexhawat/mergeCraft/pull/1624)
- Bump logfire from 6.1.0 to 6.2.0 in the python-tracing group by @alexhawat with @dependabot in [#1665](https://github.com/alexhawat/mergeCraft/pull/1665)
- Bump requests from 2.25.0 to 2.33.0 in /tests/analyzers/fixtures/repo by @alexhawat with @dependabot in [#1605](https://github.com/alexhawat/mergeCraft/pull/1605)

#### Other

- Ignore the variable macOS adds to every process by @alexhawat with @claude in [#1781](https://github.com/alexhawat/mergeCraft/pull/1781)
- Skip the non-UTF-8 file name cases where the filesystem refuses them by @alexhawat with @claude in [#1716](https://github.com/alexhawat/mergeCraft/pull/1716)
- Record live provider and GitHub shapes; fix the Gemini stream parser by @alexhawat with @claude in [#1721](https://github.com/alexhawat/mergeCraft/pull/1721)
- Narrow the pipeline chain before measuring it by @alexhawat with @claude in [#1705](https://github.com/alexhawat/mergeCraft/pull/1705)
- Type the review helper's verdict and trust tier as literals by @alexhawat with @claude in [#1713](https://github.com/alexhawat/mergeCraft/pull/1713)
- Merge 0.1.0a8 back by @alexhawat with @mergecraft-reviewer and @github-actions in [#1698](https://github.com/alexhawat/mergeCraft/pull/1698)
- Remove dead `_ESLINT_STRUCTURED` constant (D77) by @alexhawat in [#1762](https://github.com/alexhawat/mergeCraft/pull/1762)
- Make PINNED_SHA_RE module-private (D78) by @alexhawat in [#1778](https://github.com/alexhawat/mergeCraft/pull/1778)
- Bring test level with main and clear CodeQL alerts for the promotion by @alexhawat with @claude in [#1780](https://github.com/alexhawat/mergeCraft/pull/1780)
- Run promotion gates on the test tier and stop repeating the suite by @alexhawat in [#1765](https://github.com/alexhawat/mergeCraft/pull/1765)
- Land release and action-pin automation through test by @alexhawat with @claude in [#1689](https://github.com/alexhawat/mergeCraft/pull/1689)
- Require the test tier on protect-test and drop its bypass by @alexhawat with @claude in [#1717](https://github.com/alexhawat/mergeCraft/pull/1717)
- Pin the uv bootstrap, test PRs into test, harden the release gate by @alexhawat with @claude in [#1708](https://github.com/alexhawat/mergeCraft/pull/1708)

- The action-pin freshness check accepts a pin more than 250 commits ahead of `main`'s when it
  names a manifest commit cut directly from `main` that changes only the image digest. The
  manifest and the pin now reach `main` in one promotion, and that promotion was refused for the
  backlog it clears.
- The recorded `claude-code/ok` run now reads one file, so the span and read-audit tests replay
  a real tool call. `scripts/capture_external_shapes.py` asks for that read in a working
  directory it creates and removes; the sanitiser gives tool-call ids one placeholder wherever
  they occur (dictionary keys included), turns the working directory into `<WORKDIR>` and other
  paths into `<PATH-n>` with the file name kept, judges every kept path segment and every
  dictionary key for secrets, and refuses a capture in which a tool-call id or such a secret
  survives.
- `make evals-check` passes whether or not the `langfuse` extra is installed (the type check
  failed without it), and the capture script's dry-run listing no longer trips a code-scanning
  rule on a variable name. No behaviour changes.
- Release and action-pin automation now opens its pull requests against `test`. The release
  merge-back, the action manifest and the self-review pin each land on `test` and reach `main`
  with the next promotion; the pin stage is cut from `test`, where the manifest commit was
  merged. `make action-pin-prepare` accepts `RELEASE_BASE_BRANCH=test`
  ([Merge-back](docs/release-process.md#merge-back),
  [Reaching `main` through `test`](docs/release-process.md#reaching-main-through-test)).

- `make setup` no longer downloads and runs the uv installer when uv is already installed,
  which it did on every run, in CI too. When uv is missing it installs the version the
  bootstrap action and the Docker images pin (`UV_VERSION`, which an environment variable
  cannot override), or stops with instructions when
  `MERGECRAFT_NO_UV_INSTALL=1` is set.
- Pull requests into `test` run lint, the type check and the unit suite once, in the new
  `CI (test tier)` workflow. The full matrix still runs on the promotion into `main`. The
  `protect-test` ruleset requires the check, next to `mergecraft review`, and has no bypass
  actor.
- The review-quality release gate (`mergecraft eval gate --require-published-detection`)
  recomputes every number it compares from the per-case records with the campaign's own line
  slack (the default, or a declared value of at most 5), and refuses a campaign whose
  labels or resolution were not sealed before the first run, whose cases are not the recorded
  random draw (one sample per case class, from at least 60 candidates, drawing at most half,
  excluding at most a tenth of the draw for a listed reason, with a seed derived from the
  population and the campaign id),
  or whose attempt log is missing or shows more attempts than declared (at most 3 per case
  and run). The campaign runner writes the seals and the attempt log and asks for a reason
  before a re-run; the summary and the published report state each provider's discarded
  attempts.
- The release workflow runs that gate. No published result exists yet, so a prerelease is
  published with a warning and any other release is refused until a campaign is published
  under `evals/results/campaigns/published`. Only the gate's refusal is treated that way: a
  check that crashes or cannot start fails every release, prereleases included.
- The capture tooling checks its private values, in any letter case, on every file it is
  about to write (captures, manifests, the index and its reasons), registers the token,
  repository, user and host names of the run before any request, skips a value that is a
  word of the captured formats (such as a login named `user`) with a notice, and names only a
  value's label when it refuses a file. The recorded-fixture guard catches more hand-written
  provider and GitHub shapes. `docs/dev/live-captures-and-campaign.md` is the operator runbook
  for recording captures and running the campaign; both need real credentials.
- The advisory Claude Sonnet 5.5 review in this repository's own `mergecraft.yml` now runs only
  on pull requests into `main`. A pull request into `test` or another base gets the cascade
  review alone; the change is reviewed by Sonnet once, in the promotion pull request.

- A Dependabot bump of `typos`, `vulture`, `bandit`, `pytest`, `pytest-asyncio` or an agent
  CLI no longer needs a hand edit to pass CI. The tests compare the installed tools with
  `uv.lock`, `pyproject.toml` and `docker/agent-clis/package.json` instead of literal copies,
  and the in-image test scripts read their pytest pins from `pyproject.toml`. The catalog
  `version:` of `typos`, `vulture` and `bandit` and the matching rows in
  `docs/dev/local-analyzers.md` are now generated from `uv.lock` by `make catalog-pins`;
  `make catalog-pins-check` runs on `main` from `.github/workflows/catalog-pins.yml`, which
  keeps a tracking issue open while a copy is stale. `ruff` bumps arrive in their own
  Dependabot group, because its pre-commit hook SHA still has to be moved by hand.
- `tests/fixtures/recorded/` holds provider and GitHub answers recorded from the live services
  (Claude Code, Gemini CLI, six GitHub review answers), and the parser tests that waited for them
  replay the recordings instead of hand-written shapes. `scripts/capture_external_shapes.py`
  prepares each CLI as the product does, runs `ok` first and skips a provider's other scenarios
  when its setup does not work, accepts the statuses GitHub sends for a created review, shows
  why an `ok` run failed on stderr without recording the provider's words, and gives run
  identifiers, numeric ids and commit ids stable placeholders of the same type. A run of some
  sources keeps the `index.json` rows of the others (`--providers none` records the GitHub
  scenarios alone), and a failed re-attempt keeps the earlier capture. The `review_created_201`
  scenario is now `review_created`.

### Other

- Verify Langfuse v5 adapter compatibility for #1766 by @alexhawat in [#1768](https://github.com/alexhawat/mergeCraft/pull/1768)
- Resolve #1718 conflicts with test after promotion by @alexhawat with @cursoragent, @dependabot and @claude in [#1740](https://github.com/alexhawat/mergeCraft/pull/1740)
- Friend motion: inspector selection chrome follow-up by @alexhawat in [#1728](https://github.com/alexhawat/mergeCraft/pull/1728)
- Friend UI: purposeful motion for pipeline editor by @alexhawat in [#1726](https://github.com/alexhawat/mergeCraft/pull/1726)
- Merge test into dependency staging to unblock #1718 by @alexhawat with @claude and @cursoragent in [#1725](https://github.com/alexhawat/mergeCraft/pull/1725)
- Structural replay CI gate: per-case zero regression (no 0.02 band) by @alexhawat in [#1723](https://github.com/alexhawat/mergeCraft/pull/1723)
- Self-maintaining evals P1–P2: Langfuse bank + statistics core by @alexhawat in [#1719](https://github.com/alexhawat/mergeCraft/pull/1719)
- evals: labeled-PR review accuracy suite (precision/recall) by @alexhawat in [#1683](https://github.com/alexhawat/mergeCraft/pull/1683)

## 0.1.0a8
### Security

- `mergecraft review` keeps credential files out of the review input and reports them as not
  reviewed.
- Commands that write an environment file now make sure git ignores it, and refuse when it cannot
  be ignored.
- The local diff is no longer affected by user git configuration (colour, path prefixes,
  relative paths, rename detection, hunk shape or file order); a `--diff` file that is not a
  unified diff is refused with exit `2`.
- Revision arguments that start with `-` are refused with exit `2` before git runs.

### Added

#### CLI

- Mark non-core commands experimental and label pipeline stages by @alexhawat in [#1674](https://github.com/alexhawat/mergeCraft/pull/1674)
- Mergecraft friend — local pipeline editor server and shell by @alexhawat in [#1637](https://github.com/alexhawat/mergeCraft/pull/1637)

#### Friend

- Hosted page with a message bridge, origins and routed saves by @alexhawat in [#1690](https://github.com/alexhawat/mergeCraft/pull/1690)
- Hosted mode on a unix socket and the stateless compute api by @alexhawat in [#1669](https://github.com/alexhawat/mergeCraft/pull/1669)
- Credential status, workflow wiring, write-only keys by @alexhawat in [#1644](https://github.com/alexhawat/mergeCraft/pull/1644)
- Pipeline library and starter templates by @alexhawat in [#1643](https://github.com/alexhawat/mergeCraft/pull/1643)
- Dry-run the edited pipeline from the page by @alexhawat in [#1642](https://github.com/alexhawat/mergeCraft/pull/1642)
- GitHub repositories and per-save targets by @alexhawat in [#1640](https://github.com/alexhawat/mergeCraft/pull/1640)
- Stage settings panels by @alexhawat in [#1641](https://github.com/alexhawat/mergeCraft/pull/1641)
- Edit the agent roster as a graph by @alexhawat in [#1638](https://github.com/alexhawat/mergeCraft/pull/1638)

#### Review

- Render judge verdicts and Jev shadow advisory in reviews by @alexhawat and @codex in [#1657](https://github.com/alexhawat/mergeCraft/pull/1657)
- Merge-attention grade (issues #1609–#1612) by @alexhawat in [#1613](https://github.com/alexhawat/mergeCraft/pull/1613)

#### Other

- Add a versioned review report document by @alexhawat with @claude in [#1615](https://github.com/alexhawat/mergeCraft/pull/1615)
- Tooling for a two-rater, two-provider review-quality campaign by @alexhawat in [#1678](https://github.com/alexhawat/mergeCraft/pull/1678)
- Bind a credential variable to each model chain position by @alexhawat in [#1682](https://github.com/alexhawat/mergeCraft/pull/1682)

- The Action-image test now runs a provider that never submits a verdict, one that requests
  changes, one that crashes mid-stream, one that prints malformed output and one that approves
  in a non-review mode, and checks that none of them yields a successful approval check or an
  APPROVE review.

- Agent roster: a reviewer entry may set `credentialEnv`, one environment variable name per
  `modelChain` position. Each position then runs with its provider key taken from that
  variable for that attempt only, so one chain can name the same model twice with different
  keys, and a secondary reviewer with `credentialEnv` moves to its next position after a
  provider failure. Without `credentialEnv` nothing changes.

- `mergecraft friend --hosted`: a separate mode for a host such as my-ci. It serves a Unix
  socket only (`--socket`, `--token-file`, `--frame-ancestor`), holds no repository and no
  credential, and answers stateless routes that check a config text, apply edits through the
  config writer, and draw the pipeline the host computed. This release speaks editor contract
  1 (`mergecraft friend --hosted --print-contract`). `mergecraft friend` without `--hosted` is
  unchanged.

- `mergecraft friend --hosted`: the editor page for a host such as my-ci. It runs in the host's
  sandboxed frame, makes no network request of its own, and shows the pipeline my-ci will run
  with every item marked as base config, my-ci or fixed by my-ci. my-ci's settings and reviewers
  are saved in my-ci; base-config changes are handed to the host as a pull request. A key is
  entered in my-ci and never reaches the page.

- Evaluation campaign tooling for published review quality: campaign cases record their
  pull request, commits, permissive licence and sampling slot (validated before any run);
  the label receipt names two independent raters, pins both label sets and a written
  resolution of every disagreement, and records their agreement; each review's terminal
  verdict is stored on its execution receipt, and the repeated-campaign summary reports
  unsafe-approval and false-block rates with case-clustered intervals; a generated results
  page renders the committed summary; and `mergecraft eval gate
  --require-published-detection` refuses a release without a valid, non-synthetic published
  detection result. No result is published yet — the live campaign is an operator step.

- `mergecraft friend`: shows for each model whether CI can authenticate it, can add the
  missing workflow wiring to a save, and accepts an API key once, passing it to
  `gh secret set` or the local `.env` without storing, showing or logging it.

- `mergecraft friend`: saved pipelines. Keep named rosters in a library on your machine
  (`--library-dir`, default `~/.config/mergecraft/pipelines`), apply one to any repository, and
  start from four templates: single reviewer, primary and backup model, two reviewers in
  parallel, reviewer and security lens. A library entry holds roster keys only.

- `mergecraft friend`: dry-run from the page. Runs `mergecraft review --dry-run` against the local checkout with the pipeline being edited and streams the review prompt; a real local review can be started after a confirmation. One run at a time, with a stop button and time limits.

- `mergecraft friend`: clicking the trust, gates, analyzers, verdict or publish stage opens its
  settings as a form built from the settings schema, checked and saved like roster edits. Trust
  stays read-only on a config file that has comments.

- `mergecraft friend`: with `gh` signed in, lists your GitHub repositories, opens one for
  editing without a clone, adds mergeCraft to a repository that lacks it, and saves as a pull
  request, a commit to the default branch or to a local clone, chosen on each save. New option
  `--repos-dir` tells it where your clones are.

- `mergecraft friend` now draws the review pipeline as a graph and edits the agent roster in it:
  add, rename and delete agents, set run order, lens, required and timeout, and reorder model
  chains, with the same rules as `mergecraft agent`, a live YAML diff, and undo.

- `mergecraft friend` starts a local, token-guarded editor page for the review pipeline on
  `127.0.0.1`. This release shows the pipeline and its problems and saves through the config
  writer; editing in the page follows.

- Full OpenAI Agents SDK review harness with role-scoped tools, evidence capture, and a
  capped public failure-trajectory harvest. The language corpus now has public sources
  for 33 formats and 26 reproducible patches.

- Revert-proof CI evidence: declare `ciEvidence.revertProofArtifacts` for a workflow
  artifact carrying `mergecraft.revert-proof/1` JSON. mergeCraft ingests which changed
  tests still pass when production is reverted to the merge base, and records
  `revert-proof-weak` findings (default `revertProof.mode: shadow`). The Action never
  runs consumer tests; see `docs/revert-proof-receipts.md`.
- `mergecraft.agents_sdk.report`: a versioned report document
  (`mergecraft.agents-sdk-review.v1`) for an Agents SDK pull-request review, with
  `build_review_report` to apply the guardrails and wrap the agent's output, and
  `render_review_markdown` to render it as an escaped mergeCraft review message.
  A workflow without a GitHub token writes the document as the
  `mergecraft-agents-sdk-review` artifact and a publisher that holds the login
  posts it ([Agents SDK docs](docs/agents-sdk.md)).

### Fixed

#### Friend

- Keep editor saves inside the workspace and atomic by @alexhawat in [#1680](https://github.com/alexhawat/mergeCraft/pull/1680)
- Keep the implicit reviewer's chain, bound YAML nesting by @alexhawat with @claude in [#1650](https://github.com/alexhawat/mergeCraft/pull/1650)

#### Security

- Isolate analyzer installs and contain crashes by @alexhawat in [#1670](https://github.com/alexhawat/mergeCraft/pull/1670)
- Judge policy on the full change set and read coverage by @alexhawat in [#1673](https://github.com/alexhawat/mergeCraft/pull/1673)
- Read review memory and instructions from the base commit by @alexhawat in [#1668](https://github.com/alexhawat/mergeCraft/pull/1668)

#### Other

- Isolate fallback attempts and fail on provider errors by @alexhawat in [#1671](https://github.com/alexhawat/mergeCraft/pull/1671)
- Harden local review inputs against credential files, git config and option-like revisions by @alexhawat in [#1677](https://github.com/alexhawat/mergeCraft/pull/1677)
- Pin libpam to 1.5.2-6+deb12u3 for CVE-2025-6020 by @alexhawat with @claude in [#1614](https://github.com/alexhawat/mergeCraft/pull/1614)
- Approval requires an accepted verdict for the reviewed commit by @alexhawat in [#1664](https://github.com/alexhawat/mergeCraft/pull/1664)
- Check git tool option values in every form git accepts by @alexhawat in [#1676](https://github.com/alexhawat/mergeCraft/pull/1676)
- Bind reviews to the commit and handle GitHub's real errors by @alexhawat in [#1662](https://github.com/alexhawat/mergeCraft/pull/1662)
- Reuse only requested changes on a same-head skip by @alexhawat with @claude in [#1606](https://github.com/alexhawat/mergeCraft/pull/1606)
- Own the capture branch and send the blob sha on update by @alexhawat with @claude in [#1687](https://github.com/alexhawat/mergeCraft/pull/1687)
- Skip superseded review runs; friend graph, credentials and save-page fixes by @alexhawat with @claude in [#1653](https://github.com/alexhawat/mergeCraft/pull/1653)

- An analyzer whose parser raises an unexpected exception is reported as a tool error naming the
  exception type, and the other analyzers still run and report. A run with a tool error is shown
  as `incomplete`, never as a clean scan.
- Policy rules are evaluated against every path the pull request changes, including files the
  review diff leaves out through the ignore globs or the diff-line budget, so a rule scoped to a
  lockfile or a generated bundle fires. A truncated files-API listing is reported as unevaluated
  policy instead of being reviewed silently. The review diff itself is unchanged.

- Changed-line coverage counts only lines an observed read returned. Reading an unrelated file,
  running `tail`, `grep`, `rg`, `awk` or a pipeline, and reading a file's current content no longer
  covers a change; `cat`, `bat`, `less`, `more`, `nl`, `git show HEAD:<path>` and an explicit
  `sed`/`head` span still do, and a deletion is covered when the diff section that shows it was
  read. Runs may now end `inconclusive` until the reviewer reads the named ranges.

- Rule scopes accept the directory spellings operators write: a leading `/` is dropped and a
  trailing `/` means the whole directory (`infra/` behaves like `infra/**`). Waivers are not
  normalised, and a waiver written that way is named in the run log.

- Each model-fallback attempt starts without the previous attempt's findings, withdrawals or
  verification results, so a review that falls back to another model publishes only the winning
  attempt's findings.

- Codex starts its credential broker with the key the provider registry resolved, and no longer
  falls back to an ambient `OPENAI_API_KEY` when the registry supplied one.

- A provider result that reports an error fails the attempt on Claude, Gemini and OpenCode
  whatever the exit code, and a rate-limit message is retried or falls back to the next model.

- `mergecraft-approval` is `success` only when a review verdict was accepted for the reviewed
  commit. A run that wrote a summary, selected Plan, selected no mode, or ran under the shadow
  protocol ends `neutral`, so a maintainer can require the check as the merge gate it claims
  to be.

- A required secondary reviewer that records no run now fails the roster, however many
  reviewers are required. With exactly one required reviewer, a silent one used to count as
  clean.

- Re-finalising a prepared evidence packet reaches the same conclusion as its first assembly.
  A packet whose diff could not be parsed no longer turns `neutral` into `success` when it is
  finalised a second time.

- A skipped run publishes its checks on the commit it evaluated, or not at all. The same-head,
  superseded-head, ignore-paths, triage-skip and lite skip gates used to publish on whatever
  head the pull request had at publish time.

- A run whose model chain ends without a usable review — for example, the model selected no
  mode — is `inconclusive` (exit `20`, previously `0`).

- Documentation now tells the truth about the product's state: the landing page states the alpha
  status, the unmeasured review quality, the fork-secret posture and the CLI-only features before
  the quickstart; consumer docs name the `mergecraft-approval` check as the gate and the
  `mergecraft review` job where they mean a job; learnings are described as workspace-local in the
  Action; the threat model lists its known gaps; every configuration example validates; and the
  tracing sink, `friend --cwd`, Action description and Claude plugin version match the code.

- A review run that is still going after a newer push no longer reviews the newer head. The
  run compares the head it was started for with the pull request's current head and skips
  when they differ, so the newer head is reviewed by its own run. Before, the older run
  could publish its review on the newer head, and that head's run then found a review
  already there.

- `mergecraft friend`: the pipeline graph fits its pane. The editor uses the window's width,
  stage cards are wide enough for their titles, edges have arrowheads, the run enters a
  column's first agent from above, only the last agents hand over to the verifier, and the
  toolbar's links look like its buttons.

- `mergecraft friend`: credential status and the unwired-model warning now cover a reviewer
  or verifier the config leaves implicit. They run with the default chain, and the editor
  reported nothing for them even when the workflow passed no credential.

- `mergecraft friend`: the save page says what a finished save did ("Pull request opened."),
  names the library target "Save to library", hides the key fields with their labels when no
  key is needed, and no longer lists the `auto` model tier as a provider that needs a key.

- `mergecraft friend`: stage form labels read as words ("Max review rounds") instead of the
  schema's flattened key ("Maxreviewrounds").

- `mergecraft friend`: adding a second reviewer no longer empties the first one's model chain.
  With a custom reviewer declared and no explicit `reviewer`, the page drew the implicit
  reviewer with the custom agent's chain and run order, and "runs after reviewer" then saved
  `reviewer` with no models.

- `mergecraft friend`: YAML typed into a stage text area is refused when it nests more than
  64 collections deep, before the loader runs. Depth includes block sequences written at
  their key's indentation and collections reached through an alias. The refusal used to depend on reaching the
  interpreter's recursion limit, which made one test fail under coverage on `main`.

- `mergecraft friend` refuses to read or write `.mergecraft/config.yaml` or
  `.github/workflows/mergecraft.yml` through a symbolic link and never writes
  outside the workspace: a linked directory or file on either path answers `409`
  with the workspace-relative path and changes nothing. A failed save leaves
  both files as they were, removes the files and directories the attempt
  created, and answers a structured error instead of a bare `500`; a workspace
  `.env` that is a symbolic link is refused too.

- Local CLI repository flags accept `--cwd`, and credential flags require stdin for secret values.
  Expensive CI checks wait for the rules job. Release publication verifies full CI on
  the exact prepared commit.

- Re-running a review on a commit mergeCraft already reviewed no longer fails the
  approval gate. The same-head skip reused any earlier review but reported a
  neutral check, which every reference workflow gate reads as "requested
  changes". It now skips only when the newest review on that commit requested
  changes, and reports that as a failing check that links the review. A commit
  whose newest review passed is reviewed again, as in 0.1.0a6 (#1490).
- The comments on this repository's advisory Sonnet review job no longer say
  the pinned Action ignores `review_event`.

- A review is published only on the commit it reviewed and once per commit, and an
  approval from a run that then failed is dismissed. GitHub's validation errors keep the
  inline comments it accepts and never change the review event silently. Invalid finding
  lines are refused at submission and published file-level instead of stopping
  publication. Rate-limited review writes are retried within a bound. Check summaries and
  inline comments are capped with a visible truncation note.

### Changed

- Drop unused package re-exports by @alexhawat in [#1607](https://github.com/alexhawat/mergeCraft/pull/1607)
- Drop unused package re-exports by @alexhawat in [#1634](https://github.com/alexhawat/mergeCraft/pull/1634)
- Drop unused package re-exports by @alexhawat in [#1633](https://github.com/alexhawat/mergeCraft/pull/1633)
- Drop dead codex_broker_run_record fallback by @alexhawat in [#1684](https://github.com/alexhawat/mergeCraft/pull/1684)
- Drop unused package re-exports by @alexhawat in [#1639](https://github.com/alexhawat/mergeCraft/pull/1639)
- Drop unused package re-exports by @alexhawat in [#1617](https://github.com/alexhawat/mergeCraft/pull/1617)

- The analyzer catalog and the generated analyzer page show how every analyzer is provisioned: a
  pinned download, a pinned PyPI version, a repository install or CI SARIF. The ten analyzers
  mergeCraft cannot install and the container-only presidio are marked as not provisioned.
- CI now runs each suite once per change. A pull request measures the coverage delta once, in
  the required coverage gate. A push to `main` reuses that commit's CI result for its image build
  instead of running the suite and the Action end-to-end again. The platform matrix runs on a
  push only when platform files change, and stays nightly.

- A pull request's dependency audit runs only when it changes a dependency input; the daily
  security sweep now covers `npm audit` too and files what it finds in the same tracking issue.

- Mutation testing maps the outcome and publication modules, blocks a pull request that changes
  the approval gate through the required static check, and lowers the advisory escape threshold
  to 30%.

- The CI documentation states what gates a merge to `main`: `require-ci-on-main`'s checks, which
  have no bypass, and a review rule that requires no approving review.

- Contributor tooling can record a sanitised corpus of provider CLI streams and GitHub
  error bodies: `scripts/capture_external_shapes.py` runs each CLI with the argv the product
  uses (pinned by a test) and writes a manifest with the CLI or API version and capture date;
  `scripts/capture_sanitiser.py` rewrites tokens, account ids, email addresses, private
  hostnames, local paths and private IPs before anything is written and refuses a capture that
  still carries a forbidden literal; `tests/support/recorded.py` loads a capture, and a guard
  rejects a new hand-written provider or GitHub shape in a test.
- `mergecraft --help` lists the core commands only (`init`, `auth`, `provider`, `doctor`,
  `review`, `workflow`). Every experimental command keeps its name, flags, exit codes and shell
  completion, and `mergecraft --help-all` lists them; `docs/cli.md` groups them in their own
  table.

- The architecture page labels each stage as run by the Action, CLI-only or deferred, and a test
  checks the labels against the Action's import graph. The audit log and support bundle are
  documented as CLI-only and experimental, and `telemetry: opt-out` is documented as the same
  behaviour as `off`.

- A `test` integration branch. Every pull request now targets `test`, where it gets the
  mergeCraft review and no CI; the full CI runs once, on the promotion pull request from `test`
  into `main`. A new required check, `Merge source (test only)`, fails any pull request into
  `main` whose head is not `test`, so `test` is the only branch that can merge into `main`
  ([workflows docs](docs/workflows.md#the-test-integration-branch),
  [Integration branch](.github/CONTRIBUTING.md#integration-branch)).

- Pull requests into the `dep_test` staging branch, and pushes to it, now run the same CI,
  integration, CodeQL and CI-matrix checks as `main`, so pushes to `dep_test` also publish the
  coverage baseline its pull requests compare against. The mergeCraft review workflow still
  does not run for `dep_test`; promotion pull requests into `main` are reviewed as before
  ([workflows docs](docs/workflows.md#the-dep_test-staging-branch)).

- Dependabot version updates for all four ecosystems (uv, GitHub Actions, Docker and the agent
  CLI lockfile) now open against the `dep_test` staging branch instead of `main`. Security
  updates still open against `main`, as GitHub always targets the default branch for them.
  Contributors can read what the branch is for, who merges into it and how it reaches `main` in
  [Staging branch](.github/CONTRIBUTING.md#staging-branch).

### Docs

- Bisect main with --first-parent by @alexhawat with @claude in [#1667](https://github.com/alexhawat/mergeCraft/pull/1667)
- Tell the truth about status, gate name, learnings and gaps by @alexhawat in [#1663](https://github.com/alexhawat/mergeCraft/pull/1663)
- Add a taste canvas and token gate for the friend UI by @alexhawat in [#1647](https://github.com/alexhawat/mergeCraft/pull/1647)

### Internal

#### Action

- Pin self-review to verified manifest f27774e6 by @mergecraft-reviewer and @github-actions in [#1656](https://github.com/alexhawat/mergeCraft/pull/1656)
- Prepare verified image manifest 6c2e52b4 by @mergecraft-reviewer and @github-actions in [#1654](https://github.com/alexhawat/mergeCraft/pull/1654)
- Pin self-review to verified manifest ca65b4c9 by @mergecraft-reviewer and @github-actions in [#1604](https://github.com/alexhawat/mergeCraft/pull/1604)

#### Dependabot

- Open version updates against dep_test by @alexhawat with @claude in [#1661](https://github.com/alexhawat/mergeCraft/pull/1661)
- Approve Dependabot PRs as a code owner by @sevn-one and @alexhawat with @claude in [#1572](https://github.com/alexhawat/mergeCraft/pull/1572)

#### Deps

- Bump the github-actions-patch-minor group across 1 directory with 6 updates by @dependabot in [#1652](https://github.com/alexhawat/mergeCraft/pull/1652)
- Bump logfire from 6.0.0 to 6.1.0 in the python-tracing group across 1 directory by @alexhawat with @dependabot in [#1625](https://github.com/alexhawat/mergeCraft/pull/1625)
- Bump golang from `4fa7c96` to `ce59b41` in /docker by @alexhawat with @dependabot in [#1626](https://github.com/alexhawat/mergeCraft/pull/1626)
- Bump python from `3fe1a0b` to `e60ad02` in /docker by @alexhawat with @dependabot in [#1627](https://github.com/alexhawat/mergeCraft/pull/1627)
- Bump the python-patch-minor group with 9 updates by @dependabot in [#1629](https://github.com/alexhawat/mergeCraft/pull/1629)

#### Other

- Expect protect-dep-test ruleset by @alexhawat with @claude in [#1658](https://github.com/alexhawat/mergeCraft/pull/1658)
- Bump cross-spawn from 7.0.6 to 7.1.2 in /scripts by @dependabot in [#1621](https://github.com/alexhawat/mergeCraft/pull/1621)
- Cover failing providers in the Action-image test by @alexhawat in [#1679](https://github.com/alexhawat/mergeCraft/pull/1679)
- Publish child record files atomically by @alexhawat with @claude in [#1681](https://github.com/alexhawat/mergeCraft/pull/1681)
- Merge 0.1.0a7 back by @alexhawat with @mergecraft-reviewer and @github-actions in [#1603](https://github.com/alexhawat/mergeCraft/pull/1603)
- Add the test integration branch as the only way into main by @alexhawat with @claude in [#1688](https://github.com/alexhawat/mergeCraft/pull/1688)
- Run each suite once per change and gate on what the change touches by @alexhawat in [#1672](https://github.com/alexhawat/mergeCraft/pull/1672)
- Recorded provider streams and GitHub error bodies by @alexhawat in [#1685](https://github.com/alexhawat/mergeCraft/pull/1685)
- Run CI for the dep_test staging branch by @alexhawat with @claude in [#1651](https://github.com/alexhawat/mergeCraft/pull/1651)

- Dependabot pull requests no longer wait for a human code-owner review.
  `.github/workflows/dependabot-approve.yml` runs
  `scripts/approve_dependabot_prs.py` hourly and approves them with a
  code-owner user account's token, which an App review can never replace. It
  approves only a pull request whose net diff is exactly Dependabot's own signed
  commit: a maintainer's "Update branch" merge is fine, any other commit is not.
  It skips a pull request a reviewer has requested changes on. Required checks
  and the human merge are unchanged. The token is an environment secret limited
  to `main`; operator setup is in `.github/CONTRIBUTING.md`.

### Other

- analyzers: keep draining past undecodable bytes by @alexhawat in [#1635](https://github.com/alexhawat/mergeCraft/pull/1635)
- Try GPT-5.6 Terra for the $10 failure harvest by @alexhawat in [#1620](https://github.com/alexhawat/mergeCraft/pull/1620)
- Run full reviews with the Agents SDK and fix CLI, CI tiers and evaluation fixtures by @alexhawat in [#1619](https://github.com/alexhawat/mergeCraft/pull/1619)
- Add revert-proof CI evidence for weak changed tests by @alexhawat in [#1618](https://github.com/alexhawat/mergeCraft/pull/1618)

## 0.1.0a7
### Breaking — action required

- `runBounds.costBudgetUsd` (`MERGECRAFT_COST_BUDGET_USD`) now defaults to `3.0`
  US dollars per run instead of `50.0`. A run whose recorded cost passes the
  ceiling ends `inconclusive`. **Fix:** set the value you want to allow
  explicitly (#1381, #1473).
- The Action skips automatic reviews of draft pull requests by default and
  reports neutral checks; the review runs when the pull request becomes ready.
  **Fix:** set `review.drafts: full` (or `lite`) on the base branch to keep
  reviewing drafts (#1376, #1471).
- A pull-request run skips the agent when its exact head commit already has a
  completed, attributable mergeCraft review, links that review and reports a
  neutral approval check. Re-running the workflow on the same head no longer
  buys a second review. **Fix:** push a commit, or use an authorized manual
  dispatch, to get a new review (#1490, #1500).
- The Action now enforces `runBounds.maxDiffLines` (default `50000`) at checkout
  and on incremental diffs; only the offline CLI did before. Files left out are
  listed as not reviewable and approval is withheld. **Fix:** raise the limit, or
  split the pull request (#1369, #1456).
- The `mergecraft pipeline` commands are removed. `mergecraft eval` and
  `mergecraft analyzers docs` need a source checkout: the wheel no longer carries
  them. **Fix:** run those two from a clone (#1374, #1458).
- The `signedCommits`, `autoMergeEnabled`, `operatorPipeline`, `pipeline` and
  `orchestrator` config keys no longer exist. They are dropped on load, with a
  warning when set to a non-default value. **Fix:** delete them (#1374, #1458).
- Out-of-range settings now fail validation instead of loading: negative
  verification budgets and file-group thresholds, an empty `review.roundBudgets`
  multiplier list or a multiplier outside `0`-`10`, and unknown or out-of-range Jev thresholds.
  **Fix:** correct the value the error names (#1374, #1458).
- `mergecraft audit export` prints a versioned JSON object with an `events`
  array instead of a bare array. **Fix:** read `.events` (#1343, #1530).

### Removed

- `validate_config_secret_split` (never called outside tests; its `.env`
  credential branch could not report anything) (#1564).

### Security

- Managed analyzer installs ignore repository and workflow package-manager configuration: the
  pinned semgrep install runs from mergeCraft's analyzer cache with `--no-config` and an
  allowlisted environment, and installs only the pinned version.

- Learnings, cross-repo notes and review memory (`.mergecraft/learnings.md`,
  `xrepo-learnings.md`, `xrepo-brief.md`, `memory.json`, `feedback.json`) are read from the
  base commit on a pull-request event, on every trust tier, so a pull request can no longer
  suppress its own analyzer findings, steer its own reviewer prompt or brief, or seed its own
  reviewer memory. Editing those files is now a review configuration change rather than run
  state. Recorded withdrawals are recognised wherever the section sits in the file, a learnings
  file that is not valid UTF-8 or is larger than the review limit no longer stops a run, and an
  instruction file a pull request adds or changes is shown as fenced evidence on every tier.
- The reviewer `git` tool now checks option values in every form git accepts
  (separate, `=`, attached to a short letter, bundled, abbreviated), refuses
  options outside each subcommand's table, and runs the spelling it checked.
- OpenTelemetry is pinned past CVE-2026-126360, a denial of service in trace
  context parsing (#1469).
- Both images build GitHub CLI from a checksum-verified archive, and the Trivy
  waiver is gone (#1217, #1527).
- The `gh` binary in both images, and `actionlint` in the analyzers image, are
  now built with Go 1.27.4, which fixes CVE-2026-97054 in the Go standard
  library: an HTTP/1 server could crash on a header race when a request body
  hit its `MaxBytesReader` limit. Neither binary runs an HTTP server inside the
  Action. The fix clears the HIGH finding that was failing the image scan.

### Breaking Changes

- Remove retired runtime surfaces and gate dead code by @alexhawat in [#1458](https://github.com/alexhawat/mergeCraft/pull/1458)

### Added

#### Review

- Stage recurring feedback for maintainer approval by @alexhawat in [#1485](https://github.com/alexhawat/mergeCraft/pull/1485)
- Scope instructions to changed files by @alexhawat in [#1472](https://github.com/alexhawat/mergeCraft/pull/1472)
- Add draft and automatic trigger policy by @alexhawat in [#1471](https://github.com/alexhawat/mergeCraft/pull/1471)

#### Other

- Answer mentions in review threads by @alexhawat in [#1498](https://github.com/alexhawat/mergeCraft/pull/1498)
- Test honesty lint for mergeCraft Python tests by @alexhawat and @claude in [#1553](https://github.com/alexhawat/mergeCraft/pull/1553)
- Add repeated held-out detection campaigns by @alexhawat in [#1480](https://github.com/alexhawat/mergeCraft/pull/1480)
- Add versioned fix hand-off by @alexhawat in [#1477](https://github.com/alexhawat/mergeCraft/pull/1477)
- Carry trusted approvals onto merge groups by @alexhawat in [#1475](https://github.com/alexhawat/mergeCraft/pull/1475)
- Expose review costs and stored run metrics by @alexhawat in [#1473](https://github.com/alexhawat/mergeCraft/pull/1473)
- Risk grade, same-head skip, and budget trend (#1489, #1490, #1494) by @alexhawat in [#1500](https://github.com/alexhawat/mergeCraft/pull/1500)

- Draft and frequency policy for automatic reviews: `review.drafts` (`skip`,
  `lite`, `full`) and `review.triggers.frequency` (`everyPush`, `oncePerPr`,
  `onRequest`), read from the pull request's base (#1376, #1471).
- `review.pathInstructions` adds guidance for changed paths that match a glob,
  and instruction files nearest the changed files are kept first when the prompt
  budget is tight (#1380, #1472).
- `mergecraft report INPUT... --output OUTPUT` writes review pass rate, recorded
  cost per pull request and execution time from stored evidence packets. Reviews
  show the recorded model cost (#1381, #1473).
- Merge queue support: with `review.mergeQueue.trustedCheckApps`, approved pull
  requests satisfy `mergecraft-approval` on the queue commit without another
  model review. The `init` workflow template includes the queue step
  (#1382, #1475).
- Fix hand-off: the `fix_brief` Action output, `mergecraft findings brief` and
  `mergecraft findings brief-schema` pass completed findings to a coding agent,
  with an optional manual workflow. mergeCraft itself stays review-only
  (#1383, #1477).
- Discuss (opt-in `discuss: enabled`): a repository writer can mention
  `@mergecraft` in an inline finding thread and get one reply (#1378, #1498).
- Recurring dismissals, resolutions and thumbs-down reactions across two or more
  pull requests are proposed in the job summary. Guidance merged into
  `.mergecraft/approved-feedback.json` is used in later reviews (#1377, #1485).
- A deterministic risk grade on each review, which Jev can raise when
  `risk.mode: jev` is set. `blastRadiusOverride` now takes effect, including
  `flagFileGlobs` (#1489, #1500).
- Advisory review budget trends: `review.budget.target` compares the rolling
  median of tokens, cost and wall time with a target and can keep a tracking
  issue (#1494, #1500).
- A `review_event` Action input. `verdict` (the default) keeps today's
  behaviour. `comment` publishes every review as a COMMENT, whatever the
  verdict, and the run skips the automatic resolution of fixed-finding review
  threads, so an advisory reviewer can neither block nor unblock a merge. The verdict is
  still recorded and reported. An unknown value fails the run as a
  `configuration_error` before the agent starts (#1533).
- The golden corpus has its first human-adjudicated cases: the nine batch 002
  findings, confirmed by the maintainer, each with upstream evidence and an
  adjudication record. They are one rater's labels and establish no judge
  calibration, agreement or held-out split; batch 001's nine rows still have no
  provenance, so the corpus as a whole does not clear the `independent` bar
  (#1551).
- `analyzers.overrides.oxlint.landmines: true` runs the pinned
  `@interfere/landmines` rules through oxlint (#1554).
- `mergecraft provider auth --api-key-stdin` reads a local key from standard
  input (#1530).

### Fixed

#### Cli

- Auth registry anchor, config exits, gate keys, raw mask by @alexhawat and @claude in [#1579](https://github.com/alexhawat/mergeCraft/pull/1579)
- Align consumer pins and simplify the quickstart by @alexhawat in [#1530](https://github.com/alexhawat/mergeCraft/pull/1530)
- Keep config comments when roster commands write by @alexhawat and @claude in [#1455](https://github.com/alexhawat/mergeCraft/pull/1455)

#### Mcp

- Save git output where the OpenCode reviewer can read it by @sevn-one, @claude and @alexhawat in [#1476](https://github.com/alexhawat/mergeCraft/pull/1476)
- Enforce deadlines without blocking the event loop by @alexhawat in [#1462](https://github.com/alexhawat/mergeCraft/pull/1462)

#### Release

- Prepare main for 0.1.0a7 by @alexhawat and @claude in [#1582](https://github.com/alexhawat/mergeCraft/pull/1582)
- Queue promotions and tag verified images by @alexhawat in [#1527](https://github.com/alexhawat/mergeCraft/pull/1527)
- Commit the normalized release branch as github-actions[bot] by @alexhawat and @claude in [#1526](https://github.com/alexhawat/mergeCraft/pull/1526)

#### Review

- Charge roster usage, keep cost on write failure, unblock login lookup by @alexhawat and @claude in [#1574](https://github.com/alexhawat/mergeCraft/pull/1574)
- Recover blocked verdicts and report token cache usage by @alexhawat in [#1529](https://github.com/alexhawat/mergeCraft/pull/1529)
- Make token budget overruns advisory by @alexhawat in [#1478](https://github.com/alexhawat/mergeCraft/pull/1478)
- Dispatch roster peers concurrently and isolate failures by @alexhawat in [#1456](https://github.com/alexhawat/mergeCraft/pull/1456)

#### Other

- Revoke reviewer sessions and isolate provider attempts by @alexhawat in [#1532](https://github.com/alexhawat/mergeCraft/pull/1532)
- Preserve Git paths and skip deleted targets by @alexhawat in [#1528](https://github.com/alexhawat/mergeCraft/pull/1528)
- Enforce token ceiling per OpenCode step (avoid post-publish single-increment failure) by @alexhawat in [#1492](https://github.com/alexhawat/mergeCraft/pull/1492)
- Stop paid dispatch after exhaustion and keep all usage by @alexhawat and @claude in [#1597](https://github.com/alexhawat/mergeCraft/pull/1597)
- Exempt a forward pin bump from the freshness bound by @alexhawat and @web-flow in [#1460](https://github.com/alexhawat/mergeCraft/pull/1460)
- Patch OpenTelemetry trace context parsing by @alexhawat in [#1469](https://github.com/alexhawat/mergeCraft/pull/1469)
- Build gh and actionlint with Go 1.27.4 by @alexhawat and @claude in [#1522](https://github.com/alexhawat/mergeCraft/pull/1522)
- Record live review usage and type test imports by @alexhawat in [#1531](https://github.com/alexhawat/mergeCraft/pull/1531)
- Segment hunks by shared sections and hunk counts by @alexhawat and @claude in [#1598](https://github.com/alexhawat/mergeCraft/pull/1598)
- Exit 30 on bad envIndex; make add recoverable by @alexhawat and @claude in [#1599](https://github.com/alexhawat/mergeCraft/pull/1599)
- Isolate runs and record actual tool results by @alexhawat in [#1466](https://github.com/alexhawat/mergeCraft/pull/1466)
- Byte capture limit, embedded pin sync, drop statuses write by @alexhawat and @claude in [#1600](https://github.com/alexhawat/mergeCraft/pull/1600)
- Readable log redaction, temp cleanup, bounded analyzer capture by @alexhawat in [#1580](https://github.com/alexhawat/mergeCraft/pull/1580)
- Anchor ---/+++ hunk lines, strip one ./ prefix, correct stale docstrings by @alexhawat in [#1577](https://github.com/alexhawat/mergeCraft/pull/1577)
- Least-privilege workflow, python -m mergecraft, pins by @alexhawat in [#1576](https://github.com/alexhawat/mergeCraft/pull/1576)
- Split diffs on newline only, keep provider env indices unique, redact analyzer output before capping by @sevn-one, @claude and @alexhawat in [#1571](https://github.com/alexhawat/mergeCraft/pull/1571)
- Repeat the coverage pre-flight on a largely unread diff and correct coverage, advisory and read records by @alexhawat and @claude in [#1521](https://github.com/alexhawat/mergeCraft/pull/1521)

- Log lines keep directory paths, container image references and version
  strings instead of replacing them with `<redacted>`: a path whose segments are
  all ordinary words (including absolute paths and a `name=/path` value), an
  image reference whose labels, segments and tag are ordinary, and a bounded
  version string each survive the redactor. Secret-shaped tokens are redacted as
  before, in log lines and wherever else `redact_secrets` runs (#1560).
- Local coverage and mutation evidence runs remove their temporary source copy,
  coverage work directory and mutation results directory when the run returns or
  raises, so repeated local runs no longer accumulate `mergecraft-local-*`
  directories in the system temp directory (#1566).
- Analyzer output is capped while it is read: one reader per stream keeps at most
  32 MiB and discards the rest, so a chatty analyzer no longer grows the
  reviewer's memory (an analyzer streaming for three seconds took the parent from
  about 150 MB to about 8.8 GB before this change). The cap counts bytes, a
  truncated stream is cut on a redaction-safe boundary so no credential prefix is
  published, and an undecodable byte or a child that leaves a grandchild holding
  the pipe is reported instead of silently passing (#1566).
- An analyzer byte that is not valid UTF-8 no longer stalls the drain and reports
  a false timeout: the rest of the stream is read to end-of-stream, the stream is
  reported as cut, and the run keeps the child's real exit status. A grandchild
  that outlives the timeout holds the capture for one shared five-second drain
  instead of one per stream (#1566).
- The Action images bundle node-tar 8 behind a small stream-compatibility layer
  for npm, so the npm they ship no longer carries the tar 7 advisories that were
  fixed only in the new major.
- Secondary roster reviewers and file-group reviewers now count toward the
  run's token and cost budget and toward the cost it reports: each dispatch's
  usage is priced from the catalog, listed with the run's usage, and charged to
  the budget, so crossing the cost ceiling now ends the run instead of passing
  silently. Streamed usage is tracked per dispatch, so reviewers running at the
  same time, and a fallback after a failed attempt, are each charged in full
  (#1559).
- Once a run's budget is exhausted, no further paid provider call starts:
  queued file-group reviewers, secondary reviewers and further model-chain
  attempts are skipped and recorded as not dispatched, while work already in
  flight finishes and is charged. A skipped file group no longer adds a
  "produced no findings" run-health row (#1583, #1584).
- A secondary or file-group reviewer that exhausts the run budget now ends the
  run `inconclusive`, naming the budget, instead of `infra_error` (#1585).
- Every Action model-chain attempt is counted, not only the winner: a failed
  attempt that reported its usage only on completion is priced at the model it
  ran, listed and charged once (#1586).
- An OpenCode step that crosses the token ceiling still counts: its tokens and
  cost are kept in the attempt's usage and charged once, and a step that crosses
  the cost ceiling is no longer charged a second time when the attempt finishes
  (#1587).
- A secondary or file-group reviewer that times out or raises keeps the usage it
  had already streamed: it is listed once under that reviewer instead of
  appearing as unexplained context-expansion tokens. A reviewer that streamed no
  usage still lists none (#1588).
- A failure to write the findings file after a review keeps the run's recorded
  cost and tokens and is reported as an infrastructure error (exit `40`),
  instead of dropping the spend and reporting an operator configuration error
  (exit `30`). The empty-diff path reports infrastructure too (#1561).
- The first publisher-login lookup of a run no longer blocks the MCP server's
  event loop: async callers, including the progress-comment and run-record
  lookups, await it instead of running it on a worker thread and waiting for it,
  so other tool calls keep making progress (#1568).
- The hardened reference workflow no longer grants `statuses: write`: mergeCraft
  posts check-runs and needs only `checks: write`, so the extra scope is gone from
  the template, its generated example and the dogfood mirror (#1567).
- This repository's self-review attempt jobs no longer request
  `statuses: write` either; they keep `checks: write` for the check-runs they
  publish (#1595).
- `python -m mergecraft` now runs the CLI, so an interpreter without the console
  script on `PATH` can invoke it (#1570).
- `docs/agents.md`, `SECURITY.md` and `evals/README.md` name the current release
  again instead of a previous alpha, and tests keep them in step with
  `README.md` (#1570).
- Inline review comments on a hunk that contains a changed line starting with
  `--- ` or `+++ ` (for example a removed SQL `-- comment`) are no longer moved
  one line up: those prefixes are file headers only while no hunk is open
  (#1556).
- Offline JEV review keeps a changed line that looks like a file header in its
  hunk unit. A removed `-- a/old.sql` (rendered `--- a/old.sql`) or an added
  `++ b/x.py` (rendered `+++ b/x.py`) no longer renames the unit or drops out of
  its content, id and cache key: `---`/`+++` are headers only once the open
  hunk's line counts are consumed (#1589).
- Offline JEV hunk units take their path from the shared diff parser, so a
  Git-quoted path such as `"b/caf\303\251.md"` reads `café.md` and an analyzer
  finding on that file removes its residual unit. Text before the first
  `diff --git` line is no longer read as a file section (#1590).
- Mutation-survivor paths and trufflehog suppression paths keep a leading dot
  (`.github/…`, `.venv-dev/…`); only one leading `./` is removed, so a dotted
  path matches its own changed path and a dotted virtualenv still hits its
  suppression marker (#1563).
- Corrected five docstrings and comments that described behaviour the code does
  not have, and removed two unreachable branches they described: the explicit
  packet `Decision` is always recomputed, the user prompt is passed verbatim,
  `filter_diff`'s `changed_paths` is not read by the name matcher, and
  `withdrawn_fingerprints` withdraws only marker fingerprints (#1562).
- Every diff walker now splits diff text on `\n` only, as Git and `parse_diff`
  do: analyzer scoping, added-line and hunk iteration, the diff TOC, JEV hunk
  segmentation, diff-size budgets, diff summaries, triage, `lens`, and the
  added and deleted line counts of `describe`, the run record and baseline
  suppression. A carriage return, form feed or Unicode line separator inside a
  changed line no longer reads as a line break, and analyzer scoping reads
  file-header lines only before a file's first hunk.
- `provider delete` now records the highest freed env index as
  `providersEnvIndexHighWater` in `config.yaml`, so `provider add`,
  `workflow provider add`, `provider migrate` and `init` seeding never hand
  that index out again. Allocation also skips any index that still has
  `LLM_PROVIDER_<N>` or `MERGECRAFT_CUSTOM_PROVIDER_*_<N>` keys in the local
  `.env` or the environment, which covers registries written before the mark
  existed.
- Analyzer output longer than the per-stream cap is cut on a line boundary (a
  token boundary for one long line) before redaction and capped again after it,
  so redaction always sees whole values while its work stays bounded by the cap.
  A quoted value the cut would leave open is dropped whole.
- The analyzer capture limit is counted in UTF-8 bytes everywhere, not only by
  the pipe reader: the redaction-safe cut and the cap after redaction no longer
  count characters, so a multi-byte stream never keeps more than the limit and
  is cut on a character boundary. The notice now reads "exceeded the capture
  limit of N bytes (UTF-8) per stream" instead of calling the bytes characters;
  the 8,000-character display limit is separate (#1591).
- A dependency advisory already present on the base branch is no longer reported
  as introduced by the pull request. The base copy of a lock file is scanned from
  a scratch path, so its advisories never matched their head twins and every one
  read as new. When the base side cannot be scanned, novelty is now `unknown`
  rather than `true`, and an advisory with no fixed version is no longer told to
  "upgrade to a patched version" (#1518).
- A verdict submitted with most of a large diff unread is refused up to three
  times instead of once, while at least 200 added lines and more than a tenth of
  the change remain unread. The repeated refusal says how much is unread. It is
  still guidance: after the third the submission is accepted (#1516).
- A review of a high-risk change, or one with 1,000 or more added lines, that
  opened fewer than five source files beyond the diff is sent back once to read
  the code the change depends on. The packet's `run_metrics` records how many
  submissions the pre-flights refused and how much was unread at the first one
  (#1516).
- The evidence packet's `coverage` section now carries `added_lines_total` and
  `added_lines_read` beside the delivery counts (packet schema `1.22.0`), and the
  coverage line of a fully delivered change says how many added lines were read,
  so "complete" is not taken to mean every line was read (#1517).
- An analyzer with no pinned build for the platform fails once instead of being
  retried three times with a delay (#1519).
- `git ls-files` operands are no longer recorded as files the review read (#1520).

- Streaming OpenCode (and NDJSON CLI) reviews now charge token usage per
  provider step against the configured ceiling, stop the model before further
  spend when a step would exceed it, and record only the remaining usage delta
  at dispatch finalize. This prevents a long single-session review from
  passing publication and then failing the run with a multi-million-token
  "single increment" accounting lump, as on downstream installs pinned before
  0.1.0a6 (#1477 follow-up).
- A read-only review that fails the checkout integrity check now names which
  repo-relative paths changed (`added` / `removed` / `modified`, capped per group
  with a `+N more` suffix) in the error and run record, instead of only reporting
  that the tree changed.

- The full file that `git show <rev>:<path>` saves, and any other oversized `git`
  output, is now readable by an OpenCode reviewer in every run. The files were
  written to the top of the run temp directory, which OpenCode may only read when
  mergeCraft created that directory itself; with an operator-set
  `MERGECRAFT_TEMP_DIR` the agent got a five-line preview and a path it could not
  open, and re-queried Git in small pieces instead (162 Git calls in one
  38-minute review). Saved output now goes to a private `git-read-*` child that
  is granted on its own, and the preview is 120 lines with the total line count
  (#1474).

- The pin freshness gate exempts a branch whose pin is itself on the default
  branch. It used to fail on the pin bump that clears a stale backlog, because
  it measured the default branch's own debt: the same trap rule 4 was moved off
  the PR gate for (#669), one rule over. The bound had been raised 100 → 120 →
  200 → 250 commits instead, and 404 commits of audit work tripped it again.

- `mergecraft agent assign-model` and the other `agent`, `model` and `provider`
  commands that write `.mergecraft/config.yaml` now work on the commented config
  that `mergecraft init` generates. They used to stop with a "refusing to rewrite"
  traceback, so the Quickstart failed at its model step. Only the keys a command
  changes are rewritten; comments elsewhere in the file are kept (#1336, #1455).

- Legacy `mergecraft auth <provider>` now finds the provider registry from any
  directory of a checkout and writes the indexed `LLM_PROVIDER_<N>_…` key, with
  its confirmation naming the key it wrote. It used to read the registry from
  the working directory, so a run from a subdirectory silently wrote the flat
  legacy secret and skipped the indexed wiring (#1557).
- A provider registry row with a nonnumeric, missing or `null` `envIndex` makes
  `provider add`, `workflow provider add` and `provider status` (with or without
  `--json`) exit `30` with a message naming the provider and `envIndex`, instead
  of a traceback and exit `1`, or a new row allocated into a registry the
  settings reject. Neither `config.yaml` nor `.env` is changed (#1592).
- `provider add` and `workflow provider add` now fail when the local
  `LLM_PROVIDER_<N>` label cannot be written, instead of printing success with
  the label missing. The label is written before the registry row, and `.env`
  is restored byte for byte (or removed, if the write created it) when either
  write fails, so a failed attempt leaves neither and repeating the command
  registers the provider once, at the same index (#1593).
- `config show` and `config explain` exit `2` with a plain message for an
  unknown key instead of `30` with the message quoted twice; `config show
  models` shows the whole configured fallback chain; and a missing model chain
  prints one actionable line instead of a traceback (#1569).
- An unknown rule id under `gates.override` is now an error that names the key
  and lists the valid ids, instead of a silently stored override that is never
  selected (#1564).
- `mergecraft gha token` writes its `::add-mask::` command raw and escaped to
  stdout, like the other workflow commands, so Rich markup, soft-wrapping and
  colour can no longer change the string the runner masks (#1558).
- CLI help and error tests no longer depend on terminal width: a phrase that
  wraps across a Rich panel border is matched through one shared normaliser
  (#1565).

- Each server-dispatched reviewer gets a revocable token, so a timed-out reviewer
  loses access instead of running on; Cursor deadlines cancel the remote run;
  each Codex attempt has a private home; and Claude failover respects the
  untrusted tier (#1326, #1327, #1328, #1532).
- A late blocker can correct the same attempt's approval to request changes, an
  exhausted offline review still writes its JSON report, and the run record
  separates fresh and cached input tokens (#1483, #1502, #1529).
- Claude Code, Codex, Gemini and OpenCode run in the checkout under review, and
  share one process supervisor (#1370, #1465).
- Triage handles quoted Git paths and real top-level `a/` and `b/` directories,
  file-list analyzers skip deleted files, and the analyzer sandbox starts on macOS
  Bash 3.2 (#1306, #1499, #1528).
- Traces are separate for each review in one process, Codex tool spans keep their
  arguments and results, and a custom CA reaches the Node agent CLIs
  (#1375, #1466).
- Preparing a release updates the supported version in `SECURITY.md`, and the
  merge-back updates the default install ref in `evals/README.md`. Both were left
  on the previous release, which failed the release branch's own checks.
- An install without the example-workflow defaults files falls back to the
  current minimal Action pin (`v0.1.0a6`) instead of `v0.1.0a1`. `make
  pins-check` now fails when the embedded fallback in `mergecraft.pins` differs
  from `defaults.yaml`, and the release merge-back refreshes its tag and commit
  with the other pins (#1594).
- Invalid option values exit `2` and a missing review base exits `30`
  (#1343, #1530).
- The hardened workflow gate fails when the review step itself failed
  (#1376, #1471).

### Changed

#### Agents

- Split the OpenCode harness by @alexhawat and @claude in [#1496](https://github.com/alexhawat/mergeCraft/pull/1496)
- Split model and agent resolution by @alexhawat in [#1487](https://github.com/alexhawat/mergeCraft/pull/1487)
- Share CLI attempt supervision by @alexhawat in [#1465](https://github.com/alexhawat/mergeCraft/pull/1465)

#### Other

- Run independent analyzers concurrently by @alexhawat in [#1464](https://github.com/alexhawat/mergeCraft/pull/1464)
- Defer command imports and trim version startup by @alexhawat in [#1461](https://github.com/alexhawat/mergeCraft/pull/1461)
- Enforce imports and type MCP tools strictly by @alexhawat in [#1479](https://github.com/alexhawat/mergeCraft/pull/1479)
- Split ledger storage and record rendering by @alexhawat in [#1511](https://github.com/alexhawat/mergeCraft/pull/1511)
- Reuse run-scoped PR and workflow snapshots by @alexhawat in [#1463](https://github.com/alexhawat/mergeCraft/pull/1463)
- Split review publication and thread resolution by @alexhawat in [#1484](https://github.com/alexhawat/mergeCraft/pull/1484)
- Drop unused package re-exports by @alexhawat in [#1575](https://github.com/alexhawat/mergeCraft/pull/1575)
- Extract shared review pipeline phases by @alexhawat in [#1482](https://github.com/alexhawat/mergeCraft/pull/1482)
- Extract shared YAML editing engine by @alexhawat in [#1512](https://github.com/alexhawat/mergeCraft/pull/1512)

- Token use reported at the end of a review is advisory: passing
  `runBounds.tokenBudget` or its tolerance warns and stays in the run record
  without failing the review. OpenCode streams are the exception: their steps are
  still stopped at the ceiling (#1478, #1492).
- Secondary reviewers at the same dependency level run concurrently, and one
  provider's failure no longer silences its peers. A concurrent reviewer must
  record its own outcome, including an empty one (#1369, #1456).
- Independent analyzers run concurrently, up to four at a time (#1368, #1464).
- MCP tool calls enforce their declared deadlines, reporting expiry as error
  `-32000`, and blocking work no longer stalls the server (#1366, #1462).
- A run reuses its pull request, file, workflow and base-configuration reads
  instead of repeating them (#1367, #1463).
- `mergecraft --version` and root help load far less code (#1365, #1461).
- Evidence packets move to schema `1.22.0`; older version-1 packets stay readable
  (#1473, #1517).
- The round cap counts author changes: base-only merges, rebases and repeat
  reviews of one head keep the round (#1449, #1529).
- `make ci` and `make ci-resume` now run `make pyright-new-tests`, which only CI
  ran before, so a type error in a new test module fails the local gate too. An
  unset `MERGECRAFT_TEST_TYPE_BASE` means `origin/main` instead of a `KeyError`,
  and test modules not committed yet are checked (#1581).

### Docs

- Mark golden batch 001 as not planned by @alexhawat and @claude in [#1549](https://github.com/alexhawat/mergeCraft/pull/1549)

### Internal

#### Action

- Pin self-review to verified manifest 26b6b5c6 by @mergecraft-reviewer and @github-actions in [#1525](https://github.com/alexhawat/mergeCraft/pull/1525)
- Prepare verified image manifest f5a6f54c by @mergecraft-reviewer and @github-actions in [#1524](https://github.com/alexhawat/mergeCraft/pull/1524)
- Pin self-review to verified manifest 1ffb0286 by @alexhawat with @mergecraft-reviewer and @github-actions in [#1459](https://github.com/alexhawat/mergeCraft/pull/1459)
- Prepare verified image manifest d0eac979 by @mergecraft-reviewer and @github-actions in [#1457](https://github.com/alexhawat/mergeCraft/pull/1457)

#### Deps

- Bump pyyaml from 6.0.3 to 6.0.4 in the python-patch-minor group by @alexhawat with @dependabot in [#1573](https://github.com/alexhawat/mergeCraft/pull/1573)
- Bump the github-actions-patch-minor group across 1 directory with 4 updates by @alexhawat with @dependabot in [#1541](https://github.com/alexhawat/mergeCraft/pull/1541)
- Bump astral-sh/setup-uv from 8.3.2 to 10.4.0 in /.github/actions/bootstrap by @alexhawat with @dependabot in [#1543](https://github.com/alexhawat/mergeCraft/pull/1543)
- Bump actions/create-github-app-token from 2.2.2 to 3.4.0 in /get-installation-token by @alexhawat with @dependabot in [#1544](https://github.com/alexhawat/mergeCraft/pull/1544)
- Bump logfire from 5.6.0 to 6.0.0 by @alexhawat with @dependabot in [#1539](https://github.com/alexhawat/mergeCraft/pull/1539)
- Bump python from `9ab8d9c` to `3fe1a0b` in /docker by @alexhawat with @dependabot in [#1547](https://github.com/alexhawat/mergeCraft/pull/1547)
- Bump the agent-clis-patch-minor group across 1 directory with 4 updates by @alexhawat with @dependabot in [#1540](https://github.com/alexhawat/mergeCraft/pull/1540)
- Bump the python-patch-minor group across 1 directory with 16 updates by @alexhawat with @dependabot in [#1545](https://github.com/alexhawat/mergeCraft/pull/1545)
- Bump actions/github-script from 7.1.0 to 9.0.0 by @dependabot in [#1542](https://github.com/alexhawat/mergeCraft/pull/1542)
- Bump the github-actions-patch-minor group across 1 directory with 2 updates by @alexhawat with @dependabot in [#1506](https://github.com/alexhawat/mergeCraft/pull/1506)
- Bump astral-sh/setup-uv from 8.3.2 to 10.3.3 by @dependabot in [#1507](https://github.com/alexhawat/mergeCraft/pull/1507)
- Bump the python-tracing group with 2 updates by @alexhawat with @dependabot in [#1505](https://github.com/alexhawat/mergeCraft/pull/1505)
- Bump the agent-clis-patch-minor group in /docker/agent-clis with 4 updates by @dependabot in [#1504](https://github.com/alexhawat/mergeCraft/pull/1504)

#### Evals

- Record golden batch 002 human decisions by @alexhawat and @claude in [#1578](https://github.com/alexhawat/mergeCraft/pull/1578)
- Build the hitl batch 002 source from fixtures by @alexhawat and @claude in [#1548](https://github.com/alexhawat/mergeCraft/pull/1548)
- Publish golden review packets and upstream evidence by @alexhawat and @claude in [#1536](https://github.com/alexhawat/mergeCraft/pull/1536)
- Add hitl review builder for golden batch 002 by @alexhawat and @claude in [#1534](https://github.com/alexhawat/mergeCraft/pull/1534)

#### Review

- Switch the advisory reviewer from Claude Opus 5.5 to Sonnet 5.5 by @alexhawat and @claude in [#1552](https://github.com/alexhawat/mergeCraft/pull/1552)
- Add advisory Claude Opus 5.5 reviewer on the Anthropic API by @alexhawat and @claude in [#1533](https://github.com/alexhawat/mergeCraft/pull/1533)

#### Other

- Drop unused package re-exports by @alexhawat in [#1535](https://github.com/alexhawat/mergeCraft/pull/1535)
- Drop unused normalize_failure package re-export by @alexhawat in [#1515](https://github.com/alexhawat/mergeCraft/pull/1515)
- Drop unused package re-exports by @alexhawat in [#1513](https://github.com/alexhawat/mergeCraft/pull/1513)
- Enable the re-approval fast path for this repository by @alexhawat and @web-flow in [#1468](https://github.com/alexhawat/mergeCraft/pull/1468)
- Skip Python 3.15 Docker base images by @alexhawat in [#1546](https://github.com/alexhawat/mergeCraft/pull/1546)
- Drop unused package re-exports by @alexhawat in [#1453](https://github.com/alexhawat/mergeCraft/pull/1453)
- Drop unused package re-exports by @alexhawat in [#1555](https://github.com/alexhawat/mergeCraft/pull/1555)
- Drop unused package re-exports by @alexhawat in [#1495](https://github.com/alexhawat/mergeCraft/pull/1495)
- Drop unused package re-exports by @alexhawat in [#1510](https://github.com/alexhawat/mergeCraft/pull/1510)
- Drop unused package re-exports by @alexhawat in [#1488](https://github.com/alexhawat/mergeCraft/pull/1488)
- Merge 0.1.0a6 back by @alexhawat and @noreply with @mergecraft-reviewer and @github-actions in [#1452](https://github.com/alexhawat/mergeCraft/pull/1452)
- Take the app pid from the runner, not a child-written file by @alexhawat and @claude in [#1509](https://github.com/alexhawat/mergeCraft/pull/1509)
- Run the new-test type gate in make ci by @alexhawat and @claude in [#1581](https://github.com/alexhawat/mergeCraft/pull/1581)
- Pin the rules check to GitHub Actions in expected rulesets by @alexhawat and @claude in [#1550](https://github.com/alexhawat/mergeCraft/pull/1550)
- Split checks into PR / merge-queue / release tiers by @alexhawat in [#1501](https://github.com/alexhawat/mergeCraft/pull/1501)
- Run static checks in parallel with acceptance gates by @alexhawat and @claude in [#1497](https://github.com/alexhawat/mergeCraft/pull/1497)

### Other

- Opt-in oxlint landmines plugin for agent test-honesty linting by @alexhawat and @claude in [#1554](https://github.com/alexhawat/mergeCraft/pull/1554)
- Name changed paths in checkout integrity failures by @alexhawat in [#1491](https://github.com/alexhawat/mergeCraft/pull/1491)

## 0.1.0a6
### Breaking — action required

- A review run that returns no structured output (the model never calls
  `set_output`, or its findings payload does not parse) now ends `inconclusive`,
  exit code `20`, on both the Action and the CLI. The CLI used to exit `30`, the
  Action classified the run `infra_error` (`40`), and a CLI run without `--json`
  could pass silently. **Fix:** treat `20` as "no verdict, re-run"; scripts that
  branched on `30` or `40` for this case need to accept `20` (#1293, #1406).
- The hardened consumer workflow template, and this repository's `mergecraft review`
  gate, now fail the job when the review was skipped (a fork pull request or no
  provider credential), so a required check can no longer pass unreviewed.
  **Fix:** to keep the old behaviour, set `SKIPPED_REVIEW: pass` on the review job
  (the skip is then a warning); otherwise re-run `mergecraft workflow sync` to pick
  up the template (#1292, #1393, #1403).
- New `review.rosterRequired` setting (`all` | `marked`), default `all`: when any
  configured secondary reviewer fails, times out or cannot be dispatched, the run is
  `inconclusive` even though the primary verdict was accepted, and each secondary
  reviewer now runs under its own deadline. **Fix:** set `review.rosterRequired:
  marked` and `required: true` on the reviewers that must succeed to keep the other
  reviewers best-effort (#1399).
- An `approve` verdict on a run that does not pass (coverage, prep, token budget,
  a required reviewer, or a failure while finalizing) is now published as a comment
  that names the reason, an approval the same run posted earlier is dismissed, and
  earlier finding threads are not resolved as fixed. Automation that expected an
  `APPROVE` review in those cases must read the `mergecraft` check instead (#1399,
  #1406).
- Instruction discovery now covers only repository-authored files: it skips
  dependency, virtualenv, vendored, build-output, tool-cache and test-fixture
  directories (`fixtures`, `__fixtures__`, `testdata`, `*.egg-info`), and
  `instructionExtraFilenames` matches at the repository root only, as documented.
  **Fix:** move an instruction file that lived in a skipped directory, or a nested
  extra instruction file, to a path the walk reads or to the repository root (#1384).
- The MCP `git` tool and its child processes no longer read system or global git
  config, and `-C`, `--git-dir` and `--work-tree` are accepted only for checkouts
  registered for the run, so `-C` into a nested repository or a submodule is
  refused. **Fix:** a self-hosted runner that relied on `http.proxy` or `sslCAInfo`
  in the global git config for `git_fetch` should set the proxy environment
  variables instead (#1394).
- `MERGECRAFT_TRACING=false` and `--no-tracing` now always disable tracing, even
  when `.mergecraft/config.yaml` enables it. A sink `tokenRef` may name only
  `MERGECRAFT_LOGFIRE_TOKEN`, `LOGFIRE_TOKEN` or `MERGECRAFT_TRACING_TOKEN_*`, and
  on untrusted runs a sink `endpoint` or `tokenRef` from repository config is
  ignored. **Fix:** supply the endpoint through `MERGECRAFT_OTEL_ENDPOINT`,
  `--otel-endpoint` or the `otel-endpoint` input, and rename any other `tokenRef`
  to a tracing token name (#1295, #1402).
- Offline review temporary directories (`mergecraft-diff-review-*`) are removed when
  the process exits; the evidence folder is kept. **Fix:** set `MERGECRAFT_KEEP_TMP`
  to keep the directories (#1406).
- `mergecraft init` now adds `.env` and `.mergecraft/config.local.yaml` to
  `.gitignore` and warns when `.env` is already tracked, and the local credential
  writers (`provider auth --scope local|both`, `auth`, `jev enable`,
  `tracing logfire`) refuse to write into a `.env` that Git tracks. **Fix:** stop
  tracking the file (`git rm --cached .env`) and rotate any credential it already
  held (#1296, #1393).
- The optional external SkillSpector backend for the agent-security analyzer is
  removed; the scan now runs fully in process. **Fix:** none needed unless you
  installed SkillSpector for it; its corroboration pass no longer runs (#1397).
- Policy rule and waiver `scope.path` globs now use the same gitignore-style dialect as
  `review.ignorePaths`: `**/` matches zero directories and `*` stays inside one path
  segment, and `scope.org` / `scope.repo` compare case-insensitively. A rule scoped
  `src/*` no longer covers nested files; the run log names every rule this narrows.
  **Fix:** change `src/*` to `src/**` where nested files must stay covered (#1424).
- A `generated/` directory is reviewed by default, and the `generated` fast path needs a
  generated-file marker in the file. **Fix:** add `**/generated/**` to
  `review.ignorePaths` to keep skipping it (#1424).
- `--config` or `MERGECRAFT_CONFIG` naming a file that does not exist is now a
  configuration error (exit `30`); the run used to fall back silently to the committed
  config or the defaults. **Fix:** point it at an existing file, or unset it (#1337,
  #1430).
- `mergecraft --format json <command>` exits `2` ("has no JSON output") for commands
  without JSON output, such as `doctor` and `config show`; they used to exit `0` and
  print a table. Commands with their own `--json` or `--format json` now honour the root
  flag. **Fix:** drop the root flag for those commands, or handle exit `2` (#1343,
  #1441).
- An unknown id exits `2` (was `30`) for `agent show`, `agent-local show`, `lens show`,
  `analyzers explain`, `memory show`, `eval replay` and `eval promote`, as do an unknown
  agent role and an unknown `--after` agent. **Fix:** scripts that branched on `30` for
  a missing id need to accept `2` (#1343, #1441).
- `eval gate`, `eval list` and `eval replay-bank` exit `30` when an explicit `--bank`
  path does not exist, instead of passing as an empty bank. **Fix:** pass an existing
  bank, or omit `--bank` to use the default (#1343, #1441).
- `mergecraft update` installs the latest published release and keeps installed extras
  such as `tracing`; it no longer installs `main` by default. **Fix:** pass `--ref main`
  for the old behaviour (#1342, #1441).
- Runs that publish with only the Actions job token no longer carry finding-ledger rows
  over from earlier review rounds, because reviews posted as `github-actions[bot]` are
  not trusted as mergeCraft's own. **Fix:** publish with a reviewer App token or a PAT
  to keep ledger history across rounds (#1312, #1425).

### Removed

- The optional SkillSpector backend of the agent-security analyzer (see Breaking
  above) (#1397).
- This repository's separate App approval workflow (`mergecraft-approve.yml`) and
  its `approve_app_review.py` helper; the `mergecraft review` check remains the
  merge gate (#1415).

### Security

- `establish_review_scope` only reads a `diff_path` that resolves, symlinks
  followed, under a registered checkout, the run tmpdir or
  `MERGECRAFT_TEMP_DIR` (#1257).

- The Action `cwd` input is confined to `GITHUB_WORKSPACE`: `../..` or an
  absolute path outside it is a configuration error (#1259).

- The git askpass helper writes the token single-quoted via `printf '%s\n'` and
  rejects tokens with control characters, so shell metacharacters in a token are
  never interpreted (#1260).

- Config: a config file that cannot be parsed now fails the run closed (`config parse error: <file> (<ErrorType>)`, no YAML values echoed) instead of warning and loading defaults ([#1249](https://github.com/alexhawat/mergeCraft/issues/1249))
- Config: duplicate mapping keys at any depth are rejected, naming the key and line, instead of silently keeping the last value ([#1250](https://github.com/alexhawat/mergeCraft/issues/1250))

- Untrusted runs use only mergeCraft's pinned managed analyzer binaries and shipped
  rules with a neutral scanner configuration. Filtered egress, namespace wrapping
  and resource limits apply on every trust tier whenever egress is filtered, and
  analyzer scratch and output live outside the checkout and are cleared per run.
  On untrusted runs, Semgrep-family scans ignore `.semgrepignore` and VCS ignore
  files, buf, oasdiff and ast-grep read bundled configuration (ast-grep runs only
  when the PR base carries `sgconfig.yml`), and checkov runs outside the checkout
  (#1397, #1407).
- The OpenCode and Claude driver run configs refer to the provider API key and
  the per-run MCP bearer by environment variable name instead of holding the value.
  The OpenCode run config is written owner-only into a private run directory,
  agent credential files (`auth.json`, `mcp.json`) are created with mode `0600`,
  and the Claude config directory is denied to Claude's read and edit tools
  (#1395, #1405).
- The MCP `upload_file`, `git ls-remote` and shell tools share one credential-path
  check that resolves paths before matching, and `ls-remote` queries only `origin`
  or a registered checkout (#1394).
- Finding-ledger rows read back from review bodies are limited to markers
  mergeCraft wrote, with timestamps no later than the current time (#1401).

- Credential keys such as `DB_PASSWORD`, `OPENAI_API_KEY` and `aws_secret_access_key`
  are redacted in structured payloads by the same rule the environment filter uses, and
  npm tokens, Slack webhooks and short passwords are redacted too (#1428).

- `docs/trust-policy.md` states that `trust.sandboxTrustedAuthors` trusts author-chosen
  commit emails and does not authenticate the author (#1310, #1434).

### Added

- Re-approve a passed PR whose only new edit is changelog prose by @sevn-one and @claude in [#1285](https://github.com/alexhawat/mergeCraft/pull/1285)

- `mergecraft findings outcomes` aggregates several pull requests (repeat `--pr`)
  and runs a known-clean false-positive check: `--known-clean N` fetches a PR known
  to need no findings (for example a golden `clean` case) and counts every finding
  published on it as a false positive. The merge state is now read from GitHub
  unless `--merged/--not-merged` overrides it. Advisory only; it never moves a
  verdict (#1165).

- `review.fastPath.reapproval` carries a trusted mergeCraft pass over to a new
  head whose only PR-authored change since the review is changelog prose — a
  one-line `CHANGELOG.md` fix, or a merge of the base branch whose only conflict
  resolution was the changelog — with zero LLM calls and no repeated full-diff
  reads, agents, analyzers or static checks. The prior pass must be the newest
  `mergecraft-approval` success on the reviewed head from an App in
  `reapproval.trustedCheckApps` (never `github-actions`), for the same pull
  request, target branch and review policy (a digest of `.mergecraft`, the
  workflow file and the mergeCraft version, stamped on every approval check while
  the option is on). Every path changed since the review must be a qualifying
  prose edit or inherited from the base untouched by the pull request, every
  other PR-authored change must equal the reviewed one, and file modes must match;
  anything else, or any read failure, is the normal review. Both checks name the
  prior review, the compared SHAs, the qualifying path, what ran, what was reused
  and what was skipped; other required checks are not reused. The packet records
  it in `triage.reapproval` (schema `1.20.0`). Off by default (#1284).

- The analyzer pipeline adds a `scanner-config-changed` finding (Minor, tool
  `scanner-config`) on untrusted runs for each changed file that a catalog scanner
  reads as configuration, an ignore list or a plugin, so a pull request that edits
  scanner configuration is visible in the review (#1407).

- New troubleshooting, upgrade, cost, architecture and uninstall pages, an extended
  glossary, and a README rebuilt around a quickstart; the agent prompts moved to
  `docs/agents.md` (#1434).

- `mergecraft doctor` has a `workflow auth` row and exits `30` when the workflow passes
  no credential the repository holds; it warns when `gh` cannot list the repository's
  secrets (#1333, #1430).

- `mergecraft update --dry-run` previews the install command, and `--ref` selects a git
  install (#1342, #1441).

- biome and oxlint have their own JSON parsers, so a repository with `biome.json` gets
  JS lint findings, and `make catalog-check` runs each manifest's parser on its fixture
  (#1429).

### Fixed

#### Agents

- Fail over on outages, keep Codex logins, prompt via stdin by @alexhawat and @claude in [#1433](https://github.com/alexhawat/mergeCraft/pull/1433)
- Bound agent runs by wall clock and kill cancelled CLIs by @alexhawat and @claude in [#1422](https://github.com/alexhawat/mergeCraft/pull/1422)
- Reference the MCP bearer env var in the Claude MCP config by @alexhawat and @claude in [#1405](https://github.com/alexhawat/mergeCraft/pull/1405)
- Reference credential env vars in OpenCode run config by @alexhawat and @claude in [#1395](https://github.com/alexhawat/mergeCraft/pull/1395)

#### Analyzers

- Exit handling, SARIF, CRAP and JS lint parsers by @alexhawat and @claude in [#1429](https://github.com/alexhawat/mergeCraft/pull/1429)
- Pin remaining untrusted scanner config sources by @alexhawat and @claude in [#1407](https://github.com/alexhawat/mergeCraft/pull/1407)
- Resolve and confine analyzers by trust tier by @alexhawat and @claude in [#1397](https://github.com/alexhawat/mergeCraft/pull/1397)

#### Ci

- Pass the review gate when every changed file is ignored by @alexhawat and @claude in [#1447](https://github.com/alexhawat/mergeCraft/pull/1447)
- One workflow template source; fail review gate when skipped by @alexhawat and @claude in [#1403](https://github.com/alexhawat/mergeCraft/pull/1403)

#### Cli

- Output and exit-code contracts, release updates, help hygiene by @alexhawat and @claude in [#1441](https://github.com/alexhawat/mergeCraft/pull/1441)
- Wire CI credential on auth; fix config, traces, cwd, plan by @alexhawat and @claude in [#1430](https://github.com/alexhawat/mergeCraft/pull/1430)

#### Mcp

- Protect full clones; flag api-only and stale-base runs by @alexhawat and @claude in [#1426](https://github.com/alexhawat/mergeCraft/pull/1426)
- Bind git options to registered checkouts, share path denylist by @alexhawat and @claude in [#1394](https://github.com/alexhawat/mergeCraft/pull/1394)

#### Release

- Normalize the prepared branch for release-only gates by @alexhawat and @web-flow in [#1440](https://github.com/alexhawat/mergeCraft/pull/1440)
- Regenerate agent packages on the release branch by @alexhawat and @web-flow in [#1421](https://github.com/alexhawat/mergeCraft/pull/1421)

#### Review

- Offline outcome parity, KEEP_TMP cleanup, thread resolution by @alexhawat and @claude in [#1406](https://github.com/alexhawat/mergeCraft/pull/1406)
- Resolve the run outcome before publishing the review by @alexhawat and @claude in [#1399](https://github.com/alexhawat/mergeCraft/pull/1399)

#### Other

- Sandbox startup classification, ruff severity, group-kill on timeout, off-loop subprocess calls by @sevn-one, @claude and @alexhawat in [#1275](https://github.com/alexhawat/mergeCraft/pull/1275)
- Limit instruction discovery to repo-authored paths by @alexhawat and @claude in [#1384](https://github.com/alexhawat/mergeCraft/pull/1384)
- Bound dependency prep and keep publication evidence by @alexhawat and @claude in [#1436](https://github.com/alexhawat/mergeCraft/pull/1436)
- Parse git-quoted paths with one shared diff parser by @alexhawat and @claude in [#1423](https://github.com/alexhawat/mergeCraft/pull/1423)
- Close vacuous eval gates, harden live campaign by @alexhawat and @claude in [#1432](https://github.com/alexhawat/mergeCraft/pull/1432)
- Tighten ledger marker parsing and row acceptance by @alexhawat and @claude in [#1401](https://github.com/alexhawat/mergeCraft/pull/1401)
- Keep camelCase directory names in absolute paths readable by @sevn-one and @claude in [#1286](https://github.com/alexhawat/mergeCraft/pull/1286)
- Keep analyzer ids and file names, bound redaction work by @alexhawat and @claude in [#1428](https://github.com/alexhawat/mergeCraft/pull/1428)
- Scope TruffleHog URI canary; document PageIndex pilot by @sevn-one and @alexhawat in [#1418](https://github.com/alexhawat/mergeCraft/pull/1418)
- Operator-side tracing and enterprise config on untrusted runs by @alexhawat and @claude in [#1402](https://github.com/alexhawat/mergeCraft/pull/1402)
- Shared policy glob dialect and tighter fast-path triage by @alexhawat and @claude in [#1424](https://github.com/alexhawat/mergeCraft/pull/1424)
- Carryover, ledger trust, review size, learnings, GitHub retries by @alexhawat and @claude in [#1425](https://github.com/alexhawat/mergeCraft/pull/1425)
- Analyzer dedup, CI evidence identity and fingerprint stability by @alexhawat and @claude in [#1437](https://github.com/alexhawat/mergeCraft/pull/1437)
- Gitignore init credentials, fail skipped reviews, disclose Jev by @alexhawat and @claude in [#1393](https://github.com/alexhawat/mergeCraft/pull/1393)
- Permalink redaction, Craft changelog heading, trufflehog canaries, outcome FP check by @sevn-one and @claude in [#1287](https://github.com/alexhawat/mergeCraft/pull/1287)
- Correctness and confinement fixes from the 2026-11-09 audit by @sevn-one, @claude and @alexhawat in [#1276](https://github.com/alexhawat/mergeCraft/pull/1276)
- Resource-hygiene fixes from the 2026-11-09 audit (timeouts, leaks, reaping, sink redaction) by @sevn-one and @claude in [#1278](https://github.com/alexhawat/mergeCraft/pull/1278)
- Harden git_fetch refspecs, Darwin seatbelt reads, native author permission, and sandbox tier advice by @sevn-one and @claude in [#1279](https://github.com/alexhawat/mergeCraft/pull/1279)
- Close redaction and env leaks (F1, F14, F15, F12) by @sevn-one, @claude and @alexhawat in [#1280](https://github.com/alexhawat/mergeCraft/pull/1280)
- Fail closed on config parse/duplicate keys, bind config hash to loaded files, harden jev/sandbox/git/issue-tool edges by @sevn-one, @claude and @alexhawat in [#1277](https://github.com/alexhawat/mergeCraft/pull/1277)

- GitHub permalinks stay readable in analyzer output, PR comments and traces.
  `blob`/`tree`/`commit` links with a 40- or 64-hex SHA, `actions/runs/<id>(/job/<id>)`
  and `pull`/`issues/<n>` links are exempt from the entropy pass, but only when
  the owner, repo and every path segment would survive redaction on their own;
  query strings and fragments are still redacted, and a token pasted into the path
  still blanks the link (#1281).

- The release publish step accepts Craft's unbracketed `## <version>` changelog
  heading as well as `## [<version>] — <date>`, so the GitHub release is no longer
  left half-done after PyPI publishes (#1226).

- The release prepare job regenerates the per-harness agent packages on the release
  branch, so `make agent-packages-check` no longer fails there. Craft advances
  `docs/consumer-release.json`, but the committed packages kept the previous tag in
  the `{{DOCUMENTATION_REF}}` prose and in every `blob/v<release>/` docs link, so
  CI/CD's `make ci` failed and the publish job aborted before uploading. Pull
  request CI could not catch it: that file only changes during a release.

- The same prepare job normalizes the release branch for the other gates that
  only a release can trip: the hand-written `## [Unreleased]` entries fold into the
  section Craft cut and `## [Unreleased]` moves back above it, empty, so the GitHub
  release notes carry the curated breaking-change and action-required text; and
  `tests/docs/fixtures/agent_package_documentation.json` is repointed at the tag
  being released. `make release-normalize` does this for a local `craft prepare`.
  Before this, a release shipped notes built only from Craft's generated list and
  left the tag describing shipped work as unreleased. Both failures aborted the a6
  publish job before PyPI was touched.

- Two URL-credential redaction canaries no longer trip TruffleHog's `URI` detector
  on a full-tree scan: the test assembles its synthetic userinfo at runtime and the
  changelog prose uses a `<password>` placeholder (#1217).

- MCP `shell` and the repository tools (`git`, `git_fetch`, `push_branch`, `push_tags`,
  `delete_branch`, `commit_changes`) no longer run blocking subprocess calls on the
  event loop (they run via `asyncio.to_thread`), so a slow command stops stalling every
  other tool call. A shell command that times out and then also fails the post-kill
  drain is now reaped and returns the output gathered so far instead of raising (#1243).

- An analyzer timeout now kills the analyzer's whole process group. The runner
  starts analyzers as session leaders and `killpg`s them on timeout, so grandchildren
  no longer outlive the gate (#1242).

- ruff diagnostics are no longer all blocking Major: ruff emits `severity: error`
  for every rule, so the parser now keeps Major only for bug-class rule codes
  (syntax errors, undefined names, bugbear, security, pylint errors, async) and
  maps style/import/unused-name rules to Minor (#1241).

- Sandbox harness startup failures (`unshare`/`bwrap`/`setpriv` refusing to create
  a namespace, fork `EAGAIN`, `uid_map` write denied) are now classified as
  `sandboxed: isolation unavailable` and reported `declared-but-cannot-run`
  instead of a blocking gate failure (#1240).

- Free-text secret redaction no longer leaks random credentials. The camelCase
  identifier exemption now requires word-shaped keys (``ruleId``,
  ``partialFingerprints``) instead of any lowercase-led blob with a capital, the
  entropy threshold is capped at 4.5 bits per character so long tokens cannot
  outgrow it, and fine-grained GitHub PATs (``github_pat_``), PyPI tokens and
  ``Bearer`` credentials are redacted by pattern (the ``Bearer`` word is kept)
  (#1232).

- `envAllowlist` can no longer pass credentials to subprocesses. A
  credential-shaped name (`*_TOKEN`, `*_KEY`, `*-TOKEN`, …) or one of
  `GITHUB_TOKEN`, `GH_TOKEN`, `GIT_ASKPASS` and the Actions OIDC request
  variables is now ignored with a warning instead of reaching the restricted
  MCP shell, trusted analyzers and analyzer fallback environments; the action's
  `INPUT_TOKEN` and hyphenated inputs such as `INPUT_LOGFIRE-TOKEN` count as
  credentials. Non-secret names are still added (#1233).

- One undecodable TruffleHog output line (a truncated write or a stray banner)
  no longer discards the whole secret scan: the line is skipped and the
  findings on every other line are kept. Output with no decodable line is still
  reported as unparsable rather than as a clean scan (#1234).

- Trace error text no longer carries URL credentials. A failed HTTP request's
  exception message quotes the raw URL, so `https://user:<password>@host` reached
  the span's `error` attribute even though `http.url` was redacted; the
  `error`, `exception.message` and `tool.error_message` attributes now get the
  same URL credential redaction before any sink sees them (#1235).

- Managed pip analyzer provisioning bounds `uv pip install` at 600 seconds. It
  runs while holding the shared cache lock, so a hung install used to block every
  other worker; a timeout now removes the staging tree and fails the install
  cleanly (#1261).

- Baseline suppression bounds the base-worktree `git worktree add` and `remove`
  calls. A timed-out or failed checkout now removes its temp tree and disables
  suppression for that run instead of raising (#1262).

- Contract base-ref probes (`git rev-parse` and `git show`) are bounded. A timeout
  reads as "base unavailable" and skips the contract check rather than hanging the
  review (#1263).

- A baked analyzer binary that is missing no longer falls back to a same-named
  binary on `PATH`. Callers skip lock and hash verification for a returned path,
  so the fallback could run an unpinned tool; the managed resolver provisions it
  instead (#1264).

- Malformed ast-grep rows (a missing or non-numeric line, a non-object entry) are
  skipped during change-impact declaration extraction instead of aborting the
  batch (#1265).

- The comment-preserving config patch (`patch_config_dict`) writes through the
  same temp-file and atomic `os.replace` path as the full rewrite, so a failure
  mid-write can no longer leave a truncated `config.yaml` (#1266).

- The temporary findings sink for `mergecraft review` no longer leaks a file
  descriptor per run (#1267).

- The egress bridge bounds its `/etc/hosts` bind mount at 10 seconds and removes
  its staging directory once the mount call returns, so one directory no longer
  leaks per run (#1268).

- Handing the isolated opencode data tree to the agent user no longer follows
  symlinks: a link planted in the tree cannot re-own or chmod a file outside it
  (#1269).

- Killed background shell processes are reaped after the kill, so they no longer
  linger as zombies until the MCP server exits (#1270).

- The JSONL trace file sink redacts and caps events before writing, as the memory
  and redacting sinks already did, so a credential in a span attribute no longer
  reaches disk (#1271).

- Removed an unreachable inner `try`/`except` from broker stream redaction; the
  latin-1 decode it guarded cannot fail (#1272).

- Removed the 2026-11-05 audit probe scripts from `docs/dev/plans`. They sat
  outside lint scope, had gone stale, and asserted the buggy behaviour the
  audit found, so they failed once those findings were fixed. The audit memos
  now point to their copies in git history (#1273).

- Config: the run-start integrity hash now covers the files the layered loader reads (the `MERGECRAFT_CONFIG` file when set), uses a stable sentinel when no config exists so a file appearing mid-run is detected, and fails closed if a contributing file cannot be hashed ([#1244](https://github.com/alexhawat/mergeCraft/issues/1244))
- MCP: `get_issue`, `get_issue_comments` and `get_issue_events` no longer rebind the run's issue number, so reading another issue cannot redirect progress comments or review scope ([#1245](https://github.com/alexhawat/mergeCraft/issues/1245))
- Jev: an unknown question pack now raises `JevError(invalid_pack)` instead of sending the caller's state unfiltered and unfenced ([#1246](https://github.com/alexhawat/mergeCraft/issues/1246))
- Sandbox: the `RLIMIT_NPROC` fallback when the privilege-drop probe cannot answer keeps the extra fork headroom the probed path adds ([#1247](https://github.com/alexhawat/mergeCraft/issues/1247))
- Hardening: `git_argv` adds `--no-ext-diff`/`--no-textconv` for `log -u`, `-U<n>`, `-W`, `-L`, `-c` and bundled forms such as `-uz` ([#1248](https://github.com/alexhawat/mergeCraft/issues/1248))
- `git_fetch` validates the whole refspec, not just its source. A refspec may
  name one branch on `origin` and store it only in that branch's own
  remote-tracking ref (`main:refs/remotes/origin/main`); destinations under
  `refs/heads/`, `refs/tags/` or another branch's tracking ref, forced (`+`)
  updates, empty sides and negative refspecs are refused, so the
  repository-read tool can no longer move local branches, tags or the base a
  review diffs against (#1236).

- The macOS `sandbox-exec` profile for the MCP shell no longer grants
  `(allow file-read*)` across the host. Reads are limited to the workspace and
  an allowlist of system and toolchain paths (`/usr`, `/System`, `/Library`,
  `/opt`, `/private/etc`, temp dirs, Xcode); the user's home directory is
  denied, with the workspace re-allowed when it lives under `$HOME`. Metadata
  reads stay global for path resolution. Common per-user toolchain directories
  stay readable after the home deny (`~/.cargo`, `~/.rustup`, `~/.pyenv`,
  `~/.nvm`, `~/go`, `~/.sdkman`, `~/.bun`, `~/.local/bin`, `~/.local/lib`,
  `~/.local/pipx`, `~/.local/share/uv`), except Cargo's credentials file;
  anything else under `$HOME` (`~/.ssh`, `~/.aws`, `~/.config`,
  `~/.local/share`) stays unreadable (#1237).

- Native GitHub Actions events now carry the triggering author's permission.
  `pull_request`, `issue_comment` and `pull_request_review_comment` runs derive
  it from `author_association` (`OWNER` / `MEMBER` / `COLLABORATOR` count as
  collaborators). `workflow_dispatch`, `push` and `schedule` runs, which only
  someone with write access can cause, count as collaborators too, as do local
  runs outside GitHub Actions. A collaborator's `shell: enabled` is therefore no
  longer always downgraded to `restricted`. `push` gains the same
  non-collaborator floor as `shell`: `enabled` becomes `restricted` when a pull
  request or comment author is not a collaborator, or when an event type
  mergeCraft does not model runs inside Actions (#1238).

- The `trust.agentSandbox` tier named in the Codex sandbox remedy and in the
  run manifest's `agent_sandbox_granting_tier` is now the tightest tier that
  would grant the override (`merged-only`, then `dispatch`, then `same-repo`),
  or the configured tier when it already grants. It was always `same-repo`,
  the loosest tier, for every non-fork head (#1239).

- Finding outcomes: an outdated but unresolved review thread is now `stale`, not
  `fixed`, so the advisory fixed rate is no longer inflated by lines that merely
  moved; resolved threads still count as fixed (#1251).

- The trace `attrs` cap now measures the whole payload as UTF-8 JSON bytes
  (64 KiB) instead of the character length of top-level strings, so multibyte,
  nested and many-small-value payloads are truncated too (#1252).

- Line-budget scope reduction and the offline diff summary read `diff --git`
  paths that contain spaces or quotes correctly instead of splitting on
  whitespace (#1253).

- A mid-battery skip in the Jev claim judge keeps the attestations collected for
  earlier claims and marks the result `partial` (#1254).

- Entropy redaction no longer turns absolute CI paths with ordinary segments
  (`/home/runner/work/repo/src/app/module.py:12`) into `<redacted>.py`; a
  segment that looks like a secret is still redacted (#1255). Word-shaped
  camelCase directory names such as `mergeCraft` count as ordinary segments
  again after the camelCase rule moved out of the identifier pattern (#1232).

- `mergecraft review` restores its telemetry, tracing and trust-tier environment
  overrides even when loading repository settings raises (#1256).

- The git tools that advertised an unused `repo` argument no longer do: the
  read-only `git` tool now honours it (registered checkouts only, unknown repo
  is an error) and the fetch, push, tag, delete-branch and commit tools drop it
  from their schemas and always act on the primary checkout (#1258).

- `mergecraft review` includes findings from secondary reviewers and file groups in
  `--json`, the published review (inline comments; a blocking one turns `approve`
  into `request_changes`) and the exit code. A finalize failure after the run
  makes it `inconclusive` and publishes no verdict, an exhausted tool-call budget
  marks the run `inconclusive`, and findings no longer turn an inconclusive,
  infra or timeout exit code into `10` or `11` (#1399).
- `normalize_env` keeps lowercase `*_proxy` environment variables instead of
  deleting them (#1396).
- The image-only manifest review posts a `COMMENT` review and gates on its job
  status, so it no longer fails on pull requests authored by the reviewer App
  (#1415).

- `mergecraft provider auth --scope github` wires the stored `LLM_PROVIDER_<N>_*` secret
  into `.github/workflows/mergecraft.yml` and points `with.model` at the seeded reviewer
  model, so a repository that follows the quickstart no longer runs its first CI review
  without a credential. Commit the workflow change with the config (#1333, #1430).

- A malformed `.mergecraft/config.yaml` makes `agent list`, `provider list`, `plan`,
  `describe`, `trust show` and the other read commands print one error line and exit
  `30` instead of a traceback with exit `1` (#1337, #1430).

- `mergecraft traces show <run-id>` works; `mergecraft traces <run-id>` is still
  accepted (#1338, #1430).

- Commands run from a repository subdirectory without `--cwd` act on the repository
  root: `init` scaffolds the workflow there, and config, provider and `.env` reads and
  writes no longer land in the subdirectory. An explicit `--cwd` is still taken
  literally (#1339, #1430).

- `mergecraft plan` no longer writes `.mergecraft/plan-review.diff` into the repository,
  which dirtied the checkout and blocked `review --head`, and `mergecraft describe`
  summarizes committed branch changes (#1340, #1430).

- `mergecraft review --staged --unstaged` reviews every uncommitted change, including a
  staged change whose work-tree copy was deleted or restored, instead of passing on the
  staged diff alone (#1341, #1441).

- The Claude Code and OpenCode setup commands install the published release instead of
  the `main` branch (#1342, #1441).

- `mergecraft --format json version` prints JSON, and `mergecraft watch` runs under the
  root `--format json` (#1343, #1441).

- Terminal help no longer shows RST double backticks or internal planning ids, an
  unknown command suggests a match once, and `mergecraft auth logfire` prints its
  missing-extra warning without raw markup and with the correct `uv tool install
  'mergecraft-action[tracing]'` command (#1344, #1441).

- `mergecraft trust show` previews the configured agent-sandbox tier for a same-repo
  pull request instead of always reporting the fork floor, and the `describe` summary no
  longer ends with an internal guidance sentence (#1344, #1441).

- `MERGECRAFT_AGENT_TIMEOUT` kills an agent CLI that is still streaming when the cap
  passes, counted from spawn; the cap used to start only after the CLI closed its
  output, so a busy agent was never bounded by it (#1422).

- A secondary or file-group reviewer that hits its timeout has its CLI process group
  killed instead of being left running and spending tokens after it was recorded as
  timed out (#1422).

- Provider outages (5xx), connection resets and idle-watchdog stalls fail over to the
  next model in the chain, and text that merely contains `429` (for example a pull
  request number) no longer triggers a failover (#1433).

- A driver crash, such as the OpenCode serve process dying mid-turn, fails that attempt
  and moves to the next model instead of aborting the review, and a failed attempt is no
  longer resumed by the post-run retry loop (#1433).

- A Codex post-run resume or same-harness fallback keeps a ChatGPT login that Codex
  refreshed mid-run, concurrent Codex runs keep their own credential broker, and Claude
  and Codex resumes target the run's own session id (#1433).

- Prompts larger than 128 KiB no longer fail to spawn on Claude, Codex, Gemini or the
  OpenCode 1.x fallback, and the 1.x fallback keeps the model's answer (#1433).

- Reviews of pull requests that touch non-ASCII paths (for example `café.md`) no longer
  fail scope binding, drop that file's hunks from untrusted offline reviews, or leave it
  out of incremental re-reviews, analyzer targets, impact hunks and inline-comment
  anchors (#1306, #1423).

- `ignorePaths` globs match the decoded name of a git-quoted path, and a renamed file's
  post-image is read correctly when its name contains ` b/` (#1423).

- Post-merge `findings carryover` files unresolved published findings; the ledger used
  to make a merged pull request file nothing (#1311, #1425).

- With a reviewer App token, carryover and automatic thread resolution recognise
  mergeCraft's own review threads, and ledger history folds in PAT-published reviews
  (#1312, #1425).

- Large pull requests and long-lived finding ledgers no longer stop the formal review
  from publishing; it stays within GitHub's 65,536-character body limit (#1313, #1425).

- Learnings persistence keeps one `## Active` / `## Staging` pair, so later promoted
  entries reach the prompt; `learnings staging` no longer lists an unsectioned file, and
  the init placeholder is no longer an active learning (#1314, #1425).

- The GitHub client retries read-only GraphQL queries and rate-limited requests,
  honouring `Retry-After` and `x-ratelimit-reset` up to 60 s, and run-cache and eval
  `latest.json` writes are atomic (#1315, #1425).

- The MCP `git_fetch` tool no longer shallows a full clone: `depth` is accepted only on
  an already-shallow repository, and `depth` and `deepen` must be positive integers
  (#1426).

- `run_analyzers` reports `ran: false` ("head not materialized") in api-only scope
  instead of scanning a tree that is not the pull request head, and `checkout_pr`
  reports a `degraded` reason when the base fetch failed and the diff was computed
  against a stale local base (#1426).

- Analyzer findings keep their rule ids, GHSA ids, `path:line` values, doc links and
  timestamps instead of showing `<redacted>`, SARIF results resolve their own rule's
  severity again, and finding paths under the macOS `$TMPDIR` are no longer rewritten
  (#1428).

- Two advisories or lint hits on one file no longer merge into one finding when their
  messages redact alike (#1428).

- Java, Swift, C#, Go, Ruby, C++, TSX and CSS file names are kept as read evidence, so a
  reviewer that read them no longer gets `changed-unread-file` findings and
  `request_changes` (#1428).

- Redacting multi-megabyte analyzer output takes linear time: each stream is capped and
  redacted once, and deeply nested output no longer raises `RecursionError` (#1428).

- An analyzer that exits non-zero without reporting a diagnostic (a crash, a config
  error, an unreadable file) is reported as `tool-error` instead of `passed`; clean
  oasdiff and squawk runs are no longer marked unavailable, and buf build failures are
  no longer marked passed (#1429).

- One SARIF result with `level: none` no longer discards an analyzer's or CI artifact's
  whole report; `pass` results are no longer findings, percent-encoded paths anchor,
  `ruleIndex`-only results keep their rule's level, and rejected suppressions no longer
  hide results (#1429).

- CRAP evidence scores class methods and nested functions, reads lcov 2.x function
  records, and no longer reads coverage.py percentages below 1% as near-full coverage;
  changed functions with no coverage row are counted in a run note (#1429).

- `mergecraft review` keeps every analyzer finding that repeats the same message at a
  different line, and keeps the most severe copy when two describe the same occurrence
  (#1316, #1437).

- ruff and buf findings keep one fingerprint across checkout locations, so deduplication
  markers and short ids match between the CLI, the Action and self-hosted runners
  (#1322, #1437).

- A base branch that passes again no longer clears a pull request's CI failure because
  an older base run failed, distinct lint failures no longer share a fingerprint, failed
  runs past the log-analysis cap are recorded as blocking CI findings, and the merged
  analyzer status table shows each tool's newest status (#1321, #1437).

- Coverage and mutation reports for non-Python changes record
  `changed_function_language_unsupported` instead of returning nothing (#1323, #1437).

- The reviewer can wait for the dependency install the run started;
  `await_dependency_installation` used to fail whenever an install was running (#1436).

- A hung dependency install stops at a 600 s deadline with its whole process tree
  killed, and publication waits at most 30 s for an install that is still running, then
  stops it and marks the run inconclusive (#1436).

- Dependency prep no longer restores tracked files in the checkout the agent is editing,
  so agent edits made during an install are kept (#1436).

- A publish-stage timeout after the verdict was posted still writes the evidence packet,
  and when the primary reviewer publishes mid-run the evidence packet and approval check
  include the findings secondary reviewers recorded afterwards (#1436).

- "Re-run jobs" no longer rewrites an earlier attempt's review with the new attempt's
  record (#1436).

- The required `mergecraft review` check passes a pull request whose every changed file
  is ignored by the review ignore paths (for example a changelog-only or lockfile-only
  change): the job logs a "nothing to review" notice and its summary says the pull
  request was not reviewed. Every other `neutral` result still fails, the Codex and
  Claude fallback rungs no longer run on such a pull request, and the hardened example
  workflow applies the same rule (#1447).

### Changed

- Drop unused package re-exports by @alexhawat in [#1431](https://github.com/alexhawat/mergeCraft/pull/1431)
- Drop unused package re-exports by @alexhawat in [#1400](https://github.com/alexhawat/mergeCraft/pull/1400)

- On untrusted runs, a tracing sink's enterprise telemetry, `allowedRegions` and
  `retentionDays` come from the PR base config, `enterprise.allowedRegions` also
  applies to Logfire and OTLP trace export (an `otel` sink must declare `region`),
  and tool span arguments and outputs follow the run's content-capture level
  (#1402).
- `mergecraft init` and `examples/workflows/mergecraft.yml` now render from one
  template. Both drop the unused `id-token: write` permission and the installation
  token step that could not work outside this repository, and the hardened template
  passes the PR base ref to its shell step through `env:` (#1348, #1403).
- Analyzer documentation now states what runs on untrusted pull requests and what
  isolation each trust tier gets. In the root Action container the userspace egress
  backend is refused, so allowlisted network analyzers (osv-scanner, trivy) do not
  run on untrusted pull requests there (#1349, #1416).
- Documentation moved and renamed: contributor test plans now live under
  `docs/dev/test-plans/` (was `docs/test-plans/`), the App approval path is no
  longer described (self-review posts a `COMMENT` review and the `mergecraft review`
  check is the merge gate; `prApproveEnabled` still controls a formal `APPROVE` for
  consumers and is unchanged), and issue numbers were removed from headings such as
  "Agent credential broker (Codex)", "CI evidence" and "SARIF upload to code
  scanning". Links to those headings, and to `docs/test-plans/`, need updating
  (#1350, #1415, #1416).
- The `:analyzers` image now matches the slim image: it ships `iptables` and
  `iproute2`, so filtered egress is available in it, plus the tracing extra, the
  `SOURCE_REVISION` stamp and the `setpriv` guard (#1419).
- `mergecraft trust show` describes self-review as a `COMMENT` review with the
  `mergecraft review` status check as the merge gate, instead of pointing at an
  approval workflow (#1415).

- The `prose` fast path no longer skips instruction and skill files, `.mergecraft/`
  files, configured extra instruction filenames, `CMakeLists.txt`, or requirements and
  constraints `.txt` files, and the `generated` fast path never skips mode-only or
  binary changes (#1424).

- Blast radius treats source outside `src/`, Dockerfiles, composite actions, Kubernetes
  and Helm paths, and every shared dependency manifest as elevated; large changes in
  `app/` or `lib/` are no longer `eligible` (#1424).

- The read-only checkout integrity check now covers Claude, Codex and Gemini reviews,
  not only OpenCode (#1433).

- The Claude subagent and judge model, and the Agents SDK default model, come from the
  model catalog; on Bedrock or Vertex the Claude subagents use the portable `sonnet`
  alias (#1330, #1433).

- The eval regression gate compares structural replay exactly, so deleting a case or
  flipping one verdict fails it by case id; the tolerance applies to live detection
  only. The trajectory gate fails only on true-positive drops and false-positive or
  false-negative rises, and fails on mismatched label sets, an ineligible candidate or a
  missing input once a protocol exists (#1432).

- Eval result sets pin the bank and detection corpus git trees and record whether the
  checkout was clean; publication refuses a dirty checkout. The adversarial corpora gate
  evaluates all three corpora (#1432).

- `eval bench` records a failing or timing-out case and continues, enforces optional
  timeout, token, cost and campaign-ceiling bounds, and reports latency, cost and
  blocker precision (#1432).

- CI fails a pull request whose changed `src` lines are under 80% covered or whose
  coverage falls more than 0.25 points below `main`; the coverage floor is now 84%, and
  coverage more than 2 points above the floor produces a warning that names the floor
  that could be set (#1359, #1435).

- The nightly mutation run lists surviving mutants in the job summary and enforces a
  per-module escape limit, starting with `agents/gates.py`; a non-required `CI matrix`
  workflow runs macOS, Python 3.12 and 3.13, and the `agents` and `harbor` extras
  (#1435).

### Docs

#### Changelog

- Fold in round 2 audit entries by @alexhawat and @claude in [#1444](https://github.com/alexhawat/mergeCraft/pull/1444)
- Fold in unreleased audit entries by @alexhawat and @claude in [#1414](https://github.com/alexhawat/mergeCraft/pull/1414)

#### Other

- Onboarding pages, quickstart README, author-gate limit by @alexhawat and @claude in [#1434](https://github.com/alexhawat/mergeCraft/pull/1434)
- Document the analyzer sandbox and move test plans by @alexhawat and @claude in [#1416](https://github.com/alexhawat/mergeCraft/pull/1416)
- Move self-review and pin-cycle notes out of consumer docs by @alexhawat and @claude in [#1404](https://github.com/alexhawat/mergeCraft/pull/1404)
- Truth pass for changelog, providers, env and threat model by @alexhawat and @claude in [#1396](https://github.com/alexhawat/mergeCraft/pull/1396)

### Internal

#### Deps

- Bump sigstore/cosign-installer from 3.9.2 to 4.1.3 by @dependabot in [#1390](https://github.com/alexhawat/mergeCraft/pull/1390)
- Bump logfire from 5.4.0 to 5.5.0 in the python-tracing group across 1 directory by @dependabot in [#1388](https://github.com/alexhawat/mergeCraft/pull/1388)
- Bump the github-actions-patch-minor group across 1 directory with 4 updates by @dependabot in [#1389](https://github.com/alexhawat/mergeCraft/pull/1389)
- Bump the agent-clis-patch-minor group in /docker/agent-clis with 4 updates by @dependabot in [#1387](https://github.com/alexhawat/mergeCraft/pull/1387)
- Bump golang from `d9b6a1b` to `dc0963f` in /docker by @dependabot in [#1386](https://github.com/alexhawat/mergeCraft/pull/1386)
- Bump re2js and markdownlint in /scripts by @alexhawat and @claude with @dependabot in [#1231](https://github.com/alexhawat/mergeCraft/pull/1231)
- Update 19 Python packages and synchronize tool pins by @alexhawat with @dependabot in [#1142](https://github.com/alexhawat/mergeCraft/pull/1142)
- Bump logfire from 5.2.0 to 5.4.0 in the python-tracing group across 1 directory by @alexhawat with @dependabot in [#1063](https://github.com/alexhawat/mergeCraft/pull/1063)
- Bump js-yaml and markdownlint-cli in /scripts by @alexhawat with @dependabot in [#1208](https://github.com/alexhawat/mergeCraft/pull/1208)

#### Other

- Remove the dormant App approval workflow by @alexhawat and @claude in [#1415](https://github.com/alexhawat/mergeCraft/pull/1415)
- Flatten the doctor table before matching a wrapped cell by @alexhawat and @web-flow in [#1450](https://github.com/alexhawat/mergeCraft/pull/1450)
- Raise the review round cap for this repository by @alexhawat and @claude in [#1448](https://github.com/alexhawat/mergeCraft/pull/1448)
- Merge 0.1.0a5 back by @alexhawat with @mergecraft-reviewer and @github-actions in [#1225](https://github.com/alexhawat/mergeCraft/pull/1225)
- Make fan-out share-cap tests deterministic by @alexhawat and @claude in [#1442](https://github.com/alexhawat/mergeCraft/pull/1442)
- Pin host probes in the root-orchestrator refusal test by @alexhawat and @claude in [#1438](https://github.com/alexhawat/mergeCraft/pull/1438)
- Drop unused argv from run_live_integration.main by @alexhawat in [#1229](https://github.com/alexhawat/mergeCraft/pull/1229)
- Add ruleset drift check against committed expectation by @alexhawat and @claude in [#1445](https://github.com/alexhawat/mergeCraft/pull/1445)
- Add a nightly Quickstart smoke on a scratch repo by @alexhawat and @claude in [#1446](https://github.com/alexhawat/mergeCraft/pull/1446)
- Ratchet coverage gates, list mutation survivors, add matrix by @alexhawat and @claude in [#1435](https://github.com/alexhawat/mergeCraft/pull/1435)
- Real packet schema pin, drop structural source-text tests by @alexhawat and @claude in [#1427](https://github.com/alexhawat/mergeCraft/pull/1427)
- Gate privileged proofs, align analyzers image, fix coverage wait by @alexhawat and @claude in [#1419](https://github.com/alexhawat/mergeCraft/pull/1419)
- Refresh test durations and guard against staleness by @alexhawat and @claude in [#1417](https://github.com/alexhawat/mergeCraft/pull/1417)
- Strict GitHub fake, empty network allow-lists by @alexhawat and @claude in [#1408](https://github.com/alexhawat/mergeCraft/pull/1408)
- Stop cancelling main runs, surface shard failures by @alexhawat and @claude in [#1409](https://github.com/alexhawat/mergeCraft/pull/1409)
- Synthetic repo and shorter sleeps in slow tests by @alexhawat and @claude in [#1410](https://github.com/alexhawat/mergeCraft/pull/1410)
- Hermetic guards, timeout and warning policy by @alexhawat and @claude in [#1398](https://github.com/alexhawat/mergeCraft/pull/1398)
- Build image once, publish base coverage, block on scanners by @alexhawat and @claude in [#1392](https://github.com/alexhawat/mergeCraft/pull/1392)

### Other

- Enforce finding lifecycle transitions and keep unresolved stale threads open for assessment by @alexhawat and @claude in [#1227](https://github.com/alexhawat/mergeCraft/pull/1227)
- Drop unused package-level reliability re-exports by @alexhawat in [#1282](https://github.com/alexhawat/mergeCraft/pull/1282)
- Make review execution and publication transitions explicit by @alexhawat in [#1228](https://github.com/alexhawat/mergeCraft/pull/1228)
- Review image-only Action pins without an LLM by @alexhawat in [#1215](https://github.com/alexhawat/mergeCraft/pull/1215)

## [0.1.0a5] — 2026-11-08

### Breaking — action required

- A review run whose agent submitted a terminal verdict now ends `inconclusive` (a
  `neutral` `mergecraft` check) when any changed hunk never reached the reviewer —
  a files-API diff over the page cap, a file GitHub sent no patch for, or a hunk
  absent from the delivered diff — where it used to read `success`. A Critical or
  Major finding still makes `mergecraft-approval` conclude `failure`, and one
  pre-submit nudge names the unread ranges so the reviewer can read them and submit
  again. **Fix:** set `review.coverage.onIncomplete: warn` to keep the verdict and
  only report the gap (#940).

**Migration (a4 to a5).** The `mergecraft` check used to read `success` for a
review whose agent submitted a terminal verdict even when part of the diff was
never read. It now reads `neutral` (`inconclusive`) in that case. To keep the
previous verdict and only report the gap, add this to `.mergecraft/config.yaml`:

```yaml
review:
  coverage:
    onIncomplete: warn
```

Automation that reads the `mergecraft` check conclusion as `success` will see
`neutral` until the unread ranges are reviewed or the setting above is applied.

### Added

- Incident-derived eval cases: ``mergecraft eval add-incident`` seeds the structural
  bank from an incident PR plus revert/fix-forward PR with a confirmed bug location
  and mandatory provenance (fail-closed without either) (#1163).

- Advisory base-vs-head structural replay delta: ``mergecraft eval rescore-delta``,
  ``make eval-rescore-delta``, and a CI job on PRs that touch the reviewer surface
  (#1164). Not live detection scores; nothing added to the landing README (RD4).

- Deterministic human outcome tracking for published mergeCraft findings
  (fixed/rejected/intentional/ignored) via ``mergecraft findings outcomes`` — advisory
  only, never moves the verdict (#1165).

- Configurable review round cap ``review.maxReviewRounds`` (default 3): after the cap,
  mergeCraft injects one Major finding asking the author to reconsider the approach;
  the cap never auto-approves (#1166).

- `review.fileGroupFanout` splits a large pull request into bounded read-only
  file groups and has mergeCraft dispatch one reviewer per group, so one
  reviewer does not have to read a 20-file or 800-line diff serially (#1031).
  It is off by default and pending live validation on a large pull request.
  When enabled, a diff with at least `minFiles` changed files or
  `minDiffLines` added lines is split into at most `maxGroups` groups (default
  6), run one after another unless `concurrency` is raised, each capped at
  `perGroupTimeoutS` (1–900 seconds); the whole fan-out spends at most
  `budgetShare` (default 0.5) of the remaining run budget so the secondary
  roster keeps the rest, and an incremental review fans out over the
  incremental diff only. The groups run after the primary
  reviewer has published, so their findings reach the evidence packet and the
  checks the way secondary roster findings do, not the posted review; each such
  row's packet evidence names its group (`reviewer: file-group/<group-id>
  (<model>)`). A failed group is one run-scoped `Minor` row under `run_health`,
  never a failed review, and a smaller diff keeps the single-reviewer path
  unchanged. Keys are documented in `docs/agent-roster.md`.

- `review.fastPath.lite` adds a `lite` triage tier for the two cases a skip
  leaves out: a recognizer that matched but is not in `skipLlm`, and a pin bump
  whose verifying checks have not passed from a trusted App. Instead of the full
  agent review, the run makes one non-streaming call to an operator-registered
  OpenAI-compatible provider with the diff inlined, and posts the findings as a
  review comment. The `tokenCap` (default 50,000) is checked before the call; a
  diff over it, a missing credential or an unregistered provider gets the full
  review, and no diff is truncated. The packet's `triage` section records the
  cap, the tokens used and the prompt version (schema `1.19.0`). A `lite` run
  never grants `mergecraft-approval`: the `mergecraft` check is `neutral`, or
  `failure` on a Critical or Major finding, and usage over the cap or a
  malformed answer is `inconclusive`. Off by default (#1010).

- A `commentOnly` fast-path recognizer matches diffs that only edit `//` line
  comments in `.ts .go .java .kt .c .h .cc .cpp .hpp .cs .swift` files. JavaScript
  (`.js`, which can hold JSX), `.jsx` / `.tsx`, Rust, `Package.swift`, Go
  `_test.go` files and Go files marked `DO NOT EDIT` are never recognised, and a
  Java unicode escape or a C-family `??` refuses the file. Each changed line must
  be `//`, one space and a plain word, and the head-side text proves it is a
  comment. Non-ASCII text, backticks, raw-string markers, block comments, Swift
  `#/` regex literals, a quote left open at the end of a line, a removal-only edit and every `#`-comment
  language are refused. A recognised edit proves no runtime change; comments that
  carry tool directives (lint, coverage, fallthrough, generator pragmas) are
  refused on a best-effort word list. Opt in through `skipLlm` like the other recognizers
  (#1010).

- A fix pull request now has to prove the fix with a fail-then-pass receipt
  before it can reach the `eligible` lane (#1056). Declare the receipt in
  `ciEvidence.redGreen` (`artifact`, and the `workflow` that uploads it; read
  only from the pull request base): a JSON receipt (`mergecraft.red-green/1`, at
  most 1 MB and 2 000 tests) listing each test's result on the base and on the
  head. The review reads it only from a successful run of that workflow in the
  reviewed repository (never a fork) on the head SHA, only when the pull request
  leaves that workflow untouched, accepts it only for the pull request's exact
  base and head SHAs, and never runs a test itself. A pull
  request is a fix when its title has a conventional `fix` type or it carries a
  label in the new `review.fixLabels` (default `bug`, `fix`; honoured only from
  the pull request base, so a pull request cannot drop its own labels). A new `fix_proof`
  checklist gate passes for a non-fix (`fix.not-required`) or a `proven`
  receipt (`fix.proven`); a fix whose receipt is missing, undeclared, unproven,
  malformed or for other commits keeps the lane at least `medium` with its own
  `fix.*` reason. The receipt is written by the head's own test run, so it
  proves what that run reported and is no defence against an author with push
  access to the workflows. See `docs/red-green-receipts.md`.
  - A base whose config cannot be read, does not validate, or whose commit is
    unknown now says the base config "could not be read" instead of reporting
    that it declares no receipt; the base-side `review.fixLabels` is also
    resolved when a setup-script failure skips the agent.
  - The pull request's title and labels are read once at run start when the event
    does not carry them (a review started from a comment on the pull request or
    from a `workflow_dispatch` naming it), so a `fix:`-titled or `bug`-labelled fix
    is still asked for its receipt on those triggers; a failed read falls back to
    what the event carries. The
    artifact provenance checks the receipt shares with the policy proofs
    (declared workflow untouched, same-repository successful run, bounded
    download) now live in one module used by both.

- A `required` policy rule can now clear on evidence the review collects
  itself, instead of sitting at `Major` until it is waived (#1114). The rule's
  keys come from sources the pull request cannot write. `requirements`
  keyword-matches the acceptance criteria of the issues the pull request closes
  against the diff, never the pull request body, and names each issue's author:
  it proves traceability, not independent review. `xrepo` needs every linked repository the base
  manifest declares to be reviewed, with none omitted. `health_check`,
  `rollback_plan` and `contract_schema` read a proof declared under the new
  `policy.evidence.<key>` setting in the base-side configuration (the
  operator-owned snapshot, or the base commit's `.mergecraft/config.yaml`; never
  the pull request's own copy): either a successful check run on the head commit
  from a trusted GitHub App (`github-actions` is refused), or a
  `policy-evidence.json` of at most 64 KiB uploaded for that commit by a
  successful run of the declared `artifact.workflow` file, from this repository
  rather than a fork, when the pull request does not change that file. Producers run only
  when a triggered rule requires evidence. The row lists each present key with
  its source and gives the reason for each missing one. See
  `docs/policy-evidence.md`.

- The self-review's Codex rung writes the refreshed ChatGPT-subscription login
  back to the `CODEX_AUTH_JSON` repository secret after each run, so the
  rotated refresh token is never left spent (#970). The Codex driver exports
  the refreshed `auth.json` to `MERGECRAFT_CODEX_AUTH_EXPORT` only when the
  refresh token changed; `scripts/codex_auth_writeback.py` compares it with the
  stored secret and runs `gh secret set` under an App token minted with only
  `secrets: write`. A missing, unparsable or token-less file, an unchanged
  token, a login that does not name the stored secret's `tokens.account_id`,
  or a rung that reported the login expired each end in a notice and no write. Operators grant the reviewer App *Secrets:
  Read and write*; `OPENAI_API_KEY` remains the alternative that never expires.

- The `ignore_paths` Action input and `review.ignorePaths` keep changed files
  matching a glob (newline- or comma-separated, `**` crosses directories) out of
  the diff the reviewer reads, so eval data, changelogs and lockfiles no longer
  cost review time on a mixed pull request. The review lists them under "Not
  reviewed (ignored by config)" and the changed-line coverage gate treats them as
  out of scope. `**/CHANGELOG.md`, `**/*.lock`, `**/package-lock.json` and
  generated or minified files are ignored by default; set
  `review.ignorePathDefaults: false` to review them. A pull request whose every
  changed file is ignored passes with "nothing to review" and approval left to a
  human, including a comment-driven review or one whose file listing failed; an
  all-ignored scope is never approved. The repo config is read from the base side only, so a pull request
  cannot ignore its own files (#1109).

- A daily security sweep (`security-sweep.yml`, also on `workflow_dispatch`) runs
  `make lockcheck`, `make security` and a Trivy scan of the published `:latest` and
  `:analyzers` images on `main`, and keeps one tracking issue listing each package,
  installed version, fixed version and advisory ID. A run with the same findings
  updates that issue and a clean run closes it, so an advisory is seen between
  releases instead of on the next PR; no PR check is added (#1069).

- The integration workflow's privileged lane runs the analyzer UID-drop proofs
  (`make test-uid-drop-privileged`), which need root on Linux and self-skip
  everywhere else; in that lane a missing precondition fails rather than skips (#1015).

- A deterministic triage tier, off by default (`review.fastPath.enabled`), decides
  before the agent exists whether a diff needs an LLM review. Recognizers for a
  verified pin substitution, prose, whitespace-only changes and regenerated
  lockfiles skip the review when you opt them in with `skipLlm`; a mixed or
  unproven diff gets a full review, and the prose recognizer never treats a
  dependency manifest, lockfile or agent-instruction file as prose. A skipped run
  posts the `mergecraft` check
  stating `Tier: skip (pinBump) — no LLM review ran`, never grants
  `mergecraft-approval`, and records the tier in the evidence packet and the shadow
  log. It only honours the base-side config of a `pull_request_target` run, and a
  pin bump needs its `pinBump.requireChecks` to have passed on the head SHA from a
  GitHub App named in `pinBump.trustedCheckApps`, because a check-run name alone is
  set by whoever created it (#890).

- The evidence packet carries a `coverage` section (schema `1.17.0`): how many
  changed hunks and lines reached the reviewer, each uncovered range with its cause
  (`diff_truncated`, `no_inline_patch`, `excluded_generated`, `not_delivered`,
  `not_observed`), and whether coverage was `complete`. The `mergecraft` and
  `mergecraft-approval` checks and the run record state it, for example
  `Coverage: 41/44 hunks, 3 uncovered → inconclusive` (#940). The packet also
  carries a `triage` section (schema `1.17.0`).

- `get_review_comments` and the findings sweep report `incomplete` when a pull
  request has more review threads or comments than the page cap, instead of
  silently dropping the rest (#902).

- Review now enforces `.mergecraft/policy/rules.yaml`: a blocking rule on the
  base ref becomes a policy finding that turns an `approve` into
  `request_changes` and fails `mergecraft-approval`, and the same row appears in
  the evidence packet. Rules are read only from a source the pull request cannot
  write — the base commit, or the snapshot taken before checkout on a
  `pull_request_target` run — so a pull request that edits, weakens, deletes or
  waives a rule is judged by the base rules and gets an advisory row saying so.
  An unreadable, oversized or unparseable rules file is a blocking row, and a
  repository without the file reviews exactly as before.

### Changed

- Local `mergecraft review --range` and `--head` revision reviews require a clean
  checkout at the reviewed endpoint, including no nonignored untracked source
  files. Commit or stash local work (including untracked files), or use a clean
  Git worktree. Default working-tree reviews still include local changes;
  ignored files and untracked mergeCraft runtime artifacts remain excluded.

- Consolidate container files under `docker/`, documentation and assets under `docs/`, community guidelines under `.github/`, and build/analyzer tooling under `scripts/`; preserve published Action and plugin paths (#1151).
- A pull request without a declared scope can no longer reach the `eligible`
  lane (#1056). End the pull request body, or an issue it closes, with a
  `Scope paths:` block listing the globs the change is expected to touch; the
  review checks every changed path, both sides of a rename included, against it
  through a new `scope` checklist gate. A path outside the globs is
  `scope.drift`, a block with no globs `scope.undeclared`, a block over the
  bounds (more than 64 globs, a glob over 200 characters, `..`, a leading `/`,
  or a match-everything glob such as `**`) `scope.invalid`, and no block at all
  `scope.unknown`: each keeps the lane at least `medium`. The approval check's
  own verdict does not change; with an unknown scope the gate is unmeasured, so
  the recorded gate action is no longer `auto_merge` and the pull request is
  left for human review. Only `scope.within` passes the gate; a declared scope
  never lowers any other gate. A block inside an HTML comment or a code fence
  is ignored. Plan mode now ends its plans with the block. A classification
  whose checklist misses a gate no longer selects either merge-shaped gate
  action.

- Review pipeline `changed_paths matches '<glob>'` predicates now let a `**`
  segment cross directories: `.github/**` matches `.github/workflows/ci.yml`,
  and `a/**/d.py` matches both `a/d.py` and `a/b/c/d.py`. Before, `**` matched
  a single directory only. Glob matching no longer uses regular expressions or
  `PurePath.match`, so a hostile glob such as `**/**/**/…` cannot stall a run.

- A blast-radius classification now says which signal set its lane and which
  checks it never measured, so an unknown can no longer read as a pass (#1056).
  The packet's `blast_radius` section gains `reasons` (a stable dotted code such
  as `deps.changed` or `signal.missing.diff`, the lane it forces, and a message
  that names any repository override or the small isolated-source carve-out) and
  a `checklist` of fixed gates whose `passed` is `true`, `false` or `null`. A
  result is `eligible` only when every gate is `true`; a `null` gate keeps it
  out. The run record prints the lane and its codes on one line. A repository
  override can no longer lower the `review_config` floor below `medium`, and the
  carve-out now lowers only the source and tests reasons, so a tiny edit to a
  package `__init__.py` stays `medium`. A generated sibling no longer hides an
  untested source change. The merge evidence packet schema moves to
  `1.18.0`; older packets without the fields still validate and decide as before.

- Change-scoped findings in the deterministic review record now read
  `` `path:line` — message `` (they named only the path), so each finding in the
  record points at the line it is about (#1010).

- The self-review's Codex rung runs in its own job, the only one holding the
  `codex-subscription-auth` concurrency group; OpenCode Go and the Claude backstop run
  in jobs outside it. A busy PR no longer has a third queued review cancel a pending
  one unless both actually fall back to Codex. Rung order and the recorded verdict
  are unchanged (#1026).

- The install line is `uv tool install mergecraft-action==0.1.0a4`. PyPI carries
  the pre-release distribution `mergecraft-action`; the git install stays
  documented for an unreleased commit.

- The merge evidence packet schema is `1.17.0`; the trajectory record schema is
  `1.2.0` (optional `diff_read_path`, `diff_read`, `duration_ms` on a tool-call
  row, all omitted while unset; `"refused"` joins the `failure_class`
  vocabulary).

- The IncrementalReview prompt no longer tells the agent to reply to and resolve
  threads, which a review session refuses; it says the run retires addressed
  threads itself, and defines a mergeCraft-originated thread by the
  expected-publisher rule rather than `author=mergecraft[bot]` (#904).

- The learnings-migration read of the old progress comment follows the
  run-bound-id-then-expected-publisher rule. With neither, the read is skipped and
  the run record says `Earlier progress comment not read` (#914).

- The carry-over sweep (`mergecraft findings carryover`) now treats a thread as
  mergeCraft's only when its root comment carries a mergeCraft marker **and** its
  author is an expected publisher (the configured reviewer App, or the app behind
  the `mergecraft-approval` check); the shared `github-actions[bot]` login never
  counts. A repository that publishes as `github-actions[bot]` and configures no
  reviewer App sweeps nothing and the sweep says why. **Fix:** configure the
  reviewer App (`MERGECRAFT_REVIEWER_BOT_LOGIN` / `reviewerBotLogin`) (#905).

- `mergecraft policy --help` and `mergecraft policy effective` now say that review
  enforces the repository's rules file; `policy effective` also says when it is
  showing the shipped example packs because the repository has no rules file.

- Environment settings for run budgets, timeouts, Action inputs and the
  operational knobs are read through one validated model: a malformed numeric
  value names the variable instead of failing with a bare parse error, an empty
  `MERGECRAFT_AGENT_TIMEOUT` fails instead of silently defaulting, and secrets
  read from the environment stay masked in diagnostics.

### Fixed

- actionlint now lints workflow files only. Action manifests (root `action.yml`
  and `.github/actions/**/action.yml`, composite or not) were linted against the
  workflow schema, producing false Major `syntax-check` blockers; zizmor still
  covers them (#1210).

- A terminal review verdict refused by validation (for example
  `approve_with_confirmed_blocker`) no longer reads as a completed review. The
  refused call is recorded on the trajectory as `ok: false`,
  `failure_class: refused` and is not a completion claim. The run publishes its
  deterministic record naming the rejection and the remaining blockers even
  when no mode was selected, and it classifies `inconclusive` instead of
  `passed` when the provider exits 0 (#1211).

- Audit remediation hardens revision-bound approvals, checkout recovery, fork
  trust, CLI workspace and cache identity, finding attribution and severity.
  Checkout retries also discard fail-then-pass evidence from the old revision;
  malformed diffs cannot establish artifact provenance. Includes regression
  coverage, real Action-image acceptance, pinned consumer installation docs and
  release-pin maintenance (#1197, #1198, #1199, #1200, #1201).

- A review whose verdict was accepted no longer ends `failed` with
  `provider_failure` and `action failed: opencode failed` when the agent CLI then
  exits non-zero — for example after the one-time diff-coverage nudge rejected
  its first submission. The run outcome follows the accepted verdict, the model
  chain keeps that attempt instead of spending another rung on a PR that has its
  verdict, and the action fails with the driver's error only when no verdict was
  accepted. A verdict that was accepted but never reached GitHub still ends
  `inconclusive` (#1132).

- The fast-path triage diff writes a renamed or copied file the way `git diff`
  does — `diff --git a/<old> b/<new>` with `rename from` / `rename to` (or
  `copy from` / `copy to`) — and lists the source path with the changed paths. A
  file renamed from code into prose is no longer read as a prose edit of its new
  name. Prose and generated-file recognizers check both names, keeping agent
  instructions and high-stakes prose moved into docs, and source or generator
  configuration moved into generated paths, in full review. Triage evaluates
  the complete diff without applying `ignore_paths` (#1137).

- A stall diagnostic names as the likely cause only a provider error seen before
  the no-output watchdog killed the attempt. An error that arrives after the kill,
  such as the closed-socket report the kill itself produces, is shown as an effect
  of the kill, and with no earlier error the report says the cause is not known
  instead of naming one. The report also names the last stream event and when it
  arrived, so a silent reviewer leaves a trace of what it was doing (#1138).

- A reviewer that read the diff with OpenCode's native `read` tool no longer ends
  `inconclusive` with `Coverage: 0/N hunks`. OpenCode `read` parts are now recorded on
  the trajectory, so a read of `diffPath` or of a source file counts, and a read of the
  diff attests a clean approve. On a driver that reports its reads (OpenCode's and
  Codex's CLI streams), a run with no observed read now gets the one-time pre-submit
  nudge naming every range, so the reviewer can read them instead of ending
  `inconclusive`. A run with no observed read still gates, and Claude's, Gemini's and
  Cursor's native reads are still not observed.

- The in-review trufflehog analyzer can now exempt one detector in one file,
  keyed on (path, detector) like the CI SARIF emitter's allowlist, instead of
  only exempting a whole file from every detector. The URI detector is allowed
  in `src/mergecraft/tracing/redaction.py`, whose redaction patterns spell
  `scheme://user:pass@host` on purpose, which ends the recurring "URI secret
  detected" self-review finding there. Any other detector still reports that
  file (#1008).

- A blast-radius classification that was missing its inputs no longer reads as
  safe. No changed paths, or no diff statistics, now adds a `signal_missing`
  category and puts the lane at `medium` (`assisted`) or higher instead of
  `low` / `eligible`, and no repository override can lower it. An
  unrecognised risk band ranks above `critical` in `risk_at_or_above` instead
  of as `low`. The approval gate's `low_risk_passing` and `clean_pass` rows
  (both map to `auto_merge`) also require the classification to have had
  inputs: changed paths on the packet and no `signal_missing` category
  (#1056, part 1).

- An expired Codex subscription login now hands the review to the next vendor
  instead of ending it. The Codex driver marks that failure
  `failover_eligible` (move on to the next vendor) while keeping it not
  `retryable` (no retry of the same login), the model chain advances on it but
  never re-runs the dead login at the tail, and the action exposes a
  `failover_eligible` output. The self-review cascade reads that output, so a
  `neutral` packet from the dead login no longer holds the Claude backstop back
  when OpenCode Go also failed without a verdict (#1009).

- The nightly live GitHub leg polls the commit-status list for up to 30 seconds
  before asserting a just-created status is visible, instead of failing on GitHub's
  eventually consistent read (#1018).

- `test_real_meat_invocation_smoke` skips when the `meat` binary has no OpenAI
  credentials, as it already did for a missing binary (#1016).

- OpenCode Go steps with missing or zero cost use published DeepSeek V4.1
  Flash / V4 Pro token rates when their timestamps are available, including
  weekday peak windows and cached input. Reported costs are preserved; the
  review labels Go usage value and estimated amounts separately from the
  subscription fee.

- Inline review comments are published again. Every review carrying inline
  comments was rejected with a 422 (`Variable $threads ... invalid value for
  N.fingerprint (Field is not defined on DraftPullRequestReviewThread)`): the
  publisher sent its internal `fingerprint` key inside `comments[]`, which
  GitHub maps onto the GraphQL review-thread input and refuses. The recovery
  ladder then fell back to a bare COMMENT review, so the verdict and summary
  posted but every inline comment was lost. The create-review request now
  carries only `path`, `body`, `line`, `side`, `start_line` and `start_side`
  per comment; the fingerprint still reaches GitHub as the hidden marker in
  each comment body, which dedup, carryover and thread resolution read.

- One logical review no longer appears as one formal review per fallback rung
  (#1078). When Codex is available, the OpenCode Go rung is non-terminal: a
  neutral decision now records its run in the sticky progress comment and posts
  no formal review, leaving the formal review to the rung that actually decides
  the run. `success` and `failure` still publish normally. The Codex fallback
  also skips a neutral verdict whose reason names the untrusted tier — that
  tier is structurally inert (D14), so a second review can only reproduce the
  same neutral at full cost.

- A Codex run whose platform sandbox cannot start no longer claims "No review
  ran" (#1083). The review does run — through mergeCraft MCP tools — so the
  hint now names the actual capability loss (Codex-native shell tools are
  unavailable), and only the true hard-failure path says no review ran. The
  loss is recorded as structured run-scope evidence: the trajectory row is
  stamped `failure_class="environment"` and run-health carries the
  `codex-platform-sandbox-unavailable` advisory finding, visible to the gate
  and fallback chain without parsing log prose. The sandbox refusal itself is
  unchanged.

- Run-bound checkpoint recovery no longer 404s on every `pull_request_target`
  run (#1082). The Actions API resolves `{workflow_id}` by numeric workflow id
  or workflow *file name* only, but `_list_mergecraft_workflow_runs` tried the
  repo-relative path spelling (`.github/workflows/mergecraft.yml`) first and
  let its 404 abort the listing before the working file-name spelling ran. The
  file name is now tried first and a 404 on either spelling falls through to
  the next; when every spelling 404s the warning names the real cause once —
  the workflow must exist on the repository's default branch and the run token
  needs `actions: read` — instead of failing silently per run. Checkpoint
  recovery stays fail-closed (unavailable, with the reason) when the listing
  cannot be fetched. The same warnings no longer leak httpx's
  "For more information check: https://developer.mozilla.org/…" docs hint into
  the job log; HTTP failures are described as
  `HTTP <status> <reason> for <method> <url>`.

- The `git` tool no longer spends a reviewer turn on two read-only operations
  the prompts teach (#1077). `merge-base` is now on the read-only allowlist with
  the same ref/path confinement and config-flag refusal as `rev-parse`, so the
  `git diff --merge-base` workflow the prompts describe actually runs. And
  `git grep` exit 1 with clean stderr is grep's "no lines selected" answer: the
  tool returns `{output: "", noMatches: true}` as success instead of
  `✗ failed (1)`, while exit 2+ and an exit 1 that wrote to stderr stay
  fail-closed. `merge-base` gets the same treatment: exit 1 with clean stderr is
  a negative answer (`--is-ancestor` false, or no common base), not a failure.
  This is the `git`-door instance of #1027's intent-aware outcome rule.

- The approval gate accepts terminal attestation for clean reviews, and the
  gate-action table routes complete packets honestly (#1072, #1076). A review
  that runs cleanly, reads the diff, and submits terminal `approve` with zero
  typed findings now decides `success` — the validated terminal verdict plus
  observed `trajectory.read_coverage` attest the review ran, so the fallback
  guard no longer reruns the whole review on the next provider (on PR #1068
  that cost 398,912 input tokens for a 161-line lockfile diff). The one-way
  `request_changes` ratchet, untrusted-tier inertness, failed-run `neutral`,
  and advisory-only `self_assessment` are unchanged, no synthetic findings are
  created, and the legacy list-only overload keeps its empty-list `neutral`
  behaviour. On the routing side, a new `clean_pass` rule maps a blocker-free
  packet with a trusted success verdict to `auto_merge` on any lane whose
  `auto_merge_lane` is not `forbidden` — clean medium-lane packets (any
  dependency bump) no longer fall into a catch-all labelled `schema_failure`
  → `block`, while forbidden (`high`) lanes and unclassified packets keep a
  human in the loop. The catch-all is re-scoped so `schema_failure` fires
  only on structurally absent evidence, and a complete packet with no
  automated route falls to the new `needs_human_review` →
  `require_human_review` (unknown is never green, #1056).

- Honest trajectory plumbing for the run record (#1073, #1074, #1075). A tool
  call a guard refuses (read-only allowlist, path confinement, config-flag or
  mode guard) now records `ok=False` with `failure_class="refused"` on the run
  trajectory — the typed `ToolRefusedError` crosses the
  `mcp/shared.py::execute` seam as a tagged error result, so the agent still
  sees an ordinary tool error while run-health stops reading refusals as
  successes. The merge evidence packet schema moves to `1.16.0` and the
  trajectory record schema to `1.2.0` for the new enum value. A run whose
  agent self-publishes via `create_pull_request_review` no longer gets a bogus
  `missing-completion-signal` finding: the packet renders inside the terminal
  call, before the call lands on the trajectory, so the audit now counts the
  in-flight terminal call as the completion signal. And the run record's
  **Review cost** row is honest on those self-published reviews: `agent`
  renders elapsed-so-far instead of `0s`, `publish` is omitted when the run
  has not stamped it yet (its stamp lands after the record renders), and
  sub-second phases render with one decimal (`0.1s`) — or `<0.1s` — instead of
  rounding to `0s`.

- A re-review after a change request now resumes from its checkpoint: the run-bound
  identity accepts completed `success` and `failure` runs that carry an evidence
  artefact, so the next review no longer starts from round 0 and reads the whole
  pull request again. Cancelled, skipped, unfinished and artefact-less runs are
  still ignored (#926).

- A post-run finalize failure is logged at `warning` with the exception type and
  the run record names it (`finalize_failed: <Type>`) instead of reading as a
  missing verdict; the run still fails closed (#903).

- A review thread whose comments were not all read is never auto-resolved (#902).

### Merged pull requests


#### Added

##### Ci

- Automate the manifest-to-pin cycle with an App token by @alexhawat in [#1218](https://github.com/alexhawat/mergeCraft/pull/1218)
- Fail-then-pass receipts gate fix pull requests by @alexhawat and @claude in [#1170](https://github.com/alexhawat/mergeCraft/pull/1170)

##### Classify

- Declared scope paths drive the scope gate by @alexhawat and @claude in [#1160](https://github.com/alexhawat/mergeCraft/pull/1160)
- Coded lane reasons and a true/false/unknown checklist by @alexhawat and @claude in [#1149](https://github.com/alexhawat/mergeCraft/pull/1149)

##### Policy

- In-run producers for required-rule evidence keys by @alexhawat and @claude in [#1158](https://github.com/alexhawat/mergeCraft/pull/1158)
- Enforce the repository rules file in review by @alexhawat in [#1116](https://github.com/alexhawat/mergeCraft/pull/1116)

##### Review

- Wire bounded file-group fan-out into roster dispatch by @alexhawat and @claude in [#1157](https://github.com/alexhawat/mergeCraft/pull/1157)
- Ignore_paths and eval-methodology budget by @alexhawat and @claude in [#1123](https://github.com/alexhawat/mergeCraft/pull/1123)

##### Other

- Embed mergeCraft review via OpenAI Agents SDK by @alexhawat in [#1161](https://github.com/alexhawat/mergeCraft/pull/1161)
- Publish from the workflow with PyPI OIDC by @alexhawat in [#1220](https://github.com/alexhawat/mergeCraft/pull/1220)
- Lite review tier and a comment-only recognizer by @alexhawat and @claude in [#1156](https://github.com/alexhawat/mergeCraft/pull/1156)
- Incident evals, rescore delta, finding outcomes, review round cap (#1163–#1166) by @alexhawat in [#1167](https://github.com/alexhawat/mergeCraft/pull/1167)

#### Fixed

##### Agents

- Stop the stall report blaming the kill's own socket error by @alexhawat and @claude in [#1147](https://github.com/alexhawat/mergeCraft/pull/1147)
- Cascade failover and gate unknowns by @alexhawat and @claude in [#1125](https://github.com/alexhawat/mergeCraft/pull/1125)

##### Ci

- Place a lone earlier-rung packet downloaded flat by @alexhawat and @claude in [#1135](https://github.com/alexhawat/mergeCraft/pull/1135)
- Docs-only pytest uses bootstrap venv by @alexhawat in [#1108](https://github.com/alexhawat/mergeCraft/pull/1108)
- Run docs-only pytest in bootstrap venv by @alexhawat in [#1139](https://github.com/alexhawat/mergeCraft/pull/1139)
- Give the live smoke a token budget that fits one turn by @alexhawat and @claude in [#1101](https://github.com/alexhawat/mergeCraft/pull/1101)

##### Mcp

- Record refused tool calls and honest run timing by @alexhawat and @Copilot in [#1085](https://github.com/alexhawat/mergeCraft/pull/1085)
- Allowlist merge-base and treat grep no-match as success by @alexhawat in [#1091](https://github.com/alexhawat/mergeCraft/pull/1091)

##### Opencode

- Estimate missing Go costs from published token rates by @alexhawat in [#1111](https://github.com/alexhawat/mergeCraft/pull/1111)
- Record token usage from the 2.x stream by @alexhawat in [#1099](https://github.com/alexhawat/mergeCraft/pull/1099)

##### Review

- Strip internal metadata at the GitHub HTTP boundary by @alexhawat in [#1150](https://github.com/alexhawat/mergeCraft/pull/1150)
- Make the run record describe the run by @alexhawat and @claude in [#1013](https://github.com/alexhawat/mergeCraft/pull/1013)
- Send only GitHub-accepted fields in inline comments by @alexhawat and @claude in [#1104](https://github.com/alexhawat/mergeCraft/pull/1104)
- Publish neutral non-terminal rungs to sticky only by @alexhawat in [#1094](https://github.com/alexhawat/mergeCraft/pull/1094)

##### Other

- Serialize managed pip provisioning by @alexhawat in [#1100](https://github.com/alexhawat/mergeCraft/pull/1100)
- Stop run-bound checkpoint 404 and httpx hint leak by @alexhawat and @Copilot in [#1092](https://github.com/alexhawat/mergeCraft/pull/1092)
- Record platform sandbox capability loss honestly by @alexhawat in [#1093](https://github.com/alexhawat/mergeCraft/pull/1093)
- Pin apt 2.6.2 for CVE-2026-109518 in both images by @alexhawat and @claude in [#1159](https://github.com/alexhawat/mergeCraft/pull/1159)
- Run-health and trajectory correctness by @alexhawat and @claude in [#1124](https://github.com/alexhawat/mergeCraft/pull/1124)
- Name a rename's source in the triage diff by @alexhawat and @claude in [#1146](https://github.com/alexhawat/mergeCraft/pull/1146)
- Attest clean reviews via terminal verdict + read coverage by @alexhawat and @Copilot in [#1086](https://github.com/alexhawat/mergeCraft/pull/1086)
- Let an accepted verdict outrank the driver's exit status by @alexhawat and @claude in [#1148](https://github.com/alexhawat/mergeCraft/pull/1148)
- Fail closed when the review diff cannot show a workflow untouched by @alexhawat and @claude in [#1168](https://github.com/alexhawat/mergeCraft/pull/1168)
- Upload only the wheel and sdist by @alexhawat in [#1223](https://github.com/alexhawat/mergeCraft/pull/1223)
- Actionlint action-manifest false blockers and honest refused-verdict records by @sevn-one in [#1212](https://github.com/alexhawat/mergeCraft/pull/1212)
- Make CLI source, workspace and output behavior consistent by @alexhawat in [#1198](https://github.com/alexhawat/mergeCraft/pull/1198)
- Bind Action reviews to trusted repository and revision identities by @alexhawat in [#1197](https://github.com/alexhawat/mergeCraft/pull/1197)
- Preserve finding identity and prove safe triage skips by @alexhawat in [#1199](https://github.com/alexhawat/mergeCraft/pull/1199)

#### Changed

- Read every setting through one typed model by @alexhawat in [#1127](https://github.com/alexhawat/mergeCraft/pull/1127)
- Consolidate root files into existing directories by @alexhawat in [#1202](https://github.com/alexhawat/mergeCraft/pull/1202)

#### Docs

- Lead provider examples with OpenCode by @alexhawat in [#1219](https://github.com/alexhawat/mergeCraft/pull/1219)
- Document the published mergecraft-action 0.1.0a4 by @alexhawat in [#1096](https://github.com/alexhawat/mergeCraft/pull/1096)
- Publish audit remediation and accurate consumer support contracts by @alexhawat in [#1201](https://github.com/alexhawat/mergeCraft/pull/1201)

#### Internal

##### Action

- Pin self-review to verified manifest ee042005 by @alexhawat in [#1214](https://github.com/alexhawat/mergeCraft/pull/1214)
- Prepare verified image manifest 965c7346 by @alexhawat in [#1213](https://github.com/alexhawat/mergeCraft/pull/1213)
- Pin self-review to verified manifest c6a97521 by @alexhawat in [#1155](https://github.com/alexhawat/mergeCraft/pull/1155)
- Prepare verified image manifest bf82fb33 by @alexhawat in [#1153](https://github.com/alexhawat/mergeCraft/pull/1153)
- Pin self-review to verified manifest f312aa81 by @alexhawat in [#1144](https://github.com/alexhawat/mergeCraft/pull/1144)
- Prepare verified image manifest 37b3b068 by @alexhawat in [#1143](https://github.com/alexhawat/mergeCraft/pull/1143)
- Pin self-review to verified manifest 9e4318a8 by @alexhawat in [#1122](https://github.com/alexhawat/mergeCraft/pull/1122)
- Prepare verified image manifest d103e90c by @alexhawat in [#1121](https://github.com/alexhawat/mergeCraft/pull/1121)
- Pin self-review to verified manifest 3971cbee by @alexhawat in [#1115](https://github.com/alexhawat/mergeCraft/pull/1115)
- Prepare verified image manifest 4417257a by @alexhawat in [#1113](https://github.com/alexhawat/mergeCraft/pull/1113)
- Pin self-review to verified manifest 60176a83 by @alexhawat in [#1107](https://github.com/alexhawat/mergeCraft/pull/1107)
- Prepare verified image manifest 5aaef7c3 by @alexhawat in [#1106](https://github.com/alexhawat/mergeCraft/pull/1106)
- Prepare verified image manifest b98d66b1 by @alexhawat and @claude in [#1102](https://github.com/alexhawat/mergeCraft/pull/1102)
- Pin self-review to the released image 7e2707ab by @alexhawat in [#1089](https://github.com/alexhawat/mergeCraft/pull/1089)
- Prepare verified image manifest 7080e962 by @alexhawat in [#1088](https://github.com/alexhawat/mergeCraft/pull/1088)

##### Deps

- Bump getsentry/craft from 2.35.1 to 3.9.0 by @dependabot in [#1206](https://github.com/alexhawat/mergeCraft/pull/1206)
- Bump getsentry/craft/.github/workflows/changelog-preview.yml from 2.35.1 to 3.9.0 by @dependabot in [#1205](https://github.com/alexhawat/mergeCraft/pull/1205)
- Bump @anthropic-ai/claude-code from 2.1.316 to 2.1.317 in /docker/agent-clis in the agent-clis-patch-minor group by @dependabot in [#1204](https://github.com/alexhawat/mergeCraft/pull/1204)
- Bump docker/login-action from 4.6.0 to 4.7.0 in the github-actions-patch-minor group across 1 directory by @dependabot in [#1064](https://github.com/alexhawat/mergeCraft/pull/1064)
- Bump the agent-clis-patch-minor group across 1 directory with 4 updates by @dependabot in [#1062](https://github.com/alexhawat/mergeCraft/pull/1062)
- Bump golang from `972b411` to `d9b6a1b` by @dependabot in [#1134](https://github.com/alexhawat/mergeCraft/pull/1134)
- Bump litellm from 1.95.1 to 1.100.4 by @dependabot in [#1080](https://github.com/alexhawat/mergeCraft/pull/1080)

##### Integrations

- D47 drop swallowed kwargs from CursorCloudClient by @alexhawat and @claude in [#1154](https://github.com/alexhawat/mergeCraft/pull/1154)
- D48 drop unused CursorCloudClient package re-export by @alexhawat in [#1203](https://github.com/alexhawat/mergeCraft/pull/1203)

##### Other

- D39 drop test-only review_includes_path by @alexhawat in [#1053](https://github.com/alexhawat/mergeCraft/pull/1053)
- D38 drop unused diff_coverage helpers by @alexhawat in [#1044](https://github.com/alexhawat/mergeCraft/pull/1044)
- D43 drop test-only \_analyze_log re-export by @alexhawat in [#1095](https://github.com/alexhawat/mergeCraft/pull/1095)
- D42 drop private names from python.py \__all__ by @alexhawat in [#1079](https://github.com/alexhawat/mergeCraft/pull/1079)
- D32 drop unused RequirementSource by @alexhawat in [#968](https://github.com/alexhawat/mergeCraft/pull/968)
- Raise the self-review token budget to 8M by @alexhawat and @claude in [#1130](https://github.com/alexhawat/mergeCraft/pull/1130)
- D45 drop test-only worktree index_contracts by @alexhawat in [#1118](https://github.com/alexhawat/mergeCraft/pull/1118)
- D44 drop dead range_n and unused OpOptions.max_items by @alexhawat in [#1117](https://github.com/alexhawat/mergeCraft/pull/1117)
- Strengthen mutation, packaging and Action acceptance gates by @alexhawat in [#1200](https://github.com/alexhawat/mergeCraft/pull/1200)
- Write the refreshed Codex login back to CODEX_AUTH_JSON by @alexhawat and @claude in [#1128](https://github.com/alexhawat/mergeCraft/pull/1128)
- D46 drop unused short_commit re-export by @alexhawat in [#1136](https://github.com/alexhawat/mergeCraft/pull/1136)
- Workflows, scheduled advisories, flaky lanes by @alexhawat and @claude in [#1126](https://github.com/alexhawat/mergeCraft/pull/1126)
- Parallelize coverage and release gates and cache mypy by @alexhawat in [#1110](https://github.com/alexhawat/mergeCraft/pull/1110)
- Faster PR gates via coverage reuse, sharding, and path skips by @alexhawat in [#1105](https://github.com/alexhawat/mergeCraft/pull/1105)

#### Other

- Integrate audit remediation for Action, CLI, findings, testing, and docs by @alexhawat in [#1209](https://github.com/alexhawat/mergeCraft/pull/1209)
- deps: bump litellm to 1.106.4, keep filelock 4.x by @alexhawat and @claude in [#1141](https://github.com/alexhawat/mergeCraft/pull/1141)
- coverage: count OpenCode native reads as read evidence by @alexhawat and @claude in [#1145](https://github.com/alexhawat/mergeCraft/pull/1145)

## [0.1.0a4] — 2026-10-29

> **First published release.** Nothing before this version was ever uploaded:
> the package did not exist on PyPI, and `0.1.0a1` was an Action-only tag. This
> candidate also supersedes the withdrawn `0.1.0a3`, so everything recorded under
> that heading applies here too.

### Breaking — action required

- **The PyPI distribution is named `mergecraft-action`.** `merge-craft` cannot be
  registered: PyPI refuses a new project whose name differs from an existing one
  only by separators, and an unrelated `mergecraft` project already exists.
  **Fix:** install with `uv tool install mergecraft-action`, or the pinned git
  form. The CLI binary, the import package, the MCP server name, the Action name
  and the container image are all unchanged.

- **The withdrawn `0.1.0a3` changes ship here.** Every break recorded under
  [0.1.0a3] below also applies to this release: the removed Nous Portal provider,
  `trust.agentSandbox` validation, the `model_pin` default, fail-closed tracing
  values, the removed MCP webhook route and provider helpers, refused
  `dispatch: ensemble` / `shadow`, the `sarif_upload` default, progress-comment
  identity, the enterprise audit root, and the CLI exit-code table. **Fix:** read
  that block once; it is the upgrade path from `v0.1.0a1`.

- **Review prompts changed.** The reviewer is now told how long it has, runs
  analyzers before reading source, investigates the riskiest hunks first, and
  reads code by locating it with `grep -n` and then reading the range, instead of
  pulling function bodies through `git grep` context. The prompt version hash
  changes, so two reviews of the same diff can reach different verdicts than
  before. **Fix:** none for consumers; anything that pins a rendered prompt
  digest must be re-baselined.

- **Analyzer configuration no longer comes from the pull request being
  reviewed.** `analyzers.*` resolves from the operator-owned base snapshot or the
  base commit, and a head-side edit is reported as self-silencing instead of
  applied. **Fix:** land analyzer-config changes in their own pull request; they
  take effect from the next one.

- **`list_check_runs` returns a reduced shape:** id, name, status, conclusion,
  output title and `check_suite_id` only. **Fix:** call `get_check_suite_logs` for
  a run's output text.

- **`git grep` with more than ten lines of context returns matching lines
  only**, plus a note to read the file at that line, and options placed after the
  pattern are moved in front of it. **Fix:** read the file with the ranged read
  tool; context of ten lines or fewer is unchanged.

- **A typo in a tracing sink now fails configuration.** `tracing-to`,
  `MERGECRAFT_TRACING_TO` or `--tracing-to` with an unknown value ends the Action
  as `configuration_error` and exits with the configuration code on the CLI,
  naming the variable and the value. **Fix:** correct the value; with tracing off
  a typo is ignored with a warning.

- **Evidence packet schema `1.15.0`, trajectory schema `1.1.0`.** Both add
  optional fields only. **Fix:** accept the new fields if you parse the packet
  strictly.

- **The wheel no longer ships five checkout-only modules** (`scm.webhooks`,
  `evidence.shadow_compare`, `evals.human_batch`, `evals.skill`,
  `agents.catalog_docs`), which are reached only from Make targets, scripts and
  tests. **Fix:** import them from the repository rather than the installed
  distribution.

### Known limitations

- Evaluation is structural replay only, not live detection. No
  human-adjudicated, calibrated or benchmarked result ships in this release, and
  the notes below claim none.
- Bounded file-group fan-out is a planner only. It is not wired into
  server-side roster dispatch, so a large diff still runs as one reviewer.
- Datadog prices LLM spans only from its own model catalog, so an OpenCode Go
  review on `deepseek-v4.1-flash` shows no cost there even though mergeCraft
  records one.
- OpenCode's code-mode `fetch` can still read local files and the network
  regardless of `webfetch: deny`; no OpenCode setting turns it off while keeping
  MCP tools reachable.
- This is an alpha. The `:latest` and `:analyzers` image tags are promoted from
  the default branch only, so this release does not move them.

### Added

- OTLP traces read properly in Datadog LLM Observability. Every exported span
  carries `gen_ai.conversation.id` (the review's trace id), so each review is one
  session and pipeline spans (analyzers, phases, publish) are no longer dropped;
  OpenCode plugin spans join the same session. When the sink sends
  `dd-otlp-source: llmobs`, pipeline spans without a GenAI operation get
  `invoke_agent` (run root) or `execute_tool` and `gen_ai.provider.name=mergecraft`,
  which Datadog requires on every span; tool payloads move to
  `gen_ai.tool.call.arguments` / `gen_ai.tool.call.result` so tool spans show their
  input and output; and the per-process `session_id` is renamed
  `mergecraft.session_id`. Other backends do not get these changes. Datadog prices
  LLM spans only from its own model catalog, so a model it does not list (such as
  `deepseek-v4.1-flash`) shows no cost there.
- OpenCode 2.x runs can trace the inside of the session: set
  `MERGECRAFT_OPENCODE_OTEL_PLUGIN` to an
  [opencode-plugin-otel-v2](https://github.com/alexhawat/opencode-plugin-otel-v2)
  checkout and, when tracing exports to `otel` or `logfire`, each run adds one span
  per LLM step (tokens, cost, finish reason) and per tool call, nested under the
  review's `mergecraft.agent.run` span. The plugin's prompt and tool bodies follow
  `tracing.content` and the untrusted-tier cap; its header values travel in env
  vars, never in the on-disk OpenCode config. Operator-only: repository config
  cannot enable it. Only a plugin whose runtime entry (the file `package.json`
  names, not unbuilt source) reads `captureContent` is loaded. Encoded OTLP env
  headers are decoded as the Python exporter decodes them, so the plugin
  authenticates with the same credential, and every forwarded credential is handed
  to the plugin's redactor so one echoed into a prompt or tool body is masked.
- Reviews now read the materialised diff first. Review and IncrementalReview
  render a shared hard instruction: `diffPath` (or `incrementalDiffPath`) is the
  authoritative review scope, `git diff` / `git grep` / `git log` must not be used
  to reconstruct it, and independent reads are batched into one turn. The
  instruction is rendered for every consumer, not only this repository's
  workflow.
- Diff line-range coverage: `changed-unread-file` reports the unread added-line
  ranges (`path:start-end`) instead of whole files, and `submit_review_verdict`
  nudges once with exactly those ranges before accepting the verdict. Reads of
  the diff file itself count (recorded as `diff_read_path` / `diff_read`), and a
  run with no observed reads is *unknown*, not unread. Deletion-only and
  mode-only sections stay in scope and are named until their path is read.
- A no-output/idle watchdog for CLI agent drivers: no parsed event for
  `agentIdleTimeout` seconds (default `900`, `0` disables) kills the attempt and
  reports the idle span, event count, whether the model produced output, the last
  provider error, and the stderr tail. The attempt still fails so the chain can
  advance, but the run outcome is `infra_error`, not a failed review.
- `run_metrics` on the merge evidence packet (schema `1.15.0`): tool calls, read
  calls and read turns, distinct files read, diff line counts, elapsed by phase
  (setup / analyzers / agent / judge / publish), and the last watchdog
  diagnostic. The deterministic run record renders it as a **Review cost** row.
  Measurement only — it never feeds the gate.
- Bounded file-group fan-out planner (`review/file_group_fanout.py`): a large
  diff splits into at most six balanced read-only groups, and a failed group is
  recorded rather than raised. Planning and degradation only; it is not wired
  into server-side roster dispatch in this release.
- Analyzer disposition ledger: every raw analyzer hit gets a stable `hit_id` and
  ends `kept`, `merged`, `downgraded` or `dropped:<stage>` with a required reason.
  The merge evidence packet (schema `1.14.0`) carries the ledger, per-stage counts
  and the baseline-suppression audit rows that were previously only logged; the
  pre-merge Analyzers row reads like `ruff 14 raw → 3 kept (9 out_of_scope, 2
  baseline)`. SARIF ingested via `ciEvidence.sarifArtifacts` follows the same
  contract (#941).
- `self-silencing` analyzer (in-process, every trust tier, no shell): reports added
  suppression markers (`# nosec`, `# noqa`, `// eslint-disable-next-line`,
  `#[allow(..)]`, `//nolint`, …) with the rule codes they silence, and loosening
  edits to `.mergecraft/config.yaml`, `ruff.toml` / `pyproject.toml`, ESLint config
  and scanner ignore files. Edits to `.mergecraft/**` and analyzer/linter config
  also keep a PR out of the `eligible` blast-radius lane (#942).
- `analyze_ci_failures` reads the base branch's recent runs itself, so a
  same-fingerprint base failure clears a failure as pre-existing with no
  agent-supplied arguments; the runs it used are recorded in the result and the CI
  evidence. A passing or unrecognised base status never clears one (#891).
- Opt-in `gherkin-lint` catalog analyzer: syntax and structure lint for changed
  `.feature` files, run through the repo's own pinned `gherkin-lint`. Disabled by
  default because the catalog has no managed npm runtime; enable it with
  `analyzers.overrides.gherkin-lint.enabled: true` (#854).

### Changed

- Review and IncrementalReview now tell the agent how long it has and how to
  read code, so a large review submits a verdict inside its timeout instead of
  being killed while still exploring. The prompt states the agent deadline (run
  timeout minus setup time) with checkpoints: stop exploring by ~60%, submit by
  ~80%. It also makes `run_analyzers` and `run_static_checks` the first calls
  after `checkout_pr`, reads code with a plain `grep -n` plus a ~60-line ranged
  read, forbids repeating a call whose result is already in context or retrying
  variants after a tool error, and runs `git diff <base>...HEAD` once when the
  diff file is refused. Triage now investigates the riskiest hunks first instead
  of pulling "as much context as you need". Because the agent has no clock, once
  it passes 60% of its deadline each successful tool result on the review
  agent's MCP route carries a notice such as `⏱ 16 of 25 min used, about 9 left:
  stop exploring…`, switching to "submit the verdict now" at 80%. A JSON-object
  result gets it as a `timeBudget` field (so OpenCode 2.x code mode, which
  parses the joined text, still sees valid JSON); a plain-text result gets a
  trailing line. Trajectory records and traces never see the notice. The
  verifier route and runs with no timeout get none, and the prompt shows a
  neutral line instead. `compute_modes` takes an optional `time_budget_minutes`.
  The prompt version hash changes.
- Incremental re-review is the default on a re-review. `checkout_pr` now computes
  the range whenever a prior reviewed sha is recoverable — not only when
  `select_mode` chose IncrementalReview — and reports
  `incrementalDiffStatus` (`ok` / `empty` / `unavailable`) with
  `incrementalDiffReason` and `lastReviewedSha`. When the range exists it is the
  review scope; the full diff is for anchoring only.
- A PR's own `analyzers.*` configuration no longer applies to its own review. The
  analyzer settings (`enabled`, `overrides.<id>.enabled`, the `antislop` `rules` and
  `ignore`, `baseComparison`, `inlineBudget`, `impact`) are resolved from the PR's
  base — the operator-owned base snapshot, or the base commit's
  `.mergecraft/config.yaml` — and a head-side change is reported by
  `self-silencing` instead of applied. A symlinked or unreadable base config falls
  back to built-in defaults with a named reason. **Fix:** land analyzer-config
  changes in their own PR; they take effect from the next PR on (#942).

- A run whose analyzer disposition ledger is open — a pipeline stage lost a raw hit
  without recording why — now ends with a `neutral` approval conclusion instead of
  possibly `success`, and a run-scoped finding names the orphaned hits. A blocker
  still outranks it. **Fix:** none for consumers; the finding names the stage to fix
  (#941).

- A mistyped tracing sink (`tracing-to`, `MERGECRAFT_TRACING_TO` or `--tracing-to`
  with a typo such as `logfier`) now ends the run as `configuration_error` on the
  Action and exits with the configuration code on the CLI, naming the variable and
  the value. It used to end as `infra_error`, the outcome of an unclassified crash.
  With tracing off the typo is still ignored and now logs a warning (#930).

- The per-file `changed-unread-file` run-health finding is `Minor` instead of
  `Major`: still listed in the record, and the gate is unchanged — `gate_policy`
  still maps `changed-unread-file` to `request-changes` by rule id, so this only
  stops a Major row per unread file from burying the change-scoped reasons (#885).

- The Release workflow now dispatches CI/CD on the release branch it prepares, and
  CI/CD's `build-dist` job accepts a dispatch on a `release/*` branch or a `v*` tag, so
  the workflow path produces the `artifact-python-dist` the publish step needs. Its
  publish gate names the real approval, `craft publish` with publish credentials, instead
  of a label that nothing acts on (#1004, #1005).

- The wheel no longer ships five more checkout-only modules (`scm/webhooks.py`,
  `evidence/shadow_compare.py`, `evals/human_batch.py`, `evals/skill.py`,
  `agents/catalog_docs.py`); each is reached only from Make targets, scripts or tests (#947).

- The review job joins the `codex-subscription-auth` concurrency group, so two consumers
  never refresh the Codex subscription login at once. GitHub keeps one pending job per
  group, so a third queued review replaces the pending one and needs a re-run (#882).

- Every `actions/checkout` that does not push sets `persist-credentials: false`, and the
  redaction module's own URI patterns no longer flag in the CI secret scan, which allows
  one detector in one file rather than the whole file (#885).

- The structural eval baseline is regenerated with the three multi-round cases
  replayable: `inconclusive_rate` falls from 0.0816 to 0.0204 (3 of 49 cases were
  permanently blocked), with no behaviour change (#892).

### Fixed

- The `tracing` extra moves to OpenTelemetry 1.45.1 (semantic conventions
  0.66b1), which fixes CVE-2026-114603 in `opentelemetry-api` 1.44.0. That
  advisory failed the `pip-audit` security check on every build. The 1.45 OTLP
  exporter keeps its headers on its HTTP client, lowercased and merged with
  `OTEL_EXPORTER_OTLP_*` settings, so reuse of an exporter for the same endpoint
  and headers is matched case-insensitively against those; two new transitive packages,
  `opentelemetry-exporter-http-transport` and `opentelemetry-exporter-otlp-common`,
  come with it.
- A review whose verdict carries a finding with a model-made fingerprint
  (`ci-static-llms-full-stale`) now prints. The verdict back-fill stored the slug
  as-is; the CLI then failed with "fingerprint must be lowercase hex" before
  rendering anything. Back-filled fingerprints are now normalized to hex, as on
  every other path into the run. A slug that carries a path
  (`tests/x.py:30:pin-the-cli`) is hashed too, instead of failing the run with
  "unsafe fingerprint value" (exit 30) after its verdict was recorded.
- OpenCode reviews can read a tool result that was too large to return inline.
  OpenCode saves the full text under the run's data directory and tells the model
  to read it there, but the agent was denied that whole directory to keep the
  auth store out of reach, so every such read failed. The `tool-output` folder is
  now readable; the auth store beside it stays denied.
- A failed span exports with OTel status `ERROR`. Spans mergeCraft marked as failed
  went out as `unset`, so Datadog LLM Observability and Logfire counted a crashed
  run as a success and only its `error` attribute said otherwise.
- A trusted review whose repo gates write build output (`dist/`, regenerated docs)
  no longer fails its integrity check. `run_static_checks` re-pins the read-only
  baseline around in-place gates, as `checkout_pr` does, after first checking that
  nothing changed before the call — so an agent's own writes still fail the review.
- Model names, review ids, session ids and tool-call ids in trace attributes are no
  longer masked as `<redacted>`. These identifier attributes still pass the explicit
  secret patterns (`sk-…`, `ghp_…`, …) but skip the entropy heuristic, which read
  `deepseek-v4.1-flash` and 32-hex ids as secrets.
- OpenCode reviews can read the review diff with the `read` tool. The diff sits in
  the run's temp dir, outside the checkout, so `read` refused it and agents fell
  back to workarounds. The temp dir is now readable, except its isolated auth store,
  config dir and scratch HOME, but only when this run created it with `mkdtemp`: an
  operator-chosen or shared directory passed as the run's temp dir is not opened.
- OpenCode reviews no longer load the reviewed repository's own OpenCode config
  (`opencode.json`, `.opencode/`). A repository could otherwise add MCP servers or
  plugins — code that runs inside the reviewer — including from a fork PR.
- A review whose static checks run repo linters in the checkout no longer fails its
  integrity check: `.ruff_cache`, `.mypy_cache` and `.pytest_cache` are skipped like
  `__pycache__`.
- OpenCode reviews no longer load the operator's global OpenCode config. Each run
  gets an empty `OPENCODE_CONFIG_DIR`, so global MCP servers, plugins and agents
  stay out of the review — and a global MCP server named `mergecraft` no longer
  shadows the run's own server, which had left the agent without
  `submit_review_verdict` and every local review ending in "no terminal review
  verdict".
- An offline review (`mergecraft review`) that stops without a verdict is no
  longer told to commit and push a dirty working tree. The dirty-tree check now
  skips offline reviews even when no mode was selected, so the retry turn asks
  only for the missing verdict.
- OTLP spans now satisfy Datadog LLM Observability's GenAI checks.
  `mergecraft.agent.run` and `agent.attempt` carry
  `gen_ai.operation.name=invoke_agent`, the agent span splits its model slug into
  `gen_ai.provider.name` / `gen_ai.request.model`, OpenCode's `llm.call` carries
  `gen_ai.operation.name=chat`, and every exported span with the deprecated
  `gen_ai.system` also gets `gen_ai.provider.name`.
- A read-only review of a checkout with an in-tree virtualenv no longer fails its
  integrity check when Python writes bytecode mid-review: the checkout hash now
  skips `__pycache__` directories at any depth, as it already did `node_modules`.
  The rest of a virtualenv stays hashed.
- Reviews on PRs with many CI checks no longer stall and time out after listing
  check runs. `list_check_runs` now returns each run's id, name, status,
  conclusion, output title and `check_suite_id`, instead of GitHub's full
  check-run objects with their complete output text. One listing on a ~35-check
  PR had returned 184 KB to the reviewer, slowing every later turn to 90–120 s.
  Full check output is still available from `get_check_suite_logs`
- Reviewers no longer read whole functions through `git grep` context. When a
  `git grep` asks for more than 10 lines of context (`-A`/`-B`/`-C`, `-NUM`,
  `-W`, or an abbreviated long form such as `--after=60`, including inside a
  `(`…`)` expression), the `git` tool returns just the matching lines with their
  line numbers and a note to open the file with the read tool at that line.
  Options placed after the pattern are moved in front of it instead of failing
  with exit 128. A refused `sed`/`cat`/`head`/`tail`/`awk` call now names the
  read to use instead. In the same timed-out review, 102 `git` calls returned
  437 KB, mostly from `git grep -A 40..70`
- A workspace review no longer fails closed with "checkout integrity failure:
  tree changed during read-only review" when dependency prep creates nested
  `node_modules`. pnpm/yarn/npm lay down `apps/api/node_modules`,
  `packages/*/node_modules` and the like (and pnpm can drop `.pnpm-store`
  in-tree), all after the integrity baseline, so the hash now prunes those
  directory names at any depth instead of only at the checkout root. A nested
  `.git` metadata directory is pruned the same way.
- The reviewer's read-only `git` tool now refuses abbreviated spellings of the
  options it already blocks, plus a few that do the same harm. Git accepts any
  unique prefix of a long option, so `git grep --no-inde` went through as
  `--no-index` and `git cat-file --tex` ran a configured textconv filter. Which
  prefixes are unique depends on the git release: on the git 2.39 in the
  review image, `cat-file --filter` is short for `--filters`, while on git
  2.53 it is a different option. So every prefix of a blocked option is
  refused, apart from a short list of exact names checked on both releases.
  The
  tool also refuses `grep --untracked` / `--no-exclude-standard`, because they
  searched untracked and ignored files, including mergeCraft's own scratch
  (the askpass helper, OpenCode's `auth.json`) whenever the run temp dir is
  inside the checkout. It refuses `blame --contents` / `--ignore-revs-file`,
  which read a file the tool cannot confine; `cat-file --filters`, which runs a
  smudge filter; and `ls-remote --upload-pack` / `--exec`, which run a named
  command. These options are refused anywhere in the arguments, including after
  `--`, because git reads a `--` that follows `-e` as a pattern rather than
  the end of options (`git grep -e -- --untracked` still searched untracked
  files).
- Multi-reviewer rosters now dispatch secondary reviewers server-side when the
  primary harness never spawns them, fail closed with a clear error when a
  secondary cannot reach its provider, and always emit the `⏱ LLM review time`
  line (including a zero-second fallback when no LLM calls were timed).
- Exporting findings no longer crashes when a model supplies a slug-style
  `fingerprint`; non-hex values are normalized to a stable lowercase hex digest
  at write time.
- `submit_review_verdict` drops malformed draft findings instead of rejecting
  the whole terminal submission when one pre-recorded row is invalid.
- Checkout integrity hashing skips nested `node_modules`, `.pnpm-store`, run
  `evidence`, and OpenCode session dirs at any depth so harness scratch writes
  during read-only review no longer trigger exit 12.
- A review whose agent submits a verdict without calling `select_mode` now
  publishes the formal review with the run record. Before, the PR got only a
  short progress comment, with no tokens, cost, timing or findings, whenever the
  OpenCode Go rung answered and the Codex fallback did not run.
- The run record on the formal review shows the `Cost:` line. Cost was computed
  but only reached the step summary.
- A recorded review verdict that reaches no GitHub review now says why. The run
  publishes the verdict it recorded, and when it does not — the shadow protocol,
  a run that is not in a review mode, or a submission the post-run re-validation
  rejected (conflicting, stale-attempt, or semantically invalid) — the reason is
  recorded on the run's trajectory instead of returning silently. The row is
  stamped `failure_class: declined`, so the trajectory auditor does not report the
  skip as an `ignored-tool-error`. PR #1017's
  Codex rung recorded `request_changes`, published no review, and left nothing in
  the evidence packet to distinguish that from never having tried; only the
  failing `mergecraft-approval` check showed it.
- agentsec no longer reads a changed instruction or MCP manifest whose symlink
  resolves outside the repository root; the refusal is logged and reported as a
  named skip when it was the only candidate (#851).
- Numeric metadata such as `input_tokens=120` survives log redaction; credential
  named keys and long numeric runs still redact (#877).
- Trusted-tier catalog analyzers drop to the agent UID on the root backend, with
  their scratch tree and the baseline worktree handed to that UID first; an
  unlandable drop reports `unavailable` instead of running as root (#878).
- `run_checks` refuses to run an untrusted static gate without a sandbox context,
  whatever `shell` says, so the executor fails closed even if a caller does not
  (#887).

- A retired Codex subscription login ("refresh token was already used") is reported as
  `infra_error` with *reviewer credential expired - re-authenticate* and the commands
  that fix it, in the check summary and the run record, instead of an unexplained red
  check. There is no scheduled canary: probing the login refreshes it (#922).

- The carry-over workflow no longer falls back to the forgeable `github-actions[bot]`
  login for `MERGECRAFT_REVIEWER_BOT_LOGIN`; an unconfigured App yields an empty login (#913).

- `config tracing` lists the config files it read and agrees with `doctor` and
  `config explain` about `config.local.yaml` and a missing `MERGECRAFT_CONFIG`; the
  flag, environment and YAML precedence is unchanged (#919).

- A column-0 comment between items of a top-level sequence no longer leaves trailing
  items behind when the comment-preserving config writer replaces the key (#920).

- Commands Codex, Claude and OpenCode run natively are recorded on the trajectory with
  their exit status, so a failing command, a timeout and a later passing re-run are
  visible to the auditor; environment and transient failures carry a named class.
  Recording never fails a tool call and changes no review decision (#858).

- `tests/mcp/test_rpc.py` no longer leaves a fake package version cached for later
  tests (#1006).

## [0.1.0a3] — 2026-10-17

> **Never published.** This candidate was prepared and withdrawn before it
> was uploaded: PyPI carries no release for it, and there is no tag and no
> GitHub release. Its changes ship in `0.1.0a4` above, whose
> **Breaking — action required** block lists them.

### Breaking — action required

- The built-in Nous Portal provider is gone: the `nous/...` catalog models,
  `mergecraft auth nous`, and the flat `NOUS_API_KEY` credential no longer
  exist, so a `nous/...` model now fails as an unregistered provider. **Fix:**
  register Nous (or any OpenAI-compatible endpoint) under `providers:` in
  `.mergecraft/config.yaml` with `url`, `harness: opencode` and an `envIndex`,
  and pass the key as `LLM_PROVIDER_<N>_API_KEY`. See
  [docs/authentication.md](docs/authentication.md).

- An invalid `trust.agentSandbox` value (for example `off`, a bare `false`, or a
  typo like `nevr`) now fails configuration validation instead of quietly
  becoming `dispatch`. **Fix:** set one of `never`, `merged-only`, `dispatch`, or
  `same-repo`; the four tiers still normalize whitespace and case.

- The `model_pin` action input no longer carries a default. Leaving it unset
  follows the repository's `modelPin` setting, and an explicit `disabled` now
  overrides a repository `modelPin: true`. **Fix:** leave `model_pin` unset to
  follow the repository, or set `enabled` / `disabled` explicitly; the previous
  `disabled` default meant an unset input could never override the repository.

- Settings the standalone runtime does not consume are accepted but now warn
  once when set to a non-default value: `gates.thermostat`, `tracing.redaction`,
  `stopScript`, `blastRadiusOverride`, `operatorPipeline`, and `autoMergeEnabled:
  true`. **Fix:** none required — the values still parse and round-trip; remove
  the key if the warning is unwanted.

- A malformed tracing environment variable or tracing Action input — the enable
  flag, the region, the content level, or the untrusted-content export — now
  fails configuration instead of being ignored. A typo such as `flase` used to
  drop the value and let a lower layer's more permissive one win; the run now
  fails closed as a configuration error naming the variable, and never prints
  its value. **Fix:** correct the spelling; `MERGECRAFT_TRACING_REGION` still
  accepts `us` and `eu`.

- The MCP server no longer mounts a webhook endpoint. **Fix:** none — a signed
  delivery was verified but processed nothing, and its replay window could never
  fire, so no review path consumed the route.

- Provider circuit-breaker, health, budget and routing-eval helpers that no
  review path called are removed. **Fix:** none — none of them was reachable
  from a review.

- Four context-retrieval modules no review path imported are removed. **Fix:**
  none — no review path imported them.

- Agent entries with `dispatch: ensemble` or `shadow` are refused as not
  implemented instead of being accepted and ignored. **Fix:** use a `dispatch`
  mode that is implemented; `ensemble` and `shadow` are refused.

- The `sarif_upload` action input no longer declares a default, so an unset
  input reaches `.mergecraft/config.yaml`'s `analyzers.sarifUpload` as
  intended. **Fix:** set `sarif_upload` (or `analyzers.sarifUpload`) explicitly
  if you relied on the implicit `disabled`.

- Progress comments are recognised by the identity that published them, not by
  any bot. When neither the expected publisher nor a trusted self-review sticky
  id is available, the run creates a new progress comment — and with it a fresh
  ledger — rather than adopting a comment posted by the shared Actions bot.
  **Fix:** none required; pin the reviewer App (or the self-review workflow) if
  you want the existing sticky adopted.

- Enterprise audit events are no longer written to `.mergecraft/audit.jsonl`
  inside the workspace by default. **Fix:** set `MERGECRAFT_AUDIT_ROOT`, or read
  from the new default location.

- Every exit under `src/mergecraft/cli/` now routes through named constants and
  usage errors exit `2`. **Fix:** scripts that branched on exit code `1` for
  generic CLI failures must follow the new table — most former `1` paths now
  exit `30`; see [`docs/EXIT-CODES.md`](docs/EXIT-CODES.md).

### Known limitations

- Evaluation in this release is structural replay only, not live detection, and
  no human-adjudicated, calibrated or benchmarked result ships in it.

Full long-form history, including the entries condensed or omitted here:
[GitHub releases](https://github.com/alexhawat/mergeCraft/releases).

### Added

- Code-measured LLM review generation time in every posted review record and CLI JSON/text output (`⏱ LLM review time: …`), including per-reviewer breakdown when multiple reviewers run (#983).

- `mergecraft agent assign-model` on the committed roster registers missing models, auto-wires harness providers into `mergecraft.yml`, and updates `with.model` for p0 assignments.

- Human golden-batch manifests declare their own batch id and case list, so a later batch can be reviewed without a code change; the first batch's nine case ids stay pinned as a frozen fixture.

- Behaviour-verification reports record which driver produced them — `cdp`, `stub`, or unset when not recorded — so a report says whether its page came from a real browser or the non-browser fallback.

- `docs/opencode.md` documents the integration: engine selection, commands, subagents, V2 MCP wiring, JEV scope, and Logfire tracing.

- `mergecraft verify-behavior` can reproduce a bug or check a running app and write a versioned report under `.mergecraft/artifacts/`.

- A versioned behaviour-verification report (`schema_version` 1.0.0) records what was observed, which criteria passed, and what blocked the run — without turning those results into code findings (#61)

- Reviews can ingest declared coverage receipts and report change-risk scores on the functions the PR actually touched, advisory by default (#714)

- Opt-in Jev / System One client (`jev.enabled`, default off) with cost accounting, a kill-switch, and GenAI spans; a missing TypeSafe key records a skip and does not fail the review (#728)

- Parallel shadow judge grades review findings and prose against their cited evidence without replacing the reviewer (#728)

- `mergecraft review --tracing-content` and Action `tracing-content` set the capture level without editing YAML

- Multiple reviewer-role bindings run on one PR; findings merge by path/body/line and produce exactly one verdict with strictest severity winning

- `mergecraft workflow sync` keeps `.github/workflows/mergecraft.yml` auth wiring aligned with roster models; unwired providers fail at CLI write time and at run start

- First `mergecraft provider auth` after `init` seeds `agents.reviewer` p0 so review works with no third command

- `docs/agent-roster.md` — operator guide for slots, named agents, local scope, multi-reviewer verdict rules, and the run-start trust snapshot

- `establish_review_scope` — evidence-backed second route into review scope when a materialized diff already describes the PR head

- Read-only git MCP verbs (`show-ref`, `for-each-ref`, `ls-remote`, `config --get`) and `checkout_pr` parameter aliases (`pr_number`, `issue_number`)

- Agent stream logs render human-readable lines instead of dumping raw provider NDJSON.

- `Finding.scope` (`change` | `run`, default `change`) and `FindingSource` `"trajectory"` so trajectory auditor rows are attributed as process evidence, not PR defects

- Job step summary (`GITHUB_STEP_SUMMARY`) written from `_publish` with outcome, pre-merge rows, and findings — capped at GitHub's 1 MiB with the header intact

- Evidence packet persisted to a workflow artifact on every review rung (`if: always`, 30-day retention) so the packet survives runner teardown

- `MERGECRAFT_ACTION_SHA` workflow variable — one pin definition shared by all three review rungs, with `make action-pin-check` enforcing staleness and rung parity (#532)

- Action image digest pin gate (`action-image-digest-check`) and halved `wait-for-ci` poll cadence (20s → 10s, #528)

- `mergecraft tracing logfire wire-workflow --region us|eu` writes `MERGECRAFT_TRACING_REGION` into the wired step's `env:`.

- `mergecraft provider disable <label>` clears a provider's credentials so GitHub CI stops using it, without hand-editing secrets or workflow YAML.

- `mergecraft provider enable <label>` names the authenticate half of that toggle; it delegates to the existing `provider auth` flow (#520)

- Offline public MCP tool-selection eval corpus under ``evals/mcp-public/`` with fixture prompts and deterministic scorer ``mergecraft.evals.mcp_public`` (no live LLM in ``make test``)

- `make action-pin-check` also measures the pin against the default branch's own tip, not just against the other branch's pin.

- `make action-pin-check` guards the self-review Action pin against drift.

- Open-PR finding ledger in the sticky progress comment — `mergecraft findings ledger --pr N` inspects inline, deferred, withdrawn, and unpublished fingerprints without filing GitHub issues

- Optional recall pass (`review.recallPass`, default off) dispatches `mergecraft-recall` after aggregation; novel findings always publish in the deferred lane

- Optional round-aware budgets (`review.roundBudgets`) scale token, cost, tool-call, and subagent ceilings by review round; defaults stay flat until opted in

- Lens execution recording on `ToolState`, review metadata, and merge-evidence packets; findings may carry optional `lens` attribution

- Collateral lists on `Critical` and `Major` findings name callers, tests, and other files that must move with the fix; inline comments render them under **Also update:**

- `make lint` checks that jobs calling local reusable workflows grant at least the permissions the callee declares, catching ``startup_failure`` permission mismatches at authoring time (#425)

- Consumer glossary (`docs/glossary.md`) — plain-language definitions for trust tier, typed findings, blast radius, and related landing-page terms; manifest row and `llms.txt` entry.

- Runnable CLI example trees under `examples/cli/` (local diff, branch range, patch file, and `--agent` JSONL) with `make cli-examples` / `cli-examples-check` and `docs/cli-examples.md` tour page

- Agent-loop reference workflow (`docs/agent-loop.md`) for `mergecraft review --agent` (#383)

- CLI and GitHub Action runs now enter one review engine over one immutable snapshot (#380)

- `mergecraft explain`, `ask`, and `replay` plus `run inspect` / `run diff` print output-only change, line Q&A, and stored-run views (#377)

- `mergecraft review --agent` negotiates protocol version against CLI JSON `schema_version` (both fields kept, aliased), reports retryable mismatches, and names token/cost/tool-call budgets (#379)

- `mergecraft review --agent` streams the first finding before the verdict; `--use-cache` and `--resume` reuse a local result cache; cancelling a review cleans up child processes (#378)

- `llms-full.txt` generated concatenation plus docs pin/link gate (`make llms-check`, folded into `make docs-check`).

- Added: generated CLI and Action reference pages (`docs/cli.md`, `docs/action-reference.md`) plus a docs manifest; `make docs-check` replaces landing-README table splices.

- Review specialists now report unique useful findings plus latency, cost, precision, and recall (#370)

- `.mergecraft/config.yaml` now carries a `schema_version`; unversioned files migrate on load, unknown versions fail closed, and deprecated keys warn before a breaking removal (#368)

- `mergecraft doctor --supply-chain` verifies lockfile reproducibility, bundled agent-CLI provenance, and analyzer version pins; every run manifest now records runtime and tool versions (#366)

- `mergecraft requirements inspect` and `explain` map ticket and local-spec text to requirement states without writing the reviewed tree; policy can require that evidence before a review passes (#352)

- `mergecraft describe` prints an output-only PR title, summary, walkthrough, risk, labels, TODOs, effort band, split advice, and similar-change notes (#351)

- `mergecraft capabilities` prints the review-only capability manifest (modes Review, IncrementalReview, Plan; identify / investigate / verify / explain / prioritize / suggest) (#350)

- Python 3.11 floor ADR (#343, option A): `docs/dev/python-version-floor.md` records parenthesize-now / binary-later.

- `osv-scanner` detect globs now include `uv.lock`, so repos using uv's lock file trigger vulnerability scanning without pip-audit (#309)

- docs: `flake8` and `pylint` catalog entries note they are legacy opt-in; enabled via config override only (#309)

- Catalog manifests for `knip` (JS/TS unused exports/dependencies, `scope: repo`, `category: quality`) and `vulture` (Python dead code, `scope: repo`, `category: quality`) (#337)

- `detekt` flipped to `default_enabled: auto`; activates on any `*.kt` or `*.kts` change, or when `detekt.yml` is detected — provides the default Kotlin lint path (#317)

- `sqlfluff` flipped to `default_enabled: auto`; activates on any `*.sql` change or `.sqlfluff` config presence — skips silently when no SQL dialect is declared (#319)

- `stylelint` flipped to `default_enabled: auto`; activates on any `*.css`/`*.scss` change or `stylelint.config.js`/`.stylelintrc.json` presence — provides the default CSS lint path (#320)

- `htmlhint` flipped to `default_enabled: auto`; activates on any `*.html` change or `.htmlhintrc` presence — provides the default HTML lint path (#321)

- `checkmake` flipped to `default_enabled: auto`; activates on any `Makefile`, `makefile`, or `*.mk` change — provides the default Make lint path (#325)

- `markdownlint` flipped to `default_enabled: auto`; activates on any `*.md` change or `.markdownlint.json`/`.markdownlint.yaml` presence — provides the default Markdown lint path (#326)

- `luacheck` flipped to `default_enabled: auto`; activates on any `*.lua` change or `.luacheckrc` presence — provides the default Lua lint path (#328)

- `fortitude` flipped to `default_enabled: auto`; activates on Fortran files (`*.f90`, `*.f95`, `*.`, `*.f03`, `*.f`, `*.for`) or `.fortitude.toml` — provides the default Fortran lint path (#329)

- `regal` flipped to `default_enabled: auto`; activates on any `*.rego` change — provides the default Rego/OPA policy lint path (#330)

- `psscriptanalyzer` flipped to `default_enabled: auto`, adds `*.psd1` detect glob, and sets `supports_fix: true` — provides the default PowerShell lint and auto-fix path (#331)

- `blinter` flipped to `default_enabled: auto`; activates on `*.bat`/`*.cmd` changes — provides the default Windows Batch lint path (#332)

- `smarty-lint` flipped to `default_enabled: auto`; `ANALYZERS.md` notes that `*.tpl` is ambiguous (Go templates, Terraform) — enable only when `.smarty-lint.json` confirms Smarty intent (#334)

- `ember-template-lint` flipped to `default_enabled: auto`, sets `supports_fix: true`; gates on `ember-cli-build.js` or `ember-source` in `package.json` — bare `*.hbs` files do not trigger it (#335)

- `phpcs` and `phpmd` remain `default_enabled: false`; catalog entries note they are legacy opt-in — `phpstan` (auto) is the default PHP signal (#316)

- `brakeman` flipped to `default_enabled: auto` with tight Rails detection — only activates on Rails marker files (`config/application.rb`, `config/routes.rb`), never on plain Ruby repos (#313)

- New catalog manifest for `bundler-audit` (Ruby gem vulnerability audit, `category: vuln`, `scope: repo`, detects on `Gemfile.lock`) (#313)

- `scripts/check_type_ignores.py` fails when a `type: ignore` or `cast(` in allowed `src/mergecraft/` lacks a one-line reason (#275); wired into `make lint`

- `scripts/check_xpass.py` fails when unexpected pytest xpasses remain on the allowed test tree (#276)

- xpass ratchet now runs as a `pytest_sessionfinish` conftest hook inside the coverage-gate pytest session — no standalone log file or extra CI step (#276)

- docs: README requirements and `docs/distribution.md` Marketplace copy state that mergeCraft 0.1.0 is GitHub-only; GitLab support is planned via the `ScmProvider` abstraction (#279)

- Added: a test-only provider-harness fixture schema and strict matcher (`tests/support/provider_harness`) so deterministic review tests can name the exact provider interaction they expect.

- Added: provider-harness recording workflow and operator docs (`docs/dev/provider-harness.md`); opt-in sanitized capture under.

- Repository context engine indexes per-file symbols (tree-sitter with generic fallback), provenance citations, and trust-gated instruction/skill discovery under `mergecraft.context`

- Call graph, change graph (changed symbol → dependents → tests → contracts), and `mergecraft context inspect` for provenance-backed context retrieval

- `mergecraft policy lint|test|explain` — validate policy rules, run should-trigger/should-not fixtures, and list effective rules with source layers

- Per-run budgets, bounded external-operation timeouts, and honest large-diff degradation (`RunBounds`, scope reduction reports, downgraded outcomes) for offline and Action reviews

- precision corpus gate (`evaluate_dg1_precision_corpus`) replays the corpus and compares confirmed precision against the pre-DG1 baseline

- `mergecraft mcp serve` and `mergecraft mcp list` expose the reviewer's MCP tool surface to external clients without widening trust tier or tool-class policy

- Named review profiles (`--profile fast|deep|security`) bundle model chain, analyzer focus, and run budgets; explicit CLI flags still win

- `mergecraft cache info|clear|prune` inspect and maintain the byte-bounded on-disk run cache

- `mergecraft doctor` diagnoses git, provider credentials, analyzer detection, auth, config, and MCP port availability without printing secrets

- `mergecraft config show|explain|validate` generalizes precedence inspection beyond tracing; local private-repo reviews ship no remote telemetry by default

- `mergecraft plan` previews model chain, toolset, analyzer detection, and token estimate without provider calls

- Run manifest fingerprints (model/CLI versions plus prompt, config, and policy hashes) for reproducible offline reviews

- `mergecraft review` machine contract: distinct process exit codes per `RunOutcome`, `--format text|json|jsonl|sarif`, and `--agent` JSONL streaming with an explicit `protocol_version`

- Added tracer baseline attributes (`mergecraft.run_id`, `mergecraft.version`, `mergecraft.trust_tier`, VCS and CI fields) merged into spans at close time, with explicit attributes taking precedence

- Added review-context env propagation into spawned agent CLI subprocesses, so subagent runs join the parent review's trace identity

- Added richer tool-call tracing: `gen_ai.tool.call.id` correlating request and response, per-call duration, and an MCP-vs-native origin distinction

- Added `mergecraft eval gate` — a release regression gate comparing a candidate result set against baseline with a declared tolerance band, wired as a blocking job in the release workflow

- Added agent registry binding model, prompt, toolset and budget per role with `mergecraft agents list|show|set` and `make agents-check`

- Added registry-driven harness render for Claude, OpenCode, Codex, Gemini, and Cursor with per-agent models and declared Codex degradation in run metadata

- Added typed specialist handoff and model-diversity policy for verification.

- Added change classifier and risk-based lens routing with recorded per-lens reasons in Review mode

- Promoted 20 themed review lenses from Review prose into registry entries with `mergecraft lens list|show|test`

- Added pluggable orchestrator with declarative pipeline file, trust gate for untrusted sources, and `mergecraft pipeline lint|show|explain`

- Added declared decision nodes for hybrid orchestration — typed triviality, lens selection, and finding disposition seams with pipeline-owned control flow

- Added: optional `harness` setting (`opencode` / `codex` / `claude` / `gemini` / `cursor`) to select the agent runtime independently of provider/model.

- Added: terminal-verdict protocol shadow mode (`gates.terminal_verdict`, default `shadow`) with a closed `VerdictDiagnostic` vocabulary; enforce still applies the fail-closed missing-verdict branch

- Added: `submit_review_verdict` — a typed MCP operation that records a review's terminal verdict (`approve` / `request_changes`), summary and structured findings.

- Published Python distributions are installed outside the checkout and carry build provenance before upload

- `pre-commit` blocks newly added large files and private keys, and scans staged changes for secrets with `gitleaks`

- `make test-durations` refreshes the committed `.test_durations` that least-duration sharding balances by

### Changed

- Agent entries with `dispatch: ensemble` or `shadow` are refused as not implemented instead of being accepted and ignored.

- `mergecraft policy` help and enforcement docs state that a review run does not enforce policy rules.

- Recorded Jev transports and the canary assertion moved out of the runtime package into the test suite.

- A prepared release branch keeps `server.json`'s advertised package version in step with `pyproject.toml`, so the branch no longer fails its own `mcp-server-json-check` drift gate.

- The local `.env` file and the tracing environment layer are read through one typed model each, so a variable's exact name and type live in one place and a new environment read has a defined home.

- The Gemini and Codex harness deny lists name the `push_branch` tool the way each CLI documents it, matching the spelling the other harnesses already used.

- Finding matching against a baseline maximises the number of matched issues, so recall no longer changes when baseline issues are reordered; the scorer version is now `1.1.0`.

- `mergecraft verify-behavior` now drives a real Chrome over the DevTools Protocol and scores each acceptance criterion and reproduction claim through Jev, instead of refusing every run.

- `mergecraft jev enable|disable|status|set` configures the Jev advisory screening gate.

- Order-dependent test coupling now surfaces on a scheduled, non-blocking unit-suite run whose seed is the per-run `github.run_id`, so a pinned seed no longer hides it.

- Bare CLI command names open a TTY interactive session.

- A second gate policy (prompt 2.0.0) records through the existing recorder.

- Production false positives and human dismissals can be ingested into the eval bank as versioned cases, each carrying explicit provenance.

- Consumer setup guidance now lists every file produced by `mergecraft init` that may be committed: the config, learnings file, workflow, and added `.gitignore` lines.

- CLI `--json` payloads carry their own schema version, decoupled from the review snapshot's. Both stay `1.0.0`, so no payload changes; the two can now be bumped independently (#777).

- `mergecraft jev enable` now requests `TYPESAFE_API_KEY` when it is not already set and writes it to `.env`.

- Review records, sticky progress comments, and the Actions step summary now show input and output token counts separately instead of one combined total (#801)

- `make test` no longer runs the nine branch-walking `test_cov_*` suites: they carry a new `coverage` marker and the `make test` selector is now `-m "not integration and not coverage"`.

- The coverage/mutation CI gate's `enforce` mode is now exercised under test — both `shadow` and `enforce`, asserting the gate action and `reaches`.

- The action-pin bump workflow no longer advertises a push it cannot perform.

- PR #742 drops Playwright as the behaviour-verification driver.

- `mergecraft verify-behavior` fails closed when the browser-use stack is unavailable, even with `--artifacts-dir` / `--input`; `--allow-stub` is the only stub opt-in (#61, #752)

- `verify_behavior.enabled: false` skips the run (kill switch); default remains enabled so invoking the CLI still runs on a trusted checkout (#61)

- `verify_candidate` verifies the commit that introduced an image digest rather than whichever commit the candidate range happens to end at.

- `trust.agentSandbox` ladder (`never` / `merged-only` / `dispatch` / `same-repo`) with `mergecraft trust show` and `mergecraft trust set-agent-sandbox` (#553)

- `docs/trust-policy.md` documents the sandbox override ladder, fork floor, and residual risks

- Action `logfire-token` exports to `MERGECRAFT_LOGFIRE_TOKEN` before the Logfire sink initialises (#551)

- Actions-visible warning when tracing targets Logfire but no token resolves (#551) #### Fixed

- Self-review on PRs that edit `.mergecraft/config.yaml` publishes again after the publication guard re-baselines the config hash post-`checkout_pr` (#584)

- Nous and custom gateway providers are detected when only `MERGECRAFT_CUSTOM_PROVIDER_API_KEY` is set (#552)

- Bubblewrap namespace failures surface once as a non-blocking run observation instead of inflating the packet gate with repeated Major findings (#553)

- Entropy redaction no longer strips proven benign analyzer shapes — sweep evidence at `docs/dev/15-w6-entropy-sweep-report.json` (#537) #### Changed

- #553 boundary amended from the `pull_request_target` event to fork heads — same-repo `pull_request_target` may grant the override at `same-repo` tier

- Claude backstop no longer runs when an earlier rung succeeds or posts a verdict including `neutral` — only retryable rung failures without a verdict trigger Claude (#600) #### Changed

- Same-repo `pull_request_target` self-review runs trusted-tier analyzers when `trust.selfReview` is `analyzers` — execution trust without widening approval authority

- Declared CI SARIF artifacts are downloaded and recorded when `wait-for-ci` reaches `state=complete` (green or red).

- Action log phases (setup, model chain, agent dispatch, publish) emit collapsible `::group::` blocks in GitHub Actions logs #### Added

- Dogfood config sets `trust.agentSandbox: same-repo` so Codex `danger-full-access` is honoured on same-repo review runs (#553)

- CI SARIF ingest covers actionlint, zizmor, semgrep, and trufflehog alongside ruff, mypy, and bandit — matching `ci.yml` uploads and `ciEvidence.sarifArtifacts` (#464)

- TruffleHog CI evidence converts JSONL to SARIF so a clean scan uploads a valid empty-results document with tool metadata, not a blank file

- Hardened consumer template forwards wait-for-ci outputs and grants `actions: read` for ciEvidence SARIF ingest

- `evals/README.md` Harbor install pin is `v0.1.0a1`, and live detection is documented as `mergecraft review` (Harbor still calls the hidden `diff-review` alias)

- AGENTS.md and the consumer skill match the default workflow triggers

- The self-review Action pin on all three review rungs moves to `93a7897c`, pin 5 — GitHub Action Logfire honors `MERGECRAFT_TRACING_REGION` (#607)

- Self-review Codex fallback uses `openai/gpt-terra` (GPT 5.6 Terra) instead of `openai/gpt-codex`

- Dogfood `trust.selfReview` / `trust.agentSandbox` knobs apply after merge to the default branch — `pull_request_target` reads the base config snapshot, not the PR head

- `runBounds.tokenBudget` is the soft target; `tokenBudgetTolerance` (default `0.10`) sets the hard ceiling — set tolerance `0` to restore strict enforcement

- Run record and job step summary token lines name target, ceiling, over-target status, and per-phase attribution when phases are recorded

- Policy enforcement modes score a rule's blocking intent from the finding's gate-facing severity, so ``contributes_blocker`` is read off it rather than computed beside it.

- Render path: skip short-id assignment for non-hex fingerprints instead of aborting review output; export and explain paths stay strict (#493)

- Cheat-signature lint: narrow ``getattr_tautology`` to ``object`` targets so legitimate missing-attribute fallback asserts are not flagged; severity stays ``error`` (#501)

- Coverage ratchet: merge-base lookup failures and lowered-floor comparison failures are mutually exclusive, so honesty tests can assert which guard fired (#503)

- Coverage ratchet: document that the merge-base lowering guard is PR-only on ``push`` / ``workflow_dispatch``; absolute ``fail_under`` checks still run on all events (#506)

- Coverage ratchet: pin ``_default_base_branch`` resolution order (``GITHUB_BASE_REF`` → ``GITHUB_REF`` branch → ``pre-0.0.1``) without requiring a git remote (#507)

- **Breaking:** enterprise audit events are no longer written to ``.mergecraft/audit.jsonl`` inside the workspace by default; set ``MERGECRAFT_AUDIT_ROOT`` or read from the new default location

- Analyzer and trace redactors now emit the shared ``<redacted>`` placeholder from ``mergecraft.redaction_sentinel`` instead of the legacy ``[REDACTED]`` analyzer spelling

- Overflow agent findings now append to a server-written `### 🗂 Deferred findings` section with full finding text (non-blocking); analyzer overflow remains in `### 🔧 Mechanical findings`

- `review.verificationBudget` (default 24; `0` = no cap) caps verifier dispatches independently of `analyzers.inlineBudget`

- Harbor `MergecraftReviewAgent` resolves the default `uv tool install` ref lazily in `install` via `action_pin_minimal` instead of calling it at module import (#403)

- Landing README promoted from `readme_test.md` draft: agent-first layout, glossary links, auth table with recommended models, CLI how-it-works section, and `v0.1.0a1` Action pin (RV6)

- `mergecraft init` scaffolds a consumer-ready workflow (`alexhawat/mergeCraft@v0.1.0a1`, `pull_request` trigger, `models:` list) matching `examples/config.yaml` and Example 1 (RV6)

- ``probe_capabilities`` is ``lru_cache``-backed; ``reset_detection_cache`` clears the probe cache for xdist isolation

- ``detect_sandbox_method`` and ``network_namespace_available`` delegate to the cached capability probe with one unified privilege ladder

- Eval methodology: blocker precision is `None` (unpublished) when a run reports no blockers, and severity accuracy is `None` when there are no locality matches — never a vacuous 1.0

- Landing README redesigned as a REACH-style product page (outline B): problem/solution cards, architecture hero, numbered install, and jump-nav.

- `mergecraft review --help` now states that no flags are required and includes full example commands for local worktrees, GitHub branches, and present or past PRs

- Stale pytest `xfail(strict=False)` markers that were already passing are now real tests; remaining allowed-tree xfails are strict (#276)

- Changed: `gates.terminal_verdict` now defaults to `enforce`; missing terminal verdict reports `inconclusive`. Operators can still set `shadow`

- Changed: `create_pull_request_review` now records through the same validator as `submit_review_verdict`; GitHub posting is an internal publisher, not an agent tool

- The PR integration job runs keyless hermetic integration tests instead of passing on a check that a helper script exists, so a green run means tests executed

- An E2E live slice with no model configured reports `unavailable` in a warning and the step summary instead of a green `skipped`; a configured-but-broken slice still fails

- Live-provider tests report the HTTP status before parsing a response body, and never echo the credential or the request URL; the Nous leg posts the documented default model

- CodeQL results upload to code scanning on the events whose token can write `security-events`, and an analysis failure fails the job; fork and Dependabot pull requests analyse without uploading

- `make workflow-lint` no longer reports success on a host where it could not lint: it fails and says lint is unavailable

- `make docker-build` tags the image with a lowercase repository name, so the target can succeed

- Every runtime dependency is an exact pin, every third-party import in the package is declared, and the declarations nothing imports are gone

### Removed

- The MCP server no longer mounts a webhook endpoint; a signed delivery was verified but processed nothing, and its replay window could never fire.

- Provider circuit-breaker, health, budget and routing-eval helpers that no review path called are removed.

- Four context-retrieval modules no review path imported are removed.

- The unused `get-installation-token/main.py` script; the `get-installation-token` composite Action is unchanged

### Fixed

- The OpenCode harness hands its isolated `XDG_DATA_HOME` tree to the unprivileged agent user before `setpriv` drops privileges.

- An offline review called as a library without a findings file now asks the model for structured findings, as the CLI always does.

- A review whose agent calls `run_analyzers` on a host without a sandbox no longer fails closed with "checkout integrity failure: tree changed during read-only review".

- The Action images ship OpenCode 2.x (`@opencode/cli` 2.0.29) for every model routed through the OpenCode harness (Nous, OpenCode Zen and Go, MiniMax, TokenHub, custom providers).

- The hardened example workflow's approval gate now receives only the review verdict, not the whole evidence packet.

- The Codex reviewer now runs in the repository it reviews. An offline review started from another directory failed at once, because Codex refuses to run outside a git repository.

- The self-review passes each review step's evidence packet to later steps as a file.

- Both Action images replace the brace-expansion and undici copies bundled inside npm with their patched releases, pinned by checksum.

- A self-review re-run on a job token now picks up the earlier run's checkpoint and progress comment.

- `doctor`, `config show` / `config explain` and the config loader now agree on which files contribute.

- `doctor` fails before printing anything when its rendered output would contain a credential value, naming the environment key and never the value.

- Logfire workflow wiring accepts the lowercase `alexhawat/mergecraft@<ref>` spelling the docs print, while still refusing similarly-prefixed forks and an empty ref.

- `watch` and the review comment's run link honour `GITHUB_API_URL` / `GITHUB_SERVER_URL` for GitHub Enterprise hosts.

- The unused hosted-plan residue is gone: the two `AccountPlan` vocabularies, the context `plan` field and the `proxyModel` producers and consumers were removed, none of which had a reader.

- A Review run that records its verdict now publishes exactly one GitHub review from it, with the recorded findings as inline comments.

- An unknown or missing trust tier is treated as `untrusted` everywhere, including a tool context built without one.

- The recorded prompt version now reflects the rendered prompt the reviewer actually received, so two runs configured with different inline budgets record different versions.

- A configured inline budget of `0` is honoured everywhere: the offline analyzer pre-pass, the pipeline fallback and the rendered prompt now agree, instead of the pre-pass silently using the default.

- The review doctrine states the Python 3.11 install floor, and the `push` input, the compatibility matrix and the review checks describe review-only behaviour — no value grants commit or push.

- Documentation links and glossary anchors resolve on GitHub (the glossary's `{#id}` headings become real anchors), and the operator-facing `MERGECRAFT_*` knobs are documented in `docs/cli.md`.

- CI failures with no evidence of cause are now reported as **unattributed** — blocking, with `introduced_by_pr: unknown` — instead of being cleared as not-this-PR.

- `--allow-stub` permits the stub only when the browser stack is unavailable and logs why, instead of bypassing a reachable browser.

- Every agent CLI driver and the OpenCode server boot no longer hang when a child fills its stderr pipe.

- OpenCode server boot no longer blocks the event loop in a blocking `readline`.

- The Claude and Gemini reviewers can no longer write files, run shell tools or fetch the web.

- Tracing no longer clears a bound data-residency allowlist.

- The sticky progress comment keeps the finding ledger and the learnings delta across the final deterministic-record write, so a later run hydrates every prior record instead of losing it.

- Analyzer findings are attributed to the file that actually caused them again.

- GitHub App runs mint separate least-privilege API, Git, and cross-repository tokens. Cleanup attempts to revoke every internally minted token.

- Coverage gates use native line/branch metrics and accept only complete, fingerprinted shard sets. A single run trace covers setup through publication across Action, offline, and MCP execution.

- Evaluation records round-trip without dropping corpus data and write atomically after validation.

- The keyless shadow job is a fixture replay of two hard-coded packets. It does not read a live review and leaves #737 open.

- A live shadow row records the model on the packet (the slug that ran, else the configured reviewer). When the packet has no model, the row leaves it unset instead of claiming Claude.

- `mergecraft eval ingest --from-dismissals` turns recorded dismissal signals into structural eval cases. A dismissal is stored as `agent-seeded`, not as a human label (#738).

- Resetting the MCP shell sandbox cache tolerates a patched capability probe — it clears the probe cache only when a callable `cache_clear` is present — so test-isolation teardown no longer errors.

- `mergecraft verify-behavior` stays inert on a fork or `pull_request_target` Actions event instead of always skipping the trust gate (#61)

- `mergecraft review --verification-report` does not load a report on an untrusted checkout, including when a workflow treats the workspace as trusted (#61)

- Verify criteria are scored per criterion; reproduce matches page text to repro notes; `--start-command` retries navigate while the app comes up (#61)

- Local `--shell enabled` now refuses when no sandbox backend is available unless `MERGECRAFT_ALLOW_UNSANDBOXED_SHELL=1` is set; on macOS, `sandbox-exec` is the backend when present (#593)

- Tracked public markdown is linted for decision-ledger tokens, -dot citations, and pointers into gitignored plans; Priority 1 docs were rewritten to stand alone (#709)

- `trivy` on Apple Silicon provisions the native ARM64 build so the local coverage gate does not hang under Rosetta

- Action reviews no longer crash at startup with `infra_error` when loading the shared token cap (#741)

- Enabled Jev reviews now keep the shadow-judge record next to the evidence packet after the command finishes, so paid calibration rows are retrievable (#728)

- A TypeSafe connect, DNS, or timeout failure on the shadow judge records a skip and leaves the completed review successful (#728)

- `jev.model` accepts only the pinned `jev-1.13.0` id, so a configured newer version cannot run while audit rows still claim the pin (#728)

- The Action-pin staleness budget counts changes rather than landings.

- A stale self-review Action pin on `main` no longer fails every open pull request.

- The sticky run record lists Action pin (manifest C) next to baked image source (S) so pin-lag (pinning S deploys the previous digest) is visible without reading Action logs (#641)

- Consolidated integration CI retains Python 3.11 and 3.14 coverage after prerelease/main reconciliation; the coverage ratchet runs once on 3.14.

- Bring the GitLab review-support matrix correction from main to the prerelease branch.

- Local base-only reviews retain working-tree changes; remote comparisons deepen bounded shared history and fail explicitly rather than substitute endpoint diffs.

- Installed convergence evaluations include their recall corpus. Example drift checks run in disposable copies and no longer rewrite tracked outputs.

- Redaction preserves closing assignment brackets and ordinary source paths while retaining secret-pattern and high-entropy controls.

- Optional image live checks require an actual terminal review rather than CLI help.

- Self-review App tokens now refresh per provider attempt and revoke after the job.

- Action images use patched, checksum-pinned npm and GitHub CLI tooling and remove unused vulnerable pip bootstrap copies.

- Local review honors configured model chains, explicit/environment precedence, fallback restrictions, and cumulative budgets; a process without a terminal verdict is inconclusive (#592).

- Installed skills use a verified documentation commit containing every linked target and teach canonical, explicitly scoped provider authentication (#589).

- Analyzer isolation reports unsupported macOS accurately and warns when trusted execution lacks isolation.

- Credential broker stream failures now close the connection without inserting a second HTTP response, and client disconnects release upstream responses (#595)

- Brokered Codex runs preserve configured proxy bypass entries and always bypass proxies for the loopback broker, without changing parent proxy settings (#597)

- Removed an obsolete Codex broker auth branch that suppressed the API-key authentication diagnostic; subscription authentication is unchanged (#596)

- Release verification uses compatible GitHub CLI policy flags, validates deployment candidates automatically, and publishes canonical image tags only after signed staging digests verify.

- Release E2E now runs for reusable workflow callers, and image promotion requires verified signatures, source provenance, and SBOM attestations.

- Logfire `llm.call` rows now include the prompt mergeCraft sent and the model output, with a real duration instead of an empty ~2µs span

- Codex, Claude, and Gemini tool-use now shows up as `tool.call` children on the same Logfire trace as the review run

- Authentication quick start uses registry labels (`anthropic`, `openai`, `google`) instead of harness names that `provider auth` rejects (#590)

- GitHub Action Logfire tracing honors `MERGECRAFT_TRACING_REGION`, so an EU write token is no longer posted to the US ingest host (#607)

- Anchor-422 recovery no longer spins on an out-of-range comment index — it demotes all inline comments and posts once (#570)

- The published GitHub review body always matches the terminal submission; probe strings and split publication races no longer land a placeholder review (#572)

- Multi-reviewer findings carry server-stamped `raised_by` attribution on the published review; agents cannot supply the field via `submit_review_verdict` (#574)

- Token spend slightly over `runBounds.tokenBudget` warns and completes instead of failing at the cliff; crossing the hard ceiling still ends the run (#571)

- Base-branch coverage measurement reads that worktree's `.mergecraft/config.yaml` instead of the PR head's — a PR that adds a config key and its schema field no longer fails the base run (#573)

- A refused terminal verdict now reaches the deterministic run record by name.

- Git MCP containment: refuse `--no-index`, confine positional paths, deny credential paths (`.git/config`, askpass tree), and redact git failure text before it becomes a tool result

- Post-run retry loop classifies scope and policy refusals before resuming — deterministic refusals no longer spend a second provider turn

- Single Loguru writer with `enqueue=True` and explicit queue drain — runner logs no longer interleave mid-line from concurrent stdout/stderr writers

- Bubblewrap namespace failures surface `user_namespace_failure_hint` once per run (not gated behind a non-zero Codex exit code)

- `checkov` and `yamllint` catalog rows document linux-amd64 manifest-only provisioning instead of presenting as runtime failures

- Git config MCP: deny `config --list` and credential-bearing keys on `config --get-all` so brokered auth headers cannot leak through enumeration

- `get_commit_info` validates unified diff evidence before establishing review scope; successful `checkout_pr` records scope via `register_review_scope`

- Claude driver: pass ``--verbose`` alongside ``--print --output-format=stream-json``.

- Trajectory auditor classifies tool failures before counting them, so self-corrected schema slips, policy refusals, and environment faults no longer masquerade as ignored errors that block the PR

- Codex fallback routing reads `decision.verdict` from the in-process evidence packet instead of racing the check-runs API

- Pipeline predicate validation no longer rejects repository paths whose names contain substrings such as ``subprocess`` or ``import``; the closed regex is the sole control

- Pipeline severity predicates include ``Trivial`` and rank unknown severities below every taxonomy member instead of treating them as ``Minor``

- ``ReviewEngine.run`` clears the timeout callback on every invocation so a second run with ``on_timeout=None`` does not retain the first run's handler

- Required static checks block approval unless every row is explicitly ``passed`` or ``not_applicable``; ``unavailable``, ``error``, ``timeout``, and unknown statuses no longer satisfy the gate

- Review publication reads repo settings from the run-scope snapshot taken before untrusted execution instead of reloading ``.mergecraft/config.yaml`` from the mutable checkout

- Shipped ``operational_readiness`` policy pack rules now declare the required evidence keys ``enforcement: required`` consults before it treats the rule as satisfied

- Authenticated git operations against GitHub now work at all.

- `actions/checkout` no longer persists its token in the review workflow, the shipped hardened example, its template, or the dogfood artifact.

- ``prep`` lockfile selection prefers ``uv.lock`` over a stray ``requirements.txt``; ``should_run`` threads one ``cwd`` into ``run`` instead of reading ``Path.cwd`` twice

- The Action image now installs the `[tracing]` extra (`uv sync --frozen --no-dev --extra tracing`).

- `mergecraft.yml` now actually passes the tracing inputs it has supported since.

- ``redact_tool_payload`` caps UTF-8 byte length (not Python character count) and keeps a head slice plus a visible truncation marker instead of discarding the whole body

- ``redact_url`` preserves ``http`` vs ``https`` when redacting basic-auth userinfo

- ``tests/tracing/test_redaction_doctests.py`` executes ``mergecraft.tracing.redaction`` doctests

- Webhook signature verification encodes signature operands with UTF-8 surrogateescape before ``compare_digest``, so non-ASCII header bytes are rejected instead of raising ``TypeError``

- The MCP server no longer mounts a webhook endpoint: a signed delivery was verified but processed nothing

- `validate_http_url` rejects whitespace and control characters anywhere in a provider URL, not just at the ends.

- `mergecraft workflow` resolves a relative `--workflow` against `--cwd` on every subcommand.

- The consumer workflow file is replaced atomically by `mergecraft workflow`, matching the config writer. A crash mid-write used to leave it truncated

- `provider migrate` validates a migrated `NOUS_BASE_URL` through `validate_http_url` like every other URL entry point, instead of storing it unchecked

- `.mergecraft/config.yaml` is replaced atomically (temporary file plus rename, preserving permissions) by every CLI writer.

- `mergecraft workflow provider add --apply` writes the registry config only after the workflow file lands, and rolls the workflow back if that config write then fails.

- `mergecraft workflow provider add --url` on an already-registered provider now applies the validated endpoint to the row that is wired and persisted.

- Indexed registry credentials survive the legacy credential re-injection in `build_agent_env`.

- `list_check_runs` omits `check_runs` when the listing is truncated, instead of returning a partial catalog with `total_count`.

- Check-suite log fetch skips with a distinct unavailable payload when no GitHub client is bound, instead of looking like “no failed runs”

- Catalog-check rejects all-zero `sha256` provenance pins (placeholders that made `provision_managed_binary` treat a trailing-slash URL as a directory and fail with `Is a directory`).

- A transient Nous HTTP 404 (including a false billing/credits refusal) now fails over to the next model instead of stopping the run and reporting a missing `set_output` schema failure (#466)

- The approval gate now unions agent findings with analyzer findings, so an agent Critical or Major finding fails ``mergecraft-approval`` and the evidence packet's ``request_changes`` action.

- A clean mypy JSON typecheck no longer fails the SARIF convert step, so the mypy artifact still uploads for review evidence

- Evidence packet `decision.verdict` is a GitHub check conclusion (`success` / `failure` / `neutral`); schema version 1.9.0

- `mergecraft-approval` posts `neutral` when the evidence packet was not assembled, instead of omitting the check

- Custom provider slugs not in the operator registry now fail closed instead of silently routing to OpenCode; the built-in catalog allow-list was narrowed accordingly.

- Repo-native analyzers no longer fall back to an arbitrary PATH binary.

- An explicit `--model` now beats `MERGECRAFT_MODEL`.

- Offline reviews (`--base`/`--head`, `--diff`, `--cwd`) can record a terminal verdict.

- Retryability now has one decision path.

- Codex `error` and `turn.failed` events are no longer discarded.

- Provider quota exhaustion is now classified as retryable for failover.

- `opencode serve` output is now drained for the process lifetime.

- A provider timeout no longer kills the review.

- `mergecraft --version` reported `0.1.0` while the project was at `0.1.0a1`: the number was restated as a literal in `mergecraft/__init__.py` alongside `pyproject.toml` and the two drifted.

- `review --dry-run` skips the analyzer catalog while still materializing the diff and returning the review prompt (#401)

- `load_audit_events` skips malformed JSONL lines and non-dict payloads instead of raising (#398)

- `route_model` routes security specialist at `critical` risk to the same capable model as `high` instead of Haiku (#394)

- Checkout and packaged `defaults.yaml` copies drifted after README v2; `make pins-check` gates byte identity (#402, #414)

- Hermes generated skill package lists `GEMINI_API_KEY` and `NOUS_API_KEY` (not `GOOGLE_API_KEY`) in `required_environment_variables`, matching `docs/authentication.md` (#415)

- Coverage ratchet floor raised to 80% after new docs contract tests increased measured line coverage above the prior ceiling

- Transitive `h2` 4.4.0→4.4.1 in `uv.lock` for `pip-audit` (PYSEC-2026-3628)

- `mergecraft init` no longer emits `uses:./` in consumer repos — published Action ref instead (V8/)

- `mergecraft init` scaffold drops comment triggers and unsafe `github.event.comment.body` prompt wiring; defaults to `CLAUDE_CODE_OAUTH_TOKEN` (README Example 1 parity)

- Evidence image uploads, issue comments, and PR label tools work on review-only runs again

- Linked-repo contract breakage is included in ordinary PR checkout, not only `mergecraft xrepo explain`

- Linked-repo checkout reads only operator-granted siblings, and skips a sibling whose HEAD is not the pinned SHA

- Webhook signature verification fails closed without a configured secret

- Untrusted download and clone URLs are SSRF-checked, and binary downloads pin DNS to the validated addresses

- `bandit` now uses built-in `--format json` instead of the optional SARIF extra, so auto-enabled Python security coverage still runs on plain Bandit

- `bundler-audit` now runs the gem CLI (`bundler-audit check --format json`) instead of `bundle audit`, so Ruby lockfile audits actually execute

- `tflint` no longer passes changed `.tf` files as positional args (invalid since TFLint 0.47); it lints the working directory and the pipeline still scopes findings to the diff

- `bundler-audit`, `cargo-audit`, and `cargo-deny` findings no longer fake a line-1 GitHub anchor when the tool did not report a line; crate/gem coordinates stay in the message

- `clippy` now runs as `cargo clippy --message-format=json` (package/workspace) instead of passing PR paths as cargo args, so auto-enabled Clippy keeps rustc JSON findings

- A successful analyzer with empty stdout (for example a clean `tsc --noEmit`) is treated as passed instead of unavailable

- `tsc` project-level diagnostics without a file location (for example `error TS18003`) now surface as body-only findings instead of a silent pass

- `tsc` help text and other unmatched nonempty stdout now fail closed instead of counting as a clean pass

- Project-level `tsc` findings survive diff scoping when the PR only changes `.ts` / `.tsx` files

- `brakeman`: command changed from `-o brakeman.sarif` (writes to file) to `-o -` (stdout) so the SARIF output is captured by the adapter; `parser: sarif` is unchanged (Thermos Finding 1, #338)

- MCP HTTP server now issues a separate bearer token for the orchestrator ``/mcp`` route; reviewer/verifier harnesses keep ``ToolContext.mcp_auth_token`` for their role endpoints (#349)

- OpenCode HTTP ``llm.call`` usage attrs omit unset counters instead of zero-filling ``gen_ai.usage.*`` when the session response reports output tokens only (#297)

- `agents/claude`: `write_mcp_config` wrote a single MCP server entry pointing to `/mcp/reviewer` (derived from the orchestrator's `current_agent_id` at `_run` start).

- `mcp/git`: corrected `commit_changes` tool description — it performs a local commit only and does not push to the remote or produce a GitHub-verified commit (#259)

- `mcp/git`: `--namespace` is now refused outright rather than forwarded.

- Fixed eval corpus run directories splitting on slashes in model slugs (e.g. `openrouter/openai/gpt-5`) — run ids are sanitized to a single flat component (#219)

- Fixed live corpus reviews running in an empty scratch directory — the case's repo context is materialized before the review (#220)

- Benchmark result sets now record full version pins and a reproducibility digest, so same-commit runs are comparable (#140)

- Two ensemble models that both report no findings no longer escalate to a judge (#238)

- Reviews of Python repositories with `shell: disabled` no longer fail closed after a completed review just because dependency installation was skipped as a security policy

- Fixed: model-chain fallback now advances when the provider succeeds without a terminal verdict; a valid `request_changes` is a usable result and does not trigger fallback

- Fixed: explicit `harness:` now selects the runtime agent, not only span labels

- Fixed: a previously recorded `approve` is re-validated before GitHub publish, so a later confirmed blocker cannot ship an `APPROVE` review

- Fixed: body-only `create_pull_request_review` with `approved: false` no longer posts a GitHub `APPROVE`

- Fixed: `create_pull_request_review` now requires established review scope in Review modes, matching `submit_review_verdict`

- Fixed: terminal-verdict shadow mode now records a predicted outcome beside the legacy result on the live finalize path

- Fixed: a body-only COMMENT is no longer recorded as `request_changes`, and body-only `request_changes` is rejected unless it has real findings

- Fixed: publication must match the recorded terminal verdict and is re-validated before sending `APPROVE`

- Fixed: IncrementalReview `report_progress` no longer advances the model chain

- Fixed: Review completion via `create_pull_request_review` now records a terminal verdict, and IncrementalReview may complete via `report_progress` without mapping to `inconclusive`

- Fixed: verifier confirms persist outside replaceable analyzer run state, including agent-authored findings

- Fixed: a verifier `confirm` now persists the finding fingerprint so `approve` over a confirmed blocker is rejected on the live tool path, not only in unit tests that seed `verified_ids`

- Fixed: a stored `approve` is re-validated at finalize against current evidence, so a later failed required gate or verifier confirm cannot leave the run `passed`

- Fixed: a provider success without a usable terminal verdict now advances the model chain when fallback is allowed, instead of accepting the first process-successful result

- Fixed: a later `run_static_checks` call that matches no gates no longer wipes a prior failed row, so `approve` still fails closed

- Fixed: `approve` is now rejected on the live path when `run_static_checks` recorded a failed required gate; previously the validator only saw those rows in unit tests

- Fixed: a review run that completes without submitting a terminal verdict now reports `inconclusive` (a `neutral` check conclusion) instead of `passed`.

- The checkout tool refuses a pull request number other than the one the run was bound to, and refuses a fork pull request on a run trusted for execution or authority.

- The `MERGECRAFT_DISABLE_SECURITY_INSTRUCTIONS` environment switch is removed; the security paragraph is always in the system prompt.

- Inside GitHub Actions the CLI no longer loads a `.env` from the checked-out workspace at startup; set `MERGECRAFT_ENV` to load an explicit file. Local (non-Actions) runs are unchanged.

- Linked-repo grants now match an exact lowercase `owner/name`; a bare name no longer authorizes a same-named repository, and two manifest entries sharing a name are both refused.

- Harbor's agent wrapper invokes `mergecraft review` instead of the deprecated `diff-review` alias.

- The sandbox write/network test and the symlink-target chown test run in the privileged lanes built for them, and fail rather than skip inside those lanes

- The keyless provider-catalog smoke no longer hides behind a live gate and runs in the unit suite

- Both in-image test scripts pin the same `pytest` and `pytest-asyncio` as the project they test

### Security

- The Claude reviewer can no longer read the run's credential material.

- The review job declares `actions: read`, and no review rung falls back to the shared `github-actions[bot]` login when no reviewer App is configured.

- Untrusted static checks run inside the sandbox against a disposable copy-on-write view of the checkout.

- Local log sinks are scanned for credentials after the run.

- Transitive `soupsieve` 2.8.4→2.9.2 in `uv.lock` for `pip-audit` (CVE-2026-85999, CVE-2026-86000) (#728)

- Fork-controlled `.mergecraft/config.yaml` can no longer lift the untrusted tracing-content cap; export of prompt bodies on fork PRs requires the Action input, env, or trusted base settings

- MCP HTTP startup no longer treats a TCP connect probe as proof of identity; server-thread failures propagate and ``GET /health`` requires a per-run nonce

- Analyzer JSON and JSONL outputs are structurally redacted by key and value before persist, so non-prefixed secrets in trufflehog-style payloads do not reach prompts or ``.mergecraft/analyzer-runs/``

- Entropy-based secret redaction uses a length-relative threshold with benign-shape exclusions for git SHAs, hex runs, and identifiers so legitimate code tokens in logs are not mangled unnecessarily

- OpenCode review sessions deny ``webfetch``, ``external_directory``, and ``edit``; ``read`` is allowlisted to the checkout and evidence scratch instead of ``*``

- Post-run checkout integrity verification via ``security.review_integrity`` hashes the tree before review and fails closed on mutation

- ``setpriv`` argv carries ``--no-new-privs``, ``--inh-caps=-all``, and ``--bounding-set=-all``; fails closed when ``setpriv`` lacks ``--bounding-set`` support

- Root-side ``git`` subprocesses route through ``utils/git_hardening.git_argv`` with pinned safe-config keys; ``make lint`` enforces the route via ``scripts/check_git_argv.py``

- ``prepare_workspace_for_agent`` no longer recursively chowns ``.git``; sandbox shell binds every registered workspace root's ``.git`` read-only

- Linked-repo ``_rev_parse_commit`` rejects leading-dash revs, validates pinned SHA shape, and passes ``--end-of-options`` before the rev

- Sandbox capability probes run real isolation checks instead of gating on ``CI``; untrusted MCP shell refuses unsandboxed spawn unless ``MERGECRAFT_ALLOW_UNSANDBOXED_SHELL=1``

- Skipped untrusted analyzers emit a ``Minor`` finding (``rule_id: analyzers.sandbox-unavailable``) naming missing isolation primitives

- ``sudo-unshare`` shell spawn passes env by name via ``--preserve-env`` with ``env=env`` on ``Popen`` so provider keys never appear in argv

- Namespaced shell spawn hides every ``git`` binary and binds ``.git`` read-only inside ``unshare`` / ``sudo-unshare`` branches; unsandboxed opt-in runs the raw command without host mount soup

- Python ``prep`` installs into ``.mergecraft/prep-scratch/prep-venv`` with a default-deny env allowlist so PR build deps cannot mutate the reviewer's interpreter or inherit provider credentials

- Mutating MCP tools other than review-session verbs (`select_mode`, checkout, review publication) are refused unless a write-capable mode is selected, including before mode selection (#350)

- GitLab webhook `X-Gitlab-Token` is compared as a shared secret, not an HMAC of the body (#361)

- External URL retrieval also blocks decimal, hex, and short IPv4 forms, IPv6-mapped loopback, and DNS that resolves to loopback, link-local, or metadata; DNS failure is fail-closed (#362)

- Dependency and container-image vulnerability gates no longer report a pass without running a scanner (#362)

- Untrusted PR trees no longer receive a `shell` tool when PID-namespace isolation is unavailable (#287)

- Untrusted PR trees no longer run package install lifecycle scripts in the Action process when `shell` is the default `restricted` (#284)

- `mcp/git`: the glued single-token spelling (`-ckey=value`) is refused alongside the spaced and inline forms, so the alias-execution block no longer depends on how the flag was written.

- `mcp/git`: `git diff --output=<path>` wrote an arbitrary file through a read-only tool — the subcommand allowlist constrains the verb, not the flags the verb accepts.

- `mcp/git`: `-C`, `--git-dir`, and `--work-tree` are now confined to the resolved primary repo root; any path outside raises `ValueError` with the offending path in the message (#257)

- Linked-repo reads are grant-gated: a run can only load repos declared in its authorized set; linked-repo and ticket text render through the fence as untrusted data

- CLI offline reviews now derive a trust tier from review-source provenance; cloned or out-of-root paths review at untrusted tier unless the operator passes an explicit `--trust` override

- Executable repo config (`setupScript`, `prepushScript`, `stopScript`, `staticChecks[].command`) from an untrusted review source is ignored; declarative config still applies

- `build_mcp_app_for_role` with `role="reviewer"` or `role="verifier"` no longer mounts the orchestrator toolset at `/mcp`; only the role-specific path is active (#282)

- The changelog-preview workflow passes no repository secrets to the third-party reusable workflow it calls

- Cleanup and token-revocation failures are logged as warnings naming the step and path — including a residual askpass file — instead of being suppressed.

## [0.1.0] — 2026-08-14

> **Never published.** `0.1.0` was never tagged, has no GitHub release and no
> package upload; its entries are kept here as history. The version above,
> `0.1.0a4`, is the pre-release cut in its place. `0.1.0a1` (`521c0aed`) was an
> Action-only tag — no PyPI upload and no GitHub release; `0.1.0a2` was skipped.
> A consumer upgrading from `v0.1.0a1` should read the **Breaking — action
> required** block above.

Planned initial public release (never published): mergeCraft is a standalone,
BYOK GitHub Action for AI-powered PR review — no proprietary backend, no
account, review runs against your own Claude/Codex/Gemini subscription or API
key.

Full pre-release development history: see
[GitHub releases](https://github.com/alexhawat/mergeCraft/releases).

### Added

- Multi-agent review drivers for Claude Code, Codex, Gemini CLI, Cursor
  Cloud, and OpenCode, each resolving from a subscription login or an API
  key with no proprietary backend in between
- Curated multi-provider catalog (Nous Research/DeepSeek, Tencent TokenHub,
  MiniMax) plus a generic custom OpenAI-compatible gateway, configurable via
  `.mergecraft/config.yaml` or `with:` inputs
- Ordered model chain with automatic fallback: entries missing credentials
  are skipped and retryable provider failures advance to the next entry
- Analyzer catalog covering linters and type-checkers (Ruff, MyPy, Pyright,
  ESLint, Biome, Oxlint), dependency and secret scanning (OSV-Scanner,
  Trivy, TruffleHog), pattern scanning (Semgrep/OpenGrep/ast-grep), contract
  diffing (oasdiff, Squawk, buf), GitHub-native tools (actionlint, zizmor,
  ShellCheck, Hadolint), and a first-party scanner for MCP/skill manifests;
  selection is trust-tier aware (`analyzers: off|auto|full|untrusted-only`)
- Merge Evidence Packet: every run emits a versioned, structured record of
  findings, analyzer checks, the blast-radius lane, and the structural
  decision, exposed as the Action's `evidence_packet` output
- Blast-radius classifier maps changed paths to low/medium/high merge
  lanes, with additive per-category repo overrides
- Structural `mergecraft-approval` status check — a pure function of typed
  findings, run completion, and trust tier, so a crashed or timed-out run
  reports `neutral` rather than silently passing
- Eight trajectory checks read the agent's own mediated tool calls (a file
  edited but never read, a tool error retried with nothing changed, and six
  more) and feed the evidence packet
- File-backed eval bank (`mergecraft eval add|list|replay|promote`) turns
  real review outcomes into regression cases and permanent pytest tests
- Optional tracing: a local JSONL sink plus Logfire/OTLP remote export, a
  full per-run span tree, and a redaction boundary that scrubs secrets
  before any sink sees them (`mergecraft tracing`, `mergecraft auth logfire`)
- `mergecraft findings export|carryover` files GitHub issues for review
  findings a merged PR left unresolved, so they survive past the merge
- Optional GitHub code-scanning upload (SARIF) for analyzer findings
  (`sarif_upload: enabled`)
- Per-run nonce fencing neutralizes prompt-injection attempts in untrusted
  PR titles, bodies, and comments before they reach the reviewing agent
- Comment-triggered runs (`@mergecraft`) are gated on the commenter's GitHub
  author association by default, extendable via `commentInvocationAllowlist`
- CI pipeline intelligence clusters failures, distinguishes flaky and
  pre-existing failures from ones the PR introduced, and blames failures to
  the hunks that caused them
- `mergecraft models|analyzers|eval|tracing|learnings|auth` CLI command
  groups; README's Action-input, Action-output, and CLI reference tables are
  generated from the live sources and CI-gated against drift
- Hardened example workflow
  (`examples/workflows/mergecraft-hardened.yml`) with a same-repo secret
  guard, wait-for-CI, and approval-check enforcement
- Release pipeline builds each image once, attaches SBOM and vulnerability
  scan reports, cosign-signs and attests the digests, then promotes tags by
  digest — no second rebuild between scan and release

### Changed

- Typed `ProviderConfig` for OpenAI-compatible gateways (capabilities declarative; API keys stay in env vars). No wire-format change to generated `opencode.json`
- **BREAKING** — `with: model:` is now the head of the effective model
  chain rather than a replacement for it; set `model_pin: enabled` (or
  `modelPin: true`) to restore the old single-model behavior
- **BREAKING** — comment-driven invocation under `pull_request_target` is
  refused by default; opt in with `allow_pr_target_comments: true`
- **BREAKING** — new learning entries land in a quarantined staging section
  by default instead of taking effect immediately; set
  `autopromoteLearnings: true` to restore auto-promotion
- **BREAKING** — an unrecognized `analyzers:` input value now resolves to
  the strictest tier (`untrusted-only`) instead of the most permissive
  (`auto`)

### Security

- Agent privilege drop fails closed: a run that cannot drop root aborts
  instead of continuing to execute the reviewing agent as root
- Trust tier is derived before any repo-controlled script or git setup
  runs, and an unrecognized event shape fails closed to `untrusted`
- Agent CLI subprocesses receive an explicit credential allowlist — no
  ambient GitHub tokens or inactive provider keys reach the process
- A first-party analyzer (`agentsec`) scans `.mcp.json`, `CLAUDE.md`,
  `AGENTS.md`, and skill files for policy violations, and still runs under
  `shell: disabled`
