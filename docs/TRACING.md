# Tracing — configuration, sinks, redaction, retention

> Status: **complete**. Batch A (W2) covers the config schema, canonical span
> model, local JSONL sink, and redaction boundary; Batch B (W4) wires the
> production span tree; Batch C (W6) ships the `stream-json` migration
> for per-tool / per-LLM spans; Batch D (W8) ships remote exporters, the
> optional extra, CLI / `action.yml` inputs, and complete documentation.
> Reference issue: [#56][i56].

[i56]: https://github.com/alexhawat/mergeCraft/issues/56

## Why a tracing block

mergeCraft runs are short-lived and an exhausted runner leaves nothing
behind. When a review is slow, wrong, or expensive, there is no record of
which model served it, which tools the agent called, or what was passed in.
This block writes a per-run span tree to local files (and, behind the
optional `tracing` extra, to remote exporters) so an operator can answer
"why was this blocked?".

A repo that does not declare a `tracing:` block sees identical behaviour,
identical performance, and zero egress — the default is off, and the
disabled path is a true no-op (no directory is created).

## Quick start: enable Logfire tracing

The shortest path from a fresh checkout to spans landing in Logfire:

```bash
# 1. install the optional extra (one time)
uv sync --extra tracing

# 2. run the auth command (validates the token, writes .env + gh secret)
mergecraft auth logfire

# 3. verify wiring (token is redacted in the table; experimental command)
mergecraft config tracing

# 4. ship a trace
mergecraft review --tracing --tracing-to logfire
```

`mergecraft auth logfire` accepts `--scope local|github|both` (default
`both`). `local` writes `MERGECRAFT_LOGFIRE_TOKEN` + `MERGECRAFT_TRACING_PROJECT`
into `.env`; `github` calls `gh secret set LOGFIRE_TOKEN` on the origin
repo; `both` does both. The validator probes
`GET https://logfire.pydantic.dev/api/v1/projects` (parity with the other
`auth` providers) and rejects the token on `401`/`403` before any state
changes. The `[tracing]` extra must be installed for spans to actually leave
the runner — the command prints a warning when the extra is missing but does
not auto-install (BYOK, convention 5).

For the GitHub Action, the workflow step should pass
`tracing-to: logfire` + `logfire-token: ${{ secrets.LOGFIRE_TOKEN }}` (the
`LOGFIRE_TOKEN` secret is the same value `auth logfire --scope github`
sets). The Action input `logfire-token` is exported to
`MERGECRAFT_LOGFIRE_TOKEN` **before** sink initialisation
(`export_tracing_env_from_action_inputs` in `action/inputs.py`) — an empty
or absent input does not clobber an already-set env var. The project label
is read from `MERGECRAFT_TRACING_PROJECT` or the YAML
`tracing.sinks[].project` field.

Rather than editing the workflow by hand, let the CLI write it:

```bash
# experimental command
mergecraft tracing logfire wire-workflow --step all --region eu   # dry-run diff
mergecraft tracing logfire wire-workflow --step all --region eu --apply
```

This inserts `tracing: "true"`, `tracing-to: logfire`, and
`logfire-token: ${{ secrets.LOGFIRE_TOKEN }}` into the step's `with:`, plus
`MERGECRAFT_TRACING_PROJECT` (and, with `--region`, `MERGECRAFT_TRACING_REGION`)
into its `env:`. `unwire-workflow` strips all of them.

### Data region

Logfire serves region-specific OTLP ingest hosts — `logfire-us.pydantic.dev`
and `logfire-eu.pydantic.dev` — and the resolver **defaults to `us`**. A write
token is regional: `pylf_v{N}_eu_…` belongs to the EU project and its spans are
rejected by the US host. Set the region explicitly whenever the token is not a
US one:

| Surface | How |
| ------- | --- |
| Local   | experimental `mergecraft tracing logfire enable --region eu` (writes `MERGECRAFT_TRACING_REGION` to `.env`) |
| Action  | experimental `mergecraft tracing logfire wire-workflow --region eu --apply` (writes it to the step's `env:`). The Action applies that env onto the logfire sink even when tracing is enabled via the `tracing` input rather than `MERGECRAFT_TRACING` |

Both paths converge on the same precedence layer
(`cli/tracing_precedence.py`) and the same resolver
(`tracing/resolve.py`), so the local `.env` shape and the workflow `env:`
shape carry identical meaning.

### The `[tracing]` extra in the Action image

The Action runs from `docker/Dockerfile`, which installs
`uv sync --frozen --no-dev --extra tracing`. Without that extra the sink
factory degrades a `logfire` / `otel` sink to `NullSink` with a warning
(`src/mergecraft/tracing/sinks.py`) — the workflow looks correctly wired and
exports nothing. If you fork the image build, keep the extra.

## Config schema

```yaml
tracing:
  enabled: true                # default: unset (treated as off); bool | null
  retentionDays: 30            # default: 30
  redaction: true              # default: true
  content: redacted            # default: redacted; off | metadata | redacted | full
  sinks:
    - type: jsonl_file
      path: .mergecraft/traces/
    # logfire and otel sit behind the [tracing] extra.
```

`enabled` is tri-state: `true`, `false`, or unset (`null`). Unset defers to
the next precedence layer and is **not** the same as `false`. On the Action
path the precedence is: `tracing` / `INPUT_TRACING` action input >
`MERGECRAFT_TRACING` env > YAML `tracing.enabled` > default (unset → tracer
off). See `src/mergecraft/action/inputs.py::apply_tracing_overrides`.

### Shorthand form

The shorthand `to: local_files` is normalised into the canonical `sinks`
list at parse time — exactly one shape exists downstream:

```yaml
tracing:
  enabled: true
  to: local_files              # expands to [{type: jsonl_file, path: .mergecraft/traces/}]
```

### Sink entry fields

| Field         | Type                | Notes                                           |
| ------------- | ------------------- | ----------------------------------------------- |
| `type`        | string (required)   | One of `jsonl_file`, `memory`, `logfire`, `otel`. |
| `path`        | string              | Directory for `jsonl_file` (default `.mergecraft/traces/`). |
| `tokenRef`    | string              | Name of the env var holding the token: `MERGECRAFT_LOGFIRE_TOKEN`, `LOGFIRE_TOKEN`, or `MERGECRAFT_TRACING_TOKEN_<NAME>`. |
| `project`     | string              | Project / namespace for `logfire`.              |
| `endpoint`    | string              | OTLP / collector endpoint (see [Remote sink destinations](#remote-sink-destinations-and-trust-tiers)). |
| `headers`     | map[string]string   | Optional headers for OTLP / collectors.         |

`tokenRef` is never inlined. `path` is repo-relative when the sink
operates inside the Action container. An `otel` entry may also set `region`
(`us` / `eu`) to declare where its endpoint stores data; a
[residency allow-list](#enterprise-controls-on-trace-export) needs it.

## Sink types

| Type         | Implementation           | Status         |
| ------------ | ------------------------ | -------------- |
| `jsonl_file` | `JSONLFileSink`          | Batch A (W2)   |
| `memory`     | `MemorySink`             | Batch A (W2)   |
| `logfire`    | OTLP exporter (one path) | Batch D (W8)   |
| `otel`       | OTLP exporter (one path) | Batch D (W8)   |
| `sqlite`     | deferred                 | not scheduled  |

### `jsonl_file` — daily rotation, 30-day retention

One JSONL file per UTC day, named `YYYY-MM-DD.jsonl`, written under the
configured `path`. Default retention is 30 days; `purge_expired()` removes
files whose mtime is older than the cap.

### `memory` — in-process only

Records every event in a `list`; available for tests and short-lived
fixtures. Nothing escapes the process.

### `logfire` / `otel` — one path

Both resolve to the same OTLP exporter behind a batch processor. The
remote sink contract is owned by W8.

## Redaction guarantee

Redaction runs **once**, **before** fan-out. Every event reaches every
sink through a `RedactingSink` wrapper around `MultiSink` — no sink is
ever reachable without going through the redaction boundary.

- The implementation **reuses** `src/mergecraft/utils/secrets.py`
  (`filter_env`, `is_sensitive_env_name`) and
  `src/mergecraft/analyzers/redact.py` (`redact_secrets`). No second
  matcher is implemented.
- A deny-key list (`authorization`, `cookie`, `api_key`, `secret`,
  `password`, `access_token`, `refresh_token`, `id_token`, `bearer_token`,
  `auth_token`) — case-insensitive — replaces matching attribute values
  with `<redacted>`.
- The shared helper applies to every string attribute value (recursively
  into nested dicts and lists) so `ghp_…` and `sk-…` substrings cannot
  escape.

## Payload cap

`TRACE_ATTRS_JSON_MAX_BYTES = 64 * 1024`. When any single string value in
an event's `attrs` exceeds the cap, the row is written with
`attrs = {"truncated": True}` instead. The row survives on disk and
downstream consumers see the marker rather than a missing or half-written
record.

## Retention

`retentionDays` (default `30`) governs `JSONLFileSink.purge_expired()`. Files
whose mtime is older than the cap are removed when the sink opens (or
explicit purge). A bound `enterprise.retentionDays` overrides it.

## Enterprise controls on trace export

The `enterprise:` block's `telemetry`, `allowedRegions` and `retentionDays`
apply to trace export:

- `telemetry: opt-out` is an accepted spelling of `telemetry: off`: both build no `logfire` / `otel` sink and have the same behaviour.
- A non-empty `allowedRegions` refuses a remote sink whose destination region
  is not allowed (the sink is skipped with a warning; the review continues).
  A `logfire` sink exports to its `region` (`us` by default), so the default
  sink is refused under `allowedRegions: [eu]`; a region is allowed when an
  entry equals it or starts with `<region>-` (`eu` matches `eu-west-1`). A
  `logfire` sink with an `endpoint` override, and an `otel` sink that does not
  declare `region`, have no known region and are refused under any
  allow-list. Model routing keeps its own residency check; analyzer and SCM
  traffic are not covered by this control.
- On an untrusted run these three values come from the operator side, never
  from the checkout under review. The source is the first of:
  1. the run-start tree on a `pull_request_target` run;
  2. the pull-request base of the event the run is bound to
     (`git show <base>:.mergecraft/config.yaml`), which for a comment or
     dispatch that names a pull request is that pull request's base;
  3. for the Action events `issue_comment`, `issues`, `schedule`,
     `workflow_dispatch`, `push`, `repository_dispatch`, `workflow_run` and
     `check_suite` — when the event has no pull-request base, or that base is
     not in the checkout — the commit the workflow ran from
     (`git show <GITHUB_SHA>:.mergecraft/config.yaml`). Only a full commit id
     is used, and the commit is read rather than the working tree.
     Pull-request events never use this source.

  When none of these can be established — the config cannot be read, the
  commit is not in the checkout (for example a shallow checkout of another
  ref), or there is no operator-side source at all, as in a local review of an
  untrusted clone or the experimental `mergecraft mcp serve` on an untrusted
  workspace — remote telemetry is off for the run: no `logfire` / `otel` sink
  is built, and local JSONL tracing is unaffected. Proxy and CA settings are
  never applied on an untrusted run.

## Limits

Two independent caps bound how much a single run can emit — both are guards
against a runaway, not budgets to plan around, and neither fails the run
when hit (convention 6).

| Cap | Constant | Value | Behaviour past the cap |
|---|---|---|---|
| Per-event `attrs` size | `TRACE_ATTRS_JSON_MAX_BYTES` (`src/mergecraft/tracing/cap.py:18`) | 64 KiB | `cap_event_attrs()` replaces `attrs` with `{"truncated": True}`; the row still lands. |
| Span count per run | `MAX_SPANS_PER_RUN` (`src/mergecraft/tracing/tracer.py`) | 10,000 | `Tracer.start_span()` keeps returning a span (so callers don't need to special-case it), but the span is suppressed — it never reaches the configured sink. Logged once at `warning` with the count on the first span past the cap, not once per subsequent call. |

10,000 is roughly 20x the realistic ceiling for a large review (one
`analyzer.run` per analyzer, one `tool.call` per tool invocation, one
`llm.call` + `provider.call` per turn), so it only fires on a genuine
runaway — a large PR review should never come close. If a legitimate run
does hit it, raise the `Final` constant; it is a single line to change.

## Behaviour guarantees

1. **Disabled is a no-op** (convention 9). A repo that does not enable
   tracing never touches the filesystem; the `attrs_source` callable on
   a `NullSink.emit` is never invoked.
2. **Tracing never fails the run** (convention 6). A sink that raises on
   `write` is caught and logged at `logger.warning`; the run continues.
3. **Optional extra.** `logfire` and `opentelemetry-*` are not base
   dependencies. `pip install mergecraft-action[tracing]` pulls them in;
   `make ci-resume` passes with them uninstalled (convention 5).
4. **No network in `make ci-resume`** (convention 8). Exporter tests
   target a fake transport.

## Remote sinks export reviewed-repo content

> Enabling a **remote** sink (`logfire`, `otel`) exports reviewed-repo
> content — the prompts the reviewer received, the tool inputs and
> outputs it produced, and the model's reasoning — to the configured
> endpoint, using the operator's token or API key. **BYOK** means the
> operator owns both the credential and the responsibility for what
> leaves the runner. Scope workflows at the GitHub Actions level
> (`if: github.event.pull_request.head.repo.fork == false`) when the
> reviewer should not exfiltrate fork-PR content.

The hard requirement is that the statement above appears plainly in this
document, so the operator sees it the first time they reach for a remote
sink. Repository config can still enable a remote sink, but it cannot choose
the credential or, on an untrusted run, the destination — see below.

## Remote sink destinations and trust tiers

- **`tokenRef` allow-list (every tier).** A `tokenRef` may only name
  `MERGECRAFT_LOGFIRE_TOKEN`, `LOGFIRE_TOKEN`, or a variable in the
  `MERGECRAFT_TRACING_TOKEN_*` family (case-insensitive). Any other name is
  not resolved: the sink logs a warning naming the reference and becomes a
  no-op (it does not fall back to `MERGECRAFT_LOGFIRE_TOKEN`). Where a
  repository `tokenRef` is ignored altogether (untrusted runs and sinks built
  with no review context, below), the reference is dropped before this check
  and the sink uses the operator's `MERGECRAFT_LOGFIRE_TOKEN`; the named
  variable is never read.
- **Untrusted runs.** On any tier other than `trusted` (fork PRs,
  `pull_request_target`), `endpoint` and `tokenRef` from
  `.mergecraft/config.yaml` are ignored, as is an `otel` sink's `region`.
  Destinations the operator supplies outside repository config are kept:
  `MERGECRAFT_OTEL_ENDPOINT`, `--otel-endpoint`, and the `otel-endpoint`
  Action input. A Logfire sink then exports to its region's ingest host with
  the operator's `MERGECRAFT_LOGFIRE_TOKEN`. A remote sink is built at all
  only when an operator-side source for the enterprise controls exists (see
  *Enterprise controls on trace export*); a local review of an untrusted
  clone has none, so it does not export remotely.
- **Trusted runs on a PR head.** When the run-start tree is the PR head (a
  same-repository `pull_request` run), a sink's `endpoint` / `tokenRef` is
  kept only when the PR base's `.mergecraft/config.yaml` declares a sink of
  the same type with the same values; otherwise it is ignored as above. A
  PR cannot introduce a new destination for its own review.

- **No review context.** A remote sink built with no review context bound —
  a library caller, an eval run, or the experimental `mergecraft mcp serve` —
  is treated like an untrusted run: `endpoint`, `tokenRef` and an `otel`
  sink's `region` from `.mergecraft/config.yaml` are ignored, and
  operator-supplied endpoints are kept. Supply the destination through
  `MERGECRAFT_OTEL_ENDPOINT` or `--otel-endpoint` there.

The settings scrub runs in `apply_trust_tier_to_repo_settings`, and sink
construction applies the same policy from the bound review context
(`mergecraft.tracing.sink_trust`), so an Action run that builds its tracer
before trust resolution is covered too.

## Content-capture policy for model payloads

Remote sinks export reviewed-repo content; the `content`
policy is the **level control** that decides how much of it leaves the
runner. It governs model payloads (prompts, completions, reasoning) via
`tracing/content.py`, with four levels:

| Level | Body | Metadata (`.chars` / `.bytes` / `.sha256`) | Use |
| --- | --- | --- | --- |
| `off` | — | — | Nothing is captured, hash included |
| `metadata` | — | ✓ | Counts + hash only — the untrusted-tier ceiling |
| `redacted` (default) | ✓, through the secret matcher (`analyzers.redact.redact_secrets`), capped | ✓ | Safe default |
| `full` | ✓, verbatim, capped only | ✓ | Local debugging |

Resolution (`resolve_content_capture(configured, trust_tier)`):
`MERGECRAFT_TRACING_CONTENT` env → the YAML `tracing.content` field → the
default `redacted`. The environment value must be one of the four levels —
an unrecognised value fails configuration (naming the variable, never the
value) rather than being ignored, so a typo cannot fall through to a more
permissive layer. An unrecognised **YAML** level still falls through to the
next step, ending at the default — fail safe, never `full`. Bodies are
byte-capped at the shared `TRACE_ATTRS_JSON_MAX_BYTES` budget and flagged
`.truncated`; `.chars` / `.bytes` / `.sha256` always describe the
**original** payload, so the hash detects prompt drift between two
runs even when neither shipped a body.

**Untrusted runs cap at `metadata` unless you opt in twice.** At any
trust tier other than `trusted`, a body-emitting level is lowered to
`metadata` **after** precedence resolution. `content: full` in YAML and
`MERGECRAFT_TRACING_CONTENT=full` both yield `metadata` on a fork-PR-shaped
run. The cap only ever lowers a level — `off` stays `off`, and nothing is
ever raised.

To ship prompt/completion bodies from an untrusted run to a sink **you
own**, set a second explicit **operator-owned** knob as well as a
body-emitting level. Fork-controlled `.mergecraft/config.yaml` on the PR
head cannot lift the cap — that file is attacker-controlled on a fork PR.

Operator-owned sources, in order:

1. Action input `tracing-export-untrusted-content: "true"` (workflow from
   the base on `pull_request_target`)
2. Env `MERGECRAFT_TRACING_EXPORT_UNTRUSTED_CONTENT=true` / CLI
   `--tracing-export-untrusted-content`
3. YAML `tracing.exportUntrustedContent: true` on a **trusted** run, or
   on the run-start snapshot of a `pull_request_target` job (the base
   checkout — not the fork HEAD after `checkout_pr`)

Source (3) is gated by the snapshot's own `operator_owned` provenance
(`RepoSettingsSnapshot.operator_owned`, set once when the snapshot is
captured, from the same event name that derived `trust_tier` — never a
second, independent read of `GITHUB_EVENT_NAME`). A snapshot with no
provenance, or one rebaselined after `checkout_pr` with no prior snapshot
to carry it forward from (a live load off whatever is on disk, which may
already be the fork's own HEAD), is never operator-owned — it falls
through to `None`, i.e. only (1) or (2) can lift the cap.

```yaml
tracing:
  enabled: true
  sinks:
    - type: logfire
      tokenRef: LOGFIRE_TOKEN
  content: full
  exportUntrustedContent: true
```

`content: full` alone still does not lift the cap — shipping a fork PR's
prompt text to a remote sink is the exfiltration path trust tiers exist
to close.

**Tool payloads follow the same level.** Tool span bodies from every driver
(claude, codex, gemini, and the MCP `tools/call` handler) — `tool.arguments`,
`tool.input`, `tool.output`, `tool.error_message`, `gen_ai.tool.input`,
`gen_ai.tool.output`, `gen_ai.tool.call.arguments`,
`gen_ai.tool.call.result` — are kept only when the run's review context
reports the `trusted` tier (redacted as described under *Cap and redaction
behaviour*). On every other span they are reduced at span close
(`mergecraft.tracing.tool_payload`): at `metadata` each is replaced by
`<key>.bytes` and `<key>.sha256` of the original, at `off` it is dropped. That
covers a non-trusted tier, an empty or unrecognised tier, and a span closed
with no review context bound at all (a library caller, or the experimental
`mergecraft mcp serve` run on its own). The same operator-owned sources lift
the cap. The MCP server thread runs in a copy of the context that started it,
so its tool spans follow the tier of the run that started the server.
Codex/Claude/Gemini CLI traces stamp the prompt mergeCraft
already built (the wire request is not visible to those harnesses);
OpenCode HTTP still sees the live request.

## Span tree (W4 — Batch B)

Every tracing-enabled run emits one **root span** (`mergecraft.run`) with
the run lifecycle, and a fixed set of **child spans** at the existing
seams. Spans carry `parent_span_id` pointers so the tree is reconstructible
from any sink's flat event stream. The root is the only span whose
`parent_span_id` is `None` — convention 9.

The Action and offline orchestrators own this root from the first point at
which resolved tracing settings are available until publication completes.
Model fallback reuses that active run root; calling the model-chain helper on
its own still creates one. MCP server tasks also receive an immutable
`trace_id` and root `span_id` through `ToolContext`, so a tool call remains in
the same tree even when task scheduling does not inherit Python context
variables. Disabled tracing carries no parent identity and stays a no-op.

```text
mergecraft.run                       (root; run_id, repo, pr_number,
                                       commit_sha, workflow_run_id, job_id)
├── mergecraft.prep                  (toolchain install: language servers,
│                                       linters, action deps)
├── mergecraft.analyzers.pipeline    (W7: detect, run, scope, cluster,
│    │                                  budget — analyzer fan-out)
│    └── analyzer.run  ×N            (analyzer.id, exit_code,
│                                       findings_count, duration_ms,
│                                       skipped, error)
├── agent.attempt  ×N                (per fallback entry; model.id,
│    │                                  agent.provider, agent.mode,
│    │                                  agent.cli_argv — redacted,
│    │                                  model.fallback_index, status,
│    │                                  error)
│    └── llm.call                    (wraps the agent attempt: duration,
│         │                            gen_ai.input.messages /
│         │                            gen_ai.output.messages when capture
│         │                            policy allows, plus token usage)
│         └── tool.call  ×N          (tool.name, tool.server — same trace)
└── mergecraft.publish               (finalisation: persist learnings,
                                        report status checks, emit packet)
```

### Attributes per kind

| Kind                          | Required attributes (issue §4)                                                                        |
| ----------------------------- | ---------------------------------------------------------------------------------------------------- |
| `mergecraft.run`              | `run_id`, `repo`, `pr_number`, `commit_sha`, `workflow_run_id`, `job_id` (correlation from env or kwarg) |
| `mergecraft.prep`             | (no required attrs beyond span defaults)                                                              |
| `mergecraft.analyzers.pipeline` | (no required attrs beyond span defaults)                                                             |
| `analyzer.run`                | `analyzer.id`, `analyzer.exit_code`, `analyzer.findings_count`, `analyzer.duration_ms`                |
| `agent.attempt`               | `model.id`, `agent.provider`, `agent.mode`, `agent.cli_argv` (redacted), `model.fallback_index`, `status` |
| `llm.call`                    | `cost.tokens_in`, `cost.tokens_out`, `cost.cache_read`, `cost.cache_write`, `cost.usd`                 |
| `tool.call`                   | `tool.name`, `tool.server`                                                                            |
| `mergecraft.publish`          | (no required attrs beyond span defaults)                                                              |

### Defaults and guarantees

- The default is **off** (convention 9). When `tracing.enabled` is `false`,
  `get_tracer_from_settings` returns a `NullTracer` whose `start_span`
  returns a `NullSpan` that short-circuits every emit — no sink is touched,
  no `attrs_source` callable is invoked, no directory is created.
- The tracer is **never on the critical path** (convention 6). Any
  exception inside an emit site is caught by `MultiSink.write` and logged
  at `logger.warning` with the sink type and message; the run continues.
- **Redaction runs once, before fan-out.** Every emit traverses a
  `RedactingSink` wrapper around `MultiSink`. The `MemorySink` that
  structural tests use also redacts on write, so test assertions and the
  production path see the same surface.
- **Correlation fields** are read from the `correlation` kwarg at the
  emit site if provided; otherwise they are derived from `GITHUB_*` env
  vars (`GITHUB_RUN_ID`, `GITHUB_REPOSITORY`, `GITHUB_PR_NUMBER`,
  `GITHUB_SHA`, `GITHUB_JOB`). Local dev runs that lack those vars get
  safe placeholders rather than `None`.

## Per-driver streaming coverage (W6 — Batch C)

The W6 read-loop migration replaces `subprocess.run(..., capture_output=True)`
with `subprocess.Popen` + a line-buffered `consume_stream` consumer that
emits a `tool.call` or `llm.call` span per event. The exact span surface
depends on what the upstream CLI emits; this table pins the version the
plan was authored against and the per-event coverage each driver
delivers today.

<!-- BEGIN:driver-pins -->
| Driver   | CLI version pinned        | Streaming flag                                | Coverage                                                                                  |
| -------- | ------------------------- | --------------------------------------------- | ----------------------------------------------------------------------------------------- |
| `claude` | Claude Code 2.1.358 | `--print --verbose --output-format stream-json` | **Per-event**: one `provider.call` / `llm.call` per API message (`message.id`), opened by its first `assistant` snapshot and closed once the `user` message answering its tool calls arrives; one `tool.call` per `tool_use` block, closed by the matching `tool_result` block (failed when `is_error`). `Read`/`Glob`/`Grep` paths also feed the read-boundary audit, which warns on a read outside the checkout and run tmpdir; a read of a large tool result the CLI saved in this session's own `tool-results` directory under its config dir is recorded but not warned about. Several snapshots of one message, or the same message also sent as streaming-API events (`stream_event`, with `--include-partial-messages`), make one span and count its tokens once. Authoritative usage from the final `result` event. |
| `codex`  | codex-cli 0.180.0 | `codex exec --json`                           | **Per-event**: one `llm.call` per `thread.started`; one `tool.call` per `item.started`/`item.completed`. Authoritative usage from the `turn.completed` event. |
| `gemini` | gemini-cli 0.70.0 | `-p <prompt> --output-format stream-json`     | **Per-event**: one `llm.call` per `init`; one `tool.call` per `tool_use`/`tool_result`. Final usage from the `result` event. |
| `opencode` | @opencode/cli 2.6.7 | `opencode run --standalone --format json` (1.x: HTTP via serve) | **Run-level only** — opencode's events are partial, so the driver degrades to a `run`-level span per `agent.attempt`. The HTTP polling path emits no NDJSON stream to consume. On 2.x, the opt-in [OpenTelemetry plugin](#opencode-plugin-spans) adds per-step and per-tool spans from inside the run. |
| `cursor` | (cloud)                   | n/a — Cursor Cloud HTTP polling               | **Run-level only** — no local streaming; the driver intentionally does not change its read path. |
<!-- END:driver-pins -->

Graceful degradation is the contract: a driver that cannot stream (or
whose CLI's event shapes are not granular enough) emits run-level
spans rather than failing. The `test_non_streaming_driver_degrades_to_run_level`
and `test_cursor_degrades_to_run_level` regression pins in
`tests/tracing/streaming/test_driver_degradation.py` enforce this.

Malformed events are skipped and counted: the consumer never raises on
a bad line. The counter is available via `StreamSpanAccumulator.malformed_event_count`
and the line is logged at `warning` level.

## Datadog LLM Observability

Datadog builds LLM Observability from OTel GenAI attributes and drops a span
with no `gen_ai.*` attribute. mergeCraft's OTLP export therefore stamps
`gen_ai.conversation.id` (the review's 32-hex trace id) on every span: each
review is one Datadog session, and pipeline spans (analyzers, phases, publish)
stay in the trace. Point the `otel` sink at `https://otlp.<site>/v1/traces`
with `OTEL_EXPORTER_OTLP_TRACES_HEADERS=dd-api-key=…,dd-otlp-source=llmobs`.

Datadog prices LLM spans only from its own model catalog, matched on the span's
provider and model; it does not read a cost attribute from the span. A model the
catalog does not list (for example `deepseek-v4.1-flash` via OpenCode Go) shows
`cost_estimate_status:skipped_unsupported_model_pricing` and no cost, whatever
mergeCraft exports. `gen_ai.usage.cost_usd` still carries mergeCraft's own cost
figure for backends that read it.

Datadog also flags any span without `gen_ai.operation.name` and
`gen_ai.provider.name`. When the sink sends `dd-otlp-source: llmobs` (and only
then), spans that lack them get defaults: the run root is `invoke_agent`
(`gen_ai.agent.name=mergecraft`), every other step is `execute_tool` named after
the span (`gen_ai.tool.name=mergecraft.publish`), and the provider is
`mergecraft`. Tool payloads move to `gen_ai.tool.call.arguments` and
`gen_ai.tool.call.result`, the names Datadog shows as a tool span's input and
output (every other attribute becomes a tag), and the per-process `session_id`
becomes `mergecraft.session_id` so it does not read as a second session. Other
backends get none of this, so their GenAI views do not list pipeline phases as
tool calls and their attribute names are unchanged. `gen_ai.conversation.id`,
`gen_ai.operation.name` on real agent/LLM/tool spans and `gen_ai.provider.name`
are standard OTel GenAI attributes and go to every backend.

## OpenCode plugin spans

OpenCode runs as a subprocess, so mergeCraft's own spans see one `llm.call` per
review attempt. On OpenCode 2.x the
[opencode-plugin-otel-v2](https://github.com/alexhawat/opencode-plugin-otel-v2)
plugin emits the inside of the run: an `opencode.session` agent span, one
`opencode.llm` span per model step (tokens, cost, cache, finish reason) and one
`opencode.tool.<name>` span per tool call. Its spans follow the OpenInference
conventions, which Logfire and Datadog LLM Observability both read.

The plugin is **opt-in and operator-only**: set `MERGECRAFT_OPENCODE_OTEL_PLUGIN`
to the plugin's package (a path to a checkout, or a package spec). Repository
config cannot enable it — a reviewed fork must not be able to load code into the
harness.

Review runs never load your global OpenCode config (each run gets an empty
`OPENCODE_CONFIG_DIR`), so a copy of the plugin listed there does not join the
review; the per-run entry is the only instance.

The plugin is loaded only if the code OpenCode will actually import reads
`captureContent`, whatever this run's content level: the entry its `package.json`
names (`exports["."]`, then `module`, then `main`) or the config module beside it.
An older or unknown copy would ignore the option and could export every body
unredacted, so it is skipped with a warning. So is a checkout whose source was
updated but whose `dist/` build was not, a plugin with no resolvable entry, and a
bare package spec, which cannot be checked.

When it is set and tracing exports to an `otel` or `logfire` sink, each OpenCode
2.x run gets a per-run plugin entry (in `OPENCODE_CONFIG_CONTENT`, replacing any
global entry for the same package) that:

| Option | Value |
| --- | --- |
| `endpoint` | The active OTLP sink's endpoint, without `/v1/traces` |
| `otlpHeaders` | The sink's headers — or, for an `otel` sink with none, `OTEL_EXPORTER_OTLP_TRACES_HEADERS` / `OTEL_EXPORTER_OTLP_HEADERS` — as `{env:…}` references; values travel in `MERGECRAFT_OPENCODE_OTLP_HEADER_<n>` env vars and never reach the config file on disk. Env headers are URL-decoded first, as the Python OTLP exporter decodes them; a header whose decoded value holds `,`, `"`, `\` or a line break cannot be forwarded intact, and the plugin is not enabled |
| `redactValues` | `{env:…}` references to every forwarded header value, plus the bare credential of a `Scheme credential` value, so a credential echoed into a prompt or tool body is masked even when it has no secret-looking name or prefix |
| `resourceAttributes` | `service.name` of the sink (`mergecraft-otel` / `mergecraft-logfire`) |
| `traceparent` | The active `mergecraft.agent.run` span, so the plugin's spans nest under it in the review's trace |
| `captureContent` | From the [content-capture policy](#content-capture-policy-for-model-payloads), after the untrusted cap: `off` → `off`, `metadata` → `metadata`, `redacted` / `full` → `full` (bodies through the plugin's secret redaction) |
| `logsEnabled`, `disabledMetrics` | Off — traces only |

An untrusted run therefore exports the span structure, token counts and costs,
but no prompt or tool bodies, unless the operator-owned
`exportUntrustedContent` knob lifts the cap. OpenCode 1.x runs never load the
plugin. With tracing off, or a `jsonl_file`-only sink, the variable has no
effect.

## Provider and HTTP spans (T2)

Every outbound provider request surfaces as a `provider.call` row with
the transport family on it (`provider.transport_family` is one of
`anthropic` / `responses_api` / `chat_completions`). The driver's
existing `llm.call` span becomes a child of `provider.call`, and every
outbound `httpx` call the driver made (e.g. the OpenAI-compatible
custom-provider POST) becomes a grandchild via `instrument_httpx`.

The Logfire tree therefore matches the sevn reference shape:

```
agent.attempt
├── provider.call  (provider.transport_family=...)
│   ├── http.client.request  (http.method, http.url-redacted, status)
│   └── llm.call             (model.id, cost.*, gen_ai.usage.*)
├── tool.call
└── ...
```

- **When does `provider.call` fire?** Once per upstream API request.
  Claude fires on a message's first `assistant` snapshot (or `message_start`)
  and closes when its tool calls are answered (or on `message_stop`); Codex on
  `thread.started` / `turn.completed`; Gemini on `init` / `result`. The
  span exists so Logfire groups rows by transport family.
- **When does `http.client.request` fire?** Once per outbound `httpx`
  `send()` on a wrapper mergeCraft constructed (no global monkey
  patch). The wrapper installs on the two `httpx.AsyncClient` instances
  `agents/opencode_serve.py::prompt_session_http` and `agents/opencode.py::_run`
  use for the custom OpenAI-compatible provider path, the only httpx
  sites in the repo.
- **`http.url` is always redacted inline** (see the URL redaction
  table below).

### URL redaction table

`mergecraft.tracing.redaction.redact_url(url)` masks credential-shaped
fragments while preserving the URL shape. Applied in order; first
match wins per region:

| Pattern | Before | After |
|---------|--------|-------|
| Telegram bot token | `https://api.telegram.org/bot123456:ABC/sendMessage` | `https://api.telegram.org/bot<redacted>/sendMessage` |
| Basic auth | `https://u:pw@example.com/path` | `https://u:<redacted>@example.com/path` |
| Query token (`api_key`, `access_token`, `token`, `key`, `secret`) | `https://example.com/v1/messages?api_key=sk-abc&x=1` | `https://example.com/v1/messages?api_key=<redacted>&x=1` |
| Bearer header value | `Bearer ghp_longtoken123…` | `Bearer <redacted>` |
| Embedded `sk-` / `ghp_` / `eyJ…` substring | `…sk-abc123def…` | `…<redacted>…` |

The literal marker is `mergecraft.tracing.redaction.REDACTED = "<redacted>"`.
The URL stays parseable (`urllib.parse.urlparse` round-trips on every
shape), and non-token query parameters are preserved so the path-based
grouping in Logfire's row inspector keeps working.

## Tool call attributes (T1)

Every `tool.call` span carries the request/response byte counts,
`exit_code`, error class/message, and input-key list sevn splits across
`tool.invoke` / `tool.complete`. The shape is additive on the post-#137
tree (one enriched `tool.call` span, not sevn's `tool.invoke` /
`tool.complete` split) so the existing `tool.name` / `tool.id` /
`tool.server` / `gen_ai.*` attrs remain on the same row. The
`src/mergecraft/tracing/_tool_attrs.py` helpers expose the open-side
`enrich_tool_request` and the close-side `enrich_tool_response`
(W4 / M1 split the legacy single `enrich_tool_call_attrs` into two
single-purpose calls), plus `emit_verb_subevent` so the three drivers
(`claude` / `codex` / `gemini`) and the MCP `tools/call` handler all
emit the same shape.

### `tool.call` attributes

| Attribute | Type | Example | Source |
|-----------|------|---------|--------|
| `tool.name` | str | `"browser"` | existing — preserved |
| `tool.id` | str | `"tool-claude-1"` | existing — preserved |
| `tool.server` | str | `"claude"` / `"codex"` / `"gemini"` / `"mergecraft"` | existing — preserved |
| `tool.input` | dict / str | `{"q": "hello"}` / `"codex-input"` | existing — preserved |
| `tool.output` | any | `"claude-output-text"` | existing — preserved |
| `tool.arguments` | dict | `{"q": "hello"}` | T1 — request-side raw args (MCP server) |
| `tool.argument_count` | int | `1` | T1 — request-side count |
| `tool.argument_bytes` | int | `15` | T1 — request-side JSON-encoded size |
| `tool.input_keys` | list[str] | `["q"]` | T1 — sorted key list (dict input only) |
| `tool.input_bytes` | int | `15` | T1 — driver-side request byte count |
| `tool.exit_code` | str | `"ok"` / `"error"` | T1 — success / failure marker |
| `tool.result_kind` | str | `"text"` / `"json"` / `"image"` / `"list_of_blocks"` / `"unknown"` | T1 — MCP server success path |
| `tool.result_bytes` | int | `18` | T1 — MCP server success path |
| `tool.output_kind` | str | `"text"` / `"json"` / `"image"` / `"list_of_blocks"` / `"unknown"` | T1 — driver-side response classification |
| `tool.output_bytes` | int | `18` | T1 — driver-side response byte count |
| `tool.error_class` | str | `"RuntimeError"` | T1 — failure path only |
| `tool.error_message` | str | `"tool kaboom: …"` (redacted + capped) | T1 — failure path only |
| `gen_ai.operation.name` | str | `"execute_tool"` | existing — preserved |
| `gen_ai.tool.name` | str | `"browser"` | existing — preserved |
| `gen_ai.tool.call.id` | str | `"ab12cd…"` | existing — preserved |
| `gen_ai.tool.input` | str | `"<redacted>"` | T1 — `redact_tool_payload` of the input |
| `gen_ai.tool.output` | str | `"<redacted>"` | T1 — `redact_tool_payload` of the output (success or error message) |

### Verb sub-events (`tool.browse` / `tool.search` / …)

Known-verb tools — `browser`, `search`, `read_file`, `write_file`,
`run_code`, `load_tool` — also emit a verb-specific child span on the
`tool_result` / `item.completed` close event. The mapping is the closed
`KNOWN_VERB_TOOLS` dict in `src/mergecraft/tracing/_tool_attrs.py`:

| Tool name | Child span kind |
|-----------|----------------|
| `browser` | `tool.browse` |
| `search` | `tool.search` |
| `read_file` | `tool.read` |
| `write_file` | `tool.write` |
| `run_code` | `tool.run_code` |
| `load_tool` | `tool.load_tool` |

The child span's `parent_span_id` is the parent `tool.call`'s `span_id`,
and its attrs mirror the parent's so Logfire's row inspector still has
full context for each verb row. Lifecycle: opened on the close event,
closed immediately — no new bookkeeping state. Tools outside the closed
set (a hypothetical `frobnicate`) emit only the parent `tool.call` and
no child.

### Cap and redaction behaviour

`tool.arguments` is capped at `TRACE_ATTRS_JSON_MAX_BYTES` (64 KiB) via
the existing `cap_event_attrs` path: a value past the cap collapses
the row's `attrs` to `{"truncated": True}` so the JSONL line stays
parseable. `tool.output` is stringified + redacted via
`mergecraft.tracing.redaction.redact_tool_payload(payload)` — the helper
runs `json.dumps(default=str)` on non-str values, caps at 64 KiB
(keeping a head slice followed by `… <truncated N bytes>` on overflow), and pipes the result through
`redact_secrets` so embedded tokens (`ghp_…` / `sk-…` / bearer headers)
cannot escape onto the span. The same helper replaces the local
`_truncate_tool_payload` copies in `agents/claude.py` and
`agents/codex.py` so every driver + the MCP server share one source of
truth.

## One trace per run (T3)

Each Action or offline review owns a tracer and a span budget. The
`mergecraft.run` root and its child spans share an OpenTelemetry `trace_id`,
which Logfire uses to group the run's preparation, analyzer, agent, tool,
and publication spans.

### How the trace ID is assigned

A new review uses a nonempty `MERGECRAFT_TRACE_ID` when supplied. Otherwise,
it generates a fresh `uuid.uuid4().hex` without writing it to the process
environment. `MERGECRAFT_TRACE_SESSION_ID` and `GITHUB_RUN_ID` supply session
and workflow correlation for review runs. Standalone tracer lookups
outside a review lifecycle still use the legacy `resolve_trace_id()`
precedence.

Nested model fallback attempts reuse the active review's tracer. Detached
MCP requests carry the review root's trace ID and span ID. The active run
registry matches both identifiers so concurrent reviews with the same
explicit trace ID keep their own root and span budget. A shared explicit
ID groups those reviews under one trace in Logfire, with a separate root
for each review.

### How Logfire groups by it

`OTLPSink.write` rewrites the OTel `trace_id` on the produced span via
`SpanContext(trace_id=otel_trace_id, …)` (the same private `_context`
field the OTel SDK uses internally). The recording-processor test seam
captures the rewritten `trace_id` so the Logfire-grouping contract is
observable through the existing surface. The
`otel_bridge.attach_trace_context` context manager does the same on the
OTel **context** side, so any nested OTel auto-instrumented operation
(e.g. an `httpx` call inside a tool) inherits the same `trace_id`
without the caller having to know about mergeCraft's tracer. The
`attach_trace_context` integration in
`agents/_stream_consumer.py::consume_stream` wraps the handler call so
any nested OTel operation inside an agent's per-event handler inherits
the run's trace.

## Three identifiers: review.id, trace_id, review.correlation_key (OB1)

One logical review fans out into several processes: the orchestrating run
plus one spawned agent CLI per subagent. Three identifiers — not two —
describe that shape:

| Identifier | Scope | Source |
| --- | --- | --- |
| `review.id` | **One logical review**, across every process and agent run | `tracing/review_context.py::resolve_review_id()` — `MERGECRAFT_REVIEW_ID` inherited verbatim, else a fresh `uuid4` per review |
| `trace_id` | **One review run by default** | `get_tracer_from_settings(..., new_run=True)` — see *One trace per run (T3)* above |
| `review.correlation_key` | **Every attempt at one commit** — deliberately collides | `correlation_key_for()` — deterministic `sha256(repo\|pr\|head_sha)` |

Filter by `review.id` to find the logical review across processes. In the
orchestrating process, its nested agent attempts share the active review
trace. Filter by `review.correlation_key` to find every review of the same
commit. A local patch review omits this key because it has no repository,
PR, and head SHA to derive it from.

### How the identity travels

- **Within a process:** both entry points — the CLI
  (`offline_review.py::run_offline_diff_review`) and the Action
  (`main.py::main`) — bind a frozen `ReviewContext` via
  `bind_review_context(...)`. `Span.close()` reads the bound context at
  **close time**, so a context bound after the tracer was built still
  reaches spans that are already open. Merge precedence: tracer baseline →
  review context → lazy `attrs_source` → explicit `set_attribute`.
- **Across the process boundary (O2):** `agents/shared.py::spawn_agent_cli`
  — the single choke point for all five drivers — exports
  `MERGECRAFT_REVIEW_ID` + `MERGECRAFT_REVIEW_CORRELATION_KEY` into the
  child env via `setdefault`, after the privilege-drop env patch. A
  driver-pinned value wins; a fail-closed `setpriv` error still surfaces
  first. The child's `resolve_review_id()` then inherits the parent's
  review verbatim.
- **Baseline attrs (O3):** `baseline_run_attrs()` stamps every span with
  `mergecraft.version`, `mergecraft.run_id`, `mergecraft.trust_tier`, and
  the VCS/CI fields (`vcs.repository.name`, `vcs.change.id`,
  `vcs.revision`, `ci.workflow_run_id`, `ci.job_id`) so a span can say
  which build and which change produced it. The `Tracer` carries them in a
  `baseline_attrs` field with `repr=False`.

## What's next

| Batch | Wave  | Scope                                                |
| ----- | ----- | ---------------------------------------------------- |
| C     | W6    | `stream-json` migration for per-tool spans            |
| D     | W8    | `logfire` + `otel` exporters, CLI / action inputs, complete docs (DONE) |

## Self-hosted endpoints

The `otel` sink accepts any OTLP/HTTP collector URL. The token / API key
travels as an `Authorization: Bearer …` header; the `headers` map on the
config entry can carry extra static headers for proxies, tenants, or
custom routing.

```yaml
tracing:
  enabled: true
  sinks:
    - type: otel
      endpoint: https://otel.internal.example.com:4318/v1/traces
      headers:
        x-tenant: mergecraft
```

For Logfire, the endpoint is the region-aware OTLP/HTTP ingest URL —
`https://logfire-us.pydantic.dev/v1/traces` (US) or
`https://logfire-eu.pydantic.dev/v1/traces` (EU), selected by the sink's
`region` field (default `us`). The `project` field is informational only;
Logfire routes spans by the token itself, so no `x-logfire-project` header
is sent. The token is resolved through `tokenRef` — see *Token
resolution* below.

## Token resolution

`logfire` tokens are referenced by name, never inlined. The factory
resolves a `tokenRef` against `os.environ` at run time; when the
reference is unset, the resolver falls back to the canonical
`MERGECRAFT_LOGFIRE_TOKEN` env var. Only tracing token names resolve
(`MERGECRAFT_LOGFIRE_TOKEN`, `LOGFIRE_TOKEN`, `MERGECRAFT_TRACING_TOKEN_*`);
a `tokenRef` naming any other variable makes the sink a no-op. The resolved value is held in
runtime memory only — it never appears in config dumps, YAML
round-trips, or the experimental `mergecraft config tracing` output. The CLI
renders the value as `*** (redacted)` even in the table form.

When the token cannot be resolved, the sink is constructed but emits a
warning and degrades to a no-op for the network path. The local
`jsonl_file` sink (when configured) keeps writing.

On the Action path, tracing enabled with `tracing-to: logfire` but no
resolvable token also surfaces in the **job step summary** and run record
via `collect_tracing_warnings_for_summary()` — a configured-but-inactive
Logfire sink is no longer silent. The warning names `logfire-token`,
`INPUT_LOGFIRE_TOKEN`, and `MERGECRAFT_LOGFIRE_TOKEN`.

## Action inputs

`action.yml` exposes tracing inputs so a consuming repo can wire tracing
without touching `.mergecraft/config.yaml`:

| Input                                | Maps to                                              |
| ------------------------------------ | ---------------------------------------------------- |
| `tracing`                            | `tracing.enabled` (overrides config)                 |
| `tracing-to`                         | `tracing.to` shorthand (overrides config)            |
| `logfire-token`                      | resolved logfire token (held at runtime only)        |
| `otel-endpoint`                      | `tracing.sinks[].endpoint` for the `otel` sink type  |
| `tracing-content`                    | `tracing.content` (`off` / `metadata` / `redacted` / `full`) |
| `tracing-export-untrusted-content`   | operator lift of the untrusted content cap (env / Action; fork HEAD YAML cannot) |

The Action wraps `${{ secrets.LOGFIRE_TOKEN }}` into `logfire-token`
so the secret never appears in the workflow file.

A `tracing-to` value outside `local_files` / `logfire` / `otel` is a
configuration error, like a mistyped `tracing` flag. With tracing on, the Action
ends the run as `configuration_error` and the CLI exits with the configuration
code, with a message naming the variable (`INPUT_TRACING_TO`,
`MERGECRAFT_TRACING_TO` or `--tracing-to`) and the value. With tracing off the
value changes nothing about the run, so it is ignored and a warning names it.

The experimental `mergecraft config tracing` lists the config files it read, the same set
`mergecraft doctor` and the experimental `mergecraft config explain` use (the committed
`.mergecraft/config.yaml`, `config.local.yaml` off CI, or `MERGECRAFT_CONFIG`
when it names an existing file), and says so when `MERGECRAFT_CONFIG` names a
file that is missing.

## CLI surface

```text
# experimental commands
mergecraft review --tracing|--no-tracing [--tracing-to <shorthand>] \
                       [--trace-dir <path>] [--logfire-token -] \
                       [--otel-endpoint <url>] \
                       [--tracing-content off|metadata|redacted|full] \
                       [--tracing-export-untrusted-content]
mergecraft config tracing     # render resolved state with token redacted
```

The precedence order is **CLI flag > env var > `.mergecraft/config.yaml`
> default (off)**. `--no-tracing` wins over any lower-precedence
`true`, and so does an explicit `MERGECRAFT_TRACING=false` when no CLI flag
is given: an explicit `false` is not the same as unset, and the live sink
never re-enables from a repository `enabled: true` (on the Action path the
`tracing` input still sits above the env var). The full table is asserted by
`tests/tracing/exporters/test_cli_precedence.py` and
`tests/tracing/exporters/test_operator_disable_precedence.py`.

The experimental `mergecraft config tracing` does **not** require the `tracing` extra
— it operates on resolved settings, not on the live exporters.

## Artifact upload

The Action writes local traces under `.mergecraft/traces/`. A typical
workflow ships them out of CI with `actions/upload-artifact@v4`:

```yaml
- uses: alexhawat/mergecraft@<ref>
  with:
    tracing: "true"
    tracing-to: local_files
- uses: actions/upload-artifact@v4
  if: always()
  with:
    name: mergecraft-traces
    path: .mergecraft/traces/
```

`if: always()` ensures the artifact is uploaded even when the review
exits non-zero — the trace is the most useful when the run failed.
The path is `.mergecraft/traces/` by default; override with the
`trace_dir` config field or the `--trace-dir` flag.

## Structured logs (operator debugging, #33)

Tracing owns spans; default Loguru output stays human-readable. For
correlation fields in the log stream itself (without enabling tracing),
opt into JSON:

```bash
export MERGECRAFT_LOG_FORMAT=json   # or LOG_FORMAT=json
# optional: LOG_LEVEL=DEBUG
```

When JSON is on, each record includes bound context when available:

| Field | Source |
|-------|--------|
| `run_id` | `GITHUB_RUN_ID` (bound in `main`) |
| `repo` | `owner/name` for the run |
| `pr` | pull-request number when the event carries one |
| `phase` | coarse run phase (`setup`, …) |

Bind or refresh fields from code with
`mergecraft.utils.log.bind_run_context(...)`. Use tracing (above) when you
need model/tool span trees; use JSON logs when you need a grep-friendly stream
of the same run on the runner console or log drain.

## Agent stream log surface (plan 13 W6–W7)

This section is **not** tracing spans — it is what operators see on the Actions
console while the reviewing agent runs.

| Before (plan 13) | After |
|------------------|-------|
| Loguru → stderr, stream echo → stdout — unsynchronised writers, interleaved mid-line | One writer: Loguru with `enqueue=True`; stream renderer emits through the same sink |
| Full provider NDJSON dumped to stdout on every stream event | Human-readable lines from `agents/stream_render.py` (`emit_rendered_stream_line`) |
| Forensic detail only in a masked, interleaved dump | Evidence packet `trajectory` built from MCP tool state (see [`evidence-packet.md`](evidence-packet.md)) |

**Raw NDJSON is not the default log surface.** `consume_stream` still parses each
line for spans and trajectory, but operator-facing output is rendered. The raw
line is logged at `DEBUG` only when `is_debug_enabled()` is true:

- `LOG_LEVEL=debug`, or
- `ACTIONS_STEP_DEBUG=true` (GitHub Actions step debug)

Until plan 12's artifact upload lands, raw NDJSON is not uploaded as a separate
artifact — enable debug on the step when you need line-level provider JSON in
the job log. The trajectory record in the evidence packet is the durable
forensic surface for tool identity, outcomes, paths, and failure class.

Loguru queue drain is registered beside the existing temp-dir `atexit` hook so
Docker action tails are not lost when the container exits.

### Local trace retention

JSONL retention runs once when a sink opens, using the configured retention
period. It removes only daily `YYYY-MM-DD.jsonl` trace files; unrelated JSONL
files in that directory are preserved.

A trusted `enterprise.caFile` is validated and written into a generated trust
bundle with the default CAs for Python and git (`SSL_CERT_FILE`,
`REQUESTS_CA_BUNDLE`, `GIT_SSL_CAINFO`); `NODE_EXTRA_CA_CERTS` keeps the
configured file alone because Node adds it to its own trust store. The bundle
lives in a protected directory the dropped-UID agent can read but cannot
modify, outside the agent-writable run directory, and is removed with the run,
after the run's tokens are revoked. Removing it gives those variables back the
values they had before.
When no such directory exists on a privileged run, or the bundle cannot be
written, the run ends as a configuration error and the CA is not bound.
Existing Node CA and the already-supported uppercase proxy variables are
forwarded into the restricted agent environment.
