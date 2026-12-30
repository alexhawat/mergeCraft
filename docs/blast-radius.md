# Blast-radius classifier

The blast-radius classifier turns repo-root-relative changed paths and optional diff statistics into a deterministic merge lane. It is a pure function: it does not read the repository, environment, or network.

## Lane semantics

- **Low** (`eligible`) — documentation, tests, generated output without another high-risk signal, and small isolated source changes. Required checks must still pass.
- **Medium** (`assisted`) — dependency changes, public API changes, broad reversible source changes, source changes without tests, and edits to the configuration that governs the review itself.
- **High** (`forbidden`) — migrations; authentication, security, permissions, or payment code; secrets, deployment, or production config; and irreversible infrastructure. A generated file is high only when another high-risk signal is also present.

The result also names the detected categories, the coded lane reasons, a checklist of gates, a human-readable reason, and the next required action. Classification does not itself enable automatic merge.

## Categories and defaults

| Category | Default lane |
|---|---|
| `migrations` | high |
| `auth_security_payment` | high |
| `secrets_config_deployment` | high |
| `irreversible_infra` | high |
| `review_config` | medium |
| `dependency_changes` | medium |
| `public_api_changes` | medium |
| `source_without_tests` | medium |
| `generated_files` | low; high only alongside another high-risk category |

`review_config` covers `.mergecraft/**` (except the run-state file `analyzers.lock`; the review-memory files `learnings.md`, `feedback.json` and `memory.json` are configuration, because editing them changes what later reviews suppress) and analyzer or linter config such as `ruff.toml`, ESLint config, `.golangci.yml`, `.rubocop.yml`, `.semgrepignore`, `.gitleaks.toml`, `.gitleaksignore`, `.bandit`, `setup.cfg`, `tsconfig.json` and `.pre-commit-config.yaml`. A PR that can reduce the scrutiny applied to itself never lands in the `eligible` lane.

An untracked `.mergecraft/history/` holds the local [review history](review-history.md#where-the-index-lives) index. It is run state, not review configuration: a local review leaves it out and nothing reads it as a setting. A file committed at that path is part of the change, and still counts as `review_config`.

Path matching is supplemented by small diff-text heuristics for destructive database or infrastructure operations and synthetic secret-assignment markers.

## Lane reasons

Every classification carries `reasons`: one row per signal, each with a stable dotted `code`, the `lane` that reason forces, and a `message`. The lane is the highest lane over the reasons, and there is always at least one. The table lists each code with its default lane. A reason's emitted lane differs from the default only through a repository override or the small-isolated-source carve-out, and the message says which.

| Code | Default lane | When |
|---|---|---|
| `signal.missing.paths` | medium | `changed_paths` is absent, empty or not a list |
| `signal.missing.diff` | medium | `diff_stats` is absent or not a mapping |
| `paths.migrations` | high | a changed path is under a `migration` or `migrations` directory |
| `paths.auth` | high | a changed path is under an `auth` directory |
| `paths.security` | high | a changed path is under a `security` directory |
| `paths.payment` | high | a changed path is under a `payment`, `payments` or `billing` directory |
| `paths.permissions` | high | a changed path is under a `permission` or `permissions` directory |
| `paths.secrets_config` | high | a path under `config/`, or `.env.example`, changed |
| `paths.deployment` | high | a GitHub Actions workflow under `.github/workflows/`, a composite action under `.github/actions/`, a `Dockerfile` (or `Dockerfile.*`, `*.dockerfile`), a Helm `Chart.yaml` or Kustomize `kustomization.yaml`, or a path under a `deploy/`, `k8s/`, `kubernetes/`, `helm/`, `charts/` or `overlays/` directory changed; documentation and test paths under those directories do not count |
| `paths.irreversible_infra` | high | a path under `infra/terraform/` changed |
| `diff.destructive_sql` | high | the diff text contains `DROP`, `ALTER` or `CREATE` then `TABLE`, in any case and with any whitespace between |
| `diff.secret_assignment` | high | the diff text assigns a `password`, `secret_key` or `private_key` (prefixed names such as `db_password =` included, any spacing around `=`) or contains `aws_secret_access_key` |
| `diff.irreversible_command` | high | the diff text contains `rm` with recursive and force flags in any order or spelling (`-rf`, `-fr`, `-r -f`, `--recursive --force`), or `terraform destroy`, with any whitespace between |
| `flag.added_off` | low | an added setting in a feature-flag file matched by `flagFileGlobs` defaults a flag to off |
| `flag.enabled` | high | an added setting in a feature-flag file matched by `flagFileGlobs` enables a flag or sets its rollout to 100% |
| `diff.authz_outside` | high | changed source lines add, edit or remove authorization logic outside `auth/`, `security/`, and `permissions/` |
| `diff.data_deletion_outside` | high | added source lines execute a `DELETE FROM` or `TRUNCATE` outside `migrations/` |
| `paths.public_api` | medium | a package `__init__.py` changed |
| `deps.changed` | medium | a dependency manifest or lockfile changed: the shared manifest and lockfile names (`pyproject.toml`, `uv.lock`, `package.json`, `go.mod`, `Gemfile`, `composer.json`, `Pipfile`, `Pipfile.lock` and the rest) and every pip requirements or constraints file (`requirements*.txt`, `*-requirements.txt`, `constraints*.txt`, any `.txt` / `.in` under `requirements/`), compared case-insensitively |
| `tests.missing` | medium | a hand-written source path (see below) changed and no test path changed, whatever generated paths sit beside it; emitted at low, with the carve-out named, when the carve-out applies |
| `paths.review_config` | medium | config that governs how the PR is reviewed changed; an override cannot lower it |
| `source.changed` | medium | a hand-written source path changed, whatever generated paths sit beside it; a change made only of generated paths emits `paths.generated` instead |
| `paths.generated` | low | a changed path is under a `generated` directory |
| `source.small_isolated` | low | the carve-out applies: one hand-written source file, at most 5 changed lines, no review config, no `source_without_tests` override, no high reason |
| `baseline.clean` | low | no reason other than a `scope.*` or `fix.*` one was emitted |
| `scope.unknown` | medium | a review run found no `Scope paths:` block in the pull request body or the issues it closes, or could not read them |
| `scope.undeclared` | medium | a `Scope paths:` block lists no globs |
| `scope.invalid` | medium | a `Scope paths:` block broke a bound (see *Declared scope*), so it declares nothing |
| `scope.drift` | medium | a changed path (either image of a rename) matches no declared glob; the message names at most ten such paths |
| `scope.within` | low | every changed path matches a declared glob |
| `fix.not-required` | low | the pull request is not a fix (see *Fix proof*), so no receipt is needed |
| `fix.proven` | low | a fix whose receipt, from a successful run on the exact head and base SHAs, shows a test failing on the base and every listed test passing on the head |
| `fix.not-proven` | medium | a fix whose receipt proves nothing: no test failed on the base, a test did not pass on the head, or it lists no tests |
| `fix.no-receipt` | medium | a fix with no readable receipt from a successful run on the head, or with no `ciEvidence.redGreen` declared on the base; the message says which and repeats the evidence detail |
| `fix.receipt.invalid` | medium | a fix whose receipt is malformed, has the wrong schema, or is over the 1 MB cap |
| `fix.receipt.mismatch` | medium | a fix whose receipt was produced for other commits than the pull request's base and head |

**Hand-written source** is every changed path under `src/` that is not generated output, whatever its suffix (packaged config and data such as policy packs or `application.yml` there is behaviour). Elsewhere (`app/`, `lib/`, `cmd/`, `scripts/`, the root) it is any changed path that is not one of these: documentation (`.md`, `.mdx`, `.markdown`, `.rst`, `.adoc`, `.txt`, anything under `docs/` or `doc/`, and `LICENSE`, `NOTICE`, `AUTHORS`, `CONTRIBUTORS`, `COPYING`, `CODEOWNERS`); a test (a path under `tests/`, `test/`, `__tests__/`, `spec/` or `specs/`, or a file named `test_*`, `*_test.*`, `*.test.*`, `*.spec.*` or `*_spec.*`); generated output (a path under a `generated/` directory); an image or PDF; declarative config or data (`.toml`, `.yaml`, `.yml`, `.json`, `.ini`, `.cfg`, `.conf`, `.lock`, `.jsonl`, `.csv`, `.tsv`, `.xml`, and dotfiles); or a dependency manifest. The config and data exemption applies only outside the package roots `src/`, `lib/`, `app/`, `pkg/` and `packages/`; under them such a file is source. Root-level and other config is judged by `paths.deployment`, `paths.secrets_config` or `paths.review_config` when one applies.

The rendered `reason` string starts with the codes (`Lane reasons: deps.changed, source.changed.`) and keeps the category sentence, so existing readers keep working. The run record prints a **Risk:** summary (when blast radius is present) and a **Blast radius:** line with the lane and its codes.

The small-isolated-source carve-out lowers only `tests.missing` and replaces `source.changed` with `source.small_isolated`. Any other reason keeps its lane, so a tiny edit to a package `__init__.py` stays `medium`.

## Checklist

Every classification also carries `checklist`: one row per gate, always in this order, with `passed` set to `true`, `false` or `null`. The `scope` and `fix_proof` rows are listed only when the change set carries the matching signal; a review run always supplies both, so its checklist always lists every gate.

| Gate | Reasons that fail it | Reads |
|---|---|---|
| `inputs` | `signal.missing.paths`, `signal.missing.diff` | both inputs |
| `migrations` | `paths.migrations`, `diff.destructive_sql` | paths and `diff_stats` |
| `auth_security_payment` | `paths.auth`, `paths.security`, `paths.payment`, `paths.permissions` | paths |
| `secrets_config_deployment` | `paths.secrets_config`, `paths.deployment`, `diff.secret_assignment` | paths and `diff_stats` |
| `irreversible_infra` | `paths.irreversible_infra`, `diff.irreversible_command` | paths and `diff_stats` |
| `public_api` | `paths.public_api` | paths |
| `dependencies` | `deps.changed` | paths |
| `tests` | `tests.missing` | paths and `diff_stats` |
| `review_config` | `paths.review_config` | paths |
| `source` | `source.changed`, and `paths.generated` when an override raises it | paths and `diff_stats` |
| `scope` | `scope.drift`, `scope.undeclared`, `scope.invalid`; `null` with `scope.unknown` | paths and the declared scope |
| `fix_proof` | `fix.not-proven`, `fix.no-receipt`, `fix.receipt.invalid`, `fix.receipt.mismatch` | the fix signal; never `null` when supplied |

A gate that reads `diff_stats` counts it as measured whenever the mapping is present, even when it carries no diff-text key. The production packet always puts the diff text in it, beside the line counts.

- `true`: the gate's inputs were all given and none of its reasons forces the lane above `low`. A reason lowered to `low` by an override or the carve-out passes its gate.
- `false`: one of its reasons forces the lane above `low`. A failure measured from one input stays `false` even when the other input is missing.
- `null`: not measured. Without `changed_paths` every gate except `inputs` is `null` unless a reason already failed it. Without `diff_stats`, `migrations`, `secrets_config_deployment`, `irreversible_infra`, `tests` and `source` are `null` unless a path already failed them. `inputs` is `false` whenever either input is missing.

`auto_merge_lane` is `eligible` exactly when every gate is `true`, which is exactly when the lane is `low`. A single `false` or `null` keeps the result out of `eligible`: unknown is never green. The approval rows (`low_risk_passing`, `clean_pass`) also refuse a checklist that does not list every gate.

## Declared scope

A pull request may declare the paths it is expected to touch. The review reads the pull request body first, then the body of each issue the pull request closes, in order; the first body that has a block wins, even when that block is empty or invalid, so a later source can never widen it. The block starts at a line `Scope paths:` (any case; bare, bold, or a `##` / `###` heading) and lists one glob per `-` or `*` item, or one per line of a fenced code block:

```markdown
Scope paths:
- src/mergecraft/requirements/**
- tests/requirements/*.py
- docs/blast-radius.md
```

The block ends at a blank line after the first item, at the next heading, or at the closing fence; an unclosed fence still stops at the next heading. A block inside an HTML comment or inside a code fence is not a declaration: only text a reviewer can see on the rendered page counts, so a hidden block beside a visible one is ignored. A glob wrapped in backticks is unwrapped. Globs match the whole repository-relative path: `*`, `?` and `[...]` (with `[!...]` negation) stay inside one directory, a `**` segment spans zero or more directories (`src/**/*.py` matches `src/c.py` and `src/a/b.py`, and `docs/**` matches `docs` itself), and `README.md` matches only the root file. Matching is linear in the length of the glob and the path, so a hostile glob cannot stall the run. Both the old and the new path of a rename or copy must match.

The body is untrusted, so every bound fails closed. More than 64 globs, a glob over 200 characters, a control or other non-printable character, a leading `/`, a `..` segment, or a glob made only of wildcards (`*`, `**`, `**/*`, `**/*.*`) makes the whole block declare nothing: `scope.invalid`. The globs are data. They are matched against the diff's path list and nothing else, are never used to open a file, and no reason message repeats them.

| Declaration | `scope` gate | Reason |
|---|---|---|
| no block anywhere, or the bodies could not be read | `null` | `scope.unknown` (medium) |
| a block with no globs | `false` | `scope.undeclared` (medium) |
| a block that broke a bound | `false` | `scope.invalid` (medium) |
| every changed path matches a glob | `true` | `scope.within` (low) |
| any changed path matches no glob | `false` | `scope.drift` (medium) |

A declared scope can only add a `scope.*` reason or pass its own gate: a `high` category inside the scope stays `high`, and every other gate still has to pass. A pull request without a declared scope is therefore never `eligible`. A library caller that passes no `scope` signal keeps the gate out of the checklist and gets no `scope.*` reason.

## Fix proof

A fix pull request has to show that it fixes something. A pull request is a fix when its title starts with a conventional `fix` type (`fix:`, `fix(scope):`, `fix!:`, `fix(scope)!:`, in any case, leading whitespace ignored) or when it carries a label named in `review.fixLabels` (default `bug` and `fix`, matched without regard to case; a configured list replaces the default). `fixLabels` is read only from the pull request base, never from the pull request's own config. Both inputs are written by the author, so they can only add the requirement: nothing an author writes satisfies it.

The proof is a fail-then-pass receipt that the repository's own CI uploads as the workflow artifact declared in `ciEvidence.redGreen` (`artifact` and the one `workflow` allowed to upload it), honoured only from the pull request base. mergeCraft reads it only from a successful run of that workflow in the reviewed repository (never a fork) on the head SHA, only when the pull request leaves that workflow untouched, checks that its `base_sha` and `head_sha` are exactly the pull request's, and never runs a test itself. The format, the bounds and a sample workflow step are in [`red-green-receipts.md`](red-green-receipts.md).

| Pull request | Receipt status | `fix_proof` gate | Reason |
|---|---|---|---|
| not a fix | any | `true` | `fix.not-required` (low) |
| fix | `proven` | `true` | `fix.proven` (low) |
| fix | `not-proven` or `no-tests` | `false` | `fix.not-proven` (medium) |
| fix | no receipt read, or `redGreen` not declared | `false` | `fix.no-receipt` (medium) |
| fix | `invalid` (malformed, wrong schema, oversized) | `false` | `fix.receipt.invalid` (medium) |
| fix | `mismatch` (other SHAs) | `false` | `fix.receipt.mismatch` (medium) |

A proof only passes its own gate: a `high` reason beside a proven fix stays `high`, and a `source.changed` or a missing input stays `medium`. A fix pull request without a `proven` receipt is therefore never `eligible`. A label that was never added lets a mislabelled fix through as `fix.not-required`; that is accepted, and the title rule is there to catch the common case. A library caller that passes no `fix_proof` signal keeps the gate out of the checklist and gets no `fix.*` reason.

## Missing inputs escalate

Unknown is never green. A classification that was not given what it measures cannot vouch for a `low` lane:

| Missing input | Category | Lane |
|---|---|---|
| `changed_paths` absent or empty | `signal_missing` | at least medium (`assisted`) |
| `diff_stats` absent | `signal_missing` | at least medium (`assisted`) |

Each missing input also emits its own reason, `signal.missing.paths` or `signal.missing.diff`, at `medium`, and fails the `inputs` gate. Neither is a `RuleSet` key, so no repository override can lower it, and the small-isolated-source carve-out cannot either. The rendered reason names the missing input, for example `Missing classifier input: changed_paths, diff_stats.` A higher lane from another reason still wins.

The approval gate and the risk-band ordering follow the same rule:

- Both gate rows that map to `auto_merge` require evidence that the classification had inputs: a non-empty `files_changed` on the packet, no `signal_missing` category, and, when the packet carries a checklist, an `inputs` gate that is `true`. `low_risk_passing` also requires a `low` lane. `clean_pass` covers every lane that is not `forbidden`, including `medium`, so without this check it would auto-merge a `signal_missing` packet. A packet that claims a lane with nothing measured falls through to `needs_human_review`.
- `risk_at_or_above` ranks an unrecognised risk band above `critical`, so a misspelt or unknown band meets every threshold instead of reading as `low`.

## Per-repository overrides

`classify_blast_radius(change, rule_set=...)` accepts an additive `RuleSet`. Each supplied category's `lane` replaces the shipped default for the reasons in that category, and the reason's message says so, for example `(lane medium → low by repository override)`. The catalogue default never changes. Omitting `rule_set`, or passing an empty one, uses the defaults unchanged.

Two floors cannot be lowered. `review_config` may be raised but never set below `medium`: a PR that edits the config governing its own review is never `eligible`. `signal.missing.*` has no `RuleSet` key. A `source_without_tests` override also turns off the small-isolated-source carve-out.

The GitHub Action reads `blastRadiusOverride` from the PR base. Set `blastRadiusOverride.flagFileGlobs` to use custom feature-flag paths. Omit it to use `**/flags/**`, `**/feature_flags.*`, `**/features.yaml`, and `**/features.yml`.

With `risk.mode: jev`, the Action can raise the deterministic lane using Jev's `risk/v1` pack. The packet keeps the deterministic grade and records an unavailable Jev grade when the overlay cannot return a result. Packets built before agent dispatch is reached also keep the repository's deterministic overrides.

## Merge Evidence Packet

`BlastRadiusClassification` is the typed value of `MergeEvidencePacket.blast_radius`; see [`evidence-packet.md`](evidence-packet.md) for its wire shape. `reasons` and `checklist` arrived with packet schema `1.18.0`; a packet written earlier carries neither, and the approval gate falls back to the category check for it.
