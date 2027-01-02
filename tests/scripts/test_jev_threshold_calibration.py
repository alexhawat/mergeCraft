"""Offline-only synthetic fixtures for Jev threshold fitting and provenance checks."""

from __future__ import annotations

import json
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
import yaml

from mergecraft.config import settings
from mergecraft.config.settings import JevSettings, RepoSettings
from mergecraft.jev.policy import bucket_confidence

MODEL = "jev-1.13.0"
OTHER = "fixture-2.0"
LIKELY = "unit/v1.likely"
CERTAIN = "unit/v1.certain"
CANDIDATE = "thresholdsByModel.candidate.yaml"
MANIFEST: dict[str, Any] = {
    "provenance": "human-adjudicated",
    "rater_ids": ["fixture-a", "fixture-b"],
    "label_status": "unanimous",
    "agent_seeded": False,
}
Row = dict[str, Any]


def _rows(n: int = 60, model: str = MODEL, low: float = 0.3, high: float = 0.7) -> list[Row]:
    return [
        {
            "id": f"{model}-{i}",
            "model": model,
            "score": i / n,
            "label": "suppress" if i / n < low else "keep" if i / n < high else "escalate",
            "adjudication": {"adjudicated_by": "human", "at": "2026-01-01T00:00:00Z"},
        }
        for i in range(n)
    ]


def _run(folder: Path, rows: list[Row], *options: str, manifest: Row = MANIFEST) -> int:
    folder.mkdir(exist_ok=True)
    source = folder / "fixture.jsonl"
    source.write_text("\n".join(map(json.dumps, [manifest, *rows])), encoding="utf-8")
    try:
        tool = import_module("scripts.jev_threshold_calibration")
    except ModuleNotFoundError as exc:
        raise AssertionError("offline calibration command unavailable") from exc
    return tool.main([str(source), "--out", str(folder), *options])


def _report(folder: Path) -> Row:
    return json.loads((folder / "report.json").read_bytes())


def test_existing_policy_falls_back_to_shared_floors() -> None:
    jev = JevSettings.model_validate({"thresholdsByModel": {OTHER: {LIKELY: 0.3}}})
    assert jev.threshold(LIKELY, model=OTHER) == 0.3
    assert jev.threshold(CERTAIN, model=OTHER) == 0.9
    assert jev.threshold(LIKELY, model="unknown") == 0.6
    assert bucket_confidence(0.5, settings=RepoSettings(jev=jev)) == "possible"


@pytest.mark.parametrize("change", [{"agent_seeded": True}, {"provenance": "agent-seeded"}])
def test_refuses_agent_seeded_labels_with_exit_2(tmp_path: Path, change: Row) -> None:
    assert _run(tmp_path, _rows(), manifest=MANIFEST | change) == 2
    assert not (tmp_path / CANDIDATE).exists()


@pytest.mark.parametrize(
    "change",
    [
        {"rater_ids": []},
        {"rater_ids": ["one"]},
        {"rater_ids": ["one", " "]},
        {"rater_ids": ["one", "@ONE"]},
        {"label_status": "agent-generated"},
        {"agent_seeded": 0},
    ],
)
def test_refuses_missing_rater_or_self_labelled_status(tmp_path: Path, change: Row) -> None:
    assert _run(tmp_path, _rows(), manifest=MANIFEST | change) == 2
    assert not (tmp_path / "report.json").exists()


@pytest.mark.parametrize(
    "change",
    [
        {"id": MODEL + "-1"},
        {"model": "jev-latest"},
        {"label": "drop"},
        {"score": True},
        {"score": 1.01},
        {"score": float("nan")},
        {"adjudication": None},
        {"adjudication": {"adjudicated_by": "llm", "at": "2026-01-01T00:00:00Z"}},
        {"provenance": "agent-seeded"},
    ],
)
def test_refuses_bad_row_even_under_valid_manifest(tmp_path: Path, change: Row) -> None:
    rows = _rows()
    rows[0].update(change)
    assert _run(tmp_path, rows) == 2
    assert not (tmp_path / CANDIDATE).exists()


def test_small_keep_class_refuses_calibrated_status(tmp_path: Path) -> None:
    assert _run(tmp_path, _rows(40, low=9 / 40, high=13 / 40)) == 0
    report = _report(tmp_path)
    assert report["calibrated"] is False
    model = report["models"][MODEL]
    assert model["counts"] == {"keep": 4, "suppress": 9, "escalate": 27}
    assert model["reason"] == "insufficient_class_support"
    assert model["status"] == "insufficient-data"
    assert yaml.safe_load((tmp_path / CANDIDATE).read_bytes()) == {}


def test_deterministic_seed_and_disjoint_halves(tmp_path: Path) -> None:
    rows = _rows(61)
    assert _run(tmp_path, rows) == 0
    first = (tmp_path / "report.json").read_bytes()
    assert _run(tmp_path, rows[::-1]) == 0
    assert (tmp_path / "report.json").read_bytes() == first
    report = _report(tmp_path)
    splits = report["models"][MODEL]["splits"]
    assert len(splits) == 50
    assert splits[0]["train_ids"] != splits[1]["train_ids"]
    labels = {row["id"]: row["label"] for row in rows}
    sizes, overlaps, covered, imbalance = [], [], [], []
    for split in splits:
        train, test = set(split["train_ids"]), set(split["test_ids"])
        sizes.append((len(train), len(test)))
        overlaps.append(train & test)
        covered.append(train | test)
        for label in set(labels.values()):
            imbalance.append(
                abs(sum(labels[i] == label for i in train) - sum(labels[i] == label for i in test))
            )
    assert sizes == [(30, 31)] * 50
    assert overlaps == [set()] * 50
    assert covered == [set(labels)] * 50
    assert max(imbalance) <= 1
    assert (
        _run(
            tmp_path / "refused",
            rows,
            "--verified-sha256",
            report["dataset_sha256"],
            manifest=MANIFEST | {"agent_seeded": True},
        )
        == 2
    )
    assert _run(tmp_path / "synthetic", rows, manifest=MANIFEST | {"provenance": "synthetic"}) == 2


def test_recovers_planted_threshold_and_beats_baseline_on_heldout(tmp_path: Path) -> None:
    rows = _rows(200) + _rows(200, OTHER, 0.6, 0.9)
    assert _run(tmp_path, rows) == 0
    report = _report(tmp_path)
    assert report["calibrated"] is False
    assert report["label_provenance"] == {"human": 400}
    assert report["models"][OTHER]["cutoffs"] == {LIKELY: 0.6, CERTAIN: 0.9}
    model = report["models"][MODEL]
    assert model["cutoffs"] == pytest.approx({LIKELY: 0.3, CERTAIN: 0.7}, abs=0.025)
    assert model["accuracy_delta"]["mean"] > 0.4
    assert model["candidate"]["kappa"]["mean"] > 0.9
    actual, expected = [], []
    for split in model["splits"]:
        scores = [row for row in rows if row["id"] in split["test_ids"]]
        for name, floors in [
            ("baseline", JevSettings().thresholds),
            ("candidate", split["cutoffs"]),
        ]:
            predictions = [
                "escalate"
                if row["score"] >= floors[CERTAIN]
                else "keep"
                if row["score"] >= floors[LIKELY]
                else "suppress"
                for row in scores
            ]
            hits = sum(pred == row["label"] for pred, row in zip(predictions, scores, strict=True))
            actual.append(split[name]["accuracy"])
            expected.append(hits / len(scores))
    assert len(actual) == 100
    assert actual == expected


def test_degenerate_constant_scores_report_none_for_undefined_pr(tmp_path: Path) -> None:
    assert _run(tmp_path, [row | {"score": 0.4} for row in _rows()]) == 0
    report = _report(tmp_path)
    model = report["models"][MODEL]
    assert model["reason"] == "constant_scores"
    assert model["baseline"]["keep_precision"]["mean"] is None
    assert model["baseline"]["keep_recall"]["mean"] == 0
    assert report["calibrated"] is False
    assert "NaN" not in json.dumps(report)


def test_candidate_validates_against_jev_settings_and_preserves_defaults(tmp_path: Path) -> None:
    source = Path(settings.__file__)
    before = source.read_bytes()
    defaults = JevSettings().thresholds.copy()
    assert _run(tmp_path, _rows()) == 0
    raw = (tmp_path / CANDIDATE).read_text(encoding="utf-8")
    report = _report(tmp_path)
    assert report["dataset_sha256"] in raw
    assert str(report["seed"]) in raw
    candidate = yaml.safe_load(raw)
    assert candidate[MODEL] == report["models"][MODEL]["cutoffs"]
    jev = JevSettings.model_validate({"model": MODEL, "thresholdsByModel": candidate})
    assert bucket_confidence(0.5, settings=RepoSettings(jev=jev)) == "likely"
    assert JevSettings().thresholds == defaults
    assert JevSettings().thresholds_by_model == {}
    assert source.read_bytes() == before


def test_verified_digest_and_paired_margin_required(tmp_path: Path) -> None:
    rows = _rows()
    assert _run(tmp_path, rows) == 0
    digest = _report(tmp_path)["dataset_sha256"]
    assert _run(tmp_path, rows, "--verified-sha256", digest) == 0
    report = _report(tmp_path)
    assert report["calibrated"] is True
    stats = report["models"][MODEL]["accuracy_delta"]
    assert stats["min"] <= stats["p5"] <= stats["mean"] <= stats["p95"] <= stats["max"]
    assert stats["sd"] > 0
    assert _run(tmp_path, rows, "--verified-sha256", digest, "--min-improvement", "1") == 0
    assert _report(tmp_path)["calibrated"] is False
    assert _run(tmp_path, rows[:-1], "--verified-sha256", digest) == 2


def test_single_rater_and_smoke_splits_are_exploratory(tmp_path: Path) -> None:
    manifest = MANIFEST | {"provenance": "human-expert-labels", "rater_ids": ["fixture"]}
    assert _run(tmp_path, _rows(), "--min-per-class", "2", "--splits", "3", manifest=manifest) == 0
    report = _report(tmp_path)
    assert report["status"] == "exploratory"
    assert report["min_class_warning"] is True
    assert len(report["models"][MODEL]["splits"]) == 3
    assert report["calibrated"] is False


def test_split_floors_are_fitted_only_on_train_rows(tmp_path: Path) -> None:
    rows = _rows(100)
    assert _run(tmp_path, rows) == 0
    splits = _report(tmp_path)["models"][MODEL]["splits"]
    # For these ordered, separable classes both shared floors are too high.
    # The closest optimal grid point is the lowest positive training score.
    expected = [
        {
            key: min(
                row["score"]
                for row in rows
                if row["id"] in split["train_ids"] and row["label"] == label
            )
            for key, label in ((LIKELY, "keep"), (CERTAIN, "escalate"))
        }
        for split in splits
    ]
    assert len(expected) == 50
    assert [split["cutoffs"] for split in splits] == expected


def test_exploratory_report_cannot_be_promoted_by_attestation(tmp_path: Path) -> None:
    manifest = MANIFEST | {"provenance": "human-expert-labels", "rater_ids": ["fixture"]}
    assert _run(tmp_path, _rows(), manifest=manifest) == 0
    digest = _report(tmp_path)["dataset_sha256"]
    assert _run(tmp_path, _rows(), "--verified-sha256", digest, manifest=manifest) == 0
    report = _report(tmp_path)
    assert report["calibrated"] is False
    assert report["models"][MODEL]["calibrated"] is False


@pytest.mark.parametrize("change", [{"rater_ids": ["agent", "person"]}, {"agent_seeded": None}])
def test_unverifiable_manifest_is_refused(tmp_path: Path, change: Row) -> None:
    assert _run(tmp_path, _rows(), manifest=MANIFEST | change) == 2
    assert not (tmp_path / CANDIDATE).exists()
