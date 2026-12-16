"""Classify CI workflow runs and check runs by origin for the review evidence path.

A workflow run is the repository's own when its ``path`` is under
``.github/workflows/`` and its ``event`` is not ``dynamic``. A check run is own
when its app is GitHub Actions and it belongs to an own run. When the base
branch's required status-check contexts are available, a failed run or check
that is neither own nor required becomes a non-blocking
``check-run/foreign`` finding; everything else keeps the existing
classification.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from mergecraft.analyzers.finding import Finding

_ACTIONS_APP_SLUG = "github-actions"
_ACTION_RUN_URL_RE = re.compile(r"/actions/runs/(\d+)")
_FAILED_CONCLUSIONS = frozenset(
    {"failure", "timed_out", "action_required", "startup_failure", "cancelled"}
)

OriginKind = Literal["own", "foreign", "unknown"]


@dataclass(frozen=True)
class OriginSets:
    """Run and check-suite ids seen in each origin class for one check suite."""

    own_run_ids: frozenset[int]
    own_suite_ids: frozenset[int]
    foreign_run_ids: frozenset[int]
    foreign_suite_ids: frozenset[int]


@dataclass(frozen=True)
class OriginReport:
    """The runs, check runs and foreign findings after origin classification."""

    runs: list[dict[str, Any]]
    check_runs: list[dict[str, Any]] | None
    findings: list[Finding]


def _path_under_workflows(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return (
        len(parts) >= 3 and parts[0] == ".github" and parts[1] == "workflows" and ".." not in parts
    )


def workflow_run_origin_kind(run: Mapping[str, Any]) -> OriginKind:
    """Classify a workflow run as ``own``, ``foreign`` or ``unknown``.

    A run missing ``path`` or ``event`` cannot prove a foreign origin, so it
    stays ``unknown`` and keeps today's conservative classification.
    """
    path = str(run.get("path") or "").strip()
    event = str(run.get("event") or "").strip().casefold()
    if not path or not event:
        return "unknown"
    if event != "dynamic" and _path_under_workflows(path):
        return "own"
    return "foreign"


def workflow_run_failed(run: Mapping[str, Any]) -> bool:
    """Whether a workflow run or check run carries a failing conclusion."""
    return str(run.get("conclusion") or "").strip().lower() in _FAILED_CONCLUSIONS


def check_run_failed(check_run: Mapping[str, Any]) -> bool:
    """Whether a completed check run carries a failing conclusion."""
    status = str(check_run.get("status") or "completed").strip().lower()
    return status == "completed" and workflow_run_failed(check_run)


def workflow_run_name(run: Mapping[str, Any]) -> str:
    """Return a workflow run's display name, stripped."""
    return str(run.get("name") or "").strip()


def workflow_run_origin(run: Mapping[str, Any]) -> str:
    """Describe a foreign workflow run's origin for the finding message."""
    event = str(run.get("event") or "").strip() or "unknown"
    path = str(run.get("path") or "").strip() or "unknown"
    return f"workflow run event `{event}`, path `{path}`"


def _check_run_suite_id(check_run: Mapping[str, Any]) -> int | None:
    suite = check_run.get("check_suite")
    if isinstance(suite, Mapping) and isinstance(suite.get("id"), int):
        return int(suite["id"])
    flat = check_run.get("check_suite_id")
    return int(flat) if isinstance(flat, int) else None


def _check_run_run_id(check_run: Mapping[str, Any]) -> int | None:
    for key in ("details_url", "html_url", "external_id"):
        match = _ACTION_RUN_URL_RE.search(str(check_run.get(key) or ""))
        if match:
            return int(match.group(1))
    external = str(check_run.get("external_id") or "")
    prefix = external.split(":", 1)[0]
    return int(prefix) if prefix.isdigit() else None


def check_run_origin(
    check_run: Mapping[str, Any], *, sets: OriginSets
) -> tuple[OriginKind, str | None]:
    """Classify a check run as own, foreign or unknown with its origin text."""
    app = check_run.get("app")
    app_slug = str(app.get("slug") or "").strip().casefold() if isinstance(app, Mapping) else ""
    if not app_slug:
        # Missing app metadata cannot prove a foreign origin; stay conservative.
        return "unknown", None
    if app_slug != _ACTIONS_APP_SLUG:
        return "foreign", f"app `{app_slug}`"
    suite_id = _check_run_suite_id(check_run)
    run_id = _check_run_run_id(check_run)
    if (suite_id is not None and suite_id in sets.own_suite_ids) or (
        run_id is not None and run_id in sets.own_run_ids
    ):
        return "own", None
    if suite_id is not None and suite_id in sets.foreign_suite_ids:
        return (
            "foreign",
            f"GitHub Actions check run for a non-repository workflow (suite `{suite_id}`)",
        )
    if run_id is not None and run_id in sets.foreign_run_ids:
        return "foreign", f"GitHub Actions check run for a non-repository run `{run_id}`"
    return "unknown", None


def index_run_origins(runs: Sequence[Mapping[str, Any]]) -> OriginSets:
    """Collect the run and check-suite ids belonging to each origin class."""
    own_run_ids: set[int] = set()
    own_suite_ids: set[int] = set()
    foreign_run_ids: set[int] = set()
    foreign_suite_ids: set[int] = set()
    for run in runs:
        kind = workflow_run_origin_kind(run)
        run_id = run.get("id")
        suite_id = run.get("check_suite_id")
        if kind == "own":
            if isinstance(run_id, int):
                own_run_ids.add(run_id)
            if isinstance(suite_id, int):
                own_suite_ids.add(suite_id)
        elif kind == "foreign":
            if isinstance(run_id, int):
                foreign_run_ids.add(run_id)
            if isinstance(suite_id, int):
                foreign_suite_ids.add(suite_id)
    return OriginSets(
        own_run_ids=frozenset(own_run_ids),
        own_suite_ids=frozenset(own_suite_ids),
        foreign_run_ids=frozenset(foreign_run_ids),
        foreign_suite_ids=frozenset(foreign_suite_ids),
    )


def _required_linkage(
    check_runs: Sequence[Mapping[str, Any]] | None, required_contexts: set[str]
) -> tuple[set[int], set[int]]:
    suite_ids: set[int] = set()
    run_ids: set[int] = set()
    for check_run in check_runs or ():
        if not check_run_failed(check_run):
            continue
        if str(check_run.get("name") or "").strip() not in required_contexts:
            continue
        suite_id = _check_run_suite_id(check_run)
        run_id = _check_run_run_id(check_run)
        if suite_id is not None:
            suite_ids.add(suite_id)
        if run_id is not None:
            run_ids.add(run_id)
    return suite_ids, run_ids


def has_foreign_candidates(
    runs: Sequence[Mapping[str, Any]],
    check_runs: Sequence[Mapping[str, Any]] | None,
    sets: OriginSets,
) -> bool:
    """Whether a failed run or check might be foreign and needs the rules listing."""
    if any(workflow_run_origin_kind(run) == "foreign" and workflow_run_failed(run) for run in runs):
        return True
    for check_run in check_runs or ():
        if check_run_failed(check_run) and check_run_origin(check_run, sets=sets)[0] == "foreign":
            return True
    return False


def _foreign_finding(
    *,
    name: str,
    conclusion: Any,
    origin: str,
    url: Any,
) -> Finding:
    from mergecraft.ci.evidence import foreign_ci_finding

    return foreign_ci_finding(
        name=name,
        conclusion=str(conclusion or "failure").strip().lower(),
        origin=origin,
        url=str(url or "") or None,
    )


def _foreign_workflow_run_finding(run: Mapping[str, Any]) -> Finding:
    return _foreign_finding(
        name=workflow_run_name(run) or "unnamed workflow run",
        conclusion=run.get("conclusion"),
        origin=workflow_run_origin(run),
        url=run.get("html_url"),
    )


def _foreign_check_run_finding(check_run: Mapping[str, Any], origin: str) -> Finding:
    return _foreign_finding(
        name=str(check_run.get("name") or "").strip() or "unnamed check run",
        conclusion=check_run.get("conclusion"),
        origin=origin,
        url=check_run.get("html_url") or check_run.get("details_url"),
    )


def classify_origins(
    runs: Sequence[dict[str, Any]],
    check_runs: Sequence[dict[str, Any]] | None,
    sets: OriginSets,
    required_contexts: set[str] | None,
) -> OriginReport:
    """Apply the required-context rules to runs and check runs.

    ``required_contexts is None`` means the rules listing was unavailable, and
    ``check_runs is None`` with required contexts known means the check-run
    listing failed or was truncated: in either case the report keeps today's
    classification unchanged (fail closed).
    """
    if required_contexts is None or check_runs is None:
        return OriginReport(
            runs=list(runs),
            check_runs=None if check_runs is None else list(check_runs),
            findings=[],
        )
    required_suite_ids, required_run_ids = _required_linkage(check_runs, required_contexts)
    kept_runs: list[dict[str, Any]] = []
    findings: list[Finding] = []
    for run in runs:
        required = (
            workflow_run_name(run) in required_contexts
            or run.get("check_suite_id") in required_suite_ids
            or run.get("id") in required_run_ids
        )
        if workflow_run_origin_kind(run) != "foreign" or required:
            kept_runs.append(run)
            continue
        if workflow_run_failed(run):
            findings.append(_foreign_workflow_run_finding(run))

    kept_checks: list[dict[str, Any]] | None = None
    if check_runs is not None:
        kept_checks = []
        for check_run in check_runs:
            if not check_run_failed(check_run):
                kept_checks.append(check_run)
                continue
            name = str(check_run.get("name") or "").strip()
            if name in required_contexts:
                kept_checks.append(check_run)
                continue
            kind, origin = check_run_origin(check_run, sets=sets)
            if kind != "foreign":
                kept_checks.append(check_run)
                continue
            findings.append(_foreign_check_run_finding(check_run, origin or "unknown"))
    return OriginReport(runs=kept_runs, check_runs=kept_checks, findings=findings)


__all__ = [
    "OriginReport",
    "OriginSets",
    "check_run_failed",
    "check_run_origin",
    "classify_origins",
    "has_foreign_candidates",
    "index_run_origins",
    "workflow_run_failed",
    "workflow_run_name",
    "workflow_run_origin",
    "workflow_run_origin_kind",
]
