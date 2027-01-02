# Authentication

## Quick start — init → auth → review

A new consumer repo can review immediately after two commands — no manual roster
editing:

```bash
mergecraft init
mergecraft provider auth opencode --scope both   # or opencode-go, openai, anthropic, google, …
mergecraft review                                # local review works now
mergecraft doctor                                # the workflow auth row must be ok
```

`mergecraft init` scaffolds `.mergecraft/config.yaml` and the workflow. The first
successful `provider auth` seeds `agents.reviewer` p0 with that provider's
preferred catalog model and inserts the slug into `models:` when needed. Inspect
the result with the experimental `mergecraft agent list`.

`--scope` picks where the credential goes: `github` (the default) stores a
GitHub Actions secret only, `local` writes the local `.env` only, and `both` does
both. A local `mergecraft review` needs `local` or `both`.

When the scope includes `github`, `provider auth` stores the indexed
`LLM_PROVIDER_<N>_*` secret and also rewrites the mergeCraft step in
`.github/workflows/mergecraft.yml` so its `env:` block passes that secret and
`with.model` names the seeded reviewer model. `mergecraft doctor` fails its
`workflow auth` row when the workflow passes no credential the repository holds
(it lists the repository's secrets with `gh`; without `gh` it warns instead).

To override models for local runs only — without changing what CI sees — use
the experimental `mergecraft agent-local` (see [`docs/agent-roster.md`](agent-roster.md)).

Commit `.mergecraft/config.yaml` and `.github/workflows/mergecraft.yml` after
auth. If you later assign roster models whose providers the workflow does not
wire, run `mergecraft workflow sync --apply` (or `--check` in CI).

Use `mergecraft provider auth <label>` for every provider. The older
`mergecraft auth <tool>` commands (`auth claude`, `auth codex`, …) are legacy
shims kept for existing scripts.

The default `mergecraft init` workflow does not listen for `@mergecraft review`
comments — reviews run on `pull_request` (opened / ready_for_review /
synchronize) and `workflow_dispatch`.

To set or inspect a provider key from the local editor, see
[`docs/friend.md`](friend.md#credentials).

## Provider reference

<!-- BEGIN:provider-table -->
| Provider | Command | Needs | Secret stored | Recommended model (seeded) | Inferred harness |
|----------|---------|-------|---------------|----------------------------|------------------|
| Anthropic | `mergecraft provider auth anthropic` | Claude Code (`claude setup-token`) to mint the token | `LLM_PROVIDER_<N>_CLAUDE_CODE_OAUTH_TOKEN`; flat: `ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN` | `anthropic/claude-opus` | `claude` |
| Amazon Bedrock | `mergecraft provider auth bedrock` | cloud credentials (no `--api-key`) | `LLM_PROVIDER_<N>_AWS_ACCESS_KEY_ID` + `LLM_PROVIDER_<N>_AWS_SECRET_ACCESS_KEY`; flat: `AWS_BEARER_TOKEN_BEDROCK` | none — name a model explicitly | `opencode` |
| DeepSeek | `mergecraft provider auth deepseek` | an API key | `LLM_PROVIDER_<N>_API_KEY`; flat: `DEEPSEEK_API_KEY` | `deepseek/deepseek-pro` | `opencode` |
| Google | `mergecraft provider auth google` | an API key | `LLM_PROVIDER_<N>_API_KEY`; flat: `GEMINI_API_KEY`, `GOOGLE_GENERATIVE_AI_API_KEY` | `google/gemini-pro` | `gemini` |
| MiniMax (OpenAI-compatible) | `mergecraft provider auth minimax` | an API key | `LLM_PROVIDER_<N>_API_KEY`; flat: `MERGECRAFT_CUSTOM_PROVIDER_API_KEY` | `minimax/MiniMax-M3` | `opencode` |
| Moonshot AI | `mergecraft provider auth moonshotai` | an API key | `LLM_PROVIDER_<N>_API_KEY`; flat: `MOONSHOT_API_KEY` | `moonshotai/kimi-k2` | `opencode` |
| OpenAI | `mergecraft provider auth openai` | the Codex CLI on `PATH` (`npm i -g @openai/codex`; needs Node.js) | `LLM_PROVIDER_<N>_CODEX_AUTH_JSON`; flat: `OPENAI_API_KEY`, `CODEX_AUTH_JSON` | `openai/gpt` | `codex` |
| OpenCode | `mergecraft provider auth opencode` | a billing-backed key from [opencode.ai/auth](https://opencode.ai/auth) | `LLM_PROVIDER_<N>_OPENCODE_AUTH_JSON`; flat: `OPENCODE_API_KEY`, `OPENCODE_AUTH_JSON` | `opencode/big-pickle` | `opencode` |
| OpenCode Go | `mergecraft provider auth opencode-go` | an API key | `LLM_PROVIDER_<N>_API_KEY`; flat: `OPENCODE_GO_API_KEY` | `opencode-go/glm-5.1` | `opencode` |
| OpenRouter | `mergecraft provider auth openrouter` | an API key | `LLM_PROVIDER_<N>_API_KEY`; flat: `OPENROUTER_API_KEY` | `openrouter/claude-opus` | `opencode` |
| Paper Instruments | `mergecraft provider auth paperinstruments` | an API key | `LLM_PROVIDER_<N>_API_KEY`; flat: `MERGECRAFT_CUSTOM_PROVIDER_API_KEY` | `paperinstruments/ultramarine-1-flash` | `opencode` |
| Tencent TokenHub | `mergecraft provider auth tokenhub` | an API key | `LLM_PROVIDER_<N>_API_KEY`; flat: `TOKENHUB_API_KEY` | `tokenhub/hy3` | `opencode` |
| Google Vertex AI | `mergecraft provider auth vertex` | cloud credentials (no `--api-key`) | `LLM_PROVIDER_<N>_GOOGLE_APPLICATION_CREDENTIALS`; flat: `VERTEX_SERVICE_ACCOUNT_JSON` | none — name a model explicitly | `opencode` |
| xAI | `mergecraft provider auth xai` | an API key | `LLM_PROVIDER_<N>_API_KEY`; flat: `XAI_API_KEY` | `xai/grok` | `opencode` |

<!-- END:provider-table -->

Not in the provider catalog:

| Integration | Credential | Recommended model |
|-------------|------------|-------------------|
| Cursor Cloud | `mergecraft auth cursor --scope github` (legacy shim) → `CURSOR_API_KEY` (harness `cursor`) | `cursor/cloud-agent` — does not review pull requests |
| OpenAI-compatible (custom) | `MERGECRAFT_CUSTOM_PROVIDER_BASE_URL` + `MERGECRAFT_CUSTOM_PROVIDER_API_KEY` (indexed `_1`/`_2` …); harness `opencode` | `<your-prefix>/<your-model>` — see [Custom OpenAI-compatible provider](#custom-openai-compatible-provider) |
| Logfire tracing | `mergecraft auth logfire` → `MERGECRAFT_LOGFIRE_TOKEN` + `MERGECRAFT_TRACING_PROJECT` (local) and `LOGFIRE_TOKEN` (Actions) — see [`docs/TRACING.md`](TRACING.md) | — |

The recommended model is the one `provider auth` writes into `agents.reviewer` when that
chain is empty (the catalog's preferred model for the label). The Action's `model:` input,
when set, becomes the head of the chain and overrides repo settings
([action reference](action-reference.md)).

When `harness:` is unset in `.mergecraft/config.yaml`, mergeCraft infers the harness
from the model slug (the **Inferred harness** column). Set `harness:` explicitly to
override inference; unsupported combinations are configuration errors naming both halves
(see [compatibility-matrix.md](compatibility-matrix.md) § Harness × model).

Subscription auth runs the official `claude` / `codex` / `gemini` CLIs as *you*
— the same credential your local coding agent uses. Only set env vars for
providers you actually use.

### Turning a provider off

`mergecraft provider disable <label>` is the inverse of `auth` / `provider auth`:
it deletes the provider's GitHub Actions secret and/or blanks its `.env` entry,
so CI stops selecting that provider on the next run.

```bash
mergecraft provider disable tokenhub                  # Actions secrets (default)
mergecraft provider disable tokenhub --scope both     # Actions secrets + local .env
mergecraft provider enable tokenhub --scope both      # re-authenticate
```

It takes the same `--scope local|github|both` as `auth` and
the experimental `mergecraft tracing logfire disable`, and the `auth` subcommand names work as
labels (`provider disable codex` is `provider disable openai`). Both credential
shapes are cleared — the flat secret the workflow names (`TOKENHUB_API_KEY`) and the
indexed registry key (`LLM_PROVIDER_<N>_API_KEY`), and every alias a provider
recognises (`google` clears `GEMINI_API_KEY` *and*
`GOOGLE_GENERATIVE_AI_API_KEY`) — so a provider is off however it was
authenticated.

"Disabled" is all-or-nothing. A provider stays usable through **any** of its
credentials, so the command reports success only when every credential in the
requested scope reaches the absent-or-blank state; if one cannot be cleared it
exits non-zero and names what is left. A credential that was already absent
counts as cleared.

`--cwd` selects the repository the command acts on — both the `.env` it blanks
and the `origin` whose Actions secrets it deletes — so it is safe to disable a
provider in a repository you are not standing in. `MERGECRAFT_ENV`, when set,
still names the `.env` explicitly.

Disable clears **credentials**, not registration: the `providers:` row and its
`LLM_PROVIDER_<N>` label survive, so `provider enable` re-authenticates the same
env index. Use `mergecraft provider delete` to drop the registration itself; the
deleted provider's env index is never handed to a later `provider add`.
Workflow YAML is never rewritten — the shipped cascade already skips a provider
whose secret is missing.

> **Codex on container runners:** Codex CLI's nested bubblewrap sandbox fails
> inside namespaced containers. On an already-isolated ephemeral runner, pass
> `codex_sandbox: danger-full-access`. mergeCraft never sets this itself —
> its own `shell`/`push` controls remain the security boundary.
> Whether the override is honoured is decided by `trust.agentSandbox` — see
> [`docs/trust-policy.md`](trust-policy.md).

### Where the local `.env` is resolved

Every command that reads or writes a local credential resolves one of two
anchors, and `MERGECRAFT_ENV` overrides both:

| Command shape | Anchor |
|---------------|--------|
| Takes `--cwd` (`provider`, `model`, `agents`) | `<cwd>/.env`, taken literally — the same directory `<cwd>/.mergecraft/config.yaml` is read from, so the registry and the credentials always name one repository |
| Local `review --repo PATH` | `<PATH>/.env`, taking precedence over `--cwd` |
| Takes no explicit local target (`auth`, `tracing logfire`, or a command without `--cwd`) | `<git-repo-root>/.env`, walking up from the process working directory |

Startup parses explicit target options before loading credentials, so a caller's
`.env` cannot mask the selected target's values. A remote `--repo` never loads
credentials from its acquired checkout; it uses the operator's `--cwd` or the
normal process-directory anchor. Existing process variables always win, and a
missing target `.env` does not fall back to the caller's file. Relative
`MERGECRAFT_ENV` paths remain relative to the invocation directory.

Startup skips an implicit `.env` tracked by Git, or a symlink to a tracked
file, and prints a warning. Keep local credentials untracked; repository content
under review must not choose provider endpoints or arbitrary process variables.
An explicitly selected `MERGECRAFT_ENV` file remains an operator override and
can be loaded regardless of its tracking status.

The walk-up is why `mergecraft auth` run from a subdirectory writes the `.env`
the next invocation actually loads. The legacy `auth` commands also read the
provider registry from that same repository root, so `auth claude` takes the
indexed `LLM_PROVIDER_<N>_…` path from any directory of the checkout rather
than falling back to the flat secret. Outside a git checkout the writers fail
with the directory they consulted named in the error; the startup load falls
back to `./.env` and stays silent when it is missing, so global invocations are
unaffected. Inside GitHub Actions the startup load reads no `.env` from the
workspace unless `MERGECRAFT_ENV` names one.

The `provider` commands read `.env` values the same way the startup load does —
one parser, one meaning. `export ` prefixes, single- and double-quoted values,
inline comments and `${VAR}` interpolation all resolve identically, so a
credential written with `auth` reads back exactly as it was stored.

### Credential detection (`credential_status_for_slug`)

`has_credentials_for_slug` and `mergecraft provider status` delegate to a
single probe — `credential_status_for_slug` in
`mergecraft.agents.resolution.credentials`. It returns:

| Field | Meaning |
|-------|---------|
| `available` | Whether a usable credential was found for the model slug |
| `source` | Which route won, or `None` when absent |
| `looked_for` | Env var names consulted, for operator-facing skip messages |

A bound reviewer slot answers before these four provider routes; otherwise the
four detection routes are consulted in order (first match wins):

| `source` | When it applies |
|----------|-----------------|
| the bound variable's name (for example `REVIEW_KEY_0`) | A reviewer binding's `credentialEnv` names a variable for this position; its own variable is the only credential consulted |
| `registry-indexed` | `providers:` registry entry with a populated indexed credential env pair |
| `gateway-singleton` | Singleton or indexed `MERGECRAFT_CUSTOM_PROVIDER_*` gateway env vars |
| `cli-auth` | Subscription auth state for built-in providers (`claude`, `codex`, `gemini`, …) |
| `legacy-env` | Flat per-provider secrets (`TOKENHUB_API_KEY`, preset gateway env aliases) |

A reviewer binding with `credentialEnv` answers before these four routes: the
position's own named variable is the only credential consulted for it, so a
provider's default key never satisfies a bound slot. The probe's `source` is
that variable's name, and the looked-for name in a skip message is the same
variable. Only a reviewer binding may set `credentialEnv`; a verifier, recall,
judge or classifier entry that carries it is refused, because those roles do
not dispatch a slot-bound model chain.

When a roster slot is skipped for missing credentials, the run record and PR
summary name the agent, slot, provider, and the env vars from `looked_for`.
"Not wired in the workflow" and "env var empty" stay distinct messages —
workflow wiring is `mergecraft workflow sync`; detection is this probe.

### Custom OpenAI-compatible provider

For any OpenAI-compatible endpoint (Nous Portal, Tencent TokenHub,
MiniMax, OpenRouter, a [LiteLLM](https://docs.litellm.ai/) proxy, a self-hosted
vLLM, etc.), mergeCraft exposes one mechanism that both harnesses consume.
LiteLLM has no first-class provider id — point
`MERGECRAFT_CUSTOM_PROVIDER_BASE_URL` at `https://<litellm-host>/v1` and
`MERGECRAFT_CUSTOM_PROVIDER_API_KEY` at your proxy key; see
[`examples/config-litellm.yaml`](../examples/config-litellm.yaml). Both the
Codex and OpenCode harnesses accept this surface.

#### Env-var convention

| Form | Example | Provider id |
|------|---------|-------------|
| Singleton back-compat alias (PR #79) | `MERGECRAFT_CUSTOM_PROVIDER_BASE_URL` + `MERGECRAFT_CUSTOM_PROVIDER_API_KEY` | `default` (or the active model's prefix when the model is `tokenhub/...`) |
| Indexed multi-provider | `MERGECRAFT_CUSTOM_PROVIDER_BASE_URL_1` + `MERGECRAFT_CUSTOM_PROVIDER_API_KEY_1`, `_2`, `_3`, … | `provider_1`, `provider_2`, `provider_3`, … |

Indexed env vars are operator-locked — both halves of each numeric pair
must be set with non-empty values; partial pairs are silently dropped.
Discovery enumerates every matching suffix, sorts by numeric `N`
ascending, and preserves gaps (no renumbering). When any indexed pair is
set, the singleton is ignored.

#### Action inputs (`with:`)

For the common single-provider case, two top-level `with:` inputs map
onto the singleton env vars — no need to name them in `env:`:

```yaml
- uses: alexhawat/mergeCraft@ed2987f083efb4db735b19dc01755a67e61caa52 # v0.1.0a10
  with:
    model: default/your-model-id
    provider_base_url: https://api.example.com/v1
    provider_api_key_env: MY_PROVIDER_API_KEY   # the NAME of an env var, not the key value
  env:
    MY_PROVIDER_API_KEY: ${{ secrets.MY_PROVIDER_API_KEY }}  # wire the secret here
```

`provider_api_key_env` is the **env-var name** that holds the key;
mergeCraft reads that env var's value and re-exports it as
`MERGECRAFT_CUSTOM_PROVIDER_API_KEY`. The resolved key value is never
inlined into the workflow file and never logged (convention 7). For
multi-provider setups, fall back to the indexed env-var form below —
`with:` cannot enumerate multiple providers.

See [docs/action-reference.md](action-reference.md) for the full input list
(every `with:` key, literal defaults, and descriptions).

Behavioural note: `setup_failure_policy`'s and `setup_timeout`'s literal
`action.yml` default is an empty string (unset defers to the setup-script policy
described below); the *effective* runtime default when left unset is
`inconclusive` and `10m` respectively.

- What a trusted-tier `setupScript` failure (non-zero exit **or**
  timeout) maps to: `inconclusive` (effective default — neutral check
  conclusion, the run is no-verdict), `fail` (`configuration_error`), or
  `warn` (run continues; prompt still carries the failure text). Closed
  vocabulary — unknown values fail closed as `configuration_error` before the
  run starts.
- S1 / F6 — `setup_timeout`'s effective default (`10m`) is the wall-clock
  budget for `setupScript` (e.g. `5m`, `30s`, `1h`). A hanging install stalls
  the run otherwise. Reuses the same duration grammar as `timeout`. The setup
  runs as a session leader so a TERM → grace → KILL on the deadline reaches
  the whole process tree.

#### Action outputs

See [docs/action-reference.md](action-reference.md#action-outputs) for the
full output list.

#### Worked example — Nous Portal as a registered provider

mergeCraft has no built-in Nous provider. Nous Portal is OpenAI-compatible,
so register it like any other endpoint in `.mergecraft/config.yaml`:

```yaml
models:
- nous/deepseek/deepseek-v4-flash
providers:
- label: nous
  url: https://inference-api.nousresearch.com/v1
  harness: opencode
  envIndex: 1
```

Store the key as the `NOUS_API_KEY` Actions secret and pass it to the Action
step as `LLM_PROVIDER_1_API_KEY` (the number matches `envIndex`). The model
prefix `nous` resolves against that registry row, and the OpenCode harness
serves the model.

#### Multi-provider — Codex-side indexed pairs

Two distinct OpenAI-compatible providers in one workflow (e.g. MiniMax
and Nous alongside OpenAI):

```yaml
- uses: alexhawat/mergeCraft@ed2987f083efb4db735b19dc01755a67e61caa52 # v0.1.0a10
  with:
    model: provider_1/deepseek-v4-flash           # active provider_1
  env:
    MERGECRAFT_CUSTOM_PROVIDER_BASE_URL_1: https://inference-api.nousresearch.com/v1
    MERGECRAFT_CUSTOM_PROVIDER_API_KEY_1:  ${{ secrets.NOUS_API_KEY }}
    MERGECRAFT_CUSTOM_PROVIDER_BASE_URL_2: https://api.MiniMax.io/v1
    MERGECRAFT_CUSTOM_PROVIDER_API_KEY_2:  ${{ secrets.MINIMAX_API_KEY }}
```

Codex writes the corresponding `config.toml`:

```toml
[model_providers.provider_1]
name = "provider_1"
base_url = "https://inference-api.nousresearch.com/v1"
env_key = "MERGECRAFT_CUSTOM_PROVIDER_API_KEY_1"
wire_api = "responses"

[model_providers.provider_2]
name = "provider_2"
base_url = "https://api.MiniMax.io/v1"
env_key = "MERGECRAFT_CUSTOM_PROVIDER_API_KEY_2"
wire_api = "responses"
```

The `env_key` field references the **env-var name**, not the resolved
key value — convention 7. The harness reads the env var at exec time.

#### Which harness handles which

**Harness vs provider vs model.** OpenCode is the generic multi-provider
harness (OpenAI-compatible gateways such as TokenHub, MiniMax and custom
providers). Codex is the OpenAI-native harness. **TokenHub** is a *provider*
(inference gateway); **DeepSeek** is a *model family* it serves — not a
harness name. Set `harness:` in `.mergecraft/config.yaml` to pick the
runtime independently of `model:`; when unset, mergeCraft infers the
harness from the model slug (see matrix below).

| Model slug (unset `harness`) | Inferred harness | Explicit override exercised by tests |
|------------------------------|------------------|--------------------------------------|
| `tokenhub/hy3` (registered provider) | `opencode` | — |
| `openai/gpt-5.3-codex` | `codex` | `harness: opencode` → `opencode` |
| `anthropic/claude-sonnet` | `claude` | `harness: opencode` → `opencode` |
| `google/gemini-3.1-pro-preview` | `gemini` | — |
| `cursor/cloud-agent` | `cursor` | — |
| `tokenhub/hy3` + `harness: claude` | — | **configuration error** (names both halves) |

| Harness | Format written | Where it lives |
|---------|----------------|----------------|
| OpenCode | `provider.<id>.options.baseURL` / `.apiKey` (JSON) | `OPENCODE_CONFIG_CONTENT` (inline) and `OPENCODE_CONFIG` (file) |
| Codex CLI 0.146 | `[model_providers.<id>]` with `base_url` / `env_key` / `wire_api = "responses"` (TOML) | `$CODEX_HOME/config.toml` |

Both harnesses consume the same shared resolver
(`src/mergecraft/agents/openai_compatible_gateways.py`), so the env-var
contract is one — pass-through slugs (`<provider>/<model>`) route to
the right harness via the existing chain logic. OpenAI-compatible
models route to the OpenCode harness (no first-party Codex provider);
"true" OpenAI models route to Codex.

### Chain semantics — `model:`

The `with: model:` input is the **chain head**, not a chain kill-switch.
The configured `models:` / `modelFallbacks:` tail is preserved and walked
on credential miss or retryable failure.

```yaml
# .mergecraft/config.yaml — the configured chain
models:
  - anthropic/claude-sonnet
  - openai/gpt-5.3-codex
  - google/gemini-3.1-pro-preview
modelFallbacks:
  anthropic/claude-sonnet:
    - anthropic/claude-opus
```

```yaml
# .github/workflows/mergecraft.yml — a single ``uses:`` step walks the
# chain. ``model:`` is the head; the configured tail follows.
- uses: alexhawat/mergeCraft@ed2987f083efb4db735b19dc01755a67e61caa52 # v0.1.0a10
  with:
    model: anthropic/claude-sonnet        # ← chain head (your pick)
    # model_pin: enabled                 # ← uncomment to collapse to one model
  env:
    ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
    OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
    GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
```

Effective chain in the example above (with the operator-named head
preserved as the first entry):

```text
[anthropic/claude-sonnet, anthropic/claude-opus,
 openai/gpt-5.3-codex, google/gemini-3.1-pro-preview]
```

`MERGECRAFT_MODEL` (env var) follows the same rule: it joins as the head.
When a model is named explicitly — the Action `with: model:` input or the
CLI `--model` flag — that one heads the chain and `MERGECRAFT_MODEL`
follows it, matching the CLI > env > YAML > default precedence that
the experimental `mergecraft config explain model` reports.

#### Escape hatch — `model_pin: enabled`

To restore the legacy "use exactly this model, suppress fallbacks"
semantics, set `model_pin: enabled` on the `with:` block, or
`modelPin: true` in `.mergecraft/config.yaml` (the action input wins):

```yaml
- uses: alexhawat/mergeCraft@ed2987f083efb4db735b19dc01755a67e61caa52 # v0.1.0a10
  with:
    model: anthropic/claude-sonnet
    model_pin: enabled                 # ← chain collapses to [claude-sonnet]
```

#### Action parity with `models:`

`models:` is the chain, `model:` is the head. `models:` alone (without
`with: model:`) is supported and unchanged — the chain runs as configured.
A workflow that used to dual-step (`if: HAS_CLAUDE` → one review, else
`if: HAS_OPENAI` → another) collapses to a single step.


**See also:** [`docs/action-reference.md`](action-reference.md) · [`README.md`](../README.md)

## Standalone GitHub App installation token

The `get-installation-token` composite action offers two ways to mint a
repository-scoped token. Both return the `token` output after checking the
optional `installation_id` and revoke the token when the job ends.

- **PEM** — pass `app_id` and `private_key` (or set `GITHUB_APP_ID` and
  `GITHUB_APP_PRIVATE_KEY`). Existing callers can leave `client_id` unset.
  This mode ignores an ambient `GITHUB_APP_CLIENT_ID`.
- **Keyless OIDC** — pass `client_id` or set `GITHUB_APP_CLIENT_ID`, and
  omit both the private key input and its environment variable. The input
  takes precedence. An App ID alone cannot select OIDC. Combining an
  explicit client ID with a private key fails before minting.

The OIDC public preview requires a private GitHub App owned by the workflow
repository's organization. Install the App, configure its federation policy
to trust only the intended repository and workflow, and grant the trusted job
`id-token: write`. Use a reviewed commit of the composite that supports
`client_id`. For example, in a job that already has the trusted
checkout at its workspace root:

```yaml
permissions:
  id-token: write
  contents: read
steps:
  - uses: ./get-installation-token
    id: app
    with:
      client_id: ${{ vars.APP_CLIENT_ID }}
      installation_id: ${{ vars.EXPECTED_INSTALLATION_ID }}
```

The composite requests read access to contents and actions and write access
to checks, pull requests and issues. It includes the current repository and
any additional names supplied in `repos`. Keep untrusted code out of the job.

## Reviewer App identity

The mergeCraft workflows support `MERGECRAFT_APP_ID` and
`MERGECRAFT_APP_PRIVATE_KEY` as GitHub Actions secrets. Install the App only on
repositories it should review. Runtime-minted tokens request only the permissions
and repository scopes needed by their role:

| Token role | Repository scope | Installation permissions |
|------------|------------------|--------------------------|
| Reviewer API | Current repository only | `contents: read`, `pull_requests: write`, `issues: write`, `actions: read`, and `checks: read` |
| Reviewer API with `status_checks: enabled` | Current repository only | Same permissions, with `checks: write` replacing `checks: read` |
| Reviewer API with effective SARIF upload enabled | Current repository only | Same permissions plus `security_events: write` |
| Git fetch with push disabled | Current repository plus configured cross-repository write targets | `contents: read` |
| Git fetch/push with push restricted or enabled | Current repository plus configured cross-repository write targets | `contents: write`, `workflows: write` |
| Cross-repository read checkout | Configured read repositories only | `contents: read` |

The reviewer, Git, and cross-repository read credentials are minted separately
when their permissions or repository scopes differ. The current repository
always remains in the reviewer and Git token scopes; configured cross-repository
targets cannot displace it. Cleanup attempts to revoke every internally minted token,
including tokens minted before a later role fails. Caller-owned `GH_TOKEN` and
the job-token fallback are never revoked by mergeCraft. A revocation that fails
does not change the run's outcome; the log and the step summary name it.

If the reviewer App is absent or minting fails, review attempts retain the
job-token fallback. `prApproveEnabled: false` makes normal publication COMMENT,
but this is not a security boundary: GitHub pull-request write permission also
allows APPROVE, and a compromised review action can forge its own checks.

This repository has no separate approval App. Do not treat a review from the
reviewer App as privileged approval in repository policy: the product's merge
gate is the `mergecraft-approval` check run (with the companion `mergecraft`
check run), and an App review is not an eligible CODEOWNER approval. The
`mergecraft review` name is this repository's workflow job name, not a commit
status. App registration, installation and secret entry are operator steps;
merging workflow code does not configure the App. Validate checks and review
authorship on a benign same-repository PR after the workflow reaches the default
branch. Do not retire the old PAT secret until all users of it have been
checked; this change does not delete secrets.

The structural check also carries `external_id=<run ID>:<run attempt>`.
The approval gate requires that exact attempt identity, so an older image
that does not emit it cannot pass the gate. Deploy the updated image and
workflow together; a matching run URL alone is insufficient after a rerun.

## Authentication target preflight

Run `mergecraft init`, then `mergecraft provider list` to identify your configured
provider label or id. For local evaluation, use
`mergecraft provider auth <label-or-id> --scope local`; this needs no GitHub login
or network access to GitHub. Provider validation may contact the provider.
For Actions adoption, use `--scope github` (the interactive default), or `--scope
both` to write both destinations. `--cwd` selects the repository whose origin
and local credential file are used. The CLI displays the destinations before
requesting a credential.

GitHub preflight conservatively requires repository administration permission
and access to its Actions secret public key. Push access alone is insufficient;
unknown or denied access stops before credential collection. A token can still
lack secret write permission even after the read preflight; the write reports
that failure, including partial success for `--scope both`. Local evaluation of
an upstream clone should always use explicit `--scope local`.

Provider auth writes indexed `LLM_PROVIDER_<N>` credentials for the configured
entry. Legacy environment names in the provider compatibility table describe
legacy inputs, not the names written by `provider auth`.
