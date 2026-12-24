# Pull request review artifacts (prototype)

mergeCraft can publish each completed review as a self-contained HTML document in
the pull request's **Artifacts** tab, pinned to the commit the review inspected.
The feature uses GitHub's **Pull Request Artifacts** public preview (announced
2026-12-15) and is off by default.

## Requirements and availability

- GitHub.com with the account's **Feature preview → Pull Request Artifacts**
  enabled. GitHub documents artifacts as a public preview that may change.
- A token that can write to the pull request (`pull-requests: write`). The
  default Action token usually has this; a workflow must not downgrade it.
- The review must have been published as a formal review verdict bound to the
  reviewed head commit. Skipped, lite, diagnostic-only, sticky-only, failed or
  mismatched publications publish no artifact.

## Enable it

Repository settings (`.mergecraft/config.yaml`):

```yaml
review:
  artifacts: true
```

Default is `false`. The Action input overrides the repository setting in both
directions, so a workflow can enable it on one job or disable it per job:

```yaml
- uses: alexhawat/mergeCraft@<pinned-sha>
  with:
    review_artifacts: enabled   # or disabled; unset defers to review.artifacts
```

An unrecognised input value resolves to disabled with a warning. On an untrusted
tier, `review.artifacts` from the checked-out configuration is dropped, so a
fork-controlled config cannot turn publishing on; the operator-owned
`review_artifacts: enabled` workflow input still applies.

## What is published

The Action sends one `PUT /repos/{owner}/{repo}/pulls/{pull_number}/artifacts/mergecraft-review`
request with the JSON body `{"type": "embedded_html", "body": "<html>…", "commit_oid": "<reviewed head SHA>"}`
(the shape used by GitHub's `gh-pr-artifact` client). The stable name
`mergecraft-review` means a later review replaces the artifact and records a new
version pinned to its own commit. Nothing is posted when the packet has no full
reviewed head SHA.

The document contains only data already in the run's Merge Evidence Packet:

- the verdict (agent terminal verdict and structural decision), callout tier and
  the run's triage tier;
- the pre-merge deterministic-check table and blast-radius classification and
  checklist, when recorded;
- every finding grouped by severity with a stable anchor, file/line location,
  message, evidence snippets, remediation, suggested fix and metadata;
- counts of analyzer, CI, agent and total findings;
- the full analyzer-sourced findings table and disposition ledger (settings
  provenance, per-source counts, entries, suppression audit, orphaned hits);
- CI-sourced findings; changed-line coverage counts and uncovered ranges;
- run and agent metadata and the changed-file list.

`draft_notes` are rendered only as a warning that the review ended without a
result, with each drafted claim as plain text and no severity, location or
remediation. They are never counted or shown as findings.

The HTML embeds its CSS inline, loads no scripts, fonts, images or network
resources, and HTML-escapes every packet string (paths, messages, analyzer and CI
output included). Rendering is deterministic. The published review comment is
unchanged in this prototype; there is no pointer line back to the artifact.

## Known gaps in the prototype

The evidence packet schema does not currently carry CI failure clusters or
mutation-testing results. The artifact names those sections as not recorded
rather than inventing data. Adding them needs the run state to persist those
sections into the packet first. The artifact is not a gate: callout tiers are
presentation derived from the packet verdict, not a new policy signal.

## Failure behaviour

Publishing is best effort and happens after the formal review and its status
checks exist. HTTP 403, 404 (preview unavailable or too old a token), 422, 5xx,
network errors, render errors and malformed responses are logged as warnings and
skipped. They never change the review, its checks, learnings, or the merge
outcome. Sink-scan hits suppress publication.

The request schema was checked against the official `gh-pr-artifact` client
source and the GitHub docs; the preview API, token scope and whether a workflow
token can publish on every account are not verified live from mergeCraft.
