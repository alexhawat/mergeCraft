# Live detection eval (off CI gate)

## Goal

Measure how well `mergecraft review` catches real defects on merged PRs replayed at
merge time, with leakage-safe workspaces, repeat variance, and a single-rule compare
workflow. Stays off `eval-gate`; live model calls require `--live` and confirmation.

## Components

| Piece | Location |
|-------|----------|
| Case schema + storage | `evals/live_detection/schema.py`, `storage.py` |
| Mining (bug vs clean window) | `evals/live_detection/mining.py` |
| Replay workspace + leakage guard | `evals/live_detection/replay.py` |
| Scoring (labeled PR accuracy + Wilson/bootstrap) | `evals/live_detection/scoring.py` |
| Hold-out split | `evals/live_detection/split.py` |
| Compare + noise floor | `evals/live_detection/compare.py` |
| Cost estimate + runner | `evals/live_detection/cost.py`, `runner.py` |
| CLI | `mergecraft eval detection …` via `eval_detection_cmd.py` |
| Cases data | `evals/live_detection/cases/` (not in CI) |
| Stub findings | `evals/live_detection/stub/` |

## Commands

- `detection add-case` — record one mined or hand-built case (`human_confirmed` always false).
- `detection mine` — enumerate merged PRs, classify bug/clean per eval-methodology window.
- `detection run` — stub replay by default; `--live` + cost estimate + `--yes` for provider runs.
- `detection compare` — noise floor from duplicated baseline; one learnings change only.

## Tests

Unit tests for mining classification, leakage guard, scoring metrics, split determinism.
Dry run in PR: 2–3 mined mergeCraft cases + stub reviewer, no API keys.

## Out of scope (this PR)

- CI gate changes, live provider calls, committing full 40-case corpus.