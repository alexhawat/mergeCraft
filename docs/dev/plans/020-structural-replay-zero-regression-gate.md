# Plan 020: Structural replay zero-regression CI gate

## Goal

Replace the `0.02` tolerance band on the PR/release **structural replay** regression
step with a per-case zero-regression rule: every case that `passed` on the committed
baseline (`evals/results/latest.json`) must still `passed` on the candidate replay.

## Non-goals

- No changes to `src/mergecraft` runtime review behaviour or Jev pins.
- Live-detection / convergence release metrics keep `eval_gate` tolerance for noisy
  halves when both sides carry them (not used by the keyless PR candidate today).

## Gate rule (structural replay)

| Condition | Result |
|-----------|--------|
| Candidate missing a baseline case id | Fail (incomplete run) |
| Baseline `passed` → candidate not `passed` | Fail (regression) |
| Baseline not `passed` → candidate `passed` | Pass; report fix; note baseline refresh |
| New case ids only in candidate | Pass |
| Identical per-case outcomes for all baseline ids | Pass |

No aggregate rate or percentage tolerance for this check.

## Implementation

1. `mergecraft.evals.gate`: `eval_structural_replay_gate`, `StructuralReplayGateReport`,
   `format_structural_replay_gate_summary`.
2. `mergecraft eval gate --structural-zero-regression` for CI/release replay steps.
3. `.github/workflows/ci.yml` / `release.yml`: drop `--tolerance 0.02` and misleading comment.
4. Tests: seeded regression, fix-only, missing case, identical run; CI workflow pin.
5. Docs: `evals/README.md` noise-floor note; update eval test-plan rows mentioning `0.02` for CI.

## Verification

```bash
uv run pytest tests/evals/test_structural_replay_zero_regression_gate.py \
  tests/ci/test_eval_pr_gate.py tests/cli/test_eval_regression_gate_output.py -q
uv run mergecraft eval replay-bank --json > /tmp/candidate.json
uv run mergecraft eval gate \
  --baseline evals/results/latest.json \
  --candidate /tmp/candidate.json \
  --structural-zero-regression
make test  # spot-check if time permits
```