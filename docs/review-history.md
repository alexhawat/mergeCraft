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
