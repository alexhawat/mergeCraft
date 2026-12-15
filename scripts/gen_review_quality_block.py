#!/usr/bin/env python3
"""Generate the README's review-quality block from the published campaign.

Module: scripts.gen_review_quality_block
Depends: argparse, difflib, json, re, sys, evals.campaign_cases,
    mergecraft.evals.release

Splices the block between ``<!-- BEGIN:review-quality -->`` and
``<!-- END:review-quality -->`` in ``README.md``. The generator calls
``check_published_detection`` on the published result and sealed input
directories. A passing campaign renders each provider's precision, recall,
unsafe-approval rate and false-block rate with its 95 percent interval, the
case counts per class, the campaign id and date, and a link to ``report.md``.
Any refusal (including a synthetic tree) renders the not-yet-measured note.
It never reads the labelled-PR suite or ``latest.json``.

Exports:
    format_review_quality_block — Render the blockquote block for a summary.
    render_readme_block — Validate the published campaign and render its block.
    main — regenerate (default) or ``--check`` the README review-quality block.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mergecraft.evals.release import CampaignSummary, check_published_detection

if TYPE_CHECKING:
    from collections.abc import Mapping

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

README_PATH = REPO_ROOT / "README.md"
PUBLISHED_RESULTS = REPO_ROOT / "evals" / "results" / "campaigns" / "published"
PUBLISHED_INPUTS = REPO_ROOT / "evals" / "campaigns" / "published"

BEGIN_MARKER = "<!-- BEGIN:review-quality -->"
END_MARKER = "<!-- END:review-quality -->"
QUALITY_ISSUE = "https://github.com/alexhawat/mergeCraft/issues/1379"
REPORT_LINK = "evals/results/campaigns/published/report.md"

NOT_MEASURED_NOTE = (
    "> **Review quality is not yet measured.** No published precision or recall figure exists yet; the\n"
    f"> [review-quality tracking issue]({QUALITY_ISSUE}) records the\n"
    "> work to produce one.\n"
)


def _rate(value: float | None) -> str:
    if value is None:
        return "not measured"
    return f"{value:.2%}"


def _interval(value: tuple[float, float] | None) -> str:
    if value is None:
        return "[undefined]"
    return f"[{value[0]:.2%}, {value[1]:.2%}]"


def _rate_with_interval(value: float | None, interval: tuple[float, float] | None) -> str:
    return f"{_rate(value)} {_interval(interval)}"


def format_review_quality_block(
    summary: Mapping[str, Any] | CampaignSummary,
    cases: Mapping[str, Any] | None = None,
) -> str:
    """Render the README review-quality blockquote from one validated campaign summary."""
    parsed = (
        summary if isinstance(summary, CampaignSummary) else CampaignSummary.model_validate(summary)
    )
    campaign_id = parsed.campaign_id
    raw_date = (parsed.model_extra or {}).get("campaign_date")
    campaign_date = raw_date if isinstance(raw_date, str) and raw_date else "date not recorded"
    lines = [
        f"> **Review quality is measured.** Published campaign `{campaign_id}` "
        f"({campaign_date}); see the [review-quality tracking issue]({QUALITY_ISSUE}) "
        f"and the [published report]({REPORT_LINK}).",
        ">",
        "> | Provider / model | Precision (95 percent CI) | Recall (95 percent CI) | "
        "Unsafe-approval rate (95 percent CI) | False-block rate (95 percent CI) |",
        "> |---|---|---|---|---|",
    ]
    for provider in parsed.providers:
        lines.append(
            f"> | `{provider.model}` | "
            f"{_rate_with_interval(provider.precision, provider.precision_interval_95)} | "
            f"{_rate_with_interval(provider.recall, provider.recall_interval_95)} | "
            f"{_rate_with_interval(provider.unsafe_approval_rate, provider.unsafe_approval_rate_interval_95)} | "
            f"{_rate_with_interval(provider.false_block_rate, provider.false_block_rate_interval_95)} |"
        )
    if cases is not None:
        from evals.campaign_cases import validate_case_list

        report = validate_case_list(cases)
        lines.append(f"> Cases: {report.defective} defect-bearing, {report.clean} clean.")
    lines.append("")
    return "\n".join(lines)


def render_readme_block(results_dir: Path | None = None, inputs_dir: Path | None = None) -> str:
    """Render the block for the published campaign, or the not-measured note on a refusal."""
    results = results_dir if results_dir is not None else PUBLISHED_RESULTS
    inputs = inputs_dir if inputs_dir is not None else PUBLISHED_INPUTS
    check = check_published_detection(results, manifest_root=inputs)
    if not check.passed:
        return NOT_MEASURED_NOTE
    summary = json.loads((results / "summary.json").read_text(encoding="utf-8"))
    cases_path = inputs / "cases.json"
    cases = json.loads(cases_path.read_text(encoding="utf-8")) if cases_path.is_file() else None
    return format_review_quality_block(summary, cases)


def _splice_readme(text: str, block: str, *, path: Path) -> str:
    pattern = re.compile(re.escape(BEGIN_MARKER) + r"\n.*?" + re.escape(END_MARKER), re.DOTALL)
    if not pattern.search(text):
        raise SystemExit(f"{path}: sentinel pair not found: {BEGIN_MARKER} / {END_MARKER}")
    replacement = f"{BEGIN_MARKER}\n{block}{END_MARKER}"
    return pattern.sub(lambda _match: replacement, text, count=1)


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def main(argv: list[str] | None = None) -> int:
    """Regenerate (default) or ``--check`` the README review-quality block."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero (with a unified diff) when the README block drifts.",
    )
    args = parser.parse_args(argv)
    current = README_PATH.read_text(encoding="utf-8")
    generated = _splice_readme(current, render_readme_block(), path=README_PATH)
    if args.check:
        if generated == current:
            print(
                f"{_display_path(README_PATH)}: review-quality block matches the published result"
            )
            return 0
        diff = difflib.unified_diff(
            current.splitlines(keepends=True),
            generated.splitlines(keepends=True),
            fromfile=str(README_PATH),
            tofile=f"{README_PATH} (generated)",
        )
        sys.stdout.writelines(diff)
        print(
            f"{_display_path(README_PATH)}: review-quality block drifted (run: make docs)",
            file=sys.stderr,
        )
        return 1
    README_PATH.write_text(generated, encoding="utf-8")
    print(f"wrote {_display_path(README_PATH)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
