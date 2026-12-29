"""Shadow split planning contract: a recorded, bound, read-only planning result.

These tests drive ``scripts/split_review.py``'s shadow planner against tiny synthetic
git repositories and synthetic sizing results. No live provider, credential or network
call is involved.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import split_review

_BINDING = {
    "model": "opencode-go/deepseek-v4.1-flash",
    "harness": "opencode",
    "harness_version": "2.5.1",
    "action_image": "sha256:" + "1" * 64,
    "coverage_implementation": "mergecraft-coverage-v1",
}


class _Repo:
    """A disposable git repository with a base policy and a head diff."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.git("init", "-q", "-b", "base")

    def git(self, *args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.run(
            ["git", *identity, *args],
            cwd=self.path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def write(self, relative: str, text: str) -> None:
        target = self.path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")


def _config(*, mode: str = "shadow", extra: str = "") -> str:
    return f"review:\n  splitReview:\n    mode: {mode}\n{extra}"


def _diff_with_hunks(count: int, *, content_prefix: str = "changed") -> dict[str, str]:
    return {f"src/file_{number:03d}.py": f"{content_prefix} {number}\n" for number in range(count)}


def _repo_with_hunks(
    tmp_path: Path,
    hunks: int,
    *,
    config: str | None = None,
    head_extra: dict[str, str] | None = None,
) -> tuple[_Repo, str, str]:
    repo = _Repo(tmp_path)
    repo.write(".mergecraft/config.yaml", config or _config())
    repo.write("README.md", "base\n")
    base = repo.commit("base")
    repo.git("switch", "-qc", "head")
    for name, line in _diff_with_hunks(hunks).items():
        repo.write(name, line)
    for name, text in (head_extra or {}).items():
        repo.write(name, text)
    head = repo.commit("head")
    return repo, base, head


def _planner() -> Any:
    planner = getattr(split_review, "build_shadow_plan", None)
    assert callable(planner), "shadow planner build_shadow_plan is not implemented"
    return planner


def _sizing(**overrides: Any) -> Any:
    sizing_type = getattr(split_review, "SizingResult", None)
    assert sizing_type is not None, "SizingResult interface is not implemented"
    values: dict[str, Any] = {
        "max_part_hunks": 250,
        "max_part_diff_lines": 10_000,
        "completed_parts": 190,
        "measured_parts": 200,
        "cost_per_part_usd": 0.25,
        "provenance": "synthetic sizing row for opencode-go/deepseek-v4.1-flash",
    }
    values.update(overrides)
    return sizing_type(**values)


def _plan(repo_path: Path, base: str, head: str, sizing: Any = None) -> dict[str, Any]:
    return _planner()(
        repo="acme/demo",
        pr=7,
        base=base,
        head=head,
        binding=_BINDING,
        sizing=sizing,
    )


@pytest.mark.parametrize(("hunks", "qualifies"), [(399, False), (400, False), (401, True)])
def test_shadow_plan_only_qualifies_strictly_above_the_default_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hunks: int, qualifies: bool
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path, hunks)
    result = _plan(tmp_path, base, head)
    assert result["configuration"]["splitReview"]["threshold"]["hunks"] == 400
    assert result["policy"]["qualifies"] is qualifies
    assert result["diff"]["hunks_total"] == hunks
    expected_status = "no_valid_sizing" if qualifies else "below_threshold"
    assert result["status"] == expected_status
    assert bool(result["candidate_partitions"]) is qualifies
    assert result["runnable_plan"] is None


def test_shadow_plan_missing_measurements_record_reason_without_a_prediction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path, 401)
    result = _plan(tmp_path, base, head, sizing=None)
    assert result["status"] == "no_valid_sizing"
    assert result["runnable_plan"] is None
    predicted = result["predicted"]
    assert predicted["completion"]["value"] is None
    assert predicted["completion"]["unit"]
    assert predicted["completion"]["provenance"].startswith("unknown:")
    assert "sizing" in predicted["completion"]["provenance"]
    assert predicted["cost"]["value"] is None
    assert predicted["cost"]["unit"]
    assert predicted["cost"]["provenance"].startswith("unknown:")
    assert "sizing" in predicted["cost"]["provenance"]
    assert result["reasons"], "a missing sizing row must carry an explicit reason"
    candidates = result["candidate_partitions"]
    assert candidates, "candidate partitions for measurement must still be recorded"
    parts = [part for candidate in candidates for part in candidate["parts"]]
    assert all(candidate["parts"] for candidate in candidates)
    assert parts
    assert all(part["ranges"] for part in parts)
    assert all(
        [part["first_line"], part["last_line"]] == [part["ranges"][0][0], part["ranges"][-1][1]]
        for part in parts
    )


def test_shadow_plan_valid_sizing_result_supplies_counts_and_costs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(
        tmp_path, 401, head_extra={"src/sentinel.py": "RAW_DIFF_CONTENT_SENTINEL\n"}
    )
    result = _plan(tmp_path, base, head, sizing=_sizing())
    assert result["status"] == "planned"
    runnable = result["runnable_plan"]
    assert isinstance(runnable, dict)
    assert runnable["part_count"] == 2
    assert len(runnable["parts"]) == 2
    assert runnable["estimated_runs"] == 3
    checked_parts = list(runnable["parts"])
    assert checked_parts
    assert all(part["ranges"] for part in checked_parts)
    checked_parts = list(runnable["parts"])
    assert checked_parts
    assert all("rows" in part for part in checked_parts)
    assert result["candidate_partitions"]
    assert result["candidate_partitions"] != [runnable]

    completion = result["predicted"]["completion"]
    assert completion["value"] == pytest.approx(0.95)
    assert "rate" in completion["unit"]
    assert "190/200" in completion["provenance"]
    assert "synthetic sizing row" in completion["provenance"]

    cost = result["predicted"]["cost"]
    assert cost["value"] == pytest.approx(0.5)
    assert cost["unit"] == "USD"
    assert "0.25" in cost["provenance"]
    assert "synthetic sizing row" in cost["provenance"]
    serialized = json.dumps(result)
    assert "RAW_DIFF_CONTENT_SENTINEL" not in serialized


def test_shadow_plan_invalid_sizing_result_is_treated_as_no_valid_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path, 401)
    result = _plan(tmp_path, base, head, sizing=_sizing(measured_parts=0))
    assert result["status"] == "no_valid_sizing"
    assert result["runnable_plan"] is None
    assert result["predicted"]["completion"]["value"] is None
    assert "invalid" in result["predicted"]["completion"]["provenance"]


def test_shadow_plan_binds_version_pr_base_head_diff_binding_and_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    repo, base, head = _repo_with_hunks(tmp_path, 401)
    first = _plan(tmp_path, base, head)
    assert first["schema_version"] == 1
    assert first["kind"] == "mergecraft-split-shadow-plan"
    assert first["change_id"] == "acme/demo#7"
    assert first["pull_request"] == {"repo": "acme/demo", "number": 7}
    assert first["base"]["sha"] == base
    assert first["head"]["sha"] == head
    assert first["merge_base"] == base
    assert len(first["diff"]["sha256"]) == 64
    assert first["diff"]["hunks_total"] == 401
    assert first["binding"] == _BINDING
    policy = first["configuration"]["splitReview"]
    assert policy["mode"] == "shadow"
    assert policy["threshold"]["hunks"] == 400
    assert policy["maxParts"] == 20
    assert policy["maxRuns"] == 24
    assert policy["carry"] == "off"
    assert policy["sizing"] == ".mergecraft/split-sizing.json"

    repo.write("src/late.py", "late change\n")
    moved = repo.commit("moved head")
    later = _plan(tmp_path, base, moved)
    assert later["head"]["sha"] == moved
    assert later["diff"]["sha256"] != first["diff"]["sha256"]


def test_shadow_plan_uses_base_policy_and_ignore_rules_not_the_head_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    host_config = _config(extra="    maxParts: 4\n  ignorePaths:\n    - ignored.py\n")
    repo, base, head = _repo_with_hunks(
        tmp_path,
        401,
        config=host_config,
        head_extra={
            "ignored.py": "".join(f"ignored {n}\n" for n in range(500)),
            ".mergecraft/config.yaml": _config(mode="manual", extra="  ignorePaths: []\n"),
        },
    )
    assert repo.git("rev-parse", "HEAD") == head
    result = _plan(tmp_path, base, head)
    assert result["configuration"]["splitReview"]["mode"] == "shadow"
    assert result["configuration"]["splitReview"]["maxParts"] == 4
    assert result["diff"]["ignored_paths"] == ["ignored.py"]
    assert result["diff"]["hunks_total"] == 402
    assert result["policy"]["qualifies"] is True


def test_shadow_plan_requires_a_binding_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path, 401)
    with pytest.raises(split_review.SplitReviewError, match="binding"):
        _planner()(
            repo="acme/demo",
            pr=7,
            base=base,
            head=head,
            binding={key: value for key, value in _BINDING.items() if key != "action_image"},
        )
