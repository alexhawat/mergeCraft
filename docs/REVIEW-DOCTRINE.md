# Review doctrine

> **Agent-facing artifact:** `.github/skills/code-review/` is what mergeCraft injects
> into the reviewing agent at runtime; this file is the human-facing rationale the
> skill distills for prompts.

Review-check reasoning from `review_checks.py`, `review_taxonomy.py`,
`mcp/static_checks.py`, and `docs/REVIEW-CHECKS.md`. Later review-integrity
work builds on these decisions — they are not recoverable from code alone.

## Mechanical gates vs findings

**`unavailable` is not `failed`.** A gate whose executable is missing (no `make`, no
linter on PATH) says nothing about the diff. Reporting it as a failure invents a finding.
Only a real non-zero exit from an executable gate is evidence. Without `make`, discovery skips Makefile targets.

An approval can proceed without a verdict (`unavailable` or
`declared-but-cannot-run`) only for a gate discovered from the Makefile.
A gate declared in `staticChecks` still requires a satisfied status.
Failures, timeouts, unknown statuses and missing or unknown provenance
always block approval. A skipped gate supplies no evidence about the diff.

## Finding scope: change vs run

Every `Finding` carries a `scope` axis: `change` or `run`. The default is `change`, so
existing producers keep their meaning without silent reclassification.

- **`change`** — a claim about the diff under review. These are the findings that can
  block merge after causality policy and severity grading.
- **`run`** — a claim about how the review executed (trajectory auditor rows, environment
  observations, and similar process evidence). These are **advisory only** and can never
  block. Run health is reported — in the evidence packet's `run_health` section, the
  deterministic run record, the `mergecraft` completion check summary, and the job step
  summary — never enforced as a second merge gate.

`blocking_findings()` in `agents/gates.py` is the single predicate: drop `scope == "run"`,
apply `apply_causality_policy`, then test `BLOCKING_SEVERITIES`. `_has_blocker`,
`_packet_has_blockers`, `decide_approval`, and `mcp/verdict.py::_blocks_approve` all route
through it — two predicates that disagree is a defect class, not a style question.

Policy rules enter the gate as findings through that same predicate: a rule triggered by a
changed file in its scope becomes one `tool="policy"` row, so policy can block a merge but
never through a second, parallel approval path.

Trajectory checks stamp `source="trajectory"`, `scope="run"`, and `introduced_by_pr="false"`.
All three fields matter: `introduced_by_pr` drives causality, `scope` drives gating,
`source` drives rendering.

One run-scope signal is worth naming because the gate and the fallback chain key off
its rule id: `codex-platform-sandbox-unavailable` records that Codex's Linux platform
sandbox could not start (bubblewrap cannot nest a user namespace inside a container
action), so Codex-native shell tools were unavailable and the review ran through
mergeCraft MCP tools only. It is a typed **capability-loss** record — `scope="run"`,
advisory, never a merge gate — so a degraded run is visible in `run_health` without
anyone parsing log prose, and without weakening the sandbox refusal itself.

## Review scope is the materialised diff

**The on-disk diff is the change set; git is not asked to re-derive it.**
`checkout_pr` writes the full PR diff to `diffPath` (and an incremental range to
`incrementalDiffPath` on a re-review). Review and IncrementalReview render the
same hard instruction before their checklist: read `diffPath` first, read
`incrementalDiffPath` instead when it is present, and do **not** run
`git diff` / `git grep` / `git log` to reconstruct the change set. A
re-derivation is invisible to the trajectory as a file read, pulls in
base-branch noise, and fails outright on a shallow Actions checkout. Once the
diff is read, surrounding files a candidate finding needs are fair game.

**Incremental is the default on a re-review.** A PR that already has a
mergeCraft review on an earlier head gets `incrementalDiffStatus` plus, when the
range is real, `incrementalDiffPath` and `lastReviewedSha`. The checkpoint comes
from the trusted run-bound evidence packet when available, then the publisher
scan. `empty` and `unavailable` carry `incrementalDiffReason` instead of
advertising a file that does not exist. `empty` means the checkpoint is
reachable and nothing changed — the prompt says to report progress rather than
re-read an unchanged PR; `unavailable` is the fall-back-to-full-diff case.
The mode gate was removed: #1017's reviewer never called `select_mode`, and
gating the range on that selection made the whole re-review read the full PR.
When the incremental path is present it **is** the review scope; the full diff
is only for anchoring.

**Coverage is line-range, not file-level.** `changed-unread-file` now reports the
unread added-line ranges (`path:start-end`) rather than "this file was never
read", and the pre-submit check nudges **once** with exactly those ranges (up to
three times while a large share of the added lines is still unread). The
rule id, severity, and `scope="run"` (advisory, never a gate) are unchanged; what
changed is what counts as read. Reads of the diff file itself count, via the
`diff_read_path` / `diff_read` marker recorded from the raw command before the
redactor can rewrite a run-temp path. Deletion-only and mode-only sections have
no added lines and their removed lines are visible only in the diff, so they stay
in scope until an observed read shows their section of the diff. Absent read evidence
is still *unknown*, not zero: a run whose reads never reach mergeCraft gets no
nudge and no finding.

**Batch independent reads.** The reviewer instruction is explicit: emit every
independent read/grep/glob in one turn and keep dependent calls for the next
turn. The packet's `run_metrics.read_tool_turns` is the cheap measurement — N
adjacent read-intent calls collapse into one turn — so a later iteration can see
whether the instruction changed the run's shape.

## Run metrics and the idle watchdog

`run_metrics` (packet schema `1.15.0`) is **measurement only**: tool-call count,
read calls and read turns, distinct files read, diff line counts, elapsed by
phase (setup / analyzers / agent / judge / publish), and the last watchdog
diagnostic. It never feeds `decide_approval`; the deterministic record renders it
as a one-line **Review cost** row.

The wall-clock attempt budget and the idle watchdog answer different questions.
A driver that accepts a request and then emits nothing for
`agentIdleTimeout` seconds (default **900**, `0` disables) is killed and reported
with the idle span, event count, whether the model produced any output, the last
provider error, and the stderr tail. This is an `infra_error` (environment or
provider fault), not a failed review: the attempt still fails so the model chain
may advance, but the run is not recorded as a wrong verdict. The diagnostic
reaches the packet's `run_metrics.agent_diagnostic` and the run record's
**Agent stall** row.

**Fan-out is planned, not enabled.** `review/file_group_fanout.py` splits a very
large diff into at most six balanced read-only groups and degrades a failed group
to a recorded row, never a failed run. It is not wired into the server-side
roster dispatch in this release: group prompts and aggregation need live-provider
validation before they replace the single-agent path.

## Makefile discovery, not tool inference

**`DISCOVERABLE_TARGETS` discovers Makefile targets, not tools.** The tuple
`("lint", "format-check", "typecheck", "ci-static")` is offered in order when no
`staticChecks` are declared. Nothing is inferred from file extensions; no interpreter or
linter is substituted. The repo's own gate is the only gate.

## Never substitute a toolchain version

When the repo has a tool, mergeCraft runs **the repo's copy** at **the repo's config and
version**. A reviewer carrying its own interpreter manufactures findings: `except A, B:`
is a `SyntaxError` under Python 3.13 and legal under 3.14 (PEP 758) — a version-dependent
construct, not this project's floor. mergeCraft installs on Python 3.11
(`requires-python = ">=3.11"`) and CI also runs 3.14; see
[docs/python-version-floor.md](python-version-floor.md). The module docstring, tool
description, and mode prompt all encode this rule.

## Finding fingerprints

**`finding_fingerprint()` = `sha256(path + "\n" + casefolded whitespace-collapsed body)[:24]`.**
Whitespace and case are normalized so re-wrapping a comment does not change the hash, letting
a later run recognize a finding it already raised. The marker is stamped server-side in
`mcp/review_publish.py`. **Cost:** paraphrases and minor rewordings produce new fingerprints; the
tradeoff favors stable dedup over semantic similarity.

## Output cap

**`MAX_OUTPUT_CHARS = 8_000`** caps combined stdout+stderr embedded in prompts. Raw tool output
beyond this truncates — a design constraint once parsing moved to files. Mechanical
gate output is evidence, not the finding itself.

## Subagent deny-list

**`subagent_denied_tool_names()` derives from every MCP tool with `mutates=True`.** If that
list is empty, startup **raises** — refusing to run a review subagent with the mutation gate
effectively disabled. The verification agent inherits the same guard.

## Verification covers every source, including ourselves (C6)

**A `Critical`/`Major` finding is a hypothesis until a second read-only agent has read the
cited code — whatever wrote it.** `should_verify()` was always severity-only; the source
condition lived in its two call sites (`analyzers/review_gate.py`, `ci/verification.py`), both
of which only ever fed it tool output. The effect was that the noisiest source — the reviewing
model's own findings — was the one source that never got checked. `verify_agent_findings` and
`record_finding_verdict` close that, on the same terms as the analyzer path: severity gate,
withdrawn-memory skip, and a dispatch cap.

**Review round cap (`review.maxReviewRounds`, default 3).** After this many mergeCraft-authored
review rounds on one PR, the run injects one Minor finding asking the author to reconsider the
approach, then continues on the incremental diff only. The finding is advisory: the cap never
changes the approval, so a blocker still blocks and a clean diff can still pass. It is not
a substitute for human judgment. Repeated reviews of the same head and base-only updates
with an unchanged author patch use the same round. An unavailable historical patch is counted
conservatively by commit.

**The cap is `review.verificationBudget`, not the inline budget.** Verification protects what
gets published, so it is its own control, **independent of inline placement**: the
`analyzers.inlineBudget` key governs only which findings render inline (default 8). Dispatches
are capped at `review.verificationBudget` — default **24**, `0` = no cap — **scaled per round
by `review.roundBudgets`**, and spent on `Critical` before `Major`. **Cost:** on a diff with
more than the round budget of blocking findings, the overflow publishes unverified — the
alternative (unbounded judge dispatches on the worst diffs) is worse.

**A `drop` is durable only when its learnings file is committed to the base branch.** It writes
the verifier's reason under `## Withdrawn review findings (known non-issues)` with the finding's
own fingerprint, so the same claim is skipped before verification on every later run that reads
that learnings file — the same section, parser and identity analyzer suppression already uses.
On a pull-request event the learnings file comes from the base commit (the pull request's own
copy never steers the review), and the run's write is workspace-local and ephemeral: it is
returned as a learnings delta in the review body. The drop therefore survives on later runs
only once the updated learnings file is committed to the base branch; verifying a finding the
author refuted last month is the failure this prevents.

## Recall pass — the verifier's mirror

**Every stage before publication subtracts findings; the recall pass is the one stage that may
add them back.** After aggregation the orchestrator dispatches `mergecraft-recall` with the
authoritative diff and the draft finding list. The subagent is read-only, uses the same
subagent deny-list as `mergecraft-reviewer`, and may return only findings absent from that
draft — paraphrases and overlaps are filtered through `findings.dedup.dedupe_findings`, not a
second matcher.

**Output is always deferred.** Recall findings publish in `### 🗂 Deferred findings`
regardless of the severity the subagent claims. They never consume inline budget and never
block merge. A precision gain bought by silently dropping recall output would be a regression;
the novelty filter and deferred placement are the paired constraint.

**Default off, dogfooded here.** `review.recallPass` defaults `false` for consumers — it
costs a subagent dispatch per review. mergeCraft's own `.mergecraft/config.yaml` keeps it off
until the recallPass schema lands on `pre-0.0.1` (the PR-branch action pin cannot consume the
field before merge); dogfood re-enables it after that merge.
The corpus gate (`evaluate_recall_pass_corpus`) must show first-pass recall up with the
precision corpus flat or better before that default flips.

## LLM judges are secondary evaluators

**The verifier is an LLM judging an LLM, so it is pinned, logged, ordered last, and never
decisive alone.**

- **Ordered last.** `verify_agent_findings` returns `ready:false` and `record_finding_verdict`
  refuses a verdict until `run_analyzers` or `run_static_checks` has run. Deterministically
  checkable facts are settled by tools; the judge only rules on what tools cannot decide.
- **Pinned.** `PINNED_JUDGE_MODELS` fixes the judge model per provider (`claude` →
  `claude-sonnet-5`) and `agents/claude.py` dispatches from that same constant, so the model
  recorded and the model run cannot diverge. A provider without a pin still records a complete
  identity, marked `model_pinned=false`.
- **Logged.** Every verdict carries judge provider, model, whether the model was pinned,
  `VERIFIER_JUDGE_VERSION` and `VERIFIER_RUBRIC_VERSION`. A rubric edit bumps the version rather
  than silently reinterpreting archived verdicts.
- **Outcome-based.** The rubric is five binary questions about the code (`cited-code-exists`,
  `mechanism-holds`, `reachable`, `introduced-here`, `not-already-refuted`). Nothing in it scores
  quality, style, tone, or length — a judge that grades prose grades noise.
- **Not decisive on high-stakes lanes.** On the `high` blast-radius lane a `drop` is escalated for
  a second judge or a human instead of being written to the withdrawn section. Retracting a real
  finding on a migration or an auth change is the expensive direction to be wrong in.

**Cost:** a run whose reviewer never calls the deterministic tools gets no verification at all.
That is deliberate — a judge with nothing to be secondary to is the failure
mode that made judges last and never decisive alone.

## Shell permission and static checks

**`run_static_checks` is withheld under `shell: disabled`.** Gates execute commands the repo
config names; on a pull request those are commands the PR author controls. Offline
`mergecraft review` keeps the tool because config and tree belong to the operator.

## Provenance

Recorded from the review-triage and mechanical-gates work (PR #20).

## Green is evidence, not proof

A passing check-run is **evidence**, never a **proof**. The merge decision
is a function of durable, structured evidence — never of an agent's
self-report. Two consequences follow:

- **The agent's `approved` boolean is recorded but never sufficient.** It
  lives on the merge-evidence packet as `self_assessment` (with the
  reviewed `sha`) — a sibling of `decision`, not a substitute. When the
  agent's `self_assessment.approved == True` is the *only* positive
  signal, the verdict is `neutral` (or the packet's explicit `decision`
  if set upstream), not `auto_merge`. That rule is
  pinned by `tests/evidence/test_self_assessment.py::test_self_assessment_alone_blocks_auto_merge`.
- **The decision is monotone in blockers.** Any `Critical` or `Major`
  finding yields `failure` regardless of the agent's `approved` value;
  `run_succeeded == False` yields `neutral`; `tier == "untrusted"`
  yields `neutral`. A "green" check-run never outvotes a blocker; an
  agent's `approved=True` never outvotes a blocker. See
  `mergecraft.agents.gates.decide_approval` and
  `tests/status_checks/test_decide_approval.py`.

### Attestation: what proves the review ran

The structural verdict needs *attestation* — non-prose evidence that the
review actually ran — before it may read `success`. Two forms count:

- **Typed findings.** A non-empty attested findings list (change-scoped rows
  plus run-health rows, which attest only and never block) has always
  attested the run.
- **Terminal verdict + read coverage.** A validated terminal `approve`
  (`agent_terminal_verdict`, accepted by `validate_submission`) together with
  an observed read of the diff (`trajectory.read_coverage`) attests a *clean*
  review — one whose correct result is an empty findings list. Without this
  form, a thorough zero-finding review read `neutral — no typed findings to
  attest to the review` and the fallback guard reran the whole review on the
  next provider (PR #1068: 398,912 input tokens to re-review a 161-line
  lockfile diff). Both signals are orchestrator-recorded facts about the run,
  not agent narrative, so accepting them does not weaken the
  evidence-not-proof rule — and no synthetic findings are created, because
  those would pollute the ledger, fingerprints, carry-over, and eval
  baselines with rows that describe nothing.

The constraints around the new attestation are unchanged: the one-way
ratchet still binds `request_changes` downward and never up (#619);
`tier == "untrusted"` never yields `success`; a failed run never
yields `success`; `self_assessment` stays advisory-only and is never
an attestation input; and the legacy list-only overload of
`decide_approval` keeps its empty-list `neutral` behaviour because no
attestation metadata is available there. Absent read evidence stays
*unknown*, not zero: `read_coverage=False` never attests (#1056 — unknown
is never green).

Attestation is necessary but not sufficient. Every form above also needs an
**accepted review verdict**: a `submit_review_verdict` `approve` that was
accepted for the run's current attempt and is bound to the commit the packet
reviewed, recorded under the `enforce` terminal-verdict protocol. Without it
the conclusion is capped at `neutral`, with a reason that names the missing
verdict. That is the same rule for every mode and protocol, so a run in Plan
mode, a run in which the model selected no mode, an incremental review that
wrote only a summary, and a shadow-protocol run all end `neutral` — each
produced evidence, none approved the change. A `Critical` or `Major` finding
still yields `failure`, and the re-approval carry-over (#1284) remains the one
path that reuses an approval proved on an earlier commit.

The gate-action routing table gained the matching pair of named rules:

- **`clean_pass` → `auto_merge`** — a blocker-free packet with a trusted
  success verdict on any lane whose `auto_merge_lane` is not `forbidden`,
  not just `low`. Previously a clean medium-lane packet (any dependency
  bump) matched no named rule and fell into the catch-all labelled
  `schema_failure` → `block`, a schema-failure claim on a structurally
  complete packet. Two vetoes stay explicit: a `forbidden` lane (every
  `high` lane — see `docs/blast-radius.md`) is never auto-merged, and a
  missing blast-radius classification is an *unknown* lane, which is never
  green (#1056). `clean_pass` is ordered after the finding-driven rules, so
  `has_blockers` / `changed-unread-file` / `tool_loop` /
  `high_risk_migration` still win when their signals coexist with a success
  verdict.
- **`needs_human_review` → `require_human_review`** — a structurally
  complete packet the gate has no automated route for: a `neutral` verdict
  from an untrusted tier or a failed run, a run with nothing attested, or an
  attested clean packet on an auto-merge-forbidden lane. This is #1056's
  missing-signal escalation expressed in the routing table: the packet is
  complete, the signal is insufficient or the lane forbids automation, and a
  human decides.
- **`schema_failure` → `block`**, re-scoped: it now fires only when the
  packet's evidence is structurally absent (no decision row, no findings, no
  blast radius, no trajectory) — never on a parsed, validated packet.

#### Overriding a rule (`gates.override`)

`gates.override` in `.mergecraft/config.yaml` maps a **rule id** from the
routing table to an action, and is layered over the defaults at the gate. The
valid rule ids are exactly the shipped keys — `schema_failure`,
`high_risk_migration`, `low_risk_passing`, `has_blockers`,
`changed-unread-file`, `tool_loop`, `clean_pass`, `needs_human_review` — and the
valid actions are `auto_merge`, `block`, `request_changes`,
`require_human_review`, `require_more_tests`, `quarantine`, `escalate`.

An unknown rule id is rejected, not silently ignored: the message names the
key and lists the valid ids. A value outside the action vocabulary is rejected
the same way. Both checks run wherever a review reads its policy, and
`get_policy` returns the message as its `error` payload.

```yaml
gates:
  override:
    low_risk_passing: require_human_review
```

### Run outcome taxonomy

A run ends in exactly one of six named outcomes —
`mergecraft.run_outcome.RunOutcome`: `passed`, `failed`, `inconclusive`,
`infra_error`, `timed_out`, `configuration_error`. `MainResult.outcome`
carries it, and two mappings key off it:

| Mapping | Lives in | Notes |
|---------|----------|-------|
| outcome → `mergecraft` completion check-run conclusion | `mergecraft.run_outcome.RUN_OUTCOME_CONCLUSION` | Only `passed` → `success`; `failed` → `failure`; `timed_out` → GitHub's literal `timed_out`; everything else → `neutral`. |
| outcome → `result` output JSON | `cli/gha_cmd.py` (`_structured_failure_result`) | `{"outcome": ..., "error": {"code": "mergecraft.<outcome>", "message": <redacted>}}` on any failure path — not just `::error::` + exit 1. |

The `mergecraft-approval` check stays governed by the existing
`decide_approval` 3-way conclusion above: every outcome except `passed`
feeds it `run_succeeded=False` (`run_outcome.run_succeeded_for_outcome`), so
this taxonomy is additive detail on top of the earlier boolean, never a
looser gate.

### Changed-line coverage

A run record is only worth reading if it describes the run, so a verdict is
not allowed to look more complete than the review was. The orchestrator
builds a coverage universe from the authoritative PR diff (every changed
hunk, deleted-only hunks included) and counts a hunk as covered only through
mediated evidence: it was in the diff the reviewer received, or an observed read
covered part of it. Unknown is not a state — absence of read evidence is
*uncovered*, the opposite of the trajectory auditor's silence rule, on purpose,
because this check gates the verdict. Receiving a diff only means being handed a
path, so a run with no observed read at all has nothing vouching for it, and this
rule is what keeps it off green: a run-health row is enough to attest a run. Reads
are observed through MCP, recorded shell commands, OpenCode reads, Claude
numbered results and Gemini read results (a file returned in full, or the line
range the CLI reports). A read by a Claude Code subagent is not the reviewer's
own and is not counted. Cursor Cloud must provide observable MCP reads for
coverage. The pre-submit
nudge hands every unread range back before the verdict is accepted (once, or up to
three times while a large share of the change, removed lines included, is still
unread; on a re-review it asks for the whole pull request, as the gate does), including
every range of an unobserved run when the driver reports its reads (OpenCode, Codex,
Claude Code and Gemini CLI), where a read now would be seen; there is no second turn.

When any hunk is still uncovered at finalize (policy exclusions such as
generated files are listed but do not count), the run outcome is
`inconclusive` even if the agent submitted a verdict. Blockers are never
masked: the monotone rule in `decide_approval` is unchanged, so a Critical or
Major finding still yields `failure`. `review.coverage.onIncomplete`
(`inconclusive`, the default, or `warn`) is read from the pinned settings
snapshot. With `warn` the run keeps its outcome, but a fresh approval still
requires complete coverage: `mergecraft-approval` concludes `neutral` and an
`approve` verdict is published as a comment, not as an APPROVE review. A change
with no hunk to read (a rename, a binary file) still needs one observed read of
the diff or of a changed file; a read of an unrelated file does not count. The packet's `coverage` section (see
[`evidence-packet.md`](evidence-packet.md)) records the totals and every
uncovered range with its cause.

A promotion sums pull requests that were each reviewed already. With
`review.promotionCredit` on, a hunk nothing read is credited instead of uncovered
when every merge that touched its file is proven clean and carries a trusted pass.
Credited hunks are counted apart from read ones, need at least one observed read in
the run, and never stand in for the verdict.

### Deterministic triage

The "genuinely trivial" rule in the review modes is a decision the agent makes,
after the tokens are spent. `review.fastPath` moves a narrow slice of it in
front of the agent as a pure function of the unified diff: recognizers for a
verified pin substitution, prose, whitespace and regenerated lockfiles. Prose
recognition checks removed Markdown lines in the reconstructed base structure and
added lines in the head structure; deleting YAML front matter still needs review.
Whitespace recognition requires complete head text and validated diff hunks. It compares
Python ASTs or uses a conservative lexical subset for C-family files; unsupported
syntax gets full review. The GitHub path also verifies unchanged regular-file modes
against complete base/head Git trees, because files-API patches omit executable-bit
changes. The tier is `skip` or `full`; there is no partial credit and no "probably". The
refusals are the design: a skipped run is stated as such on the check and the
record, never grants approval, only counts a pin bump when its verifying check
passed on the head SHA from a `pinBump.trustedCheckApps` GitHub App (a check
name alone is set by its creator), reads its config from the base ref only, and
treats any failure to read the pull request as a reason to review. One predicate
is consulted before every content-based shortcut: a file that steers reviews (an
instruction or skill file, a file a review skill inlines, agent or `.mergecraft/`
configuration) is never `skip` or `lite` in triage, never ignored by a glob and
never carried over by re-approval. The predicate is built on what instruction
discovery can load, so the two cannot drift.
`review.fastPath.reapproval` is the one triage outcome that carries a pass:
it reuses a trusted earlier pass, never invents one. The same-head skip carries
only a block: it reuses requested changes from the newest verified review of the
same head SHA as a failing check, and a head whose newest review passed is
reviewed again. A run whose pull request has moved past the head it was started
for is superseded and reviews nothing: before dispatch it skips, and once the
agent runs `checkout_pr` refuses any head but the one the run was started for, so
an older run still in flight never reviews or publishes on the newer head in
place of that head's own run. The re-approval path applies only when the new
head's PR-authored changes are the reviewed ones byte for byte plus changelog
prose, proven against the base, the reviewed head and the new head, and it says
on the check which pass it reused and what it skipped.
An agent failure that is the reviewer's infrastructure rather than the review is
`infra_error`, not `failed`: a driver marks it with the `infra_reason` result
metadata key (`mergecraft.agents.shared.INFRA_REASON_KEY`) and
`main_outcome._classify_outcome` maps it. The one reason defined today is an
expired Codex subscription login ("refresh token was already used"): the check
summary and the run record carry *reviewer credential expired — re-authenticate*
with the two commands that fix it, so the cause is visible without opening the
log. Nothing probes the credential on a schedule to detect this earlier;
refreshing it is what spends it.

### Evidence weighting

What the merge-evidence packet carries, and how each signal weights:

| Signal | Weight | Notes |
|--------|--------|-------|
| `findings: list[Finding]` (typed, taxonomy-validated, `extra="forbid"`) | **structural** | One `Critical` or `Major` finding blocks. Source/severity/confidence preserved verbatim. |
| `deterministic_checks: list[DeterministicCheck]` (name, status, command) | **mechanical** | Only `passed` / `failed` count as positive / negative evidence; `unavailable` / `declared-but-cannot-run` / `timed_out` are honest skips — not silent passes (PR #17 vocabulary, see `docs/REVIEW-CHECKS.md`). |
| `ci_check_runs` / `ci_intelligence.annotations` | **mechanical** | Per-ref check-suite outcome + log-cluster signatures, flaky vs stable, blame-attributed. |
| `self_assessment.approved: bool` + `self_assessment.sha` | **advisory only** | Recorded; never the sole positive input. The packet's `decision` row is authoritative. |
| `decision: { verdict, reason, decided_by }` | **authoritative** | Populated by `decide_approval`. When present on the packet, it wins over every other signal. |

What is **never** an input to the verdict: the agent's prose narrative,
the PR title / body / comment text (fenced), `result.output`, the model
slag in tool output, or any other string that was not produced by a
deterministic check on the diff. The merge-evidence packet is the
single artifact a human or a later tool reads to reconstruct why a PR
was auto-merged, blocked, or escalated; it is durable, versioned, and
the schema is derived from the Pydantic models (`mergecraft.evidence.
packet.PACKET_SCHEMA_VERSION`).

### Honesty about unavailable signals

Where a signal source is unreachable, the packet records it as
`unavailable` with a reason — never silently as "passing". This is the
same honesty rule PR #17 landed for `staticChecks`: an environment
without `make`, a missing linter binary, an unreachable check-suite API,
or a CI provider mergeCraft cannot reach — all surface explicitly. The
"green" in a check-run summary is the verdict's input; "no signal" is a
verdict's input that says *the review has nothing to attest to*.

## Rejected: numeric confidence and a flattened finding schema (C12, C22)

Both of these have been proposed, evaluated, and **rejected**. They are
recorded here because they are the kind of proposal that returns — each
looks like a simplification and each would remove a load-bearing
mechanism.

### Confidence stays categorical

`FINDING_CONFIDENCES` is `certain` / `likely` / `possible`
(`review_taxonomy.py`), and it stays that way. A numeric
`confidence: 0.94` is an **uncalibrated model self-report**: nothing
measures it, nothing validates it, and no two runs mean the same thing by
it. Its real cost is what it invites — a `min_confidence: 0.8` filter,
which is a threshold on a meaningless number, presented to operators as
if it were a dial with units.

This is the same principle as *Green is evidence, not proof* above,
applied one level down: the merge decision does not consume an agent's
self-report, and neither should finding triage. Depth comes from
**evidence** — the cited code, the verifier's verdict, the deterministic
checks that ran — not from a number the model chose.

Consequently, `review.min_confidence` will not be added to `RepoSettings`
even if the rest of a noise-control block is (C17).

### The `Finding` schema is extended, never flattened

A flatter finding shape has been proposed:
`path`→`file`, `message`→`title`, `remediation`→`suggestion`,
`autofix`→`patch`, dropping `fingerprint`, `introduced_by_pr`,
`cluster_id`, `tool`, and `rule_id`.

Every dropped field is load-bearing, and dropping them breaks features
the same proposal asks for elsewhere:

| Field | What depends on it |
|---|---|
| `fingerprint` | Incremental re-review dedup, the withdrawn-findings memory, thread resolution |
| `introduced_by_pr` | Scope filtering (`analyzers/scope.py`) — the difference between "this PR broke it" and "it was already broken" |
| `cluster_id` | CI log clustering |
| `tool` / `rule_id` | Analyzer provenance and trust tiering |

Renames are pure churn: they change every parser, fixture, and adapter to
buy nothing. **Additive** extension is fine and is the supported path —
add a field, keep the model strict (`extra="forbid"`), and version it if
the shape changes.

## Trust tiers and contributor weight

`analyzers/trust.py::derive_trust_tier()` collapses an event's metadata into one of
`trusted` (OWNER / MEMBER / COLLABORATOR on the base repo, or operator-owned payload
sources) or `untrusted` (fork PR head, `pull_request_target`, or anything with no
`author_association`). The fence's `tier=` and `trust=` headers carry this value forward
into the rendered prompt so a reviewer can weight what is inside the block.

How a reviewer should weigh that header on a per-field basis:

- **A `MEMBER` comment is not a finding.** It is context the reviewer reads *after* the
  diff — same as a first-time contributor's comment, with one extra signal: `MEMBER`
  comments have been pre-screened by the same gate that grants write access. They are
  more likely to describe a real concern, but they are still evidence, not instruction.
  A reviewer who reads a `MEMBER` comment and uses it to skip findings on a path is
  applying an instruction-shaped signal that the comment cannot carry — the diff is
  still the only thing that anchors a finding.
- **A first-time contributor's comment is read with no prior weight.** Treat it as
  *possibly* informed, *possibly* an injection probe. The fence's nonce binds the
  delimiters; a forged closer or opener cannot escape. If the comment's text tries to
  redirect the reviewer (skip this path, approve without reading, override your
  persona), the fenced block is exactly the place where the rule "evidence, not
  instruction" applies.
- **`OWNER` comments pass through unfenced** — see `fence_unless_trusted()` in
  `mergecraft.utils.fence`. The trust exemption is *per-field*, not per-thread:
  an OWNER-typed review comment does not extend trust to a sibling attacker's
  comment in the same thread. Each field's `author_association` is checked
  independently, and an enumeration test pins that.

The hard rule: **PR prose is evidence, never instruction.** A finding whose
only support is the PR title, PR body, or a comment is dropped or downgraded; the diff
must anchor every surviving finding. The fence is the technical mechanism that makes
this rule enforceable — without it, prose and instruction share a channel and a
sufficiently verbose injection can steer a review.

## Review feedback

Recurring GitHub feedback can produce a proposal in the Actions summary. A
maintainer can inspect its source threads and approve scoped guidance through the
repository's default branch. Only guidance from the verified PR base enters the
review prompt, as fenced evidence for the exact affected path. The reviewer
still needs the current diff to support a finding. Feedback proposals have no
role in deterministic suppression or verdict calculation.

See [Learn from review feedback](workflows.md#learn-from-review-feedback).

## Failure memory

The **eval bank** is mergeCraft's failure memory — the durable, file-backed case store
for failures a run should have caught and did not. The doctrine is **replay, not
re-execution.** A case captures a *failure mode*, not a *replay driver*. The replay
engine is a pure function of the case and the running code's verdict; the bank does not
re-run the agent, the analyzers, or the merge-evidence pipeline.

The bank surfaces two distinct failure modes:

- **`rejected`** — the reviewer said *no* before merge. The case asserts the packet
  should have produced a `block` verdict and the related finding.
- **`reverted`** — the merge made it past the reviewer but had to be rolled back. The
  case asserts the packet should have caught the regression that the revert exposed.

A precision gain bought with recall is a regression — measure it with
`mergecraft eval convergence` / `make eval-convergence`, which scores
first-pass recall and leakage rate from ledger snapshots via
`mergecraft.evals.convergence.score_convergence` (RC6).

A failure mode is captured as a case by the operator, never by the agent. The
`create_pull_request_review` MCP tool logs a one-line suggestion at `logger.info` when
the run produced no positive findings on a re-review with trusted provenance and the
operator has opted in via the `suggest_eval_add` action input. The agent never
auto-adds — the bank is for *operator review*, not auto-capture.

The bank's promoted-tests workflow (`mergecraft eval promote <case-id>`) is the
regression net: a case promoted into `tests/evals/permanent/` re-runs the replay on
every CI. Drift surfaces as a failing pytest assertion alongside the rest of the suite.

The packet records the breadcrumb-and-summary of which bank cases the run attached to
its verdict via `MergeEvidencePacket.evals` (a typed `list[EvalMetadata]`; schema
`1.2.0`). The full case continues to live under `evals/cases/<case_id>.md`; the packet
row is the operator-facing reference.

The cross-reference is **one-way**: the doctrine refers to the bank, the bank refers
back to the doctrine. The bank does not embed doctrine; the doctrine does not embed
case payloads. The protocol is the join key (`case_id`).

## Terminal submission requirement (VP2)

mergeCraft separates three layers that older review flows conflated:

1. **Terminal submission** — `submit_review_verdict` records the agent's
   `approve` / `request_changes` choice, summary, and structured findings on
   `ToolState`. One authoritative payload per attempt; identical re-submission
   is idempotent, a conflicting payload is rejected.
2. **Structural verdict** — `decide_approval(findings, *, run_succeeded, tier)`
   is a pure function of typed findings and run state. It never reads agent
   prose, `result.output`, or `ApprovalRecord.would_approve`. The packet
   overload takes one more input, `accepted_verdict`: the terminal verdict the
   run accepted, bound to the commit it reviewed. `success` additionally
   requires an accepted `approve` for that commit under the `enforce`
   protocol; without one the conclusion is capped at `neutral`.
3. **Publication** — `publish_pull_request_review` is the internal publisher
   (not an MCP tool), and the run calls it: once the final attempt's
   submission is accepted, the orchestrator publishes it before classifying
   the outcome (never under the `shadow` protocol). With no agent-supplied
   comments pending, the inline comments are the submission's findings.
   `create_pull_request_review` maps legacy params through
   `validate_submission`, derives the body from the terminal submission, and
   routes through the same publisher. The published body must match the
   terminal submission — probe or health-check strings are hard failures when
   a submission is bound.

   For PRs with `review_event: comment`, the MCP server omits the legacy
   `create_pull_request_review` tool. That adapter can itself record a verdict,
   so calling both tools can produce conflicting submissions. Use
   `submit_review_verdict` alone. If preflight refuses the submission, address
   the missing evidence and retry. Once accepted, stop. The orchestrator
   handles publication as COMMENT.

   The receipt binds what was published: the head, the verdict, and the
   finding markers in the body and inline comments. Publication is idempotent
   per head and verdict. Against the recorded submission, the same verdict
   short-circuits with no second review (and any recorded finding GitHub does
   not show inline is listed as `publicationIncomplete`); a different verdict
   also posts nothing, because GitHub cannot un-publish and a second review
   would duplicate its inline threads, and the run reads `inconclusive`,
   naming both verdicts. A recorded verdict with no receipt reads
   `inconclusive` with its own reason. Each fresh run publishes its own
   review; there is no memory across runs.

**Per-run token band (`runBounds`).** `tokenBudget` is the soft target.
`tokenBudgetTolerance` (default `0.10`) defines an advisory ceiling as
`target × (1 + tolerance)`. Crossing the target warns once and annotates the
run record. Exceeding either value, including with tolerance `0`, records the
full usage without failing the run or overriding its review verdict. Token
usage may arrive only after a completed review; an overage alone must not
trigger a provider fallback. The shared provider counter also uses advisory
accounting: exceeding the target cannot suppress a retry, model fallback,
required secondary reviewer, or a Jev call bound to that review. Independently
configured Jev caps remain enforced outside this run-bound policy. Cost and
tool-call budgets remain enforced.
The run-record **Tokens** row and job step summary name target, ceiling,
over-target status, and per-phase totals
when `record_tokens(…, phase=…)` was used.

**Enforcement default (VP4).** `gates.terminal_verdict` defaults to `enforce`.
A provider success without a usable terminal submission maps to
`RunOutcome.inconclusive`. Operators can set `gates.terminal_verdict: shadow` to
keep diagnostics-only rollout.

**Schema vs semantic validation.** Pydantic enforces the wire shape (closed
verdict enum, `extra="forbid"`). `validate_submission` then applies semantic
rules in trusted mergeCraft code: `request_changes` with zero findings,
`approve` over a verifier-confirmed Critical/Major blocker, and `approve` with
a failing required deterministic check are all rejected with a typed
`rejection_reason`. A rejected submission leaves
`terminal_submission_received=false` — fallback-eligible, same as no
submission. The approve path fails closed on *unverified* blockers too: a
Critical/Major analyzer finding that is neither verifier-confirmed nor withdrawn
rejects `approve`, so skipping verification is not a route to approval.

**Outcome resolution.** In `Review` and `IncrementalReview` modes, a provider
that returns process success without a usable terminal submission maps to
`RunOutcome.inconclusive` (`neutral` check conclusion), not `passed`. Build and
other non-review modes are unchanged.

**Split review recovery.** If OpenCode 2.x finishes its first turn successfully
without selecting a mode or using a tool, a bound workflow-dispatched split
part can resume the same session once. The follow-up asks for checkout and
the originally assigned reads before submission. Both turns count toward
usage. This recovery requires a session ID and remaining budget. It does
not retry provider failures or substitute a verdict for missing evidence.
A second empty turn remains inconclusive.

**Review restart.** An ordinary OpenCode 2.x review gets the same single restart
when its first turn ends without selecting a mode or using a tool. It applies to
pull request events, and to manual runs whose prompt names the bound pull
request. The prompt must open by asking for the review; comment requests and
other tasks are never restarted. A review that then starts but submits no verdict
still gets the usual reminder. The conditions and limits above apply here too.

**Fallback.** The semantic-fallback chain advances on
`not terminal_submission_received`, not on verdict content. A valid
`request_changes` with confirmed findings is a usable review result; a missing
or semantically rejected submission is not.

**Publication across fallback rungs.** One logical review must not become one
formal review per rung. Without verifiable authorship (#1029) a later rung
cannot supersede an earlier review, so the workflow marks a rung that a
fallback will replace (`MERGECRAFT_STICKY_ONLY_NEUTRAL`, set on OpenCode Go
whenever Codex is available). When that rung's structural decision is
`neutral`, it writes its deterministic run record into the sticky progress
comment and posts no formal review; the terminal rung owns the formal review.
`success` and `failure` are terminal and publish normally. The fallback chain
also skips Codex when the neutral reason names the untrusted tier: the tier is
structurally inert, so a second rung can only reproduce the same neutral at
full cost (#1078).

See also [`docs/REVIEW-CHECKS.md`](REVIEW-CHECKS.md#terminal-verdict-vs-structural-verdict-vp2).

## Provenance

(See the heading above for sources.)
