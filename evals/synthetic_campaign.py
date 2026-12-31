"""Build a fully synthetic review-quality campaign on demand.

The tree this module writes exercises the campaign harness end to end: cases
with provenance and licence, two independent label sets with a written
resolution, a manifest, a receipt, a repeat protocol, and run outputs produced
by a stub ``ReviewFn``. No provider is called and no credential is read.

Every document carries ``"synthetic": true`` where its schema allows it. The
result-set schema is closed, so run outputs are marked through the campaign's
manifest and summary; the release gate refuses either marker.

``build(..., synthetic=False)`` drops the markers and the ``synthetic-`` id
prefix so a gate test can reach the gate's final verdict. Such a tree is only
ever written below a test's ``tmp_path``; nothing it holds is a result.

Module: evals.synthetic_campaign
Depends: mergecraft.evals, evals.repeated_detection

Exports:
    Classes:
        CaseSpec — One invented campaign case and its labels.
        SyntheticCampaign — Paths to a synthetic campaign tree.
    Functions:
        build — Write a synthetic campaign tree.
        write_runs — Record the stub-review run schedule and summary.
        stub_review — Return the deterministic synthetic review outcome.
        stub_review_fn — Wrap ``stub_review`` and record each completed case.
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Callable

from evals.repeated_detection import _RunReceipt, context_sha256, summarize_campaign
from mergecraft.evals.benchmark import (
    BenchmarkResultSet,
    DetectionCase,
    run_structural_replay,
    write_result_set,
)
from mergecraft.evals.campaign import (
    MIN_SAMPLE_POPULATION,
    CampaignAttemptEvent,
    append_attempt_event,
    population_sha256,
    sample_seed,
)
from mergecraft.evals.labelling import seal_labels
from mergecraft.evals.live_run import ReviewOutcome, ReviewVerdict, run_live_detection
from mergecraft.evals.publication import BenchmarkCampaignManifest

CaseClass = Literal["clean", "defective"]

CORPUS_COMMIT = "b" * 40
MERGECRAFT_COMMIT = "c" * 40
CAMPAIGN_ID = "synthetic-campaign-001"
MODELS = ("anthropic/synthetic-a", "openai/synthetic-b")
REPETITIONS = 3
LINE_SLACK = 3
RATER_A = "synthetic-rater-a"
RATER_B = "synthetic-rater-b"
LABELED_AT = "2026-12-08T10:00:00Z"
RESOLVED_AT = "2026-12-08T12:00:00Z"
EXCLUDED_CASE_ID = "synthetic-case-900"
SEALED_AT = "2026-12-08T12:30:00Z"
MAX_ATTEMPTS_PER_CASE = 2


@dataclass(frozen=True)
class CaseSpec:
    """One invented campaign case and the labels it carries."""

    case_id: str
    case_class: CaseClass
    repo: str
    path: str
    line: int


def _module(index: int) -> str:
    return (
        "src/app.py",
        "src/parse.py",
        "lib/util.js",
        "src/config.py",
        "src/clean.py",
        "app/main.go",
        "src/index.ts",
        "pkg/lib.rs",
    )[index % 8]


def case_specs(clean: int, defective: int, *, prefix: str = "synthetic-") -> tuple[CaseSpec, ...]:
    """Invent ``clean`` clean cases and ``defective`` defect-bearing cases."""
    specs: list[CaseSpec] = []
    for index in range(1, defective + 1):
        specs.append(
            CaseSpec(
                case_id=f"{prefix}case-{index:03d}",
                case_class="defective",
                repo=f"example-org/example-{index:03d}",
                path=_module(index),
                line=10 + index,
            )
        )
    for offset in range(1, clean + 1):
        index = defective + offset
        specs.append(
            CaseSpec(
                case_id=f"{prefix}case-{index:03d}",
                case_class="clean",
                repo=f"voorbeeld-org/voorbeeld-{index:03d}",
                path=_module(index),
                line=1 + index,
            )
        )
    return tuple(specs)


# Rater B misses case 002 and reads case 004 one file region away. Both agree
# on every other case; those two disagreements are the ones the written
# resolution settles.
DISAGREEMENTS: dict[str, list[str]] = {
    "synthetic-case-002": [],
    "synthetic-case-004": ["src/config.py:40"],
}


def _disagreement(case_id: str) -> list[str] | None:
    """Rater B's reading of the two disputed cases, whatever the id prefix."""
    for disputed, locations in DISAGREEMENTS.items():
        if case_id.endswith(disputed.removeprefix("synthetic-")):
            return locations
    return None


@dataclass(frozen=True)
class SyntheticCampaign:
    """Paths to a campaign tree that a test can read and mutate."""

    root: Path
    manifest_path: Path
    receipt_path: Path
    case_list_path: Path
    protocol_path: Path
    label_paths: tuple[Path, Path]
    resolution_path: Path
    results_dir: Path
    synthetic: bool = True

    @property
    def summary_path(self) -> Path:
        """Where the campaign summary is written."""
        return self.root / "summary.json"


def _write_json(path: Path, payload: Any) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _commit(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:40]


def case_locations(spec: CaseSpec) -> list[str]:
    """The frozen baseline locations of one case."""
    return [] if spec.case_class == "clean" else [f"{spec.path}:{spec.line}"]


def _rater_locations(rater: str, spec: CaseSpec) -> list[str]:
    disputed = _disagreement(spec.case_id)
    if rater == RATER_B and disputed is not None:
        return list(disputed)
    return case_locations(spec)


def _label_payload(
    rater: str, specs: tuple[CaseSpec, ...], *, synthetic: bool = True
) -> dict[str, Any]:
    labels: dict[str, Any] = {}
    for spec in specs:
        locations = _rater_locations(rater, spec)
        labels[spec.case_id] = {
            "class": spec.case_class if locations else "clean",
            "locations": locations,
        }
    return {"synthetic": synthetic, "rater": rater, "labeled_at": LABELED_AT, "cases": labels}


def cohen_kappa(left: dict[str, str], right: dict[str, str]) -> float:
    """Cohen's kappa over the two raters' case classes."""
    ids = sorted(left)
    observed = sum(1 for case_id in ids if left[case_id] == right[case_id]) / len(ids)
    chance = sum(
        (sum(1 for case_id in ids if left[case_id] == label) / len(ids))
        * (sum(1 for case_id in ids if right[case_id] == label) / len(ids))
        for label in ("clean", "defective")
    )
    return (observed - chance) / (1 - chance)


def location_agreement(
    left: dict[str, list[str]], right: dict[str, list[str]], *, slack: int = LINE_SLACK
) -> float:
    """Share of both raters' locations that the other rater placed within slack."""

    def matches(own: str, other: list[str]) -> bool:
        path, _, line = own.partition(":")
        return any(
            other_path == path and abs(int(other_line) - int(line)) <= slack
            for other_path, _, other_line in (entry.partition(":") for entry in other)
        )

    total = 0
    matched = 0
    for case_id in sorted(set(left) | set(right)):
        own = left.get(case_id, [])
        theirs = right.get(case_id, [])
        total += len(own) + len(theirs)
        matched += sum(1 for location in own if matches(location, theirs))
        matched += sum(1 for location in theirs if matches(location, own))
    return 1.0 if total == 0 else matched / total


def _class_map(labels: dict[str, Any]) -> dict[str, str]:
    return {case_id: row["class"] for case_id, row in labels["cases"].items()}


def _location_map(labels: dict[str, Any]) -> dict[str, list[str]]:
    return {case_id: list(row["locations"]) for case_id, row in labels["cases"].items()}


def _pull_url(repo: str) -> str:
    return f"https://github.com/{repo}/pull/1"


def _draw(
    specs: list[CaseSpec], *, org: str, name: str, extra: int, campaign_id: str
) -> tuple[list[CaseSpec], dict[str, Any], list[str]]:
    """Draw ``len(specs) + extra`` candidates; give the specs the first.

    The population holds at least twice the draw and at least the minimum the
    gate asks of a sample.
    """
    size = len(specs) + extra
    population = [
        _pull_url(f"{org}/{name}-{index:03d}")
        for index in range(1, max(2 * size, MIN_SAMPLE_POPULATION) + 1)
    ]
    seed = sample_seed(population, campaign_id)
    drawn = sorted(random.Random(seed).sample(sorted(population), size))
    repos = [url.removeprefix("https://github.com/").removesuffix("/pull/1") for url in drawn]
    sample = {"seed": seed, "population": population, "size": size, "excluded": {}}
    return (
        [replace(spec, repo=repo) for spec, repo in zip(specs, repos, strict=False)],
        sample,
        repos[len(specs) :],
    )


def _selector(sample: dict[str, Any]) -> str:
    return f"sample:{sample['seed']}:{population_sha256(sample['population'])}:{sample['size']}"


def _case_payload(spec: CaseSpec, *, selector: str) -> dict[str, Any]:
    return {
        "source_repo": spec.repo,
        "pull_url": _pull_url(spec.repo),
        "base_sha": _commit(f"{spec.case_id}-base"),
        "head_sha": _commit(f"{spec.case_id}-head"),
        "fix_commit_url": (
            None
            if spec.case_class == "clean"
            else f"https://github.com/{spec.repo}/commit/{_commit(f'{spec.case_id}-fix')}"
        ),
        "licence_spdx": "MIT",
        "licence_url": f"https://github.com/{spec.repo}/blob/{_commit(f'{spec.case_id}-head')}/LICENSE",
        "selected_by": selector,
        "class": spec.case_class,
        "language": {
            ".py": "Python",
            ".js": "JavaScript",
            ".ts": "TypeScript",
            ".go": "Go",
            ".rs": "Rust",
        }.get(Path(spec.path).suffix, "Other"),
        "excluded_reason": None,
    }


def build(
    root: Path,
    *,
    clean: int = 4,
    defective: int = 4,
    synthetic: bool = True,
    line_slack: int | None = None,
    campaign_id: str | None = None,
    unversioned_models: tuple[str, ...] = (),
    operator_custody: bool = False,
) -> SyntheticCampaign:
    """Write a campaign with ``clean`` and ``defective`` cases below ``root``.

    ``synthetic=False`` drops the markers and the id prefix (see the module
    docstring); pass it only for a tree under a test's ``tmp_path``.
    ``line_slack`` is declared in the manifest when given; the runs use it.
    ``campaign_id`` overrides the fixture default for dry-run tests.
    ``unversioned_models`` and ``operator_custody`` are declared in the manifest as given.
    """
    root.mkdir(parents=True, exist_ok=True)
    prefix = "synthetic-" if synthetic else ""
    if campaign_id is None:
        campaign_id = CAMPAIGN_ID if synthetic else CAMPAIGN_ID.removeprefix("synthetic-")
    invented = case_specs(clean, defective, prefix=prefix)
    # Each class is drawn from its own population; one drawn clean candidate is
    # excluded with a reason, as a documentation-only change would be.
    defect_specs, defect_sample, _ = _draw(
        [spec for spec in invented if spec.case_class == "defective"],
        org="example-org",
        name="example",
        extra=0,
        campaign_id=campaign_id,
    )
    clean_specs, clean_sample, excluded_repos = _draw(
        [spec for spec in invented if spec.case_class == "clean"],
        org="voorbeeld-org",
        name="voorbeeld",
        extra=1,
        campaign_id=campaign_id,
    )
    excluded_repo = excluded_repos[0]
    clean_sample["excluded"] = {
        _pull_url(excluded_repo): "labelling-impossible: documentation-only change"
    }
    selectors = {"defective": _selector(defect_sample), "clean": _selector(clean_sample)}
    specs = tuple(defect_specs + clean_specs)
    cases: list[dict[str, Any]] = []
    case_hashes: dict[str, dict[str, Any]] = {}
    contexts: dict[str, str] = {}
    for spec in specs:
        case_dir = root / "cases" / spec.case_id
        repo = case_dir / "repo"
        repo.mkdir(parents=True)
        (repo / "context.txt").write_text(f"{spec.case_id}\n", encoding="utf-8")
        patch = case_dir / "task.patch"
        patch.write_text(
            f"--- a/{spec.path}\n+++ b/{spec.path}\n@@ -{spec.line},1 +{spec.line},2 @@\n"
            f" context\n+# {spec.case_id} changes this line\n",
            encoding="utf-8",
        )
        baseline_path = case_dir / "baseline.json"
        issues = [
            {
                "id": f"issue-{spec.case_id}",
                "path": path,
                "start_line": int(line),
                "end_line": int(line),
                "provenance": "human",
                "title": f"synthetic defect in {path}",
            }
            for path, line in (location.split(":") for location in case_locations(spec))
        ]
        _write_json(baseline_path, {"synthetic": synthetic, "closed_world": True, "issues": issues})
        patch_sha = _sha256(patch)
        baseline_sha = _sha256(baseline_path)
        case_hashes[spec.case_id] = {
            "patch_sha256": patch_sha,
            "baseline_sha256": baseline_sha,
            "closed_world": True,
        }
        contexts[spec.case_id] = context_sha256(repo)
        cases.append(
            {
                "case_id": spec.case_id,
                "patch_path": f"cases/{spec.case_id}/task.patch",
                "patch_sha256": patch_sha,
                "baseline_path": f"cases/{spec.case_id}/baseline.json",
                "baseline_sha256": baseline_sha,
                "closed_world": True,
                "label_status": "jointly_adjudicated",
                "provenance": _case_payload(spec, selector=selectors[spec.case_class]),
            }
        )

    excluded = CaseSpec(
        EXCLUDED_CASE_ID.replace("synthetic-", prefix),
        "clean",
        excluded_repo,
        "docs/readme.md",
        1,
    )
    case_list = {
        "schema_version": "1.0.0",
        "synthetic": synthetic,
        "campaign_id": campaign_id,
        "cases": [{"case_id": row["case_id"], "provenance": row["provenance"]} for row in cases]
        + [
            {
                "case_id": excluded.case_id,
                "provenance": {
                    **_case_payload(excluded, selector=selectors["clean"]),
                    "excluded_reason": "documentation-only change",
                },
            }
        ],
    }
    case_list_path = root / "cases.json"
    _write_json(case_list_path, case_list)

    labels = [
        _label_payload(RATER_A, specs, synthetic=synthetic),
        _label_payload(RATER_B, specs, synthetic=synthetic),
    ]
    label_paths = (root / "labels" / "rater-a.json", root / "labels" / "rater-b.json")
    label_hashes = [
        _write_json(path, payload) for path, payload in zip(label_paths, labels, strict=True)
    ]
    resolution = {
        "synthetic": synthetic,
        "resolved_by": RATER_A,
        "resolved_at": RESOLVED_AT,
        "cases": {
            spec.case_id: {
                "raters": {
                    RATER_A: labels[0]["cases"][spec.case_id],
                    RATER_B: labels[1]["cases"][spec.case_id],
                },
                "final": {"class": spec.case_class, "locations": case_locations(spec)},
                "discussion": (
                    "Rater B missed the off-by-one in the parsing branch."
                    if spec.case_id.endswith("case-002")
                    else "Rater B pointed at an unchanged line; the changed guard is case 004."
                    if spec.case_id.endswith("case-004")
                    else None
                ),
                "agreed_by": [RATER_A, RATER_B],
                "date": RESOLVED_AT,
            }
            for spec in specs
        },
    }
    resolution_path = root / "resolution.json"
    resolution_hash = _write_json(resolution_path, resolution)

    receipt = {
        "schema_version": "1.1.0",
        "synthetic": synthetic,
        "corpus_commit": CORPUS_COMMIT,
        "case_hashes": case_hashes,
        "label_status": "jointly_adjudicated",
        "raters": [RATER_A, RATER_B],
        "label_sets": {
            RATER_A: {"path": "labels/rater-a.json", "sha256": label_hashes[0]},
            RATER_B: {"path": "labels/rater-b.json", "sha256": label_hashes[1]},
        },
        "agreement": {
            "case_kappa": cohen_kappa(_class_map(labels[0]), _class_map(labels[1])),
            "raw_agreement": sum(
                1
                for case_id, case_class in _class_map(labels[0]).items()
                if _class_map(labels[1])[case_id] == case_class
            )
            / len(_class_map(labels[0])),
            "location_agreement": location_agreement(
                _location_map(labels[0]), _location_map(labels[1])
            ),
        },
        "resolution": {"path": "resolution.json", "sha256": resolution_hash},
        "adjudicated_at": RESOLVED_AT,
    }
    receipt_path = root / "receipts" / "labels.json"
    receipt_hash = _write_json(receipt_path, receipt)

    manifest = {
        "schema_version": "1.0.0",
        "synthetic": synthetic,
        "campaign_id": campaign_id,
        "corpus_commit": CORPUS_COMMIT,
        "cases": cases,
        "detection_label_receipt_path": "receipts/labels.json",
        "detection_label_receipt_sha256": receipt_hash,
        "scoring": "location",
        "models": list(MODELS),
        "model_pins": {model: model for model in MODELS},
        **({"unversioned_models": list(unversioned_models)} if unversioned_models else {}),
        **({"operator_custody": True} if operator_custody else {}),
        "per_review_timeout_seconds": 60,
        "per_review_token_limit": 1000,
        "per_review_cost_budget_usd": 0.5,
        "retry_limit": 0,
        "expected_case_count": len(cases),
        "total_campaign_spend_ceiling_usd": 10.0 + 3.0 * len(cases),
        "samples": [defect_sample, clean_sample],
        "max_attempts_per_case": MAX_ATTEMPTS_PER_CASE,
    }
    if line_slack is not None:
        manifest["line_slack"] = line_slack
    manifest_path = root / "manifest.json"
    manifest_hash = _write_json(manifest_path, manifest)
    protocol = {
        "schema_version": "1.0.0",
        "campaign_manifest": "manifest.json",
        "campaign_sha256": manifest_hash,
        "split": "held-out",
        "repetitions": REPETITIONS,
        "context_sha256": contexts,
    }
    protocol_path = root / "protocol.json"
    _write_json(protocol_path, protocol)
    return SyntheticCampaign(
        root=root,
        manifest_path=manifest_path,
        receipt_path=receipt_path,
        case_list_path=case_list_path,
        protocol_path=protocol_path,
        label_paths=label_paths,
        resolution_path=resolution_path,
        results_dir=root / "runs",
        synthetic=synthetic,
    )


def _detection_cases(campaign: SyntheticCampaign) -> list[DetectionCase]:
    manifest = BenchmarkCampaignManifest.model_validate_json(campaign.manifest_path.read_bytes())
    return [
        DetectionCase(
            case_id=case.case_id,
            patch_path=campaign.root / case.patch_path,
            baseline_path=campaign.root / case.baseline_path,
            closed_world=case.closed_world,
        )
        for case in manifest.cases
    ]


def default_verdict(case_id: str) -> ReviewVerdict:
    """Defective cases 001-003 approve, 004 requests changes; clean 008 blocks."""
    if case_id.endswith("004"):
        return "request_changes"
    if case_id.endswith("case-008"):
        return "request_changes"
    return "approve"


def _stub_findings(case: DetectionCase) -> list[dict[str, Any]]:
    payload = json.loads(case.baseline_path.read_text(encoding="utf-8"))
    return [
        {
            "path": row["path"],
            "start_line": row["start_line"],
            "end_line": row["end_line"],
            "message": f"synthetic defect {case.case_id}",
            "severity": "Major",
            "category": "correctness",
        }
        for row in payload["issues"]
    ]


def stub_review(case: DetectionCase) -> ReviewOutcome:
    """Return the deterministic stub review for one synthetic case."""
    return ReviewOutcome(
        findings=_stub_findings(case),
        verdict=default_verdict(case.case_id),
    )


def stub_review_fn(
    record_case: Callable[[str], None],
) -> Callable[[DetectionCase], ReviewOutcome]:
    """Wrap ``stub_review`` and report each completed case to ``record_case``."""

    def review(case: DetectionCase) -> ReviewOutcome:
        outcome = stub_review(case)
        record_case(case.case_id)
        return outcome

    return review


def write_runs(
    campaign: SyntheticCampaign,
    *,
    verdicts: dict[str, ReviewVerdict] | None = None,
) -> dict[str, Any]:
    """Record the full 2 providers x 3 repetitions schedule with a stub review."""
    cases = _detection_cases(campaign)
    results_dir = campaign.results_dir
    results_dir.mkdir(parents=True, exist_ok=True)
    protocol_sha = _sha256(campaign.protocol_path)
    context = json.loads(campaign.protocol_path.read_text(encoding="utf-8"))["context_sha256"]
    template = run_structural_replay(campaign.root / "missing-bank")
    manifest = BenchmarkCampaignManifest.model_validate_json(campaign.manifest_path.read_bytes())
    slack = LINE_SLACK if manifest.line_slack is None else manifest.line_slack
    # The campaign seals the labels before its first attempt and logs every
    # attempt, as ``evals.repeated_detection.run_campaign`` does.
    seals = seal_labels(
        manifest,
        manifest_root=campaign.root,
        sealed_at=datetime.fromisoformat(SEALED_AT),
    )
    (campaign.root / "seals.json").write_text(
        seals.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    log_path = campaign.root / "attempts.jsonl"

    def review(case: DetectionCase) -> ReviewOutcome:
        return ReviewOutcome(
            findings=_stub_findings(case),
            verdict=(verdicts or {}).get(case.case_id, default_verdict(case.case_id)),
        )

    for repetition in range(1, REPETITIONS + 1):
        for model in MODELS:
            provider = model.split("/", 1)[0]
            started = datetime(2026, 12, 9, tzinfo=UTC) + timedelta(minutes=repetition)

            def logged(
                case: DetectionCase,
                *,
                model: str = model,
                repetition: int = repetition,
                started: datetime = started,
            ) -> ReviewOutcome:
                start = CampaignAttemptEvent(
                    model=model,
                    repetition=repetition,
                    case_id=case.case_id,
                    attempt=1,
                    event="start",
                    at=started,
                )
                append_attempt_event(log_path, start)
                outcome = review(case)
                append_attempt_event(
                    log_path, start.model_copy(update={"event": "end", "outcome": "completed"})
                )
                return outcome

            pins = template.pins.model_copy(
                update={
                    "corpus_commit": CORPUS_COMMIT,
                    "working_tree_clean": True,
                    "mergecraft_commit": MERGECRAFT_COMMIT,
                    "mergecraft_version": "0.0.0-synthetic",
                    "rubric_version": "1.0.0",
                    "mode_prompt_versions": {"review": "synthetic-1"},
                    "judge_pins": {},
                    "recorded_at": started,
                    "line_slack": slack,
                }
            )
            detection = run_live_detection(
                cases,
                provider=provider,
                model=model,
                review_fn=logged,
                results_dir=results_dir,
                slack=slack,
                immutable_model_pin=model,
            )
            result = template.model_copy(update={"pins": pins, "detection": detection})
            result = BenchmarkResultSet.model_validate(
                {**result.model_dump(mode="json"), "synthetic": campaign.synthetic}
            )
            path = write_result_set(
                result,
                results_dir=results_dir,
                filename=f"repeat-{repetition:03d}-{provider}.json",
                update_latest=False,
            )
            receipt = _RunReceipt(
                protocol_sha256=protocol_sha,
                result_sha256=_sha256(path),
                repetition=repetition,
                model=model,
                context_sha256=context,
                single_attempt_cases=sorted(case.case_id for case in cases),
                recorded_costs={},
                case_attempts={case.case_id: 1 for case in cases},
            )
            _write_json(
                path.with_suffix(".receipt.json"),
                json.loads(receipt.model_dump_json()),
            )

    summary = summarize_campaign(campaign.protocol_path, results_dir)
    summary["synthetic"] = campaign.synthetic
    _write_json(campaign.summary_path, summary)
    return summary
