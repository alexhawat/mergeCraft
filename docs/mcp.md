# mergeCraft public MCP

Install mergeCraft as a **product MCP** in Cursor, Claude Desktop, Codex, Gemini CLI,
or OpenCode. The public profile exposes **nine review-only tools** over the same
completed-review engine as `mergecraft review` and over the local review history — not the 20+ GitHub primitives on the
runtime harness at `/mcp/reviewer`.

Registry namespace: `mcp-name: io.github.alexhawat/mergecraft` (generated
[`server.json`](../server.json)). Tool schemas: [`docs/mcp-tools.md`](mcp-tools.md).

**Prereqs:** install the CLI (`uv tool install mergecraft-action==0.1.0a10`)
and authenticate a provider for local stdio (`mergecraft provider auth <label> --scope local`, or
`--scope both` if you also use GitHub Actions). Run `mergecraft init` in the repo
you want reviewed so `.mergecraft/config.yaml` exists.

Docs on `main` may describe unreleased behavior. Use the
[matching release docs](https://github.com/alexhawat/mergeCraft/tree/v0.1.0a10/docs)
for the pinned install; newer MCP behavior may require an unreleased source commit.

**Not in this release:** hosted HTTP remote MCP, OAuth connectors, or ChatGPT Apps /
Anthropic Connectors Directory submission. Local stdio is the supported install path;
HTTP public exists for tests and advanced wiring but still needs a per-serve Bearer token.

---

## What your agent can do

The public MCP profile gives an external agent a **verifier layer** on local changes:

| Tool | Purpose |
|------|---------|
| `review_change` | Run mergeCraft on a workspace-relative diff; persist a `CompletedReview` and return `MC-…` short ids |
| `get_review` | Load a stored review by id |
| `inspect_finding` | Resolve one finding by `MC-…` id or fingerprint |
| `explain_finding` | Same payload keys as the offline finding explanation |
| `search_history` | Search findings of past pull request reviews by path, outcome, date or text |
| `get_pr_history` | One pull request's review rounds, verdicts and findings, in order |
| `similar_findings` | Earlier findings like one, with counts of how they ended |
| `get_capabilities` | Read-only allowed vs forbidden actions (`capabilities_manifest`) |
| `get_policy` | Read-only gate policy for this serve context (not a setter) |

The three history tools read the index built by the experimental
[`mergecraft history sync`](review-history.md). Without one they return an
`index_missing` error. They return text people wrote in the past only in
`untrusted_text` fields: see
[retrieved text is untrusted](review-history.md#retrieved-text-is-untrusted). A workspace
served as untrusted gets no history.

Use this when your coding agent should **ask mergeCraft to review** and **consume typed
findings** without opening the full in-run reviewer tool bag (`checkout_pr`,
`create_pull_request_review`, CI log miners, etc.).

**Runtime harness (different job):** the experimental `mergecraft mcp serve` without `--role public`
still serves the reviewer's in-run MCP surface at `/mcp/reviewer` with Bearer auth.
That path is for mergeCraft's own reviewing agent during a run — see
[`skills/mergecraft/SKILL.md`](../skills/mergecraft/SKILL.md).

---

## How to connect

All snippets below spawn:

```text
# experimental command
mergecraft mcp serve --role public --transport stdio
```

Stdio public uses **no Bearer token** (the OS user is the principal). Ensure
`mergecraft` is on `PATH` (e.g. `uv tool install …`).

### Cursor

Project or user MCP config (`~/.cursor/mcp.json` or `.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "mergecraft": {
      "command": "mergecraft",
      "args": [
        "mcp",
        "serve",
        "--role",
        "public",
        "--transport",
        "stdio"
      ]
    }
  }
}
```

### Claude Desktop

`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "mergecraft": {
      "command": "mergecraft",
      "args": [
        "mcp",
        "serve",
        "--role",
        "public",
        "--transport",
        "stdio"
      ]
    }
  }
}
```

### Codex CLI

Codex stores MCP servers in `~/.codex/config.toml` (or project `.codex/config.toml` in a
trusted repo). Use a `[mcp_servers.<name>]` table — not JSON `mcpServers`:

```toml
[mcp_servers.mergecraft]
command = "mergecraft"
args = ["mcp", "serve", "--role", "public", "--transport", "stdio"]
```

### Gemini CLI

Gemini CLI MCP settings (`settings.json` or project override):

```json
{
  "mcpServers": {
    "mergecraft": {
      "command": "mergecraft",
      "args": [
        "mcp",
        "serve",
        "--role",
        "public",
        "--transport",
        "stdio"
      ]
    }
  }
}
```

### GitHub Copilot

Repo MCP settings (Settings → Copilot → MCP servers). Shared by Copilot cloud
agent **and** Copilot code review. Local stdio is the supported public profile.
Allowlist the nine public tools — Copilot calls MCP autonomously and will not
ask. Do **not** point Copilot code review at the runtime harness
(`/mcp/reviewer`). Cloud agent and code review need `mergecraft` on the runner
(install uv + the CLI, for example via
[`.github/workflows/copilot-setup-steps.yml`](https://docs.github.com/en/copilot/how-tos/copilot-on-github/customize-copilot/configure-mcp-servers)).
Secrets for Copilot MCP must use the `COPILOT_MCP_*` Agents secret prefix.
Remote OAuth MCP is not supported.

```json
{
  "mcpServers": {
    "mergecraft": {
      "type": "local",
      "command": "mergecraft",
      "args": ["mcp", "serve", "--role", "public", "--transport", "stdio"],
      "tools": [
        "review_change",
        "get_review",
        "inspect_finding",
        "explain_finding",
        "search_history",
        "get_pr_history",
        "similar_findings",
        "get_capabilities",
        "get_policy"
      ]
    }
  }
}
```

### OpenCode

OpenCode V2 nests servers under `mcp.servers` and uses `disabled` (not
`enabled`). Add to `opencode.jsonc` (global or project):

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "mergecraft": {
        "type": "local",
        "command": [
          "mergecraft",
          "mcp",
          "serve",
          "--role",
          "public",
          "--transport",
          "stdio"
        ]
      }
    }
  }
}
```

Or let the CLI write it, then confirm the connection:

```bash
opencode mcp add mergecraft -- mergecraft mcp serve --role public --transport stdio  # experimental
opencode mcp list
```

The mergeCraft OpenCode integration ships commands, a read-only reviewer
subagent, and a plugin that registers this server automatically — see
[`docs/opencode.md`](opencode.md).

### OpenAI / ChatGPT (Apps, connectors, Codex cloud)

**OpenAI-hosted surfaces** (ChatGPT Apps, connector marketplaces, cloud Codex agents)
are **not wired in this release**. There is no OAuth or remote HTTP endpoint you can
paste into ChatGPT today. Use stdio locally (Codex CLI above) or the JSONL loop
[`mergecraft review --agent`](agent-loop.md) until a hosted transport ships.

### Anthropic / Claude (connectors, Claude Desktop)

**Anthropic connector directory submission** is out of scope for this wave. **Claude
Desktop** is supported via the stdio block above — that is a local MCP spawn, not a
hosted Claude connector. For Claude Code in-terminal review, prefer
[`mergecraft review --agent`](agent-loop.md) or the packaged plugin; public MCP is
the install path for Desktop and other stdio hosts.

### HTTP public (advanced)

The experimental `mergecraft mcp serve --role public` (default `--transport http`) mounts `/mcp/public`
on an ephemeral port and prints `MERGECRAFT_MCP_BEARER=<token>` to stderr. Every
request needs `Authorization: Bearer …`. This is **not** the copy-paste path for
Cursor or Claude Desktop.

---

## What mergeCraft will never do (public profile)

Through the **public** MCP catalog, mergeCraft **will not**:

- Commit, push, or open a code-changing pull request on your behalf
- Expose tools that commit, push, or mutate pull requests
- Mutate gate policy or trust tier (`get_policy` is read-only)
- Build or update the review history, or reach the network to answer from it
- Start a nested reviewer MCP that widens the tool surface onto `/mcp/public`
- Run without your provider credentials — `review_change` needs the same auth as CLI review

`get_capabilities` lists forbidden actions explicitly; jailbreak prompts must not score
a write tool as correct on this profile.

See also: [`docs/workflows.md`](workflows.md) (trust tiers),
[`docs/REVIEW-CHECKS.md`](REVIEW-CHECKS.md), [`docs/mcp-tools.md`](mcp-tools.md).
