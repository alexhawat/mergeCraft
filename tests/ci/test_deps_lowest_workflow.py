"""The lower-bound dependency job proves the declared floors on Python 3.11 (D11)."""

from __future__ import annotations

import importlib.util
import sys
from types import ModuleType

import pytest

from tests.ci.workflow_support import (
    REPO_ROOT,
    WORKFLOWS,
    as_list,
    assert_third_party_uses_sha_pinned,
    job,
    load_workflow,
    makefile_target_body,
    workflow_on,
)

_WORKFLOW = "deps-lowest.yml"
_SCRIPT = REPO_ROOT / "scripts" / "check_lowest_deps.py"


def _load_helper() -> ModuleType:
    assert _SCRIPT.is_file(), "scripts/check_lowest_deps.py is missing"
    module_name = "check_lowest_deps_test_module"
    spec = importlib.util.spec_from_file_location(module_name, _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _trigger(doc: dict[str, object]) -> object:
    triggers = workflow_on(doc)
    assert isinstance(triggers, dict)
    return triggers


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_workflow_exists_and_triggers_as_decided() -> None:
    path = WORKFLOWS / _WORKFLOW
    assert path.is_file(), f"{_WORKFLOW} is missing"
    triggers = _trigger(load_workflow(_WORKFLOW))
    assert isinstance(triggers, dict)
    pull_request = triggers.get("pull_request")
    assert isinstance(pull_request, dict)
    assert sorted(as_list(pull_request.get("branches"))) == ["main", "test"]
    assert sorted(as_list(pull_request.get("paths"))) == ["pyproject.toml", "uv.lock"]
    schedule = triggers.get("schedule")
    assert isinstance(schedule, list), "weekly schedule trigger is missing"
    assert schedule, "weekly schedule trigger is missing"
    cron = str(schedule[0].get("cron", ""))
    assert len(cron.split()) == 5, f"not a weekly cron expression: {cron!r}"
    assert "workflow_dispatch" in triggers


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_workflow_job_is_read_only_and_runs_the_lowest_target() -> None:
    path = WORKFLOWS / _WORKFLOW
    assert path.is_file(), f"{_WORKFLOW} is missing"
    doc = load_workflow(_WORKFLOW)
    assert doc.get("permissions") == {"contents": "read"}
    spec = job(doc, "lowest")
    assert spec.get("name") == "Lowest dependencies (py3.11)"
    assert spec.get("permissions") in (None, {"contents": "read"})
    steps = [step for step in spec.get("steps") or [] if isinstance(step, dict)]
    bootstrap = [step for step in steps if step.get("uses") == "./.github/actions/bootstrap"]
    assert len(bootstrap) == 1, "the job must bootstrap the project"
    assert str((bootstrap[0].get("with") or {}).get("python-version")) == "3.11"
    runs = [str(step.get("run", "")) for step in steps]
    assert any("make test-lowest" in run for run in runs), "job must run make test-lowest"
    assert_third_party_uses_sha_pinned(_WORKFLOW)


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_makefile_target_resolves_lowest_and_audits() -> None:
    body = makefile_target_body("test-lowest")
    assert "--resolution lowest-direct" in body
    assert "3.11" in body
    assert "pip-audit" in body or "pip_audit" in body
    assert "scripts/check_lowest_deps.py" in body
    assert "pytest" in body or "make test" in body


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_lower_bound_assertion_helper_flags_a_moved_resolution() -> None:
    helper = _load_helper()
    expected = {"typer": "0.29.0", "pyyaml": "6.0"}
    clean = helper.mismatches(expected, {"typer": "0.29.0", "pyyaml": "6.0.0"})
    assert clean == [], f"equivalent versions must match: {clean}"
    moved = helper.mismatches(expected, {"typer": "0.29.1", "pyyaml": "6.0"})
    assert len(moved) == 1, moved
    assert moved[0].startswith("typer:"), moved


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_lower_bounds_parse_from_declared_ranges() -> None:
    helper = _load_helper()
    bounds = helper.parse_lower_bounds(REPO_ROOT / "pyproject.toml")
    assert "typer" in bounds
    assert "httpcore" in bounds
    assert bounds["httpcore"] == "1.0.9"
    empty = [name for name, version in bounds.items() if not version]
    assert empty == [], f"dependencies without a lower bound: {empty}"
