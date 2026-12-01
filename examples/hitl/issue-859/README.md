# Local Codex handoff for mergeCraft #859

Queue the 13 recorded trajectories on the operator's HITL deployment, give the operator the review link, and collect their answers. Run this from a computer on the deployment's Tailscale network. There are eight decisions per trajectory. The workflow supplies evidence and leaves every decision to the reviewer.

## Start the queue

1. Set `HITL_URL` to the operator's HTTPS origin, including its port. Remove the browser fragment `/#/sources`. For GitHub-authenticated HITL, load a HITL **queue** token into `HITL_TOKEN` through the local secret store. The operator can mint one on the HITL host with `hitl token create mergecraft-859 --scope queue`. Keep the tailnet hostname and token in the local environment.
2. Run the following from the root of this checkout. Only Python 3 and the deployed REST API are needed.

   ```bash
   python3 examples/hitl/issue-859/handoff.py queue
   ```

3. Give the operator the printed review URL and counts. A fresh queue has 13 pending and zero answered. If the source already exists, the helper verifies the pinned workflow and all 13 payloads before returning its current status. For a mismatch or partial import, inspect the live source with the operator before changing it. Keep existing answers and revisions intact.
4. The reviewer chooses **Present**, **Absent**, or **Insufficient evidence**. For a positive, they enter one affected path per occurrence, using `@run` for a run-level occurrence. The sequence table, full trajectory, public change and CI run are available in each case.

`source.json` contains the exact inline HITL workflow and all evidence. It also works as one upload in HITL's **Sources** page. `evidence-index.json` preserves discovery provenance and machine-detected candidates separately from the form. It can be consulted after adjudication.

## MCP access

To use the deployed Streamable HTTP endpoint when HITL has `HITL_MCP=1`, register it with the local Codex CLI. For a deployment using GitHub login:

```bash
codex mcp add hitl --url "${HITL_URL%/}/mcp" --bearer-token-env-var HITL_TOKEN
```

Open a Codex session with the token available and call `list_sources` or `get_source_status` for `mergecraft-859-december-1-2026`. The queue helper and MCP operate on the same source. For connection failures, check `/readyz`, Tailscale connectivity and the port, then check authenticated `GET /api/v1/meta` for `features.mcp`. The REST helper also works when remote MCP is disabled. [HITL MCP reference](https://github.com/alexhawat/hitl/blob/25a8220/docs/mcp.md)

## Resume and collect

```bash
python3 examples/hitl/issue-859/handoff.py status
```

When all 13 cases have human answers and flags are resolved, save the workflow export to a new local directory. Run these commands in the same shell.

```bash
review_dir=$(mktemp -d)
python3 examples/hitl/issue-859/handoff.py export > "$review_dir/answers.json" &&
  printf 'HITL decisions saved to %s/answers.json\n' "$review_dir"
```

The helper checks the live source, case IDs and trajectory digests. A nonzero exit means the output is incomplete. Keep the export local while preparing the adjudicated dataset.

## Record the human decisions in mergeCraft

- Join `answers.json`'s `cases` to the frozen items in `source.json` by `case_id` and `trajectory_sha256`. Preserve the HITL reviewer (`decided_by`) and submission time (`decided_at`). Confirm human identity with the operator if the deployment uses self-asserted names. Resolve ambiguous or duplicate decisions through HITL.
- Each exported rule column is the reviewer's `positive`, `negative`, or `unknown`. Its companion path column uses underscores, for example `ignored_tool_error_paths`. For positives, split into lines and translate each `@run` to the empty string. Preserve repeated entries. For negative and unknown labels use `expected_paths: []`. All eight labels belong to the same frozen trajectory.
- Use `adjudicate_label("human", settings=...)` from `src/mergecraft/evals/adjudication.py` with the repository's adjudication settings. Preserve the actual HITL submission time in both the record's `at` and the case's `labelled_at`. Derive provenance with `provenance_for`. Group label sets by the actual reviewer when identities differ. Use the repository's split policy, keeping issue #859's targeted calibration additions in calibration.
- Validate the resulting `TrajectoryLabelSet` files and run `uv run mergecraft eval trajectory-score --labels PATH --json` on their directory. Report confirmed positives for each target, unknowns, and outstanding gaps on handoff. The batch was deliberately selected for failure candidates. The human decisions determine coverage.

The December 1 Terra batch produced six trajectories. The other seven came from public mergeCraft PR reviews. Terra alone triggered `unresolved-failure`; the public reviews supplied candidates for `ignored-tool-error`, `repeated-tool-loop` and `stale-assumption-after-failure`. The selected ignored-error examples involve guard refusals. Check these against the issue's requested environment and transient failures before declaring those scenarios covered. All material needed for this review is already in this directory; it costs no model credit to queue or collect it. [Issue #859](https://github.com/alexhawat/mergeCraft/issues/859) · [Terra run](https://github.com/alexhawat/mergeCraft/actions/runs/46613823364)
