#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Run the Action image against a fixture event + D6 fake provider CLI (W11.1).
#
# Usage:
#   docker/e2e/run_action_e2e.sh <image> <event_name>
#     event_name: pull_request | pull_request_target
#
# Expects mock GitHub API already listening; set:
#   E2E_GITHUB_API_URL   (default http://host.docker.internal:8765)
#   E2E_GITHUB_CONTROL_URL (optional host-side URL; Docker host maps to loopback)
#   E2E_CHECK_RUNS_DIR   (host path; default docker/e2e/fixtures/check-runs/<event>)
#   E2E_WORK_DIR         (scratch dir for GITHUB_OUTPUT / workspace copy)
#   E2E_PROVIDER_MODE    (approve [default] | no-submission | request-changes | crash | malformed | plan-approve)
#
# Local Linux runs retain root-owned fixture/output files in E2E_WORK_DIR for
# debugging (the controller must own the local Git origin). After inspection,
# restore ownership with `sudo chown -R "$(id -u):$(id -g)" <printed-work-dir>`
# before deleting the scratch directory. Docker Desktop may map ownership for you.
set -euo pipefail

IMAGE="${1:?image tag required}"
EVENT_NAME="${2:?event name required (pull_request|pull_request_target)}"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
E2E_DIR="${ROOT}/docker/e2e"
API_URL="${E2E_GITHUB_API_URL:-http://host.docker.internal:8765}"
WORK_DIR="${E2E_WORK_DIR:-$(mktemp -d "${TMPDIR:-/tmp}/mergecraft-e2e.XXXXXX")}"
CHECK_RUNS_DIR="${E2E_CHECK_RUNS_DIR:-${E2E_DIR}/fixtures/check-runs/live}"
PROVIDER_MODE="${E2E_PROVIDER_MODE:-approve}"
SHIM_DIR="${WORK_DIR}/fake-provider-cli"
echo "» E2E artifacts retained in: ${WORK_DIR}"

# The local origin invokes git-upload-pack inside the Action container. Create
# its .git directory as that container's controller user; a runner-owned .git
# fails Git's ownership check even when the worktree itself is safe.directory.
# Keep the production ownership checks intact instead of adding a trust bypass.
docker run --rm --user 0:0 \
  --entrypoint /opt/mergecraft/.venv/bin/python \
  -v "${WORK_DIR}:/e2e-work" \
  -v "${E2E_DIR}:/e2e-fixtures:ro" \
  "${IMAGE}" /e2e-fixtures/prepare_fixture.py \
  --work-dir /e2e-work --event "${EVENT_NAME}"
python3 - "${WORK_DIR}/github/event.json" "${E2E_GITHUB_CONTROL_URL:-${API_URL}}" <<'PYCONFIG'
import json
import sys
from urllib.request import Request, urlopen
from urllib.parse import urlsplit
from pathlib import Path
url = urlsplit(sys.argv[2])
# host.docker.internal is installed inside the container, not the Linux runner.
if url.hostname == "host.docker.internal":
    url = url._replace(netloc="127.0.0.1" + (f":{url.port}" if url.port else ""))
request = Request(url.geturl() + "/_e2e/fixture", data=Path(sys.argv[1]).read_bytes(),
                  headers={"Content-Type": "application/json"}, method="POST")
with urlopen(request, timeout=10) as response:
    assert json.load(response)["configured"]
PYCONFIG
HEAD_SHA="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pull_request"]["head"]["sha"])' "${WORK_DIR}/github/event.json")"
OUTPUT_SCHEMA="$(python3 -c 'import sys,json; sys.path.insert(0,sys.argv[1]); from fake_provider import OUTPUT_SCHEMA; print(json.dumps(OUTPUT_SCHEMA))' "${E2E_DIR}/fake-provider-cli")"

# Fake CLI shims must win over the image's real agent CLIs. Copy them so the
# selected mode travels in a file beside the shim, never in the repository tree.
rm -rf "${SHIM_DIR}"
cp -R "${E2E_DIR}/fake-provider-cli" "${SHIM_DIR}"
printf '%s\n' "${PROVIDER_MODE}" > "${SHIM_DIR}/mode"
chmod +x "${SHIM_DIR}/claude" "${SHIM_DIR}/codex"

echo "» E2E: image=${IMAGE} event=${EVENT_NAME} api=${API_URL}"
set +e
ACTION_EXIT=0
docker run --rm \
  --add-host=host.docker.internal:host-gateway \
  -v "${WORK_DIR}/workspace:/github/workspace" \
  -v "${WORK_DIR}/runner-temp:/github/runner-temp" \
  -v "${WORK_DIR}/github:/github/file_commands" \
  -v "${SHIM_DIR}:/opt/e2e-shim:ro" \
  -v "${E2E_DIR}/fixtures/events:/opt/e2e-events:ro" \
  -e PATH="/opt/e2e-shim:/opt/mergecraft/.venv/bin:/usr/local/bin:/usr/bin:/bin" \
  -e GITHUB_ACTIONS=true \
  -e CI=true \
  -e GITHUB_WORKSPACE=/github/workspace \
  -e GITHUB_EVENT_PATH=/github/file_commands/event.json \
  -e GITHUB_EVENT_NAME="${EVENT_NAME}" \
  -e GITHUB_REPOSITORY=acme/demo \
  -e GITHUB_API_URL="${API_URL}" \
  -e GITHUB_OUTPUT=/github/file_commands/output \
  -e GITHUB_STATE=/github/file_commands/state \
  -e RUNNER_TEMP=/github/runner-temp \
  -e MERGECRAFT_TEMP_PARENT=/github/runner-temp \
  -e INPUT_PROMPT="E2E fixture review — summarise the PR" \
  -e INPUT_TOKEN=ghs_e2e_fake_token \
  -e INPUT_STATUS_CHECKS=enabled \
  -e INPUT_SHELL=restricted \
  -e INPUT_PUSH=restricted \
  -e INPUT_ANALYZERS=auto \
  -e INPUT_OUTPUT_SCHEMA="${OUTPUT_SCHEMA}" \
  -e MERGECRAFT_RUN_TIMEOUT_S=180 \
  -e INPUT_MODEL=anthropic/claude-sonnet \
  -e INPUT_MODEL_PIN=enabled \
  -e ANTHROPIC_API_KEY=sk-e2e-fake-anthropic-key \
  "${IMAGE}" \
  gha || ACTION_EXIT=$?
set -e

# Fork-head pull_request_target + provider credentials must refuse before review
# (lane B D2b). The fixture event is an external fork; credentials stay in env
# so the gate is exercised. mergecraft gha exits 30 (configuration_error).
REQUIRE_CHECK_RUNS_ARG=()
MODE_ASSERTION_ARG=()
if [[ "${EVENT_NAME}" == "pull_request_target" ]]; then
  EXPECT_OUTCOME="configuration_error"
  if [[ "${ACTION_EXIT}" -ne 30 ]]; then
    echo "FAIL: fork pull_request_target expected exit 30 (configuration_error), got ${ACTION_EXIT}" >&2
    exit 1
  fi
else
  EXPECT_OUTCOME="$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from assert_e2e_outputs import expected_outcome_for_mode; print(expected_outcome_for_mode(sys.argv[2]))' "${E2E_DIR}" "${PROVIDER_MODE}")"
  EXPECTED_EXIT=30
  if [[ "${EXPECT_OUTCOME}" == "passed" ]]; then
    EXPECTED_EXIT=0
  fi
  if [[ "${ACTION_EXIT}" -ne "${EXPECTED_EXIT}" ]]; then
    echo "FAIL: provider mode ${PROVIDER_MODE} expects outcome ${EXPECT_OUTCOME} (exit ${EXPECTED_EXIT}), got ${ACTION_EXIT}" >&2
    exit 1
  fi
  if [[ "${PROVIDER_MODE}" == "approve" ]]; then
    REQUIRE_CHECK_RUNS_ARG=(--require-check-runs)
  else
    MODE_ASSERTION_ARG=(--provider-mode "${PROVIDER_MODE}")
  fi
fi

python3 "${E2E_DIR}/assert_e2e_outputs.py" \
  --github-output "${WORK_DIR}/github/output" \
  --check-runs-dir "${CHECK_RUNS_DIR}" \
  --expect-outcome "${EXPECT_OUTCOME}" \
  --expected-head-sha "${HEAD_SHA}" \
  ${REQUIRE_CHECK_RUNS_ARG[@]+"${REQUIRE_CHECK_RUNS_ARG[@]}"} \
  ${MODE_ASSERTION_ARG[@]+"${MODE_ASSERTION_ARG[@]}"}

echo "» E2E OK: ${EVENT_NAME} (provider mode: ${PROVIDER_MODE})"
