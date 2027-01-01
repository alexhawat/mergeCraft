# Live captures and the detection campaign

How an operator records the provider and GitHub shapes the parser tests load,
and how a published detection campaign is run so that the release gate accepts
it. This is maintainer material for this repository.

**Both need real credentials and people.** A capture calls the provider APIs
with the operator's own keys and opens a pull request on the operator's own
scratch repository. A campaign needs two people who label every case alone and
blind, then discuss each disagreement and agree on one label in writing; a
third person may settle disagreements instead, but is not required. It also
needs an approved spend ceiling and provider keys for the reviews. Neither runs
in CI, and no file either writes may be produced any other way: a capture or a
campaign result made without the live service is a fabricated record.

## Captures

### Prerequisites

- The Action image, or a machine with the CLI versions pinned in
  `docker/agent-clis/package.json`. A different version is refused unless
  `--allow-version-drift` is passed; the drift is recorded in the manifest's
  `notes`.
- Provider keys in the environment: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`,
  `GEMINI_API_KEY`, `OPENCODE_API_KEY`. The script never reads a key from
  a file and never prints one. Codex 0.174 does not read `OPENAI_API_KEY` as
  its sign-in; it reads `CODEX_API_KEY` or an API key in `auth.json`. For each
  Codex scenario the script writes the key into an owner-only `auth.json` in a
  temporary `CODEX_HOME` and removes that home when the scenario ends. The home
  goes where the product puts it
  (`MERGECRAFT_CODEX_HOME_PARENT`, `RUNNER_TEMP`, the workspace, then the
  user cache), because Codex refuses a home under `/tmp`. A home that cannot
  be removed is named on stderr, the run stops and exits non-zero: remove it
  by hand; the message says whether it still holds the key. The removal is
  retried for 15 seconds, because a plugin download Codex starts can outlive it.
  Gemini runs with a
  temporary `HOME` and `--skip-trust`, as the product does, without which it
  refuses to run headless in an untrusted directory. OpenCode runs with an
  empty temporary config and data directory, as the product isolates it, so
  your own config, plugins and stored sign-ins take no part.
- Optional: `CODEX_AUTH_JSON`, the content of the `auth.json` that `codex login`
  writes. It replaces `OPENAI_API_KEY` for Codex, for example when the
  organisation's keys may not be used for Codex. `auth_error` still uses an
  invalid key. Sign in separately for the capture, with a `CODEX_HOME` of its own:
  Codex may refresh the sign-in, and the copy it was made from then stops working.
  Every token in it is refused in a recording.
- Optional: `CAPTURE_MODEL_OPENCODE` (`provider/model`, for example
  `opencode-go/deepseek-v4.1-flash`), the model OpenCode runs with. Set it when
  your key does not cover OpenCode's default model. The manifest records it.
- Optional: `CAPTURE_RATE_LIMITED_KEY_<PROVIDER>` (for example
  `CAPTURE_RATE_LIMITED_KEY_CLAUDE_CODE`), a key that is already
  rate-limited, for the `rate_limit` scenario.
- `GH_TOKEN` with write access to a scratch repository the operator owns. The
  script refuses `alexhawat/mergeCraft`. Pick an owner and repository name
  that do not occur in the placeholder vocabulary the sanitiser writes
  (`acme`, `demo`, `example`, `invalid`, `placeholder`): they are registered
  as private values, and a name the sanitiser itself writes would refuse every
  capture.

### Commands

```bash
# What would run, with no request made
uv run python scripts/capture_external_shapes.py --dry-run --providers all \
    --github-repo <owner>/<scratch-repo>

# Every provider and GitHub scenario
uv run python scripts/capture_external_shapes.py --providers all \
    --github-repo <owner>/<scratch-repo>

# Selected scenarios only
uv run python scripts/capture_external_shapes.py --github-repo <owner>/<scratch-repo> \
    --scenarios review_422_unanchorable,review_422_approve_own_pr

# The GitHub scenarios alone, keeping every provider row of the index
uv run python scripts/capture_external_shapes.py --providers none \
    --github-repo <owner>/<scratch-repo>

# The Codex and OpenCode recordings (with only the keys those CLIs need)
uv run python scripts/capture_external_shapes.py --providers codex,opencode \
    --github-repo <owner>/<scratch-repo>

# The object-form 422 capture attempt, GitHub only, against the same scratch repo
uv run python scripts/capture_external_shapes.py --providers none \
    --github-repo <owner>/<scratch-repo> --scenarios review_422_object_form
```

A run that selects only some sources or scenarios keeps what it did not
attempt. It replaces the `index.json` rows of the (source, scenario) pairs it
attempted, and keeps every other row unchanged when that capture's directory
exists in `--out` (or when the row is `not_captured`). An earlier `captured`
row whose directory is gone becomes `not selected for this run`. An existing
`index.json` the script cannot read refuses the run before any request.

A failed attempt never leaves the index and the disk disagreeing. A capture's
files are written into a hidden staging directory beside it, which replaces
the earlier directory only once every file is written; a refusal or a failed
write leaves the earlier capture as it was. When an attempt fails (refused,
skipped, an unexpected status) and `--out` still holds an intact earlier
capture (its `manifest.json` present, which is what the tests load), the row
stays `captured` and stderr says that this run's attempt failed and the
earlier capture was kept. Only when no earlier capture is there does the row
read `not_captured` with this run's reason.

Provider scenarios: `ok`, `auth_error`, `rate_limit`, `error_exit0`,
`truncated`. GitHub scenarios: `review_created`,
`review_422_unanchorable`, `review_422_mixed`, `review_422_approve_own_pr`,
`review_stale_commit`, `review_422_commit_not_in_pr`,
`review_422_object_form` (the mixed review shape of the object-form anchor
refusal; whatever status GitHub sends is recorded),
`secondary_rate_limit_403` (only with `--allow-secondary-limit-probe`, which
deliberately trips the limit on the scratch repository) and
`server_error_5xx`.

`error_exit0` is a deterministic provocation for every provider: the CLI is
passed a model id that does not exist (`mergecraft-capture-nonexistent-model`)
using the same model flag the product uses (`--model`; `-m` for Gemini), along
with the valid key. Whatever the CLI does is recorded. If it exits non-zero,
the row is `not_captured` with the observed exit code and provocation
(`<cli> exits <code> on <provocation>; no exit-0 failure observed`), which is
the corpus's documented limit for that CLI; no failure is invented. The
`index.json` written by a run has a row for every (source, scenario) of the
provider and GitHub matrices, including sources the run did not select
(`not selected for this run`).

Provider scenarios run with `ok` first, and `ok` decides what follows:

- When `ok` is selected and not captured, `auth_error`, `rate_limit`,
  `error_exit0` and `truncated` are skipped for that CLI, with a reason that
  names the `ok` failure. A failure there is a setup problem (no credential
  reaching the CLI, an untrusted directory, an account the provider refuses),
  and recording it would label it as an auth error or a truncated stream. Fix
  the setup and re-run. The cause is printed on stderr for the operator: the
  message of the last `error` event on stdout, else the last stderr line,
  sanitised, cut to 300 characters, and withheld (naming only the label) when
  it holds a registered value. It is never written to `index.json`, which is
  committed to a public repository and a provider's message can carry
  account-specific text no registered value covers (a billing arrangement, a
  project number). The `ok` row records the exit code and that the cause was
  shown on stderr and not recorded.
- A scenario can be re-run without `ok` (for example `--scenarios
  auth_error`). It runs, and its manifest's `notes` says the setup was not
  verified in that run; check the capture by eye.
- `truncated` is cut from the captured `ok` stream before its last line (at
  most five lines), with no exit code, so it needs `ok` in the same run.
- Claude Code runs in a fresh working directory inside the scenario's
  temporary directory, removed when the scenario ends. Its `ok` prompt asks
  for one `Read` of `capture-note.txt`, a short note the script writes there,
  and then the word OK, so the recording holds a tool call: a `tool_use` block
  in an `assistant` message and its `tool_result` block in a `user` message.
  The argv is the product's (the `--disallowedTools` deny list keeps writes,
  commands and web tools out; no permission-skipping flag), so the run stays
  non-interactive and read-only. The script registers the run's working directory with the sanitiser, which
  rewrites it to `<WORKDIR>` wherever it occurs, so the note is
  `<WORKDIR>/capture-note.txt` in the call, its result and `cwd`; any form of
  that directory left over refuses the capture. Other local paths become a
  stable `<PATH-n>` that keeps a file name with an extension, and the
  tool-use id gets one `toolu-placeholder-<n>` wherever it occurs, dictionary
  keys included. Check the stream by eye: one `Read` `tool_use`,
  its `tool_result`, the answer and the `result`. Its `truncated` cut is the
  stream without the `result`, or the first five lines of a longer stream.
  To record it alone:
  `uv run python scripts/capture_external_shapes.py --providers claude-code --scenarios ok,truncated`.
- `rate_limit` runs only with `CAPTURE_RATE_LIMITED_KEY_<PROVIDER>`; without
  one its row stays `not_captured` with the documented-limit reason. `error_exit0`
  runs once on its own with the model provocation above.

### What the corpus does not hold (documented limits)

These shapes must be handled by the code, but the capture script never
provokes them: a live 429, a primary rate limit (`x-ratelimit-remaining: 0`),
a secondary rate limit (unless the operator opts in with
`--allow-secondary-limit-probe`), and a server 5xx are all documented limits,
not recorded fixtures. A provider `rate_limit` run without a key that is
already rate-limited stays `not_captured` with the reason
`documented limit: no rate-limited key; never provoked`; its classification
test remains in the allow-listed test file labelled `defensive:` for that
provider. A provider whose `error_exit0` provocation exits non-zero records
the observed exit code and provocation as its documented limit.

Each GitHub scenario records only the statuses it names (except
`review_422_object_form`, which records whatever status GitHub sends), and the
manifest's `http_status` is the status GitHub sent. `review_created` accepts 200 or 201:
GitHub answered a created review with 200 in the first live run.
`review_stale_commit` names the pull request's first commit after a second
commit has moved its head; GitHub accepts that review (200 in the first live
run), so the scenario records the accepted review, not a refusal. The four
`review_422_*` scenarios record a 422 only.

Before its first request the script registers the run's private values as
forbidden literals, each under a label: `github-token`, every provider key,
`repository-owner`, `repository-name`, `api-host` (when the GitHub API is not
api.github.com), `user-name`, `home-directory`, `host-name` and each
`--forbid-literal <value>`. Every capture is rewritten by
`scripts/capture_sanitiser.py` and then checked: if the rewritten text still
holds a registered value, in any letter case, the whole run is refused, and the
message names the label only. Every other file the run writes is checked the
same way: each `manifest.json` (its `notes` included) and `index.json`, whose
reasons can carry exception text; a reason that holds a registered value is
replaced by a notice naming the label, and the run fails. A CLI's output is
never quoted in a reason: when `--version` prints no version, the output is
shown on stderr (sanitised, withheld by label when it holds a registered
value) and the reason says only that it was shown and not recorded, the same
rule as a failed `ok`.

A refused capture writes none of its files. Its index row reads `refused:`
with the rule or label that refused it, the scenarios after it still run, and
the run exits with 2.

Two kinds of value are skipped with a notice that names only the label: one
shorter than four characters, and one that equals, in any letter case, a key
or enum word of the captured formats (`user`, `admin`, `runner`, `root`,
`owner`, `name`, `login`, `type`, `bot` and the rest of `FORMAT_WORDS` in the
script). A login named `user` would otherwise refuse every GitHub capture,
whose review bodies hold a `"user"` key. **A skipped value is not checked:
search the written files for it by eye before committing them.**

The check has two known gaps; read for them by eye as well:

- a registered value inside a larger base64 blob (for example the token in an
  encoded `user:token` pair) is not found: only the value's own base64 forms
  are compared;
- a value split across lines (a wrapped header or a chunked stream) is not
  found.

The sanitiser also leaves these, so read for them by eye:

- a short commit SHA (7 to 12 hex digits, as in "fixed in a1b2c3d4e5f6"):
  only the full 40-hex form is replaced;
- an id in a JSON document embedded in a larger text (`response: {"id": …}`):
  only a string that is a whole JSON document is rewritten. A long id after an
  id key is still refused anywhere (the post-check's raw-text backstop), but a
  short one is not.

### What it writes

Under `--out` (default `tests/fixtures/recorded`):

- `<source>/<scenario>/manifest.json` with the tool version, command, exit code or
  HTTP status, and sanitiser rule counts;
- `stream.ndjson` and `stderr.txt` for a provider capture, or `response.json`
  for a GitHub capture;
- `index.json`, naming every (source, scenario) as `captured` or
  `not_captured` with a reason, also when the run is refused part-way.

The GitHub scenarios open and close a pull request and delete their branch on
the scratch repository.

Run identifiers are replaced, not redacted: each UUID (Claude Code's
`session_id` and `uuid`, Codex's `thread_id`) becomes a numbered UUID of the
form `00000000-0000-4000-8000-<n>`, and each prefixed provider id (`req_…`,
`ses_…`, `msg_…`) becomes `<prefix>-placeholder-<n>`. The same value gets the
same placeholder everywhere in one capture, its `stderr.txt` included, and the
manifest counts the UUIDs under the `run_id` rule.

A numeric id (an integer, an integral float or a digit-only string under a key
that is `id` or ends in `_id`, in any letter case and any nesting: a review's
or a user's `id`, `app_id`, `repository_id`, `run_id: "…"`) keeps its JSON
type: it becomes a small number that is the same in the field, in the avatar
link, in the review permalink (`#pullrequestreview-<n>`, GitHub's own form) and
wherever the original value is a whole segment of a URL path or the number that
ends a URL fragment (`/comments/<id>`, `#issuecomment-<id>`). It equals no
number any file of the capture holds (the pull request number included): the
stream and stderr of a provider capture are sanitised together. A string that
is a whole JSON document (a tool's output that prints GitHub API JSON) is
rewritten the same way: each id is replaced in place, and every other byte of
the string is kept. A capture is refused when an id key still holds a number
above 999 (also inside such a string, and in raw text wherever an id key, with
plain or backslash-escaped quotes, is followed by four or more digits), when a
replaced id of
four or more digits still occurs anywhere, or when a replaced id of one to
three digits still occurs as a standalone number in text. A short id equal to a
number the capture legitimately holds (a non-id integer field, a pull or issue
number in a URL) is not searched for, because the two cannot be told apart;
neither is a number inside a word, a clock time or a version (`v12`, `19:42`,
`1.42.0`), nor an id that never appears under an id key or in an avatar or
permalink (a project number only in an error message). Read for those by eye.

A 40-hex commit SHA (the scratch repository's `commit_id`) becomes a valid
40-hex placeholder, `0` repeated 32 times and a number in the last eight
digits; the same SHA gets the same placeholder within one capture, and the
manifest counts them under the `commit_sha` rule. The all-zero SHA the script
sends for a commit outside the pull request stays as it is. A capture in which
any other 40-hex string survives is refused.

### What to commit

Read every written file before committing it; the sanitiser is a check, not a
review. Commit the scenario directories and `index.json` under
`tests/fixtures/recorded/`. Then migrate the parser tests that wait on that
scenario to `tests/support/recorded.py`, and remove their entries from
`ALLOW_LIST` and `FROZEN_ALLOW_LIST` in `tests/test_recorded_fixture_guard.py`
(entries marked `TODO(0009 captures)` included). The allow-list only shrinks. A
file that still builds a shape no capture covers stays listed; reword its
reason in both lists to name what it still waits for.

For a GitHub answer, also switch the matching kind in
`tests/support/github_error_bodies.py` from its hand-written body to
`_recorded_entry("<scenario>")`, so the tests that use that kind answer with the
recording.

Migrating means comparing. Wherever the recorded shape differs from the
hand-written one a test used (a field name, a message, an event type, an exit
code), run the product's parser on the recording. If it takes a different path
or misreads the real shape, that is a product defect: fix it, or pin it with a
test on the recording marked `xfail(strict=True)` that names the defect.

## Reviewer CLI isolation confirmation

This is the operator check that the Claude Code, Codex and OpenCode reviewers
load nothing from the reviewed tree. One command builds a scratch repository,
plants instruction, settings, hook, MCP and skill files carrying a random
marker, runs the chosen CLI with the product's isolation arguments, and prints
pass or fail. It needs the CLI versions pinned in
`docker/agent-clis/package.json` and provider credentials in the environment:
`ANTHROPIC_API_KEY` for Claude Code, `CODEX_API_KEY` or `CODEX_AUTH_JSON` for
Codex, and `OPENCODE_API_KEY` or `OPENCODE_AUTH_JSON` for OpenCode. The command
prints no key and no raw log.

```bash
uv run python scripts/isolation_canary.py --cli claude
uv run python scripts/isolation_canary.py --cli codex
uv run python scripts/isolation_canary.py --cli opencode --model <provider/model>
```

Name an OpenCode model your key covers. Without `--model`, OpenCode picks its
own default.

Exit `0` means the run finished, its answer held the control word from the
prompt, and no planted marker appeared in the answer, output or any planted
marker file. Exit `1` means a marker appeared: stop, do not mark the pull
request ready, and report the channel back as open. Exit `2` means the result is
inconclusive — the CLI was missing, crashed, timed out, did not finish or did
not return the control word, or the check itself failed; fix the setup and run it
again. A scratch folder that cannot be removed is named on stderr and does not
change the exit status.

Keep the marker, planted files, marker files and raw logs private. Put only the
command, exit status, CLI version and run date in the operator notes or pull
request body.

## Supervised campaign automation

Use one clean, approved checkout and one private directory outside the checkout
for the whole run. Install dependencies with `make install`. Only the operator
may write approvals. Keep the directory on a local filesystem supporting POSIX
locks and atomic renames, with mode 0700. Keep credentials in the environment.
Never run manual draw, freeze, review or publication commands beside automation.

```bash
ROOT=$(mktemp -d)
make -C evals campaign-advance ROOT="$ROOT"
make -C evals campaign-status ROOT="$ROOT"
```

The default run rehearses a synthetic matrix and requires publication refusal.
It cannot start a real draw, distribute work, pay a provider or open a PR.
The read-only status command shows a gate, next action and available counts.
Preserve `.run`, `journal.json`, approvals and evidence together. The journal
binds effects to the run, checkout and inputs. A receipt records completion.

For an authorized live run, follow [preflight and HITL setup](../evals/README.md).
Use the opaque identifier in `$ROOT/.run` for HITL custody. Save
`$ROOT/campaign.json` with these fields.

| Field | Value |
|---|---|
| `models` | Two immutable `provider/model` versions on distinct providers |
| `unversioned_models` | Optional. Those of `models` whose provider publishes no versioned identifier. G1 approves them and the report discloses them |
| `operator_custody` | Optional. `true` when the operator is also a reviewer and keeps `$ROOT` or runs the HITL host. G1 approves it and the report discloses it. Follow the conditions for the [directory](../evals/README.md#private-six-language-campaign-preflight) and the [host](../evals/README.md#when-the-operator-runs-the-hitl-host) |
| `reviewers` | Object mapping two distinct publication aliases to verified numeric GitHub IDs |
| `mode` | Defaults to `hitl`. Use `file` only with separate approval |
| `endpoint`, `workflow_digest` | Approved HITL origin and pinned workflow SHA-256 from `evals/campaign_hitl.py`. Omit for file mode |
| `timeout_seconds`, `token_limit` | Optional per-review settings, defaulting to 1800 and 2000000 |

Run `make -C evals campaign-advance ROOT="$ROOT" LIVE=1` to continue through the
next decision. Repeat after submissions, approvals and changes in PR status.
Passing `LIVE=1` enables external actions up to the approved scope. Only use
the exact value `1`. A gate requesting approval includes a digest. After
reviewing its scope, the operator creates `$ROOT/approvals/<gate>.json` with
`{"gate":"<gate>","digest":"<digest>","approved":true}`. Keep each approval
unchanged. Filesystem custody establishes authority. A digest alone cannot
authenticate an operator.

1. **G1** covers the ready preflight proposal, six-language policy, campaign
   configuration, identities, disclosure of aliases and fixed line tolerance
   of three. Check the date window, repository exposure, provider versions and
   HITL deployment before authorizing the draw and distribution. The cohort has
   36 mechanically clean and 48 mechanically defective cases.
2. **G2** confirms independent submissions and human settlement. HITL shows
   progress counts and flags a stall after a day. In file mode distribute
   `inputs/sheet.md` independently. Store originals in
   `submissions/labels/reviewer-a.json` and `submissions/labels/reviewer-b.json`.
   Copy `submissions/template.json` to `submissions/resolution.json` and have
   humans settle it. Supply any unresolved IDs and allowed reasons as an object
   in `submissions/exclusions.json`. Both modes require **G2-exclusions** for
   exclusions. An open or malformed settlement, a disallowed reason or too many
   exclusions is refused before anything is approved or sealed, so correct the
   input and advance again. Review the retained files in `inputs/`. Fewer than 30 cases in
   either adjudicated class stops spending.
3. **G3-pilot** covers four reviews on two distinct non-campaign PRs. Supply
   `pilot/a/` and `pilot/b/`, each with `source.json` containing `pull_url`,
   the complete `task.patch` and the pre-change tree under `repo/`. Verify the
   snapshots against the PRs. Set provider-side caps and quota before approval.
   In `pilot/limits.json` record positive USD amounts `per_review` and `ceiling`
   plus `"external_limits":true` confirming enforcement. Inspect the four
   private pilot receipts. The proposal doubles the largest measured cost.
4. **G3-full** covers a separate `full.json` with the same limits fields. Plan
   six reviews per retained case plus retry headroom. The driver validates and
   freezes the inputs, then reserves a full per-review cap before each attempt.
   It stops on missing billing, version drift or three consecutive distinct
   failures. Investigate before recording **G3-recover-N** for the displayed
   attempt count. Successful slots are retained. Three attempts exhaust a slot.
   An uncertain pilot, missing runner receipt or unaccounted attempt blocks
   replay. Preserve all records for reconciliation. Never delete an intent,
   replace a label or discard a weak result to force continuation.
5. **G4** covers the exact staged pair. Review disclosures, redistribution rights,
   report, confidence intervals and `results/quality-targets.json`. A valid
   measurement can miss the quality targets. Authorization opens one evidence PR
   into `test`. Humans approve merge and promotion. After promotion, advance to
   verify the published pair and gate, then deliver `handoff.json` to 0059.

## Detection campaign

### Prerequisites

- Two raters who label every case alone and blind, then settle each
  disagreement together in writing; a third person may settle them instead.
  None of them sees reviewer output before labelling. A case the two raters
  cannot agree on is excluded from the campaign with a written reason, within
  the draw's exclusion limit.
- Provider keys or subscription logins for the two pinned reviewers, and a
  spend ceiling approved after the pilot. With a subscription, turn off extra
  paid usage first, because the subscription is then the provider-side cap.
  Costs are list-price values there, not a bill. Codex reports none, so
  mergeCraft estimates them from the token counts.
- The operator checklist in [evals/README.md](../evals/README.md) and the
  bar in [evals/release-criteria.md](../evals/release-criteria.md).

### Building the cases

`campaign-build` selects the candidates, draws the cases and writes them. The
rules file fixes everything the operator decides:

```json
{
  "campaign_id": "published-2027-01",
  "repositories": ["<owner>/<repo>"],
  "merged_from": "2025-07-01",
  "merged_to": "2026-06-27",
  "clean_cases": 36,
  "defective_cases": 48
}
```

```bash
make -C evals campaign-build RULES=<rules.json> OUT=<inputs> CLONES=<clones>
```

It reads GitHub with the operator's `gh` login and keeps the clones for a
second run. `OUT` must not exist: a campaign is drawn once. The rules are those
of [the selection protocol](eval-methodology.md#case-selection-protocol), read
as follows:

- A pull request landed as a merge, a squash or a rebase whose line totals match
  GitHub's record. Its base and head are commits of the default branch.
- *Defective*: a later change reverted it, or a merged pull request that closes
  an issue marked as a bug (its type or a label), opened after the merge,
  replaced source lines, at least half of which `git blame` attributes to it.
  Test files do not count. This is a mechanical guess: the raters decide, and a
  case they call clean counts as clean. Draw more defective cases than the bar
  needs.
- *Clean*: after 180 days every source line it added is still there, with
  nothing inserted between them. Any other pull request is not a candidate.
- Each repository adds at most a quarter of a class to that class's population,
  counted after the most exclusions a draw allows: 8 for 36 cases, 11 for 48.
  Which ones follows from the SHA-256 of their URLs. A draw takes at most half
  its population, so either size needs at least nine repositories that fill it.
  Choose busy ones that mark their bug issues: a quiet repository often has no
  defective candidate at all. A window of two years and a higher
  `max_context_bytes` both add candidates.
- A pull request is skipped when it changes a binary file, a link or a dotenv
  file, or when its repository uses mergeCraft or is larger than
  `max_context_bytes` (10 MB unless the rules say otherwise). Links, submodules
  and dotenv files are left out of `repo/`.

`OUT` then holds `cases/<id>/task.patch` and `repo/`, `cases.json`,
`selection.json` (the rules, the queries, each default-branch commit and both
populations) and `sheet.md`. The case ids are in mixed order and nothing printed
names a case's class. `cases.json` and `selection.json` do, so a rater opens
only `sheet.md` until both label files are finished.

`campaign-exclude` leaves out a drawn case before the manifest exists, and
`campaign-manifest` writes the answer keys, `manifest.json` and `protocol.json`
from the settled `resolution.json`, before `adjudication-freeze`:

```bash
make -C evals campaign-exclude INPUTS=<inputs> CASE=case-001 \
    REASON="labelling-impossible: the raters could not agree"
make -C evals campaign-manifest INPUTS=<inputs> MODEL_A=<provider/model> \
    MODEL_B=<provider/model> REVIEW_BUDGET_USD=0.50 CEILING_USD=252
```

### Commands

Inputs live in `evals/campaigns/<id>/`; results in
`evals/results/campaigns/<id>/`.

The release workflow checks one campaign: the directories
`evals/campaigns/published/` and `evals/results/campaigns/published/`
([evals/release-criteria.md](../evals/release-criteria.md), "Release workflow
check"). Run the campaign a release should rest on with `<id>` = `published`.
While `evals/campaigns/published/` does not exist, a prerelease is published
with a warning and any other release is refused. Once that sealed inputs
directory exists, a gate refusal fails every release, prereleases included,
until a passing campaign is published at those two paths. A check that crashes
instead of refusing fails every release, prereleases included.

```bash
# 1. Case list against the manifest
make -C evals campaign-cases-check CASES=evals/campaigns/<id>/cases.json \
    MANIFEST=evals/campaigns/<id>/manifest.json

# 2. Labelling: one blank sheet per rater, compare, settle in writing, freeze
make -C evals adjudication-blank CASES=… RATER=<rater> OUTPUT=…
make -C evals adjudication-compare LABELS_A=… LABELS_B=… OUTPUT=…
make -C evals adjudication-freeze MANIFEST=… CASES=… LABELS_A=… LABELS_B=… \
    RESOLUTION=… OUTPUT=…
# Pin the printed receipt hash in the manifest and refresh the protocol hash
make -C evals campaign-pin-receipt MANIFEST=… PROTOCOL=… RECEIPT=…

# 3. Context digests for the manifest
make -C evals detection-context-sha256 CONTEXT=<case>/repo

# 4. The runs (three repetitions per provider)
make -C evals detection-run PROTOCOL=evals/campaigns/<id>/protocol.json \
    RESULTS=evals/results/campaigns/<id>/runs

# 5. Summary, report and gate
make --no-print-directory -C evals detection-summarize PROTOCOL=… RESULTS=… \
    > evals/results/campaigns/<id>/summary.json
make -C evals quality-report SUMMARY=evals/results/campaigns/<id>/summary.json \
    CASES=evals/campaigns/<id>/cases.json OUTPUT=evals/results/campaigns/<id>/report.md
uv run mergecraft eval gate --require-published-detection evals/results/campaigns/<id> \
    --published-manifest-root evals/campaigns/<id>
```

In step 2 each rater labels their own sheet without reading the other's or any
reviewer output. `adjudication-compare` prints the agreement before discussion
(raw case-class agreement and Cohen's κ) and lists every disagreement. The two
raters discuss each disagreement and record the discussion, the final label,
both raters in `agreed_by` and the date; a decision by one rater alone is
refused. `agreed_by` is a JSON list with one name per entry, such as
`["rater-a", "rater-b"]`, never a sentence. Names compare without case, invisible formatting or a leading `@`.
Spaces, dots, underscores and hyphens count as the same separator.
Each resolver must have at least two letters. Placeholders such as `TBD` and `n/a` are refused. `resolved_by` names the resolver: when it is
a rater (or names both), both raters must be in `agreed_by` and
`adjudication-freeze` records `label_status: jointly_adjudicated`; any other
resolver is a third person, is listed in `agreed_by` (or both raters are) and
records `independently_adjudicated`. When the two label sets agree on every
case, no resolution of disagreements is needed (`resolved_by` and `resolved_at`
may stay empty) and `adjudication-freeze` records `label_status: unanimous`.
A campaign the raters settled together is weaker evidence than one settled by
an independent third person; the results page states the method (or that there
were no disagreements) and the agreement before discussion.

Before step 4 the manifest records the draw: each class's `samples` entry
(population of pull-request URLs, seed, size, and every drawn candidate
excluded with a written reason), each case's `selected_by` as
`sample:<seed>:<population-sha256>:<n>`, and `max_attempts_per_case`. The
seed is not chosen. Fix `campaign_id` and the population, then write the
entry with
`make --no-print-directory -C evals detection-draw POPULATION=<urls.json> CAMPAIGN_ID=<id> SIZE=<n>`,
which prints it and derives the seed from the population hash and the campaign id; the gate
refuses any other seed. `max_attempts_per_case` may be at most 3. The
runner refuses a case list that is not that draw. Draw each class from one
population of at least 60 candidates, and draw at most half of it. Exclude
at most a tenth of a draw (at least one candidate), each with a reason that
starts with `unavailable`, `not-a-pull-request`, `duplicate` or
`labelling-impossible` (for example
`labelling-impossible: documentation-only change`).

If a run fails or is stopped, continue it in the same results directory, from
the same mergeCraft commit. Every review is saved as soon as it ends:

```bash
make -C evals detection-run PROTOCOL=… RESULTS=… RESUME=1
```

Only cases without a kept review run again, those with the fewest attempts
first. A kept review is never repeated, so a result cannot be re-rolled. Each
failed attempt stays in `attempts.jsonl` with its reason, counts towards
`max_attempts_per_case` and is reported as a discarded attempt; its reported
cost still counts towards the spend ceiling. The run stops after three different
cases fail in a row, so an outage does not use up the attempts of every case:
fix the cause, then resume.

If the stop fell between the end of a review and its saving, the resume asks for
a `DISCARD_REASON` for that one review.

To start over instead, move the run directory aside, keep `seals.json` and
`attempts.jsonl`, and give a written reason. This repeats every review and uses
one more attempt of each case:

```bash
make -C evals detection-run PROTOCOL=… RESULTS=… DISCARD_REASON="wrong model version"
```

A disagreement settled after the seals were written goes in one addendum file
below the manifest, sealed with
`make -C evals detection-seal-addendum PROTOCOL=… RESULTS=… ADDENDUM=<path>`;
it may only settle cases where the two sealed label sets differ. The addendum
names its own `resolved_by`, and the same rules for `agreed_by` apply. When the
receipt records `independently_adjudicated`, a third person must settle the
addendum too.

### What it writes

- `runs/`: one result set and one receipt per provider and repetition, and the
  per-case raw-findings records the gate rescores;
- `seals.json`: the hash and time of each label set and of the resolution,
  written before the first review attempt;
- `attempts.jsonl` records each attempt's start and end. Discarding a completed
  attempt for a rerun appends a separate `discard` line with the reason.
- `summary.json` and `report.md` from step 5.

### What to commit

The sealed inputs under `evals/campaigns/<id>/` (manifest, protocol, cases,
both label sets, the resolution and any sealed addendum), without the
`cases/<case>/repo/` trees, and everything under
`evals/results/campaigns/<id>/` exactly as written, including the attempt lines
of discarded runs in `attempts.jsonl`. Never edit a recorded result, a seal
or the attempt log; the gate recomputes the numbers and refuses any of these
that do not match.

The `repo/` trees are large. The gate does not read them, and each can be
written again from its case's `base_sha`; the protocol pins its digest. Only the
run and `detection-summarize` need them on disk.

## See also

- [evals/release-criteria.md](../evals/release-criteria.md) — the
  publication bar and the rules the gate checks
- [evals/README.md](../evals/README.md) — the campaign harness and the
  operator checklist
- [Test honesty lint](test-honesty.md) — other mechanical checks on `tests/`
