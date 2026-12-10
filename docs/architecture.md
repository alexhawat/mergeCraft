# Architecture overview

How a review run moves from a pull request event to a verdict, and which part of `src/mergecraft/` does each step.

**Audience:** contributor (maintainers and integrators)

This is a map, not a specification. Each stage links to the page that owns the
detail; the pipeline picture in the [README](../README.md#how-it-works) shows
the same flow without the code. Package names below are the directories under
`src/mergecraft/`. The Action and offline CLI drive the lifecycle through
`review/engine.py` and share reviewer preparation, dispatch, and outcome
resolution in `review/pipeline/`.

## One run, end to end

```text
event  ->  setup  ->  trust tier  ->  analyzers  ->  triage / skip gates
       ->  review agent(s)  ->  verifier  ->  typed findings
       ->  structural verdict  ->  publish (comments, checks, evidence packet)
```

| Stage | What happens | Where it lives | Runs in |
|-------|--------------|----------------|--------|
| Entry | The Docker Action starts `mergecraft.main`; the CLI's `mergecraft review` runs the same pipeline offline against a local diff and never posts to GitHub. | `main.py`, `cli/`, `offline_review.py`, `review/engine.py` | Action |
| Setup | Resolve the event payload, load settings, resolve credentials, assemble the model chain, build the tool context, check out the pull request, run the optional setup script. | `action/review_prep.py` (setup and credentials), `action/review_dispatch.py` (model chain, tool context, and setup script), `mcp/checkout.py`, `config/`, `prep/` | Action |
| [Trust tier](glossary.md#trust-tier) | Classify the run from the event and the code it would check out: a same-repository pull request is trusted; a fork or `pull_request_target` run is not. The tier decides secrets, tools and which analyzers may run. | `action/review_prep.py` (event binding), `config/trust_policy.py`, `analyzers/trust.py` (`derive_trust_tier`). See [workflows](workflows.md#security-model) and [trust policy](trust-policy.md) | Action |
| Gates | Skip when every changed file is ignored, and decide whether the change needs a full review at all. | `action/review_policy.py` (`_ignore_paths_gate`, `_triage_gate`, `_reapproval_gate`), `reapproval.py` | Action |
| [Analyzers](glossary.md#analyzer) | Run the deterministic tools that match the languages and trust tier, and normalize their output to findings. | `analyzers/` (manifests, registry, execution, SARIF); catalog in [ANALYZERS](ANALYZERS.md) | Action |
| Context (Action) | The run classifies the change and computes the [blast radius](glossary.md#blast-radius). | `context/instruction_discovery.py`, `context/repo_paths.py`, `classify/`, `requirements/`, `xrepo/` | Action |
| Repository map and call graph (CLI-only, `mergecraft context`) | Built on demand by the context command: the repository map, call graph and change graph, with operator and provenance views. | `context/symbol_index.py`, `context/call_graph.py`, `context/change_graph.py`, `context/operator.py`, `context/provenance.py` | CLI-only |
| Review agent | The model, run by a [harness](glossary.md#harness), reads the diff with a set of [lenses](glossary.md#lens) and records a verdict and findings through typed tools. Extra reviewers on the [roster](glossary.md#roster) run in their own dispatches. | `review/pipeline/dispatch.py`, `action/review_dispatch.py`, `review/offline_agent.py`, `review/roster_execution.py`, `agents/`, `modes/`, `mcp/`; see [agent roster](agent-roster.md) | Action |
| [Verifier](glossary.md#verifier) | A read-only second pass re-reads Critical and Major findings before publication. | `agents/verifier.py`; with `risk.mode: jev`, Jev's `risk/v1` pack can raise the blast-radius lane before the reviewer runs (`evidence/risk_resolve.py`); with `jev.enabled`, an advisory Jev screen of the diff, findings and review claims runs when the run record is written and never changes the approval (`jev/gha_advisory.py`) ([Jev gate patterns](jev-gate-patterns.md)); [REVIEW-DOCTRINE](REVIEW-DOCTRINE.md) | Action |
| [Typed findings](glossary.md#typed-finding) | One schema for analyzer and model findings: severity, location, evidence, scope. | `findings/`, `evidence/`, `review_taxonomy.py` | Action |
| Verdict | `mergecraft-approval` is a pure function of typed findings, run state and trust tier, never of prose. | `agents/gates.py` (`decide_approval`), `review_checks.py`, `review/pipeline/finalize.py`, `run_outcome.py`; [REVIEW-CHECKS](REVIEW-CHECKS.md) | Action |
| Publish | Inline comments, the `mergecraft` and `mergecraft-approval` checks, optional SARIF upload, the run record, and the [evidence packet](glossary.md#evidence-packet). | `action/review_finalize.py` (post-run validation), `action/review_publish.py` (checks and packet), `action/review_verdict.py` (formal verdict), `mcp/review_publish.py` (GitHub review and receipt), `mcp/review_body.py` (review rendering), `mcp/review_threads.py` (fixed finding threads), `action/review_record.py` (run record), `evidence/run_packet.py`, `utils/code_scanning.py` (SARIF) | Action |
| Behaviour verification (CLI-only, `mergecraft verify-behavior`) | Reproduces a bug or verifies acceptance criteria in a running app; the Action never runs it. | `verify/runner.py`, `browser/` | CLI-only |
| Screenshots (deferred) | Persisting a screenshot from a verification run is switched off until pixel redaction exists. | `verify/runner.py` (`_screenshots_allowed`) | deferred |

## Supporting packages

| Package | Role |
|---------|------|
| `config/` | Settings schema (`RepoSettings` and friends), precedence layers, trust policy. Security and runtime blocks reject unknown keys ([config failure policy](config-failure-policy.md)). |
| `agents/resolution/` | Credential detection in `credentials.py`, model chain construction and execution in `chain.py`, and model and harness selection in `runtime.py`. |
| `policy/`, `review_policy/` | Policy-as-code rules, scoping and enforcement ([policy evidence](policy-evidence.md)). |
| `memory/`, `evals/` | [Learnings](glossary.md#learnings), review memory, and the file-backed eval bank ([eval bank](eval-bank.md)). |
| `tracing/` | Optional span export to JSONL, Logfire or OTLP ([tracing](TRACING.md)). |
| `security/`, `reliability/`, `enterprise/` | Network-boundary and publication surfaces, redacted diagnostic bundles, self-hosted controls. The Action writes audit events inside its run container but does not keep them; the audit log stays under the local user's data directory on the machine that ran the CLI, and the support bundle and health inspection are CLI-only and experimental. |
| `mcp/`, `capabilities/` | The review-only tool surface shared by the public stdio MCP server and the reviewer's in-run MCP tools ([MCP](mcp.md)). The legacy publication tool is defined in `mcp/review.py`. |
| `verify/`, `browser/` | Behaviour verification ([verify-behavior](verify-behavior.md)); CLI only, and screenshots are disabled. |
| `cli/` | The Typer command tree; the generated reference is [cli](cli.md), and exit codes are in [EXIT-CODES](EXIT-CODES.md). |
| `friend/` | The local pipeline editor server (`mergecraft friend`): a loopback FastAPI app behind one request guard, one JSON router per feature, and the browser files it serves ([friend](friend.md)). |

## Repeated API reads within a run

Each GitHub client owns a `RunMemo` shared by its main and MCP event loops.
Workflow-run queries and artifact listings reuse matching repository/query
snapshots. The three base-policy readers share one parsed config per repository
and base SHA, including a stable fail-closed result when that config is missing,
unreadable, or invalid. Every consumer receives a copy. Providers without this
optional memo continue to read directly.

PR-file consumers share one bounded listing keyed by repository, PR number,
head SHA, base SHA, and pagination bounds. Live PR reads verify that identity
before reuse and after a new page walk. Checkout and verdict head checks remain
live. The initial PR payload supplies title, labels, and scope-body readers from
a separate run-context snapshot; those author fields never enter the narrowed
trust-binding event.

Workflow mutations invalidate workflow/artifact snapshots. Closing a client
ends the current memo generation and cancels its pending readers, including
invalidated producers still in flight. Reusing the client starts fresh; closing
only a temporary worker loop's transport preserves the run snapshot. Cancelling
one waiting consumer does not cancel a producer needed by another consumer.
Transport failures retain their existing retry behavior and are not cached as
successful listings.

## Boundaries that matter

- **Pull-request-controlled input is data.** `.mergecraft/config.yaml` and the
  analyzer configuration that a pull request changes do not apply to that
  pull request's own review; trust-sensitive settings are read from the base
  ([agent roster](agent-roster.md#trust-boundary), [REVIEW-CHECKS](REVIEW-CHECKS.md)).
- **Authority is separate from execution.** A model's `approve` is a record,
  not a publication; the run decides what to publish from typed findings.
- **Findings carry a scope.** `change` findings can block; `run` findings
  describe how the review executed and are advisory ([REVIEW-DOCTRINE](REVIEW-DOCTRINE.md)).

## See also

- [Review doctrine](REVIEW-DOCTRINE.md)
- [Evidence packet](evidence-packet.md)
- [Threat model](THREAT-MODEL.md)
- [Contributing: analyzers](CONTRIBUTING-ANALYZERS.md)
- [Cost](cost.md)
