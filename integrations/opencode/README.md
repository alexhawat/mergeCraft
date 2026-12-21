# mergeCraft for OpenCode

First-class [OpenCode](https://opencode.ai) integration for mergeCraft: review
commands, a read-only reviewer subagent, an auto-registered MCP server, and a
plugin that wires all of it into the OpenCode lifecycle.

OpenCode is the generic, multi-provider harness mergeCraft already supports
(`harness: opencode`). This directory makes the relationship symmetric: OpenCode
can drive mergeCraft, and mergeCraft can run on OpenCode.

## What you get

| Surface | Path when installed | Purpose |
|---------|---------------------|---------|
| Commands | `.opencode/commands/mergecraft/*.md` | `/mergecraft/review`, `/mergecraft/review-deep`, … |
| Reviewer subagent | `.opencode/agents/mergecraft/reviewer.md` | Read-only native review, no mergecraft CLI required |
| Fixer subagent | `.opencode/agents/mergecraft/fixer.md` | Applies findings; mergecraft re-reviews (review-only preserved) |
| MCP server | `opencode.jsonc` → `mcp.servers.mergecraft` | Six review-only tools over stdio |
| Plugin | `.opencode/plugins/mergecraft/index.ts` | Auto-registers MCP, commands, agent, skill; hooks |
| CLI installer | `mergecraft opencode install` / `doctor` (experimental) | One-step copy, config patch, and diagnosis |

If you only want the MCP tools, skip to [MCP only](#mcp-only).

## Engines

`/mergecraft/review` is configurable. Pick an engine per invocation, or set the
default in the plugin options.

| Engine | Command | What runs | Needs |
|--------|---------|-----------|-------|
| `native` *(default)* | `/mergecraft/review` | The `mergecraft/reviewer` subagent reads the diff and grades it | Nothing beyond OpenCode |
| `cli` | `/mergecraft/review-cli` | `mergecraft review --agent` (JSONL findings) | mergecraft CLI |
| `deep` | `/mergecraft/review-deep` | deterministic analyzers + LLM reviewer + verifier + evidence | mergecraft CLI + a provider |
| `mcp` | `/mergecraft/review-mcp` | Public MCP `review_change` → `inspect_finding` | mergecraft CLI + MCP server |
| `quick` | `/mergecraft/review-quick` | Prompt preview only: no analyzers, no LLM call | mergecraft CLI |
| `thirdparty` | `/mergecraft/review-thirdparty <provider/model>` | Pins a third-party gateway on the `opencode` harness, then `deep` | mergecraft CLI + endpoint |

The default engine is `native` because it costs no mergecraft provider tokens.
`deep` is the engine to reach for when a change is high-stakes: it adds the
deterministic analyzers, the JEV screen, the verifier, and the evidence packet.

## Install

### One-step install

```bash
uv tool install mergecraft-action    # latest published release
mergecraft init                      # if the repo is not set up yet
mergecraft opencode install          # experimental: commands, agents, plugin, MCP block, harness
mergecraft opencode doctor --strict  # verify
```

The experimental `mergecraft opencode install` copies the assets into `.opencode/`, writes the
`mcp.servers.mergecraft` block, and sets `harness: opencode`. Add `--global` to
install into `~/.config/opencode/` instead of the project.

Then install the skill so future sessions keep the knowledge (OpenCode reads
`.opencode/skills/`, `.agents/skills/`, and `.claude/skills/`):

```bash
mkdir -p .opencode/skills
curl -fsSL -o /tmp/mergecraft-skill-opencode.tar.gz \
  https://github.com/alexhawat/mergeCraft/releases/download/v0.1.0a9/mergecraft-skill-opencode.tar.gz
tar -xzf /tmp/mergecraft-skill-opencode.tar.gz -C .opencode/skills
rm -f /tmp/mergecraft-skill-opencode.tar.gz
```

### Manual install

If you would rather copy files yourself, see
[`docs/opencode.md`](../../docs/opencode.md#install) for the commands, agents,
plugin, and MCP paths.

## MCP only

OpenCode V2 nests servers under `mcp.servers` and uses `disabled` (not
`enabled`):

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

Or from the CLI:

```bash
# `mergecraft mcp` is experimental
opencode mcp add mergecraft -- mergecraft mcp serve --role public --transport stdio
opencode mcp list
```

The six tools are `review_change`, `get_review`, `inspect_finding`,
`explain_finding`, `get_capabilities`, and `get_policy`.

## JEV and Logfire

Both are OpenCode commands as well as CLI features:

Enable JEV by setting `jev.enabled: true` (plus any pack or threshold fields)
in `.mergecraft/config.yaml` and `TYPESAFE_API_KEY` in the environment or local
`.env`; the experimental `mergecraft config validate` checks the result.

```bash
# experimental commands: tracing, config tracing
mergecraft auth logfire                                # local: writes MERGECRAFT_LOGFIRE_TOKEN + project to .env
mergecraft tracing logfire enable --scope local        # reads the token from .env
mergecraft tracing logfire wire-workflow --region eu --apply   # CI: patch the mergecraft workflow
```

- **JEV** is the pre-LLM screening gate. It is a *shadow* ranker today —
  `predict_jev_action` returns `enforced=False`, so it never withholds a unit
  from the reviewer or blocks a merge. Treat it as ranking and annotation.
- **Logfire** receives mergecraft's `llm.call` and stage spans. The plugin also
  emits a span for each *native* review when a Logfire token is in the
  environment, so native and `deep` reviews land in one project.

## Compatibility

Targets OpenCode V2 (`@opencode/plugin` `^2.0.0`, OpenCode `>=2.0.0`). The
plugin uses the V2 `Plugin.define` entrypoint only — V1 implementations do not
run in V2, so there is no V1 `server()` fallback. See
[`docs/opencode.md`](../../docs/opencode.md) for the API surface it relies on.

## Contributing

This directory is mergeCraft-owned. Edit the sources here, not a copied
`.opencode/` tree. See [`../../CONTRIBUTING.md`](../../.github/CONTRIBUTING.md).
