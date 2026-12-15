"""``--synthetic-review`` is accepted only for a fully synthetic campaign.

The dry run needs the campaign runner to work without provider credentials and
without calling a real review. The flag substitutes the builder's deterministic
stub review, but only when the protocol is marked synthetic and the campaign id
and every case id carry the ``synthetic-`` prefix. It must never widen the
release gate: a synthetic tree stays unpublishable.

Synthetic fixtures only: ``tests/evals/fixtures/synthetic_campaign/``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from tests.evals.fixtures.synthetic_campaign import build, write_runs

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _mark_protocol_synthetic(protocol_path: Path) -> None:
    protocol = json.loads(protocol_path.read_text(encoding="utf-8"))
    protocol["synthetic"] = True
    protocol_path.write_text(json.dumps(protocol, indent=2) + "\n", encoding="utf-8")


def _run(protocol_path: Path, results_dir: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "evals.repeated_detection",
            "run",
            str(protocol_path),
            str(results_dir),
            *extra,
        ],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_synthetic_review_refuses_a_non_synthetic_protocol(tmp_path: Path) -> None:
    campaign = build(tmp_path / "campaign", clean=4, defective=4, synthetic=False)
    result = _run(campaign.protocol_path, campaign.results_dir, "--synthetic-review")
    assert result.returncode == 1, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "synthetic protocol" in output, output
    assert not campaign.results_dir.exists()
    assert not (campaign.root / "seals.json").exists()
    assert not (campaign.root / "attempts.jsonl").exists()


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_synthetic_review_refuses_non_synthetic_ids_even_when_protocol_is_marked(
    tmp_path: Path,
) -> None:
    campaign = build(tmp_path / "campaign", clean=4, defective=4, synthetic=False)
    _mark_protocol_synthetic(campaign.protocol_path)
    result = _run(campaign.protocol_path, campaign.results_dir, "--synthetic-review")
    assert result.returncode == 1, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "synthetic protocol" in output, output
    assert not campaign.results_dir.exists()
    assert not (campaign.root / "seals.json").exists()
    assert not (campaign.root / "attempts.jsonl").exists()


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_synthetic_review_marks_every_result_as_synthetic(tmp_path: Path) -> None:
    from evals.repeated_detection import summarize_campaign

    campaign = build(tmp_path / "campaign", clean=4, defective=4)
    _mark_protocol_synthetic(campaign.protocol_path)
    result = _run(campaign.protocol_path, campaign.results_dir, "--synthetic-review")
    assert result.returncode == 0, result.stdout + result.stderr
    result_files = sorted(
        path
        for path in campaign.results_dir.glob("repeat-*.json")
        if not path.name.endswith(".receipt.json")
    )
    assert len(result_files) == 6
    payloads = [json.loads(path.read_text(encoding="utf-8")) for path in result_files]
    assert all(payload.get("synthetic") is True for payload in payloads)
    summary = summarize_campaign(campaign.protocol_path, campaign.results_dir)
    assert summary["synthetic"] is True
    providers = summary["providers"]
    assert isinstance(providers, list)
    assert len(providers) == 2


def test_the_release_gate_still_refuses_a_synthetic_tree(tmp_path: Path) -> None:
    from mergecraft.evals.release import check_published_detection

    campaign = build(tmp_path / "campaign", clean=30, defective=30)
    write_runs(campaign)
    check = check_published_detection(campaign.root)
    assert not check.passed
    assert check.reason == "synthetic campaign input cannot be published"
