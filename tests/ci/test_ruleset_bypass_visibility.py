"""A bypass list the token cannot read is a visible warning, never a silent pass."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any, Final

import pytest

from tests.ci.workflow_support import REPO_ROOT

_REPOSITORY: Final = "alexhawat/mergeCraft"
_NOT_CHECKED: Final = "bypass list not readable with this token; not checked"
_ADMIN: Final = [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}]

_RED = pytest.mark.xfail(reason="green after W3", strict=True)


def _main(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ruleset_extra: dict[str, Any],
    *options: str,
) -> int:
    """Run ``--check`` against one live ruleset that matches its expectation."""
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
    module = importlib.import_module("check_ruleset_drift")
    ruleset = {
        "id": 1,
        "name": "protect-main",
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
        "rules": [{"type": "pull_request", "parameters": {"allowed_merge_methods": ["merge"]}}],
        **ruleset_extra,
    }
    expected = tmp_path / "expected.json"
    expected.write_text(json.dumps(module.normalize_rulesets([ruleset])), encoding="utf-8")
    policy = tmp_path / "policy.json"
    policy.write_text(
        json.dumps(
            {
                "rulesets": {
                    "protect-main": {"allowed_merge_methods": ["merge"], "bypass_actors": []}
                }
            }
        ),
        encoding="utf-8",
    )
    workflows = tmp_path / "workflows"
    workflows.mkdir()

    def fetch(path: str) -> Any:
        return [ruleset] if path.endswith("/rulesets") else ruleset

    arguments = ["--check", "--repo", _REPOSITORY, "--expected", str(expected)]
    arguments += ["--policy", str(policy), "--workflows", str(workflows), *options]
    try:
        return int(module.main(arguments, fetch=fetch))
    except SystemExit:
        return -1


@pytest.fixture
def step_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "summary.md"
    path.touch()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(path))
    return path


@_RED
def test_an_unreadable_bypass_list_warns_on_the_run_and_in_the_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    step_summary: Path,
) -> None:
    assert _main(tmp_path, monkeypatch, {}) == 0
    lines = capsys.readouterr().out.splitlines()
    warnings = [line for line in lines if line.startswith("::warning ")]
    assert len(warnings) == 1
    assert "protect-main" in warnings[0]
    assert _NOT_CHECKED in warnings[0]
    summary = step_summary.read_text(encoding="utf-8")
    assert "protect-main" in summary
    assert _NOT_CHECKED in summary


def test_a_readable_empty_bypass_list_passes_without_a_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    step_summary: Path,
) -> None:
    assert _main(tmp_path, monkeypatch, {"bypass_actors": []}) == 0
    captured = capsys.readouterr()
    assert "::warning" not in captured.out + captured.err
    assert step_summary.read_text(encoding="utf-8") == ""


def test_a_readable_bypass_actor_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step_summary: Path
) -> None:
    assert _main(tmp_path, monkeypatch, {"bypass_actors": _ADMIN}) == 1
    assert step_summary.read_text(encoding="utf-8") == ""


@_RED
def test_an_operator_run_prints_the_notice_without_a_workflow_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert _main(tmp_path, monkeypatch, {}) == 0
    captured = capsys.readouterr()
    assert "::warning" not in captured.out + captured.err
    assert _NOT_CHECKED in captured.err


@_RED
@pytest.mark.parametrize(
    ("extra", "code"),
    [({}, 2), ({"bypass_actors": []}, 0), ({"bypass_actors": _ADMIN}, 1)],
    ids=["unreadable", "empty", "actor"],
)
def test_an_operator_can_require_a_readable_bypass_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: dict[str, Any], code: int
) -> None:
    assert _main(tmp_path, monkeypatch, extra, "--require-bypass") == code
