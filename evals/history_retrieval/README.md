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
| nDCG@10 | Grade-weighted gain of the first 10 over the best possible order. A grade 2 record gains 3, a grade 1 record 1 |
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
every scored row says `human-checked`.

- **Four classes:** `why-blocked`, `file-history`, `decision` and `similar-finding`.
- **Labels come from the records:** ledger states, review rounds, thread outcomes and
  the text itself. They never come from search results. Each row's `source_note` says how.
- **Grades:** 2 answers the question, 1 is related.
- **`similar-finding` questions** are the opening 400 characters of a real finding,
  without its severity line. The pull request it came from is excluded, so the finding
  cannot find itself.
- **Labels are frozen before scoring.** After a run, no question, label or weight changes
  to raise a number. A question that turns out to be bad gets a `retired` reason and
  keeps its row.

To check the labels, read each row against the pull requests it names and set
`label_status` to `human-checked`. Correct a wrong label on what the records say, not on
the scores, and record the numbers before and after. Then write the baseline again and
update the tables below:

```bash
uv run python -m evals.history_retrieval.harness score \
  --out evals/history_retrieval/baseline.json
```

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
