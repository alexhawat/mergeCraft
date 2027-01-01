"""W6 — coverage ratchet in ``make ci`` (#142, rescoped)."""

from __future__ import annotations

import importlib.util
import json
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest

from tests.ci.workflow_support import REPO_ROOT, read_text


def _fail_under() -> float:
    """Load the live floor so tests track ``pyproject.toml``, not a stale literal."""
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    floor = data["tool"]["coverage"]["report"]["fail_under"]
    return float(floor)


def _load_coverage_config() -> Any:
    path = REPO_ROOT / "scripts" / "coverage_config.py"
    assert path.is_file(), "scripts/coverage_config.py missing"
    spec = importlib.util.spec_from_file_location("coverage_config", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_coverage_config_fail_under_matches_pyproject() -> None:
    """Direct pin: ``coverage_config.fail_under_from_pyproject`` is the floor source."""
    module = _load_coverage_config()
    assert module.fail_under_from_pyproject(REPO_ROOT) == _fail_under()
    assert module.repo_root() == REPO_ROOT


def test_coverage_config_missing_pyproject_raises(tmp_path: Path) -> None:
    module = _load_coverage_config()
    with pytest.raises(FileNotFoundError):
        module.fail_under_from_pyproject(tmp_path)


def test_make_ci_graph_includes_coverage_gate() -> None:
    """Producer → consumer: ``make ci`` / ``CI_STEPS`` must invoke ``coverage-gate``."""
    makefile = read_text("Makefile")
    ci_steps = re.search(r"^CI_STEPS\s*:?=.*$", makefile, re.MULTILINE)
    ci_target = re.search(r"^ci:.*$", makefile, re.MULTILINE)
    blob = " ".join(part.group(0) for part in (ci_steps, ci_target) if part)
    assert "coverage-gate" in blob, (
        "coverage-gate is not in the make ci graph (CI_STEPS / ci: recipe)"
    )


def _load_ratchet() -> Any:
    path = REPO_ROOT / "scripts" / "check_coverage_ratchet.py"
    assert path.is_file(), "scripts/check_coverage_ratchet.py missing"
    spec = importlib.util.spec_from_file_location("check_coverage_ratchet", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _coverage_json(tmp_path: Path, percent: float) -> Path:
    payload = {
        "totals": {
            "percent_covered": percent,
            "num_statements": 100,
            "covered_lines": int(percent),
        },
        "files": {},
    }
    path = tmp_path / "coverage.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _run_ratchet(check: Any, report: Path, **kwargs: Any) -> int:
    if check.__name__ == "main":
        return int(check([str(report)]))
    return int(check(report, **kwargs))


def test_ratchet_fails_when_combined_coverage_drops_below_floor(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    module = _load_ratchet()
    check = getattr(module, "check_coverage_ratchet", None) or getattr(module, "main", None)
    assert callable(check)
    floor = _fail_under()
    report = _coverage_json(tmp_path, max(0.0, floor - 60.0))
    rc = _run_ratchet(check, report)
    assert rc != 0, "ratchet accepted coverage below the floor"
    assert "combined coverage" in capsys.readouterr().err


def test_ratchet_only_warns_when_coverage_exceeds_floor_without_bump(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A PR that adds tests must never fail for it; the advisory names the new floor."""
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    module = _load_ratchet()
    report = _coverage_json(tmp_path, 99.4)
    assert int(module.check_coverage_ratchet(report, margin=5.0)) == 0
    err = capsys.readouterr().err
    assert "::warning title=Coverage floor can be raised::" in err
    assert "fail_under can be raised to 99" in err
    assert "fail_under can be raised to 99" in summary.read_text(encoding="utf-8")


def test_hard_ceiling_flag_opts_into_failing(tmp_path: Path) -> None:
    module = _load_ratchet()
    report = _coverage_json(tmp_path, 99.0)
    assert int(module.main([str(report), "--margin", "5", "--hard-ceiling"])) != 0
    assert int(module.main([str(report), "--margin", "5"])) == 0


def test_ratchet_still_fails_below_the_floor_on_pull_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    module = _load_ratchet()
    report = _coverage_json(tmp_path, _fail_under() - 1.0)
    assert int(module.check_coverage_ratchet(report)) != 0


def test_ratchet_passes_within_margin(tmp_path: Path) -> None:
    module = _load_ratchet()
    check = getattr(module, "check_coverage_ratchet", None) or getattr(module, "main", None)
    assert callable(check)
    floor = _fail_under()
    report = _coverage_json(tmp_path, floor + 1.0)
    rc = _run_ratchet(check, report, margin=5.0)
    assert rc == 0


def test_ratchet_passes_when_github_base_ref_empty_on_push(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Push events expose ``GITHUB_BASE_REF=""``; must not resolve to ``origin/``."""
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_BASE_REF", "")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")

    module = _load_ratchet()
    check = getattr(module, "check_coverage_ratchet", None) or getattr(module, "main", None)
    assert callable(check)
    floor = _fail_under()
    report = _coverage_json(tmp_path, floor + 1.0)
    rc = _run_ratchet(check, report, margin=5.0)
    assert rc == 0


def test_default_base_branch_without_a_git_remote(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_default_base_branch`` resolves without any git remote configured (#507)."""
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    monkeypatch.delenv("GITHUB_REF", raising=False)

    module = _load_ratchet()
    assert module._default_base_branch() == "main"


def test_default_base_branch_prefers_github_base_ref_when_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``GITHUB_BASE_REF`` wins when non-blank."""
    monkeypatch.setenv("GITHUB_BASE_REF", "feature-branch")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/other")

    module = _load_ratchet()
    assert module._default_base_branch() == "feature-branch"


def test_default_base_branch_falls_back_to_github_ref_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``GITHUB_REF`` branch is used when ``GITHUB_BASE_REF`` is unset."""
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/wave/dq6-ratchet")

    module = _load_ratchet()
    assert module._default_base_branch() == "wave/dq6-ratchet"


@pytest.mark.parametrize("ref", ["refs/tags/v1.0", "9276d6dbf15afabb9faff955955fa0a9aa7adc32"])
def test_default_base_branch_falls_back_to_main_when_detached(
    monkeypatch: pytest.MonkeyPatch,
    ref: str,
) -> None:
    """Detached refs fall back to ``main``."""
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    monkeypatch.setenv("GITHUB_REF", ref)

    module = _load_ratchet()
    assert module._default_base_branch() == "main"


def test_missing_pr_base_fails_closed_in_ci(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GITHUB_BASE_REF", "missing-ratchet-base")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    report = _coverage_json(tmp_path, _fail_under() + 1.0)
    assert _load_ratchet().check_coverage_ratchet(report) != 0
    assert (
        "merge-base lookup failed for HEAD vs origin/missing-ratchet-base"
        in capsys.readouterr().err
    )
