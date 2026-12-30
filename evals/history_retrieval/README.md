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
