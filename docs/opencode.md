# OpenCode integration

OpenCode is mergeCraft's generic multi-provider harness: set `harness: opencode`
in `.mergecraft/config.yaml` and mergeCraft runs the review on any
OpenAI-compatible model. This page covers the other direction — running
mergeCraft from inside OpenCode, with commands, a read-only reviewer subagent,
and the public MCP server.

Sources live in [`integrations/opencode/`](../integrations/opencode). Install
by copying from there; the experimental `mergecraft opencode install` automates it.

## What you can do

| Want | Use |
|------|-----|
| Review the working tree with no extra provider spend | `/mergecraft/review` (native reviewer) |
| Full engine: analyzers, JEV screen, verifier, evidence | `/mergecraft/review-deep` |
| Machine-readable findings | `/mergecraft/review-json`, or `/mergecraft/review-cli` |
| Review only staged changes | `/mergecraft/review-staged` |
| Review a pull request | `/mergecraft/review-pr <n>` |
| Security-only pass | `/mergecraft/review-security` |
| Prompt preview, no model call | `/mergecraft/review-quick` |
| A third-party gateway model | `/mergecraft/review-thirdparty <provider/model>` |
| Inspect the prompt without a model call | `/mergecraft/review-dry` |
| Fix findings and re-review | `/mergecraft/apply-findings` |
| Set up / diagnose | `/mergecraft/setup`, `/mergecraft/doctor` |
| MCP, JEV, Logfire | `/mergecraft/mcp`, `/mergecraft/jev`, `/mergecraft/logfire` |

## OpenCode Go review costs

Token/cost reporting works on the OpenCode 2.x stream in versions containing
PR #1099; `v0.1.0a4` predates that fix. Positive costs reported by OpenCode
are preserved. When a step reports zero or no cost, mergeCraft can estimate
DeepSeek usage from these [published Go rates](https://opencode.ai/v2/docs/console/go/#usage-limits),
verified November 1, 2026 (USD per million tokens):

| Go model | Uncached input | Cached input | Output, including reasoning |
|---------|---------------:|-------------:|----------------------------:|
| `deepseek-v4.1-flash` | $0.15 | $0.003 | $0.60 |
| `deepseek-v4-pro` | $0.66 | $0.022 | $1.98 |

Rates double during weekday 01:00–04:00 and 06:00–10:00 UTC windows.
The fallback uses each step's completion timestamp, so crossing a window
does not reprice the whole review. Missing timestamps, unknown models and
unpriced cache writes remain unknown. Provider billing, including holiday
discounts and boundary-crossing requests, can differ from this estimate.

The Cost line labels Go **usage value** and flags estimates. Go plans are
$10/month, $40/month (Plus), or $20/member/month (Teams); mergeCraft neither
allocates those fees per review nor knows whether Extra Usage billed a request.
The Console is authoritative for allowance and charges.

## Engines

The engine decides who reviews and how much evidence is gathered.

| Engine | Runs | Needs | Spend |
|--------|------|-------|-------|
| `native` (default) | The `mergecraft/reviewer` subagent reads the diff and grades it | OpenCode only | Your OpenCode model |
| `cli` | `mergecraft review --agent`, JSONL findings | CLI | mergecraft provider |
| `deep` | analyzers → JEV screen → reviewer → verifier → evidence | CLI + provider | mergecraft provider |
| `mcp` | public MCP `review_change` → `inspect_finding` | CLI + MCP | mergecraft provider |
| `quick` | prompt preview (no analyzers) | CLI | none |
| `thirdparty` | pins a gateway on the `opencode` harness, then `deep` | CLI + endpoint | gateway |

`native` is the default because it is free of mergecraft provider cost and works
offline. Reach for `deep` when a change is high-stakes.

The plugin makes the default configurable with the `engine` plugin option, so
`/mergecraft/review` can be `cli` or `deep` without editing commands.

## Install

Docs on `main` may describe unreleased behavior. Use the
[matching release docs](https://github.com/alexhawat/mergeCraft/tree/v0.1.0a9/docs)
for the pinned install; newer integration features may require an unreleased source commit.

```bash
# experimental commands: opencode install, opencode doctor
uv tool install mergecraft-action==0.1.0a9
mergecraft init                      # if the repo is not set up yet
mergecraft opencode install          # commands, agents, plugin, MCP block, harness
mergecraft opencode doctor --strict  # verify
```

Add `--global` to `install`/`doctor` to target `~/.config/opencode/` instead of
the project. The installer copies commands, subagents, and the plugin into
`.opencode/`, writes the `mcp.servers.mergecraft` block, and sets
`harness: opencode`.

Manual equivalent:

```bash
git clone --depth 1 https://github.com/alexhawat/mergeCraft /tmp/mergecraft-src
mkdir -p .opencode
cp -R /tmp/mergecraft-src/integrations/opencode/commands .opencode/
cp -R /tmp/mergecraft-src/integrations/opencode/agents   .opencode/
cp -R /tmp/mergecraft-src/integrations/opencode/plugins  .opencode/
mkdir -p .opencode/skills
curl -fsSL -o /tmp/mergecraft-skill-opencode.tar.gz \
  https://github.com/alexhawat/mergeCraft/releases/download/v0.1.0a9/mergecraft-skill-opencode.tar.gz
tar -xzf /tmp/mergecraft-skill-opencode.tar.gz -C .opencode/skills
rm -rf /tmp/mergecraft-src /tmp/mergecraft-skill-opencode.tar.gz
```

## Agents

Two subagents ship:

- **`mergecraft/reviewer`** — read-only (`edit` and `shell` denied). Grades the
  diff against the connected MCP policy, `docs/REVIEW-CHECKS.md` when present, then a
  built-in three-axis rubric. Emits findings and exactly one verdict.
- **`mergecraft/fixer`** — the only writer. Applies findings, then re-reviews
  with `mergecraft review --agent` and stops on the exit code. mergeCraft stays
  review-only; the fix loop lives on the OpenCode side.

## MCP

OpenCode V2 nests servers under `mcp.servers` and uses `disabled` (not `enabled`):

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "mergecraft": {
        "type": "local",
        "command": ["mergecraft", "mcp", "serve", "--role", "public", "--transport", "stdio"]
      }
    }
  }
}
```

```bash
opencode mcp add mergecraft -- mergecraft mcp serve --role public --transport stdio  # experimental
opencode mcp list
```

Six review-only tools: `review_change`, `get_review`, `inspect_finding`,
`explain_finding`, `get_capabilities`, `get_policy`. None commits, pushes, or
edits the reviewed tree. The Bearer-authenticated runtime harness at
`/mcp/reviewer` is a different profile and is not for OpenCode.

## JEV

JEV (TypeSafe System One) is the pre-LLM screening gate in
`src/mergecraft/jev/`. It ranks and annotates units before the generative
reviewer.

Set `jev.enabled: true` and the pack/threshold fields in `.mergecraft/config.yaml` (see [`jev-gate-patterns.md`](jev-gate-patterns.md)); `TYPESAFE_API_KEY` lives in the environment or `.env`.

**Honest scope:** the gate is a shadow ranker today. `predict_jev_action` in
`jev/policy.py` returns `enforced=False` unconditionally, so `enforce` does not
enforce and nothing is withheld from the reviewer. Do not configure a repository
on the assumption that JEV blocks a merge. See
[`jev-gate-patterns.md`](jev-gate-patterns.md).

JEV runs inside mergeCraft's own engine, not as an OpenCode provider: the
TypeSafe SDK is not an OpenAI-compatible endpoint, so JEV is reached through the
`deep` engine (and the MCP surface), not as a model you select in OpenCode.
The experimental `mergecraft opencode doctor` reports whether the credential is present.

## Logfire

mergeCraft's tracing covers the `cli`, `deep`, and `mcp` engines.

```bash
# experimental commands: tracing, config tracing
mergecraft auth logfire                                      # local .env
mergecraft tracing logfire enable --scope local              # reads the token from .env
mergecraft tracing logfire wire-workflow --region us --apply # CI, patch the workflow
mergecraft config tracing                                    # resolved sinks, token redacted
```

OpenCode V2 has no documented OpenTelemetry export of its own. To get native
reviews into Logfire, the plugin emits an OTLP span per native review when
`MERGECRAFT_LOGFIRE_TOKEN` (or `LOGFIRE_TOKEN`) is present, using
`MERGECRAFT_TRACING_REGION` to pick the `us` or `eu` endpoint. Native and `deep`
reviews then share one Logfire project.

If you already run an OpenCode OTLP/Logfire plugin (or set `OTEL_*` variables),
set the mergecraft plugin's `logfire: false` — the ambient exporter already
captures the reviewer subagent session, and emitting again would double-count.

## Plugin

The plugin under `integrations/opencode/plugins/mergecraft/` uses the OpenCode V2
`Plugin.define` entrypoint.

**Transforms**

- `ctx.mcp.transform` — registers the public MCP server, so a hand-edited
  `opencode.jsonc` is not required.
- `ctx.command.transform` — installs a programmatic `/mergecraft/review` override
  when the `engine` option is not `native`.

**Hooks**

- `session.prompt` — redacts credential-shaped strings (GitHub tokens, API keys,
  Logfire tokens, AWS keys, PEM private keys) before admission.
- `session.context` — for the reviewer subagent only: appends the review
  doctrine, removes `write`/`edit`/`patch` from the toolset, and sets
  `temperature: 0.2`.
- `permission.evaluate` — for the reviewer subagent only: forces `edit` and
  `shell` to `deny`. A configured `deny` is final and never weakened.
- `shell.create.before` — bounds `mergecraft` shell timeouts at 15 minutes.
- `tool.execute.before` / `tool.execute.after` — emit one
  `mergecraft.review.native` Logfire span per reviewer subagent run.

Options are `engine`, `mcp`, `logfire`, `redact`, and `reviewerAgent`; see the
[plugin README](../integrations/opencode/plugins/mergecraft/README.md). The
commands and subagents ship as markdown and are discovered from disk, so the
plugin does not re-register them.

It never weakens a configured `deny` and never commits, pushes, or edits on
mergeCraft's behalf.

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| `/mergecraft/review-deep` says the CLI is missing | mergeCraft not installed | `uv tool install mergecraft-action==0.1.0a9` |
| MCP tools absent | server not configured or not connected | `opencode mcp list`; add the `mcp.servers.mergecraft` block |
| Broken MCP config | V1 shape (`mcp.mergecraft`, `enabled`) | use `mcp.servers.mergecraft` and `disabled` |
| Reviewer reports no diff | nothing changed | check `git status`; pass a ref to `/mergecraft/review` |
| JEV still not blocking | it never does — shadow gate | read the section above |

## See also

- [`docs/mcp.md`](mcp.md) — public MCP install for every host
- [`docs/agent-loop.md`](agent-loop.md) — the change → review → decide loop
- [`integrations/opencode/README.md`](../integrations/opencode/README.md) — asset index
