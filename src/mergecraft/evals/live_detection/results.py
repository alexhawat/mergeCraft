"""Write JSON and markdown summaries under ``evals/results``."""

from __future__ import annotations

import json
from dataclasses import fields, is_dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from mergecraft.utils.atomic_write import write_text_atomically

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.evals.live_detection.scoring import DetectionScoringReport


def _jsonable(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump(mode="json"))
    if is_dataclass(value):
        return {field.name: _jsonable(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, tuple):
        return [_jsonable(v) for v in value]
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    return value


def write_run_results(
    report: DetectionScoringReport,
    *,
    results_dir: Path,
    extra: dict[str, Any] | None = None,
) -> tuple[Path, Path]:
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    json_path = results_dir / f"live_detection_{stamp}.json"
    md_path = results_dir / f"live_detection_{stamp}.md"
    payload: dict[str, Any] = {
        "kind": "live_detection_eval",
        "generated_at": datetime.now(UTC).isoformat(),
        "report": _jsonable(report),
    }
    if extra:
        payload.update(extra)
    write_text_atomically(json_path, json.dumps(payload, indent=2) + "\n")
    if report.recall is None or report.recall_wilson_95 is None:
        recall_line = "- recall: no data"
    else:
        recall_line = (
            f"- recall: {report.recall:.3f} (Wilson 95% {report.recall_wilson_95[0]:.3f}"
            f"-{report.recall_wilson_95[1]:.3f})"
        )
    if report.clean_fp_rate is None or report.clean_fp_bootstrap_95 is None:
        fp_line = "- clean FP rate: no data"
    else:
        fp_line = (
            f"- clean FP rate: {report.clean_fp_rate:.3f} "
            f"(bootstrap 95% {report.clean_fp_bootstrap_95[0]:.3f}"
            f"-{report.clean_fp_bootstrap_95[1]:.3f})"
        )
    md = ["# Live detection eval run", ""]
    if report.confirmed_cases == 0:
        md.extend(["No human-confirmed cases; nothing was measured.", ""])
    md.extend(
        [
            f"- mode: **{report.mode}**",
            f"- measured cases: {report.confirmed_cases} confirmed; "
            f"{report.unconfirmed_cases} unconfirmed",
            f"- repeats: {report.repeats}",
            recall_line,
            fp_line,
            f"- false positives on clean: {report.false_positives_on_clean}",
            f"- model pin: `{report.model_pin}`",
            f"- config pin: `{report.config_pin}`",
            "",
        ]
    )
    write_text_atomically(md_path, "\n".join(md) + "\n")
    return json_path, md_path


__all__ = ["write_run_results"]
