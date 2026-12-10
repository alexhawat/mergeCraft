# Plan: labeled PR review accuracy offline eval suite

## Goal

Add a versioned, synthetic corpus under `evals/labeled_pr_accuracy/` that measures how
well mergeCraft **finding locations** match human-labeled ground truth on small PR diffs.
Two run modes: **replay** (recorded reviewer JSON, CI-safe) and **live** (`run_offline_diff_review`, credential-gated).

## Non-goals (explicit)

- No changes to runtime review prompts, model routing, pricing, Jev/TypeSafe pins, or Action behaviour.
- No claims about live reviewer precision/recall until an operator runs live mode with credentials.

## Review pipeline (what we measure)

| Stage | Location | Notes |
|-------|----------|-------|
| CLI / MCP entry | `mergecraft.cli.diff_review_cmd`, `mergecraft.mcp.public` | Dispatches offline review |
| Orchestration | `mergecraft.offline_review.run_offline_diff_review` | Materializes diff, runs Review agent + analyzers |
| Reviewer subagent | `mergecraft.agents.reviewer.REVIEWER_SYSTEM_PROMPT` | Read-only; first action is diff scope |
| Finding schema | `mergecraft.review_taxonomy` | Severities: Critical/Major/Minor/Trivial; six categories |
| Risk grade | `mergecraft.classify.risk`, `mergecraft.evidence.risk_resolve` | PR blast-radius grade for evidence packet (not per-finding) |
| Existing scoring | `mergecraft.evals.scoring.score_findings` | File + line overlap with slack; category/severity as agreement metrics |

Live eval calls the existing `run_offline_diff_review` seam (same as `mergecraft.evals.live_run`).

## Deliverables

1. `evals/labeled_pr_accuracy/` — schema-validated YAML corpus (18–22 synthetic cases), replay fixtures, harness CLI (`replay` / `live`).
2. Suite scoring wrapper + unit tests (edge cases: empty findings, duplicates, wrong file, clean-case FP).
3. pydantic-evals `Dataset` / `Case` / `Evaluator` wiring for report generation.
4. Optional Logfire when `LOGFIRE_TOKEN` is set (EU host); no-op otherwise.
5. `evals/labeled_pr_accuracy/README.md` + CI via `tests/evals/test_labeled_pr_accuracy_*.py` and extended `make evals-check`.
6. Dev dependency: `pydantic-evals` (optional extra `dev`).

## Test plan (operator)

```bash
# Scoring unit tests (main CI `make test` shard)
uv run pytest tests/evals/test_labeled_pr_accuracy_scoring.py tests/evals/test_labeled_pr_accuracy_replay.py -q

# Replay pipeline (no API key)
uv run python -m evals.labeled_pr_accuracy.harness replay

# Live reviewer (needs provider credentials, e.g. OPENAI_API_KEY or configured slug)
MERGECRAFT_LABELED_EVAL_MODEL=gpt-4.1-mini uv run python -m evals.labeled_pr_accuracy.harness live

# Harness lint/typecheck (ci-static evals-check)
make evals-check
```

## Rollout

Ship behind new paths only; promote replay metrics as pipeline health, not model quality.