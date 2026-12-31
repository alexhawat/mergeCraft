"""Render the published campaign results page from its committed summary.

The page is generated, never edited: every number comes from ``summary.json``
and every case count from the frozen case list. Regenerating it is
byte-identical, so ``quality-report-check`` fails on drift. A synthetic input
renders a page whose first line says so and can never be read as a result.

Module: evals.quality_report
Depends: (stdlib only)

Exports:
    Functions:
        render_quality_report — Render the Markdown page.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

from mergecraft.evals.campaign import OPERATOR_CUSTODY_DISCLOSURE
from mergecraft.evals.release import CampaignSummary

SYNTHETIC_BANNER = "SYNTHETIC — not a result"
LOCATION_NOTE = "location-matched; no model judge"
# The page lives at evals/results/campaigns/<id>/report.md.
PROTOCOL_LINK = "../../../../docs/eval-methodology.md#reproducible-live-campaign"


def _is_synthetic(summary: Mapping[str, Any], cases: Mapping[str, Any]) -> bool:
    campaign_id = str(summary.get("campaign_id") or cases.get("campaign_id") or "")
    return bool(summary.get("synthetic") or cases.get("synthetic")) or campaign_id.startswith(
        "synthetic-"
    )


def _settlement(label_status: Any) -> str:
    if label_status == "unanimous":
        return "no disagreements to settle; both raters labelled independently and agreed"
    if label_status == "jointly_adjudicated":
        return (
            "settled by the two raters together; joint settlement is weaker evidence "
            "than an independent third person"
        )
    if label_status == "independently_adjudicated":
        return "settled by a third person"
    return "settlement method not recorded"


def _interval(value: Any) -> str:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return "[undefined]"
    return f"[{float(value[0]):.2%}, {float(value[1]):.2%}]"


def _rate(value: Any) -> str:
    return "undefined" if value is None else f"{float(value):.2%}"


def _case_summary(cases: Mapping[str, Any]) -> str:
    """Count the frozen cases by class and licence."""
    all_cases = list(cases.get("cases", []))
    included = [entry for entry in all_cases if entry["provenance"].get("excluded_reason") is None]
    classes = Counter(entry["provenance"]["class"] for entry in included)
    licences = Counter(entry["provenance"]["licence_spdx"] for entry in included)
    languages = Counter(entry["provenance"].get("language") or "not recorded" for entry in included)
    return "\n".join(
        [
            f"- Cases: {classes['defective']} defect-bearing, {classes['clean']} clean "
            f"({len(included)} included, {len(all_cases) - len(included)} excluded).",
            "- Languages: "
            + ", ".join(f"{name} ({count})" for name, count in sorted(languages.items())),
            "- Licences: "
            + ", ".join(f"{name} ({count})" for name, count in sorted(licences.items())),
        ]
    )


def render_quality_report(summary: Mapping[str, Any], cases: Mapping[str, Any]) -> str:
    """Render the results page from the campaign summary and case list.

    Args:
        summary: The committed campaign summary.
        cases: The frozen case list.

    Returns:
        str: The Markdown page, ending with a newline.

    Examples:
        >>> render_quality_report({"providers": []}, {"cases": []}).splitlines()[0]
        'SYNTHETIC — not a result'
    """
    lines: list[str] = []
    if _is_synthetic(summary, cases):
        lines.extend([SYNTHETIC_BANNER, ""])
    lines.extend(
        [
            f"# Review-quality campaign: {summary.get('campaign_id', 'unknown')}",
            "",
            f"Protocol: [{PROTOCOL_LINK}]({PROTOCOL_LINK}). Labels: {LOCATION_NOTE}.",
            "",
        ]
    )
    case_text = _case_summary(cases)
    label_receipt = summary.get("label_receipt") or {}
    raters = label_receipt.get("raters") or []
    lines.extend(
        [
            "## Cases and labels",
            "",
            case_text,
            "- Raters: " + (", ".join(f"`{rater}`" for rater in raters) or "not recorded"),
            "- Disagreements: " + _settlement(label_receipt.get("label_status")),
            f"- Agreement before discussion: raw agreement "
            f"{_number(label_receipt.get('raw_agreement'))}; case-class κ: "
            f"{_number(label_receipt.get('case_kappa'))}; location agreement: "
            f"{_number(label_receipt.get('location_agreement'))}",
            "",
            "## Results per provider",
            "",
            "| Provider / model | Cases | Completed reviews | Failed attempts | "
            "Discarded attempts | Precision (95% CI) | "
            "Recall (95% CI) | F1 | Unsafe-approval rate (95% CI) | "
            "False-block rate (95% CI) | Clean-case false-positive rate | "
            "Between-run SD (precision / recall / unsafe / false-block) | "
            "Median latency | Cost |",
            "|---|---:|---:|---:|---:|---|---|---:|---|---|---:|---|---:|",
        ]
    )
    for provider in summary.get("providers", []):
        counts = provider.get("counts") or {}
        lines.append(
            f"| `{provider.get('model')}` | {summary.get('case_count')} | "
            f"{provider.get('completed_reviews')} | "
            f"{counts.get('attempts', 0) - provider.get('completed_reviews', 0)} | "
            f"{provider.get('discarded_attempts', 'not recorded')} | "
            f"{_rate(provider.get('precision'))} {_interval(provider.get('precision_interval_95'))} | "
            f"{_rate(provider.get('recall'))} {_interval(provider.get('recall_interval_95'))} | "
            f"{_number(provider.get('f1'))} | "
            f"{_rate(provider.get('unsafe_approval_rate'))} "
            f"{_interval(provider.get('unsafe_approval_rate_interval_95'))} | "
            f"{_rate(provider.get('false_block_rate'))} "
            f"{_interval(provider.get('false_block_rate_interval_95'))} | "
            f"{_rate(provider.get('clean_case_fp_rate'))} | "
            f"{_number(provider.get('precision_run_stdev'))} / "
            f"{_number(provider.get('recall_run_stdev'))} / "
            f"{_number(provider.get('unsafe_approval_rate_run_stdev'))} / "
            f"{_number(provider.get('false_block_rate_run_stdev'))} | "
            f"{_number(provider.get('median_latency_seconds'))}s | "
            f"{_cost(provider)} |"
        )
    lines.extend(
        [
            "",
            "## Pins and provenance",
            "",
            f"- mergeCraft commit: `{summary.get('mergecraft_commit')}`; corpus commit: "
            f"`{summary.get('corpus_commit')}`.",
        ]
    )
    for provider in summary.get("providers", []):
        lines.append(
            f"- Model pin: `{provider.get('model')}` ({provider.get('provider')}); "
            f"known cost: {_rate(provider.get('total_cost_usd')) if provider.get('total_cost_usd') is not None else 'unknown'}."
        )
    for model in summary.get("unversioned_models") or []:
        lines.append(
            f"- `{model}` is not a fixed version. Its provider publishes no versioned "
            f"identifier, so the model behind the name may have changed between "
            f"{summary.get('campaign_date')} and {summary.get('last_run_date')}, when these "
            f"runs started, and may differ now."
        )
    if summary.get("operator_custody"):
        lines.append(f"- {OPERATOR_CUSTODY_DISCLOSURE}")
    lines.extend(
        [
            "- Costs are what the provider's CLI reported or, where it reports none, an "
            "estimate at published list prices. Neither is a bill for a subscription login.",
            f"- Protocol: `protocol_sha256:{summary.get('protocol_sha256')}`; "
            f"manifest `campaign_sha256:{summary.get('campaign_sha256')}`.",
            f"- Repetitions: {summary.get('repetitions')}; bootstrap: "
            f"{summary.get('bootstrap_samples')} resamples, seed "
            f"{summary.get('bootstrap_seed')}.",
            "",
        ]
    )
    return "\n".join(lines)


def _number(value: Any) -> str:
    return "undefined" if value is None else f"{float(value):.4f}"


def _cost(provider: Mapping[str, Any]) -> str:
    total = provider.get("total_cost_usd")
    return "unknown" if total is None else f"${float(total):.4f}"


def _main(argv: list[str] | None = None) -> int:
    """Render or check one results page."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("command", choices=["render", "check"])
    parser.add_argument("summary", type=Path)
    parser.add_argument("cases", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args(argv)
    try:
        summary = json.loads(args.summary.read_text(encoding="utf-8"))
        cases = json.loads(args.cases.read_text(encoding="utf-8"))
        CampaignSummary.model_validate(summary)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"quality report refused: {exc}\n")
        return 1
    rendered = render_quality_report(summary, cases)
    if args.command == "render":
        args.report.write_text(rendered, encoding="utf-8")
        return 0
    try:
        current = args.report.read_text(encoding="utf-8")
    except OSError:
        sys.stderr.write(f"quality report drift: {args.report} is missing\n")
        return 1
    if current != rendered:
        sys.stderr.write(f"quality report drift: regenerate {args.report}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
