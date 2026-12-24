# Operator trust policy — two axes, three levels

mergeCraft separates **what may run** against a checkout from **what the
agent's own output may unlock**. The operator knob `trust.selfReview` adjusts
the first axis for same-repo `pull_request_target` runs only. It does **not**
make the agent's own output a formal approval; see
[Approval and the merge gate](#approval-and-the-merge-gate).

**Audience:** consumer (operators wiring self-review on their own repository)

## Why two axes

| Axis | Question | Typical consumer |
|------|----------|------------------|
| **Execution trust** | May trusted-tier analyzers and repo-executable config run against this checkout? | Analyzer provisioning, sandbox posture |
| **Authority trust** | May the agent's own terminal output unlock approval semantics on this run? | `create_pull_request_review`, gate-facing verdict tools |

Earlier versions conflated both questions in a single `trust_tier` from
`derive_trust_tier()`. That function's `pull_request_target → untrusted`
return **still applies to authority** unless the operator explicitly opts into
`full`. Execution trust is derived beside it — never by editing that return.

Read more: [`src/mergecraft/config/trust_policy.py`](../src/mergecraft/config/trust_policy.py),
[`src/mergecraft/analyzers/trust.py`](../src/mergecraft/analyzers/trust.py).

## Three levels (`trust.selfReview`)

Configured in `.mergecraft/config.yaml` (default when absent: `off`).

```yaml
trust:
  selfReview: "off"   # quote — YAML 1.1 coerces bare off/on to booleans
  agentSandbox: "dispatch"  # see the agentSandbox ladder below
```

Valid levels: `off`, `analyzers`, `full` (default when absent: `off`).

| Level | Execution trust (same-repo `pull_request_target`) | Authority trust | Real GitHub APPROVE |
|-------|--------------------------------------------------|-----------------|---------------------|
| `off` | Untrusted (today's default) | Untrusted | None from the agent (COMMENT review plus the `mergecraft` check) |
| `analyzers` | Trusted — trusted-tier analyzers may run | Untrusted — agent cannot APPROVE | None from the agent (COMMENT plus the check) |
| `full` | Trusted | Trusted — agent may unlock approval semantics on this run | Agent path, only when `prApproveEnabled` is true |

**Fork PRs are unaffected at every level** — both axes stay untrusted regardless
of `selfReview`.

## `trust.agentSandbox` — Codex sandbox override ladder

The Action input `codex_sandbox` (env `MERGECRAFT_CODEX_SANDBOX`) is a **request**
to skip Codex's nested bubblewrap/Landlock sandbox. Whether that request is
honoured is decided by `trust.agentSandbox` in the **base snapshot** at run
start — the same snapshot rule as `selfReview` A PR-head edit cannot
raise its own tier mid-run.

Valid tiers (tightest first): `never`, `merged-only`, `dispatch` (default),
`same-repo`.

| Tier | Grants `danger-full-access` when… |
|------|-----------------------------------|
| `never` | Never |
| `merged-only` | Bound head SHA is an ancestor of `origin/<default-branch>` (after fetch) |
| `dispatch` | `workflow_dispatch` on a non-fork head |
| `same-repo` | Any non-fork head (`workflow_dispatch`, `pull_request`, `pull_request_target`) |

**Fork floor (hard):** a fork head refuses in **every** tier. No config value,
Action input, or event name reaches it. This is the boundary:
the override cannot take effect on a fork head (not merely on
`pull_request_target` — same-repo `pull_request_target` may grant at
`same-repo`).

**`merged-only` caveat:** an open PR's head is not yet on the default
branch, so this tier does **not** give a working shell during PR review. It
exists for scheduled audits and post-merge sweeps on the default branch. "On the
default branch" only implies "reviewed" where merging requires review (for
example branch protection with required checks) — it is not a substitute for
your merge policy.

**Residual risks** (documented in the scaffolded config comment):

- A fork PR checked out onto a local branch looks like a same-repo head. —
  `trust.sandboxTrustedAuthors` below narrows this to commits carrying
  allow-listed emails, but it does not authenticate the author (see its
  [limits](#what-the-author-gate-does-and-does-not-establish)).
- Adding a collaborator widens `same-repo` to anyone with write access.

Inspect and configure:

```bash
mergecraft trust show
mergecraft trust set-agent-sandbox dispatch
mergecraft trust set-agent-sandbox same-repo --i-understand-same-repo-sandbox
```

Upgrade the pinned Action image **before** writing `agentSandbox` in config —
`TrustSettings` is `extra="forbid"`, so an unknown key against an older pin
fails the whole config load. The same ordering applies to
`sandboxTrustedAuthors` below.

Run manifest fields (`agent_sandbox_tier`, `agent_sandbox_honoured`, …) land in
the evidence packet alongside the `trust_*` keys.

### `trust.sandboxTrustedAuthors` — author gate on the override (additive-only)

`same-repo` (and, more narrowly, `merged-only` and `dispatch`) rest on "a branch
in this repository was written by someone I trust." They cannot tell that from
"a branch in this repository exists" — a fork PR checked out with `gh pr
checkout` and pushed to `origin` on a local branch looks identical to a
same-repo head. `trust.sandboxTrustedAuthors` adds a second condition:
"same-repo **and** every commit in the PR head range carries an author and
committer email I listed." It is a consistency check on commit metadata, not
a proof of who wrote the commits; read
[what it does and does not establish](#what-the-author-gate-does-and-does-not-establish)
before relying on it.

```yaml
trust:
  agentSandbox: "same-repo"
  sandboxTrustedAuthors:
    - "alex@example.com"
    - "release-bot@example.com"
```

**Default-off, additive-only semantics:**

- **Empty (the default)** — no author gate. Behaviour is exactly what
  `agentSandbox` alone would produce; existing consumers see zero change.
- **Non-empty** — every commit in the PR head range must have **both** its
  author email and its committer email on the list (case-insensitive), or the
  override is refused. One foreign commit refuses it.
- **Additive only.** The gate can turn a tier-granted override into a refusal;
  it can **never** grant an override the tier itself refuses. The fork floor
  still runs first and still wins — an all-trusted commit range on a fork head
  changes nothing.

### What the author gate does and does not establish

The gate reads the author and committer emails that `git log` reports and
compares them with the list. Both are free-form fields that whoever creates a
commit sets, for example with `git -c user.email=<address> commit`. A commit
whose emails match the list therefore shows that the metadata matches, not that
the listed person wrote or approved the content. mergeCraft does not check
commit signatures or GitHub's commit verification status.

In practice:

- It catches accidental mixing: a branch that picked up commits from an
  unlisted contributor, a bot, or an unrelated fork without anyone rewriting
  the metadata.
- It does not stop an author who chooses to put a listed address on their own
  commits. If a fork author can get a branch pushed to `origin`, the author
  gate does not separate that branch from a trusted one.
- The controls that bound that case are the ones outside this setting: the
  fork floor above, who can push branches to the repository (write access), and
  your merge policy.

Do not treat an `agentSandbox` value other than `never` as safe against a
hostile author on the strength of this list alone. Requiring verified commit
signatures would be a stronger check; it is not implemented.

**Fail closed.** If the commit range cannot be computed — no base sha resolves
from the event or `origin/<default-branch>`, the `git log` call fails, or it
returns no commits when commits were expected — the override is refused, not
granted. A detection failure is never treated as "no foreign commits."

Run manifest fields carry the outcome: `agent_sandbox_author_gate` is one of
`not-configured` (list empty), `passed`, `refused`, or `unevaluated` (the tier
itself already refused, so the gate was never the deciding factor), plus
`agent_sandbox_author_gate_offending_email` when a specific commit tripped it.

**The same applies here:** `TrustSettings` is `extra="forbid"`, so writing
`sandboxTrustedAuthors` against a pinned Action image that predates this field
fails the whole config load. Upgrade the pin first, confirm the new schema is
live, **then** write the key.

### Why `full` is not the default

`pull_request_target` runs read PR-authored content as part of reviewing it.
The agent's own `approved: true` narrative cannot be the thing that unlocks a
real merge approval on that trigger — that is the reason for the
authority/execution separation. Default `off` preserves today's posture byte-for-byte.

`full` is an explicit operator opt-out of that separation for **their own**
repository. It requires:

- `mergecraft trust set-self-review full --i-understand-this-grants-approval-authority`
- A warning at CLI write time and at run start (`trust_policy.py`)

It must not appear as the happy-path recommendation in consumer docs.

## Approval and the merge gate

mergeCraft publishes a COMMENT review plus the `mergecraft-approval` check when
`status_checks` is enabled, and that check is the merge gate. There is no separate App approval workflow: a
formal APPROVE is posted only at `selfReview: full` (authority trust) with
`prApproveEnabled` true, and only when the run's own terminal verdict allows it. Normal COMMENT-only publication is behavior, not a
token permission boundary; a compromised reviewer can forge its own checks.

The trust levels above are not GitHub token permission restrictions. At
`selfReview: full`, `prApproveEnabled: false` is what keeps normal publication at
COMMENT; enabling `prApproveEnabled` lets the run's own terminal verdict post
APPROVE.

The reviewing workflow (`mergecraft.yml`) stays on `pull_request_target` only.
Do not add a `pull_request` trigger to earn "trusted" tier: it hands credentials
to PR-controlled workflow definitions.

Read more: [Security model — structural approval](workflows.md#security-model).

## Base-snapshot rule

The effective trust policy is resolved **once at run start from the base tree**
— the same snapshot that supplies `.mergecraft/config.yaml` on
`pull_request_target` (default-branch workflow definition + default-branch
config). A PR that edits `trust.selfReview` on its own branch **cannot raise
its own tier** during that run.

Implementation:

- `RepoSettingsSnapshot` carries `config_hash` at snapshot time.
- `resolve_trust_policy()` reads `trust.selfReview` only from that snapshot.
- A mismatch during the run fails closed (same primitive as other snapshot guards).

Inspect the live posture:

```bash
mergecraft trust show              # effective policy + resolution source + hash
mergecraft trust set-self-review analyzers   # writes committed config (patches comments)
mergecraft trust set-self-review full --i-understand-this-grants-approval-authority --gh-apply
# --gh-apply opens a default-branch PR so pull_request_target sees the change
# a second --gh-apply reuses the same branch/PR instead of failing on 422
```

`--cwd` selects every target — both the `.mergecraft/` path and git resolution.

## A PR's own analyzer config never applies to its own review

The base-snapshot rule covers the trust knobs; the analyzer settings follow it. The
`analyzers.*` block — `enabled`, `overrides.<id>.enabled`, `overrides.antislop.rules` /
`ignore`, `baseComparison`, `inlineBudget`, `impact` — is resolved **from the PR's base**,
never from the checkout under review:

| Event | Analyzer settings come from | Packet `analyzers.settings_resolved_from` |
|-------|------------------------------|--------------------------------------------|
| `pull_request_target` | the operator-owned base checkout snapshot | `base_snapshot` |
| `pull_request`, `workflow_dispatch` / comment runs bound to a PR | `git show <base sha>:.mergecraft/config.yaml` (falling back to `origin/<base ref>`) | `base_sha` |
| no PR base to read (push, offline review) | the run-start snapshot | `run_start_snapshot` |
| base unreadable, or its config is a symlink | built-in defaults (fail closed, with the reason recorded) | `defaults` |

A symlinked `.mergecraft/config.yaml` on the base is refused, not followed. Built-in
defaults can only run *more* analyzers than a repo configured, never fewer than the
operator-owned base allows.

A head-side change to `analyzers.*` is therefore **reported, not applied**: the
`self-silencing` analyzer flags a loosening edit (an analyzer disabled, a path added to
`ignore`, a rule turned off, a lowered budget) and the blast-radius classifier keeps a
PR that edits `.mergecraft/**` or analyzer/linter config out of the auto-merge lane, but
the review of that same PR still runs the base's analyzers. To change analyzer
configuration, land it in its own PR; it applies from the next PR on.

Run manifest fields (`trust_self_review`, `trust_execution`, `trust_authority`,
`trust_resolved_from`, `trust_config_hash`) land in the evidence packet so
readers of a review can see the posture it was produced under.

## Agent credential broker

Separate from `trust.selfReview` — this addresses what credentials the Codex
agent subprocess can read during a review run.

When Codex authenticates with `OPENAI_API_KEY` (and `CODEX_AUTH_JSON` is absent
or unusable), mergeCraft routes model API calls through a loopback credential
broker started in the parent process. The agent receives a per-run throwaway
bearer as `CODEX_API_KEY` (the variable Codex 0.174 sends as its API-key
sign-in); the real key never enters the agent environment, `$CODEX_HOME/auth.json`
or logs. Commands Codex starts also exclude `CODEX_API_KEY` and
`OPENAI_API_KEY` through the written `shell_environment_policy`.

| Posture | Broker | Credential exposure |
|---------|--------|---------------------|
| `OPENAI_API_KEY` only | Active | Throwaway bearer in `CODEX_API_KEY` only — a stolen token is useless after the run |
| `CODEX_AUTH_JSON` (subscription) | **Inactive** | Raw subscription bundle remains agent-readable at `$CODEX_HOME/auth.json` |

### Subscription vs API-key trade

Clearing `CODEX_AUTH_JSON` and running Codex on `OPENAI_API_KEY` **enables**
broker coverage. The cost is billing: per-token API usage instead of ChatGPT
subscription pricing. The broker does not broker subscription auth — deleting
`auth.json` ends the subscription session for that run.

### What the broker does not cover

- **Outbound egress stays open.** A hijacked agent can still send whatever it
  can read; for a private repo the tree itself remains a real residual.
- **`HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` are not egress controls.** Do not
  configure or document them as a wall.

The run record (`broker_active`, auth mode fields) states whether the broker
covered each Codex run. Read more: [SECURITY.md — agent credential broker](../SECURITY.md#agent-credential-broker-codex).

## Related pages

- [Workflows — security model](workflows.md#security-model)
- [Threat model — trust knob boundary](THREAT-MODEL.md#operator-trust-knob)
- [CLI — `mergecraft trust`](cli.md)
- [Glossary — trust tier](glossary.md#trust-tier)

### Same-repository pull requests in forks

A pull request between two branches of the same repository is a same-repository
review even when that repository is itself a fork. Trust compares the head and
base repository IDs, falling back to their case-insensitive `full_name` values
when IDs are unavailable. Missing or deleted repository metadata keeps the
untrusted floor. The repository's `fork` ancestry flag does not grant or remove
trust by itself.
