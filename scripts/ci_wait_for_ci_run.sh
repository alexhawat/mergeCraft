#!/usr/bin/env bash
# Wait for the CI run GitHub started for a pushed commit (#1493).
#
# On a branch push, ci-cd.yml does not re-run the unit suite: it waits for the
# ci.yml run that already started for the same commit and requires it to
# succeed. Results come from the read-only Actions runs API. The script exits 0
# only when a ci.yml `push` run for this exact SHA and branch completed with
# conclusion "success"; a different completed conclusion, a run of another
# workflow, an unreadable API and the timeout all exit 1 (fail closed). It
# prints the URL of the run it accepted.
#
# Inputs come from the environment GitHub sets: GITHUB_SHA, GITHUB_REF_NAME,
# GITHUB_REPOSITORY and GH_TOKEN. WAIT_TIMEOUT_SECONDS (default 2400, under the
# consuming job's 45-minute budget) and
# WAIT_INTERVAL_SECONDS (default 30) are test seams.
set -euo pipefail

sha="${GITHUB_SHA:?GITHUB_SHA is required}"
branch="${GITHUB_REF_NAME:?GITHUB_REF_NAME is required}"
repo="${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is required}"
timeout_seconds="${WAIT_TIMEOUT_SECONDS:-2400}"
interval_seconds="${WAIT_INTERVAL_SECONDS:-30}"
deadline=$((SECONDS + timeout_seconds))

select_run() {
  CI_RUNS_JSON="${1}" python3 - "${sha}" "${branch}" <<'PY'
import json
import os
import sys

sha, branch = sys.argv[1], sys.argv[2]
try:
    payload = json.loads(os.environ.get("CI_RUNS_JSON") or "{}")
except json.JSONDecodeError:
    raise SystemExit(0)
runs = payload.get("workflow_runs") or []
matching = [
    run
    for run in runs
    if run.get("path") == ".github/workflows/ci.yml"
    and run.get("event") == "push"
    and run.get("head_sha") == sha
    and run.get("head_branch") == branch
]
if not matching:
    raise SystemExit(0)
run = max(matching, key=lambda item: int(item.get("id") or 0))
print(run.get("status") or "", run.get("conclusion") or "", run.get("html_url") or "", sep="\t")
PY
}

while :; do
  response="$(
    gh api "repos/${repo}/actions/workflows/ci.yml/runs?head_sha=${sha}&event=push&per_page=100" \
      2>/dev/null || true
  )"
  selected="$(select_run "${response}")"
  if [[ -n "${selected}" ]]; then
    IFS=$'\t' read -r status conclusion url <<<"${selected}"
    if [[ "${status}" == "completed" ]]; then
      if [[ "${conclusion}" == "success" ]]; then
        echo "ci_wait_for_ci_run: accepted ${url}"
        exit 0
      fi
      echo "ci_wait_for_ci_run: ${sha} on ${branch} completed with '${conclusion}' (${url})" >&2
      exit 1
    fi
  fi
  if ((SECONDS >= deadline)); then
    echo "ci_wait_for_ci_run: timed out after ${timeout_seconds}s waiting for a successful ci.yml run of ${sha} on ${branch}" >&2
    exit 1
  fi
  sleep "${interval_seconds}"
done
