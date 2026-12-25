"""The published-detection gate checks what it is told against what was recorded.

Four rules, each refused through ``mergecraft eval gate
--require-published-detection``:

* every number the summary states is recomputed from the per-case records the
  run result sets list with their SHA-256 (counts exactly, ratios to 1e-9);
* the two label sets and the resolution carry a seal (canonical-content SHA-256
  and ``sealed_at``) that the campaign records before the first run; a late
  resolution is a second sealed file that names the first and only settles
  cases where the two sealed label sets differ;
* every case's ``selected_by`` is ``sample:<seed>:<population-sha256>:<n>`` and
  the cases are exactly ``random.Random(seed).sample(sorted(population), n)``
  minus the recorded exclusions;
* every review attempt is in the campaign's attempt log, the kept run of a case
  is its last attempt, and no case exceeds ``max_attempts_per_case``.

Every tree is built in ``tmp_path`` by the shared builder; nothing here is a
result. The canonical-content hash is recomputed here independently of the
product code: SHA-256 of the JSON re-serialised with sorted keys and compact
separators.
"""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path
from typing import Any

import pytest
from tests.evals.fixtures.synthetic_campaign import (
    MODELS,
    SyntheticCampaign,
    build,
    write_runs,
)
from typer.testing import CliRunner

from mergecraft.cli.app import app

_LATE = "2026-12-09T06:00:00Z"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canonical_sha(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _campaign(tmp_path: Path, *, synthetic: bool = True, size: int = 4) -> SyntheticCampaign:
    campaign = build(tmp_path / "campaign", clean=size, defective=size, synthetic=synthetic)
    write_runs(campaign)
    return campaign


def _gate(campaign: SyntheticCampaign) -> tuple[int, str]:
    result = CliRunner().invoke(
        app, ["eval", "gate", "--require-published-detection", str(campaign.root)]
    )
    return result.exit_code, result.stdout + result.stderr


def _refused(campaign: SyntheticCampaign, phrase: str) -> None:
    code, output = _gate(campaign)
    assert code != 0
    # The CLI wraps its output to the terminal; compare the words.
    assert " ".join(phrase.split()) in " ".join(output.split()), output


def _seals_path(campaign: SyntheticCampaign) -> Path:
    path = campaign.root / "seals.json"
    assert path.is_file(), "the campaign records the label seals before the first run"
    return path


def _attempts_path(campaign: SyntheticCampaign) -> Path:
    path = campaign.root / "attempts.jsonl"
    assert path.is_file(), "the campaign appends every review attempt to its attempt log"
    return path


def _attempts(campaign: SyntheticCampaign) -> list[dict[str, Any]]:
    lines = _attempts_path(campaign).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _write_attempts(campaign: SyntheticCampaign, events: list[dict[str, Any]]) -> None:
    _attempts_path(campaign).write_text(
        "".join(json.dumps(event, sort_keys=True) + "\n" for event in events), encoding="utf-8"
    )


def _repin_manifest(campaign: SyntheticCampaign) -> None:
    summary = _read(campaign.summary_path)
    summary["campaign_sha256"] = _sha(campaign.manifest_path)
    _write(campaign.summary_path, summary)


def _repin_receipt(campaign: SyntheticCampaign) -> None:
    manifest = _read(campaign.manifest_path)
    manifest["detection_label_receipt_sha256"] = _sha(campaign.receipt_path)
    _write(campaign.manifest_path, manifest)
    _repin_manifest(campaign)


def _repin_input(campaign: SyntheticCampaign, path: Path) -> None:
    summary = _read(campaign.summary_path)
    summary["input_result_sha256"][path.name] = _sha(path)
    _write(campaign.summary_path, summary)


def _repin_run(campaign: SyntheticCampaign, run: Path) -> None:
    receipt_path = run.with_suffix(".receipt.json")
    receipt = _read(receipt_path)
    receipt["result_sha256"] = _sha(run)
    _write(receipt_path, receipt)
    _repin_input(campaign, run)
    _repin_input(campaign, receipt_path)


def _first_run(campaign: SyntheticCampaign) -> Path:
    return campaign.results_dir / f"repeat-001-{MODELS[0].split('/', 1)[0]}.json"


def _first_defect(campaign: SyntheticCampaign) -> str:
    manifest = _read(campaign.manifest_path)
    return next(
        case["case_id"] for case in manifest["cases"] if case["provenance"]["class"] == "defective"
    )


# --- recompute ---------------------------------------------------------------


def test_a_stated_ratio_that_differs_from_the_records_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    summary = _read(campaign.summary_path)
    summary["providers"][0]["precision"] = 0.99
    _write(campaign.summary_path, summary)

    _refused(campaign, "does not match the recomputed")


def test_a_stated_count_that_differs_from_the_records_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    summary = _read(campaign.summary_path)
    summary["providers"][1]["counts"]["found"] += 1
    _write(campaign.summary_path, summary)

    _refused(campaign, "counts.found does not match the recomputed")


def test_records_rewritten_under_a_kept_summary_are_recomputed(tmp_path: Path) -> None:
    """A record rewritten with every hash re-pinned still disagrees with the summary."""
    campaign = _campaign(tmp_path)
    run = _first_run(campaign)
    result = _read(run)
    defect = _first_defect(campaign)
    row = next(row for row in result["detection"]["case_results"] if row["case_id"] == defect)
    raw = Path(row["execution_receipt"]["raw_findings_path"])
    raw.write_text('{"findings": []}\n', encoding="utf-8")
    row["execution_receipt"]["raw_findings_sha256"] = _sha(raw)
    _write(run, result)
    _repin_run(campaign, run)

    _refused(campaign, "does not match the recomputed")


def test_a_record_whose_hash_differs_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    raw = next(campaign.results_dir.glob("raw-findings/*/*.json"))
    raw.write_text('{"findings": []}\n', encoding="utf-8")

    _refused(campaign, "per-case record hash mismatch")


def test_a_missing_record_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    next(campaign.results_dir.glob("raw-findings/*/*.json")).unlink()

    _refused(campaign, "per-case record is missing")


# --- seal ----------------------------------------------------------------------


def test_a_missing_seal_record_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    _seals_path(campaign).unlink()

    _refused(campaign, "label seal record is missing")


def test_a_label_set_changed_after_its_seal_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    _seals_path(campaign)
    path = campaign.label_paths[1]
    labels = _read(path)
    labels["labeled_at"] = "2026-12-08T09:00:00Z"
    _write(path, labels)
    receipt = _read(campaign.receipt_path)
    for pin in receipt["label_sets"].values():
        if campaign.root / pin["path"] == path:
            pin["sha256"] = _sha(path)
    _write(campaign.receipt_path, receipt)
    _repin_receipt(campaign)

    _refused(campaign, "does not match its seal")


def test_a_resolution_changed_after_its_seal_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    _seals_path(campaign)
    resolution = _read(campaign.resolution_path)
    resolution["resolved_at"] = "2026-12-08T13:00:00Z"
    _write(campaign.resolution_path, resolution)
    receipt = _read(campaign.receipt_path)
    receipt["resolution"]["sha256"] = _sha(campaign.resolution_path)
    _write(campaign.receipt_path, receipt)
    _repin_receipt(campaign)

    _refused(campaign, "does not match its seal")


@pytest.mark.parametrize("target", ["label_set", "resolution"])
def test_a_seal_dated_after_the_first_run_is_refused(tmp_path: Path, target: str) -> None:
    campaign = _campaign(tmp_path)
    path = _seals_path(campaign)
    seals = _read(path)
    if target == "resolution":
        seals["resolution"]["sealed_at"] = _LATE
    else:
        next(iter(seals["label_sets"].values()))["sealed_at"] = _LATE
    _write(path, seals)

    _refused(campaign, "not sealed before the first run")


def _split_resolution(campaign: SyntheticCampaign, moved: str) -> dict[str, Any]:
    """Move one case out of the sealed resolution, re-seal it, and return the case."""
    seals_path = _seals_path(campaign)
    resolution = _read(campaign.resolution_path)
    entry = resolution["cases"].pop(moved)
    _write(campaign.resolution_path, resolution)
    receipt = _read(campaign.receipt_path)
    receipt["resolution"]["sha256"] = _sha(campaign.resolution_path)
    _write(campaign.receipt_path, receipt)
    _repin_receipt(campaign)
    seals = _read(seals_path)
    seals["resolution"]["sha256"] = _canonical_sha(resolution)
    _write(seals_path, seals)
    return dict(entry)


def _write_addendum(
    campaign: SyntheticCampaign,
    cases: dict[str, Any],
    *,
    sealed: bool,
    amends: str | None = None,
    resolved_by: str = "synthetic-rater-a",
) -> None:
    seals_path = _seals_path(campaign)
    seals = _read(seals_path)
    addendum = {
        "amends": amends if amends is not None else seals["resolution"]["sha256"],
        "resolved_by": resolved_by,
        "resolved_at": _LATE,
        "cases": cases,
    }
    path = campaign.root / "resolution-addendum.json"
    _write(path, addendum)
    if sealed:
        seals["addendum"] = {
            "path": "resolution-addendum.json",
            "sha256": _canonical_sha(addendum),
            "sealed_at": _LATE,
        }
        _write(seals_path, seals)


def _disputed(campaign: SyntheticCampaign) -> str:
    return next(
        case_id for case_id in _read(campaign.resolution_path)["cases"] if case_id.endswith("002")
    )


def test_a_resolution_outside_the_seal_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    disputed = _disputed(campaign)
    entry = _split_resolution(campaign, disputed)
    _write_addendum(campaign, {disputed: entry}, sealed=False)

    _refused(campaign, f"resolution for {disputed} is not under the seal")


def test_a_late_resolution_of_an_agreed_case_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    agreed = next(
        case_id for case_id in _read(campaign.resolution_path)["cases"] if case_id.endswith("001")
    )
    entry = _split_resolution(campaign, agreed)
    _write_addendum(campaign, {agreed: entry}, sealed=True)

    _refused(campaign, "where the two sealed label sets differ")


def test_a_late_resolution_that_does_not_name_the_first_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    disputed = _disputed(campaign)
    entry = _split_resolution(campaign, disputed)
    _write_addendum(campaign, {disputed: entry}, sealed=True, amends="0" * 64)

    _refused(campaign, "does not name the sealed resolution")


def test_a_sealed_late_resolution_of_a_disagreement_passes(tmp_path: Path) -> None:
    from mergecraft.evals.release import check_published_detection

    campaign = _campaign(tmp_path, synthetic=False, size=30)
    disputed = _disputed(campaign)
    entry = _split_resolution(campaign, disputed)
    _write_addendum(campaign, {disputed: entry}, sealed=True)

    check = check_published_detection(campaign.root)

    assert check.passed, check.reason


def _settled_by_a_third_person(tmp_path: Path) -> SyntheticCampaign:
    """A runnable campaign a third person settled, with its receipt to match."""
    campaign = build(tmp_path / "campaign", clean=30, defective=30, synthetic=False)
    resolution = _read(campaign.resolution_path)
    resolution["resolved_by"] = "third-person"
    for entry in resolution["cases"].values():
        entry["agreed_by"] = ["third-person"]
    _write(campaign.resolution_path, resolution)
    receipt = _read(campaign.receipt_path)
    receipt["resolution"]["sha256"] = _sha(campaign.resolution_path)
    receipt["label_status"] = "independently_adjudicated"
    _write(campaign.receipt_path, receipt)
    manifest = _read(campaign.manifest_path)
    manifest["detection_label_receipt_sha256"] = _sha(campaign.receipt_path)
    _write(campaign.manifest_path, manifest)
    protocol = _read(campaign.protocol_path)
    protocol["campaign_sha256"] = _sha(campaign.manifest_path)
    _write(campaign.protocol_path, protocol)
    write_runs(campaign)
    return campaign


@pytest.mark.parametrize(
    ("resolved_by", "agreed_by", "phrase"),
    [
        (
            "Synthetic-Rater-A",
            ["synthetic-rater-a"],
            "label_status does not match the addendum resolver",
        ),
        (
            "synthetic-rater-a",
            ["synthetic-rater-a", "synthetic-rater-b"],
            "label_status does not match the addendum resolver",
        ),
        ("", ["third-person"], "must name who resolved"),
    ],
)
def test_a_late_resolution_is_judged_by_its_own_resolver(
    tmp_path: Path, resolved_by: str, agreed_by: list[str], phrase: str
) -> None:
    campaign = _settled_by_a_third_person(tmp_path)
    disputed = _disputed(campaign)
    entry = _split_resolution(campaign, disputed)
    entry["agreed_by"] = agreed_by
    _write_addendum(campaign, {disputed: entry}, sealed=True, resolved_by=resolved_by)

    _refused(campaign, phrase)


def test_a_third_person_may_settle_a_late_case_the_raters_left_open(tmp_path: Path) -> None:
    from mergecraft.evals.release import check_published_detection

    campaign = _campaign(tmp_path, synthetic=False, size=30)
    disputed = _disputed(campaign)
    entry = _split_resolution(campaign, disputed)
    entry["agreed_by"] = ["third-person"]
    _write_addendum(campaign, {disputed: entry}, sealed=True, resolved_by="third-person")

    check = check_published_detection(campaign.root)

    assert check.passed, check.reason


def test_a_late_resolution_by_the_third_person_passes(tmp_path: Path) -> None:
    from mergecraft.evals.release import check_published_detection

    campaign = _settled_by_a_third_person(tmp_path)
    disputed = _disputed(campaign)
    entry = _split_resolution(campaign, disputed)
    _write_addendum(campaign, {disputed: entry}, sealed=True, resolved_by="third-person")

    check = check_published_detection(campaign.root)

    assert check.passed, check.reason


# --- sample ----------------------------------------------------------------------


def _rewrite_manifest(campaign: SyntheticCampaign, manifest: dict[str, Any]) -> None:
    _write(campaign.manifest_path, manifest)
    _repin_manifest(campaign)


def test_a_selected_by_that_names_no_draw_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    for index, case in enumerate(manifest["cases"]):
        case["provenance"]["selected_by"] = f"sample:20261208:{index}"
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, "selected_by")


def test_an_edited_population_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    assert manifest.get("samples"), "the manifest records the population each case was drawn from"
    manifest["samples"][0]["population"].append("https://github.com/example-org/extra/pull/9")
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, "recorded population")


def test_cases_that_are_not_the_recorded_draw_are_refused(tmp_path: Path) -> None:
    """A large population with a consistent selector does not license a hand-picked list."""
    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    assert manifest.get("samples"), "the manifest records the population each case was drawn from"
    sample = manifest["samples"][0]
    drawn = set(random.Random(sample["seed"]).sample(sorted(sample["population"]), sample["size"]))
    decoys = [f"https://github.com/example-org/decoy-{index:03d}/pull/1" for index in range(40)]
    population = sorted({*sample["population"], *decoys})
    seed = _sample_seed(population, manifest["campaign_id"])
    assert set(random.Random(seed).sample(population, sample["size"])) != drawn
    sample["population"] = population
    sample["seed"] = seed
    selector = f"sample:{seed}:{_canonical_sha(population)}:{sample['size']}"
    for case in manifest["cases"]:
        if case["provenance"]["pull_url"] in drawn:
            case["provenance"]["selected_by"] = selector
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, "does not match the recorded draw")


def _sample_seed(population: list[str], campaign_id: str) -> int:
    """The seed a recorded draw uses."""
    text = f"{_canonical_sha(sorted(population))}:{campaign_id}"
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], 16)


def _sample_drawing(
    target: str, campaign_id: str, *, population_size: int, size: int
) -> dict[str, Any]:
    """A sample over ``target`` and decoys whose draw holds ``target``."""
    for salt in range(10_000):
        decoys = [
            "https://github.com/example-org/"
            f"{hashlib.sha256(f'{salt}-{index}'.encode()).hexdigest()[:12]}/pull/1"
            for index in range(population_size - 1)
        ]
        population = sorted([target, *decoys])
        seed = _sample_seed(population, campaign_id)
        if target in random.Random(seed).sample(population, size):
            return {"seed": seed, "population": population, "size": size, "excluded": {}}
    raise AssertionError("no population draws the target")


def _selector(sample: dict[str, Any]) -> str:
    return (
        f"sample:{sample['seed']}:{_canonical_sha(sorted(sample['population']))}:{sample['size']}"
    )


def test_one_sample_per_case_is_refused(tmp_path: Path) -> None:
    """A population of one per case is a hand-picked list."""
    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    samples = []
    for case in manifest["cases"]:
        url = case["provenance"]["pull_url"]
        sample = {"seed": 0, "population": [url], "size": 1, "excluded": {}}
        case["provenance"]["selected_by"] = _selector(sample)
        samples.append(sample)
    manifest["samples"] = samples
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, "one recorded sample per case class")


def test_a_population_that_is_the_chosen_cases_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    manifest["samples"] = []
    for wanted in ("defective", "clean"):
        chosen = [case for case in manifest["cases"] if case["provenance"]["class"] == wanted]
        urls = sorted(case["provenance"]["pull_url"] for case in chosen)
        seed = _sample_seed(urls, manifest["campaign_id"])
        sample = {"seed": seed, "population": urls, "size": len(urls), "excluded": {}}
        for case in chosen:
            case["provenance"]["selected_by"] = _selector(sample)
        manifest["samples"].append(sample)
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, "population of at least")


def test_a_draw_of_more_than_half_its_population_is_refused(tmp_path: Path) -> None:
    from mergecraft.evals.campaign import MIN_SAMPLE_POPULATION

    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    defect = next(case for case in manifest["cases"] if case["provenance"]["class"] == "defective")
    size = MIN_SAMPLE_POPULATION // 2 + 1
    sample = _sample_drawing(
        defect["provenance"]["pull_url"],
        manifest["campaign_id"],
        population_size=MIN_SAMPLE_POPULATION,
        size=size,
    )
    manifest["samples"][0] = sample
    for case in manifest["cases"]:
        if case["provenance"]["class"] == "defective":
            case["provenance"]["selected_by"] = _selector(sample)
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, "more than half of its population")


def test_two_samples_for_one_case_class_are_refused(tmp_path: Path) -> None:
    from mergecraft.evals.campaign import MIN_SAMPLE_POPULATION

    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    defect = next(case for case in manifest["cases"] if case["provenance"]["class"] == "defective")
    url = defect["provenance"]["pull_url"]
    second = _sample_drawing(
        url, manifest["campaign_id"], population_size=2 * MIN_SAMPLE_POPULATION, size=1
    )
    manifest["samples"][0]["excluded"] = {url: "duplicate: drawn again in the second sample"}
    manifest["samples"].append(second)
    defect["provenance"]["selected_by"] = _selector(second)
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, "one recorded sample per case class")


def _drawn(sample: dict[str, Any]) -> list[str]:
    return random.Random(sample["seed"]).sample(sorted(sample["population"]), sample["size"])


@pytest.mark.parametrize("copies", [1, 2], ids=["one-draw", "duplicate-draw"])
def test_clean_and_defective_cases_cannot_share_a_draw(tmp_path: Path, copies: int) -> None:
    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    sample = manifest["samples"][0]
    sample["size"] = len(manifest["cases"])
    manifest["samples"] = [sample] * copies
    for case, url in zip(manifest["cases"], _drawn(sample), strict=True):
        source = case["provenance"]
        repo = url.removeprefix("https://github.com/").split("/pull/")[0]
        source["licence_url"] = source["licence_url"].replace(source["source_repo"], repo)
        if source["fix_commit_url"]:
            source["fix_commit_url"] = source["fix_commit_url"].replace(source["source_repo"], repo)
        source.update(source_repo=repo, pull_url=url, selected_by=_selector(sample))
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, "one recorded sample per case class")


def test_more_exclusions_than_the_cap_are_refused(tmp_path: Path) -> None:
    """A tenth of the draw (at least one) may be excluded; more is a second selection."""
    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    sample = manifest["samples"][0]
    sample["excluded"] = {url: "unavailable: deleted" for url in _drawn(sample)[:2]}
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, "excludes 2 drawn candidates; at most 1")


def test_an_exclusion_reason_outside_the_vocabulary_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    sample = next(row for row in manifest["samples"] if row["excluded"])
    sample["excluded"] = {url: "not interesting enough" for url in sample["excluded"]}
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, "exclusion reason must start with one of")


def test_a_seed_that_is_not_derived_from_the_population_is_refused(tmp_path: Path) -> None:
    """A free seed could be tried until the draw suits; the gate re-derives it."""
    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    sample = manifest["samples"][0]
    assert sample["seed"] == _sample_seed(sample["population"], manifest["campaign_id"])
    old = _selector(sample)
    sample["seed"] += 1
    for case in manifest["cases"]:
        if case["provenance"]["selected_by"] == old:
            case["provenance"]["selected_by"] = _selector(sample)
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, "seed is not the one derived from its population")


def test_the_draw_tool_derives_the_seed(tmp_path: Path) -> None:
    import subprocess
    import sys

    population = [
        f"https://github.com/example-org/example-{index:03d}/pull/1" for index in range(60)
    ]
    path = tmp_path / "population.json"
    _write(path, population)
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "evals.repeated_detection",
            "draw",
            str(path),
            "--campaign-id",
            "campaign-001",
            "--size",
            "30",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    sample = json.loads(completed.stdout)

    assert sample["seed"] == _sample_seed(population, "campaign-001")
    assert sample["size"] == 30
    assert sorted(sample["population"]) == sorted(population)
    assert sample["excluded"] == {}


# --- attempts ----------------------------------------------------------------------


def test_a_missing_attempt_log_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    _attempts_path(campaign).unlink()

    _refused(campaign, "attempt log is missing")


def test_a_manifest_without_an_attempt_ceiling_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    assert "max_attempts_per_case" in manifest, "the manifest declares its attempt ceiling"
    del manifest["max_attempts_per_case"]
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, "max_attempts_per_case")


def _key(event: dict[str, Any]) -> tuple[str, int, str]:
    return (event["model"], event["repetition"], event["case_id"])


def test_a_second_end_cannot_replace_a_failed_attempt(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    events = _attempts(campaign)
    completed = next(i for i, event in enumerate(events) if event["event"] == "end")
    events.insert(completed, {**events[completed], "outcome": "failed", "reason": "timeout"})
    _write_attempts(campaign, events)

    _refused(campaign, "ends twice")


def test_an_attempt_cannot_end_before_it_starts(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    events = _attempts(campaign)
    end = next(event for event in events if event["event"] == "end")
    end["at"] = "2026-12-08T23:59:59Z"
    _write_attempts(campaign, events)

    _refused(campaign, "ends before its start")


@pytest.mark.parametrize(
    ("outcome", "at", "reason", "refusal"),
    [
        ("failed", _LATE, "rerun", "must have completed"),
        ("completed", _LATE, " ", "requires a reason"),
        ("completed", "2026-12-08T23:59:59Z", "rerun", "discarded before its end"),
    ],
)
def test_an_invalid_discard_is_refused(
    tmp_path: Path, outcome: str, at: str, reason: str, refusal: str
) -> None:
    campaign = _campaign(tmp_path)
    events = _attempts(campaign)
    end = next(event for event in events if event["event"] == "end")
    end["outcome"] = outcome
    events.append({**end, "event": "discard", "outcome": None, "at": at, "reason": reason})
    _write_attempts(campaign, events)

    _refused(campaign, refusal)


def test_a_kept_run_that_is_not_the_last_attempt_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    events = _attempts(campaign)
    key = _key(events[0])
    later = {
        "model": key[0],
        "repetition": key[1],
        "case_id": key[2],
        "attempt": 2,
        "at": _LATE,
    }
    events += [
        {**later, "event": "start"},
        {**later, "event": "end", "outcome": "discarded", "reason": "operator re-ran the case"},
    ]
    _write_attempts(campaign, events)

    _refused(campaign, "not its last logged attempt")


def _renumber_kept(campaign: SyntheticCampaign, key: tuple[str, int, str], attempt: int) -> None:
    provider = key[0].split("/", 1)[0]
    receipt_path = campaign.results_dir / f"repeat-{key[1]:03d}-{provider}.receipt.json"
    receipt = _read(receipt_path)
    assert "case_attempts" in receipt, "the run receipt names the attempt it kept per case"
    receipt["case_attempts"][key[2]] = attempt
    _write(receipt_path, receipt)
    _repin_input(campaign, receipt_path)


def _with_earlier_attempts(
    campaign: SyntheticCampaign, earlier: int, *, reason: str
) -> tuple[str, int, str]:
    events = _attempts(campaign)
    key = _key(events[0])
    rewritten: list[dict[str, Any]] = []
    base = {"model": key[0], "repetition": key[1], "case_id": key[2], "at": events[0]["at"]}
    for attempt in range(1, earlier + 1):
        rewritten += [
            {**base, "attempt": attempt, "event": "start"},
            {**base, "attempt": attempt, "event": "end", "outcome": "discarded", "reason": reason},
        ]
    for event in events:
        if _key(event) == key:
            event = {**event, "attempt": event["attempt"] + earlier}
        rewritten.append(event)
    _write_attempts(campaign, rewritten)
    _renumber_kept(campaign, key, earlier + 1)
    return key


def test_a_case_over_the_attempt_ceiling_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    ceiling = _read(campaign.manifest_path).get("max_attempts_per_case")
    assert isinstance(ceiling, int), "the manifest declares its attempt ceiling"
    _with_earlier_attempts(campaign, ceiling, reason="provider outage")

    _refused(campaign, "exceeds the maximum")


def test_a_discarded_attempt_without_a_reason_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    _with_earlier_attempts(campaign, 1, reason="")

    _refused(campaign, "without a reason")


def test_an_attempt_ceiling_above_the_cap_is_refused(tmp_path: Path) -> None:
    from mergecraft.evals.campaign import MAX_ATTEMPTS_PER_CASE

    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    manifest["max_attempts_per_case"] = 10**9
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, f"exceeds the maximum of {MAX_ATTEMPTS_PER_CASE}")


def test_the_runner_refuses_an_attempt_ceiling_above_the_cap(tmp_path: Path) -> None:
    from evals.repeated_detection import run_campaign

    campaign = build(tmp_path / "campaign", synthetic=False)
    manifest = _read(campaign.manifest_path)
    manifest["max_attempts_per_case"] = 4
    _write(campaign.manifest_path, manifest)
    protocol = _read(campaign.protocol_path)
    protocol["campaign_sha256"] = _sha(campaign.manifest_path)
    _write(campaign.protocol_path, protocol)

    with pytest.raises(ValueError, match="exceeds the maximum"):
        run_campaign(campaign.protocol_path, campaign.results_dir)


def test_the_summary_states_the_discarded_attempts_per_provider(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    summary = _read(campaign.summary_path)
    assert [row.get("discarded_attempts") for row in summary["providers"]] == [0, 0]

    _with_earlier_attempts(campaign, 1, reason="provider outage")

    _refused(campaign, "discarded_attempts does not match the recomputed")


def test_discarded_attempts_stated_in_the_summary_pass(tmp_path: Path) -> None:
    from mergecraft.evals.release import check_published_detection

    campaign = _campaign(tmp_path, synthetic=False, size=30)
    key = _with_earlier_attempts(campaign, 1, reason="provider outage")
    summary = _read(campaign.summary_path)
    for row in summary["providers"]:
        row["discarded_attempts"] = 1 if row["model"] == key[0] else 0
    _write(campaign.summary_path, summary)

    check = check_published_detection(campaign.root)

    assert check.passed, check.reason


# --- timestamps -----------------------------------------------------------------------

_NAIVE = "2026-12-09T00:01:00"


@pytest.mark.parametrize("every_run", [True, False], ids=["every-run", "one-run"])
def test_a_run_time_without_a_timezone_is_refused(tmp_path: Path, every_run: bool) -> None:
    campaign = _campaign(tmp_path)
    runs = [
        run
        for run in sorted(campaign.results_dir.glob("repeat-*.json"))
        if not run.name.endswith(".receipt.json")
    ]
    for run in runs if every_run else runs[-1:]:
        result = _read(run)
        result["pins"]["recorded_at"] = _NAIVE
        _write(run, result)
        _repin_run(campaign, run)

    _refused(campaign, "recorded_at has no timezone")


def test_a_seal_time_without_a_timezone_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    path = _seals_path(campaign)
    seals = _read(path)
    seals["resolution"]["sealed_at"] = _NAIVE
    _write(path, seals)

    _refused(campaign, "sealed_at")


def test_an_attempt_time_without_a_timezone_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    events = _attempts(campaign)
    events[0]["at"] = _NAIVE
    _write_attempts(campaign, events)

    _refused(campaign, "attempt log line 1 is invalid: at:")


def test_a_label_time_without_a_timezone_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    seals_path = _seals_path(campaign)
    path = campaign.label_paths[0]
    labels = _read(path)
    labels["labeled_at"] = "2026-12-08T10:00:00"
    _write(path, labels)
    receipt = _read(campaign.receipt_path)
    seals = _read(seals_path)
    for rater, pin in receipt["label_sets"].items():
        if campaign.root / pin["path"] == path:
            pin["sha256"] = _sha(path)
            seals["label_sets"][rater]["sha256"] = _canonical_sha(labels)
    _write(campaign.receipt_path, receipt)
    _write(seals_path, seals)
    _repin_receipt(campaign)

    _refused(campaign, "labeled_at")


# --- the whole rule set -------------------------------------------------------------


def test_a_campaign_that_keeps_every_rule_passes(tmp_path: Path) -> None:
    from mergecraft.evals.release import check_published_detection

    campaign = _campaign(tmp_path, synthetic=False, size=30)
    _seals_path(campaign)
    _attempts_path(campaign)

    check = check_published_detection(campaign.root)

    assert check.passed, check.reason


# --- scoring parameters ---------------------------------------------------------------


def _set_run_line_slack(campaign: SyntheticCampaign, slack: int) -> None:
    for run in sorted(campaign.results_dir.glob("repeat-*.json")):
        if run.name.endswith(".receipt.json"):
            continue
        result = _read(run)
        result["pins"]["line_slack"] = slack
        _write(run, result)
        _repin_run(campaign, run)


def test_a_line_slack_the_manifest_does_not_declare_is_refused(tmp_path: Path) -> None:
    """Every run agreeing on a wide slack does not make it the campaign's slack."""
    campaign = _campaign(tmp_path)
    _set_run_line_slack(campaign, 1_000_000)

    _refused(campaign, "line slack")


def test_a_declared_line_slack_the_runs_did_not_use_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    manifest["line_slack"] = 4
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, "line slack")


def test_a_declared_line_slack_above_the_cap_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    manifest = _read(campaign.manifest_path)
    manifest["line_slack"] = 1_000_000
    _rewrite_manifest(campaign, manifest)
    _set_run_line_slack(campaign, 1_000_000)

    _refused(campaign, "line_slack")


def test_a_declared_line_slack_the_runs_used_passes(tmp_path: Path) -> None:
    from mergecraft.evals.release import check_published_detection

    campaign = build(tmp_path / "campaign", clean=30, defective=30, synthetic=False, line_slack=4)
    write_runs(campaign)

    check = check_published_detection(campaign.root)

    assert check.passed, check.reason


def test_an_open_world_case_is_refused(tmp_path: Path) -> None:
    """Every case is scored closed-world; the manifest cannot switch a case off it."""
    campaign = _campaign(tmp_path)
    receipt = _read(campaign.receipt_path)
    manifest = _read(campaign.manifest_path)
    case = manifest["cases"][0]
    case["closed_world"] = False
    receipt["case_hashes"][case["case_id"]]["closed_world"] = False
    _write(campaign.receipt_path, receipt)
    manifest["detection_label_receipt_sha256"] = _sha(campaign.receipt_path)
    _rewrite_manifest(campaign, manifest)

    _refused(campaign, "closed-world")
