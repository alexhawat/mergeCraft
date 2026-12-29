# Threat model — enforced controls, network boundary, SSRF, and scans

This document binds the #362 security residue to executable tests. It is not
an independent security review.

## Independent security review

Commission an **independent security review** before the first stable
production release. The checks below are the in-tree regression surface; they
do not replace that review.

## Assets

- Reviewer credentials and BYOK provider keys in the Action environment
- Untrusted PR trees, tickets, and linked-repo content
- Public GitHub review comments and check-run output
- Published container images (`ghcr.io/alexhawat/mergecraft`)

## What is enforced, and where

Each control below names the function that enforces it and a test that fails if
the control stops holding. A name that appears here without a caller in the
product is not a control.

| Control | Enforced by | Test |
|---------|-------------|------|
| SSRF guard on external retrieval (loopback, IPv6 loopback, link-local / cloud metadata, private, shared address space `100.64.0.0/10`, reserved, non-global and multicast addresses, `file:`, odd IP forms; unresolvable names fail closed) | `mergecraft.security.egress:guard_external_url`, `mergecraft.security.egress:inspect_external_url` | `tests/security/test_cd_egress.py::test_ssrf_protections_block_link_local_and_metadata_urls` |
| Reviewer CLIs load no instructions, settings, hooks or skills from the reviewed tree: Claude Code runs with `--setting-sources user --strict-mcp-config`; Codex config sets `project_doc_max_bytes = 0`, `skills.include_instructions = false` and `model_instructions_file` and keeps `.codex/` in the untrusted project layer; OpenCode sets `OPENCODE_DISABLE_PROJECT_CONFIG=1` with an empty `OPENCODE_CONFIG_DIR`; a Codex CLI older than 0.174.0 is refused; `scripts/isolation_canary.py` runs the planted-file canary for all three | `mergecraft.agents.claude:_claude_isolation_flags`, `mergecraft.agents.codex:write_mcp_config`, `mergecraft.agents.codex:_version_refusal` | `tests/agents/test_reviewer_cli_isolation.py::test_claude_argv_switches_off_project_settings_and_extra_mcp`, `tests/agents/test_reviewer_cli_isolation.py::test_codex_config_disables_project_documents_and_project_skills`, `tests/agents/test_reviewer_cli_isolation.py::test_codex_older_cli_version_is_refused`, `tests/scripts/test_isolation_canary.py::test_clean_fake_run_exits_0_without_printing_a_key_or_raw_log` |
| Cursor Cloud is refused for pull-request runs on every trust tier, and whenever the pull-request binding or trust tier cannot be determined, before a cloud client is created. It starts from the base repository rather than the reviewed diff and cannot reach mergeCraft's tools. Cursor also refuses workflow and repository dispatch because neither establishes a trusted branch-only task with a fixed prompt and validated inputs. Caller flags cannot override this decision. The refusal records only `unverified_dispatch` | `mergecraft.agents.cursor:_pull_request_refusal` | `tests/agents/test_cursor_pull_request_refusal.py::test_cursor_refuses_bound_pull_request_on_every_tier`, `tests/agents/test_cursor_pull_request_refusal.py::test_cursor_refuses_a_dispatch_input_that_names_a_pull_request` |
| Analyzer downloads connect only to the addresses the SSRF check validated | `mergecraft.security.egress:pinned_http_transport` (used by `analyzers/provision.py`) | `tests/security/test_egress_pinned_failover.py::test_first_address_unreachable_falls_over_to_the_second` |
| Analyzer network isolation: an untrusted-tier analyzer that declares a network allowlist runs only when a filtered-egress backend can be set up; otherwise it does not run (a named skip, or an `unavailable` row) | `mergecraft.analyzers.sandbox:analyzer_egress_skip_reason`, `mergecraft.analyzers.sandbox:build_analyzer_sandbox_argv_for_run` | `tests/analyzers/test_analyzer_egress_policy.py` |
| Untrusted-tier analyzers run only inside a pid/net/mount namespace with the source read-only and capabilities dropped; on a root orchestrator the userspace egress bridge is refused, so allowlisted network analyzers (`osv-scanner`, `trivy`) do not run on untrusted PRs in the root Action container | `mergecraft.analyzers.sandbox:build_analyzer_sandbox_argv_for_run` | `tests/analyzers/test_sandbox.py::test_root_orchestrator_refuses_the_userspace_egress_bridge` |
| Untrusted-tier analyzers use only mergeCraft's managed binaries; nothing under the checkout is probed or executed | `mergecraft.analyzers.resolve:resolve_analyzer` | `tests/analyzers/test_untrusted_scanner_config.py::test_untrusted_resolution_never_probes_the_tree` |
| Untrusted-tier scanners take configuration only from bundled files or the base revision; a PR that changes a scanner config, ignore or plugin file produces a `scanner-config-changed` finding | `mergecraft.analyzers.execution:scanner_config_change_findings` | `tests/analyzers/test_untrusted_scanner_config.py::test_scanner_config_changes_become_findings` |
| Secrets are redacted from analyzer output before it becomes a finding, including CLI credential options (`curl -u`/`--user`/`--proxy-user` and bundled flags ending in `u`/`U`, password flags of every client whose name starts with `mysql`, `mariadb`, `mongo` or `redis-cli`, of every registry login (`docker`, `podman`, `buildah`, `skopeo`, `nerdctl`, `oc`, `oras`, `helm registry`, `crane auth`) and of `az login`, `sshpass` and `smbclient`, also inside a quoted script, a code span or a quoted argument list, piped `--password-stdin` logins, `Authorization: Basic` and `Authorization: Bearer` values of any shape, and `wget --password=`/`--http-password=`/`--proxy-password=`) and URL userinfo (`scheme://user:password@host` and lone user values, with `git` and `x-access-token` kept), even when a shell word joins quoted and unquoted pieces or carries backslash-escaped characters, and when a URL password contains quotes; ordinary options such as `mkdir -p`, `docker run -p`, `cp -p`, `ssh -p`, `psql -p` (a port), `git@host` and `mysql -p` stay readable | `mergecraft.analyzers.redact:redact_analyzer_output` (called from `analyzers/run.py`) | `tests/analyzers/test_redact_entropy.py`, `tests/analyzers/test_redact_cli_and_url_credentials.py`, `tests/analyzers/test_redact_command_options.py`, `tests/analyzers/test_redact_command_families.py` |
| Findings are redacted again before SARIF upload | `mergecraft.analyzers.sarif_upload:redact_findings_for_upload` | `tests/analyzers/test_sarif_upload.py` |
| The repo-native npm install uses mergeCraft's fixed registry, empty user/global config files in the run temp directory and an allow-listed environment (no runner tokens or `npm_config_*`); it runs in a scratch directory holding only `package.json` and the lockfile, then moves `node_modules` into the checkout, and skips installs whose package manifest or lockfile names a dependency source outside that registry | `mergecraft.analyzers.detect:_ensure_npm_dependencies` | `tests/analyzers/test_npm_install_environment.py` |
| Log lines pass the redactor; it keeps directory-only paths, container image references and bounded version strings as benign shapes | `mergecraft.analyzers.redact:install_loguru_redaction_filter` (installs `redact_log_message`) | `tests/analyzers/test_redact_directory_paths.py`, `tests/analyzers/test_redact_image_refs_and_versions.py` |
| A `credentialEnv` name cannot name a runner credential, a mergeCraft input or a non-secret passthrough | `mergecraft.config.settings:validate_credential_env` | `tests/config/test_credential_env_settings.py::test_runner_and_action_names_are_refused` |
| A variable named by `credentialEnv` never reaches a model CLI, the trusted setup script, or any child built through `filter_env`/`build_agent_env`; only the active position's provider variable carries a key, for that attempt | `mergecraft.utils.secrets:filter_env`, `mergecraft.utils.secrets:bound_credential_env_scope` and `mergecraft.utils.secrets:env_without_bound_credential_names` (with `mergecraft.agents.resolution.credentials:slot_credential`) | `tests/security/test_slot_credential_hygiene.py::test_bound_variable_name_is_absent_from_child_environments_even_when_allowlisted` |

### Log redaction exemptions

`redact_log_message` keeps three shapes verbatim so a CI log stays diagnosable,
and the same three survive everywhere `redact_secrets` runs (analyzer output
that becomes a finding, SARIF upload, fingerprints), in addition to the benign
tokens it already kept (identifiers, filenames, timestamps, links, hex digests,
metadata assignments):

- a **path** whose segments are all bounded ordinary words — a directory-only
  path, an absolute path, or the value side of `name=/path`, with one leading
  dot per segment allowed and, where the shape carries one, a dotted numeric
  tail such as `python3.12`;
- a **container image reference** whose host labels and path segments pass that
  same per-segment test and whose tag is a version or one bounded ordinary
  word; a `sha256:` digest is kept as public content;
- a **version string** of at most 48 characters whose pre-release and build
  identifiers are each at most 16 characters.

Each exemption is a positive match on a benign shape, segment by segment.
Anything that does not satisfy every condition of a shape keeps the entropy
rule, so a credential pasted into a path segment, an image tag or a version's
build part is still redacted.

## Local editor (experimental `mergecraft friend`)

The experimental `mergecraft friend` is a local, single-user page. The controls below hold for
every request; the test column names the test that fails if a control stops
holding.

| Threat | Control | Where | Test |
|--------|---------|-------|------|
| Another machine reaches the server | Bind address is the literal `127.0.0.1`; there is no `--host` | `mergecraft.cli.friend_cmd:run` | `tests/cli/test_friend_cmd.py::test_binds_loopback_only`, `::test_friend_help_has_no_host_option` |
| A web page the user visits calls the API | `/api/` requires the per-start bearer token, compared with `secrets.compare_digest`; an `Origin` that is not the server's own is refused; no `Access-Control-*` header is ever sent | `mergecraft.friend.guard:FriendGuard` | `tests/friend/test_guard.py::test_api_without_token_is_401`, `::test_foreign_origin_is_refused`, `::test_preflight_gets_no_cors_headers` |
| DNS rebinding | `Host` must be `127.0.0.1:<port>` or `localhost:<port>` | `mergecraft.friend.guard:FriendGuard` | `tests/friend/test_guard.py::test_foreign_host_is_refused`, `::test_wrong_port_in_host_is_refused` |
| Another local user reads the token | The token is made with `secrets.token_urlsafe(32)`, lives in memory, and is printed once to the starting terminal; it is not in a file, an environment variable or the process arguments | `mergecraft.cli.friend_cmd:run` | `tests/cli/test_friend_cmd.py::test_token_is_not_in_environment_or_argv` |
| The my-ci agent token is inherited by `gh` or a review child, or reaches a log, an answer or a file | The token is read once from `MERGECRAFT_MY_CI_TOKEN` or a no-echo prompt, held as a `SecretStr`, removed from the process environment before serving, and leaves only as the `Authorization` header to the one origin given at start; no log, body, answer or child environment carries it | `mergecraft.cli.friend_cmd:_my_ci_token`, `mergecraft.friend.hosted.client:MyCiClient._headers` | `tests/friend/test_my_ci_token_hygiene.py::test_token_is_in_no_log_record`, `::test_child_environments_lack_the_token`, `::test_token_is_only_in_the_authorization_header_to_the_configured_origin` |
| Text that arrives from my-ci is trusted or runs | Every answer is bounded and validated against the contract models (unknown keys refused, no field holds a secret value) and drawn as text; the address is the one given at start, never one from a request | `mergecraft.friend.hosted.client:MyCiClient`, `mergecraft.friend.api.my_ci` | `tests/friend/test_my_ci_client.py::test_an_unknown_key_is_bad_answer`, `tests/friend/test_my_ci_routes.py::test_no_answer_has_a_field_for_a_secret_value` |
| A repository's text runs script in the page | `textContent` only; a `default-src 'self'` policy; no inline script or style; no external URL | `mergecraft.friend.server`, `mergecraft/friend/static/` | `tests/friend/test_static_page.py::test_no_html_injection_sinks`, `::test_no_inline_script_or_style`, `::test_index_references_only_relative_urls` |
| Request bodies are logged or oversized | A JSON-only body of at most 1 MiB; `access_log=False`; the guard never logs a body | `mergecraft.friend.guard:FriendGuard`, `mergecraft.cli.friend_cmd:run` | `tests/friend/test_guard.py::test_body_must_be_json`, `::test_body_over_limit_is_413` |
| The page is tricked into writing an arbitrary path | Workspaces are ids the server issued, resolved to a root the server chose; a request path or file key is ignored | `mergecraft.friend.workspaces:local_workspace`, `mergecraft.friend.document:save` | `tests/friend/test_pipeline_routes.py::test_config_path_cannot_be_chosen_by_the_caller` |
| A child process outlives the server, fills a pipe or leaks a secret into the page | A run is the real `mergecraft review` with a fixed argv list, its own process group, stdin closed, one run at a time, time limits, SIGTERM then SIGKILL, and a shutdown hook; the pipes are drained while it runs and every line is redacted before it is stored or sent | `mergecraft.friend.runs:RunManager`, `mergecraft.friend.api.runs` | `tests/friend/test_run_lifecycle.py::test_server_shutdown_ends_an_active_run`, `::test_grandchild_is_ended_with_the_group`, `tests/friend/test_run_redaction.py::test_secret_shaped_line_is_stored_and_streamed_redacted` |
| A stale page overwrites a newer edit | The save re-reads both files and compares their SHA-256 with the hashes the page was given; a mismatch is `409` and nothing is written | `mergecraft.friend.document:save` | `tests/friend/test_pipeline_routes.py::test_put_with_stale_hash_is_409_and_writes_nothing` |
| Text fetched from GitHub runs or is trusted | A remote workspace is a temporary directory the server created; the configuration is parsed with the unique-key safe loader, checked like any other document, and nothing fetched is imported, executed or used as a path; the workflow text is held as data until a save | `mergecraft.friend.workspaces:open_remote_workspace`, `mergecraft.friend.document:check` | `tests/friend/test_remote_workspace.py::test_a_yaml_tag_is_reported_and_nothing_is_executed`, `::test_open_returns_a_remote_workspace_with_the_document` |
| A save writes somewhere other than the target the person chose | Every save names one registered target; the repository is one the server resolved, the GitHub targets require push access on a repository that is not archived, the clone target writes only a clone of the same repository after comparing both files byte for byte, and a stale GitHub file refuses the save before anything is created | `mergecraft.friend.targets:TARGETS`, `mergecraft.friend.api.save:save_workspace` | `tests/friend/test_targets.py::test_github_targets_need_push_access`, `tests/friend/test_save_routes.py::test_stale_file_is_409_and_creates_nothing`, `::test_clone_that_differs_is_409` |
| A pasted provider key is stored, echoed or logged by the editor | The key lives only in the request model as a `SecretStr`; the one route that accepts it hands it to `gh secret set` on stdin or to the `.env` writer and writes nothing else, logs nothing and returns names only; the field is cleared before the request | `mergecraft.friend.api.credentials:put_credential`, `mergecraft.cli.auth_cmd:set_gh_secret` | `tests/friend/test_secret_hygiene.py::test_the_value_is_in_no_response_body`, `::test_the_value_is_in_no_log_record`, `::test_the_value_is_only_in_subprocess_input`, `::test_no_file_written_by_the_editor_holds_the_value` |
| A commented configuration is rewritten | The save goes through `save_config_dict`, which keeps comments outside the changed top-level keys and refuses to rewrite `trust` in a commented file; the preview runs the same writer on a copy | `mergecraft.friend.document:preview`, `mergecraft.friend.document:save` | `tests/friend/test_document_check.py::test_trust_change_on_commented_file_is_an_error`, `tests/friend/test_pipeline_routes.py::test_put_changes_one_key_and_keeps_every_other_line` |

## Hosted editor (experimental `mergecraft friend --hosted`)

The experimental `mergecraft friend --hosted` serves one Unix socket for a host such as my-ci,
which frames the same editor page in a sandboxed frame. The process holds no
repository, no credential and no state between requests; my-ci owns identity,
the repository and every write.

| Threat | Control | Where | Test |
|--------|---------|-------|------|
| Anything on the network reaches the service | No TCP listener at all: uvicorn is given `uds=` and neither `host` nor `port` | `mergecraft.cli.friend_cmd:_run_hosted` | `tests/cli/test_friend_hosted_cmd.py::test_hosted_gives_uvicorn_uds_and_neither_host_nor_port`, `tests/friend/hosted/test_hosted_startup.py::test_hosted_process_serves_the_socket_and_stops_cleanly` |
| Another container sharing the socket's volume calls the API | Every `/api/` request needs the bearer token the process wrote to `--token-file`, compared with `secrets.compare_digest`; the file is `0640` and the socket `0660` | `mergecraft.friend.hosted.guard:HostedGuard`, `mergecraft.cli.friend_cmd:_write_token` | `tests/friend/hosted/test_hosted_app.py::test_api_without_token_is_401`, `tests/friend/hosted/test_hosted_guard.py::test_token_compared_exactly` |
| A page from another origin is framed | One `--frame-ancestor` origin is parsed strictly and is the only `frame-ancestors` value and the only `HOST_ORIGIN` module value | `mergecraft.friend.hosted.server:parse_frame_ancestor`, `:host_origin_module`; `mergecraft.friend.hosted.guard:security_policy` | `tests/cli/test_friend_hosted_cmd.py::test_frame_ancestor_refuses_path_wildcard_list_and_injection`, `tests/friend/hosted/test_hosted_app.py::test_policy_names_exactly_the_one_origin` |
| A static module is fetched from another origin | Static responses carry `Access-Control-Allow-Origin: *` and no other CORS header; API responses carry none | `mergecraft.friend.hosted.guard:HostedGuard` | `tests/friend/hosted/test_hosted_app.py::test_static_has_allow_origin_star_and_no_other_cors_header`, `::test_api_has_no_cors_header` |
| A repository's text or my-ci's messages run script or escape into a header | Base config text is parsed with the unique-key safe loader and bounded (512 KiB, YAML depth); my-ci's names, messages, pull request titles, authors, labels and skip reasons are validated by the contract models, bounded, and rendered as text; no route writes a header from request text | `mergecraft.friend.hosted.api`, `mergecraft.friend.hosted.models`, `mergecraft.friend.hosted.plan`, `src/mergecraft/friend/static/pages/hosted-save.js` | `tests/friend/hosted/test_compute_check.py::test_unreadable_text_is_one_document_error`, `tests/friend/hosted/test_contract_models.py::test_effective_refuses_a_document_outside_its_bounds`, `tests/friend/test_js_modules.py::test_hosted_save_under_node` |
| A compute call reaches a repository, a subprocess, a socket or a credential | Every route works in a per-request temporary directory with `document.check`, `save_config_dict` and the layout functions; no subprocess, connection or credential read; `catalog` answers from the model aliases and the templates shipped in the wheel, and `plan` reads only the effective config it is sent; a test instruments all three and watches the temporary root | `mergecraft.friend.hosted.api`, `mergecraft.friend.hosted.plan` | `tests/friend/hosted/test_compute_purity.py::test_every_compute_case_leaves_no_file_and_starts_nothing`, `::test_the_my_ci_settings_are_read_without_the_environment`, `::test_the_new_routes_need_the_token_and_the_body_limit` |
| One call occupies the service forever | Each `POST` runs in a worker thread under a 5 s deadline and answers `504 compute-timeout`; a config text over 512 KiB is refused before parsing | `mergecraft.friend.hosted.api:_in_worker` | `tests/friend/hosted/test_compute_purity.py::test_a_handler_past_the_deadline_is_504` |
| A crafted request body is half-understood | Every contract model forbids unknown keys; a bad body is `422 bad-request` naming the first location and never echoing the value | `mergecraft.friend.hosted.models`, `mergecraft.friend.hosted.server:validation_error` | `tests/friend/hosted/test_contract_models.py::test_every_model_forbids_unknown_keys`, `::test_unknown_route_body_key_is_bad_request_without_echoing_the_value` |
| A stale socket or token file outlives the process | The socket and token file are removed when uvicorn stops; `SIGTERM` exits `0` | `mergecraft.friend.hosted.server:create_hosted_app`, `mergecraft.cli.friend_cmd:_stop_on_signal` | `tests/friend/hosted/test_hosted_startup.py::test_hosted_process_serves_the_socket_and_stops_cleanly` |
| Hosted mode weakens the laptop editor | The two apps are separate: `create_hosted_app` mounts no loopback route and `create_friend_app` mounts no hosted route; the laptop bind address, guard and headers are pinned | `mergecraft.friend.server`, `mergecraft.friend.hosted.server` | `tests/friend/test_laptop_unchanged.py::test_laptop_route_table_is_the_recorded_one`, `::test_laptop_app_has_no_hosted_route`, `::test_laptop_guard_still_checks_host_origin_and_token` |
| A framed page talks to anything but its host, or to a host the server did not generate | The page posts only through `bridge.js`, only to `window.parent`, only at the origin `hosted.js` imports from the generated `host-origin.js`, and never to `"*"`; no other static file names `postMessage` | `src/mergecraft/friend/static/bridge.js`, `hosted.js` | `tests/friend/test_hosted_page.py::test_only_the_bridge_posts_messages_and_never_to_star`, `tests/friend/test_js_modules.py::test_bridge_module_under_node` |
| A message from another window, another origin or the wrong shape changes the page | The bridge compares `event.source` and `event.origin` before reading `event.data`, accepts only a pending id in the exact reply shape, drops a second reply, and drops a late one; every reply — including the plan, the catalog, the preview and the try — is checked again by shape in `hosted-model.js` and drawn as text | `src/mergecraft/friend/static/bridge.js`, `hosted-model.js`, `preview.js`, `my-ci.js`, `pages/hosted-pipeline.js`, `pages/hosted-save.js` | `tests/friend/test_js_modules.py::test_bridge_module_under_node`, `::test_hosted_model_under_node`, `::test_hosted_model_v2_under_node`, `::test_preview_module_under_node`, `::test_hosted_start_under_node`, `::test_my_ci_panel_under_node`, `::test_hosted_save_under_node` |
| The page makes a network request of its own, or reads storage it should not | No module `hosted.js` imports names `fetch`, `XMLHttpRequest`, `WebSocket`, `EventSource` or `sendBeacon`, or uses `localStorage`, `sessionStorage`, `document.cookie`, `window.top` or `.opener`; only the laptop transport names `fetch`, and the preview logic is a pure module only the hosted page imports | `src/mergecraft/friend/static/` | `tests/friend/test_hosted_page.py::test_no_module_names_a_network_api`, `::test_hosted_import_closure_excludes_the_laptop_only_modules`, `::test_hosted_closure_uses_no_storage_cookie_top_or_opener`, `::test_the_preview_module_is_pure_and_only_the_hosted_page_reaches_it` |
| A key value reaches the page | The page never holds or sends a value: it lists my-ci's secret names, and `set-key` carries only the name; the host collects the value | `src/mergecraft/friend/static/pages/hosted-save.js`, `my-ci.js` | `tests/friend/test_js_modules.py::test_hosted_save_under_node` (every outgoing message searched for the typed marker) |
| The editor connects to a non-https or non-loopback my-ci address, or one carrying credentials, a query, fragment or path | `--my-ci` accepts only `https://host[:port]` or `http://<loopback host>[:port]` (`127.0.0.1`, `::1` or `localhost`) with no user, password, query, fragment or path; any other value exits 2 without echoing it | `mergecraft.cli.friend_cmd:_parse_my_ci` | `tests/cli/test_friend_my_ci_cmd.py::test_https_address_is_accepted`, `::test_http_on_loopback_is_accepted`, `::test_every_other_address_is_refused_with_exit_2`, `::test_the_refusal_does_not_echo_the_value` |
| Hosted mode opens a laptop connection or accepts a my-ci address | `--hosted` refuses `--my-ci` and every other laptop-only option with exit 2 before serving | `mergecraft.cli.friend_cmd:_run_hosted` | `tests/cli/test_friend_my_ci_cmd.py::test_my_ci_with_hosted_is_refused`, `tests/cli/test_friend_hosted_cmd.py::test_hosted_refuses_port_cwd_repos_dir_and_library_dir` |
| The outbound my-ci client follows a redirect, honours proxy variables, reads an oversized answer or waits without a bound | `MyCiClient` builds its httpx client with `follow_redirects=False`, `trust_env=False` and `timeout=TIMEOUT_SECONDS` (10 seconds); a 3xx answer is `bad-answer` and never followed, proxy variables are ignored, an answer over `MAX_ANSWER_BYTES` (2 MiB) is `bad-answer`, and a transport error or timeout is `unreachable` without chaining the request or echoing the token | `mergecraft.friend.hosted.client:MyCiClient`, `mergecraft.friend.hosted.client:_map_error` | `tests/friend/test_my_ci_client.py::test_a_redirect_is_not_followed_and_the_token_stays_home`, `::test_an_oversize_answer_is_bad_answer`, `::test_proxy_variables_and_redirects_are_off`, `::test_the_client_bounds_each_call_with_the_ten_second_timeout`, `::test_a_timed_out_answer_is_unreachable_and_does_not_leak_the_token`, `::test_a_transport_error_is_unreachable_and_is_not_chained` |
| The hosted bearer token lives anywhere but `--token-file` and the process's memory | A fresh token is written to `--token-file` with mode `0640` through an exclusive no-follow temporary, held only in memory by the hosted settings, never printed, placed in argv or the environment, and removed with the socket when the process stops | `mergecraft.cli.friend_cmd:_write_token`, `mergecraft.friend.hosted.server:create_hosted_app` | `tests/cli/test_friend_hosted_cmd.py::test_token_file_is_fresh_0640_and_replaces_old_content`, `::test_token_is_not_printed_or_in_argv_or_environment`, `tests/friend/hosted/test_hosted_startup.py::test_hosted_process_serves_the_socket_and_stops_cleanly` |
| A hosted request is accepted without the bearer token, is not JSON or is oversized | `HostedGuard` requires the bearer token compared with `secrets.compare_digest` for every `/api/` request, requires `application/json` for a request body (415 otherwise), and caps the body at 1 MiB (413) | `mergecraft.friend.hosted.guard:HostedGuard` | `tests/friend/hosted/test_hosted_app.py::test_api_without_token_is_401`, `::test_body_must_be_json_415`, `::test_body_over_one_mebibyte_is_413`, `tests/friend/hosted/test_hosted_guard.py::test_token_compared_exactly` |

## Network egress

mergeCraft does not filter outbound traffic from the review agent: the agent
process uses the runner's network, and a compromised agent can still reach the
internet ([SECURITY.md](../SECURITY.md)). Egress is constrained in two places
only: analyzer subprocesses (the analyzer row above; see
[`docs/ANALYZERS.md`](ANALYZERS.md) for the backends and their limits) and
mergeCraft's own external retrieval (the SSRF rows above).

`mergecraft.security.egress.allow_egress` and its default host list exist as a
helper, but no product code path calls it; it is not an enforced control.

## Analyzer execution

Analyzers run over the pull request tree in one of two tiers, chosen from the
event (`mergecraft.analyzers.sandbox` and `mergecraft.analyzers.run`):

- **Untrusted** (fork heads, `pull_request_target`): sandboxed as described in
  the controls table. If the runner cannot provide the isolation, the analyzer
  does not run and the report says so. Analyzers that declare a network
  allowlist need a filtered-egress backend; in the root Action container the
  only available backend is refused, so they do not run there.
- **Trusted** (`workflow_dispatch`, same-repo `pull_request`): analyzers run in
  the orchestrator's trust domain, without a namespace, network isolation or
  resource limits (on a root orchestrator the payload still drops to the agent
  user with capabilities cleared), and may execute repo-authored tool
  configuration. This tier is not a sandbox; it relies on the head being
  trusted. Namespace wrapping applies to a trusted run only when a
  filtered-egress session is in use.

Egress filtering is by resolved IP address, so DNS names that share an address
with an allowed host are also reachable. See
[`docs/ANALYZERS.md`](ANALYZERS.md) for the backends.

## SSRF on external retrieval

`guard_external_url` refuses loopback, IPv6 localhost, link-local / cloud
metadata (`169.254.169.254`), private, shared address space `100.64.0.0/10`,
reserved, non-global and multicast addresses, and `file:` URLs before any fetch. It is called by
`utils/source_resolve.py` and `mcp/upload.py`. `analyzers/provision.py` and
`security/broker.py` use `inspect_external_url` and `pinned_http_transport` to
validate destinations and pin connections to the validated addresses. The
broker's `_upstream_client` explicitly permits loopback upstreams for test
fixtures; those connections bypass the SSRF guard (listed under
[Known gaps](#known-gaps)). Tests live in
`tests/security/test_cd_egress.py` (`test_ssrf_protections_block_link_local_and_metadata_urls`).

## Vulnerability scanning

`dependency_vulnerability_gate` and `container_image_vulnerability_gate` in
`mergecraft.security.egress` return a fixed "not run" report. They are named
placeholders, not gates, and nothing in the product calls them. The scans that
run are:

| Scan | Where |
|------|-------|
| Bandit (medium and above) and `pip-audit` against OSV | `make security`, run by the `security` job in `.github/workflows/ci.yml` (on pull requests the live-advisory audit runs only when the diff changes a dependency input) |
| SBOM and Trivy HIGH/CRITICAL on built images | blocking: the `sbom-scan` job in `.github/workflows/ci-cd.yml` for every ref that can publish, and the nightly `.github/workflows/image-security.yml` schedule — see [`docs/supply-chain.md`](supply-chain.md) |

On a pull request or branch push, `ci.yml`'s `image-scan-slim` and
`image-scan-analyzers` still run Trivy and fail their own check on an unwaived
HIGH or CRITICAL finding, but they are standalone non-required checks: the
required `Verify (static + build …)` gate does not need them, so a CVE
published in Trivy's live database does not turn an unrelated change red. The
blocking image gates remain the release pipeline's `sbom-scan` and the nightly
`image-security.yml` run.

## Public comments

`mergecraft.analyzers.redact.redact_secrets` is applied at specific seams: analyzer
output and findings (`analyzers/run.py`, `analyzers/parse.py`), SARIF upload,
trace events, and reviewer `git` tool errors (`mcp/git.py`). Publication is not
centralized behind one redaction call, so the table above lists only the seams
that are tested. `test_public_comments_never_include_secret_material` in
`tests/security/test_cd_egress.py` exercises the redactor itself, not a
publication path.

## Git MCP containment (plan 13 W2)

The reviewer `git` tool refuses invocations that would reach credential material,
a path outside the checkout, or a program. Every option value is resolved to the
subcommand's option — separate, `=`, attached to a short letter, bundled behind
other flags, or written as an unambiguous abbreviation — before any check reads
it; an option the subcommand's table does not know is refused; and the tool runs
the spelling it checked.

| Control | What it blocks | Test surface |
|---------|----------------|--------------|
| `--no-index` | Diffs outside any repository — positional confinement cannot apply | `tests/security/` + `tests/mcp/test_reviewer_resilience_containment.py` |
| Positional path confinement | Operands resolving outside workspace roots | Same |
| Credential deny-list | `.git/config`, `.git/credentials`, askpass tree — regardless of confinement | Same |
| Option values in every form | A value given separately, with `=`, attached to a short letter, bundled behind other short flags or abbreviated, reaching a path outside the checkout or a credential store | `tests/mcp/test_git_option_forms.py` |
| Unknown and ambiguous options | An option the subcommand's table does not know, forwarded unexamined | Same |
| `config` write flags | Any mutating `git config` on the reviewer surface | `tests/mcp/test_reviewer_resilience_ergonomics.py` |
| Credential `config --get` keys | `credential.*`, `url.*` lookups | Same |
| Redacted failure text | Raw stderr/stdout in tool errors passes `redact_secrets` | `mcp/git.py` |

Ergonomics (W3) added `show-ref`, `for-each-ref`, `ls-remote`, and read-only
`config` lookups so agents do not reach for `--no-index` on `.git/config`.

## Known gaps

These are not controls. They are the holes the controls above leave open,
recorded so the enforced set is not mistaken for a complete boundary.

| Gap | Impact | Probe address |
|---|---|---|
| Egress filtering is by resolved IP address, so a DNS name that shares an address with an allowed host is also reachable | A service behind an address shared with an allowlisted host can be fetched | `140.82.112.3` |

- **The broker's loopback exception.** `security/broker.py`'s `_upstream_client`
  permits loopback upstreams for test fixtures; those connections bypass the
  SSRF guard.

NAT64-mapped loopback (`64:ff9b::7f00:1`) and IPv4-mapped loopback
(`::ffff:127.0.0.1`) are refused by the same address check; neither is a gap.

## Operator trust knob (plan 13 W9)

<span id="operator-trust-knob"></span>

The `trust.selfReview` knob adjusts **execution trust** for same-repo
`pull_request_target` runs. It does **not** silently grant approval authority:

- **Default `off`** — byte-identical to pre-knob behaviour; `derive_trust_tier()`
  still returns untrusted for `pull_request_target` on the authority axis.
- **`analyzers`** — trusted-tier analyzers only; authority trust stays untrusted;
  the agent cannot post APPROVE.
- **`full`** — explicit operator opt-out of the authority/execution
  separation from PR #200; requires CLI confirmation and run-start warning;
  documented as exceptional. Only here can the agent post a formal APPROVE, and
  only when `prApproveEnabled` is also true.
- **Fork PRs** — both axes stay untrusted at every level.
- **Base snapshot** — policy is read from the default-branch config snapshot
  at run start; a PR-head edit to `.mergecraft/config.yaml` cannot raise its own
  tier during that run.

Read more: [`docs/trust-policy.md`](trust-policy.md).

## Executable tests

Security invariants for this threat model run on every PR via
`tests/security/test_cd_egress.py` (plus the existing `tests/security/`
containment, clone-hardening, credential, and trust-ordering suites).
