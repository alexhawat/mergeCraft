# Review history

mergeCraft records every review on GitHub: the rounds, the findings and what
became of each one. The review history gathers that record into one local SQLite
file, so it can be searched across pull requests.

The file is a copy. GitHub stays the source of truth: delete the file and one
command builds it again. mergeCraft never reads it to decide a verdict, a
severity, a finding's state or an approval. The one thing a review can do with it is
[record precedent](#precedent-in-shadow-mode), after it is published, for you to read.

**Audience:** consumer

## What is stored

The history holds one record per pull request.

| Part | What it holds |
| --- | --- |
| Pull request | Number, title, state, merge time, base branch, head commit, author, link and last update |
| Round | One entry per formal review: verdict, commit, time and link |
| Finding | Fingerprint, path, line, text, link, state, outcome, first and last round, carryover issue |
| Reply | Author, whether the author is the reviewer or a person, time and text |
| Packet reference | Reviewed commit, schema version, decision and file name of a matching evidence packet |

**Whose reviews count.** A review counts only when your reviewer App or token
wrote it, and a finding only when the same author opened its thread. A marker
pasted by somebody else adds nothing. The shared `github-actions[bot]` account
never counts, because any workflow in the repository can post as it.

**Verdicts.** A verdict is `approve`, `request_changes` or `comment`, as GitHub
recorded it. mergeCraft dismisses a blocking review once a later round passes, and
GitHub then forgets the block. The history reads it back from the review's own run
record. When mergeCraft may not approve pull requests, a passing round is a
`comment`.

**State and outcome.** The state comes from the
[finding ledger](findings-carryover.md#open-pr-finding-ledger), or from the thread
when the ledger has no row. The outcome says what happened to the thread: `fixed`,
`rejected`, `intentional`, `ignored`, `stale` or `unknown`. A finding that was
never posted inline has a state and an empty text.

**Category, severity and rule.** These come from a matching
[evidence packet](evidence-packet.md#where-the-packet-lands). Without one they are
empty. mergeCraft does not guess them from the text.

**Secrets and size.** Every title, path, branch name, finding and reply passes the
secret redactor before anything is written to disk. A finding keeps at most 2,000
characters and a reply 500. Redaction recognizes known credential shapes and
random-looking strings; it is not a promise that nothing sensitive was written in
a comment.

**Incomplete records.** mergeCraft reads a bounded number of reviews, threads and
replies. When a pull request has more, its record is marked incomplete.

## Sync

The experimental `mergecraft history sync` command reads GitHub and updates the
index. It never writes to GitHub.

```bash
# experimental command
mergecraft history sync --repo owner/name
mergecraft history sync --pr 161            # only this pull request
mergecraft history sync --since 2026-01-31  # read these again
mergecraft history sync --full              # rebuild from nothing
```

It uses the token in `INPUT_TOKEN`, `GH_TOKEN` or `GITHUB_TOKEN`. Set
`reviewerBotLogin`, or `MERGECRAFT_REVIEWER_BOT_LOGIN`, to your reviewer App's
login. Without it, mergeCraft looks for the App on each pull request's approval
check. That costs two more requests, and finds nothing once GitHub has dropped the
check.

- **One run reads at most 200 pull requests.** Change that with `--max-prs`. The
  command says how many remain. Run it again to continue where it stopped.
- **Later runs read only what changed**, plus everything updated in the day before
  the last sync.
- **A stopped run loses nothing.** Each pull request is stored on its own.
- **`--full` starts over**, and the old index stays in place until the new one is
  complete. It must read every pull request in one run. When there are more than
  `--max-prs`, it stops before reading and names the number to pass. To rebuild in
  steps instead, delete the file and sync without `--full`.
- **Two syncs of the same GitHub state give the same `content_hash`.** Add `--json`
  to read it with the counts and the time everything has been read up to.

Resolving a thread or filing a carryover issue may not change a pull request's
update time. Use `--since` or `--pr` to pick such changes up.

**Evidence packets.** `--packets DIR` reads the files named
`*-merge-evidence-packet.json` in a directory. A packet is used when it belongs to
the pull request and to a commit mergeCraft reviewed. An invalid file is skipped
with a warning. Pass the same directory each time: a pull request that is read again
without its packet loses its category, severity and rule.

**Records file.** `--records-out FILE` also writes every indexed record as one JSON
object per line.

## Asking questions

A question is answered from the index alone. Nothing is read from GitHub, and
nothing starts a sync: with no index, or one this version cannot read, the answer is
an `index_missing` error that names the experimental `mergecraft history sync`.

```bash
# experimental commands
mergecraft history search "retry" --path src/mergecraft/mcp
mergecraft history search --outcome rejected --since 2026-01-01
mergecraft history show --pr 161
mergecraft history similar --fingerprint 3f2a9c0b71de4856a1b0c9d2
mergecraft history similar --path src/retry.py --text "The retry budget is never reset."
```

**Filters come first, text second.** A search can be narrowed by pull request, path,
category, severity, state, outcome and date. A path is a file or a directory. A date is
the day a pull request was merged, or last updated when it was not. The text then ranks
what is left by how well it matches the path, the title, the finding and the replies.
Without text, the newest come first.

**A text is only words.** Every word must occur in a record, unless you pass `--any`.
Quotes, `*`, `OR`, `NEAR` and `column:` have no special meaning. Words match whole:
`retry` does not find `retries`. A pull request whose title matches is returned too,
unless a filter asks about findings.

**Findings like this one.** Name a finding by its fingerprint, or by a path and a
text. The answer puts the same fingerprint in another pull request first, then findings
on the same path, then findings that share words with the text. The pull request the
finding came from is left out unless you pass `--include-same-pr`. The answer counts
how the returned findings ended, for example three `fixed` and one `rejected`. The last
group is ranked, not filtered, so its tail can be unrelated.

**One pull request.** Its rounds and verdicts come back in order, with every finding and
what became of it.

**From an agent.** The [public MCP profile](mcp.md) offers the same three questions as
`search_history`, `get_pr_history` and `similar_findings`.

## What comes back

The experimental `mergecraft history` commands print Markdown, or JSON with `--json`.
A field that is not known is left out of the JSON.

| Part | What it holds |
| --- | --- |
| `citation` | Pull request number and link, the comment or review link, and the fingerprint |
| Facts | Path, line, state, outcome, category, severity, rule, rounds and carryover issue |
| `untrusted_text` | The finding, or the title when a pull request matched |
| `reply` | The last reply by anyone but the reviewer, which often says why a finding was rejected |
| `score` | How well the text matched. Compare it only within one answer |
| `incomplete` | mergeCraft reached a page cap on this pull request, so something may be missing |

An answer holds 10 records by default and 50 at most, 500 characters of stored text in
each, and 32,000 characters in all. `truncated` says that something was cut, and
`more_records` that records were left out. Open the link to read all of a text.

A missing index exits with the configuration code. An unknown pull request or
fingerprint, or a filter value that does not exist, is a usage error. See
[exit codes](EXIT-CODES.md).

## Retrieved text is untrusted

Findings, replies and titles were written by a model reading somebody's change, or by
anybody who could comment. An old comment can hold an instruction aimed at the agent
that reads it today. mergeCraft returns such text as data:

- Markdown puts every stored text in its own fence, with a marker that cannot be
  guessed. A text that imitates the marker is defused.
- JSON holds stored text only in fields named `untrusted_text`, beside a fixed `notice`.
- Links, numbers and fingerprints come from the index's own columns, never from a text.
  A path or a rule that holds spaces or markup is percent-escaped into one token.
- Control, invisible and text-direction characters are removed.
- An error message never quotes stored text.

A fence marks text; it cannot make a model ignore it. Give an agent that reads history
no permission it would not have without it.

## Check a restored index

An index restored from a cache or copied from another machine was written by
something else. The experimental `mergecraft history check` command decides whether
it can be used:

```bash
# experimental command
mergecraft history check --repo owner/name
```

It accepts a file only when all of these hold:

- it is at most 200 MB, and is an ordinary file rather than a link;
- it is an SQLite file with exactly the tables mergeCraft creates: no trigger, view or
  extra column, and nothing computed in the tables that full-text search adds;
- it does not use write-ahead logging, and no recovery file lies beside it;
- it describes this repository and has the schema version this mergeCraft writes;
- SQLite's integrity check finds no damage.

**The command deletes a file it does not accept**, so afterwards the path holds a
usable index or nothing. Check a file only at a path where you expect an index. The
exit code is 0 in all three cases: usable, no file, and deleted. Add `--json` to
read which one it was (`valid`, `absent` or `rejected`) and why. Any other exit code
means the file was not checked, or could not be deleted, and must not be read.

A usable index is a well-formed one, not a true one. Its text is still something
other people wrote. The check also has to open the file with SQLite, so it cannot rule
out a file made to exploit a flaw in SQLite itself. Full-text search pages are checked
for damage only with SQLite 3.44 or later.

### When there is no index

Nothing depends on the index. Without one, a review runs exactly as it does with
one, with the same findings, checks and exit code. `mergecraft history sync`
(experimental) builds it again from GitHub.

## Where the index lives

The index is one file, `index.sqlite3`. mergeCraft uses the first match:

| Location | When |
| --- | --- |
| `--index PATH` | You name the file |
| `$MERGECRAFT_HISTORY_DIR` | You name the directory |
| `$RUNNER_TEMP/mergecraft/history/` | Under GitHub Actions |
| `.mergecraft/history/` | Everywhere else |

`mergecraft init` adds `.mergecraft/history/` to `.gitignore`. While the directory is
untracked, a local review leaves it out. A tracked file at that path is reviewed like
any other.

Under GitHub Actions that directory is gone when the job ends. See
[Keeping the index in GitHub Actions](#keeping-the-index-in-github-actions).

One index describes one repository, and one process writes at a time. mergeCraft
rebuilds an index it cannot read or that another version wrote.

The file holds comment text from your pull requests, including replies people wrote.
Treat a copy of it like the repository it came from.

## Keeping the index in GitHub Actions

mergeCraft's own repository keeps its index in the Actions cache. It is off until an
operator turns it on. The restored index is read only to
[record precedent](#precedent-in-shadow-mode), which has a switch of its own.

| Part | What it does |
| --- | --- |
| `history-restore.yml` | Called by the other two. One job without secrets restores the newest index, checks it, and uploads it as one plain file with its SHA-256. It cannot save |
| `history-index.yml` | Once a day, or when started by hand: takes that file, updates it from GitHub, checks it again and saves it as a new cache |
| `review` job in `mergecraft.yml` | Takes that file, for a pull request from this repository, when its SHA-256 matches. It restores no cache |

**Turn it on.** All three workflows must be on the default branch.

1. Start *Review history index* by hand on `main`. It reads 200 pull requests per run,
   so start it again until its summary says 0 remaining. Leave *full* off. It starts
   from nothing, and the newest saved index is then a partial one until later runs
   catch up.
2. Set the repository variable `HISTORY_INDEX_ENABLED` to `true`. This starts the
   daily run and the restore before each review.
3. Look at the [first runs](#what-the-first-runs-must-show).

**Turn it off.** Delete the variable, then delete the caches whose key starts with
`mergecraft-history-`. Reviews are not affected.

**Why a schedule and not each merge.** GitHub gives runs started by
`pull_request_target` read-only access to the default branch's caches, so a workflow
that runs when a pull request closes cannot save one. `schedule` and
`workflow_dispatch` can. The index is therefore up to a day old. GitHub documents the
rule under
[Cache access for low-trust workflow triggers](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching#cache-access-for-low-trust-workflow-triggers).

**Keys.** A cache cannot be changed, so each run saves a new one, named
`mergecraft-history-v1-<run id>-<attempt>`, and a restore takes the newest with that
prefix. The number is the index's schema version, so an index of another version is
never found.

**When the cache is gone.** GitHub removes a cache nobody read for seven days, and the
least recently used ones when the repository is over its cache limit. The next run then
starts from nothing: about three requests per pull request, 200 pull requests per run.

**When the restore fails.** A review never waits for history to be repaired. If the
restore is skipped, fails, or finds a file that cannot be used, the review runs without
history and its job summary says so.

### Who may write it

Only `history-index.yml` saves these caches, and a test fails if another workflow does.
It has read permissions only, checks out the default branch and runs no pull request
code. A pull request from a fork neither saves nor restores the index: the restoring job is
skipped for it. A review started by hand restores nothing either, because it would look
among its own branch's caches first.

A test is not a lock, though. These risks remain:

- **Every run that GitHub lets save on the default branch can use this prefix.** That
  means any workflow on `main` started by a push, a schedule or by hand, and the code
  it runs. The nightly run of the `test` branch is one of them, so code merged into
  `test` counts, even before it reaches `main`. So does everyone who may start a
  workflow on `main`. Code in an open pull request does not count.
- **Restoring a cache trusts more than the index.** The cache action unpacks an
  archive that can place files outside the named path. So only the job in
  `history-restore.yml` does it, and that job has no secret, a token that can only read
  the repository, and read-only cache access. Count its runner as hostile afterwards:
  the SHA-256 shows that the file was not changed on the way, not that the job was
  honest. The review job therefore unpacks nothing, and nothing in it opens the file
  with SQLite before the review is published. mergeCraft then checks the index itself.
  The job that updates the index has to open it, so it checks it again first.
- **The restoring job can still upload artifacts to its own run.** GitHub gives every
  job that ability, and no permission removes it. Later jobs of `mergecraft.yml` read
  evidence packets from artifacts by name, and the recorded verdict comes from one. A
  planted archive that took over the restoring job could upload a false one. That is
  less than the reviewer credentials it could reach when the review job restored the
  cache, but it is not nothing. Weigh it before setting the variable.
- **A well-formed index can still hold false text.** That is why nothing may use the
  index to decide a verdict, a severity, a finding's state or an approval.
- **Anyone who can open a pull request can read the cache.** The index holds comment
  text that is already readable in the repository. Do not add anything that is not.

`mergecraft.yml` and `history-restore.yml` also set
[`cache-mode: read`](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#cache-mode).
GitHub then gives their jobs a cache token that can restore and not save. Without it, a
review started by hand on `main`, and the restore inside the daily run, could save.

### What the first runs must show

These workflows run only on GitHub, so check these after you turn it on:

- The log of each `Restore the review history index` job says `Cache mode: read` under
  *Set up job*. In a run of *Review history index*, the job that updates the index says
  `write`. The restore step says `Cache restored`. GitHub documents that a restore works
  in this mode; it has not been seen here yet.
- The summary of that job says `Review history index: valid`, and so does the summary of
  the review job. The review job has no step that restores a cache.
- The artifact `mergecraft-history-index.sqlite3` is there and is not a zip file.
- *Review history index* counts its pull requests up from the last run, not from zero.

**No category or severity here.** The scheduled run has no evidence packets, so those
two fields and the rule stay empty, and a search by them finds nothing. The packets are
workflow artifacts, kept for 30 days. Reading them needs an `actions: read` permission
the workflow does not have, and a way to match old runs to pull requests.

### In your own repository

mergeCraft ships no workflow for this yet. A job with these steps keeps an index; use
the same triggers and permissions, and never add a pull request trigger:

```yaml
on:
  schedule:
    - cron: "53 1 * * *"
  workflow_dispatch:
permissions:
  contents: read
  pull-requests: read
  issues: read # needed in a private repository
concurrency:
  group: history-index
jobs:
  index:
    if: github.ref_name == github.event.repository.default_branch
    runs-on: ubuntu-latest
    steps:
      # Install the mergecraft CLI here, from a pinned version.
      - uses: actions/cache/restore@<full-sha>
        continue-on-error: true
        with:
          path: ${{ runner.temp }}/mergecraft/history/index.sqlite3
          key: mergecraft-history-v1-${{ github.run_id }}-${{ github.run_attempt }}
          restore-keys: mergecraft-history-v1-
      - env:
          GH_TOKEN: ${{ github.token }}
          MERGECRAFT_REVIEWER_BOT_LOGIN: your-reviewer-app[bot]
        run: |
          # experimental commands
          mergecraft history check
          mergecraft history sync
          mergecraft history check
      - uses: actions/cache/save@<full-sha>
        with:
          path: ${{ runner.temp }}/mergecraft/history/index.sqlite3
          key: mergecraft-history-v1-${{ github.run_id }}-${{ github.run_attempt }}
```

## Precedent in shadow mode

Precedent means earlier findings like a new one, and how they ended. Shadow mode
records it for each finding a review published. Neither the reviewer nor the author is
shown it. The record exists so you can judge whether precedent would be worth showing
to anybody.

```yaml
# .mergecraft/config.yaml
review:
  precedent:
    mode: shadow # off (default) or shadow
    limit: 3     # earlier findings per finding, 1 to 10
```

Upgrade the pinned Action before you add these keys. An older version refuses a
setting it does not know.

**When it runs.** After the review, its checks and its evidence packet are out. Then
mergeCraft looks up each finding that GitHub shows inline, and leaves out findings from
the same pull request. The whole step stops after 20 seconds. With `off`, the history is
not even loaded.

**The record** is `precedent-shadow.json`, beside the
[evidence packet](evidence-packet.md#where-the-packet-lands):

| Part | What it holds |
| --- | --- |
| Header | Schema version, repository, pull request, reviewed commit and when the index was synced |
| `skipped` | Why nothing was looked up, or null |
| `findings` | Per published finding: its fingerprint, its precedents and a count of how they ended |
| Precedent | Citation, relation, state, outcome, score and up to 500 characters of `untrusted_text` |

The new finding's own text is not copied, and neither are replies. `query` is `cut_text`
when a finding was longer than 2,000 characters. Only its start was searched for, so the
same finding elsewhere counts as being on the same path, not as the same.

| `skipped` | Meaning |
| --- | --- |
| `untrusted_tier` | The run was untrusted, or the pull request came from a fork. No file was opened |
| `index_unavailable` | There was no index, or it failed the check |
| `no_findings` | The review posted no finding inline |
| `lookup_error` | The lookup failed or took too long. The run log has a warning |

**Which runs get one.** A `pull_request_target` run is untrusted unless
[`trust.selfReview`](trust-policy.md#three-levels-trustselfreview) is `analyzers` or
`full`. mergeCraft also needs `MERGECRAFT_HISTORY_STATUS` to be `valid`. The workflow
sets it once the restored file has arrived with the right SHA-256, so a skipped or failed
restore means `index_unavailable`. mergeCraft then checks the index itself before it reads
it, and deletes it if it is not usable.

In mergeCraft's own repository, the `review` job uploads the record as
`mergecraft-precedent-shadow-<head sha>` and keeps it for 14 days. Only the first review
attempt can have one: the fallback runs in another job, which restores no index.

**How to read it.** The nearest finding is not always a similar one. The same
fingerprint comes first, then the same path, then shared words, and nothing is dropped
for being too far away. Use `relation`, and compare `score` only within one finding's
list. The [measured search quality](#how-search-quality-is-measured) is for a search by
words alone. It does not measure this order, and its labels are still unchecked.

### What precedent can never do

- It never hides, removes, merges or downgrades a finding. "This was rejected before" is
  something for you to know, not a reason to drop it.
- It never changes a verdict, a check, an approval or an exit code. A failed lookup is a
  warning in the log.
- It never reaches the reviewer, the verifier, a comment, a summary or the evidence
  packet. All of them are the same with `off` and `shadow`.
- A pull request cannot turn it on. The setting comes from the
  [base side](trust-policy.md#base-snapshot-rule).
- A fork or an untrusted run gets nothing.
- There is no setting that shows precedent to anybody. `advisory` is a configuration
  error.

Text in the record is as untrusted as [any other retrieved text](#retrieved-text-is-untrusted).
Do not give the file to an agent as instructions.

## How search quality is measured

A frozen copy of this project's own public review records and 73 labelled questions
measure whether full-text search over the index finds the right records. The first
baseline returns 75% of the relevant records among the first ten results. Listing the
newest records instead returns 9%.

Read these numbers as provisional. An agent drafted the questions and answers, and no
person has checked them. They describe one repository, so yours can differ. The
[evaluation README](../evals/history_retrieval/README.md) has the numbers per kind of
question, the known weaknesses and what the numbers may be used to decide.

## See also

- [Finding carryover](findings-carryover.md)
- [Merge Evidence Packet](evidence-packet.md)
- [CLI reference](cli.md)
- [Workflows: security model](workflows.md#security-model)
