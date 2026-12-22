#!/usr/bin/env python3
"""Reduce recorded split-review part results into the committed sizing table.

The measurement is deterministic and offline: it reads archived split runs and
their recorded part evidence packets, never calls a model or the network, and
writes one row per exact reviewer binding when the observed cohort qualifies.

A part counts as completed when its recorded evidence packet proves a complete
read of its assigned lines and a terminal verdict. An objection (request changes,
blocking finding or a non-approval decision) still counts as completed because
the review finished. Unfinished reviews count against completion. Superseded
runs, infrastructure outcomes, fallback runs and advisory runs are excluded and
counted separately. Duplicate artifacts are deduplicated by evidence identity;
conflicting copies of the same evidence identity are rejected deterministically.

Exports:
    MeasurementError — invalid or contradictory measurement input.
    measure — reduce one input dataset and return the sizing table and counts.
    wilson_lower_bound — one-sided 95% Wilson score lower bound.
    main — CLI entry point writing a sizing table file.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date as date_type
from pathlib import Path
from typing import Any, Final

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts import split_review  # noqa: E402

INPUT_KIND: Final = "mergecraft-split-sizing-input"
TABLE_SCHEMA_VERSION: Final = split_review.SIZING_TABLE_SCHEMA_VERSION
TABLE_KIND: Final = split_review.SIZING_TABLE_KIND
METHOD: Final = split_review.SIZING_METHOD
Z_95_ONE_SIDED: Final = split_review.SIZING_Z_95_ONE_SIDED
MIN_SAMPLES: Final = split_review.SIZING_MIN_SAMPLES
TARGET_COMPLETION: Final = split_review.SIZING_TARGET_COMPLETION
_BINDING_FIELDS: Final = (
    "model",
    "harness",
    "harness_version",
    "action_image",
    "coverage_implementation",
)
_ELIGIBLE_RUN_KINDS: Final = frozenset({"manual", "shadow", "auto"})
_EXCLUDED_RUN_KINDS: Final = frozenset({"fallback", "advisory"})
_ISO_DATE: Final = 10


class MeasurementError(ValueError):
    """The measurement input is malformed or contains conflicting evidence."""


@dataclass(frozen=True)
class _Observation:
    run_id: str
    change_id: str
    head_sha: str
    run_kind: str
    superseded: bool
    binding: dict[str, str]
    part: int
    attempt: int
    evidence_id: str
    hunks: int
    diff_lines: int
    plan: Mapping[str, Any]
    record: object


def wilson_lower_bound(completed: int, measured: int) -> float:
    """Return the one-sided 95% Wilson score lower bound of ``completed / measured``."""
    try:
        return split_review.wilson_lower_bound(completed, measured)
    except ValueError as err:
        raise MeasurementError(str(err)) from err


def _require_mapping(value: object, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        msg = f"{where} must be an object"
        raise MeasurementError(msg)
    return value


def _require_string(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        msg = f"{where} must be a non-empty string"
        raise MeasurementError(msg)
    return value.strip()


def _require_int(value: object, where: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        msg = f"{where} must be an integer >= {minimum}"
        raise MeasurementError(msg)
    return value


def _normalize_binding(value: object, where: str) -> dict[str, str]:
    binding = _require_mapping(value, where)
    normalized: dict[str, str] = {}
    for field in _BINDING_FIELDS:
        normalized[field] = _require_string(binding.get(field), f"{where}.{field}")
    return normalized


def _validate_date(value: str) -> str:
    if not isinstance(value, str) or len(value) != _ISO_DATE:
        msg = "measurement date must be YYYY-MM-DD"
        raise MeasurementError(msg)
    try:
        parsed = date_type.fromisoformat(value)
    except ValueError as err:
        msg = "measurement date must be YYYY-MM-DD"
        raise MeasurementError(msg) from err
    if parsed.isoformat() != value:
        msg = "measurement date must be YYYY-MM-DD"
        raise MeasurementError(msg)
    return value


def _canonical(value: object) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError) as err:
        msg = "measurement input is not JSON-serializable"
        raise MeasurementError(msg) from err


def _observations(dataset: Mapping[str, Any]) -> tuple[list[_Observation], dict[str, int]]:
    counts = {
        "observations": 0,
        "duplicates": 0,
        "superseded": 0,
        "infrastructure": 0,
        "fallback": 0,
        "advisory": 0,
        "unfinished": 0,
        "completed": 0,
        "eligible": 0,
    }
    kind = dataset.get("kind")
    if kind != INPUT_KIND:
        msg = f"sizing input kind must be {INPUT_KIND!r}"
        raise MeasurementError(msg)
    runs = dataset.get("runs")
    if not isinstance(runs, Sequence) or isinstance(runs, (str, bytes)):
        msg = "sizing input runs must be a list"
        raise MeasurementError(msg)
    current_heads_raw = dataset.get("current_heads", {})
    current_heads = _require_mapping(current_heads_raw, "current_heads")
    current_heads_map = {
        _require_string(key, "current_heads key"): _require_string(value, "current_heads value")
        for key, value in current_heads.items()
    }

    raw: list[_Observation] = []
    for run_index, run_value in enumerate(runs):
        run = _require_mapping(run_value, f"runs[{run_index}]")
        records = run.get("records", [])
        if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
            msg = f"runs[{run_index}].records must be a list"
            raise MeasurementError(msg)
        if not records:
            continue
        run_id = str(run.get("run_id", ""))
        change_id = _require_string(run.get("change_id"), f"runs[{run_index}].change_id")
        head_sha = _require_string(run.get("head_sha"), f"runs[{run_index}].head_sha")
        run_kind = _require_string(run.get("run_kind"), f"runs[{run_index}].run_kind")
        if run_kind not in _ELIGIBLE_RUN_KINDS and run_kind not in _EXCLUDED_RUN_KINDS:
            msg = f"runs[{run_index}].run_kind is unknown: {run_kind!r}"
            raise MeasurementError(msg)
        binding = _normalize_binding(run.get("binding"), f"runs[{run_index}].binding")
        plan_value = run.get("plan")
        plan = _require_mapping(plan_value, f"runs[{run_index}].plan")
        plan_head = plan.get("head_sha")
        if not isinstance(plan_head, str) or plan_head != head_sha:
            msg = f"runs[{run_index}].head_sha must match plan.head_sha"
            raise MeasurementError(msg)
        raw_superseded = run.get("superseded", False)
        if not isinstance(raw_superseded, bool):
            msg = f"runs[{run_index}].superseded must be a boolean"
            raise MeasurementError(msg)
        superseded = raw_superseded
        current = current_heads_map.get(change_id)
        if current is not None and head_sha != current:
            superseded = True
        for record_index, record_value in enumerate(records):
            where = f"runs[{run_index}].records[{record_index}]"
            item = _require_mapping(record_value, where)
            evidence_id = _require_string(item.get("evidence_id"), f"{where}.evidence_id")
            raw.append(
                _Observation(
                    run_id=run_id,
                    change_id=change_id,
                    head_sha=head_sha,
                    run_kind=run_kind,
                    superseded=superseded,
                    binding=binding,
                    part=_require_int(item.get("part"), f"{where}.part", minimum=1),
                    attempt=_require_int(item.get("attempt", 1), f"{where}.attempt", minimum=1),
                    evidence_id=evidence_id,
                    hunks=_require_int(item.get("hunks"), f"{where}.hunks", minimum=1),
                    diff_lines=_require_int(
                        item.get("diff_lines"), f"{where}.diff_lines", minimum=1
                    ),
                    plan=plan,
                    record=item.get("record"),
                )
            )
    counts["observations"] = len(raw)

    by_evidence: dict[str, list[_Observation]] = {}
    for observation in raw:
        by_evidence.setdefault(observation.evidence_id, []).append(observation)
    deduplicated: list[_Observation] = []
    for evidence_id in sorted(by_evidence):
        group = by_evidence[evidence_id]
        fingerprints = {
            _canonical(
                {
                    "change_id": item.change_id,
                    "head_sha": item.head_sha,
                    "run_kind": item.run_kind,
                    "superseded": item.superseded,
                    "binding": item.binding,
                    "part": item.part,
                    "hunks": item.hunks,
                    "diff_lines": item.diff_lines,
                    "plan": item.plan,
                    "record": item.record,
                }
            )
            for item in group
        }
        if len(fingerprints) > 1:
            digest = hashlib.sha256("\n".join(sorted(fingerprints)).encode("utf-8")).hexdigest()[
                :12
            ]
            msg = (
                f"conflicting duplicate evidence_id {evidence_id!r}: "
                f"{len(fingerprints)} differing copies ({digest})"
            )
            raise MeasurementError(msg)
        ordered = sorted(group, key=lambda row: (row.run_id, row.part, row.attempt))
        deduplicated.append(ordered[0])
        counts["duplicates"] += len(group) - 1

    attempts: dict[tuple[str, str, str, int, int], list[_Observation]] = {}
    for observation in deduplicated:
        attempt_key = (
            observation.run_id,
            observation.change_id,
            observation.head_sha,
            observation.part,
            observation.attempt,
        )
        attempts.setdefault(attempt_key, []).append(observation)
    unique: list[_Observation] = []
    for attempt_key in sorted(attempts):
        group = attempts[attempt_key]
        fingerprints = {
            _canonical(
                {
                    "change_id": item.change_id,
                    "head_sha": item.head_sha,
                    "run_kind": item.run_kind,
                    "superseded": item.superseded,
                    "binding": item.binding,
                    "part": item.part,
                    "hunks": item.hunks,
                    "diff_lines": item.diff_lines,
                    "plan": item.plan,
                    "record": item.record,
                }
            )
            for item in group
        }
        if len(fingerprints) > 1:
            digest = hashlib.sha256("\n".join(sorted(fingerprints)).encode("utf-8")).hexdigest()[
                :12
            ]
            run_id, change_id, head_sha, part, attempt = attempt_key
            msg = (
                f"conflicting duplicate attempt {change_id}@{head_sha[:12]} "
                f"run {run_id} part {part} attempt {attempt} ({digest})"
            )
            raise MeasurementError(msg)
        ordered = sorted(group, key=lambda row: row.evidence_id)
        unique.append(ordered[0])
        counts["duplicates"] += len(group) - 1
    return unique, counts


def _is_infrastructure(record: object, part: int) -> bool:
    if not isinstance(record, Mapping):
        return False
    candidate = dict(record)
    candidate.setdefault("part", part)
    try:
        problem = split_review._result_problem(candidate)
    except (KeyError, TypeError, ValueError):
        return False
    return bool(problem and problem.startswith("the review run ended infra_error:"))


def _completed(observation: _Observation) -> bool | None:
    """Return True/False for completion, or None when the part was infrastructure."""
    if _is_infrastructure(observation.record, observation.part):
        return None
    record = observation.record
    if not isinstance(record, Mapping):
        return False
    unfinished, _objections = split_review.review_part(
        dict(observation.plan), observation.part, dict(record)
    )
    return not unfinished


@dataclass(frozen=True)
class _MeasuredObservation:
    hunks: int
    diff_lines: int
    completed: bool


def _row_for_group(
    binding: dict[str, str], observations: list[_MeasuredObservation], measurement_date: str
) -> dict[str, Any] | None:
    hunk_values = sorted({item.hunks for item in observations})
    line_values = sorted({item.diff_lines for item in observations})
    best: tuple[int, int, int, int, float] | None = None
    for hunk_limit in hunk_values:
        for line_limit in line_values:
            within = [
                item
                for item in observations
                if item.hunks <= hunk_limit and item.diff_lines <= line_limit
            ]
            measured = len(within)
            if measured < MIN_SAMPLES:
                continue
            completed = sum(1 for item in within if item.completed)
            lower = wilson_lower_bound(completed, measured)
            if lower < TARGET_COMPLETION:
                continue
            candidate = (hunk_limit, line_limit, measured, completed, lower)
            if best is None or (hunk_limit, line_limit) >= (best[0], best[1]):
                best = candidate
    if best is None:
        return None
    hunk_limit, line_limit, measured, completed, lower = best
    return {
        **binding,
        "max_part_hunks": hunk_limit,
        "max_part_diff_lines": line_limit,
        "measured_parts": measured,
        "completed_parts": completed,
        "lower_bound": lower,
        "method": METHOD,
        "date": measurement_date,
    }


def measure(dataset: Mapping[str, Any], *, date: str) -> dict[str, Any]:
    """Reduce one recorded-part dataset to a sizing table and evidence counts."""
    measurement_date = _validate_date(date)
    observations, counts = _observations(dataset)
    grouped: dict[tuple[str, ...], list[_MeasuredObservation]] = {}
    for observation in observations:
        if observation.run_kind in _EXCLUDED_RUN_KINDS:
            counts[observation.run_kind] += 1
            continue
        if observation.superseded:
            counts["superseded"] += 1
            continue
        completion = _completed(observation)
        if completion is None:
            counts["infrastructure"] += 1
            continue
        counts["eligible"] += 1
        if completion:
            counts["completed"] += 1
        else:
            counts["unfinished"] += 1
        key = tuple(observation.binding[field] for field in _BINDING_FIELDS)
        grouped.setdefault(key, []).append(
            _MeasuredObservation(
                hunks=observation.hunks,
                diff_lines=observation.diff_lines,
                completed=completion,
            )
        )

    rows: list[dict[str, Any]] = []
    for key in sorted(grouped):
        binding = dict(zip(_BINDING_FIELDS, key, strict=True))
        group = grouped[key]
        row = _row_for_group(binding, group, measurement_date)
        if row is not None:
            rows.append(row)
    table = {
        "schemaVersion": TABLE_SCHEMA_VERSION,
        "kind": TABLE_KIND,
        "method": METHOD,
        "minSamples": MIN_SAMPLES,
        "targetCompletion": TARGET_COMPLETION,
        "rows": rows,
    }
    return {"table": table, "counts": counts}


def _load_input(path: Path) -> dict[str, Any]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except OSError as err:
        msg = f"cannot read measurement input {path}: {err.strerror or err}"
        raise MeasurementError(msg) from err
    except ValueError as err:
        msg = f"measurement input {path} is not valid JSON"
        raise MeasurementError(msg) from err
    data = _require_mapping(loaded, str(path))
    return dict(data)


def _merge_inputs(paths: Sequence[Path]) -> dict[str, Any]:
    merged: dict[str, Any] = {
        "schemaVersion": 1,
        "kind": INPUT_KIND,
        "runs": [],
        "current_heads": {},
    }
    for path in paths:
        data = _load_input(path)
        if data.get("kind") != INPUT_KIND:
            msg = f"measurement input {path} kind must be {INPUT_KIND!r}"
            raise MeasurementError(msg)
        runs = data.get("runs", [])
        if not isinstance(runs, Sequence) or isinstance(runs, (str, bytes)):
            msg = f"measurement input {path} runs must be a list"
            raise MeasurementError(msg)
        merged["runs"].extend(runs)
        heads = data.get("current_heads", {})
        if heads:
            heads_map = _require_mapping(heads, "current_heads")
            for change_id, head in heads_map.items():
                key = str(change_id)
                value = _require_string(head, "current_heads value")
                existing = merged["current_heads"].get(key)
                if existing is not None and existing != value:
                    msg = f"conflicting current_heads for {key}"
                    raise MeasurementError(msg)
                merged["current_heads"][key] = value
    return merged


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Reduce recorded split-review parts into a sizing table."
    )
    parser.add_argument(
        "--input",
        action="append",
        required=True,
        type=Path,
        help="recorded measurement input JSON (repeatable)",
    )
    parser.add_argument("--out", required=True, type=Path, help="sizing table JSON output")
    parser.add_argument(
        "--date",
        required=True,
        help="measurement date recorded on each row (YYYY-MM-DD)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        dataset = _merge_inputs(args.input)
        result = measure(dataset, date=args.date)
        table = result["table"]
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(table, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except (MeasurementError, OSError) as err:
        print(f"::error title=mergecraft split sizing::{err}", file=sys.stderr)
        return 1
    print(
        f"wrote {len(table['rows'])} sizing row(s) to {args.out} "
        f"(eligible={result['counts']['eligible']} completed={result['counts']['completed']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
