# Troubleshooting

Symptom-first fixes for the failures new installs hit most often.

**Audience:** consumer (product and setup documentation)

Start with the commands that read state without changing it:

```bash
mergecraft doctor                     # git, providers, analyzers, auth, config, MCP wiring
mergecraft provider status --github   # roster, credentials, workflow wiring, repo secret presence
mergecraft workflow sync --check      # exits non-zero when a roster model has no credential step in the workflow
```

`provider status --github` needs a token with `repo` scope (`gh auth token` or
`GITHUB_TOKEN`); without one, the remote fields read `unknown`
([agent roster](agent-roster.md)).

## Private base fetch or Quickstart smoke fails

On a private repository, check the first failed step. If **Ensure PR base ref
exists locally** failed, confirm the base branch still exists and the workflow
has `contents: read`. Refresh the [hardened example](workflows.md#example-2--hardened-review-as-a-required-check)
and keep `persist-credentials: false`.

Maintainers can exercise the entire Quickstart on disposable repositories.
Set repository variables `SMOKE_PUBLIC_REPO` and `SMOKE_PRIVATE_REPO` to the
corresponding `owner/name` values. Each repository needs Actions enabled and
a single trusted root commit on `main`. **Use dedicated scratch repositories
only.** Cleanup force-resets `main`, closes smoke PRs, removes smoke branches
and deletes provider secrets. The workflow verifies the canonical repository
name and visibility before making changes.

Provision `SMOKE_REPO_TOKEN` scoped to those repositories with permission to
push workflows, manage secrets and PRs, read Actions runs and reset `main`.
Set `SMOKE_PROVIDER_API_KEY` with a provider spending limit. Missing secrets
produce `skipped (secrets not provisioned)` and the keyless check still runs.

Check inputs offline with `python3 scripts/quickstart_smoke.py run --dry-run
--repo owner/scratch --expect-repo owner/scratch --visibility private`.
After approving provider spend, run each scenario from a trusted branch.

```bash
gh workflow run quickstart-smoke.yml --ref test -f visibility=public -f install=release
gh workflow run quickstart-smoke.yml --ref test -f visibility=private -f install=release
gh run list --workflow quickstart-smoke.yml --limit 5
```

The default target is public. Select `install=source` to exercise the checkout
or `install=both` for sequential checks. Record the run ID, Actions URL,
scratch review URL, visibility, install mode and cleanup result. On failure,
record the first failing stage and sanitized error from `gh run view RUN_ID
--log-failed`. Check the published release and checkout independently.
A live pass requires a submitted review for the smoke commit and successful
cleanup. A green keyless check alone provides no live evidence.

## The review never starts, or the check never appears

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| No `mergecraft` check on the pull request | The workflow file is not on the base branch yet, or the trigger does not match the event. The default scaffold listens for `pull_request` (`opened`, `ready_for_review`, `synchronize`) and `workflow_dispatch` only. | Merge the workflow first, then push a commit or run `workflow_dispatch`. Comment triggers are an opt-in pattern in [workflows](workflows.md). |
| The check is missing on a pull request that only touches ignored files | Workflow-level `paths-ignore` skipped the whole run. | Use the [`ignore_paths` Action input](action-reference.md#when-every-changed-file-is-ignored) so the run reports its decision. |
| A changelog-only or minified-only pull request shows neutral approval | All changes were ignored and no policy rule blocked them. | The starter job requires success. The hardened workflow allows a verified neutral ignore-paths skip. |
| A lockfile-only pull request fails approval | The reviewer skipped every changed file, including a dependency lockfile. | Have a human verify the dependency changes. To include lockfiles in future reviews, disable `review.ignorePathDefaults` on the base branch and remove any matching custom globs. |
| A comment such as `@mergecraft review` does nothing | Only `OWNER`, `MEMBER` and `COLLABORATOR` commenters are authorized, the comment body is never read for authority, and the default scaffold has no comment trigger. | [Comment-trigger authorization](workflows.md#comment-trigger-authorization). |
| A fork pull request is skipped or reviewed without secrets | Fork pull requests are untrusted: no secrets, read-only tools. This is the [trust tier](glossary.md#trust-tier) working as designed. | Review the fork locally with `mergecraft review`, or read the [security model](workflows.md#security-model) for the `pull_request_target` trade-offs. |

## Credentials

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| The run fails at start with an empty secret such as `CLAUDE_CODE_OAUTH_TOKEN` | `provider auth` stores indexed `LLM_PROVIDER_<N>_*` secrets; the workflow passes only the secrets named in its `env:` block. If the two differ, the container never sees the credential. | Run `mergecraft workflow sync --check`. If it reports an unwired provider, run `mergecraft workflow sync --apply` and commit the workflow. Secret names per provider: [provider reference](authentication.md#provider-reference). |
| The hardened template reports that the review was skipped | Its credential gate found none of the secret names it tests for. | Confirm the secret exists (`mergecraft provider status --github`) and that the template is current (`mergecraft workflow sync --check`, then `--apply` if it reports a gap). |
| `refresh token was already used` (ChatGPT subscription login) | `CODEX_AUTH_JSON` rotates its refresh token on use, and the Action does not write the refreshed login back. | Re-run `mergecraft provider auth openai`, or switch to `OPENAI_API_KEY`, which does not expire ([authentication](authentication.md)). |
| `mergecraft review` finds no credential after `provider auth` | The default scope is `github`, which stores an Actions secret and writes no local credential. | Add `--scope local` (or `--scope both`), or use `--dry-run` to print the prompt without calling a model. |
| `gh` errors during `provider auth` | `--scope github` and `--scope both` call `gh secret set`. | `gh auth login`, or use `--scope local`. |
| A model is skipped | There is no credential for that model's provider. | experimental `mergecraft models list`, then authenticate that provider. |

## Results and exit codes

Exit codes are contractual; the full table is [EXIT-CODES](EXIT-CODES.md).

| Code | Meaning | What to do |
|------|---------|------------|
| `10` / `11` | Non-blocking / blocking findings | Read the findings. `11` fails the merge gate by design. |
| `20` | Inconclusive: no verdict was reached | Re-run. Typical causes are a model that returned no structured output, or hunks that never reached the reviewer (the check is `neutral`). To report a coverage gap without making the run inconclusive, set `review.coverage.onIncomplete: warn` ([REVIEW-CHECKS](REVIEW-CHECKS.md)). |
| `30` | Configuration error | experimental `mergecraft config validate`. A YAML syntax error, an unknown key on a security or runtime block, or a duplicate key aborts the run on purpose ([config failure policy](config-failure-policy.md)). |
| `40` | Provider or infrastructure failure | Check the provider credential and quota, then re-run. |
| `50` | Timed out | Raise the Action `timeout` input or shrink the change ([action reference](action-reference.md)). |

`mergecraft-approval` is computed from typed findings and run state, never from
review prose. If it fails, read the blocking findings with
the experimental `mergecraft findings export --pr <number>`; prose cannot override a blocker. The
difference between the two checks is in the
[glossary](glossary.md#checks).

## A Gemini run is refused

The error starts with `gemini run refused:` and the review falls to the next
configured reviewer. The Gemini reviewer cannot be used in a repository that holds a
`GEMINI.md` file (anywhere, in any letter case) or, in the working directory, a
`.gemini/` folder, or when a `.gemini/.env` file sits in the working directory or a
folder above it: the Gemini CLI loads such files as its own instructions and
configuration, and mergeCraft cannot switch that off. A run is also refused, and its
answer discarded, when such a file appears during the run (for example when the pull
request adds one and the reviewer checks the pull request out). It also appears when another reviewer on the same checkout runs
repository tools in place (analyzers or static checks on the trusted tier) while the
Gemini reviewer runs: that Gemini run is ended and the review continues with the others.
A Gemini reviewer runs analyzers with a read-only checkout, so tools installed in the
repository (a type checker in `.venv`, say) are withheld for it; the analyzer rows say
so. The error also
appears when the `gemini` CLI on the path is not the version mergeCraft supports (the
error names it; install that version, as the Action image does). Configure another
reviewer for such repositories, or remove a `.gemini/.env` that sits above a local
checkout. Details:
[REVIEW-CHECKS](REVIEW-CHECKS.md) (The Gemini reviewer is not used on a repository with its own Gemini files).

## A config change breaks the whole run

`.mergecraft/config.yaml` is strict on security and runtime settings: a key an
older pinned Action image does not know fails the whole config load. Upgrade the
pin first, then write the key ([upgrade](upgrade.md)).

## Still stuck

Report bugs and questions at
[github.com/alexhawat/mergeCraft/issues](https://github.com/alexhawat/mergeCraft/issues).
Report security problems through [SECURITY.md](../SECURITY.md), not a public issue.

## See also

- [Installing mergeCraft](install.md)
- [Authentication](authentication.md)
- [Exit codes](EXIT-CODES.md)
- [Upgrade](upgrade.md)
- [Uninstall](uninstall.md)
