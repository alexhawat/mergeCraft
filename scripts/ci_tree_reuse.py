#!/usr/bin/env python3
"""Reuse a successful promotion run for the same Git tree on a push to ``main``.

Each ``ci.yml`` pull-request run into ``main`` uploads a ``ci-tree-proof``
artifact: the tested tree id (``git rev-parse HEAD^{tree}`` of the merge
checkout) and the results of the unit and coverage jobs. On a push to ``main``,
this script asks the read-only Actions API whether a successful ``pull_request``
run of this repository's ``ci.yml`` whose head branch is ``test`` already
tested the same tree. It prints ``reuse=true`` plus ``source_run_id=...`` when
one matches and ``reuse=false`` otherwise.

Everything fails closed: a different tree, a fork or other repository, a
non-test head branch, a failed or still-running run, an unreadable artifact or
an API error all produce ``reuse=false`` and exit 0, so the caller runs the work
as usual.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULT_REPOSITORY = "alexhawat/mergeCraft"
API_ROOT = "https://api.github.com"
PROOF_ARTIFACT = "ci-tree-proof"
PROOF_FILENAME = "ci-tree-proof.json"
COVERAGE_ARTIFACT = "mergecraft-coverage-json"
CI_WORKFLOW_PATH = ".github/workflows/ci.yml"
MAX_RUN_PAGES = 10

FetchJson = Callable[[str], Any]
FetchBytes = Callable[[str], bytes]


class FetchError(RuntimeError):
    """An Actions API read failed."""


@dataclass(frozen=True, slots=True)
class ReuseDecision:
    """Outcome of one tree-reuse lookup."""

    reused: bool
    run_id: int | None
    reason: str


def _full_name(value: Any) -> str:
    if not isinstance(value, dict):
        return ""
    return str(value.get("full_name") or "")


def select_candidate_runs(runs: Sequence[dict[str, Any]], repo: str) -> list[dict[str, Any]]:
    """Return own successful pull-request CI runs whose head branch is ``test``."""
    expected_repo = repo.casefold()
    selected: list[dict[str, Any]] = []
    for run in runs:
        if not isinstance(run, dict):
            continue
        workflow_path = str(run.get("path") or "").split("@", 1)[0]
        if workflow_path != CI_WORKFLOW_PATH:
            continue
        if str(run.get("event") or "") != "pull_request":
            continue
        if str(run.get("head_branch") or "") != "test":
            continue
        if str(run.get("status") or "") != "completed":
            continue
        if str(run.get("conclusion") or "") != "success":
            continue
        if _full_name(run.get("head_repository")).casefold() != expected_repo:
            continue
        run_repo = _full_name(run.get("repository"))
        if run_repo and run_repo.casefold() != expected_repo:
            continue
        if not run.get("id"):
            continue
        selected.append(run)
    return selected


def _read_proof(raw: bytes) -> dict[str, Any] | None:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = archive.namelist()
            target = next(
                (
                    name
                    for name in names
                    if name == PROOF_FILENAME or name.endswith(f"/{PROOF_FILENAME}")
                ),
                None,
            )
            if target is None:
                return None
            loaded = json.loads(archive.read(target).decode("utf-8"))
    except (zipfile.BadZipFile, OSError, ValueError, KeyError):
        return None
    return loaded if isinstance(loaded, dict) else None


def find_reuse(
    tree: str,
    repo: str,
    *,
    fetch_json: FetchJson,
    fetch_bytes: FetchBytes,
) -> ReuseDecision:
    """Return the reusable promotion run for ``tree``, or a fail-closed no-reuse decision.

    Only successful ``pull_request`` runs of this repository's ``ci.yml`` whose
    head branch is ``test`` are listed, paging through the branch-filtered runs
    until a proof for ``tree`` is found or the listing is exhausted.
    """
    try:
        candidates_seen = 0
        for page in range(1, MAX_RUN_PAGES + 1):
            query = (
                f"repos/{repo}/actions/runs"
                "?event=pull_request&status=success&branch=test&per_page=100"
            )
            if page > 1:
                query += f"&page={page}"
            listing = fetch_json(query)
            runs = listing.get("workflow_runs") if isinstance(listing, dict) else None
            if not isinstance(runs, list):
                return ReuseDecision(False, None, "unreadable workflow run listing")
            candidates = select_candidate_runs(runs, repo)
            candidates_seen += len(candidates)
            for run in candidates:
                run_id = int(run["id"])
                artifacts_payload = fetch_json(
                    f"repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100"
                )
                artifacts = (
                    artifacts_payload.get("artifacts")
                    if isinstance(artifacts_payload, dict)
                    else None
                )
                if not isinstance(artifacts, list):
                    return ReuseDecision(False, None, "unreadable artifact listing")
                artifact = next(
                    (
                        item
                        for item in artifacts
                        if isinstance(item, dict)
                        and item.get("name") == PROOF_ARTIFACT
                        and item.get("expired") is False
                    ),
                    None,
                )
                if artifact is None:
                    continue
                artifact_id = int(artifact["id"])
                raw = fetch_bytes(f"repos/{repo}/actions/artifacts/{artifact_id}/zip")
                proof = _read_proof(raw)
                if proof is None:
                    return ReuseDecision(False, None, "unreadable tree proof")
                if proof.get("tree") != tree:
                    continue
                if proof.get("unit") != "success" or proof.get("coverage") != "success":
                    return ReuseDecision(False, None, "tree proof results are not successful")
                coverage_present = any(
                    isinstance(item, dict)
                    and item.get("name") == COVERAGE_ARTIFACT
                    and item.get("expired") is False
                    for item in artifacts
                )
                if not coverage_present:
                    return ReuseDecision(
                        False, None, "promotion proof has no non-expired coverage artifact"
                    )
                return ReuseDecision(
                    True, run_id, f"reusing promotion run {run_id} for tree {tree}"
                )
            if len(runs) < 100:
                break
        if candidates_seen == 0:
            return ReuseDecision(False, None, "no successful promotion run from test")
        return ReuseDecision(False, None, "no promotion proof matches this tree")
    except Exception as exc:  # fail closed: an unreadable API means run the work as usual
        return ReuseDecision(False, None, f"reuse check failed closed: {type(exc).__name__}: {exc}")


def _token() -> str:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        raise FetchError("GITHUB_TOKEN or GH_TOKEN is required to read the Actions API")
    return token


class _AuthStripRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Do not forward the API token to the redirect target's signed URL."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            redirected.headers = {
                key: value
                for key, value in redirected.headers.items()
                if key.lower() != "authorization"
            }
            redirected.unredirected_hdrs = {
                key: value
                for key, value in redirected.unredirected_hdrs.items()
                if key.lower() != "authorization"
            }
        return redirected


_OPENER = urllib.request.build_opener(_AuthStripRedirectHandler())


def _open(path: str) -> Any:
    request = urllib.request.Request(
        f"{API_ROOT}/{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": f"Bearer {_token()}",
            "User-Agent": "mergecraft-ci-tree-reuse",
        },
    )
    return _OPENER.open(request, timeout=30)


def http_fetch_json(path: str) -> Any:
    """Fetch one JSON document from the GitHub REST API."""
    try:
        with _open(path) as response:
            return json.load(response)
    except (urllib.error.HTTPError, OSError, ValueError) as exc:
        raise FetchError(f"{path}: {exc}") from exc


def http_fetch_bytes(path: str) -> bytes:
    """Fetch one artifact zip from the GitHub REST API."""
    try:
        with _open(path) as response:
            data = response.read()
    except (urllib.error.HTTPError, OSError) as exc:
        raise FetchError(f"{path}: {exc}") from exc
    return bytes(data)


# Require the actual work step, since a conditional no-op job also reports success.
JOB_STEPS = {
    "slim": ("Build slim image (shared)", "Build slim image once"),
    "e2e": (
        "action-e2e / Action-image E2E (PR / security slice)",
        "In-image W4 adversarial suite (shell \u00d7 push)",
    ),
    "scan_slim": ("image-scan-slim / Image scan (slim)", "Scan built image"),
    "scan_analyzers": ("image-scan-analyzers / Image scan (analyzers)", "Scan built image"),
    "mutation": ("Mutation (approval gate py3.14)", "Approval-gate mutation run"),
    "static_311": ("Static checks (py3.11)", "Static, typecheck, build tier"),
    "static_314": ("Static checks (py3.14)", "Static, typecheck, build tier"),
    "integration_311": ("Required integration (py3.11)", "Keyless integration acceptance"),
    "integration_314": ("Required integration (py3.14)", "Keyless integration acceptance"),
}

# A job that skipped its work step because its classifier found the work not
# needed reports that verdict through this step. The verdict holds for the tree.
NOT_NEEDED_STEPS = {"mutation": "Skipped (no approval-gate surface touched)"}


def _step_conclusion(job: dict[str, Any], step_name: str) -> str | None:
    """Return the conclusion of the one step with this name; None when it is not unique."""
    steps = [step for step in job.get("steps", []) if step.get("name") == step_name]
    return steps[0].get("conclusion") if len(steps) == 1 else None


def reusable_jobs(jobs: list[dict[str, Any]], now: datetime) -> set[str]:
    """Accept only successful jobs whose work ran or was not needed, with fresh scans."""
    reusable = set()
    for key, (name, step_name) in JOB_STEPS.items():
        matches = [job for job in jobs if job.get("name") == name]
        if len(matches) != 1 or matches[0].get("conclusion") != "success":
            continue
        not_needed = NOT_NEEDED_STEPS.get(key)
        if (
            not_needed is not None
            and _step_conclusion(matches[0], step_name) == "skipped"
            and _step_conclusion(matches[0], not_needed) == "success"
        ):
            reusable.add(key)
            continue
        steps = [step for step in matches[0].get("steps", []) if step.get("name") == step_name]
        if len(steps) != 1 or steps[0].get("conclusion") != "success":
            continue
        if key.startswith("scan_"):
            try:
                age = now - datetime.fromisoformat(steps[0].get("completed_at", ""))
            except (TypeError, ValueError):
                continue
            if not timedelta() <= age <= timedelta(days=1):
                continue
        reusable.add(key)
    return reusable


def _write_summary(run_id: int | None, reason: str, reused: Sequence[str]) -> None:
    """Say in the step summary what the push reuses, or why every job runs."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    if run_id is not None:
        parts = ", ".join(["unit tests", "coverage", *reused])
        line = f"Reusing promotion run {run_id} for this tree: {parts}."
    else:
        line = (
            f"No reusable promotion result, so every job runs: {reason}. A promotion merged "
            "before its CI run finished has no result to reuse."
        )
    with Path(path).open("a", encoding="utf-8") as handle:
        handle.write(f"### Promotion reuse\n\n{line}\n")


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--jobs", action="store_true", help="Check individual promotion job results"
    )
    parser.add_argument("--tree", required=True, help="tested tree id (git rev-parse HEAD^{tree})")
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPOSITORY),
        help="owner/name of the repository",
    )
    parser.add_argument(
        "--output",
        default=os.environ.get("GITHUB_OUTPUT", ""),
        help="append reuse/source_run_id outputs to this file",
    )
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    *,
    fetch_json: FetchJson | None = None,
    fetch_bytes: FetchBytes | None = None,
) -> int:
    """Look up a reusable run and write GITHUB_OUTPUT lines; always exits 0."""
    args = _parse_args(argv)
    decision = find_reuse(
        args.tree,
        args.repo,
        fetch_json=fetch_json or http_fetch_json,
        fetch_bytes=fetch_bytes or http_fetch_bytes,
    )
    reason = " ".join(decision.reason.splitlines())
    lines = [
        f"reuse={'true' if decision.reused else 'false'}",
        f"source_run_id={decision.run_id if decision.run_id is not None else ''}",
        f"reason={reason}",
    ]
    reused: list[str] = []
    if args.jobs and decision.reused and decision.run_id:
        try:
            payload = (fetch_json or http_fetch_json)(
                f"repos/{args.repo}/actions/runs/{decision.run_id}/jobs?per_page=100"
            )
            if payload["total_count"] == len(payload["jobs"]):
                reused = sorted(reusable_jobs(payload["jobs"], datetime.now(UTC)))
                lines.extend(f"{name}=true" for name in reused)
        except (FetchError, KeyError, ValueError, TypeError, AttributeError):
            print("Incomplete job evidence; running promotion jobs again.")
    if args.jobs:
        _write_summary(decision.run_id, reason, reused)
    if args.output:
        with Path(args.output).open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    print(f"ci_tree_reuse: {reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
