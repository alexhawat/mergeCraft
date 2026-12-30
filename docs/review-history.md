# Review history

mergeCraft records every review on GitHub: the rounds, the findings and what
became of each one. The review history gathers that record into one local SQLite
file, so it can be searched across pull requests.

The file is a copy. GitHub stays the source of truth: delete the file and one
command builds it again. mergeCraft never reads it to decide a verdict, a
severity, a finding's state or an approval.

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

**A text is only words.** Every word must occur in a record, unless you pass `--any`. Quotes, `*`, `OR`, `NEAR` and `column:` have no special meaning. Words match
whole: `retry` does not find `retries`. A pull request whose title matches is returned
too, unless a filter asks about findings.

**Findings like this one.** Name a finding by its fingerprint, or by a path and a
text. The answer puts the same fingerprint in another pull request first, then findings
on the same path, then findings that share words with the text. The pull request the
finding came from is left out unless you pass `--include-same-pr`. The answer counts how the returned
findings ended, for example three `fixed` and one `rejected`. The last group is ranked,
not filtered, so its tail can be unrelated.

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

One index describes one repository, and one process writes at a time. mergeCraft
rebuilds an index it cannot read or that another version wrote.

The file holds comment text from your pull requests, including replies people wrote.
Treat a copy of it like the repository it came from.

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
