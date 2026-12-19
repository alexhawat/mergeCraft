# Plan 020: Self-maintaining evals P1 (Langfuse bank) and P2 (statistics core)

- Status: IN PROGRESS
- Base branch: `test`
- Scope: P1 bank dataset + exact zero-regression gate; P2 Tango non-inferiority and supporting statistics (section 7)

## Intent

Load every authored case file under `evals/cases/` into a versioned Langfuse-shaped dataset with schema, `env` block, content digest, and control log. Run experiments through a small Langfuse client interface (in-memory in CI) that wraps existing `mergecraft eval replay-bank` / structural replay — no reimplementation. Enforce an exact gate: any baseline pass that fails on the candidate blocks the change.

Add `evals/stats/` with the Tango score non-inferiority test (section 7), Wilson intervals, exact McNemar, paired bootstrap, power/MDE helpers, and a seeded stochastic runner proof — all without importing `langfuse` on default CI paths.

## Verified case counts (`test` branch, 2026-12-10)

| Bucket | Count |
|--------|------:|
| Top-level case files (`*.md`) with `category` | 49 |
| — `missed_finding` | 34 |
| — `false_positive` | 12 |
| — `multi_round_convergence` | 3 |
| `evals/cases/adversarial/` | 6 |
| `evals/cases/golden/` | 18 |
| `evals/cases/mutation/` | 2 |
| `evals/cases/skill/` | 4 |
| **Total files** | **79** |

Spec revision 3 cites 70 files (golden 9); golden grew to 18 on `test`. Implementation uses on-disk discovery and reports these counts.

Structural replay via `list_cases()` still covers the 49 top-level `.md` rows only; JSON subfolder rows are dataset items with integrity metadata and non-replay evaluators where applicable.

## Layout (no `src/mergecraft/` changes)

- `evals/langfuse_bank/` — discovery, digest, env, client protocol, experiment runner, exact gate, CLI
- `evals/stats/` — Tango NI, Wilson, McNemar, bootstrap, power, stochastic simulation
- `tests/evals/test_langfuse_bank_*.py`, `test_stats_*.py`

## Dependencies

- Optional extra `langfuse==5.3.0` (Python SDK v5) requires Langfuse Cloud or a self-hosted server >=4.59.0. The v4.96.0 deployment meets this [server minimum](https://langfuse.com/docs/observability/sdk/upgrade-path/python-v4-to-v5).
- Default CI uses the in-memory client. The extras job checks the SDK adapter offline with the installed Python SDK.

## Commands

| Purpose | Command |
|---------|---------|
| Upload (dry-run) | `uv run python -m evals.langfuse_bank upload --dry-run` |
| Run experiment | `uv run python -m evals.langfuse_bank run --dry-run` |
| Exact gate | `uv run python -m evals.langfuse_bank gate --baseline PATH --candidate PATH` |
| Stats tests | `uv run pytest tests/evals/test_stats_section7.py tests/evals/test_langfuse_bank_gate.py -q` |
| Gates before push | `make lint`, `make evals-check`, `make eval-gate`, new tests |

## Acceptance mapping

- P1: planted break flips ≥1 structural case; digest stable when only evaluator semver changes
- P2: section 7 table cells + seeded block rates + boundary type-I range in unit tests (fixed seeds)
