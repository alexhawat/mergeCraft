# Jev gate — judgment patterns

Design patterns for the pre-LLM screening gate in `src/mergecraft/jev/`. This
records the intended shapes for question packs, thresholds, and layering so they
are implemented deliberately rather than rediscovered.

The patterns are mergeCraft's own, but the judgments are not computed locally:
every Jev question is a call to TypeSafe's hosted System One API, so enabling
Jev sends review content to TypeSafe — see
[Data sent to TypeSafe](#data-sent-to-typesafe). The gate ranks and filters
units before (or alongside) the generative reviewer; it does not replace any
existing stage.

## Where this sits

```text
PR / local diff
  → analyzers (unchanged)
  → segment units
  → Jev screen + funnel        ← this document
  → policy: rank and annotate (shadow only — see below)
  → generative reviewer (always runs)
  → verifier on Critical/Major
  → publish
```

Unit segmentation is implemented in `jev/segment.py`; question construction in
`jev/questions.py`; scoring and routing policy in `jev/judge.py` and
`jev/policy.py`.

## Data sent to TypeSafe

Jev is off by default. A call leaves the machine only when `jev.enabled: true`
is set in `.mergecraft/config.yaml` (`mergecraft jev enable` writes it) **and**
`TYPESAFE_API_KEY` is set in the environment or the local `.env`. Without the
key, Jev records `credential_absent` and makes no call. The client
(`jev/client.py`) sends each call to TypeSafe's System One endpoint
(`https://api.typesafe.ai`, the `typesafe-sdk` default) with that key.

Each call carries the pack's question set plus a `state` object.
`filter_state_for_pack` drops every field the pack does not list in
`pack_registry.PACK_REGISTRY`. On the untrusted tier, string fields are wrapped
in a nonce fence before they are sent. The content is still sent, and nothing
is redacted, so a secret in the diff or the page reaches TypeSafe.

| Pack | Fields sent | Sent by | How often |
| --- | --- | --- | --- |
| `unit/v1` | `path`, `hunk` (the hunk text), `unit_id` | local review, Action PR review | once per changed hunk that no analyzer finding already covers |
| `evidence/v1` | `claim` (finding message), `section` (the finding's first cited evidence), `path`, `start_line`, `end_line` | local review, Action PR review | once per review and analyzer finding |
| `claim/v1` | `claim` (one prose claim from the rendered review), `findings_table`, `terminal_verdict` | local review, Action PR review | once per extracted claim |
| `lens/v1` | `diff` (the whole review diff) | local review, Action PR review | once per review |
| `risk/v1` | `diff` (excerpt of the PR diff) | PR review when `risk.mode: jev` | once per review before agent dispatch; may only **raise** the deterministic blast-radius lane |
| `criterion/v1` | `criterion`, `page` (observed page text) | `mergecraft verify-behavior` | once per acceptance criterion |
| `repro/v1` | `claim` (reproduction claim), `page` | `mergecraft verify-behavior` | once per run with a reproduction claim |

"Local review" means the offline review engine behind `mergecraft review` and
the `mergecraft mcp serve` review tool. A dry run makes no Jev call. "Action PR
review" means the GitHub Action's review (`mergecraft gha`) with
`TYPESAFE_API_KEY` in the workflow environment. On a local review the four
packs they share run after the generative review has finished. On the Action
they run whenever the run writes its run record: after a full review, a lite
review, or a run whose model verdict was not accepted, and on untrusted runs
too (fenced, still sent). `claim/v1` runs only when the run has a review body.
Their answer is an advisory section of the run record and never changes the
approval.
`align/v1` is registered, but no production path calls it.

The GitHub Action PR review (`mergecraft gha`) can call `risk/v1` before agent
dispatch. It requires `risk.mode: jev` in the PR base config, Jev and the pack
enabled, and `TYPESAFE_API_KEY` in the workflow environment. On an untrusted run
the client fences the diff excerpt as evidence. The pack can raise the
deterministic lane, and unavailable Jev results leave that lane in effect.

To limit what is sent, turn off single packs with `jev.packs` (for example
`mergecraft jev set packs.lens/v1 false` keeps the full diff local), lower
`jev.budgetTokens` (the run stops calling Jev once the budget is spent), or run
`mergecraft jev disable`.

## 1. Dimension question pack

Screen each unit against a fixed set of dimensions using typed true/false (or
probability) questions. Each question states explicitly what to **inspect**,
what to **ignore**, and gives short true/false examples, so the model cannot
wander into style nits.

| Dimension | Question intent |
|-----------|-----------------|
| Correctness | Concrete path to a wrong runtime result from the unit |
| Security | Weakened authorization, injection, secrets, or trust boundary |
| Reliability | Crash, race, leak, deadlock, or poor recovery |
| Compatibility | Breaks a caller, format, protocol, or public behaviour |
| Test gap | Important changed behaviour lacks targeted test evidence |

## 2. Staged funnel

Orchestration stays in code; the model only answers narrow questions.

```text
screen all units (parallel, capped concurrency)
  → keep signals above the screen threshold
  → profile top units (category / review priority)
  → follow top signals: pick evidence region → classify mechanism → score severity
  → optional owner / specialist routing above the routing severity
  → blocking vs comment policy at the blocking severity
```

Starting knobs, to be tuned against adjudicated findings rather than left
provisional:

| Knob | Starting point | Role |
|------|----------------|------|
| Screen threshold | ~0.7 | Drop weak dimension hits before expensive follow-ups |
| Max follow-ups | ~8 | Cap locate/score calls per run |
| Max profiles | ~5 | Cap file/unit profiling |
| Concurrency | ~3 | Bound parallel gate calls |
| Min location confidence | ~0.55 | Reject weak evidence picks |
| Routing / blocking severity | mid / high on a 0–3 rubric | Specialist route vs request-changes |

These numbers are starting points, not measured values. See
[Calibration status](#calibration-status).

## 3. Mechanism classification after evidence pick

Once a region is selected, ask a choice over concrete mechanisms for that
dimension — condition/state/data-flow, authorization/injection,
cleanup/concurrency — always including an explicit **no-issue** option, so a
high screen probability can still die when the evidence does not support it.

Severity is a separate score on a small rubric, not free text.

## 4. Independent questions, not one multi-option bag

Run independent questions per unit and per dimension. Folding many units into a
single choice makes the options compete for probability mass and suppresses
multiple true positives.

## 5. Policy and thresholds live in code

Vocabulary (dimensions, mechanisms, owners, rubrics) and numeric gates belong in
a pure config/domain module. Workflow code only sequences calls and applies
those numbers. Findings stay structured until the existing publisher turns them
into comments or checks.

## 6. One-way layering

Keep a strict dependency direction so the gate stays testable and does not grow
upward imports:

```text
cli / Action entry → review workflow → adapters (git, files, store) → domain (config, types, patch)
```

An import-direction check in CI — no upward imports, no cycles between entry
surfaces — is worth adding if this grows.

## 7. Honest scope

The gate does **not** replace deterministic analyzers, generative review
comments, the Critical/Major verifier, or multi-language symbol extraction.

Findings from this stage are structured signals, not proof of a defect, until
analyzers or the verifier corroborate them.

## Current enforcement status

Nothing in this document describes a gate that can block or skip work today.

`predict_jev_action` in `jev/policy.py` returns `enforced=False` unconditionally,
and its docstring states that the reviewer is never skipped. The configured gate
mode (`shadow` or `enforce`) is recorded in the prediction's metadata but is not
acted on — setting `enforce` does not enforce.

So the thresholds above govern ranking and annotation only. Treat any suppression,
skip, or fail-closed behaviour as future work, and do not configure a repository on
the assumption that this stage withholds anything from the reviewer.

## Per-model thresholds

A confidence floor that suits one decision model can be wrong for another: an
exploratory comparison (issue #1645) found that most of the accuracy gap between
two decision models disappeared once each had its own cutoff. So the floors can
be set per decision model, beside the shared `jev.thresholds` map:

```yaml
jev:
  thresholds:
    unit/v1.certain: 0.9        # every model, unless overridden below
  thresholdsByModel:
    jev-1.13.0:
      unit/v1.certain: 0.95     # only when jev.model is jev-1.13.0
```

`mergecraft jev set thresholdsByModel.jev-1.13.0.unit/v1.certain 0.95` writes the
same entry, and `mergecraft jev status` lists every override and whether it is
the one in use.

- A floor is looked up for the running `jev.model` first, then in
  `jev.thresholds`, then in the built-in default. A model with no entry, or an
  entry that leaves a floor out, reads the shared value.
- `thresholdsByModel` is empty by default, so nothing changes until an entry is
  added. It does not change which model runs: `jev.model` stays pinned, and an
  entry for another model id is stored but unused until that model is the pin.
- Keys are versioned model ids (a floating alias such as `jev-latest` is
  refused). Each entry may set `unit/v1.certain`, `unit/v1.likely`,
  `lens/v1.likely` and `evidence/v1.relation`, in `[0, 1]`, and `unit/v1.certain`
  may not end up below `unit/v1.likely` for any model.

No per-model value ships with mergeCraft, and none you add is calibrated: see
[Calibration status](#calibration-status). In particular, do not copy the
cutoffs from the exploratory run in issue #1645 into a config. They were fitted
on 40 items, 35 of them labelled by an agent.

## Calibration status

The thresholds above are unmeasured starting points. Calibrating them requires
findings labelled independently of the system under test, and the existing
corpus is agent-seeded — calibrating against it would be circular. That holds
for the shared floors and for every per-model override: a per-model cutoff
counts as calibrated only once it has been fitted on human-adjudicated labels
and its held-out accuracy reported with spread (issues #1645 and #736).

Until an independently adjudicated corpus exists, treat every number here as
provisional and do not describe the gate as calibrated. See
[`eval-methodology.md`](eval-methodology.md) for corpus provenance and issue
#140 for published precision/recall reporting.
