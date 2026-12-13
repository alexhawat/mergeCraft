# Revert-proof receipts

Consumer CI can upload a **revert-proof receipt**: a bounded JSON document that
lists changed tests and whether each still passes after **production** paths are
checked out at the pull request merge base while the pull request's **test file**
edits from the head are applied. mergeCraft ingests that receipt when the
repository declares it under `ciEvidence.revertProofArtifacts`; it does **not**
run pytest or any other test runner.

## Configuration

```yaml
ciEvidence:
  revertProofArtifacts:
    - revert-proof-json
revertProof:
  mode: shadow   # shadow | enforce — default is shadow
```

- Empty `revertProofArtifacts` → no workflow artifact API call.
- `mode: shadow` keeps `revert-proof-weak` findings at `scope: run` so they do
  not reach change-scoped merge blockers unless you flip to `enforce`.
- A declared workflow that failed, or completed without uploading the artifact,
  becomes a CI finding; mergeCraft never substitutes a green gate from missing
  evidence.

## Receipt schema (`mergecraft.revert-proof/1`)

UTF-8 JSON object, at most 1 000 000 bytes, at most 2 000 tests:

| Field | Constraint |
| --- | --- |
| `schema` | exactly `mergecraft.revert-proof/1` |
| `merge_base_sha` | full git SHA (40 or 64 hex chars) for the commit production was reverted to |
| `head_sha` | full git SHA for the pull request head the receipt was produced from |
| `tests` | array of test rows (may be empty) |

Each test row:

| Field | Constraint |
| --- | --- |
| `id` | non-empty string, at most 500 characters (e.g. pytest node id) |
| `status` | `passed`, `failed`, or `error` — outcome under reverted production |
| `file` | optional repo-relative path to the test module, at most 500 characters |

Example:

```json
{
  "schema": "mergecraft.revert-proof/1",
  "merge_base_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "head_sha": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "tests": [
    {
      "id": "tests/test_mod.py::test_watch",
      "status": "passed",
      "file": "tests/test_mod.py"
    }
  ]
}
```

Parsers: `mergecraft.ci.revert_proof.parse_revert_proof_receipt`, and
`mergecraft.ci.revert_proof.build_revert_proof_receipt_json` for turning pytest
JUnit XML into the wire format.

## Findings

- A receipt row with `status: passed` that matches a **test path changed in the
  diff** becomes `revert-proof-weak` (`Minor`, `introduced_by_pr: true`).
- Rows for tests on paths the diff did not touch are ignored.
- When both SHAs are known on the run, the receipt must match them or its weak-test
  rows are not attributed.

## Reference CI recipe (GitHub Actions)

Illustrative steps for pytest; adapt paths and packaging to your repository.

```yaml
      - name: Revert-proof changed tests
        env:
          MERGE_BASE: ${{ github.event.pull_request.base.sha }}
          HEAD_SHA: ${{ github.event.pull_request.head.sha }}
          REVERT_PROOF_JUNIT: ${{ runner.temp }}/revert-proof-junit.xml
        run: |
          set -euo pipefail
          git fetch --no-tags origin "${MERGE_BASE}"
          CHANGED_TESTS="$(git diff --name-only "${MERGE_BASE}"...HEAD \
            | grep -E '^tests/.*\.py$' || true)"
          if [ -z "${CHANGED_TESTS}" ]; then
            echo '{"schema":"mergecraft.revert-proof/1","merge_base_sha":"'"${MERGE_BASE}"'","head_sha":"'"${HEAD_SHA}"'","tests":[]}' \
              > revert-proof.json
            exit 0
          fi
          WT="$(mktemp -d)"
          git worktree add --detach "${WT}" "${MERGE_BASE}"
          # Copy head's changed test files onto the merge-base worktree.
          while IFS= read -r test_path; do
            [ -n "${test_path}" ] || continue
            mkdir -p "${WT}/$(dirname "${test_path}")"
            cp "${test_path}" "${WT}/${test_path}"
          done <<< "${CHANGED_TESTS}"
          pushd "${WT}" > /dev/null
          # Failures are expected when production no longer matches the new tests;
          # record them in JUnit and still emit the receipt.
          pytest --tb=short ${CHANGED_TESTS//[$'\n']/ } --junitxml="${REVERT_PROOF_JUNIT}" || true
          popd > /dev/null
          git worktree remove --force "${WT}"
          python3 - <<'PY'
          import os
          from mergecraft.ci.revert_proof import build_revert_proof_receipt_json

          receipt = build_revert_proof_receipt_json(
              merge_base_sha=os.environ["MERGE_BASE"],
              head_sha=os.environ["HEAD_SHA"],
              junit_xml=open(os.environ["REVERT_PROOF_JUNIT"], encoding="utf-8").read(),
          )
          with open("revert-proof.json", "w", encoding="utf-8") as out:
              out.write(receipt)
          PY

      - uses: actions/upload-artifact@v4
        with:
          name: revert-proof-json
          path: revert-proof.json
```

Declare `revert-proof-json` in `ciEvidence.revertProofArtifacts` and ensure the
job that runs these steps completes successfully before mergeCraft ingests the PR
head.

## CI evidence docs

This receipt follows the same contracts as coverage and mutation ingest:
`artifact_ingest_failures`, bounded zip extraction (`archive_bounds`), and
recorded findings on `ToolState` via `record_ci_findings`. Implementation:
[`src/mergecraft/ci/revert_proof.py`](../src/mergecraft/ci/revert_proof.py).
