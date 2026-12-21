# Security Policy

## Reporting a Vulnerability

Please **do not** open a public issue for security vulnerabilities.

Report privately via [GitHub Security Advisories](https://github.com/alexhawat/mergeCraft/security/advisories/new).
You will receive an acknowledgement as soon as possible.

## Security response

When a private advisory is opened, maintainers follow this process:

1. **Acknowledge** the reporter (target: as soon as possible; aim for two
   business days).
2. **Triage** severity and affected versions; confirm a reproduction privately.
3. **Patch** on a private fork or embargoed branch; do not discuss the
   vulnerability in a public issue until disclosure.
4. **Release** a fix on `main` and in a new pre-release, and
   credit the reporter unless they ask otherwise.
5. **Disclose** on the agreed date (see coordinated vulnerability disclosure
   below).

This section is the maintainer runbook. It does not replace the private
advisory form above.

## Coordinated vulnerability disclosure

mergeCraft uses **coordinated disclosure**. After a fix is available (or the
reporter and maintainers agree no fix is required):

- Publish a GitHub Security Advisory with affected versions and the
  patched release.
- Give reporters a reasonable window to confirm the fix before the advisory
  goes public.
- Do not require public proof-of-concept before acknowledgement.

## Supported Versions

This project is under active early development; only the latest published
pre-release (currently `0.1.0a9`) and `main` are supported.

## Review-only product boundary

mergeCraft is **review-only**. Reviewers may identify, investigate, verify,
explain, prioritize, and suggest. They must not edit source in the reviewed
tree, apply fixes, commit, push, or open a code-changing pull request.

Production modes are Review, IncrementalReview, and Plan. `mergecraft
capabilities` prints this manifest.

The separate opt-in `Discuss` Action handles native review-thread mentions in
a tool-free model call. Its only write is a reply to the existing, bound inline
thread. It cannot be selected by a regular review.

## Security model

mergeCraft is BYOK (bring-your-own-key/subscription): the review talks
directly to the model provider you configure (Anthropic, OpenAI, etc.), and
there is no mergeCraft-operated service in the path.

One optional feature sends review content to a second vendor. **Jev** calls
TypeSafe's hosted System One API (`https://api.typesafe.ai`) with your
`TYPESAFE_API_KEY`. It is off unless `jev.enabled: true` is set in
`.mergecraft/config.yaml` **and**
`TYPESAFE_API_KEY` is available. When both hold:

- a local review that is not a dry run (`mergecraft review`, or the
  `mergecraft mcp serve` review tool) sends the changed hunks with their paths,
  the full diff, each finding's message, path, lines and cited code, and the
  claims in the rendered review;
- the GitHub Action's PR review (`mergecraft gha`, with `TYPESAFE_API_KEY` in
  the workflow environment) calls Jev whenever it writes its run record: after
  a full review, a lite review, or a run whose model verdict was not accepted,
  and on untrusted (fork) runs too. Each call sends the full PR diff and its
  hunks with their paths and each finding's message, path, lines and cited
  code; when the run has a review body it also sends the claims in it. On an
  untrusted run the text is fenced as untrusted, but it is still sent. The
  answer is shown as an advisory section of the run record and never changes
  the approval. With `risk.mode: jev` the Action also sends an excerpt of the
  PR diff before the review starts;
- The removed `verify-behavior` feature is not shipped; offline review sends no behaviour-verification report.
  reproduction claim together with the page text it observed.

mergeCraft keeps only the fields each question pack needs, but it does not
redact that content, so secrets in the diff go too. Leave `jev.enabled` off
if your code may only go to your model provider. The full list of what is sent
per call is in
[docs/jev-gate-patterns.md](docs/jev-gate-patterns.md#data-sent-to-typesafe).

- Provider credentials (`ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN`,
  `OPENAI_API_KEY`, `CODEX_AUTH_JSON`, …) live only in your repo's GitHub
  Actions secrets and the ephemeral Action container's environment.
- `src/mergecraft/utils/secrets.py` filters sensitive env vars before they
  reach the agent subprocess (`build_agent_env` / `filter_env`) and the
  sandboxed `shell` tool (`resolve_env`); the `git` MCP tool (`_run_git`)
  still inherits the process environment and is not covered by this filter.
  See `tests/test_security_parity.py`, `tests/utils/test_secrets.py`, and
  `tests/test_security_md_residual.py` for the enforced behavior.
- `mergecraft auth claude` / `mergecraft auth codex` write secrets straight
  to `gh secret set` in the target repo — the token is never printed, logged,
  or transmitted anywhere else.
- Analyzer and static-check tooling (`actionlint`, `zizmor`, `ShellCheck`,
  `Hadolint`) run locally inside the Action container; see
  [docs/REVIEW-CHECKS.md](docs/REVIEW-CHECKS.md) for the full list of what a review
  checks and what it deliberately never reports.

## Agent credential broker (Codex)

When Codex runs on `OPENAI_API_KEY` without a usable `CODEX_AUTH_JSON`
subscription bundle, mergeCraft starts a loopback credential broker in the
parent process before privilege drop. The Codex subprocess receives a per-run
throwaway bearer token under `CODEX_API_KEY` (the variable Codex 0.174 sends as
its API-key sign-in) — not the real API key. A stolen bearer is useless
outside the container and after the run ends.

**What the broker covers**

- The API-key authentication path only
- The real `OPENAI_API_KEY` stays in the broker's memory (parent, pre-`setpriv`),
  never in the agent environment, `$CODEX_HOME/auth.json` or logs
- Commands Codex starts exclude `CODEX_API_KEY` and `OPENAI_API_KEY` through
  the written `shell_environment_policy`; `CODEX_API_KEY` is stripped, redacted
  and checked like `OPENAI_API_KEY`
- Upstream model calls are allow-listed and proxied via `security/egress.py`
  helpers (`allow_egress`, `pinned_http_transport`)

**What the broker does not cover**

- **ChatGPT subscription auth (`CODEX_AUTH_JSON`).** When subscription auth is in
  use the broker declares itself **inactive**; the subscription bundle remains
  readable at `$CODEX_HOME/auth.json` under the agent uid. Operators who want
  broker coverage must clear `CODEX_AUTH_JSON` and configure `OPENAI_API_KEY`
  instead — gaining credential isolation at the cost of per-token API billing
  rather than subscription billing.
- **Non-brokered API-key runs.** The credential handoff change applies only to
  the active broker; runs without a broker keep their existing environment.
- **Outbound egress.** A compromised agent can still reach the internet and
  exfiltrate what it can read (including a private repo tree). This lane makes
  the API credential worthless, not unreachable.
- **Proxy environment variables as egress control.** `HTTP_PROXY`,
  `HTTPS_PROXY`, and `ALL_PROXY` are not an egress wall and must not be treated
  as one.

The run record states whether the broker was active for each Codex run. See
also [Operator trust policy — agent credential broker](docs/trust-policy.md#agent-credential-broker).
