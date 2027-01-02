# The Merge Evidence Packet

Every mergeCraft run **that reviews a pull request** emits one **versioned,
structured packet** recording the durable evidence behind the merge decision.
The packet is the single artifact a human or a later tool reads to reconstruct
why a PR was auto-merged, blocked, or escalated — and it is **durable**,
meaning it survives the run and can be re-validated later.

A run with no pull request to attest to (an issue comment, a scheduled job)
emits nothing rather than a packet with an invented `change_id`.

## Where the packet lands

The emitter writes to the first of these that is set:

| Destination | When |
|---|---|
| `$MERGECRAFT_EVIDENCE_DIR` | An operator sets it explicitly. |
| `$RUNNER_TEMP/mergecraft/` | Default under GitHub Actions. |
| the run's temp directory | Local / offline runs. |

The filename is `<change-slug>-merge-evidence-packet.json`. `RUNNER_TEMP` is
deliberate on both counts: it survives the step, so a later
`actions/upload-artifact` can publish it, and it sits **outside** the
checkout, so an agent running `git add -A` can never sweep the packet into a
commit.

The Action exposes the packet **JSON body** as its **`evidence_packet`**
output (via `$GITHUB_OUTPUT` multiline heredoc — not a filesystem path),
and the on-disk path is still logged. A workflow that wants an artifact
writes the body to a file first:

```yaml
- id: review
  uses: alexhawat/mergeCraft@ed2987f083efb4db735b19dc01755a67e61caa52 # v0.1.0a10
  with:
    prompt: /review

- name: Persist merge evidence packet
  if: steps.review.outputs.evidence_packet != ''
  env:
    PACKET: ${{ steps.review.outputs.evidence_packet }}
  run: printf '%s\n' "$PACKET" > merge-evidence-packet.json

- name: Upload merge evidence packet
  if: steps.review.outputs.evidence_packet != ''
  uses: actions/upload-artifact@v4
  with:
    name: merge-evidence-packet
    path: merge-evidence-packet.json
```

Locally, `mergecraft review --evidence-packet PATH` writes the packet for
an offline review; without the flag it lands in the run's temp directory and
the path is logged.

The experimental `mergecraft history sync --packets DIR` command reads packets kept
in a directory to add category, severity and rule to the
[review history](review-history.md#sync).

This document is the normative field reference. The schema is the
contract; the prose below explains the contract field-by-field, with a
worked example at the end.

## Source

The packet is defined by `MergeEvidencePacket` in
`src/mergecraft/evidence/packet.py`. Obtain its JSON Schema with the
model's standard Pydantic API:

```python
from mergecraft.evidence.packet import MergeEvidencePacket

schema = MergeEvidencePacket.model_json_schema()
```

The schema is **derived from the Pydantic models**, with nested model
references in `$defs`; there is no hand-written schema dict in parallel.

## Versioning

The packet is versioned from day one. The version is asserted in a test
(`test_packet_schema_version_is_pinned`), and the literal lives at
`mergecraft.evidence.packet.PACKET_SCHEMA_VERSION`.

**Version bump rule.** Any field-level change (additive or otherwise)
that is not accompanied by a bump of `PACKET_SCHEMA_VERSION` must fail
the pinning test at the gate. Bumping the literal is the **only** way
to ship a schema change. The rules are:

1. **Additive changes** (new optional field, new nullable-until-later
   section, new value within an enum) require a `minor` bump and an
   entry in `## [Unreleased]` of [`CHANGELOG.md`](../CHANGELOG.md).
2. **Removing or renaming a field** requires a `major` bump and is
   treated as a breaking change — the versioned packet is no longer
   wire-compatible with the previous one.
3. **Schema-only documentation changes** (clarifying a docstring, fixing
   a typo) do **not** require a bump. The version is the contract, not
   the prose around it.

The current version is `1.25.0`.

Wiring a consumer is **not** a shape change: #96 gave these models their first
runtime caller without touching a single field, so `PACKET_SCHEMA_VERSION` did
not move.

### Version history

- `1.0.0` — initial schema (#47, W1). Required top-level fields, nullable
  `blast_radius` / `trajectory` / `evals`, `Decision` row shape.
- `1.1.0` — W2 (#41). Adds the `self_assessment: SelfAssessment | None`
  section as a sibling of `decision`. Additive — the wire shape is
  backwards-compatible; the verdict function reads the new field but a
  packet with `decision=None` and no `self_assessment` validates as
  before. The legacy `ApprovalRecord.would_approve` surface stays for
  backward compatibility; the packet's `self_assessment` row is the
  explicit "what the agent *said*" record.

- `1.2.0` — W5 (#42). Replaces the nullable untyped `blast_radius`
  placeholder with `BlastRadiusClassification | None`. Populated packets now
  validate the lane, lane policy, reason, next action, and detected categories.
  The field remains optional, but its existing type changed, so the
  versioning rule requires a minor bump.

- `1.3.0` — W12 (#44). Promotes the `evals` section from `dict[str, Any]` to
  `list[EvalMetadata] | None`. Additive — a packet that previously set `evals`
  to `None` continues to validate.

- `1.6.0` — production-readiness W10 (#20). Extends `AgentMetadata` with
  `requested_model`, `executed_model`, `provider`, `fallback_index`, and
  `fallback_occurred` so every packet proves which model was requested vs
  which actually ran — unconditionally, not only via opt-in tracing.
- `1.9.0` — `Decision.verdict` is the GitHub check-run conclusion
  (`success` / `failure` / `neutral`). Gate actions such as `block` live
  on `action`, not `verdict`. Persisted packets that stored `block` as
  `verdict` no longer validate.
- `1.11.0` — adds `run_health`: run-scoped findings and an advisory
  conclusion, partitioned out of the top-level `findings` list.
- `1.12.0` — adds `agent_terminal_verdict`, the `verdict` the agent recorded
  via `submit_review_verdict`, so `decide_approval` can apply its one-way
  ratchet.
- `1.13.0` — adds `reviewed_head_sha` and `progress_comment_id`, the run-bound
  review identity the orchestrator writes from its own checkout and sticky
  state.
- `1.14.0` — adds the optional `analyzers` section: where the analyzer settings
  were resolved from, and the analyzer disposition ledger (one terminal
  disposition per raw analyzer hit, per-stage counts, the persisted
  baseline-suppression audit rows and any orphaned hit ids). Additive; `null`
  for a run that executed no analyzer.
- `1.15.0` — adds the optional `run_metrics` section: tool-call count, read
  calls and read turns, distinct files read, diff line counts, elapsed by phase
  (setup / analyzers / agent / judge / publish), and the last idle-watchdog
  diagnostic. Measurement only — it never feeds a gate. Additive; `null` on a
  packet built before the field existed.
- `1.16.0` — adds `"refused"` to the trajectory `failure_class` vocabulary
  (#1073): a guard (allowlist, path confinement, config-flag, mode) that stops
  a tool call before it runs is stamped from the typed `ToolRefusedError` at
  the `mcp/shared.py::execute` seam, so the call records `ok=False` with
  `failure_class="refused"` instead of `ok=True, error=null`. Additive — a
  packet written before the value existed never carries it. The trajectory
  record schema moves to `1.2.0` with it.
- `1.17.0` — adds `coverage` (changed-line coverage, written by the orchestrator
  and defaulting to `null`) and `triage` (the tier the deterministic
  pre-dispatch triage chose, defaulting to `null` when the fast path is off).
  Both are additive.
- `1.18.0` — adds `reasons` and `checklist` to `blast_radius` (#1056): coded
  lane reasons (a stable dotted `code`, the `lane` it forces, a `message`) and
  the fixed-order gates whose `passed` is `true`, `false` or `null` (not
  measured). Both default to an empty list, so a packet written before this
  version still validates.
- `1.19.0` — the `triage` section gains the `lite` tier (one capped LLM call)
  and its accounting: `token_cap`, `tokens_used`, `usage_estimated`, `cap_hit`
  and `prompt_version`. Additive; every new field has a default.
- `1.20.0` — the `triage` section gains `reapproval` (#1284): when a trusted
  prior mergeCraft pass carried over to a head whose only PR-authored change is
  changelog prose, the prior review link, the compared SHAs, the qualifying,
  preserved and inherited paths, and the skipped work. Additive; `null` otherwise.

- `1.21.0` — adds optional run identity and recorded reviewer model cost
  (#1381), with cost coverage and billing qualifiers.
- `1.22.0` — the `coverage` section gains `added_lines_total` and
  `added_lines_read` (#1517): the added lines an observed read covered, beside
  the delivery counts. Additive; both default to `null`. `run_metrics` gains
  `coverage_preflight_refusals`, `unread_added_lines_at_first_verdict` and
  `depth_preflight_refused` (#1516), which record what the verdict pre-flights
  did. Additive; measurement only.
- `1.23.0` — adds optional `merge_attention` (#1609): categorical low/medium/high
  human-attention grade per axis. Additive; defaults to `null`. Never an input to
  `decide_approval`.
- `1.24.0` — adds `draft_notes` (#1623): the reviewer's own claims from a review
  that reached no result, moved out of `findings` at assembly. Additive; defaults
  to `[]`. Never an input to `decide_approval`.
- `1.25.0` — adds `coverage.hunks_credited` and `coverage.credited_pulls`: on a
  promotion with `review.promotionCredit` on, the hunks this run did not read but a
  trusted review of the pull request that brought them did. Additive; default to
  `0` and `[]`.

## Top-level fields

### `schema_version` — required

The pinned `PACKET_SCHEMA_VERSION` literal. Versioned at the top level
so downstream tooling can refuse packets whose schema version it does
not understand.

### `change_id` — required

The fully-qualified PR identifier, in the form `owner/repo#123`. The
packet is the evidence *for* one PR; the `change_id` is its address.

### `agent` — required (`AgentMetadata`)

Identifies the producing agent. Shape:

| Field | Type | Notes |
|------|------|-------|
| `id` | `str` | The agent name (e.g. `claude`). |
| `version` | `str` | The agent's runtime version string. |
| `model` | `str` | The model slug the agent ran with (legacy alias of `executed_model`). |
| `requested_model` | `str` | The chain-head / operator-requested slug (W10 / #20). |
| `executed_model` | `str` | The slug that actually produced the review (W10 / #20). |
| `provider` | `str` | Provider key for the executed (or requested) slug (W10 / #20). |
| `fallback_index` | `int` | Zero-based index in the model chain (`0` = primary) (W10 / #20). |
| `fallback_occurred` | `bool` | `true` when the run advanced past the requested primary (W10 / #20). |

`requested_model` / `executed_model` / `provider` / `fallback_index` /
`fallback_occurred` are recorded **unconditionally** on every emitted packet —
not only when tracing is enabled. Operators who set `allowFallback: false` in
`.mergecraft/config.yaml` refuse chain advance; an unavailable primary fails
closed as `configuration_error` instead of silently reviewing under a backup.

### `files_changed` — required (`list[str]`)

Repo-root-relative paths for every file touched by the PR. The packet
is the per-PR evidence record; this list is its scope.

### `findings` — required (`list[Finding]`)

Change-scoped findings only. Run-scoped trajectory and environment
observations live under `run_health` instead (plan 12 W7), and the claims of a
review that reached no result live under `draft_notes` (#1623). The packet
**composes** the existing `Finding` model from
`mergecraft.analyzers.finding`, not a parallel finding model. The
wire shape is governed by the [`Finding` schema](ANALYZERS.md); the
packet's `findings` field inlines that schema entirely into its emitted
JSON Schema, so a packet consumer never has to look at `$defs` to validate
a `findings` item.

**`raised_by` is not a packet field.** Multi-reviewer provenance is stamped
server-side on terminal-submission finding rows and rendered in the published
review body / deterministic run record (`docs/REVIEW-CHECKS.md` §8 and §11). It is
deliberately absent from the agent-facing `submit_review_verdict` schema and
from the typed `Finding` model here — an agent-supplied provenance field would
be forgeable. Packet consumers that need reviewer attribution should read the
published review or the run-record preamble, not `findings[]`.

### `draft_notes` — `list[Finding]` (added in `1.24.0`)

What the reviewer had drafted when a review stopped without a result. A review
reaches a result when the run passes, or when the reviewer records a terminal
verdict, publishes a review, or returns its structured output. A run that did
none of these (a budget ran out, the provider failed, the attempt was killed)
has no findings from the reviewer. The rows it filed for verification by then
(`tool: agent`, for example `rule_id: agent:draft`) are moved here from
`findings` when the packet is assembled.

Draft notes are kept for diagnosis only:

- `decide_approval` does not read them, so a drafted `Major` does not turn the
  decision into `failure`. The run's own outcome still keeps it from `success`.
- No finding count includes them, and no fix brief is written for such a run.
- The run record lists them in a collapsed block of their own, as plain
  sentences with no severity, location or suggested fix.

A publisher that renders a packet must do the same: never show a draft note as
a finding, and say that the review is incomplete and has to be run again. One
drafted entry published as a `Major` finding named line 13244 of a 1275-line
file: the reviewer had read the line number off its diff input, and stopped
before anything checked the claim.

Analyzer, CI and policy rows are not drafts. A tool reported them, so they stay
in `findings` whether or not the review finished. The list is empty for every
run whose review reached a result.

### `run_health` — `RunHealth | None` (added in plan 12 W7)

Run-scoped findings and their advisory conclusion. Trajectory auditor rows
and other `scope="run"` observations are partitioned here at assembly
time; they never block merge. When no run-scoped findings exist the
section is omitted (`null`).

| Field | Type | Notes |
|------|------|-------|
| `findings` | `list[Finding]` | Run-scoped rows (`scope="run"`). |
| `conclusion` | `str` | `clean` when empty; `advisory` when observations exist. |

### `coverage` — `CoverageSection | None` (added in 1.17.0)

Changed-line coverage: did every changed hunk of the PR diff reach the
reviewer? Written by the orchestrator from the run's own checkout and delivery
state — never by an agent. `null` when the run had no diff to account for. A
hunk is covered only through mediated evidence: it was in the delivered diff, or
an observed read covered part of it. Absence of read evidence is uncovered, not
unknown — a run whose reads were never observed cannot claim completeness. The
pre-submit nudge hands every unread range back before a verdict is accepted, from
`submit_review_verdict` or a direct `create_pull_request_review`: once, or up to
three times while a large share of the change, removed lines included, is still
unread; there is no separate follow-up turn. The section
proves delivery and observation, not comprehension.

| Field | Type | Notes |
|------|------|-------|
| `hunks_total` | `int` | Changed hunks, plus one per file whose range is unknown. |
| `hunks_covered` | `int` | Hunks that reached the reviewer. |
| `lines_total` | `int` | New-side lines across the known hunks. |
| `lines_covered` | `int` | New-side lines of the covered hunks. |
| `uncovered` | `list[{path, start_line, end_line, cause}]` | Every range that did not reach the reviewer. `start_line` and `end_line` are `0` when the range is unknown. |
| `complete` | `bool` | `true` when nothing is uncovered apart from `excluded_generated` rows. This is delivery: it can be `true` while `added_lines_read` is below `added_lines_total`. |
| `added_lines_total` | `int \| null` | Added lines in scope, from the read-tracking layer. `null` when no read was observed. (Added in 1.22.0.) |
| `added_lines_read` | `int \| null` | Added lines an observed read covered. `null` when no read was observed. (Added in 1.22.0.) |
| `hunks_credited` | `int` | Hunks of a promotion that this run did not read but a trusted review of a merged pull request did. Never part of `hunks_covered`. (Added in 1.25.0.) |
| `credited_pulls` | `list[int]` | The pull requests whose reviews back `hunks_credited`; empty when nothing is credited. (Added in 1.25.0.) |

`cause` is one of `diff_truncated` (the files listing hit its page cap, so
later files were never seen), `no_inline_patch` (GitHub sent line counts but no
patch), `excluded_generated` (removed by the generated/minified/vendored
policy; listed, not counted against `complete`), `not_delivered` (absent from
the delivered diff and never read), and `not_observed` (delivered, but the run's
read tracking observed nothing at all, so nothing vouches for it).

An incomplete section makes the run `inconclusive` under the default
`review.coverage.onIncomplete: inconclusive`; blockers still win.

### `triage` — `TriageSection | None` (added in 1.17.0)

The tier the deterministic pre-dispatch triage (`review.fastPath`) chose.
Written by the orchestrator when the fast path was evaluated; `null` when it is
off, so a run with no `review.fastPath` config is unchanged.

| Field | Type | Notes |
|------|------|-------|
| `tier` | `str` | `skip` (no LLM review ran), `lite` (one capped LLM call, `review.fastPath.lite`) or `full`. |
| `recognizer` | `str \| null` | The recognizer behind a `skip` or `lite` (`pinBump`, `prose`, `whitespace`, `generated`, `commentOnly`). |
| `reason` | `str` | Why. For a `lite` call the driver downgraded (over the cap, no credential), the tier is `full` and this is the downgrade reason. |
| `relied_on_checks` | `list[str]` | Checks that had to pass on the head SHA, from a `pinBump.trustedCheckApps` GitHub App, for a `skip`. |
| `token_cap` | `int \| null` | The configured `lite.tokenCap` on a `lite` run; `null` otherwise. (Added in 1.19.0.) |
| `tokens_used` | `int \| null` | Tokens the `lite` call used: the provider's `usage.total_tokens`, or an estimate. `null` when no call ran. (Added in 1.19.0.) |
| `usage_estimated` | `bool` | `tokens_used` is an estimate because the provider reported no usage. (Added in 1.19.0.) |
| `cap_hit` | `bool` | `tokens_used` exceeded `token_cap`; the run is `inconclusive`. (Added in 1.19.0.) |
| `prompt_version` | `str \| null` | The version of the `lite` system prompt. (Added in 1.19.0.) |
| `reapproval` | `ReapprovalSection \| null` | A `skip (reapproval)` run's carried-over pass (`review.fastPath.reapproval`); `null` otherwise. (Added in 1.20.0.) |

`ReapprovalSection` fields, all orchestrator-written:

| Field | Type | Notes |
|------|------|-------|
| `prior_url` | `str` | The prior review run (`details_url` of the trusted `mergecraft-approval` check). |
| `prior_check_id` | `int` | That check run's id. |
| `prior_head_sha` / `head_sha` | `str` | The reviewed head and the new head the result is published on. |
| `prior_merge_base` / `merge_base` | `str` | The merge base of the PR's changes at each head. |
| `qualifying_paths` | `list[str]` | Paths whose PR-authored change was proven prose (`CHANGELOG.md` by default). |
| `preserved_paths` | `list[str]` | PR-authored paths identical to the reviewed change (status, blob, patch and mode). |
| `inherited_paths` | `list[str]` | Paths that changed only because the base branch did. |
| `skipped` | `list[str]` | Work the run did not repeat (LLM review, agents, analyzers, static checks, full-diff reads). |

Neither a `skip` nor a `lite` run ever carries a `success` decision of its own:
approval is left to a human. The one exception is a `skip (reapproval)` run on a
trusted authority, which carries the prior `success` over to the new head and says
so in `decision.reason`. A `lite` run with a Critical or Major finding still carries
`failure`.

### `run_id` — `str | None` (added in `1.21.0`)

Opaque identity assigned by the orchestrator. Stored copies of one invocation
share an ID. Earlier packets may omit it.

### `run_metrics` — `RunMetrics | None` (added in `1.15.0`)

Measurement only. It records how the review spent its time and its reads so the
next iteration can compare run shapes; **no field here feeds a gate or a
verdict.**

| Field | Type | Notes |
|------|------|-------|
| `recorded_cost_usd` | `float \| null` | Recorded reviewer model cost, when available. |
| `cost_availability` | `str \| null` | `available`, `partial`, or `unavailable`. Older packets omit it. |
| `cost_notes` | `list[str]` | Qualifiers such as pricing estimates or subscription terms. |
| `coverage_preflight_refusals` | `int` | Submissions the diff coverage pre-flight refused (at most three). (Added in 1.22.0.) |
| `unread_added_lines_at_first_verdict` | `int \| null` | Unread added lines at the first refused submission; `null` when none was refused. (Added in 1.22.0.) |
| `depth_preflight_refused` | `bool` | Whether the one-time review depth pre-flight refused a submission. (Added in 1.22.0.) |
| `tool_calls` | `int` | Mediated MCP tool calls recorded in the trajectory. |
| `read_tool_calls` | `int` | Calls the trajectory classified as `read`. |
| `read_tool_turns` | `int` | Runs of consecutive read-intent calls — the cheap batching signal. |
| `distinct_files_read` | `int` | Distinct paths in `trajectory.files_read`. |
| `diff_lines` | `int` | Lines in the full PR diff (the packet's blast-radius scope). |
| `diff_added_lines` / `diff_deleted_lines` | `int` | Added / deleted lines in that diff. |
| `phase_elapsed_s` | `object` | Seconds by phase: `setup`, `analyzers`, `agent`, `judge`, `publish`. `judge` covers the verifier tool calls; native judge dispatches are part of `agent`. |
| `agent_diagnostic` | `str \| null` | The last idle-watchdog diagnostic, when an attempt stalled. |

### `analyzers` — `AnalyzersEvidence | None` (added in `1.14.0`)

What the deterministic analyzers did, and under whose settings. `null` when the
run executed no analyzer and resolved no analyzer settings.

| Field | Type | Notes |
|------|------|-------|
| `settings_resolved_from` | `str \| null` | Where the analyzer settings came from: `base_snapshot` (operator-owned base checkout), `base_sha` (read from the PR's base commit), `run_start_snapshot` (no PR base to read), `defaults` (fail-closed fallback — see `settings_detail`) or `live_load` (offline). A PR's own `analyzers.*` config is never applied to its own review. |
| `settings_detail` | `str \| null` | The named reason when the settings fell back to `defaults` (for example a symlinked config). |
| `dispositions` | `list[DispositionSection]` | One section per source: `catalog` (the analyzer pipeline) and `ci_sarif` (SARIF ingested via `ciEvidence.sarifArtifacts`). |

A `DispositionSection` is the **disposition ledger**: every raw hit a tool produced
gets a stable `hit_id` (tool, rule, path, line range, message hash) when it is
parsed, and every stage that removes or merges a hit records why.

| Field | Type | Notes |
|------|------|-------|
| `source` | `catalog` \| `ci_sarif` | Which ingest the ledger covers. |
| `counts` | object | `raw`, `kept`, `merged`, `downgraded` and `dropped_by_stage` (for example `{"out_of_scope": 9, "baseline": 2}`). `raw` equals the sum of the others for a closed ledger. |
| `entries` | list | One terminal row per raw hit: `hit_id`, `disposition` (`kept`, `merged`, `downgraded`, `dropped:out_of_scope`, `dropped:baseline`, `dropped:withdrawn`, `dropped:generated`, `dropped:verifier`), `stage`, a **required non-empty** `reason`, and `ref` (the surviving or matched fingerprint). |
| `suppression_audit` | list | The baseline-suppression decisions (`fingerprint`, `decision`, `reason`) — persisted here, not only logged. |
| `orphaned_hit_ids` | `list[str]` | Raw hits no stage accounted for. Non-empty means the evidence is incomplete: the run is **inconclusive** (the approval conclusion cannot be `success`), a `scope="run"` finding in `run_health` names the hit ids, and a blocker still wins. |

### `deterministic_checks` — required (`list[DeterministicCheck]`)

The mechanical gates that ran (or were skipped) for this PR. Each
entry carries the check name, status, and the command that ran —
this is the **mechanical evidence** that backs the merge verdict.

| Field | Type | Notes |
|------|------|-------|
| `name` | `str` | The check name (e.g. `lint`). |
| `status` | `str` | The outcome (`pass` / `fail` / `skipped` / `unavailable`). |
| `command` | `str` | The literal command that ran. |

### `decision` — required (`Decision | None`)

The evidence verdict. W1 ships the **shape**; W2 (#41) populates this
field from `decide_approval()` (the function the security plan's Batch D
lands). Until W2 the field is typically `{"verdict": "neutral",
"reason": "self-assessment-only run", "decided_by": "..."}`.

| Field | Type | Notes |
|------|------|-------|
| `verdict` | `str` | One of `success`, `failure`, `neutral` (GitHub check-run conclusions). Gate actions such as `block` and `request_changes` live on `action`. |
| `reason` | `str` | Human-readable explanation. |
| `decided_by` | `str` | Dotted path of the function that produced the verdict. |

### `self_assessment` — `SelfAssessment | None` (added in W2, #41)

The agent's recorded self-assessment — what it **said**. Distinct from
the `decision` row, which is what the evidence **proved**. The two
fields are populated independently: `self_assessment` carries the
agent's `approved` boolean + the reviewed commit SHA; `decision` carries
the structural verdict computed from typed findings + run state + trust
tier.

The `self_assessment` row is **advisory only**. When the packet carries
an explicit `decision` row, that row is returned verbatim by
`decide_approval(packet, …)` (#41 hard rule). When the packet does
**not** carry an explicit verdict and the recorded `self_assessment` is
the only positive signal, the verdict is `neutral`, never `auto_merge`.

| Field | Type | Notes |
|------|------|-------|
| `approved` | `bool` | The agent's `approved` boolean from `create_pull_request_review`. |
| `sha` | `str \| None` | The reviewed commit SHA. |

### `blast_radius` — `BlastRadiusClassification | None`

The deterministic merge lane from the blast-radius classifier
([`blast-radius.md`](blast-radius.md)), computed from the run's diff. `null`
when the run had no diff to classify.

| Field | Type | Notes |
|------|------|-------|
| `lane` | `"low" \| "medium" \| "high"` | The highest lane over `reasons`. |
| `auto_merge_lane` | `"eligible" \| "assisted" \| "human_review" \| "forbidden"` | `eligible` exactly when every `checklist` gate is `true`, which is exactly when `lane` is `low`. |
| `reason` | `str` | Rendered summary: the reason codes, then the detected-category sentence. |
| `next_action` | `str` | What the lane requires next. |
| `categories` | `list[str]` | Detected category labels, including `signal_missing` when an input was absent. |
| `reasons` | `list[LaneReason]` | Added in 1.18.0. One row per signal: `code` (a stable dotted name from the *Lane reasons* table in `blast-radius.md`), `lane` (the lane the reason forces after repository overrides and the small-isolated-source carve-out), `message`. The classifier always emits at least one. |
| `checklist` | `list[ChecklistGate]` | Added in 1.18.0. Every gate in the fixed order, each `{"gate", "passed"}` with `passed` `true`, `false` or `null` (not measured). Any `false` or `null` keeps the result out of `eligible`. |

A packet written before 1.18.0 carries no `reasons` or `checklist`; both read
back as empty lists. The approval gate requires the `inputs` gate to be `true`
when a checklist is present, and falls back to the category check when it is
not.

### `mode_prompt_versions` — `list[ModePromptVersion] | None`

Each entry identifies a mode by `mode_name` and the prompt body used for that run by `prompt_version`.

### `agent_terminal_verdict` — `approve | request_changes | null`

Records the agent's accepted terminal submission. The structural approval gate also considers analyzer evidence, trust and completion.

### `reviewed_head_sha` — `str | None`

The PR head checked out by the orchestrator. Trusted workflow runs use it as a checkpoint for incremental review.

### `progress_comment_id` — `int | None`

The GitHub comment ID owned by this run. A subsequent trusted run can update the same progress comment.

### `trajectory` — `TrajectoryRecord | None`

The trajectory records tool calls and file reads observed during the review.

### `evals` — `list[EvalMetadata] | None`

Each row summarizes an attached replay. The corresponding case lives under `evals/cases/`.

## Worked example

A minimal but complete packet, showing the shape end-to-end. This is
also the canonical fixture used by the WA-T round-trip tests:

```json
{
  "schema_version": "1.1.0",
  "change_id": "alexhawat/mergeCraft#42",
  "agent": {
    "id": "claude",
    "version": "1.2.3",
    "model": "claude-sonnet-4-5",
    "requested_model": "claude-sonnet-4-5",
    "executed_model": "claude-sonnet-4-5",
    "provider": "claude",
    "fallback_index": 0,
    "fallback_occurred": false
  },
  "files_changed": ["src/mergecraft/evidence/packet.py"],
  "findings": [
    {
      "tool": "ruff",
      "rule_id": "F401",
      "category": "Maintainability & Code Quality",
      "severity": "Minor",
      "confidence": "likely",
      "message": "unused import",
      "path": "src/mergecraft/evidence/__init__.py",
      "start_line": 1,
      "end_line": 1,
      "fingerprint": "...",
      "evidence": [],
      "remediation": null,
      "autofix": null,
      "introduced_by_pr": "true",
      "source": "analyzer",
      "cluster_id": null
    }
  ],
  "deterministic_checks": [
    {
      "name": "lint",
      "status": "pass",
      "command": "ruff check src tests scripts"
    }
  ],
  "self_assessment": {
    "approved": false,
    "sha": "0123456789abcdef0123456789abcdef01234567"
  },
  "decision": {
    "verdict": "neutral",
    "reason": "self-assessment-only run",
    "decided_by": "mergecraft.agents.gates.decide_approval"
  },
  "blast_radius": null,
  "trajectory": null,
  "evals": null
}
```

`extra="forbid"` is enforced at the model level; any unknown
top-level field, or any unknown field on a nested model, is rejected
at validation. There is no second finding model: the packet's
`findings` items are exactly the [`Finding`](ANALYZERS.md) model.

## Pull request artifacts (prototype)

A packet can also be rendered as a self-contained HTML review artifact in the
pull request's **Artifacts** tab (GitHub public preview). Publishing is opt-in
(`review.artifacts: true` or the `review_artifacts` Action input) and best
effort after the formal review is published. See
[pull request review artifacts](pr-artifacts.md) for the contents, commit
association and failure behaviour.

## Reading the packet

The packet is the **contract** between the per-run evidence layer
and the gate layer. Consumers of the packet should:

1. Parse and validate the JSON with
   `MergeEvidencePacket.model_validate_json(packet_json)` before reading
   any fields. Import the model as shown above; non-Python consumers can
   validate against its generated JSON Schema.
2. Treat the `schema_version` as a hard precondition — refuse
   versions your consumer does not understand.
3. **Never** rely on the agent's self-assessment alone (that is the
   `#41` rule; enforced by W2). The `decision` field is the
   evidence verdict.
4. Treat the packet as immutable. Downstream code that needs to
   annotate, score, or transform the packet should produce a new
   packet (with a new `schema_version` if the shape changes).

## Where the packet is emitted

- **Schema & model:** `src/mergecraft/evidence/packet.py`
- **Pure assembly:** `src/mergecraft/evidence/build.py` (convention 5)
- **I/O shell:** `src/mergecraft/evidence/emit.py`
- **Tests:** `tests/evidence/` (WA-T; covers the schema, round-trip, and sections)
- **Test plan:** archived with the process documents (formerly `docs/dev/test-plans/merge-evidence-gating.md`)

## Cross-references

- The packet composes `Finding`; JSON Schema is derived from the models.
- The packet is versioned from day one; the version is asserted in a test.
- Nullable-until-later sections are typed `| None`, not omitted.
- `decision` consumes `decide_approval()`.
- `trajectory` is built from MCP tool state without an external trace.
- `evals` is file-backed under `evals/`.
