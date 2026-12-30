# Finding carryover

A merged pull request keeps its inline review comments forever. Nobody re-opens
a merged pull request. So a finding mergeCraft raised, that the author neither
fixed nor rebutted, is not deleted — it is simply never read again.

Carryover turns those threads back into work. It reads a pull request's review
threads, keeps the ones that still represent open questions, and files each as
an issue keyed by the finding fingerprint the reviewer already stamps into every
inline comment.

## The two commands

```bash
# experimental commands: read-only export, then carryover dry run / apply
mergecraft findings export --pr 161 --output-format markdown
mergecraft findings export --pr 161 --output-format json
mergecraft findings carryover --pr 161
mergecraft findings carryover --pr 161 --apply
```

`--repo owner/name` selects the repository; without it the commands read
`$GITHUB_REPOSITORY`. Authentication comes from `INPUT_TOKEN`, `GH_TOKEN`, or
`GITHUB_TOKEN`, in that order.

`export` never writes. `carryover` writes only under `--apply` — the bare
command prints its plan, so a repository can be swept and inspected before the
sweep is trusted with a trigger.

## What survives the merge

A thread carries over only when all of these hold:

| Rule | Why |
|------|-----|
| mergeCraft raised it | Human review threads belong to the humans who wrote them. Detected by the finding fingerprint, or the review footer on comments predating fingerprints. |
| It is still unresolved | A resolved thread is a finding the author already dealt with. `--include-resolved` overrides. |
| No human replied | A reply means somebody already ruled on the finding; re-filing it overrules them. `--include-answered` overrides. |
| Its comments were read in full | A thread longer than one page could hide a human reply past the cap, and a sweep that cannot see every reply cannot claim nobody answered. `--include-answered` overrides. |

The bar is deliberately high. A carryover issue nobody wanted is worse than a
finding that stays on the PR, because the first teaches maintainers to ignore
the label.

Threads whose anchor GitHub marked outdated **are** carried over — an outdated
anchor means the line moved, not that the concern was addressed. The filed issue
says so.

## Why re-running is safe

Idempotence rides on the **carryover key** — the pull request number plus the
finding fingerprint — not on run bookkeeping. Every filed issue embeds
`<!-- mergecraft-carryover:v1:<pr>:<fingerprint> -->` in its body, and every
sweep reads those keys back out of the `mergecraft-carryover` label first —
open **and** closed issues, because a closed one means that finding was handled
on that pull request, not lost.

Sweeping the same pull request twice therefore files nothing the second time,
which is what makes it safe on a trigger that can fire more than once.

## Open-PR finding ledger

While a pull request is open, mergeCraft keeps a **finding ledger** in its
formal PR reviews. Each row is an HTML marker:

`<!-- mergecraft-ledger:v2:<fingerprint>:<state>:<metadata> -->`

The fingerprint is the same review-taxonomy hash stamped on inline comments.
`<metadata>` is URL-encoded JSON with the optional fields `round_index`,
`recorded_at` (ISO 8601 UTC), `source` and `reason`. Older reviews may still
carry v1 rows (`<!-- mergecraft-ledger:v1:<fingerprint>:<state> -->`), which are
read but never written. States are `open`, `resolved-by-change`, `stale`,
`disputed`, `waived`, `deferred`, `unpublished` and `withdrawn`. Every inline
finding the review publishes is recorded as `open`; `deferred`, `unpublished` and
`withdrawn` cover findings that overflow the inline budget, miss the
verification budget, or are dropped by the verifier before publication.
Only reviews written by an expected publisher (the reviewer App's bot login or
the PAT the run publishes with — never the shared `github-actions[bot]`) are
folded into the ledger; see `docs/self-review.md` for that authorship rule.
These markers are hidden in GitHub's rendered review. A withdrawn fingerprint
remains in the ledger for later runs, but its finding is absent from the visible
review body and inline comments.

To search ledgers and threads across pull requests, build the local
[review history](review-history.md).

The ledger survives ephemeral Action checkouts. Review history is folded across
runs, and legacy progress comments are read during migration. Read it with:

```bash
# experimental command
mergecraft findings ledger --pr 161 --output-format json
```

**No double-filing.** The ledger never creates GitHub issues. Post-merge
carryover (`findings carryover`) files issues for unresolved **published**
threads only, so deferred findings, which never became a thread, are disclosed
on the PR without spawning issues. A sweep run while the pull request is still
open skips every fingerprint the ledger records. Once the pull request is merged
or closed, the ledger no longer suppresses anything, so every unresolved
published thread is filed.

**Size bound.** GitHub caps a review body at 65,536 characters. The run record
names the first 100 reviewed files and change findings and points to the review
packet for the rest. The ledger block gets at most 30,000 characters. Past that,
the oldest rows (by `recorded_at`) are left out of the newest review, and a
visible note says how many. Earlier reviews still carry those rows, and the
ledger is folded across all of them.

**Serialization precondition.** The final upsert does not re-fetch the live
comment: the run's own snapshot is authoritative for a comment it owns, which
keeps a trust question off the hot path. That is safe only while runs on one pull
request are serialized, and the self-workflow and the `init` scaffold carry a
concurrency group for exactly this. A consumer workflow **without** a concurrency
group can interleave two runs on one pull request, and the later upsert wins, so
the sticky ledger may reflect the earlier run until the next upsert corrects it.

The key is scoped to the pull request on purpose. If the same finding is
reintroduced by a *later* pull request, that is a regression and deserves its
own issue; keying on the fingerprint alone would let a long-closed issue
silently suppress it. Issues also carry a bare `mergecraft-finding` marker
alongside the key, so anything already reading finding markers still sees one.

The label is created up front rather than assumed: GitHub silently drops unknown
labels for actors without push access, and a dropped label would break the next
run's dedupe read and file duplicates forever.

Findings that predate fingerprints get one derived from path and body. It is a
stable, deterministic identity — enough for dedupe, since both sides derive it
the same way — but not necessarily equal to what a fresh stamp of the same
finding would produce, because the derivation hashes whatever the posted comment
ended up containing.

## When the sweep refuses to write

Two cases where a partial write would be worse than no write, because the
closing event that triggered the sweep does not fire again to correct it:

- **More threads than one page holds.** `--apply` refuses the whole plan rather
  than filing page one and exiting clean, which would bury everything past it.
- **An issue that could not be created.** The remaining findings are still
  attempted, but the failures are reported and the command exits non-zero, so
  the run is visibly red instead of falsely green.

## Automation

`.github/workflows/findings-carryover.yml` runs the sweep on
`pull_request_target: [closed]`, gated to merged pull requests. A pull request
closed without merging was abandoned, and its findings went with it.

**Writes are opt-in.** Set the `CARRYOVER_AUTO_APPLY` repository variable to
`true` to let merges file issues. With it unset, the automatic path runs as a
dry run and only logs what it would file — see the known gap below for why that
is the default.

The workflow never checks out or executes pull request code, and the PR number
reaches the CLI through `env:` rather than a `run:` interpolation. It needs
`issues: write`.

Note that `pull_request_target` checks out the repository's **default** branch,
not the pull request's base branch. The sweep therefore runs whatever build of
the CLI is on the default branch when the pull request closes, so
the experimental `mergecraft findings` commands must already be merged there for a run to do anything.

`workflow_dispatch` backfills pull requests that closed before the workflow
existed. Manual runs are dry by default; tick **apply** to file.

## Known gap

The sweep's signal is *unresolved*, which assumes the reviewer resolves the
threads it has satisfied. It only does so under a deliberately narrow rule.
When an incremental re-review publishes, the run closes one of its own open
threads only when all of these hold:

- **The code under it changed.** The thread's anchored line falls inside a
  hunk of the diff since the last reviewed commit, or GitHub marks the thread
  outdated. Another edit elsewhere in the same file is not enough, and a thread
  with no known line is left open.
- **Every comment in it is mergeCraft's.** Each comment carries the mergeCraft
  marker *and* was posted by an expected publisher: the configured reviewer
  App's bot login, or the login of the personal access token the run publishes
  with. The shared `github-actions[bot]` login never counts, because any
  workflow in the repository can post as it. A human reply keeps the thread
  open. A run with no expected publisher (job-token only) closes nothing and
  logs one line saying why.
- **The finding is no longer raised anywhere in the submission.** A finding
  that was raised again stays open whether it was posted inline, demoted into
  the review body, or deferred past the inline budget.

A thread that fails any of these stays open, so a fix that landed away from the
anchored line, or any run without an expected publisher, leaves threads open
for findings that are in fact fixed. A sweep then carries over findings that were
already fixed. That is why `CARRYOVER_AUTO_APPLY` defaults to off and the
automatic path is a dry run: review what the sweep would file on your own
repository before letting merges write.
