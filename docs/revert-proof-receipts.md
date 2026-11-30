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
  mode: shadow   # shadow | enforce — default shadow (C-D5)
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

Parser: `mergecraft.ci.revert_proof.parse_revert_proof_receipt`.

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
        run: |
          set -euo pipefail
          git fetch --no-tags origin "${MERGE_BASE}"
          CHANGED_TESTS="$(git diff --name-only "${MERGE_BASE}"...HEAD \
            | rg '^tests/.*\.py$' || true)"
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
          pytest --tb=no -q ${CHANGED_TESTS//[$'\n']/ } > "${RUNNER_TEMP}/revert-proof-pytest.log"
          popd > /dev/null
          git worktree remove --force "${WT}"
          python3 - "${MERGE_BASE}" "${HEAD_SHA}" "${RUNNER_TEMP}/revert-proof-pytest.log" > revert-proof.json <<'PY'
          import json, re, sys
          merge_base, head, log_path = sys.argv[1:4]
          tests = []
          for line in open(log_path, encoding="utf-8"):
              m = re.match(r"^(PASSED|FAILED|ERROR)\s+(\S+)", line.strip())
              if not m:
                  continue
              outcome = m.group(1).lower()
              node = m.group(2)
              status = {"passed": "passed", "failed": "failed"}.get(outcome, "error")
              tests.append(
                  {"id": node, "status": status, "file": node.split("::", 1)[0]}
              )
          json.dump(
              {
                  "schema": "mergecraft.revert-proof/1",
                  "merge_base_sha": merge_base,
                  "head_sha": head,
                  "tests": tests,
              },
              sys.stdout,
              separators=(",", ":"),
          )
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