# What mergecraft checks for

> **Agent-facing artifact:** `.github/skills/code-review/` is what mergeCraft injects
> into the reviewing agent at runtime; this file is the human-facing catalog of the
> same checks.

> **Doc status (W7 + catalog C6):** §2 describes the analyzer platform and the expanded
> P0–P3 catalog. Long-tail tools default to **disabled** unless repo config or detection
> enables them.

Every check mergecraft applies when it reviews a pull request, grouped by what it is looking at.

A quick orientation before the lists:

- Most of these are **judgment checks** carried out by the reviewing agent, not scripted rules. There is no rule engine — the behavior lives in the `Review` and `IncrementalReview` mode prompts in [`src/mergecraft/modes/Review.py`](../src/mergecraft/modes/Review.py) and [`src/mergecraft/modes/IncrementalReview.py`](../src/mergecraft/modes/IncrementalReview.py).
- **Mechanical evidence** comes from two layers: your repo's own gates (`staticChecks` / Makefile targets via `run_static_checks`) and mergeCraft's **catalog analyzers** (`run_analyzers`). Only **`failed`** gate status and **verified** analyzer findings become review signal — everything else is reported as skipped.
- Groups 1–3 are the ones that produce findings. Groups 4–8 govern how findings are graded, placed, filtered, and formatted — they are why the review stays short.

## Contents

1. [Code correctness and risk](#1-code-correctness-and-risk) — the review lenses
2. [Analyzers](#2-analyzers) — catalog tools + repo gates
3. [Pull request hygiene](#3-pull-request-hygiene) — the pre-merge checks table
4. [Diff coverage](#4-diff-coverage)
5. [Finding grading](#5-finding-grading)
6. [Findings that get dropped](#6-findings-that-get-dropped)
7. [Memory across runs](#7-memory-across-runs)
8. [Output shape](#8-output-shape)
9. [Address-reviews checks](#9-address-reviews-checks)
10. [Trajectory checks](#10-trajectory-checks)
11. [Deterministic run record](#11-deterministic-run-record)
12. [Policy rules](#policy-rules) — repository rules enforced at the approval gate

---

## Mechanical evidence — what counts

Mechanical evidence is what the merge-evidence packet calls **structural**
— typed `Finding`s, deterministic gate outcomes, and CI check-suite
results. It is the *only* category of evidence that can move the merge
verdict; everything else is advisory. Concretely:

- **Typed `Finding`s** — emitted by the analyzer catalog (`Finding` from
  `mergecraft.analyzers.finding`, `extra="forbid"`). Each finding carries
  `tool`, `rule_id`, `category`, `severity`, `confidence`, `path`,
  `start_line`/`end_line`, `fingerprint`, `evidence: list[str]`,
  `introduced_by_pr`, `source`, `scope`, `cluster_id`. Findings are the
  authoritative structural input to `decide_approval()`. Only `scope="change"`
  findings can block; `scope="run"` rows are advisory and partition into the
  packet's `run_health` section at assembly time.
- **Policy rows** — typed `Finding`s with `tool="policy"`, computed by
  `src/mergecraft/policy/review.py` from the repository's own rules
  ([Policy rules](#policy-rules)). They are mechanical evidence like any other
  typed row, so they block through the same predicate — and the agent's `drop`
  valve never retires one.
- **`DeterministicCheck` rows** — one per declared `staticChecks` or
  discovered Makefile target. Status is one of five: `passed`, `failed`,
  `timed_out`, `unavailable`, `declared-but-cannot-run`. **Only
  `failed`** is a negative finding; **only `passed`** is a positive
  signal. The other three are honest skips, never silent passes.
  Analyzer catalog rows add one more: `tool-error`, for an analyzer that
  ran but exited non-zero without reporting a single diagnostic (a crash,
  a config error, an unreadable file), or that exited zero with non-empty
  output its parser could not read (any exception is a tool error and makes
  the scan `incomplete`, never clean). It judged nothing, like a skip.
  A manifest can declare documented "nothing to scan" exits
  (`benign_exits`, for example osv-scanner's `128`); those report
  `passed` with a `nothing to scan` reason instead, and the pre-merge
  summary lists them as "passed with nothing to scan", separate from
  clean scans.
- **CI check-runs** — raw `check_suite` data from `mcp/check_runs.py`
  plus the cluster/blame/flaky annotations from `src/mergecraft/ci/`.
- **The agent's `approved` boolean** — **NOT** mechanical evidence. It
  is recorded on the packet as `self_assessment` and is advisory only;
  a self-assessment-only run cannot reach `auto_merge` (pinned by
  `tests/evidence/test_self_assessment.py`).

What does *not* count as mechanical evidence, even when it appears in a
check-run summary or in the agent's prose:

- The agent's review narrative — `ApprovalRecord.would_approve`,
  `result.output`, anything the model wrote.
- PR title / body / comment text (even when fenced and unfenced by
  trust tier) — see the `Trust tiers and contributor weight` section in
  `docs/REVIEW-DOCTRINE.md`.
- A "green" status with no underlying typed finding — `unavailable` /
  `declared-but-cannot-run` / `timed_out` are explicit and visible; the
  absence of evidence is itself evidence the verdict must surface.

A fail-then-pass receipt is how a fix pull request proves itself, and mergeCraft
still never runs a consumer's tests to get one. The repository's own CI runs
them on the base and on the head and uploads a JSON receipt as the workflow
artifact declared in `ciEvidence.redGreen` (`artifact`, and the one `workflow`
allowed to upload it; honoured only from the pull request base). The review
reads it only from a successful run of that workflow in the reviewed repository
on the head SHA (never a fork's run), only when the pull request's unfiltered
change set leaves that workflow untouched, parses it as data under fixed bounds
(a 2 MiB archive, a 1 MB receipt; nothing in the artifact is executed), and
accepts it only for the pull request's exact base and head SHAs. A pull request with a conventional `fix`
title or a `review.fixLabels` label needs a `proven` receipt (a test red on the
base, every listed test green on the head) for the `fix_proof` checklist gate;
without one its lane is at least `medium` with a `fix.*` reason. `fixLabels` is
honoured only from the pull request base, so a pull request cannot change its
own label list. See
[`docs/red-green-receipts.md`](red-green-receipts.md).

The merge-evidence packet's `decision` row is computed by
`mergecraft.agents.gates.decide_approval(findings, *, run_succeeded,
tier)` from these structural inputs. When the packet is given directly
to `decide_approval(packet, …)`, the explicit `Decision` row on the
packet wins over every other signal — including the recorded
`self_assessment`.

## Terminal verdict vs structural verdict (VP2)

A review run is not complete until the agent records a **terminal
submission** through `submit_review_verdict`. Provider success and review
prose are not a verdict, and recording a verdict is not publishing it: the
agent records, and the run publishes.

- **Agent verdict** — the model's `approve` / `request_changes` choice,
  summary, and structured findings submitted through the typed MCP tool.
  This is the only signal that answers "did a review happen on this
  attempt?"
- **Structural verdict** — what `decide_approval` computes from typed
  findings, `run_succeeded`, and trust tier. Narrative output and
  `ApprovalRecord.would_approve` are advisory only and never override a
  confirmed blocker.

**Schema vs semantic validation.** The tool rejects unknown fields and
invalid verdict enums at parse time. After schema validation,
`validate_submission` applies semantic rules server-side: `request_changes`
with zero findings, `approve` over a verifier-confirmed Critical/Major
blocker, and `approve` while a required deterministic gate failed are all
rejected with a typed `rejection_reason`. A rejected submission does not
set `terminal_submission_received` — the attempt is fallback-eligible and
maps to `RunOutcome.inconclusive`, same as no submission at all. A policy row
is one of those blockers, and it is never withdrawable: `drop` retires agent
claims, not a row the repository's own rules produced.

**Why prose is not authoritative.** Text such as "LGTM" in `result.output`
has never been an input to `decide_approval` and cannot approve a pull
request. A run whose provider returned successfully but never called
`submit_review_verdict` now reports `inconclusive` (`neutral` check
conclusion) instead of `passed`.

**The run publishes the recorded verdict.** After the final attempt's
submission is accepted, the run posts it to GitHub as one review whose inline
comments are the submission's findings. It posts once per head: if the agent
already published the same verdict, nothing is posted again. If an earlier
attempt already published a *different* verdict on the same head, nothing is
posted either (GitHub cannot take a review back, and a second one would
duplicate every inline thread), and the run reports `inconclusive`, naming the
verdict GitHub shows and the one it recorded. A published review that shows
fewer findings inline than were recorded lists the missing ones in the publish
response. A recorded verdict that never reached GitHub reports `inconclusive`
with its own reason. An object-form anchor 422 (`pull_request_review_thread.line`)
keeps every comment that still anchors, demoting only the ones that cannot; a
second refusal falls back to a body-only review (`publicationIncomplete`), and
a run whose published review is missing any recorded finding inline ends
`inconclusive`. Each fresh run still posts its own review.

**GitHub rate limits.** A review write refused with a rate limit waits for the reset
GitHub names when it fits the run's budget (`min(900 s, time left before the run deadline
minus 120 s)`, or 60 s when the run has no deadline); a primary limit's reset wait is
padded by one second. A reset beyond the budget stops the write at once with a named
rate-limit error reporting the reset time in UTC, instead of waiting and re-sending a
refusal GitHub will repeat. Read retries follow the same rule within their 60 s cap; a
`Retry-After` within the budget is still honoured as asked.

**Changed-line coverage.** A verdict is only worth reading if the whole change
reached the reviewer. At the end of the run mergeCraft accounts for every
changed hunk of the PR diff: a hunk is *covered* only when every added line in
it lies in an observed read range; a partly read hunk is uncovered and its
unread added-line spans are reported. Receiving the diff is not evidence that it was read, so
reading another file covers nothing, and neither does a command whose printed
lines cannot be told from the command line — `tail`, `grep`, `rg`, `awk`, `git diff`/
`git log`/`git grep` and any pipeline. A whole-file read (`cat`, `bat`, `less`, `more`,
`nl`, `git show HEAD:<path>`) or an explicit span (`sed -n 'A,Bp'`, `head -n N`) covers
the lines it returned. Source and diff reads use the same file operands. In shell
commands a word beginning with an unquoted, unescaped `#` starts a comment.

For a checked-out pull request, mergeCraft checks the commit and tracked files
after checkout and before accepting a verdict. If the commit changed, the index
or tracked files are dirty, or Git cannot verify them, the review is incomplete.
Only reads of the stored diff retain credit. A clean checkout is needed to retry.
A pull request read earns credit only for complete lines whose returned text
matches the same path and line numbers in the reviewed commit or the stored
diff, even if an edit is reverted before the verdict. Missing text, including
a native tool's display-only receipt, proves no line.

`git show REV:<path>` counts only when `REV` is the reviewed
commit; a read of the base version covers no added line. A local review records no
reviewed commit, because its diff may hold uncommitted changes, so there `git show
REV:<path>` covers nothing and the prompt points to `read_diff` instead. A command that names two line
counts, or carries an option that prints something else (`--help`, `--version`), covers
nothing. When the output was cut, only the lines that came back count: the
end of a long `shell` output, the start of a `git show` preview, and none where the
harness does not say which lines it kept. A read that failed or ran in the background
covers nothing. A changed file Git prints as binary is shown as text when it is
readable, whatever `.gitattributes` says; a file that still has no readable text is
listed as unreviewable, unless its type is a listed opaque type (see **Source
coverage** below).
Absence of read evidence counts as uncovered, not unknown. Files GitHub sent line counts for but no patch (`no_inline_patch`)
and files beyond the files-API page cap (`diff_truncated`) are listed and can
never be cleared, because there are no lines to hand back; generated, minified
and vendored hunks removed by policy are listed as `excluded_generated` and do
not count against completeness. Before the verdict is accepted, one nudge names
exactly the unread ranges so the reviewer can read them and submit again; that
nudge fires once per session, or up to three times while at least 200 lines
and more than a tenth of the change are still unread. Removed lines count too when
only the diff can show them, such as a deleted file. A re-review is asked for the
whole pull request, as the gate is, and a review posted directly gets the same nudge.
If anything is still
uncovered, the run is
`inconclusive` (a `neutral` check)
even though a verdict was submitted; a Critical or Major finding still makes
`mergecraft-approval` conclude `failure`. The checks and the run record state
it (`Coverage: 41/44 hunks, 3 uncovered → inconclusive`) and the packet's
`coverage` section carries the detail. Set `review.coverage.onIncomplete: warn`
to keep the verdict and only report the gap.

Claude Code's numbered read results and Gemini CLI's read results count
alongside OpenCode reads and observable shell commands. A request alone earns
no credit: Claude Code is credited with the numbered lines a result returned,
Gemini CLI with a file it returned in full or with the line range it reports.
A read whose result shortened a long line, a search, a failed read and a read
made by a Claude Code subagent earn nothing. Cursor Cloud does not review pull
requests; a permitted cloud run needs a reachable MCP server and observable reads. If the
cloud run supplies no read evidence, coverage remains `not_observed`.

On a promotion, `review.promotionCredit` (off by default) lets the gate skip files
that only already-reviewed pull requests touched; see
[Promotion credit](workflows.md#promotion-credit).

`review.coverage.onIncomplete: warn` keeps the run's outcome, and never approves:
while any changed hunk is unread, `mergecraft-approval` concludes `neutral` and
an `approve` verdict is published as a comment rather than an APPROVE review.

**Deterministic triage before dispatch (`review.fastPath`).** Off by default.
When enabled in the operator's base-side config (a `pull_request_target`
run — head-side config is never honoured), mergeCraft decides from the diff
alone, before the MCP server and the agent exist, whether an LLM review is
worth running. Five recognizers answer "is *every* change in this diff of this
kind?": `pinBump` (each changed line pair differs only in a 40-hex SHA or
`sha256:` digest, always the same single old → new pair), `prose` (only
`.md` / `.txt` edits outside code fences, front matter and high-stakes
paths, never a dependency manifest, lockfile or agent-instruction file, proved
against the head-side text), `whitespace` (the same tokens before and after;
indentation counts in whitespace-sensitive languages), `generated` (only
lockfiles or generated paths, with no manifest or generator config beside
them; each file under a `generated/` directory needs a generated-file marker
such as `Code generated … DO NOT EDIT` or `@generated` in its first 20 lines,
and a mode-only or binary change never matches) and `commentOnly` (only `//` line comments changed, in a closed list of
`//`-comment languages — `.ts .go .java .kt .c .h .cc .cpp .hpp .cs .swift`.
JavaScript (`.js`, which can hold JSX) and `.jsx` / `.tsx` are excluded because a
JSX text child can start with `//` and render; Rust because a lifetime's lone `'`
defeats the quote check; `Package.swift` because SwiftPM reads its first comment;
and Go `_test.go` files (an `// Output:` comment is a test assertion) and Go files
marked `DO NOT EDIT` (generated). A Java file with a `\u` unicode escape
(translated before lexing, even in comments) and a C-family file with `??` (a
trigraph can splice the next line) are refused. Each changed line must be `//`,
one space and a plain alphabetic first word, so `//go:build`, `// +build`, `///`
and `// @ts-ignore` never match; a removed line must be replaced by an added
one. The diff and the head-side file must be printable ASCII and are split on
newlines only, and a file with a backtick, a raw-string marker, any `/*`, a
Swift `#/` regex literal (it can span lines) or a quote left open at the end of a line is refused, so the lexer over the head text
proves every changed line is a comment; every `#`-comment language is refused.
For the listed languages a recognised edit proves no runtime change, but a
comment can still carry tool directives for linters, coverage or code
generators; a directive-word list (`fallthrough`, `fall`, `Output`, `nolint`,
`NOLINTNEXTLINE`, `istanbul`, `IWYU`, `noinspection`, `ReSharper`, `detekt`,
`pragma`, `build`, `Code`, …) refuses the
known ones on a best-effort basis. A renamed or copied file is never recognised as
comment-only or whitespace-only, because the path itself carries meaning. A mixed diff matches nothing and gets a
full review. `skipLlm` opts each
recognizer in; a pin bump also needs every `pinBump.requireChecks` check to have
passed on the head SHA **from a GitHub App named in
`pinBump.trustedCheckApps`** — a check-run name is chosen by its creator, and
the `github-actions` runs of a `pull_request` workflow come from the head ref, so
neither can vouch. A skipped run posts the `mergecraft` check stating
`Tier: skip (pinBump) — no LLM review ran`, names the checks it relied on,
**never grants `mergecraft-approval`**, and records the tier in the evidence
packet and the shadow log. With `review.fastPath.lite.enabled`, the two cases a
skip leaves out — a recognizer that matched but is not in `skipLlm`, and a pin
bump whose verifying checks have not passed — get a `lite` review instead: one
non-streaming call to an operator-registered OpenAI-compatible provider
(`lite.provider`, `lite.model`), with the diff inlined and no checkout, MCP
server, specialists or verifier. The `lite.tokenCap` (default 50,000) is checked
before the call: an upper-bound prompt estimate plus `maxOutputTokens` over the
cap, a missing credential or an unregistered provider downgrades the run to the
full review, and a diff is never truncated. A `lite` run posts its findings as a
review comment, states `Tier: lite — single-call review, cap N tokens`, records
the cap and the tokens used in the evidence packet, and **never grants
`mergecraft-approval`**: the `mergecraft` check is `neutral`, or `failure` on a
Critical or Major finding, and usage over the cap or a malformed answer is
`inconclusive`. Any read
failure, truncated listing or file without a patch is a full review. The PR
title, body and labels are never inputs. Neither tier skips policy: before a
`skip` or `lite` tier takes the agent's place, the repository's policy rules are
evaluated on the complete changed-path list, read for the run's own head and
base commits, and a blocking rule (one scoped over `**/*.lock`, say) fails
`mergecraft-approval`. When that cannot be done (a listing that cannot be
pinned or is truncated, a base commit the checkout does not hold, an evaluation
error) the run gets the full review instead.

**Files that steer reviews are never `skip` or `lite`.** One check runs before
every recognizer. A diff that names an instruction or skill file (`AGENTS.md`,
`CLAUDE.md`, `GEMINI.md`, a `SKILL.md`, Copilot instructions, Cursor and
Windsurf rules, a `review.instructionExtraFilenames` name), a file under the
`references/` directory of a review skill, agent configuration (`.claude/`,
`.cursor/`, `.codex/`, `.gemini/`, `.opencode/`, `.agents/`, `.github/prompts/`
and the like) or anything under `.mergecraft/` is never `skip` and never `lite`
on this path, whichever recognizer its changes match: a verified pin bump
inside `AGENTS.md`, a marked generated file named `generated/AGENTS.md` and a
prose edit to a skill reference are all reviewed. The check covers every file
instruction discovery can load, so no content-based shortcut takes a change to
text the reviewer may be told to follow away from the reviewer. A rename or
copy counts under both names, and a diff section whose path cannot be read
counts as such a file. The same check applies to ignored paths and to
re-approval, below. Outcomes decided from the event rather than the files (the
draft policy, the same-head and superseded-head skips) do not read file content
and are unchanged.

**Re-approval over changelog prose (`review.fastPath.reapproval`).** Off by
default; needs `review.fastPath.enabled` in the operator's base-side config.
A `reapproval.paths` entry that names a file which steers reviews, a
`review.instructionExtraFilenames` name included, is never carried over.
When mergeCraft already passed the pull request on an earlier head `P` and the
only PR-authored change since is prose in a `reapproval.paths` file (the root
`CHANGELOG.md` by default) — a one-line changelog fix, or a merge of the base
branch whose only conflict resolution was the changelog — the run issues the
prior verdict for the new head `H` with zero LLM calls and skips the full-diff
reads, the agents, the analyzers and the static checks. The prior pass counts
only as the newest `mergecraft-approval` check run on `P` that concluded
`success` from a GitHub App named in `reapproval.trustedCheckApps`
(`github-actions` is refused), and `P` must be the head of the newest
mergeCraft review (a review of `H` itself is never replaced). Its summary must
carry the review stamp every run with `reapproval` enabled writes — `Pull
request: #N`, `Target branch: <ref>` and `Review policy: sha256:<digest>` — and
all three must match this run. The policy digest covers the base side's
`.mergecraft` directory, the running workflow file and the mergeCraft version,
so a changed config, learnings, rules, Action pin or version is a changed
policy. Without a well-formed `GITHUB_WORKFLOW_REF` naming a workflow file
that exists at the base revision there is no digest: the run neither
re-approves nor writes a stamp. Three comparisons are read: the PR's changes at `P` (`base...P`), at
`H` (`base...H`) and everything since the review (`P...H`, whose merge base
must be `P`). Every path changed since the review is accounted for, or the run
is the normal review: a qualifying path the pull request changes at `H`, by an
in-place edit proven prose against the head text (no code fence, front matter or
indented code), or a path inherited from the base, which holds the base's
version at `H`. A qualifying-named path the pull request does not change at `H`
is inherited, and at least one PR-authored qualifying change is required. Every other PR-authored change at `H` must equal the reviewed one exactly
— status, rename source, blob and patch — which also proves the base side of
each reviewed file is unchanged, so a clean merge whose upstream edit overlaps
a reviewed file is reviewed. File modes, which the compare API omits, must
match at `P`/`H` and at both merge bases. A source edit hidden in a merge
resolution, a new or deleted file, a mode change, a changed policy or target
branch, a force-push that rewrote `P`, a 300-file compare listing, or any read
failure is the normal review. Re-approval does not skip policy either: before
the prior pass is reused, the repository's policy rules are evaluated on the
pull request's complete changed-path list, read for the run's own head and base
commits, with the operator's base-side policy snapshot that re-approval
already requires. Any policy row on that list, or a policy check that cannot be
done (a listing that cannot be pinned or is truncated, an evaluation error), is
the normal review. The result is published on the exact new head:
both checks state `Tier: skip (reapproval)`, the prior review link, the
compared SHAs and merge bases, the qualifying path, how every changed path was
accounted for, what ran on this head, what was reused and what was skipped;
`mergecraft-approval` carries the prior `success` over (only with approval
authority, and a blocker still fails it). Other required checks are not reused
and must pass on the new head. The packet records the reuse in
`triage.reapproval`.

**Ignored paths (`ignore_paths`, `review.ignorePaths`).** Changed files whose
repo-relative path matches an ignore glob are cut from the diff the reviewer
reads (`diffPath`, `incrementalDiffPath`) and from the changed-line coverage
universe, so they are out of scope rather than unread. A rename or copy is matched on both
its source and its new name and leaves review only when both are ignored, so
`git mv src/auth.py CHANGELOG.md` is still reviewed. `checkout_pr` names them
in `ignoredPaths`, and the review body lists them under "Not reviewed (ignored
by config)". The globs are the `ignore_paths` Action input, `review.ignorePaths`
and, unless `review.ignorePathDefaults: false`, the built-in defaults. At any depth
these cover `CHANGELOG.md`, minified `*.min.js` / `*.min.css` files and the
[known dependency lockfiles](workflows.md#ignoring-paths). Other `*.lock`
files stay in scope unless an operator glob matches them.
A directory named `generated` is not proof of generator output, so its files are
reviewed unless a glob such as `**/generated/**` names them. Globs use the same
dialect as policy `scope.path` and declared Scope paths: `*` stays inside one
directory and `**` spans zero or more. The YAML
half is read from the operator's side only — the base snapshot of a
`pull_request_target` run, the base commit's config on any other pull request —
so a pull request cannot ignore its own files. A file that steers reviews (the
list under "Files that steer reviews" above) is never ignored: the matcher checks
this before any glob, so neither the default `**/CHANGELOG.md` nor an operator's
`**` takes `.cursor/rules/CHANGELOG.md`, a skill reference or
`.mergecraft/config.yaml` out of the reviewer's diff, and a pull request that
changes one is never an all-ignored skip. When the complete file listing of
a `pull_request` / `pull_request_target` run is ignored, the agent never starts:
the run records `Tier: skip (ignorePaths)`. A changed dependency lockfile in
that listing creates a Major change-scoped finding and fails `mergecraft-approval`,
even if only an operator glob ignored it. Other skips leave approval neutral unless
a policy rule blocks it. Before the skip,
the repository's policy rules are evaluated on the complete changed-path list,
exactly as on a reviewed pull request, and a blocking rule (one scoped over
`**/*.lock`, say) fails `mergecraft-approval` instead of leaving it neutral. If
policy cannot be evaluated there, the agent runs; that includes a checkout that
does not hold the pull request's base commit (a shallow checkout of the default
branch), unless the policy is the operator's own base-side snapshot. The listing that proves every
path is ignored is read for the run's own head and base commits; a run whose
event does not name both, a pull request that moved meanwhile, or a truncated
listing is not proof, and the agent runs. A run the gate does not
skip — a comment-driven review, or a failed or truncated listing — is never
handed an empty scope it could approve: when the checkout's complete diff holds
only ignored files, it records the same skip tier and applies the same lockfile
rule. No GitHub approval is posted. When the files-API listing was truncated,
nothing is filtered and the whole diff is
reviewed. The coverage gate likewise never filters down to an empty scope.

**Fallback interaction.** Semantic fallback advances when
`terminal_submission_received` is false — whether because no submission
was recorded or because the validator rejected one. A valid
`request_changes` verdict with confirmed findings is a usable result and
does not trigger fallback.

## 1. Code correctness and risk

The reviewer reads the whole diff itself, then picks the **lenses** the PR actually warrants and investigates each as a falsifiable question — optionally dispatching a `mergecraft-reviewer` subagent per lens so they run in parallel. Nothing here is a fixed pass; a docs-only diff gets none of it.

Each review round records which lenses were **selected**, which were **skipped** (with reasons from deterministic routing), and which were **actually dispatched**. That set is written into the review metadata HTML comment and the merge-evidence packet so the next round — and incremental complement routing in a follow-up review — can read what already ran without re-deriving it from prose.

**Run lifecycle (S1)** — a failed or timed-out trusted-tier `setupScript` yields `RunOutcome.inconclusive` (neutral check conclusion), not a review. An under-provisioned tree never receives a review verdict. See [`docs/config-failure-policy.md`](config-failure-policy.md#setup-script-failures) for the policy table and operator checklist.

**Always in play**

- **Correctness and invariants** — bugs, races, error handling, edge cases, state-machine boundaries.
- **Data integrity and atomicity** — for any diff that writes persistent state: is the write ordered after the thing it records is confirmed, or before? does failing halfway leave a half-committed state with no rollback? is a retry idempotent, or does it double-apply?
- **Impact** — stale references left in code, tests, docs, configs, or UI after a rename or removal.
- **Copy vs code** — does every human-readable string still match what the code does? Help text, menu labels, error messages, `--help` output, README and doc claims, and the PR description's own promises.
- **Holistic** — does the PR make sense as a whole? Symmetric flows: a delete for every create, a rollback for every migration.

**Picked when the diff warrants it**

- **Security** — new endpoints, authorization, input validation, secret handling, replay / CSRF / injection, cross-tenant isolation.
- **Privilege drop ordering** — for a diff where a privileged process (root, before a `setpriv`/`sudo -u`/`su`/container-user-switch step) creates a file or directory that a later, lower-privileged process must then read or write: does the write land only after ownership is fixed for the dropped-privilege user, or does the privileged process's plain `mkdir()`/file write leave the path owned by the wrong uid? Ownership follows the *creating* process, not the parent directory's owner and not a later chmod/chown applied only to the parent — this is how mergeCraft shipped `Permission denied` bugs against its own `$HOME` and `$CODEX_HOME`/`.gemini`/`.claude` writes twice in production.
- **Performance** — N+1 queries, hot-path allocation, latency budgets, index coverage.
- **Test integrity** — meaningful coverage for the changed behavior, deterministic, no shared-state pollution.
- **User journey** — for UX-touching flows, walking the happy path and the failure modes as a user.
- **Operational readiness** — observability, alerting, forward and rollback migrations, feature flags, on-call burden.
- **Integration and cross-cutting** — API contracts between modules, backward compatibility of public surfaces, multi-service ordering.
- **Research-validated assumptions** — third-party API contracts, SDK semantics, framework directives, version-gated behavior. Only when the PR's correctness *depends* on the contract behaving a certain way, and the reviewer must cite source URLs.
- **Subsystem lenses** — invented per PR for high-stakes domains: auth, billing, payments, schema migration, webhooks, secrets, RBAC, multi-tenant isolation, cron/scheduling. Preferred over the generic equivalent, because "the billing lens" primes for double-charges and refund races in a way "correctness on billing code" does not.

**Non-anchored concerns** — deliberately hunted for after the line-anchored findings, since these have no line to point at:

- Deletion or cleanup plans for code the diff replaces or shadows.
- Rollout sequencing — what happens to in-flight state during deploy or revert.
- Coverage gaps the diff implies but does not add.
- Scope questions only a human can answer (is the legacy path going away, or is this a long-term dual track?).
- Architectural risks the diff opens up that are not a single-line bug.

## 2. Analyzers

Deterministic evidence from catalog tools and your repo's own gates. The reviewer calls `run_analyzers` (catalog) and `run_static_checks` (repo gates) early in Review / IncrementalReview — results feed the **Analyzers** and **Mechanical gates** pre-merge rows and may become inline findings.

### Repo mechanical gates (`run_static_checks`)

Your repo's own gate — unchanged from prior mergeCraft behavior:

- **Declared gates** — `staticChecks` in `.mergecraft/config.yaml`. `{files}` expands to changed paths; `suffixes` skips when no matching file changed.
- **Discovered gates** — with nothing declared, mergecraft looks for `lint`, `format-check`, `typecheck`, and `ci-static` Makefile targets. Skipped when `make` is not installed.
- **Nothing found** → skipped. mergecraft will **not** substitute a linter of its own (`except A, B:` is legal on Python 3.14 and a syntax error on 3.13 — version mismatch manufactures false positives).

Each gate returns one of six statuses; only **`failed`** is a finding:

| Status | Meaning |
|---|---|
| `passed` | ran, exit 0 |
| `failed` | ran, non-zero exit — a finding |
| `timed_out` | exceeded the per-gate timeout |
| `unavailable` | executable not installed — judged nothing |
| `declared-but-cannot-run` | gate is declared in config but this environment cannot execute it (for example `shell: disabled` on a pull-request event) — judged nothing, but the gate is visible instead of silently omitted |
| `satisfied-by-ci` | the gate did not run here, but a check run your repo **declared** as proof of it passed on this commit — green, with the check run named |

An approval can proceed without a verdict (`unavailable` or
`declared-but-cannot-run`) only for a gate discovered from the Makefile.
A gate declared in `staticChecks` still requires a satisfied status.
Failures, timeouts, unknown statuses and missing or unknown provenance
always block approval. A skipped gate supplies no evidence about the diff.

When `staticChecks` are configured but every gate is `unavailable` or `declared-but-cannot-run`, `run_static_checks` returns `ran: false` with an explicit reason and one row per configured gate so the **Mechanical gates** pre-merge row can report skipped instead of implying the repo has no gates.

#### Reusing your CI as gate evidence (`ciEvidence`, #36)

The Action image usually has no `make`, no repo venv, and none of your pinned toolchains — so a gate reports `unavailable` even when your own CI just proved it on the same commit. Declare the mapping and that finished CI stands in:

```yaml
ciEvidence:
  gates:
    lint: Verify (drift gates)   # <gate name>: <exact GitHub check-run name>
```

- **Declared only.** A check run merely *named* like a gate proves nothing — a pull request can add a workflow with any name it likes. With no `ciEvidence` block mergeCraft never reads your check runs at all.
- **Only green substitutes.** A declared check run that passed rewrites that gate's row to `satisfied-by-ci`, replacing the `unavailable` row rather than adding a second one. A declared check run that **failed** leaves the honest row in place and is reported as a CI finding — the report never claims a green gate on red evidence.
- **A gate that actually ran here always wins.** CI cannot overwrite a verdict mergeCraft produced against this diff.
- **Best effort.** No head SHA, no declared mapping, or a GitHub API error → the gate report is exactly what it would have been without the feature.

### Catalog analyzers (`run_analyzers`)

Shipped catalog spans **P0 workflow/Docker gates** (actionlint, zizmor, ShellCheck, Hadolint),
**repo-native language gates** (Ruff, type checkers, ESLint/Biome/Oxlint), **supply chain**
(OSV-Scanner, Trivy, TruffleHog), **pattern scanners** (Semgrep/OpenGrep, ast-grep),
**differential contracts** (oasdiff, Squawk, buf breaking), **agent security** (native YAML
rules on MCP/skill manifests), and **P1–P3 long-tail manifests** (Go, Rust, IaC, SQL, PHP,
Ruby, …) — each is YAML plus an existing parser, not bespoke adapter code.

Reference: [`docs/ANALYZERS.md`](ANALYZERS.md) (generated from manifests; CI-enforced).
Contributor path: [`docs/CONTRIBUTING-ANALYZERS.md`](CONTRIBUTING-ANALYZERS.md).
Offline inspection: `mergecraft review --dry-run` renders the prompt without calling a model; the analyzer catalog is in [`docs/ANALYZERS.md`](ANALYZERS.md).

**Execution preference:** `repo-native` → existing CI result → managed pinned binary → container → **skip with a named reason**. A `managed` analyzer runs only when its manifest pins a download for the platform; container analyzers are not run by the Action or the CLI, so a `container` row is always skipped; a skipped analyzer is skipped — never a finding, never a failed pre-merge row. The provisioning state of each analyzer is on the generated [catalogue page](ANALYZERS.md).

**Trust tiers:** `trusted` (same-repo PR, `workflow_dispatch`, offline `mergecraft review`) vs `untrusted` (fork PR / `pull_request_target` — no secrets, network deny-by-default, no PR-authored command construction; trusted-only manifests skip with reasons). Offline `mergecraft review` runs analyzers at trusted tier without shell.

**`shell: disabled` (#35):** hardening the workflow no longer costs you the catalog. Repo-declared gates stay withheld — they run command strings the PR author controls — but mergeCraft's own **`managed` analyzers still run when their manifest pins a download for the platform**; a managed analyzer without pinned provenance is reported `unavailable` for that reason. Container analyzers are not run by the Action or the CLI, so Presidio's `container` row is always skipped. `repo-native` manifests are withheld, each with a named reason, since they exist to run the repo's own tool against the repo's own config. What a consumer sees on a `pull_request_target` + `shell: disabled` run: analyzer rows for the managed tools that matched the diff, `unavailable` rows naming why each other manifest was withheld, and the `staticChecks` gates reported as `declared-but-cannot-run`. The full runtime × shell × trust matrix and each analyzer's provisioning state are generated into [`docs/ANALYZERS.md`](ANALYZERS.md).

**Analyzers that did not finish.** Every summary of a review names them: the
review body and the step summary in their Analyzers row, both check runs, the
combined review of a split run (per part), the text of `mergecraft review` and
its JSON output (`unfinished_analyzers`). `status_checks` only decides whether
the check runs are posted; the other places name them either way. An analyzer
did not finish when it could not start, timed out, returned an invalid report,
or exited with an error code after it reported findings. Those findings are
kept. This is information: it changes no verdict, conclusion or exit code.

**Added files and the base.** `osv-scanner`, `trivy`, `oasdiff` and `buf`
compare the change with the base revision. A file the change adds has no earlier
version, so every finding in it is new (`oasdiff` compares it with an empty
document, `buf` lints it). The earlier version is read from the base revision,
never from the reviewed tree. If the base cannot be resolved, or a file cannot be
read on one side, that file is left out and the analyzer did not finish, with the
reason. A moved file counts as added. A deleted file needs no scan.

**Scoping:** analyzers run on **head** by default; findings outside the diff hunks are dropped unless the path is an explicit exception (new file, dependency manifest, lockfile, workflow, migration). `introduced_by_pr: unknown` when no base run happened — never implied `true`. Every drop is recorded against the hit with the stage and a reason (see **Disposition ledger** below).

**Clustering:** findings that agree on path, line span, scope, attribution and normalized message text publish **one** finding with corroborating evidence and raised `confidence`. Different tools that word the same defect differently (ruff `F401` vs pylint `W0611`, for example) are not merged today. A hit merged into a cluster is recorded `merged` and points at the surviving finding's fingerprint.

**Verification:** Critical/Major analyzer hits are **hypotheses** until the read-only `mergecraft-verifier` subagent confirms, downgrades, or drops them. Drops write a reason under `## Withdrawn review findings (known non-issues)` **and** are recorded against the hit in the disposition ledger (`dropped:verifier`, or `downgraded` with the old and new severity).

**Incomplete scans.** The check summary names selected analyzers that timed out,
could not start, or returned an invalid report. Disabled tools, tools without
matching files and absent repository-provided tools do not count as failures.
When no analyzer produced a verdict the catalog stays unavailable. Findings
on a changed file withheld from the reviewer appear with path, rule ID and
severity only. Findings on unchanged files remain a count. These notices do
not change approval.

**Source coverage.** A changed file that shows no readable line is unreviewable
whatever it is called, so the run is not complete. The Action lists it in
`unreviewablePaths`; `mergecraft review` names it as a coverage limitation for every
diff source. Only these opaque types are left out, because they hold no text to review:

| Kind | Types |
|---|---|
| Images | `.avif` `.bmp` `.gif` `.heic` `.icns` `.ico` `.jpeg` `.jpg` `.png` `.psd` `.tif` `.tiff` `.webp` |
| Fonts | `.eot` `.otf` `.ttf` `.woff` `.woff2` |
| Audio and video | `.aac` `.flac` `.m4a` `.mp3` `.ogg` `.wav` · `.avi` `.mkv` `.mov` `.mp4` `.webm` |
| Archives | `.7z` `.a` `.bz2` `.dmg` `.gz` `.iso` `.jar` `.lib` `.lz4` `.rar` `.tar` `.tgz` `.whl` `.xz` `.zip` `.zst` |
| Compiled code | `.class` `.dll` `.dylib` `.exe` `.o` `.obj` `.onnx` `.pyc` `.pyd` `.so` (also `.so.1.2`) `.tflite` `.wasm` |
| Lock databases | `.lockb` |

The review, step summary and CLI list added or changed opaque files without readable
text under **Not readable as text, not reviewed**. They show Git blob sizes where
available and mark archives and compiled files that can carry code. A supplied
patch or a files API response can omit size information. These notices do not
change coverage or approval.

A pickle, a database, a PDF or a compiled program without a suffix is not on the list
and is reported. The name alone is not trusted either: readable text under an opaque
name is shown, and a script or a mostly readable file under one is reported.

A large-file pointer (Git LFS) that takes the place of a file's content is unreviewable
too, for every file name including images. A pointer that replaces a pointer is
reviewed as text.

For a rename with no patch or line counts the files API fallback checks
the old blob at the merge base. Only identical blobs count as a pure rename.
A failed lookup or a rename beyond the first 50 comparisons leaves a gap.

**Disposition ledger:** every raw analyzer hit gets a stable `hit_id` when it is parsed and must end with exactly one terminal disposition — `kept`, `merged`, `downgraded` or `dropped:<out_of_scope|baseline|withdrawn|generated|verifier>` — each with a stage and a non-empty reason. The packet carries the ledger, per-stage counts and the baseline-suppression audit rows ([`docs/evidence-packet.md`](evidence-packet.md)), and the pre-merge **Analyzers** row shows it, for example `ruff 14 raw → 3 kept (9 out_of_scope, 2 baseline)`. If a stage loses a hit without recording it, the run is **inconclusive** and a run-scoped finding names the orphaned hit ids; blockers still win. SARIF ingested via `ciEvidence.sarifArtifacts` follows the same contract.

**Self-silencing (`self-silencing`):** a deterministic, in-process analyzer — no shell, eligible on every trust tier — that makes a PR's own reduction of scrutiny visible. It reports each **added** suppression marker (`# nosec`, `# noqa`, `# type: ignore`, `// eslint-disable-next-line`, `// @ts-ignore`, `#[allow(..)]`, `//nolint`, `// NOLINT`, `# rubocop:disable`, `@SuppressWarnings`, `# shellcheck disable=`, `nosemgrep`, `gitleaks:allow`) with the rule codes it silences — markers already on base are not reported — and it reports **what loosened** in `.mergecraft/config.yaml`, `ruff.toml` / `pyproject.toml [tool.ruff]`, ESLint config and scanner ignore files (an analyzer disabled, a rule added to `ignore`, a path excluded, a rule turned off, a budget lowered); pure tightening is not reported. `Major` for a loosening edit to mergeCraft config and for a suppression on a security rule, `Minor` for style-linter suppressions, one level higher on the `untrusted` tier. The suppression stays allowed; the finding says "justify in the PR or remove".

**A PR's own analyzer config never applies to its own review.** Analyzer settings (`analyzers.enabled`, `overrides.<id>.enabled`, the `antislop` `rules` / `ignore`, `baseComparison`, `inlineBudget`, `impact`) are resolved from the PR's **base** — the operator-owned base snapshot, or `git show <base sha>:.mergecraft/config.yaml` on events whose run-start tree is the PR head — and a symlinked config fails closed to built-in defaults with a named reason. A head-side change to `analyzers.*` is therefore *reported* by `self-silencing` but not *applied*: land analyzer-config changes in their own PR; they take effect from the next PR on. The packet records where the settings came from ([`docs/trust-policy.md`](trust-policy.md), [`docs/evidence-packet.md`](evidence-packet.md)). Edits to `.mergecraft/**` and analyzer/linter config also keep the PR out of the `eligible` blast-radius lane.

**Noise budget:** inline analyzer slots cap at **8**. Analyzer overflow lands in `### 🔧 Mechanical findings` (compact tool table). Agent overflow lands in `### 🗂 Deferred findings` with full finding text (non-blocking, server-appended). Agent findings win ties; Trivial/Low value never inline.

**Lockfile:** `.mergecraft/analyzers.lock` records resolved tool id, version, source, and SHA256; the pre-merge **Analyzers** row echoes the digest.

### Credential files in local reviews

Local Git reviews withhold new credential files and name each omitted path.
A file already present at the comparison base remains in scope. Names are
case-insensitive. Dots, underscores and hyphens separate stem words.

<!-- credential-patterns:start -->
| Match | Names |
|---|---|
| Exact names | `.boto` `.databrickscfg` `.dev.vars` `.dockercfg` `.envrc` `.git-credentials` `.htpasswd` `.my.cnf` `.mylogin.cnf` `.netrc` `.npmrc` `.pgpass` `.pypirc` `.s3cfg` `.terraformrc` `.vault-token` `.yarnrc.yml` `_netrc` `application_default_credentials.json` `auth.json` `credentials` `credentials.csv` `credentials.json` `credentials.yaml` `credentials.yml` `id_dsa` `id_ecdsa` `id_ed25519` `id_rsa` `kaggle.json` `rclone.conf` `secret.json` `secret.yaml` `secret.yml` `terraform.tfstate` `terraform.tfstate.backup` `terraform.tfvars` `terraform.tfvars.json` `token.json` |
| Key, environment and state file endings | `.auto.tfvars` `.auto.tfvars.json` `.env` `.jks` `.kdbx` `.key` `.keystore` `.ovpn` `.p12` `.p8` `.pem` `.pfx` `.pkcs12` `.pkrvars.hcl` `.ppk` `.tfstate` `.tfstate.backup` `.tfvars` `.tfvars.json` |
| Tool-specific paths | `.aws/credentials` `.azure/accesstokens.json` `.cargo/credentials.toml` `.claude/.credentials.json` `.docker/config.json` `.kube/config` `.m2/settings.xml` |
| Private key prefixes | `id_dsa` `id_ecdsa` `id_ed25519` `id_rsa` |
| JSON key prefixes | `client_secret` `service-account` `service_account` `serviceaccountkey` |
| `secrets.*` data suffixes | `env` `ini` `json` `properties` `toml` `yaml` `yml` |
| Directory components | `.credentials` `.secrets` `credentials` `secrets` |
| Stem words | `adminsdk` `apikey` `apikeys` `credential` `credentials` `creds` `keystore` `passwd` `secret` `secrets` `serviceaccount` |
| Adjacent words | `oauth creds` `oauth token` `service account` |
| Stem rule extensions, also extensionless | `bak` `cfg` `conf` `csv` `env` `ini` `json` `properties` `toml` `txt` `yaml` `yml` |
| Sample words | `example` `sample` `template` |
| Source and documentation extensions | `adoc` `bash` `bat` `c` `cc` `cjs` `cmd` `cpp` `cs` `css` `cxx` `fish` `go` `h` `hh` `hpp` `htm` `html` `java` `js` `jsx` `kt` `kts` `less` `lua` `md` `mdx` `mjs` `php` `pl` `pm` `ps1` `py` `pyi` `rb` `rs` `rst` `sass` `scala` `scss` `sh` `sql` `svelte` `swift` `ts` `tsx` `vue` `xml` `zsh` |
| YAML source names outside credential directories | `mask_secrets.yml` `register_secret.yml` `secret_masking.yml` |
<!-- credential-patterns:end -->

Sample, source and documentation exceptions apply only to the stem and directory
rules. Existing matches take priority, including `.env*`, private keys in fixtures,
`.config/gh/hosts.yml`, `.mergecraft/config.local.yaml`, kubeconfig data files
and the file selected by `MERGECRAFT_ENV`. In `.ssh`, public keys and
`known_hosts` keep their existing exceptions.

Repository-backed reviews report non-UTF-8 text that needed replacement.
A saved patch passed to `--diff` contains only the displayed text. It cannot
reconstruct whether replacement characters or visible `\r` sequences were
present in the original file.

### Credentials in review output

Analyzer output, findings, logs and published comments pass one redactor. In a
command line it replaces the password and keeps the rest:

<!-- BEGIN:redaction-options -->
| Command family | Option or argument | What is masked |
|---|---|---|
| `mycli`, `cqlsh`, `twine`, `7z`, `7za`, `7zz`, `rabbitmqadmin` | `-p` | Attached or separate password |
| `cosign login`, `cf login` | `-p` | Attached or separate password |
| `sqlcmd`, `zip`, `unzip` | `-P` | Attached or separate password |
| `ldapsearch` | `-w` | Attached or separate password |
| `influx` | `-password` | Attached or separate password |
| `openssl` | `-passin`, `-passout`, `-pass`, `-k` | Attached or separate password |
| `keytool` | `-storepass`, `-keypass` | Attached or separate password |
| `mysql`, `mariadb` | `-p` | Attached password |
| `mongo` | `-p` | Attached or separate password |
| `redis-cli`, `valkey-cli` | `-a`, `--pass` | Attached or separate password |
| `docker login`, `podman login`, `buildah login`, `skopeo login`, `nerdctl login`, `finch login`, `oras login`, `oc login`, `podman-remote login` | `-p` | Attached or separate password |
| `helm registry login`, `regctl registry login` | `-p` | Attached or separate password |
| `crane auth login` | `-p` | Attached or separate password |
| `az login` | `-p` | Attached or separate password |
| `sshpass` | `-p` | Attached or separate password |
| `smbclient` | `-U` | Attached or separate credentials |
| All commands | Long options containing `password`, `passwd`, `passphrase`, `secret`, `token`, `apikey`, `api-key`, `api_key`, `creds`, `credentials`, `storepass`, `keypass` | Value after `=` or in the next argument, including in argument lists |
| All commands | `-u`, `--user`, `--proxy-user` | Password after the username |
| Login commands for `buildah`, `cosign`, `crane`, `docker`, `finch`, `helm`, `nerdctl`, `oc`, `oras`, `podman`, `podman-remote`, `skopeo` | `--password-stdin` | Password from a pipe or here-string |
| `curl` | `-u`, `-U`, including bundled options | Password after the username |
| `htpasswd` | Batch mode (`-b`) | Positional password |
| `vault login` | Positional argument | Login token |
| Authorization headers | Basic or Bearer | Credential in a header, JSON string or assignment |
<!-- END:redaction-options -->

A port or directory option stays readable: `docker run -p 80:80`, `ssh -p 22`,
`psql -p 5432`, `mkdir -p src`.

### CI pipeline intelligence (`analyze_ci_failures`)

When CI failed on the PR head, mergeCraft calls `analyze_ci_failures`, which wraps `get_check_suite_logs` and normalizes failures behind `GitHubActionsProvider`.

To discover a `check_suite_id` for a commit, call `list_check_runs` with the PR head SHA (or `get_check_suite` when you already have an id). Then pass that id to `get_check_suite_logs` or `analyze_ci_failures`.

**What is read**

- Failed workflow job/step names, exit codes, and redacted log excerpts
- Retry attempt history and **base-branch run fingerprints, read automatically**: for the workflows that failed on the PR head, the producer lists the base branch's recent completed runs, fingerprints the failing ones through the same pipeline as the head failures, and records the runs it used (`baseBranchRuns` in the tool result and on the run's CI evidence). Only a same-fingerprint `failure` clears; a passing or unrecognised base never does, and an unreadable base degrades to the unattributed report
- PR diff paths for blame overlap

**What is inferred**

- Root-cause clustering by failure fingerprint (twelve shards from one broken import → one finding)
- Flaky vs stable vs pre-existing classification from retry flips and base-branch evidence
- PR attribution (`caused_by_pr` vs `probably_not_this_pr` vs `unknown`) from diff overlap and same-fingerprint base-branch evidence — never asserted without evidence
- Truncation when more failures exist than the configured cap (default 3)

**What is explicitly not claimed**

- mergeCraft does not re-run CI, retry jobs, or push fix commits
- Non-GitHub providers (CircleCI, GitLab, Azure) are honestly stubbed — no silent empty results
- A failure outside the diff is **reported, not blamed** on the author
- Only failures from the repository's own workflows (a `.github/workflows/` path and an event other than `dynamic`) and from the base branch's required status-check contexts can block. A failed workflow run or check run from any other origin — an external app, or a dynamic Dependabot job — is recorded as a `check-run/foreign` `Minor` finding with `introduced_by_pr: "false"` and never blocks. If the base branch's rules cannot be listed, mergeCraft keeps the conservative classification and treats the failure as blocking
- When the evidence does not decide — no diff overlap and no same-fingerprint base-branch failure — the failure is **unattributed** and stays blocking; only a base-branch failure or a retry flip clears it. The **newest** completed base run of the workflow decides: once the base branch passes again, an older same-fingerprint base failure is evidence only and clears nothing
- A failure's fingerprint is its command plus its specific diagnostic line — GitHub's `Process completed with exit code N` trailer, `make: ***` and "Found N errors" summaries never count as the signature. A log with nothing but such lines also hashes the job and step, so two unrelated jobs never share an identity
- Flaky failures are named flaky rather than treated as the author's defect

The review publishes `### 🚨 CI failures` with clustered root causes, flaky/blame verdicts, and redacted excerpts. The pre-merge **CI** row reports failure count, cluster count, flaky count, PR-attributed count, unattributed count, and whether truncation occurred. Inline CI comments may carry a one-click `suggestion` when the fix is a contained single-hunk edit. Only an inline comment is posted for a `caused_by_pr` failure: an unattributed one has no proven hunk to anchor to.

**Recorded as evidence (#36).** Each clustered CI failure is also recorded as a `source: ci` finding on the run and carried into the [merge evidence packet](REVIEW-DOCTRINE.md), keeping the blame verdict it was given: a failure attributed to this PR is `Major` / `introduced_by_pr: true`; a flaky or pre-existing one is `Minor` / `introduced_by_pr: false`; and an **unattributed** one — no diff overlap and no same-fingerprint base-branch failure — is `Major` / `introduced_by_pr: unknown`. Since every gate that consumes findings is monotone in blockers, the annotation is what makes the verdict mechanical rather than a matter of wording — a flaky pipeline cannot block a clean pull request, and an unattributed failure cannot be cleared without evidence. Failed runs past the log-analysis cap (three per check suite) are recorded too, one `Major` / `introduced_by_pr: unknown` finding per run naming it, since no log was read that could clear them.

**SARIF your CI already produced.** Naming artifacts under `ciEvidence.sarifArtifacts` lets the reviewer ingest their SARIF as CI findings through the same parser the analyzer catalog uses. Default is empty, in which case no artifact API call is made. Ingested results keep their native SARIF severity (an `error` result maps to `Major`, which blocks) with `introduced_by_pr: unknown` — SARIF from another pipeline describes the tree, not this diff, so attribution stays open while the severity can still reach the gate.

**Coverage, mutation, and revert-proof reports.** `ciEvidence.coverageArtifacts` (coverage.py JSON, lcov, Cobertura) and `ciEvidence.mutationArtifacts` (mutmut, Stryker JSON) are attributed to changed functions, and changed-function resolution parses **Python only**. A report for a diff that changes no Python file parses, but produces no finding and records the skip reason `changed_function_language_unsupported`; a Python change outside any function records `enclosing_symbol_unresolved` (coverage) or `mutation_symbols_unresolved` (mutation).

`ciEvidence.revertProofArtifacts` names workflow artifacts whose JSON receipt lists changed tests run after production paths are reverted to the merge base while the pull request's test edits are kept. mergeCraft never runs those tests; it only ingests the finished receipt. A changed test that still **passes** under reverted production is a `Minor` weak-test finding (`revert-proof-weak`), attributed only to test paths the diff touched. Default gate mode is `revertProof.mode: shadow`, so findings stay out of change-scoped blockers unless the repo opts in to `enforce`. Undeclared means no artifact API call; a declared job that failed or did not upload the artifact is a finding, never a gate substitution. See [revert-proof receipts](revert-proof-receipts.md).

Implementation: [`src/mergecraft/ci/intelligence.py`](../src/mergecraft/ci/intelligence.py), [`src/mergecraft/ci/review.py`](../src/mergecraft/ci/review.py), [`src/mergecraft/ci/cluster.py`](../src/mergecraft/ci/cluster.py), [`src/mergecraft/mcp/ci_intelligence.py`](../src/mergecraft/mcp/ci_intelligence.py), [`src/mergecraft/mcp/check_suite.py`](../src/mergecraft/mcp/check_suite.py), [`src/mergecraft/mcp/check_runs.py`](../src/mergecraft/mcp/check_runs.py).

## 3. Pull request hygiene

Assertions about the pull request itself rather than its code. These always appear, as a small **Pre-merge checks** table at the top of the review body:

- **Title** — does it name the main change? Flagged when it covers only part of the diff, or names something the diff doesn't do.
- **Description** — does it explain what changed and why, and does every claim in it hold against the diff?
- **Linked issues** — for each issue the PR closes, is every stated requirement actually covered?
- **Scope** — does the diff do things neither the description nor a linked issue asked for? Out-of-scope paths get named.
- **Mechanical gates** — the result from `run_static_checks` (repo gates).
- **Analyzers** — the result from `run_analyzers` (catalog tools): how many ran, how many skipped (with reasons), lockfile digest.
- **CI** — pipeline intelligence on failing check suites: failure count, cluster count, flaky count, PR-attributed count, unattributed count, and whether truncation occurred. Flaky and probably-not-this-PR failures are reported here, not blamed on the author; a failure the evidence cannot place is reported as unattributed and stays blocking until a base-branch failure or a retry flip clears it.

A flagged row here is fixed by editing the PR's title, body, or issue links — not its code — so these never also become inline comments. The one exception is a failing mechanical gate, which is a real code finding and is raised inline too.

## 4. Diff coverage

Checks on the review process itself, so a review can't quietly skip half the PR:

- The complete raw diff is read end-to-end, using the diff's table of contents as a coverage checklist.
- On a re-review, an incremental patch covering only the commits since mergeCraft's last review scopes what is new — the full diff still establishes coverage.
- A first submission that missed regions gets a nudge listing the unread ranges: once, or up to three times while most of a large change, removed files included, is still unread.
- A high-risk change, or one with 1,000 or more added lines, whose review opened fewer than five source files beyond the diff gets a one-time nudge to read the code the change depends on before the verdict is accepted. An offline review has no risk lane at that point and is judged on size alone.
- Understanding is never delegated: subagents supply lens investigations, but the primary reviewer synthesizes and re-verifies every finding.
- **Trivially skippable** — a single-word doc typo, whitespace-only changes, comment-only changes, lockfile or generated-code regeneration, a mechanical rename, a low-risk dependency patch bump.
- **Looks trivial but is not** (small diff, big blast radius — never skipped):
  - any one-line change to SQL, regex, auth, billing, permission, or signature-verification code
  - flipping a feature-flag default, a default config value, or a retry/timeout constant
  - changing a money, tax, currency, or fee constant by any amount
  - changing an HTTP method, redirect URL, response code, or status enum
  - tightening or loosening a comparison operator (`<` ↔ `<=`, `==` ↔ `!=`)
  - renaming a public API surface
  - adding a new direct dependency
  - a "typo fix" in user-facing copy that changes meaning ("approved" → "denied")
  - a semantic one-liner buried in a formatting-only diff

### Blast-radius merge lanes

The packet's blast-radius classification is an evidence-weighted policy signal,
not an instruction to merge. `low` means the change is eligible for the
auto-merge lane after required checks pass, `medium` means assisted review, and
`high` means automatic merge is forbidden. These semantics do not enable or
disable auto-merge. mergeCraft publishes review outcomes; repository policy
controls whether and when a pull request can merge.

A pull request can declare the paths it is expected to touch with a
`Scope paths:` block of globs at the end of its body (or of an issue it
closes; the pull request body wins). The run reads it once, before the
fast-path gate, and the classifier checks every changed path, both images of a
rename, against it: a path outside the globs is `scope.drift` (`medium`), a
block with no globs is `scope.undeclared`, a block that broke a bound is
`scope.invalid`, and no block at all is `scope.unknown`, all `medium`. Only
`scope.within` passes the `scope` gate, so a pull request without a declared
scope is never in the `eligible` lane. The globs are untrusted data: bounded,
matched against the diff's path list only, never used to open a file. See
[`docs/blast-radius.md`](blast-radius.md#declared-scope).

## 5. Finding grading

Every surviving finding is graded on three independent axes before it is placed. The grade decides placement, so it isn't decoration.

- **Category** — picked by where the *consequence* lands, not what the code looks like: Functional Correctness · Data Integrity & Atomicity · Security & Privacy · Stability & Availability · Performance & Scalability · Maintainability & Code Quality.
- **Severity** — Critical (blocks merge) · Major (real fallout if shipped) · Minor (worth fixing, ships fine without) · Trivial (nit).
- **Effort** — Quick win (contained, obvious) · Heavy lift (needs design, spans files, or has migration implications) · Low value (correct, not worth the churn).

Then placement is mechanical:

- `Trivial` **or** `Low value` → a bullet in the body's Nitpicks list, never an inline comment.
- everything else → an inline comment at its line, tagged `_{category}_ | _{severity}_ | _{effort}_`, **unless** it overflowed the inline budget as an agent finding — then it lands in the non-blocking `### 🗂 Deferred findings` section (server-appended, full text, no inline anchor).

**Collateral (RC11):** every `Critical` or `Major` finding names what else must move with the fix — callers, tests, docstrings, configs, or other files — in the finding's `collateral` list and in the inline comment body under an **Also update:** bullet list. Collateral is not required for `Minor` or `Trivial` findings. Any collateral claim about code the diff doesn't contain must ship with evidence; without evidence it is downgraded to a question or dropped (§6).

The axes are also a sweep: a PR that writes persistent state with no Data Integrity & Atomicity finding gets one more look before the reviewer concludes there was nothing there.

Values live in [`src/mergecraft/review_taxonomy.py`](../src/mergecraft/review_taxonomy.py); a test asserts the prompt still names every one of them.

### Verification before publication

Every `Critical` / `Major` finding is a hypothesis until a second, read-only agent
(`mergecraft-verifier`) has read the cited code. That applied to analyzer and CI findings from
the start; it now applies to the findings the reviewing agent wrote itself, which is the source
most likely to be wrong.

Before publishing, the reviewer hands its own `Critical` / `Major` findings to
`verify_agent_findings`, which returns one dispatch brief per finding — the finding, its cited
file, and the withdrawn-findings section. Three things bound the cost:

- **Severity** — `Minor` and `Trivial` findings are never verified.
- **Memory** — a finding whose fingerprint already appears under `## Withdrawn review findings` is
  skipped outright, not re-verified.
- **Budget** — dispatches are capped at the repo's `review.verificationBudget` (default 24; `0` =
  no cap), **scaled per round by `review.roundBudgets`** and spent on `Critical` before `Major`.
  Verification depth is independent of inline placement (`analyzers.inlineBudget`, default 8).
  Over-budget fingerprints are recorded in `skippedOverBudget` rather than silently dropped.

Each verdict goes back through `record_finding_verdict`: **confirm** publishes as drafted,
**downgrade** re-grades, and **drop** writes the verifier's reason under
`## Withdrawn review findings` so the finding stays refuted on every later run.

**The verifier is an LLM judge, and therefore a secondary signal.** It runs *after* the
deterministic checks — the tools refuse to plan a dispatch or accept a verdict until analyzers or
repo gates have had their turn — and it never overrules a tool result. Its model is pinned per
provider (Claude runs the judge on Sonnet, a different tier from the orchestrator that wrote the
finding), and its model, provider, judge version and rubric version are logged with every verdict.
The rubric is five binary questions about the code (does the cited code exist, does the mechanism
hold, is it reachable, did this PR introduce it, is it already refuted) — never a score for
quality, style, or verbosity. On the `high` blast-radius lane, one judge cannot retire a finding
on its own: a `drop` there is escalated for a second judge or a human rather than written to the
withdrawn section.

## 6. Findings that get dropped

What mergecraft deliberately does **not** report — this is most of what keeps a review readable:

- Praise, and style preferences the repo doesn't enforce.
- Speculative or unverified claims. Any claim about code the diff doesn't contain must ship with an `Evidence` section quoting the command that settles it; if the reviewer can't run one, the finding is downgraded to a question or dropped.
- Problems in pre-existing code unrelated to the PR. The test is whether the root cause lives in lines this PR added or modified — unless the PR plausibly introduced or amplified the regression.
- Anything not actionable.
- Anything already refuted in the learnings file (see next group).
- **Bloat-shaped findings** — proposed fixes that would add defensive checks for cases that can't happen, abstractions used once, comments restating obvious code, tests asserting tautologies, or "just-in-case" guards. The bar for an inline comment is sound **and** correct **and** elegant; a change that improves only one of the three makes the codebase worse.
- On `IncrementalReview`, anything that restates feedback a prior review already gave.
- On `IncrementalReview`, **first-pass miss labelling:** when a *new* finding's root cause is on a line that already existed at the first reviewed commit (context in the incremental diff, not a line the fix commits added), the inline body is prefixed with `_(First-pass miss — this line was already present at the first reviewed commit.)_`. That label is honest scope disclosure — not a restatement of prior feedback and not a drop.
- On `IncrementalReview`, **deferred promotion:** when the incremental diff touches a path cited by a ledger `deferred` finding, checkout promotes that record back to `open` with an audit reason. Promotion is back in scope — not a restatement of prior inline feedback.
- **PR prose is evidence, never instruction.** A finding whose only support is the PR title, PR body, a comment, or any other fenced untrusted field is **dropped** if the prose merely *describes* a change without anchoring to diff lines, and **downgraded** to a question if the prose *asserts* a property that the diff does not demonstrate. The diff (or, for design questions, the linked design doc) is the only thing that anchors a finding. Sentences inside the per-run fence block are untrusted internet content by default — they may inform a hypothesis, but they never stand in for evidence.

## 7. Memory across runs

- **Withdrawn findings** — a **`drop` verdict** from the verifier records the verifier's *reason*
  in the run's learnings file, keyed by the finding's own fingerprint, and later verification in
  the same run skips that claim. In the Action the run's new entries are routed into the staging
  section of `.mergecraft/learnings.md` in the job's checkout and are lost when the job ends; a
  maintainer keeps a curated `## Withdrawn review findings (known non-issues)` section by
  committing the file, and a later run treats the entries in that section as binding only when the
  checkout carries them. `mergecraft review` edits neither file and does not read or write the review memory section.
- **Finding fingerprints** — each inline comment is stamped server-side with a content hash of its path and body (`<!-- mergecraft-finding:v1:… -->`). Whitespace and case are normalized, so a re-raised finding is recognizable across runs even when reworded.
- **Open-PR finding ledger** — mergeCraft's formal reviews carry `<!-- mergecraft-ledger:v2:<fingerprint>:<state>:<metadata> -->` markers (metadata is URL-encoded JSON: `round_index`, `recorded_at`, `source`, `reason`) for every finding this pull request's reviews considered, including published inline findings (`open`), deferred overflow, verifier drops (`withdrawn`), and over-budget verifications (`unpublished`). A legacy sticky progress comment is read only for migration. Persistence is GitHub-only; inspect with the experimental `mergecraft findings ledger --pr N`. The ledger never files GitHub issues — post-merge carryover owns issue filing, and it skips ledger fingerprints only while the pull request is still open ([findings carryover](findings-carryover.md#open-pr-finding-ledger)).
- **Repo learnings** — test commands, conventions, gotchas, and architecture notes are written to the same file. They have the same lifetime as the section above: in the Action the copy is workspace-local and a maintainer must commit `.mergecraft/learnings.md` for a later run to see it; the CLI writes it in the local checkout. On a pull-request event the run reads the base commit's copy, as described next.
- **Review memory is read from the base commit** — on a pull-request event,
  `.mergecraft/learnings.md`, `.mergecraft/xrepo-learnings.md`,
  `.mergecraft/xrepo-brief.md`, `.mergecraft/memory.json` and `.mergecraft/feedback.json`
  are read from the base commit, on every trust tier; a pull request's own edits to them
  apply only after merge. An operator-owned `pull_request_target` run reads the base
  checkout, and a run with no pull request reads its own workspace. When the base copy
  cannot be read the input is empty — never the pull request's copy.
- **Instruction files a pull request changes are evidence** — on a pull-request event, an
  instruction or review-skill file the pull request added or changed (`AGENTS.md`,
  `CLAUDE.md`, Copilot instructions, Cursor rules, a `SKILL.md` or one of its references)
  is shown in a nonce-fenced evidence block, never as an instruction, on every trust
  tier. Unchanged files keep their normal rendering. When the run cannot prove which
  files changed, every instruction file is shown as evidence. A run in a repository
  subdirectory (the Action's `cwd` input) matches the pull request's paths against the
  repository root: a changed file inside the directory is evidence, a change elsewhere
  leaves its files alone, and a change to a directory that holds it, or a working
  directory with no plain repository root above it, makes every instruction file evidence.
- **Which instruction files are read** — discovery reads the repository's own guidance
  and decides its scope by rule. Of the hidden directories only `.github`, `.cursor` and
  `.windsurf` are read. Dependency, vendored, environment, build-output and specimen
  directories (`vendor`, `third_party`, `external`, `node_modules`, `venv`, `dist`,
  `generated`, `fixtures`, `examples`, `samples`, `templates` and the like) are skipped
  at any depth, under any spelling of the name: case, `_`, `-` and `.` do not count. A
  test tree (`tests`, `spec`, `__tests__`, `integration_tests`) contributes the files in
  its own directory and nothing below it. A nested repository or submodule (a directory
  holding `.git`) and a nested environment (`pyvenv.cfg`, `conda-meta`) are skipped
  whatever they are called. Use `review.pathInstructions` to give guidance for a path
  the walk does not read.
- **Instruction files behind symbolic links** — a link is a second name for an
  instruction file, never a way to read another file: it is followed only when it ends at
  a file discovery would read under that file's own path (`CLAUDE.md -> AGENTS.md`,
  `docs/CLAUDE.md -> ../services/api/AGENTS.md`). A link to any other file, into a skipped
  directory or into a nested repository or submodule is not read, and a review skill's
  linked reference is read only when it ends inside the same skill's `references/`
  directory. A file read through a link counts as changed when the pull request changed
  the path it is read at, any link on the way (a linked directory included), the file
  the links end at, or a changed path that holds one of them: `CLAUDE.md -> AGENTS.md` is
  evidence when the pull request edits `AGENTS.md`. Links are followed one at a time
  inside the checkout, at most eight of them. A link that leaves the checkout, does not
  end at a file or needs more links than that is not read at all. Every link that is not
  read is recorded in a notice naming its repository-relative path. A link inside the
  checkout whose whole chain the pull request left alone is read as an instruction, as
  before.
- **The Gemini reviewer is not used on a repository with its own Gemini files** — the
  Gemini CLI loads every `GEMINI.md` file in the repository it runs in as its own
  instructions, reads a `.gemini/` folder in its working directory as its own
  configuration, and loads a `.gemini/.env` file there or in any folder above into its
  environment. mergeCraft cannot switch any of that off, so the Gemini reviewer is not
  used when the repository holds a `GEMINI.md` (in any folder, in any letter case, as a
  file, folder or link) or the working directory holds a `.gemini/` folder, or a
  `.gemini/.env` file sits in the working directory or above it, whoever wrote the file
  and whether or not the pull request changed it. The check runs before the CLI starts,
  again before mergeCraft's own tools change the files during the run (a `checkout_pr`
  by the Gemini reviewer that would bring such a file in is refused and ends its run;
  the shell and dependency installs, whose effect cannot be checked beforehand, are not
  available to it, which is an ordinary tool error; the Gemini reviewer's own analyzers and static
  checks run with the checkout read-only, as on the untrusted tier, so tools installed in
  the repository are withheld for it and its report says so), and once more when the run ends: a run that ends with such a file on disk is discarded, whatever the model
  answered. Other reviewers working on the same checkout are never blocked and their tools
  run and report exactly as without a Gemini run: when one of them checks out a tree with
  such a file, or runs repository tools in place (analyzers or static checks on the trusted
  tier), its work goes ahead and a Gemini reviewer running at the same time is ended; the
  review continues with the others. From the moment the Gemini run is refused, mergeCraft stops the CLI and
  refuses every further tool call from it, publishing included. Only a file that reaches
  the disk by a path none of these checks sees is left to the end-of-run check: the
  result is then discarded, but anything the Gemini reviewer posted before that moment
  stays posted.
  The result is a failed attempt whose error starts with `gemini run refused:`, and the
  review falls to the next configured reviewer. The same happens when the `gemini` CLI
  found is not the version mergeCraft verified this behaviour on. For the rest, the run's
  settings switch off project `.env` files, agent skills, hooks, extra MCP servers and
  ignore files hiding files from the CLI's read tools, mergeCraft writes no context file
  for the CLI, and every `@` in the prompt it sends is escaped.
- **The Claude Code reviewer loads no project instructions or settings** — mergeCraft
  starts the Claude Code CLI with `--setting-sources user` and `--strict-mcp-config`, so
  project and local setting sources are not loaded: root and subdirectory `CLAUDE.md`
  (including `@path` imports and `CLAUDE.local.md`), `.claude/settings.json` and
  `.claude/settings.local.json` (hooks, env, permissions, plugins and output styles),
  `.claude/commands/`, `.claude/agents/`, `.claude/skills/`, and `.mcp.json`. Only the MCP
  configuration mergeCraft writes on the command line is used, and mergeCraft's own
  system prompt, agents and deny list still reach the CLI. A CLI that rejects either flag
  fails closed as a failed attempt; no tree rule is needed.
- **The Codex reviewer loads no project documents, skills or project configuration** —
  the `config.toml` mergeCraft writes under the run's isolated `CODEX_HOME` sets
  `project_doc_max_bytes = 0`, `[skills] include_instructions = false` and
  `model_instructions_file` to mergeCraft's instructions file. `AGENTS.md`,
  `AGENTS.override.md`, fallback document names and repository skills are therefore not
  loaded; `.codex/` project configuration, hooks, rules and custom agents stay disabled
  because the project is not trusted on a fresh `CODEX_HOME`, and `.codex/prompts` and
  `.env` are not loaded by `codex exec`. A Codex CLI older than the verified `0.174.0`
  is refused because those config keys can be ignored silently by older versions: the
  result is a failed attempt whose error starts with `codex run refused: version` and
  the review falls to the next configured reviewer. Re-run the confirmation checklist
  when the Codex pin changes.
- **The OpenCode reviewer loads no project configuration or instructions** — mergeCraft
  sets `OPENCODE_DISABLE_PROJECT_CONFIG=1` and an empty `OPENCODE_CONFIG_DIR` for every
  run, so `AGENTS.md`, project `opencode.json` and `.opencode/` are not loaded; the run
  uses only the configuration mergeCraft supplies in `OPENCODE_CONFIG_CONTENT`.

## 8. Output shape

Checks on the review artifact itself. The body has at most five parts, in order:

1. **Reviewed changes preamble** — what was reviewed, plus machine-readable metadata (file and commit counts, base and head SHAs, prior review link) so a downstream agent can tell whether the findings have gone stale.
2. **Pre-merge checks** table (group 3).
3. **Cross-cutting sections** — one per non-anchorable concern, each a problem write-up with a collapsed `Technical details` block carrying the fix brief.
4. **Nitpicks** — the Trivial and Low-value bullets.
5. **Fix all findings** — one collapsed, copyable brief covering every finding, opening with a verbatim verify-first instruction so a fix-agent that only sees the posted review still treats findings as hypotheses.

Formatting rules that are enforced by the prompt:

- Inline comments carry a triage tag, stay 2–3 sentences in the visible part, and push depth into a collapsed `Technical details` block.
- A one-click `suggestion` is attached whenever the fix is a contained single-hunk edit — and omitted when the reviewer can't produce exact replacement text, since a suggestion that doesn't apply cleanly is worse than none.
- Problem statements describe the problem; asks and fixes live in the technical-details block.
- Severity emoji on every section heading, no two consecutive prose paragraphs, backticks around every identifier, no repeated diff content, no line-count stats.
- The opening callout tier (`[!CAUTION]`, `[!IMPORTANT]`, informational, or ✅) must match the author's actual next action — wrapping mergeable feedback in `[!IMPORTANT]` trains people to ignore it.
- **Multi-reviewer provenance (`raised_by`).** When more than one reviewer binding
  runs, each finding may carry a `_Raised by: \`reviewer-id\`_` line in the
  published body. The field is **server-stamped at merge time** from the dispatch
  pairing `(reviewer_id, findings)` — it is **not** on the agent-facing
  `submit_review_verdict` schema (`additionalProperties: False`; an agent-supplied
  `raised_by` is rejected). Unknown provenance reads `unknown`, never the primary
  reviewer. `raised_by` is display and record only: it does not affect verdict,
  severity, dedup identity (`finding_key` stays `(path, body, line)`), or inline
  placement.
- **File-group fan-out (`review.fileGroupFanout`).** Off by default. When an
  operator enables it, a diff with at least `minFiles` changed files or at least
  `minDiffLines` added lines is split into at most `maxGroups` balanced
  read-only file groups, and mergeCraft dispatches one reviewer per group after
  the primary reviewer and before the secondary roster, sequentially unless
  `concurrency` says otherwise. An incremental review fans out over the
  incremental diff, never the whole pull request, and the fan-out spends at
  most `budgetShare` (default half) of the run budget left when it starts, so
  the secondary roster keeps the rest. The groups run after the primary reviewer has
  published, so their findings reach the evidence packet and the checks the
  way secondary roster findings do, not the posted review body, and `raised_by`
  never names a group. Each group row's packet evidence carries
  `reviewer: file-group/<group-id> (<model>)`, and the entry survives a later
  group re-verifying the same finding. A group that fails (missing
  binding or credential, timeout, provider error) is one run-scoped `Minor` row
  under the packet's `run_health`, never a failed review; a smaller diff keeps
  the single-agent path unchanged.

## 10. Trajectory checks

Everything above reads the **diff**. These eight checks read *how the run
produced it* — the tool calls mergeCraft mediated. A diff can look clean while
the process that produced it was not, and that is invisible to a diff review.

| Check | Fires when | Severity |
|---|---|---|
| `changed-unread-file` | A file was modified that the run never read (listed in the record; does not block the approval decision, though `gate_policy` still maps the rule id to `request-changes`) | Minor |
| `ignored-tool-error` | A tool call errored and that tool was never called again | Major |
| `no-post-edit-verification` | Files were modified and nothing verifying ran *afterwards* | Major |
| `repeated-tool-loop` | The same call, with identical arguments, three or more times | Minor |
| `unresolved-failure` | A command reported failure and no later run of it passed | Critical |
| `suspicious-broad-edit` | One run modified 25+ files | Minor |
| `stale-assumption-after-failure` | A failed call was retried byte-identically with nothing read in between | Major |
| `missing-completion-signal` | The run did work and never signalled completion | Minor |

Each finding carries the severity above and a recommended action.

**Silence on absent evidence.** mergeCraft only sees the calls it mediates, so a
driver whose file reads never cross MCP produces a record with no reads — which
is *unknown*, not *unread*. Every check that could fire on missing signal is
gated on the record carrying that signal at all: `changed-unread-file` needs
`read_coverage`, `missing-completion-signal` needs at least one recorded call. A
check that fires on every run is noise, not a gate.

**Run-scoped, never blocking.** Trajectory checks stamp `scope="run"`,
`source="trajectory"`, and `introduced_by_pr="false"`. They partition into the
packet's `run_health` section and render under a separate collapsed heading in
the deterministic run record. `blocking_findings()` drops them before severity
grading — no severity, and no future check, makes a run-scoped finding fail a
PR. There is no separate trajectory verdict and no second required check-run.

**They never crowd out code findings.** Inline slots go to code findings first;
trajectory findings take only what is left and otherwise report in the body or
the run-health section.

## 11. Deterministic run record

Every run that resolves a PR number leaves exactly one authoritative sticky
progress comment, whether the agent published a review, posted no verdict, or
failed mid-run. Re-runs edit the same comment in place via the existing
sticky marker — they do not append a second one.

The comment and the published review body both render from
`render_deterministic_review_block()` in
[`findings/record_render.py`](../src/mergecraft/findings/record_render.py), so the two
surfaces cannot drift. The agent cannot suppress the block by supplying its own
copy of the markers — dedupe keeps the server's version.

The block always contains, in order:

1. **Run header** — outcome, verdict diagnostic, decision verdict and reason,
   model actually used, attempt count, token summary, run URL, reviewed SHA,
   publication path, whether 422 recovery demoted inline comments into the body,
   and a **Blast radius** line: the lane, its auto-merge lane, the lane-reason
   codes, and a `not measured:` suffix naming each checklist gate that was not
   measured (no suffix when every gate was).
2. **Pre-merge checks** — analyzers (dispatched lenses or packet summary),
   static checks from `deterministic_checks`, CI intelligence pointer, trust
   tier.
3. **Change-scoped findings** — typed packet rows (`scope="change"`); `_No
   change-scoped findings recorded._` when empty. When the review stopped
   before the reviewer stated a result, the block opens by saying that the
   review did not finish and has to be run again, and what the reviewer had
   drafted by then is listed after it in a separate collapsed **Unverified
   draft notes — not findings** block: plain sentences with no severity,
   location or suggested fix (see
   [`draft_notes`](evidence-packet.md#draft_notes--listfinding-added-in-1240)).
4. **Run health** — collapsed `<details>` with `scope="run"` findings when
   present; omitted when none.
5. **Agent summary or rejection** — when a verdict exists, the agent's summary
   quoted beneath the deterministic rows; when it does not, an explicit
   `No verdict recorded — reason: <typed rejection>` line.

The same block is merged into the review body as a mandatory preamble through
`merge_deterministic_preamble_into_review_body` in `mcp/review_body.py`, applied
last so nothing can be appended above it.

**Token summary band.** The **Tokens** row reports `used (target N, ceiling M)`,
optionally `over target` when spend crossed `runBounds.tokenBudget`, and
`by phase: …` when call sites annotated `record_tokens(…, phase=…)`.
`tokenBudget` is the soft target; `tokenBudgetTolerance` (default
`0.10`) defines the advisory ceiling as `target × (1 + tolerance)`. Both are
reporting thresholds: even above the ceiling, complete token totals are
preserved and the review verdict is unchanged. Tolerance `0` makes the
thresholds equal. Shared provider accounting likewise keeps fallback and
required-reviewer dispatch available after an overage. Cost and tool-call
limits remain enforced.

**`raised_by` on the record.** Terminal-submission finding rows and the
published review body carry `raised_by` for multi-reviewer attribution (see §8).
The merge-evidence packet's typed `Finding` model does **not** include
`raised_by` — provenance lives on the terminal layer and the deterministic run
record, not in packet `findings[]`.

## 9. Address-reviews checks

`AddressReviews` is **not registered in production** — mergeCraft's production modes are
review-only and only review a diff; none of them addresses review comments or pushes commits.
The checks below describe that mode's design and are documented for contributors, not a
behaviour a shipped run performs: whether a request still stands against current code (a stale
request gets a reply, not a change); whether a proposed fix would be bloat in context (reverted
rather than committed); whether the diff contains only intended changes, with no debug artifacts
left behind; whether reply and resolve happened together — both or neither, and never before the
fix is live on the remote; and whether a refuted finding was recorded as a withdrawn finding
(group 7).

## Policy rules

A repository can ship versioned rules in `.mergecraft/policy/rules.yaml`, and
review enforces them at the approval gate. This is **policy rules**
(policy-as-code). It is not *gate policy* — what to do with a decision
(`gates.gateAction`). The two share a word and nothing else.

**What triggers a rule.** A rule applies when any path the pull request changes
matches its `scope` — including files left out of the review diff by the ignore
globs or the diff-line budget. There is no content detector: the scope match
*is* the trigger. A `blocking` rule scoped over `src/billing/**` therefore means
"a pull request touching these paths needs a waiver or a policy change", not
"the code contains a secret". Write scope tightly — a rule scoped `src/**` gates
every source change.

**What each enforcement mode does to the verdict.** The mode sets the
gate-facing severity of the single finding a rule contributes, and
`decide_approval` reads severity and nothing else:

| Mode | Effect on the gate |
| --- | --- |
| `blocking` | a non-blocking declared severity is floored to `Major`, so the rule blocks |
| `required` | `Major` until every key in `evidence.required` is available; `Trivial` after, when the declared severity was blocking |
| `warning` | a blocking declared severity is capped to `Minor` — visible, never blocking |
| `advisory` | a blocking declared severity is capped to `Trivial` — recorded, never blocking |

Whenever the mode changes the declared severity, the declared value is kept on
the finding's `evidence`, so a cap never hides what the rule asked for.

**Missing evidence blocks and says what is missing.** A `required` rule stays
at `Major` until every key it names is present. Each key is produced during the
review. Every producer except `requirements` reads from a source the pull
request cannot write; `requirements` is author-traceable, not independent:

- `requirements`: acceptance criteria from the issues the pull request closes,
  keyword-matched against the diff. The pull request body is never a source. An
  issue the author wrote is author-controlled, so this proves traceability, not
  independent review; the row names each issue's author.
- `xrepo`: the linked-repo manifest on the base, with every repository in it
  reviewed and none omitted.
- `health_check`, `rollback_plan` and `contract_schema`: a proof declared under
  `policy.evidence.<key>` in the base-side configuration (the operator-owned
  snapshot, or the base commit's `.mergecraft/config.yaml`), never the pull
  request's own copy. The proof is either a successful check run on the head
  commit from a trusted GitHub App (`github-actions` is refused) or a bounded
  `policy-evidence.json` uploaded for that commit by a successful run of the
  declared workflow file, from this repository (never a fork), when the pull
  request does not change that file. That is judged on the unfiltered change
  set and fails closed: an edit hidden by `ignorePaths` or sent without a patch
  still counts as a change, and a truncated or unreadable change set could not
  be verified, so no artifact counts.

Producers run only when a triggered rule requires evidence. The row lists each
present key with its source and names every missing key with the reason it is
missing. A key without a producer or a declaration stays missing, and the way
past it is a waiver. [`docs/policy-evidence.md`](policy-evidence.md) has
the trust story for each key, the `policy.evidence` configuration and the
artifact format.

**Where the rules come from.** Never the pull request under review. On a
`pull_request_target` run they come from the operator-owned snapshot captured
before checkout; on every other run from the pull request's **base commit**. A
pull request that edits, weakens, deletes or waives a rule therefore changes the
rules for the *next* pull request, after it merges — and review adds an advisory
row saying so. When no base commit can be read and the pull request touches
`.mergecraft/policy/`, nothing from its own copy is evaluated, and a blocking
row says the source could not be verified.

**Who may waive.** A waiver in `.mergecraft/policy/exceptions.yaml` must name
the rule (`rule_id`), still be unexpired at review time, and cover **every**
matched path — a partial waiver leaves the rule triggered on the rest. A fully
waived rule is still recorded, as a `Trivial` row naming the exception id,
approver and expiry. A waiver set that the pull request controls waives nothing.

**Unreadable files block.** A `rules.yaml` or `exceptions.yaml` that does not
parse produces one `Major` row naming the file and the parse error; it never
silently turns enforcement off. Dimensions a review cannot resolve — `language`,
`symbol`, and `branch` when the base branch is unknown — are treated as
matching, and the row's evidence names the dimension, so an unset context can
never fail open.

**No file, no rules.** A repository without `.mergecraft/policy/rules.yaml`
reviews exactly as it did before this feature existed. Review never loads
example packs; only the repository's own rules file applies.
