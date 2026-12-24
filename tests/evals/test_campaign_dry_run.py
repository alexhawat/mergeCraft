"""The campaign dry run drives the runbook's commands on a synthetic campaign.

The runbook commands are read from ``docs/live-captures-and-campaign.md``
and run in order against a synthetic campaign at the release bar's size. The
run must end on the gate's final synthetic refusal, write only outside the
checkout, and leave the tracked tree unchanged. Every runbook defect found while
reproducing the manual run is pinned here with the step that fixes it.

Synthetic fixtures only: nothing this module runs is a review-quality result.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_REFUSAL = "synthetic campaign input cannot be published"
_CAMPAIGN_ID = "synthetic-campaign-001"


@dataclass(frozen=True)
class _DryRun:
    """One completed dry-run invocation and the tree state around it."""

    out: Path
    result: subprocess.CompletedProcess[str]
    status_before: str
    status_after: str


def _git_status() -> str:
    proc = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return proc.stdout


def _run(out: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "evals.campaign_dry_run", str(out), *extra],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )


@pytest.fixture(scope="module")
def dry_run(tmp_path_factory: pytest.TempPathFactory) -> _DryRun:
    out = tmp_path_factory.mktemp("dry-run") / "out"
    before = _git_status()
    result = _run(out)
    after = _git_status()
    return _DryRun(out=out, result=result, status_before=before, status_after=after)


def _output_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
    return [line.strip() for line in (result.stdout + result.stderr).splitlines() if line.strip()]


def test_the_dry_run_ends_on_the_gate_synthetic_refusal(dry_run: _DryRun) -> None:
    assert dry_run.result.returncode == 0, dry_run.result.stdout + dry_run.result.stderr
    assert _output_lines(dry_run.result)[-1] == _REFUSAL


def test_the_dry_run_writes_at_the_release_bar_outside_the_checkout(dry_run: _DryRun) -> None:
    assert dry_run.result.returncode == 0, dry_run.result.stdout + dry_run.result.stderr
    campaign = dry_run.out / "evals" / "campaigns" / _CAMPAIGN_ID
    results = dry_run.out / "evals" / "results" / "campaigns" / _CAMPAIGN_ID
    manifest = json.loads((campaign / "manifest.json").read_text(encoding="utf-8"))
    cases = json.loads((campaign / "cases.json").read_text(encoding="utf-8"))
    assert manifest["expected_case_count"] == 60
    assert len(manifest["cases"]) == 60
    assert len(cases["cases"]) == 61  # 60 included + one excluded candidate
    summary = json.loads((results / "summary.json").read_text(encoding="utf-8"))
    assert summary["case_count"] == 60
    assert summary["synthetic"] is True
    assert (results / "report.md").is_file()


def test_the_dry_run_leaves_git_status_unchanged(dry_run: _DryRun) -> None:
    assert dry_run.result.returncode == 0, dry_run.result.stdout + dry_run.result.stderr
    assert dry_run.status_after == dry_run.status_before
    assert "evals/campaigns" not in dry_run.status_after
    assert "evals/results/campaigns" not in dry_run.status_after


def test_an_out_inside_the_checkout_exits_2_and_writes_nothing() -> None:
    inside = _REPO_ROOT / f".dry-run-inside-{uuid.uuid4().hex}"
    try:
        result = _run(inside)
        assert result.returncode == 2, result.stdout + result.stderr
        assert not inside.exists()
    finally:
        shutil.rmtree(inside, ignore_errors=True)


def test_a_published_campaign_id_exits_2_and_writes_nothing(tmp_path: Path) -> None:
    out = tmp_path / "out"
    result = _run(out, "--campaign-id", "published")
    assert result.returncode == 2, result.stdout + result.stderr
    assert not out.exists()


@pytest.mark.parametrize(
    "campaign_id",
    ["synthetic-../escape", "synthetic-bad/name", "synthetic-$(touch pwned)"],
)
def test_an_unsafe_campaign_id_exits_2_and_writes_nothing(tmp_path: Path, campaign_id: str) -> None:
    out = tmp_path / "out"
    result = _run(out, "--campaign-id", campaign_id)
    assert result.returncode == 2, result.stdout + result.stderr
    assert not out.exists()
    assert not (tmp_path / "pwned").exists()


def test_an_out_path_with_spaces_is_quoted(tmp_path: Path) -> None:
    out = tmp_path / "out with spaces"
    result = _run(out)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _output_lines(result)[-1] == _REFUSAL


def test_the_runbook_step_pins_the_frozen_receipt_hash_in_the_manifest(
    dry_run: _DryRun,
) -> None:
    """The manual run found no runbook step to pin the receipt printed by freeze."""
    assert dry_run.result.returncode == 0, dry_run.result.stdout + dry_run.result.stderr
    lines = _output_lines(dry_run.result)
    assert any("adjudication-freeze" in line for line in lines)
    assert any("pin-receipt" in line for line in lines), (
        "the runbook must pin the printed adjudication-freeze receipt hash in the manifest "
        "and refresh the protocol's campaign hash"
    )
    campaign = dry_run.out / "evals" / "campaigns" / _CAMPAIGN_ID
    manifest = json.loads((campaign / "manifest.json").read_text(encoding="utf-8"))
    receipt = campaign / manifest["detection_label_receipt_path"]
    assert receipt.is_file()
    assert (
        manifest["detection_label_receipt_sha256"]
        == hashlib.sha256(receipt.read_bytes()).hexdigest()
    )


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_dry_run_draws_each_class_from_its_population(dry_run: _DryRun) -> None:
    campaign = dry_run.out / "evals" / "campaigns" / _CAMPAIGN_ID
    samples = json.loads((campaign / "manifest.json").read_text(encoding="utf-8"))["samples"]
    draws = [line for line in _output_lines(dry_run.result) if "detection-draw" in line]
    assert [line.rsplit("SIZE=", 1)[-1] for line in draws] == [str(row["size"]) for row in samples]


@pytest.mark.xfail(reason="green after W3", strict=True)
@pytest.mark.parametrize("field", ["seed", "size", "population"])
def test_a_draw_that_differs_from_the_recorded_sample_fails_the_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    from evals import campaign_dry_run

    run_command = campaign_dry_run._run_command

    def drifted(command: str, *, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        proc = run_command(command, env=env)
        if "detection-draw" in command:
            sample: dict[str, Any] = json.loads(proc.stdout)
            sample[field] = sample[field][1:] if field == "population" else sample[field] + 1
            proc.stdout = json.dumps(sample)
        return proc

    monkeypatch.setattr(campaign_dry_run, "_run_command", drifted)
    with pytest.raises(campaign_dry_run.DryRunError, match=f"another {field}"):
        campaign_dry_run.run_dry_run(tmp_path / "out")


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_a_runbook_without_the_draw_command_fails_the_dry_run(tmp_path: Path) -> None:
    from evals import campaign_dry_run

    text = campaign_dry_run.RUNBOOK_PATH.read_text(encoding="utf-8")
    runbook = tmp_path / "runbook.md"
    runbook.write_text(text.replace("detection-draw", "detection-other"), encoding="utf-8")
    with pytest.raises(campaign_dry_run.DryRunError, match="detection-draw"):
        campaign_dry_run.run_dry_run(tmp_path / "out", runbook_path=runbook)
