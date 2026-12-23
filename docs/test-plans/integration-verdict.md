# Integration verdict for split review — test plan

This plan maps the contracts for collecting one integration verdict over the
crossing manifest and combining it with the split parts. Tests use synthetic
diffs, synthetic git repositories and recorded packets only; no live provider,
credential or external message is used.

## Coverage matrix

| Contract | Tests | Invocation path | Observable asserted |
| --- | --- | --- | --- |
| The integration request carries the trusted manifest, its digest, the head, all part findings, required edges, unchanged consumers, unknown files and additional questions | `tests/ci/test_split_review.py::test_integration_request_pins_manifest_head_findings_and_crossing_checks` | `split_review.integration_request`, `manifest_digest`, `integration_output_schema` | Stable head and manifest binding; request digest changes with findings; schema fixes head, manifest, request digest and closed answer statuses |
| Answers validate as ok, a typed problem finding or cannot tell, and reject unanswered, duplicate, foreign, malformed, wrong-head/manifest, missing/wrong request digest, stale, failed or contradictory packet/fallback results | `tests/ci/test_split_review.py::test_integration_checks_accept_ok_problem_cannot_tell_and_reject_bad_answers` | `split_review.check_integration`, `integration_record` | Incomplete reasons name the defect; only blocking typed findings or a request-changes verdict object; mixed minor findings are retained; same manifest/head with changed part findings is stale; missing or wrong request digest, partial/contradictory packets and structured-failure fallbacks never complete |
| The integration record CLI binds the request digest, PR change id and structured result, and refuses an oversized result envelope | `tests/ci/test_split_review.py::test_integration_record_cli_binds_request_and_keeps_structured_result` | `python -I scripts/split_review.py record-integration` subprocess with `GITHUB_OUTPUT` | Record change id, head, manifest id, request digest, outcome, result and valid packet; oversized result writes a failed outcome with empty result |
| The integration job is read-only, staged outside the workspace, uses the pinned Action with disabled status checks, passes the prompt/schema through files and uploads its own record | `tests/ci/test_split_review.py::test_integration_job_is_read_only_staged_and_uses_the_pinned_action` | Workflow structure via `load_workflow`/`job` | Read-only permissions, no id-token, pinned Action, disabled writes/status checks, staged isolated input preparation and payload, integration artifact, verdict dependency, trial skip and no GitHub expressions in run scripts |
| Integration prompt and schema carry the full request as data with bounded sizes; the Action payload names the PR | `tests/ci/test_split_review.py::test_integration_prompt_and_schema_are_bounded_and_built_as_data` | `split_review.integration_input`, `integration_payload` | Prompt asks for Plan mode and set_output, names edges/consumers/unknown files/questions; schema and prompt byte ceilings refuse oversized manifests and findings; wrong head refused; payload carries prompt and workflow_dispatch PR event |
| The pinned Action returns set_output through `MainResult.result` in Plan mode without posting a review and emits a matching evidence packet | `tests/ci/test_split_review.py::test_the_pinned_action_returns_set_output_without_posting_a_review` | Offline Action finalize with real tool context, set_output tool and recorded trajectory | Passed outcome, `result` equals the structured payload, zero review posts/updates, packet binds PR change id and checkout head with neutral decision, no terminal verdict and a successful set_output trajectory row |
| The integration run is reserved inside the per-head run ceiling before workers start | `tests/ci/test_split_review.py::test_manual_split_reserves_the_integration_run_before_workers` | `split_review.require_manual_split` with a synthetic settings commit | Refusal naming `maxRuns` when parts plus integration exceed the ceiling; accepted when within it |
| Missing, stale, malformed, foreign, duplicate, unanswered, cannot-tell or failed integration evidence returns neutral | `tests/ci/test_split_review.py::test_combine_returns_neutral_for_missing_stale_or_bad_integration`, `test_combine_requires_an_integration_verdict_and_a_matching_request` | `split_review.combine` | Neutral verdict and a reason naming the unanswered edge, head, manifest, foreign answer or other defect |
| A clean or carried approval remains successful with clean crossing answers; generated exclusions are not read gaps | `tests/ci/test_split_review.py::test_clean_and_carried_controls_are_accepted_with_clean_crossing_answers` | `split_review.combine` | Combined success for ordinary and carried controls; excluded generated row does not block |
| Integration reads never fill a part read gap and never reverse a part objection | `tests/ci/test_split_review.py::test_integration_reads_cannot_fill_a_part_read_gap_or_reverse_an_objection` | `split_review.combine` with a part packet missing a read and an integration packet | Unread part line stays neutral even when integration coverage claims completeness; part request changes stays failure |
| Complete evidence fails on a blocking integration problem or request-changes verdict; a minor problem alone does not fail | `tests/ci/test_split_review.py::test_integration_blocking_problem_fails_and_a_minor_problem_does_not` | `split_review.combine` | Blocking problem/request changes gives failure; minor problem gives success |
| Duplicate integration and part findings merge once while every distinct blocker stays | `tests/ci/test_split_review.py::test_duplicate_integration_and_part_findings_merge_and_keep_blockers` | `split_review.combine`, `render_review` | One inline comment per merged defect, most severe grade retained, both blockers still produce two findings |
| The published review lists per-part coverage, carry provenance, every edge and answer, run count, ceiling, recorded cost and additional questions | `tests/ci/test_split_review.py::test_published_review_lists_coverage_carry_edges_answers_runs_and_cost` | `python -I scripts/split_review.py verdict` subprocess with fake `gh` | One posted review; body contains coverage per part, carried files, each edge id/question/answer, runs versus ceiling and summed recorded cost |
| Unanswered and cannot-tell checks are listed in the rendered review | `tests/ci/test_split_review.py::test_unresolved_checks_and_missing_answers_are_listed_in_the_review` | `split_review.combine`, `render_review` | Crossing checks show unanswered/cannot_tell status and unresolved checks name the edge and unknown file |
| The pull request head is rechecked before publication | `tests/ci/test_split_review.py::test_verdict_rechecks_the_pull_request_head_before_publication` | `python -I scripts/split_review.py verdict` subprocess with fake `gh` | No review posted and neutral output when the pull request head moved past the planned head |
| Reuse is invalidated when a required edge connects a carried file to a changed neighbor, and ownership is rebuilt | `tests/ci/test_split_review.py::test_carry_is_invalidated_when_a_required_edge_connects_a_changed_neighbor` | `python -I scripts/split_review.py plan --carry-from` on a synthetic git repository | Carried list drops the crossing file, parts own the changed and invalidated files separately, rebuilt manifest edges use real part owners |
| A promotion accepts only the newest split run whose plan, integration, verdict and approval gate jobs all succeeded | `tests/ci/test_split_review.py::test_both_the_verdict_and_the_gate_must_have_passed` | `split_review.accepted_run` | Missing, failed or skipped integration job rejects the run alongside verdict/gate cases |
| The current integration job result is required independently of the downloaded artifact, including same manifest/head with changed part findings | `tests/ci/test_split_review.py::test_verdict_requires_the_current_integration_job_to_have_succeeded`, `test_verdict_rejects_stale_integration_artifact_after_part_findings_change` | `python -I scripts/split_review.py verdict` subprocess with fake `gh` | Failure/skipped/cancelled/empty job result returns neutral with no review even with a clean artifact; stale artifact after findings change returns neutral with no review |
| Serialized integration files and Action payload stay within byte ceilings and echo the request digest | `tests/ci/test_split_review.py::test_integration_input_cli_writes_bounded_serialized_files_and_payload` | `python -I scripts/split_review.py integration-input` / `integration-payload` | Written schema/prompt byte lengths equal validated bounds and parse back; request digest is schema const; payload event carries PR number and prompt |
| The real integration staging shell writes standalone GITHUB_OUTPUT delimiters with valid schema and payload JSON | `tests/ci/test_split_review.py::test_workflow_staging_shell_emits_standalone_delimiters_and_valid_json` | Actual workflow staging step `run` shell through bash with synthetic plan/part artifacts | Exact heredoc header/delimiter lines, parsed schema/payload JSON, request digest const, PR event, sha256 listing and payload byte bound |
| The JSON-wrapped Action payload is bounded below 100000 bytes even when escaping inflates a shorter prompt | `tests/ci/test_split_review.py::test_integration_payload_bound_applies_after_json_wrapping` | `split_review.integration_payload` | Normal prepared prompt fits; escaped prompt within raw limit but over wrapped payload limit raises a payload-size error |
| Non-string malformed integration verdict values stay neutral without raising | `tests/ci/test_split_review.py::test_malformed_integration_verdict_types_stay_neutral` | `split_review.check_integration`, `combine` | List/dict/int/None verdict values record a malformed reason and neutral verdict |

## Amendments

- Review amendments: evidence is verified against a well-formed Action packet bound
  to the PR change id and reviewed head, with a neutral decision, no terminal
  verdict, no draft notes and a latest successful `set_output` call; a missing,
  stale, partial, contradictory or fallback result is neutral. The integration
  answer payload also echoes the PR change id, and the prompt and schema carry
  byte ceilings checked before any file is written. The Action payload is built
  as data so untrusted part text never enters a shell command. An offline test
  drives the real finalize path in Plan mode to prove `set_output` reaches
  `MainResult.result` with zero review posts and a matching packet.
- Second review amendments: the combined verdict requires the current integration
  job result to be `success` (missing/skipped/failed is neutral even with an older
  artifact and the same manifest/head), `accepted_run` includes the integration job
  among its required successful jobs, and the structured answer must echo the
  trusted `request_digest` instead of only relying on the stamped record. The CLI
  writes canonical serialized schema/prompt files whose actual byte sizes match the
  checked ceilings, and tests cover same manifest/head staleness after part findings
  change.
- Pre-push verification fix: the integration staging shell emits an explicit newline
  before each heredoc delimiter so compact single-line schema and payload JSON stay
  valid GITHUB_OUTPUT values; a regression executes the real workflow shell and
  parses the delimiters. The JSON-wrapped Action payload is capped at 100000 bytes
  after escaping, and malformed non-string integration verdict values are rejected
  as neutral instead of raising.

## Reconciliation

All integration-verdict and combine/publication tests now run as ordinary
passing tests; no expected-failure or skip markers remain for the plan.

## Reconciliation amendments

- The combine-dependent tests now assert that `combine` accepts the
  integration verdict before exercising their behavior, so they stay red until
  that implementation lands rather than passing through the old combiner.
- The shadow planning baseline job and pinned-Action-step counts include the new
  read-only manual `split-integration` job; the shadow-specific no-extra-call and
  no-extra-step assertions remain intact.
- The head-moved test now asserts only that no review is posted and the verdict
  output is `neutral`; the human-readable reason stays in the step log and
  summary, keeping the gate's exact two-line output contract unchanged.
