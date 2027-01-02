"""Fit offline Jev confidence floors and compare them on paired held-out splits."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import statistics
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from mergecraft.config.settings import JevSettings, RepoSettings
from mergecraft.evals.adjudication import AdjudicationRecord, provenance_for
from mergecraft.evals.labelling import rater_key
from mergecraft.jev.policy import bucket_confidence

LABELS = ("suppress", "keep", "escalate")
LIKELY = "unit/v1.likely"
CERTAIN = "unit/v1.certain"
MIN_SUPPORT = 15
Floors = dict[str, float]
Metrics = dict[str, float | None]


class Manifest(BaseModel):
    """Dataset-wide declarations applying to every label."""

    model_config = ConfigDict(extra="forbid")
    provenance: Literal["human-adjudicated", "human-expert-labels"]
    rater_ids: list[str]
    label_status: Literal["unanimous", "jointly_adjudicated", "independently_adjudicated"]
    agent_seeded: StrictBool


class Item(BaseModel):
    """One finding and its independent adjudication."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^\S+$")
    model: str = Field(pattern=r"^\S+$")
    score: float = Field(strict=True, ge=0, le=1, allow_inf_nan=False)
    label: Literal["suppress", "keep", "escalate"]
    adjudication: AdjudicationRecord


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _load(source: Path) -> tuple[Manifest, list[Item], str]:
    with source.open(encoding="utf-8") as stream:
        manifest = Manifest.model_validate(
            json.loads(stream.readline(), object_pairs_hook=_unique_keys)
        )
        if manifest.agent_seeded:
            raise ValueError("agent-seeded labels are ineligible")
        raters = {rater_key(name) for name in manifest.rater_ids}
        if (
            "" in raters
            or len(raters) != len(manifest.rater_ids)
            or any(
                re.search(r"\b(agent|bot|llm|synthetic|unknown|anonymous)\b", name)
                for name in raters
            )
        ):
            raise ValueError("expected distinct non-empty rater IDs")
        if manifest.provenance == "human-adjudicated":
            if len(raters) < 2:
                raise ValueError("adjudication requires at least two raters")
        elif len(raters) != 1:
            raise ValueError("expert exploration requires one rater")
        items = []
        ids: set[str] = set()
        for number, line in enumerate(stream, start=2):
            row = json.loads(line, object_pairs_hook=_unique_keys)
            item = Item.model_validate(row)
            record = item.adjudication
            if (
                provenance_for(record) != "human"
                or record.model
                or record.produced_by
                or record.independence == "model"
                or "at" not in record.model_fields_set
                or not isinstance(row["adjudication"]["at"], str)
                or record.at.tzinfo is None
            ):
                raise ValueError(f"line {number} requires a timestamped human adjudication")
            if item.id in ids:
                raise ValueError(f"duplicate finding ID at line {number}")
            ids.add(item.id)
            items.append(item)
    if not items:
        raise ValueError("no findings")
    JevSettings.model_validate({"thresholdsByModel": {item.model: {} for item in items}})
    items.sort(key=lambda item: item.id)
    data = [manifest.model_dump(), *(item.model_dump(mode="json") for item in items)]
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return manifest, items, hashlib.sha256(canonical.encode()).hexdigest()


def _split(items: list[Item], rng: random.Random) -> tuple[list[Item], list[Item]]:
    train, test = [], []
    labels = list(LABELS)
    rng.shuffle(labels)
    for label in labels:
        group = [item for item in items if item.label == label]
        rng.shuffle(group)
        # Alternate odd leftovers to keep the total train size at floor(n/2).
        middle = (len(group) + int(len(train) < len(test))) // 2
        train.extend(group[:middle])
        test.extend(group[middle:])
    return train, test


def _fit(train: list[Item], baseline: Floors) -> Floors:
    """Maximize training hits with ordered cutoffs, preferring defaults on ties."""
    ordered = sorted(train, key=lambda item: item.score)
    grid = sorted({0.0, 1.0, *baseline.values(), *(item.score for item in ordered)})
    # For each upper cutoff, optimize the lower coordinate using prefix counts.
    # Hits = (suppress - keep) below low + (keep - escalate) below high
    # + total escalate. The last term is constant, so one sweep suffices.
    below: Counter[str] = Counter()
    best_low = (-len(train) - 1, -math.inf, 0.0)
    best = (-len(train) * 2 - 1, -math.inf, 0.0, 0.0)
    index = 0
    for high in grid:
        while index < len(ordered) and ordered[index].score < high:
            below[ordered[index].label] += 1
            index += 1
        best_low = max(
            best_low, (below["suppress"] - below["keep"], -abs(high - baseline[LIKELY]), high)
        )
        gain, proximity, low = best_low
        best = max(
            best,
            (
                gain + below["keep"] - below["escalate"],
                proximity - abs(high - baseline[CERTAIN]),
                low,
                high,
            ),
        )
    return {LIKELY: best[2], CERTAIN: best[3]}


def _metrics(test: list[Item], floors: Floors) -> Metrics:
    actual: Counter[str] = Counter()
    predicted: Counter[str] = Counter()
    correct: Counter[str] = Counter()
    settings = RepoSettings(jev=JevSettings(thresholds=floors))
    labels = {"possible": "suppress", "likely": "keep", "certain": "escalate"}
    for item in test:
        prediction = labels[bucket_confidence(item.score, settings=settings)]
        actual[item.label] += 1
        predicted[prediction] += 1
        if prediction == item.label:
            correct[prediction] += 1
    n = len(test)
    accuracy = correct.total() / n
    chance = sum(actual[label] * predicted[label] for label in LABELS) / n**2
    # Wilson interval applies to this test half alone. Never pool repeated items.
    z = 1.959963984540054
    scale = 1 + z * z / n
    center = (accuracy + z * z / (2 * n)) / scale
    radius = z * math.sqrt(accuracy * (1 - accuracy) / n + z * z / (4 * n * n)) / scale
    result: Metrics = {
        "accuracy": accuracy,
        "accuracy_ci95_low": max(0.0, center - radius),
        "accuracy_ci95_high": min(1.0, center + radius),
        "kappa": (accuracy - chance) / (1 - chance) if chance < 1 else None,
    }
    for label in LABELS:
        result[f"{label}_precision"] = (
            correct[label] / predicted[label] if predicted[label] else None
        )
        result[f"{label}_recall"] = correct[label] / actual[label] if actual[label] else None
    return result


def _spread(values: list[float | None]) -> dict[str, float | None]:
    valid = [value for value in values if value is not None]
    quantiles = statistics.quantiles(valid, n=20, method="inclusive") if len(valid) > 1 else valid
    return {
        "defined": len(valid),
        "mean": statistics.mean(valid) if valid else None,
        "sd": statistics.stdev(valid) if len(valid) > 1 else None,
        "min": min(valid, default=None),
        "max": max(valid, default=None),
        "p5": quantiles[0] if valid else None,
        "p95": quantiles[-1] if valid else None,
    }


def _evaluate(
    items: list[Item], baseline: Floors, rng: random.Random, args: argparse.Namespace
) -> dict[str, Any]:
    counts = Counter(item.label for item in items)
    result: dict[str, Any] = {
        "n": len(items),
        "counts": {label: counts[label] for label in LABELS},
        "status": "insufficient-data",
        "calibrated": False,
    }
    if min(result["counts"].values()) < args.min_per_class:
        return result | {"reason": "insufficient_class_support"}
    splits: list[dict[str, Any]] = []
    deltas: list[float | None] = []
    for _ in range(args.splits):
        train, test = _split(items, rng)
        fitted = _fit(train, baseline)
        old = _metrics(test, baseline)
        new = _metrics(test, fitted)
        before, after = old["accuracy"], new["accuracy"]
        assert before is not None
        assert after is not None
        deltas.append(after - before)
        splits.append(
            {
                "train_ids": [item.id for item in train],
                "test_ids": [item.id for item in test],
                "cutoffs": fitted,
                "baseline": old,
                "candidate": new,
            }
        )
    result["splits"] = splits
    for arm in ("baseline", "candidate"):
        result[arm] = {
            key: _spread([split[arm][key] for split in splits]) for key in splits[0][arm]
        }
    result["accuracy_delta"] = _spread(deltas)
    if len({item.score for item in items}) == 1:
        return result | {"reason": "constant_scores"}
    result["cutoffs"] = {
        key: statistics.median(split["cutoffs"][key] for split in splits) for key in baseline
    }
    if args.min_per_class < MIN_SUPPORT:
        reason = "smoke_test"
    elif not args.verified_sha256:
        reason = "unverified_dataset"
    elif result["accuracy_delta"]["mean"] < args.min_improvement:
        reason = "below_margin"
    else:
        return result | {"status": "calibrated", "calibrated": True}
    return result | {"status": "advisory", "reason": reason}


def _report(args: argparse.Namespace) -> dict[str, Any]:
    manifest, items, digest = _load(args.dataset)
    if args.verified_sha256 is not None and digest != args.verified_sha256:
        raise ValueError("verified digest does not match the dataset")
    seed = int(digest[:16], 16)
    rng = random.Random(seed)
    defaults = JevSettings().thresholds
    baseline = {key: defaults[key] for key in (LIKELY, CERTAIN)}
    groups: dict[str, list[Item]] = defaultdict(list)
    for item in items:
        groups[item.model].append(item)
    models = {model: _evaluate(rows, baseline, rng, args) for model, rows in groups.items()}
    exploratory = manifest.provenance == "human-expert-labels"
    if exploratory:
        for model in models.values():
            model.update(status="exploratory", calibrated=False)
    calibrated = all(model["calibrated"] for model in models.values())
    return {
        "schema_version": 1,
        "dataset_sha256": digest,
        "seed": seed,
        "provenance": manifest.provenance,
        "label_status": manifest.label_status,
        "rater_count": len(manifest.rater_ids),
        "label_provenance": dict(Counter(provenance_for(item.adjudication) for item in items)),
        "operator_verified": bool(args.verified_sha256),
        "status": "exploratory" if exploratory else "calibrated" if calibrated else "advisory",
        "calibrated": calibrated,
        "min_per_class": args.min_per_class,
        "min_class_warning": args.min_per_class < MIN_SUPPORT,
        "min_improvement": args.min_improvement,
        "split_count": args.splits,
        "spread": "split variance over overlapping samples",
        "shared_floors": baseline,
        "models": models,
    }


def _atomic_write(path: Path, content: str) -> None:
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        temporary = Path(directory) / path.name
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(path)


def _write(out: Path, report: dict[str, Any]) -> None:
    candidates = {
        name: model["cutoffs"]
        for name, model in report["models"].items()
        if "cutoffs" in model and model["accuracy_delta"]["mean"] >= report["min_improvement"]
    }
    validated = JevSettings.model_validate({"thresholdsByModel": candidates})
    header = (
        f"# {report['status']} proposal only | {datetime.now(UTC).date()} UTC\n"
        f"# dataset_sha256={report['dataset_sha256']} seed={report['seed']}\n"
    )
    content = json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n"
    candidate = header + yaml.safe_dump(validated.thresholds_by_model)
    out.mkdir(parents=True, exist_ok=True)
    _atomic_write(out / "report.json", content)
    _atomic_write(out / "thresholdsByModel.candidate.yaml", candidate)


def main(argv: list[str] | None = None) -> int:
    """Write an offline report and proposed overrides, returning 2 on refusal."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--min-per-class", type=int, default=MIN_SUPPORT)
    parser.add_argument("--splits", type=int, default=50)
    parser.add_argument("--min-improvement", type=float, default=0.0)
    parser.add_argument(
        "--verified-sha256",
        help="operator-attested canonical digest of independently verified human labels",
    )
    args = parser.parse_args(argv)
    try:
        if args.min_per_class < 2 or args.splits < 2 or not 0 <= args.min_improvement <= 1:
            raise ValueError("require >=2 per class, >=2 splits and improvement in [0,1]")
        if args.dataset.resolve() in {
            (args.out / name).resolve()
            for name in ("report.json", "thresholdsByModel.candidate.yaml")
        }:
            raise ValueError("dataset overlaps an output file")
        _write(args.out, _report(args))
    except ValidationError as exc:
        print(
            "Invalid calibration data:",
            exc.errors(include_input=False, include_context=False)[0]["type"],
            file=sys.stderr,
        )
        return 2
    except (OSError, ValueError) as exc:
        print("Calibration refused:", exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
