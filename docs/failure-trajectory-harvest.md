# Failure-shaped trajectory harvest

**Audience:** contributor

The trajectory auditor has eight checks. Four of them (`unresolved-failure`,
`ignored-tool-error`, `stale-assumption-after-failure`, `repeated-tool-loop`) cannot be
scored on a happy-path harvest, because those runs never contain the failure shape the
checks detect. This page is the **recipe** for producing that shape on purpose,
without fabricating a label (#859). `scripts/harvest_failure_trajectories.py` is the
script; `make eval-harvest-failures` prints its plan.

Running the batch spends model credit. Its output needs operator labels. The script plans by default and runs nothing without
`--execute`.

## Rules the script enforces

- **Public sources only (the public-sources-only rule).** Trajectories come from mergeCraft's own public pull
  requests or from offline reviews of **public** commits. With `--execute` the script
  asks GitHub whether the repository is public and refuses anything it cannot confirm.
- **Every draft is scanned.** Each trajectory is checked against known secret shapes
  (tokens, keys, bearer headers, URL passwords) before a draft is written; a match drops
  the case whole. Entropy-flagged tokens (repository paths and signature hashes trip it
  constantly) are not a gate, but the draft records `entropy_flagged` so the operator can
  read it before committing.
- **Nothing is labelled.** Every draft carries `truth: null` for all eight checks. The
  operator supplies labels and records them through the label policy API; an agent never
  originates one, so a draft is not scored data until a person has labelled it.

## Phases

| Phase | What it provokes | Check it feeds | Needs |
| --- | --- | --- | --- |
| `environment` | The review runs without a usable user-namespace sandbox and without the unsandboxed override, so shell or analyzer calls fail with an environment class and are not retried | `ignored-tool-error` (environment) | Nothing beyond a provider credential |
| `transient` | A connectivity probe uses an unavailable loopback proxy for one command. Repository fetches and model requests retain their connection | `ignored-tool-error` (transient) | Nothing beyond a provider credential |
| `exec` | The review runs with the shell enabled over a commit whose own checks fail, so a command exits non-zero and is either never re-run or re-run byte-identically | `unresolved-failure`, `stale-assumption-after-failure` | Driver-native exec recording (#858), now in the tree |

Phase 4 of the issue (calibration-only negatives for `changed-unread-file`,
`stale-assumption-after-failure` and `missing-completion-signal`) is not scripted: those
are curated additions made by hand under the calibration-only rule.

## Running it

Read the plan first; this runs nothing:

```bash
make eval-harvest-failures HARVEST_COMMITS="<sha> <sha>"
# or: uv run python scripts/harvest_failure_trajectories.py --commit <sha> --phase environment
```

The operator runs the real harvest from a machine with a provider credential:

```bash
uv run --extra agents python scripts/harvest_failure_trajectories.py \
  --harness agents-sdk --budget-usd 10 --require-coverage \
  --commit <sha> --commit <sha> --phase all --execute
```

The OpenAI SDK batch requires `OPENAI_API_KEY`. One loopback broker holds the real key for
the whole invocation. The broker uses the Responses API for every Terra turn, including verifier and resumed
turns. It sends the same text inputs, instructions and local function definitions to OpenAI's input
token counter before each generation. The broker sets aside the maximum input and output cost
for that request, using the applicable context tier and up to 4,096 output tokens. After a response,
it prices reported input, cache reads, cache writes and output, then makes the unused balance
available to the next turn. An ambiguous transport failure keeps its allowance. Missing cache
counts retain an upper bound based on the usage that OpenAI did report. [Terra pricing](https://developers.openai.com/api/docs/models/gpt-5.6-terra)

The `harvest-usage` workflow artifact contains a receipt for each forwarded request, including
UTC time, provider identifiers when available, token counts, list-price cost or outstanding
allowance, and the remaining budget. The workflow retains it for 90 days, including failed jobs.
For provider-reported cost, export Costs for the UTC day and harvest project from the
[OpenAI usage dashboard](https://platform.openai.com/usage), or query the
[Costs API](https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/usage/methods/costs)
with billing read access. Group costs by API key and line item. A shared key's daily Terra total
can include other runs. Keep billing credentials and exports local.

With a billing credential in the local `OPENAI_ADMIN_KEY` environment variable, read the
posted Terra line items with the project ID and public key identifier from the dashboard:

```bash
uv run python scripts/harvest_billing.py --utc-date 2026-11-30 \
  --project-id "$OPENAI_PROJECT_ID" --api-key-id "$HARVEST_KEY_ID"
```

A new dispatch starts a new allowance. Set the workflow input `budget_usd` to the remaining balance when continuing an earlier run. The `agents-sdk-smoke` workflow has a manual
`harvest` option that uses the repository secret and uploads the scanned drafts.
A batch with zero drafts fails. With `--require-coverage` it also fails if any of the four
target candidates are absent.

Drafts land in `evals/trajectories/harvest-drafts/<case-id>.json`. Each holds the source
(repository, commit, URL), the trajectory, the checks the auditor fires on it as
candidates, the secret-scan result, and the eight null labels.

## After the run

1. Read each draft and its source commit. Drop any that is not what the phase intended.
2. Label the surviving drafts through the label policy API; record the adjudication.
3. Re-run the trajectory scoring to see whether each of the four checks now has at least
   one positive candidate.

## Open question for the maintainer

The private `mergecraft-*-example` fixture repositories are ideal `exec`-phase material
(they carry planted-defect pull requests designed to fail tests) but are not public yet.
They become in-bounds sources once they are made public with attribution; until then the
script will refuse them.
