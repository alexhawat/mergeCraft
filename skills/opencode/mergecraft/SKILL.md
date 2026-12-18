---
name: mergecraft
description: Set up, run, and troubleshoot mergeCraft — the BYOK AI PR review GitHub
  Action and CLI. Use when the user asks to install or configure mergeCraft, add AI
  PR review to a repo, run a local review, interpret mergecraft-approval status or
  findings, configure models in .mergecraft/config.yaml, use the experimental mergecraft
  mcp serve, or debug a failing mergeCraft workflow.
compatibility: Requires uv; gh CLI optional
---
## OpenCode install

OpenCode reads skills from ``.opencode/skills/``, ``.agents/skills/``, and
``.claude/skills/``. It also supports commands (``.opencode/commands/``),
subagents (``.opencode/agents/``), and plugins (``.opencode/plugins/``).

mergeCraft ships a first-class OpenCode integration under
``integrations/opencode/``: slash commands (``/mergecraft/review`` and its
engine variants), a read-only ``mergecraft/reviewer`` subagent, a
``mergecraft/fixer`` subagent for the review-only loop, and a plugin that
registers the public MCP server, the commands, the agent, and the skill
automatically.

Install it in one step:

```bash
# experimental command
mergecraft opencode install
```

The installer copies commands, subagents, and the plugin into ``.opencode/``,
writes the ``mcp.servers.mergecraft`` block, and sets ``harness: opencode``.
The experimental ``mergecraft opencode doctor --strict`` verifies the result. Manual
alternative:

```bash
git clone --depth 1 https://github.com/alexhawat/mergeCraft /tmp/mergecraft-src
mkdir -p .opencode
cp -R /tmp/mergecraft-src/integrations/opencode/commands .opencode/
cp -R /tmp/mergecraft-src/integrations/opencode/agents   .opencode/
cp -R /tmp/mergecraft-src/integrations/opencode/plugins  .opencode/
mkdir -p .opencode/skills
cp -R /tmp/mergecraft-src/skills/opencode/mergecraft .opencode/skills/mergecraft
rm -rf /tmp/mergecraft-src
```

Then add the ``mcp.servers.mergecraft`` block from
``integrations/opencode/opencode.jsonc`` to your ``opencode.jsonc``. OpenCode
V2 nests servers under ``mcp.servers`` and uses ``disabled`` (not the V1
top-level ``mcp`` map with ``enabled``). Or let the CLI write it:

```bash
opencode mcp add mergecraft -- mergecraft mcp serve --role public --transport stdio  # experimental command
opencode mcp list
```

``/mergecraft/review`` defaults to the native reviewer subagent (no mergecraft
provider tokens). ``/mergecraft/review-deep`` runs the full engine —
deterministic analyzers, JEV screen, verifier, and evidence packet. JEV is
configured in ``.mergecraft/config.yaml`` (``jev.enabled``) and Logfire with
``mergecraft auth logfire``; when a Logfire token is present the plugin also
traces native reviews. See ``docs/opencode.md``.
# mergeCraft

mergeCraft is an AI-powered PR reviewer: a GitHub Action plus a Python CLI
(`mergecraft`). BYOK — the user's Claude/ChatGPT subscription or API key; no
SaaS backend. Deterministic analyzers run first, then an LLM review agent, then
a read-only verifier; typed findings drive inline comments and the
`mergecraft-approval` commit status.

## Setup checklist (new consumer repo)

1. **Prereqs:**
   <!-- BEGIN:requirements -->
   **Requirements:** [uv](https://docs.astral.sh/uv/) is the only prerequisite for the
   install; it downloads a compatible Python (3.11+) itself, so no system Python is
   needed. The [GitHub CLI](https://cli.github.com) (`gh auth login`) is needed only
   for `provider auth --scope github` (the default) or `--scope both`, which stores the secret
   with `gh secret set`. `mergecraft init` needs neither `gh` nor a network;
   `--scope local` needs no `gh`, but provider-specific authentication may need a network.
   Two providers need one more CLI at the credential step: the Codex CLI for `openai`
   and Claude Code for `anthropic`
   ([provider table](https://github.com/alexhawat/mergeCraft/blob/v0.1.0a9/docs/authentication.md)).
   <!-- END:requirements -->
   If uv cannot be installed, use the Docker Action only
   ([`docs/install.md`](https://github.com/alexhawat/mergeCraft/blob/v0.1.0a9/docs/install.md)).
2. **Install:**

   ```bash
   uv tool install mergecraft-action==0.1.0a9
   mergecraft init
   ```

   Docs on `main` may describe unreleased behavior. Use the
   [matching release docs](https://github.com/alexhawat/mergeCraft/tree/v0.1.0a9/docs)
   for this install; do not assume newer CLI flags or fixes are included.

3. **Authentication — STOP and ask the user.** Use `mergecraft provider list`
   to find the configured provider label or id from `init`. Authenticate that
   entry with `mergecraft provider auth <label-or-id> --scope local` for local
   evaluation, or `--scope github` to adopt GitHub Actions. Examples below assume
   these provider labels are configured:
   - `mergecraft provider auth opencode --scope github` (OpenCode Zen, billing-backed key)
   - `mergecraft provider auth opencode-go --scope github` (OpenCode Go subscription)
   - `mergecraft provider auth openai --scope github` (ChatGPT Plus/Pro/Team/Enterprise)
   - `mergecraft provider auth anthropic --scope github` (Claude Pro/Max)
   - `mergecraft provider auth google --scope github` (Google AI Studio)
   - API-key providers: `mergecraft provider auth deepseek|minimax|tokenhub|openrouter|xai --scope github`

   Never handle raw credentials; never commit secrets. GitHub scope checks the exact
   target repository before collecting credentials, stores Actions secrets, and
   rewrites `.github/workflows/mergecraft.yml` so the workflow passes them.
   Local scope writes only the displayed `.env` file and never calls GitHub.
   After auth, run `mergecraft doctor`: its `workflow auth` row must be ok (if
   not, run `mergecraft workflow sync --apply`).
4. Commit `.mergecraft/config.yaml`, `.mergecraft/learnings.md`,
   `.github/workflows/mergecraft.yml`, and any `.gitignore` lines `init` added;
   push; open a PR or run `workflow_dispatch`. The default workflow does not
   listen for `@mergecraft review` comments.

## Standalone installation links

Install the generated `skills/<harness>/mergecraft/SKILL.md` package. The raw
`skills/mergecraft/SKILL.md` is a generator template; replace a copied template
with the generated package to repair relative links. Documentation links use the
`v0.1.0a9` release tag, the release this checklist installs. Release
maintainers can set `MERGECRAFT_AGENT_PACKAGES_REF` when generating packages for another verified ref.
Fetch that ref first: an unresolved explicit override fails instead of silently
substituting a branch.

## CLI quick reference

| Command | Purpose |
|---------|---------|
| `mergecraft init` | Scaffold config + workflow |
| `mergecraft review` | Review local diff / branch changes (primary local review command) |
| `mergecraft review --dry-run` | Print prompt, no LLM call |
| `mergecraft review --json out.json` | Machine-readable findings |
| `mergecraft provider auth … --scope github` | Interactive provider login → `gh secret set` |
| `mergecraft models list\|show\|set` (experimental) | Inspect/configure model chains |
| `mergecraft findings export` (experimental) | Export unresolved findings |
| `mergecraft mcp serve` (experimental) | Start MCP HTTP server (Bearer token required) |
| `mergecraft mcp list` (experimental) | List MCP tool surface for a role |

Experimental commands are listed by `mergecraft --help-all`; the analyzer
catalog runs inside `mergecraft review` and has no separate root command.

## MCP

Two profiles — do not confuse them:

| Profile | Command | Transport | Auth |
|---------|---------|-----------|------|
| **Public product** | experimental `mergecraft mcp serve --role public --transport stdio` | stdio JSON-RPC | None (local OS user) |
| **Runtime harness** | experimental `mergecraft mcp serve` (default `--role reviewer`) | HTTP on ephemeral port | Per-serve Bearer required |

**Public install (Cursor, Claude Desktop, Codex, Gemini CLI, OpenCode):** see
[`docs/mcp.md`](https://github.com/alexhawat/mergeCraft/blob/v0.1.0a9/docs/mcp.md) for copy-paste `mcpServers` JSON. Six tools only
(`review_change`, `get_review`, `inspect_finding`, `explain_finding`,
`get_capabilities`, `get_policy`). Registry: `mcp-name: io.github.alexhawat/mergecraft`.

**Runtime harness HTTP:** the experimental `mergecraft mcp serve` mints a Bearer token on an
ephemeral port; omitting `Authorization: Bearer …` returns HTTP 401 / JSON-RPC
`-32600`. Reviewer tools live at `/mcp/reviewer`. Startup prints
`MERGECRAFT_MCP_BEARER=<token>` to stderr — pass that token on every HTTP request.
Optional HTTP public (`--role public` without `--transport stdio`) also requires Bearer.

## Configuration essentials (`.mergecraft/config.yaml`)

- **`models:`** ordered fallback chain, e.g.
  `["anthropic/claude-sonnet", "openai/gpt-5.3-codex"]`. Uncredentialed providers
  are skipped; transient failures fall through. `model_pin: enabled` opts out.
- **`prApproveEnabled: true`** lets trusted-tier runs submit a real APPROVE.
- **Trust tiers** are fail-closed: fork PRs and `pull_request_target` run with
  no secrets/network — do not "fix" this.
- **Learnings** in `.mergecraft/learnings.md`: new entries land in `## Staging`;
  only maintainer-associated authors promote to `## Active`.

## Troubleshooting

- **`mergecraft-approval` failing/neutral** — pure function of typed findings;
  run the experimental `mergecraft findings export` and read blocking items. Prose verdict cannot
  override a blocker.
- **Workflow did not trigger on comment** — only OWNER/MEMBER/COLLABORATOR
  commenters are authorized; authorization reads `author_association` from the
  event payload, never the comment body.
- **Model skipped** — no credential for that provider; run the experimental `mergecraft models list`.
- **Full docs:** [`README.md`](https://github.com/alexhawat/mergeCraft/blob/v0.1.0a9/README.md), [`AGENTS-mergecraft.md`](https://github.com/alexhawat/mergeCraft/blob/v0.1.0a9/AGENTS-mergecraft.md),
  [`docs/REVIEW-CHECKS.md`](https://github.com/alexhawat/mergeCraft/blob/v0.1.0a9/docs/REVIEW-CHECKS.md), [`docs/`](https://github.com/alexhawat/mergeCraft/blob/v0.1.0a9/docs/README.md).
