#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Run lane-A privilege identity + trust-ordering suites inside the action image (AP6 / D14b).
# Host macOS lacks setpriv; root-container behaviour is verified here, not on the host.
set -euo pipefail

IMAGE="${1:?image tag required}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

echo "» in-image privilege suite (root): ${IMAGE}"
docker run --rm \
  -v "${ROOT}:/workspace:ro" \
  -w /workspace \
  --entrypoint /bin/bash \
  "${IMAGE}" \
  -lc '
set -euo pipefail
# The test runner pins come from the mounted pyproject.toml dev extra, so the
# image runs the same pytest as unit CI with no second copy of the version.
TEST_RUNNER="$(/opt/mergecraft/.venv/bin/python docker/e2e/project_test_runner_pins.py pyproject.toml)"
read -r -a TEST_RUNNER_PINS <<<"${TEST_RUNNER}"
uv pip install --python /opt/mergecraft/.venv/bin/python "${TEST_RUNNER_PINS[@]}"
export PYTHONPATH=/workspace
export PYTEST_ADDOPTS="-p no:cacheprovider"
PYTEST=(/opt/mergecraft/.venv/bin/python -m pytest)
STABLE_TESTS=(
  tests/prep/test_prep_fail_closed.py
  tests/security/test_trust_ordering.py
  tests/security/test_trust_ordering_attacks.py
  # The only root lane the symlink-target chown test has.
  tests/utils/test_privilege_chown.py
  # HS4 — no credential path in the image is readable by the agent user; the
  # in-image readability class only runs as root inside this container.
  tests/security/test_agent_readable_secrets.py
)
# AP1.5 RED markers remain until test-creator reconciles — --runxfail avoids XPASS ratchet.
PRIVILEGE_IDENTITY_TESTS=(tests/utils/test_privilege_identity.py)
run_suite() {
  echo "» pytest as uid=$(id -u)"
  "${PYTEST[@]}" "${STABLE_TESTS[@]}" -q --tb=short -m "not integration"
  "${PYTEST[@]}" "${PRIVILEGE_IDENTITY_TESTS[@]}" --runxfail -q --tb=short -m "not integration"
}
# This root pass is the privileged lane: a guarded test that cannot satisfy its
# gate fails here instead of skipping. The uid-65534 pass below stays outside
# the lane and keeps skipping, so the flag is exported for the root pass only.
export MERGECRAFT_PRIVILEGED_LANE=1
run_suite
unset MERGECRAFT_PRIVILEGED_LANE
echo "» pytest as uid=65534 (nobody)"
runuser -u nobody -- env PYTHONPATH=/workspace PYTEST_ADDOPTS="-p no:cacheprovider" \
  bash -lc "
    ${PYTEST[*]} ${STABLE_TESTS[*]} -q --tb=short -m \"not integration\"
    ${PYTEST[*]} ${PRIVILEGE_IDENTITY_TESTS[*]} --runxfail -q --tb=short -m \"not integration\"
  "
'

echo "» in-image privilege suite OK"
