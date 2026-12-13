# Plan 020: Constraint-based trajectory checks

- Status: In progress
- Base branch: `test`
- Priority: eval gate readiness; change risk: MED

## Intent

Rework the eight deterministic trajectory auditor checks so they accept valid
alternative tool-call orderings while still enforcing required actions, forbidden
actions, end-state invariants, and explicit pairwise order constraints (for example
read before write on the same file, verification after the last edit).

## Scope

- `evals/trajectories/constraints-v1.json` — machine-readable contract per check
- `evals/trajectories/valid-bank/` — passing trajectories including alternate paths
- `src/mergecraft/evidence/trajectory_constraints.py` — contract loader and pairwise diagnostics
- `src/mergecraft/evidence/trajectory_audit.py` — evaluators unchanged; doc aligns with contracts
- `src/mergecraft/evals/trajectory_scoring.py` — false-block count on the case bank
- Tests under `tests/evals/test_trajectory_constraints.py` and extensions to trajectory tests
- CI trajectory gate stays advisory; report false-block count in PR test plan

Out of scope: MCP/review runtime paths, Jev pin, flipping the gate to blocking.

## Verification

| Command | Expected |
|---|---|
| `uv run pytest tests/evals/test_trajectory_constraints.py tests/evidence/test_trajectory.py -q` | pass |
| `make eval-trajectory-bank` | JSON includes `false_blocks: 0` on development + valid-bank |
| `make lint typecheck` | pass |