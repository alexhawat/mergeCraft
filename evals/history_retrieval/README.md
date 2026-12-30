# History retrieval evaluation

How well the [review history](../../docs/review-history.md) index finds the right
records, measured on this repository's own public pull requests.

**Audience:** satellite (scoped README for one directory)

## Layout

| Path | What it is |
| --- | --- |
| `snapshot/records.jsonl` | History records of one range of pull requests, frozen |
| `questions.jsonl` | Labelled questions, one per line |
| `baseline.json` | Scores of the committed inputs, written only by the harness |
| `harness.py` | Builds an index from the snapshot, scores it, explains the misses |
| `metrics.py`, `schema.py` | The formulas and the file formats |
| `label_review.py` | Hands the labels to a person through HITL and takes the answers back |
| `hitl/workflow.json` | The HITL screen and answer form for checking a label |
| `hitl/<class>.source.json` | The items to check, one file per class, written by `label_review.py` |
| `label_follow_ups.jsonl` | Records a person named as missing. Written by the import, absent until then |

```bash
uv run python -m evals.history_retrieval.harness score    # print the scores
uv run python -m evals.history_retrieval.harness misses   # why each record was missed
```

Everything runs offline. `make evals-check` tests the harness on synthetic records.
`make test` checks that the committed baseline reproduces from the committed inputs.

## Metrics

Two systems answer every question from the same index. Both apply the question's
filters first.

| System | Order of what is left |
| --- | --- |
| `filters-newest` | Newest pull request first; the question's words are ignored |
| `lexical-bm25` | SQLite FTS5 `bm25`, weights 2 title, 4 path, 1 text, 0.5 replies; then newest |

The lexical query matches a record that shares **any** word with the question.
Requiring every word would leave most questions, which are sentences, without a
result.

| Metric | Meaning |
| --- | --- |
| Recall@5, Recall@10 | Share of a question's relevant records among the first 5 or 10 results |
| nDCG@10 | Grade-weighted gain of the first 10 over the best possible order. A record that answers the question (grade 2) gains 3, a related one (grade 1) gains 1 |
| MRR | One over the rank of the first relevant record, down to rank 50 |

Each number is the mean over questions, overall and per class, with a 95%
bootstrap interval that resamples questions with a fixed seed. The interval says how
much the number depends on which questions were asked. It says nothing about wrong
labels.

## Snapshot

Pull requests 1600 to 2104 of `alexhawat/mergeCraft`, read once on 2026-12-30: 477
pull requests, 346 of them reviewed by `mergecraft-reviewer[bot]`, and 342 findings.
The reads were REST `GET` calls, fed to the history sync code offline because GraphQL
was not reachable. Two things differ from a live sync:

- `thread_id` is empty. The REST reads do not return it, and nothing here uses it.
- Whether a thread is resolved or outdated came from a REST view of the threads.

No evidence packet was available, so no finding has a category, a severity or a rule.
Filters on those fields cannot be evaluated here.

The file holds reviewer-written text, pull request titles and public account names.
`harness freeze` removed every reply a person wrote, so replies are not measured
either. Every text passed the secret redactor, which also blanks some long file paths
and identifiers inside findings. A search for such a word fails here as it would in a
real index.

## Labelling rule

**The labels are drafted by an agent and no person has checked them.** Every row says
`"label_status": "agent-drafted"`, and the baseline says `"provisional": true` until
every scored row says `human-checked`. [Check the labels](#check-the-labels) says how a
person does that.

- **Four classes:** `why-blocked`, `file-history`, `decision` and `similar-finding`.
- **Labels come from the records:** ledger states, review rounds, thread outcomes and
  the text itself. They never come from search results. Each row's `source_note` says how.
- **Grades:** each label in `relevant` carries a number, which the screen for checking
  shows as a name. [The legend](#what-a-label-means) says what each one means.
- **`similar-finding` questions** are the opening 400 characters of a real finding,
  without its severity line. The pull request it came from is excluded, so the finding
  cannot find itself.
- **Labels are frozen before scoring.** After a run, no question, label or weight changes
  to raise a number. A question that turns out to be bad gets a `retired` reason and
  keeps its row.

### What a label means

A row of `questions.jsonl` lists its records under `relevant`, as
`{"key": "<pull request>#<finding>", "grade": 2}`. A key without `#` is the pull
request's title. The grade is what the harness scores. A person never has to read it:

| `grade` | `similar-finding` questions | Every other class |
| --- | --- | --- |
| `2` | **Same issue**: the same defect raised again, a useful precedent | **Answers the question**: the answer, or a necessary part of it |
| `1` | **Related**: the same area or cause, but a different defect | **Related background**: on the subject, but not the answer |
| not listed | **Not related** | **Not relevant** |

`label_status` is `agent-drafted` until a person has answered for every record of the
row, then `human-checked`. `retired` holds the reason a person gave for calling the
question itself bad. A retired row is not scored.

### Check the labels

A person checks the labels in HITL, the review server, one record per
screen. The screen shows the question, the record with its pull request, file, text and
outcome, and a link to the original on GitHub. It shows no search result and no score.
Start with `similar-finding`: its 19 questions decide `precedent-shadow`.

Set `HITL_URL` to your HITL server. If it asks people to sign in, add
`-H "Authorization: Bearer $HITL_TOKEN"` to each `curl`, with a token of scope `queue`.

1. **Load the screen**, once per server:

   ```bash
   curl -sS -X POST "$HITL_URL/api/v1/workflows" -H 'Content-Type: application/json' \
     --data-binary @evals/history_retrieval/hitl/workflow.json
   ```

2. **Load the items** of one class. Loading the same file again changes nothing:

   ```bash
   curl -sS -X POST "$HITL_URL/api/v1/sources/upload" -H 'Content-Type: application/json' \
     --data-binary @evals/history_retrieval/hitl/similar-finding.source.json
   ```

3. **Answer** at `$HITL_URL/#/work/history-labels-similar-finding`. Keys `1` to `4`
   choose, `Enter` submits. For each record choose its label from the legend above, or
   **The question itself is bad** and say why. If a record that belongs is not among the
   question's records, name it under **A matching record is missing**.
4. **Fetch the answers:**

   ```bash
   curl -sS "$HITL_URL/api/v1/sources/history-labels-similar-finding/export" -o answers.json
   ```

5. **Read what they change.** Nothing is written yet:

   ```bash
   make -C evals history-labels-import ANSWERS=answers.json
   ```

6. **Write it**, then write the baseline and the item files again:

   ```bash
   make -C evals history-labels-import ANSWERS=answers.json APPLY=1
   uv run python -m evals.history_retrieval.harness score \
     --out evals/history_retrieval/baseline.json
   make -C evals history-labels-export
   ```

   Update the tables below from the new baseline and commit the changed files.

The other classes work the same way with `why-blocked`, `file-history` or `decision` in
place of `similar-finding`.

What the import does:

- It sets each grade from the answer and drops a label judged not to belong.
- It marks a question `human-checked` only when every one of its records was answered.
- It sets `retired` to the reason given for a bad question and leaves that row's labels
  alone.
- It adds no label. A record named as missing goes to `label_follow_ups.jsonl`, for a
  person to add by hand.
- It refuses a label for a question that is already retired.
- It refuses an answer that does not match the current files. An item's id ends in a
  hash of its question and record, so an answer given before either changed is listed
  and not applied.
- It leaves a question alone, and says so, when two people answered differently or when
  no record would be left.
- It never writes who answered.

**Correct a label from what the records say, never to raise a score.** The import prints
the scores before and after so the effect is on record. They are not a target.

The import also reads the other files HITL writes: the export with `?shape=raw` or
`?format=jsonl`, the result of the MCP tool `get_results`, and the
`responses.jsonl` of a `jsonl-file` sink. After a change to `questions.jsonl` or the
snapshot, run `make -C evals history-labels-export` and load the files again.

Known weaknesses of this set:

- The agent found the pairs behind `similar-finding` by reading a list of findings
  sorted by path. Pairs that nobody would notice side by side are missing, so the class
  is probably easier than real use.
- `similar-08` repeats a finding almost word for word. Without it, the class's Recall@5
  is 0.79 instead of 0.80.
- Three questions leave ten or fewer candidates after their filters, so their Recall@10
  is 1 whatever the ranking. Without them, overall Recall@10 is 0.74 instead of 0.75.
- Every question has an answer. Nothing here measures what the search returns when
  there is none.

## What the numbers decide

Provisional scores of the committed baseline, with 95% intervals:

| System | Class | Questions | Recall@5 | Recall@10 | nDCG@10 | MRR |
| --- | --- | --- | --- | --- | --- | --- |
| `filters-newest` | overall | 73 | 0.05 (0.01–0.10) | 0.09 (0.04–0.16) | 0.06 (0.02–0.11) | 0.06 (0.02–0.11) |
| `filters-newest` | why-blocked | 18 | 0.06 (0.00–0.14) | 0.17 (0.00–0.33) | 0.08 (0.00–0.18) | 0.05 (0.00–0.12) |
| `filters-newest` | file-history | 18 | 0.13 (0.00–0.29) | 0.18 (0.03–0.35) | 0.15 (0.02–0.30) | 0.15 (0.02–0.31) |
| `filters-newest` | decision | 18 | 0.00 (0.00–0.00) | 0.00 (0.00–0.00) | 0.00 (0.00–0.00) | 0.00 (0.00–0.01) |
| `filters-newest` | similar-finding | 19 | 0.03 (0.00–0.08) | 0.03 (0.00–0.08) | 0.02 (0.00–0.06) | 0.03 (0.00–0.08) |
| `lexical-bm25` | overall | 73 | 0.65 (0.57–0.73) | 0.75 (0.67–0.83) | 0.69 (0.61–0.76) | 0.87 (0.80–0.94) |
| `lexical-bm25` | why-blocked | 18 | 0.39 (0.25–0.53) | 0.53 (0.37–0.68) | 0.39 (0.26–0.52) | 0.92 (0.79–1.00) |
| `lexical-bm25` | file-history | 18 | 0.75 (0.57–0.90) | 0.84 (0.68–0.98) | 0.75 (0.58–0.88) | 0.77 (0.59–0.92) |
| `lexical-bm25` | decision | 18 | 0.66 (0.50–0.80) | 0.75 (0.59–0.90) | 0.76 (0.61–0.90) | 0.91 (0.77–1.00) |
| `lexical-bm25` | similar-finding | 19 | 0.80 (0.65–0.92) | 0.88 (0.79–0.96) | 0.85 (0.75–0.93) | 0.89 (0.76–1.00) |

Three conditions say what the numbers may decide. The harness prints them and enforces
none.

| Condition | Requires | Measured | Holds |
| --- | --- | --- | --- |
| `precedent-shadow`: recording similar earlier findings beside a review may start | `similar-finding` Recall@5 of at least 0.60 | 0.80, interval 0.65 to 0.92 | Yes, on unchecked labels. A person has to check them before this counts |
| `hybrid-proposal`: hybrid or embedding retrieval may be proposed | Overall Recall@10 below 0.85 or `similar-finding` nDCG@10 below 0.70, **and** at least half of the misses share no content word with their record | Recall@10 0.75, nDCG@10 0.85, 27 of 92 misses | No |
| `hybrid-candidate`: such a retriever is accepted | At least 5 points more overall Recall@10, a paired interval above zero, runs on the host, sends no repository text out | No candidate exists | Not measurable |

A miss is a relevant record outside the first ten results. The 92 misses:

- **63 ranked too low.** Most are in `why-blocked`. A finding does not carry its pull
  request's title, so a question that describes the pull request finds the title and not
  its findings.
- **27 share no content word.** At least six of these differ only in a word's ending:
  the question says "assertions" and the titles say "asserts". The tokenizer does not
  stem.
- **2 have no text.** The ledger names the finding and nothing was posted inline.
- **None were filtered out.**
