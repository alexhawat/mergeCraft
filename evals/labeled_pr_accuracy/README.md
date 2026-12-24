# Labeled PR review accuracy eval

Offline suite that scores mergeCraft **finding locations** against a frozen,
synthetic corpus of small PR diffs. It does not change production review logic.

## Modes

| Mode | Purpose | Credentials |
|------|---------|-------------|
| `replay` | Score hand-recorded reviewer JSON fixtures | None |
| `live` | Call `run_offline_diff_review` on each case | Provider API key for the model slug |

Replay metrics are **pipeline tests only** (they validate loading, matching, and
aggregation). Treat live metrics as the only source of real reviewer accuracy.

## Layout

- `cases/corpus.yaml` — versioned dataset (schema-validated at load time)
- `cases/rollout_boundary_cases.yaml` — synthetic paired boundary corpus for split-review rollout evaluation (40 genuinely distinct changes across stale callers, removed authorization, incompatible migrations and renamed configuration, including unchanged readers broken by migrations)
- `replay/<case-id>.json` — recorded `findings` arrays for replay mode
- `schema.py` — Pydantic models for the corpus
- `scoring.py` — deterministic precision / recall / F1 / clean-case FP metrics
- `harness.py` — CLI entry (`replay` / `live`)
- `evaluators.py` — pydantic-evals `Evaluator` wrappers
- `rollout.py` — offline paired boundary validation, repeated-observation scoring and the rollout decision record
- `rollout_record.json` — committed pending rollout record for the current reviewer binding (measured sizing available, paired quality evidence pending)

## Add a case

1. Append a `cases[]` entry to `cases/corpus.yaml` (`version: 1`).
   - `clean: true` cases must have **no** `expected_findings`.
   - Bug cases need at least one `expected_findings` row with taxonomy
     `severity` / `category` from `mergecraft.review_taxonomy`.
   - Include `files[]` pre-patch context and a unified `diff` string.
2. For replay CI, add `replay/<case-id>.json`:

   ```json
   { "findings": [ { "path": "...", "start_line": 1, "end_line": 1, "severity": "Major", "category": "Functional Correctness", "message": "..." } ] }
   ```

3. Run `uv run python -m evals.labeled_pr_accuracy.harness replay` locally.

## Commands

```bash
# Unit tests (also run via `make test`)
uv run pytest tests/evals/test_labeled_pr_accuracy_scoring.py tests/evals/test_labeled_pr_accuracy_replay.py -q

# Replay (CI-safe)
uv run python -m evals.labeled_pr_accuracy.harness replay

# Live (skips with message when credentials are missing)
MERGECRAFT_LABELED_EVAL_MODEL=gpt-4.1-mini uv run python -m evals.labeled_pr_accuracy.harness live

# JSON summary
uv run python -m evals.labeled_pr_accuracy.harness replay --json
```

Optional tracing: when `LOGFIRE_TOKEN` is set, the harness configures Logfire
against `https://logfire-eu.pydantic.dev` (no-op without the token).

## Read metrics

Printed fields:

- `precision` / `recall` / `f1` — corpus fold via `mergecraft.evals.scoring.fold_score_reports`
- `severity_agreement` — mean per-case severity agreement on matched findings
- `clean_case_fp_rate` — fraction of clean cases with any unmatched finding
- `false_positives_on_clean` — total unmatched findings on clean cases
