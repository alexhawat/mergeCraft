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
  command says how many remain. Run it again to continue with older ones.
- **Later runs read only what changed**, plus everything updated in the day before
  the last sync.
- **A stopped run loses nothing.** Each pull request is stored on its own. Only
  `--full` starts over; the old index stays in place until the new one is complete.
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
- it is an SQLite file with exactly the tables mergeCraft creates, and no recovery
  file lies beside it;
- it describes this repository and has the schema version this mergeCraft writes;
- SQLite's integrity check finds no damage.

**The command deletes a file it does not accept**, so afterwards the path holds a
usable index or nothing. Check a file only at a path where you expect an index. The
exit code is 0 in all three cases: usable, no file, and deleted. Add `--json` to
read which one it was (`valid`, `absent` or `rejected`) and why. Any other exit code
means the file was not checked, or could not be deleted, and must not be read.

A usable index is a well-formed one, not a true one. Its text is still something
other people wrote.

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

One index describes one repository, and one process writes at a time. mergeCraft
rebuilds an index it cannot read or that another version wrote.

The file holds comment text from your pull requests, including replies people wrote.
Treat a copy of it like the repository it came from.

## See also

- [Finding carryover](findings-carryover.md)
- [Merge Evidence Packet](evidence-packet.md)
- [CLI reference](cli.md)
