"""Offline interlocks for the live campaign driver."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from evals import campaign_coordinator as cc


def _write(path: Path, **fields: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fields), encoding="utf-8")


def _approve(root: Path, status: dict[str, Any]) -> None:
    gate = status["gate"]
    _write(root / "approvals" / f"{gate}.json", gate=gate, digest=status["digest"], approved=True)


def test_default_is_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Path] = []
    monkeypatch.setattr(cc, "run_dry_run", calls.append)
    monkeypatch.setattr(cc, "_live", lambda *_: pytest.fail("live dispatch"))
    assert cc.advance(tmp_path)["gate"] == "simulation_complete"
    assert cc.advance(tmp_path)["gate"] == "simulation_complete"
    assert calls == [tmp_path / "rehearsal"]
    assert not (tmp_path / "inputs").exists()


def test_writer_lock(tmp_path: Path) -> None:
    with cc._lock(tmp_path), pytest.raises(BlockingIOError):
        cc.advance(tmp_path)


def test_approval_scope(tmp_path: Path) -> None:
    book = cc.Journal(tmp_path, "revision")
    with pytest.raises(cc.Pause):
        book.approve("G1", "proposal")
    status = cc.status(tmp_path)
    assert status["gate"] == "G1"
    assert "proposal" not in json.dumps(status)
    _approve(tmp_path, status)
    book.approve("G1", "proposal")
    with pytest.raises(ValueError, match=r"approved scope"):
        book.approve("G1", "different proposal")
    with pytest.raises(ValueError, match=r"revision"):
        cc.Journal(tmp_path, "changed")
    (tmp_path / "approvals/G1.json").unlink()
    with pytest.raises(ValueError, match=r"missing authorization"):
        book.approve("G1", "proposal")


def test_unknown_pilot_outcome_never_retried(tmp_path: Path) -> None:
    book = cc.Journal(tmp_path, "revision")
    with pytest.raises(TimeoutError):
        book.once("pilot0", "patch", lambda: (_ for _ in ()).throw(TimeoutError()))
    resumed = cc.Journal(tmp_path, "revision")
    with pytest.raises(ValueError, match=r"uncertain prior execution"):
        resumed.once("pilot0", "patch", lambda: pytest.fail("ambiguous retry"))
    assert resumed.once("pilot1", "patch", lambda: 5) == 5
    assert cc.Journal(tmp_path, "revision").once("pilot1", "patch", lambda: 10) == 5


def _matrix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> tuple[cc.Matrix, list[str]]:
    from evals.tests.test_repeated_detection import _protocol

    from mergecraft.evals.live_run import ReviewOutcome, ReviewRunFailed

    book = cc.Journal(tmp_path, "revision")
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    proto, _ = _protocol(inputs)
    contents = cc._read(proto)
    manifest = inputs / contents["campaign_manifest"]
    pins = cc._read(manifest)
    pins.update(max_attempts_per_case=3, total_campaign_spend_ceiling_usd=25)
    _write(manifest, **pins)
    contents["campaign_sha256"] = cc._sha(manifest)
    _write(proto, **contents)
    monkeypatch.setattr(cc.runner, "has_credentials_for_slug", lambda _: True)
    monkeypatch.setattr("mergecraft.evals.benchmark.git_tracked_tree_clean", lambda: True)
    seen: list[str] = []

    def fake(_model: str, _budget: Any, _campaign: Any, _spend: Any, obs: Any) -> Any:
        def review(case: Any) -> ReviewOutcome:
            seen.append(case.case_id)
            if failure != "unknown":
                obs.recorded_costs[case.case_id] = 0.1
            if failure == "model":
                raise ReviewRunFailed("evidence does not match the pinned model")
            if failure == "outage" and len(seen) <= 3:
                raise ReviewRunFailed("unavailable")
            if failure == "persistent" and case.case_id == "case-1":
                raise ReviewRunFailed("unavailable")
            obs.single_attempt_cases.append(case.case_id)
            return ReviewOutcome(findings=[], cost_usd=0.1)

        return review

    monkeypatch.setattr(cc.runner, "_review_fn", fake)
    return cc.Matrix(book, cc.Limits(per_review=1, ceiling=25, external_limits=True), 18), seen


@pytest.mark.parametrize("failure", ["unknown", "model"])
def test_unverified_attempt_stops_before_next_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    matrix, seen = _matrix(tmp_path, monkeypatch, failure)
    with pytest.raises(ValueError, match=r"unknown cost|unverified dispatch"):
        matrix.run()
    assert len(seen) == 1
    with pytest.raises(ValueError, match=r"unknown cost|unverified dispatch"):
        matrix.run()
    assert len(seen) == 1


def test_three_distinct_failures_and_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix, seen = _matrix(tmp_path, monkeypatch, "outage")
    with pytest.raises(cc.Pause):
        matrix.run()
    assert len(set(seen)) == len(seen) == 3
    _approve(tmp_path, cc.status(tmp_path))
    matrix.run()
    assert len(seen) == 21
    assert matrix.ledger["retries"] == 3
    assert matrix.ledger["reported"] == pytest.approx(2.1)
    matrix.run()
    assert len(seen) == 21
    receipt = next(matrix.runs.glob("*.receipt.json"))
    receipt.write_text("{}")
    with pytest.raises(ValueError, match=r"Field required"):
        matrix.run()


def test_exhausted_slots_never_repeat_successes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix, seen = _matrix(tmp_path, monkeypatch, "persistent")
    counts = []
    for _ in range(2):
        with pytest.raises(cc.Pause):
            matrix.run()
        counts.append((seen.count("case-1"), seen.count("case-2")))
        _approve(tmp_path, cc.status(tmp_path))
    assert counts == [(6, 6), (12, 6)]
    with pytest.raises(ValueError, match="max_attempts"):
        matrix.run()
    assert counts == [(6, 6), (12, 6)]
    with pytest.raises(ValueError, match="max_attempts"):
        matrix.run()
    # Stop on the first exhausted slot, even if other retries are queued.
    assert len(seen) == 18 + 6 + 1


def test_live_gates_and_pilot_scope(  # honesty: allow text-only exercises advance with simulated approvals and billing
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evals import campaign_hitl, campaign_preflight, campaign_publish

    root = tmp_path
    effects: list[str] = []
    monkeypatch.setattr(cc, "run_dry_run", lambda _: effects.append("rehearse"))
    monkeypatch.setattr(cc, "_git", lambda *args: "" if args[0] == "status" else "revision")
    _write(
        root / "campaign.json",
        models=["a/1", "b/2"],
        reviewers={"alice": 1, "bob": 2},
        endpoint="https://example.org",
        workflow_digest=campaign_hitl.WORKFLOW["digest"],
    )
    _write(
        root / "preflight/proposal.json",
        digest="approval",
        ready=True,
        rules={"clean_cases": 36, "defective_cases": 48},
    )
    monkeypatch.setattr(campaign_hitl.CampaignHitl, "check", lambda self: effects.append("check"))
    inputs = root / "inputs"

    def draw(_root: Path, _digest: str) -> str:
        effects.append("draw")
        _write(inputs / "cases.json", cases=[])
        _write(inputs / "selection.json")
        return "sheet"

    monkeypatch.setattr(campaign_preflight, "draw", draw)
    monkeypatch.setattr(campaign_preflight, "verify_draw", lambda _: "sheet")

    def collect(*args: Any, **kwargs: Any) -> dict[str, Any]:
        for path in (*cc._labels(inputs), inputs / "resolution.json"):
            _write(path)
        return {"state": "complete"}

    monkeypatch.setattr(campaign_hitl.CampaignHitl, "advance", collect)
    monkeypatch.setattr(cc, "_qualify", lambda *_: 504)

    def review(case: Path, output: Path, model: str, *args: Any) -> dict[str, Any]:
        effects.append(model)
        _write(output / "packet.json", model=model)
        return {
            "model": model,
            "requested": model,
            "cost": 0.1,
            "fallback": False,
            "attempts": 1,
            "digest": cc._tree(output),
        }

    monkeypatch.setattr(cc, "_pilot_review", review)
    pilot = root / "pilot"
    _write(pilot / "limits.json", per_review=1, ceiling=4, external_limits=True)
    for i, name in enumerate(("a", "b")):
        case = pilot / name
        _write(case / "source.json", pull_url=f"https://github.com/org/project/pull/{i + 1}")
        (case / "repo").mkdir()
        (case / "task.patch").write_text(
            "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-x\n+y\n"
        )
    patch = pilot / "a/task.patch"
    original = patch.read_text()
    patch.write_text(original.replace(".py", ".php"))

    def live() -> dict[str, Any]:
        return cc.advance(root, live=True)

    g1 = live()
    assert g1["gate"] == "G1"
    assert effects == ["rehearse"]
    _approve(root, g1)
    g2 = live()
    assert g2["gate"] == "G2"
    assert effects == ["rehearse", "check", "draw"]
    _approve(root, g2)
    with pytest.raises(ValueError, match=r"outside campaign|uncertain file"):
        live()
    patch.write_text(original)
    pilot_status = live()
    assert pilot_status["gate"] == "G3-pilot"
    assert len(effects) == 3
    _approve(root, pilot_status)
    assert live()["proposed"] == 0.2
    assert effects[3:] == ["a/1", "b/2"] * 2
    _write(root / "full.json", per_review=1, ceiling=503, external_limits=True)
    with pytest.raises(ValueError, match=r"reservation"):
        live()
    _write(root / "full.json", per_review=1, ceiling=504, external_limits=True)
    full = live()
    assert full["gate"] == "G3-full"
    _approve(root, full)
    monkeypatch.setattr(cc, "_freeze_live", lambda *_: cc._tree(inputs))
    monkeypatch.setattr(cc.Matrix, "run", lambda _: None)
    monkeypatch.setattr(campaign_publish, "prepare", lambda _: "stage")

    def publish(*args: Any) -> str:
        effects.append("publish")
        return "url"

    monkeypatch.setattr(campaign_publish, "publish", publish)
    monkeypatch.setattr(campaign_publish, "monitor", lambda *_: "await_promotion")
    g4 = live()
    assert g4["gate"] == "G4"
    assert len(effects) == 7
    _approve(root, g4)
    assert live()["gate"] == "await_promotion"
    assert live()["gate"] == "await_promotion"
    assert effects.count("publish") == 1
    _write(inputs / "resolution.json", tampered=True)
    with pytest.raises(ValueError, match=r"settlement drift"):
        live()


def test_file_draw_to_frozen_protocol(  # honesty: allow text-only runs the file handoff and inspects the generated protocol
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.evals import test_campaign_preflight as fixture

    from evals import campaign_preflight as cp

    book = cc.Journal(tmp_path, "revision")
    fixture._config(tmp_path, [f"org/{n}" for n in range(12)])
    monkeypatch.setattr(cp, "select_repository", fixture._population)
    monkeypatch.setattr(fixture.Candidate, "patch", fixture._patch)
    monkeypatch.setattr(cc.campaign_builder, "write_context", fixture._context)
    proposal = cp.probe(tmp_path, github=fixture.Projects())
    sheet = cp.draw(tmp_path, proposal["digest"])
    config = cc.Config(mode="file", models=["a/1", "b/2"], reviewers={"alice": 1, "bob": 2})
    folder = tmp_path / "submissions"
    inputs = tmp_path / "inputs"
    answers: dict[str, Any] = {}
    for i, patch in enumerate(sorted(inputs.glob("cases/*/task.patch"))):
        path = patch.read_text().split("+++ b/")[1].split("\n")[0]
        answers[patch.parent.name] = (
            {"class": "clean", "locations": []}
            if i < 36
            else {"class": "defective", "locations": [path + ":1"]}
        )
    for alias, file in zip(config.reviewers, cc._labels(folder), strict=True):
        _write(file, rater=alias, cases=answers, labeled_at="2025-01-01T00:00:00Z")
    with pytest.raises(cc.Pause):
        cc._file_mode(book, config)
    _write(folder / "resolution.json", **cc._read(folder / "template.json"))
    cc._file_mode(book, config)
    assert cc._qualify(book, config) == 504
    frozen = cc._freeze_live(
        book, config, cc.Limits(per_review=0.5, ceiling=252, external_limits=True)
    )
    assert cp.verify_draw(tmp_path) == sheet
    assert cc._tree(inputs) == frozen


@pytest.mark.parametrize("stage", ["draw", "labels", "validate", "freeze", "prepare", "publish"])
@pytest.mark.parametrize("crash", ["intent", "effect", "receipt"])
def test_crash_reconciles_without_duplicate_effect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, crash: str
) -> None:
    book = cc.Journal(tmp_path, "revision")
    effects: list[str] = []

    def perform() -> str:
        effects.append(stage)
        if crash == "effect":
            raise InterruptedError
        return "receipt"

    def interrupt() -> None:
        cc.Journal.save(book)
        if ("receipt" in book.entries[stage]) == (crash == "receipt") and crash != "effect":
            raise InterruptedError

    monkeypatch.setattr(book, "save", interrupt)
    with pytest.raises(InterruptedError):
        book.once(stage, "scope", perform)
    resumed = cc.Journal(tmp_path, "revision")

    def reconcile() -> str:
        return "receipt" if effects else perform()

    assert resumed.once(stage, "scope", perform, reconcile=reconcile) == "receipt"
    assert effects == [stage]
