"""Prepare and freeze two independent adjudication label sets.

``blank`` renders one rater's labelling sheet from the frozen case list — the
case metadata only, never reviewer output and never the other rater's labels.
``compare`` lists every disagreement into a resolution template the raters fill
in writing. ``freeze`` writes the ``1.1.0`` label receipt that pins both label
files and the resolution.

Module: evals.adjudication_pair
Depends: mergecraft.evals.publication, pydantic

Exports:
    Functions:
        blank_sheet — Render one rater's blank labelling sheet.
        compare_labels — Build the written-resolution template.
        freeze_receipt — Write the publishable two-rater receipt.
        pin_receipt — Pin a frozen receipt hash in the manifest and refresh the protocol.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from evals.campaign_cases import validate_case_list
from mergecraft.evals.campaign import BenchmarkCampaignManifest
from mergecraft.evals.labelling import (
    DetectionLabelReceipt,
    LabelSet,
    compute_label_agreement,
    label_status_for_resolver,
    load_label_receipt,
    rater_key,
)
from mergecraft.utils.atomic_write import write_text_atomically

if TYPE_CHECKING:
    from collections.abc import Mapping


def _load_json(path: Path) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return payload


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _json_text(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomically(path, _json_text(payload))


def blank_sheet(cases_path: Path, rater: str) -> str:
    """Render one rater's blank labelling sheet from the frozen case list."""
    if not rater.strip():
        raise ValueError("a labelling sheet needs a rater identity")
    document = _load_json(cases_path)
    included = [
        entry for entry in document["cases"] if entry["provenance"]["excluded_reason"] is None
    ]
    return render_sheet(included, rater)


def render_sheet(included: list[dict[str, Any]], rater: str) -> str:
    """Render the canonical blank form, also used to verify a blind transfer."""
    lines = [
        f"# Adjudication sheet — {rater}",
        "",
        "Label each case blind: do not open the reviewer's output and do not read",
        "the other rater's sheet. Mark the class (`clean` or `defective`) and every",
        "implicated `path:line` location.",
        "",
        "| Case | Repository | Pull request | Base | Head | Licence |",
        "|---|---|---|---|---|---|",
    ]
    for entry in included:
        provenance = entry["provenance"]
        lines.append(
            f"| `{entry['case_id']}` | `{provenance['source_repo']}` | "
            f"{provenance['pull_url']} | `{provenance['base_sha'][:12]}` | "
            f"`{provenance['head_sha'][:12]}` | `{provenance['licence_spdx']}` |"
        )
    lines.extend(
        [
            "",
            "## Labels",
            "",
            "| Case | Class | Locations | Notes |",
            "|---|---|---|---|",
            *[f"| `{entry['case_id']}` | | | |" for entry in included],
            "",
        ]
    )
    return "\n".join(lines)


def compare_labels(
    labels_a: Path, labels_b: Path, *, slack: int
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the resolution template and the computed agreement."""
    first = _load_json(labels_a)
    second = _load_json(labels_b)
    if rater_key(str(first["rater"])) == rater_key(str(second["rater"])):
        raise ValueError("label sets must name two distinct raters")
    if set(first["cases"]) != set(second["cases"]):
        raise ValueError("the two label sets cover different case ids")
    agreement = compute_label_agreement(
        {str(first["rater"]): first, str(second["rater"]): second}, slack=slack
    )
    cases: dict[str, Any] = {}
    for case_id in sorted(first["cases"]):
        left = first["cases"][case_id]
        right = second["cases"][case_id]
        agrees = left == right
        cases[case_id] = {
            "raters": {str(first["rater"]): left, str(second["rater"]): right},
            "final": dict(left) if agrees else None,
            "discussion": None,
            "agreed_by": [str(first["rater"]), str(second["rater"])] if agrees else [],
            "date": None,
        }
    resolution = {
        "synthetic": bool(first.get("synthetic") or second.get("synthetic")),
        "resolved_by": "",
        "resolved_at": "",
        "cases": cases,
    }
    return resolution, agreement.model_dump(mode="json")


def freeze_receipt(
    *,
    manifest_path: Path,
    cases_path: Path,
    labels_a: Path,
    labels_b: Path,
    resolution_path: Path,
    output_path: Path,
    slack: int,
) -> dict[str, Any]:
    """Write the ``1.1.0`` receipt that pins both label files and the resolution."""
    manifest = BenchmarkCampaignManifest.model_validate_json(manifest_path.read_bytes())
    validate_case_list(
        _load_json(cases_path), manifest_case_ids={c.case_id for c in manifest.cases}
    )
    first = _load_json(labels_a)
    second = _load_json(labels_b)
    first_set = LabelSet.model_validate(first)
    second_set = LabelSet.model_validate(second)
    if rater_key(first_set.rater) == rater_key(second_set.rater):
        raise ValueError("label sets must name two distinct raters")
    agreement = compute_label_agreement(
        {first_set.rater: first, second_set.rater: second}, slack=slack
    )
    resolution = _load_json(resolution_path)
    unanimous = all(
        first_set.cases[case_id] == second_set.cases[case_id] for case_id in first_set.cases
    )
    label_status = label_status_for_resolver(
        resolution.get("resolved_by"),
        [first_set.rater, second_set.rater],
        unanimous=unanimous,
    )
    root = manifest_path.parent.resolve()

    def relative(path: Path) -> str:
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            raise ValueError(f"frozen artifact must live under the manifest directory: {path}")
        return resolved.relative_to(root).as_posix()

    receipt = {
        "schema_version": "1.1.0",
        "synthetic": manifest.synthetic,
        "corpus_commit": manifest.corpus_commit,
        "case_hashes": {
            case.case_id: {
                "patch_sha256": case.patch_sha256,
                "baseline_sha256": case.baseline_sha256,
                "closed_world": case.closed_world,
            }
            for case in manifest.cases
        },
        "label_status": label_status,
        "raters": [first_set.rater, second_set.rater],
        "label_sets": {
            first_set.rater: {"path": relative(labels_a), "sha256": _sha256(labels_a)},
            second_set.rater: {"path": relative(labels_b), "sha256": _sha256(labels_b)},
        },
        "agreement": agreement.model_dump(mode="json"),
        "resolution": {
            "path": relative(resolution_path),
            "sha256": _sha256(resolution_path),
        },
        "adjudicated_at": datetime.now(UTC).isoformat(),
    }
    DetectionLabelReceipt.model_validate(receipt)
    _write_json(output_path, receipt)
    try:
        load_label_receipt(
            manifest.model_copy(
                update={
                    "detection_label_receipt_path": relative(output_path),
                    "detection_label_receipt_sha256": _sha256(output_path),
                }
            ),
            manifest_root=root,
            slack=slack,
        )
    except ValueError:
        output_path.unlink(missing_ok=True)
        raise
    return receipt


def pin_receipt(manifest_path: Path, protocol_path: Path, receipt_path: Path) -> str:
    """Pin the frozen receipt's path and hash in the manifest and refresh the protocol hash.

    ``adjudication-freeze`` prints the receipt hash; a campaign only runs when
    the manifest names that receipt and the protocol names the rewritten
    manifest's hash. Returns the new manifest SHA-256.
    """
    if receipt_path.is_symlink() or not receipt_path.is_file():
        raise ValueError(f"frozen receipt is missing: {receipt_path}")
    root = manifest_path.parent.resolve()
    receipt = receipt_path.resolve()
    if not receipt.is_relative_to(root):
        raise ValueError(f"frozen artifact must live under the manifest directory: {receipt_path}")
    protocol = _load_json(protocol_path)
    manifest_ref = protocol.get("campaign_manifest")
    if (
        not isinstance(manifest_ref, str)
        or (protocol_path.parent / manifest_ref).resolve() != manifest_path.resolve()
    ):
        raise ValueError("the protocol does not name this manifest")
    manifest = BenchmarkCampaignManifest.model_validate_json(manifest_path.read_bytes())
    relative = receipt.relative_to(root).as_posix()
    pinned = manifest.model_copy(
        update={
            "detection_label_receipt_path": relative,
            "detection_label_receipt_sha256": _sha256(receipt),
        }
    )
    load_label_receipt(pinned, manifest_root=root, slack=pinned.scoring_line_slack)
    manifest_text = _json_text(json.loads(pinned.model_dump_json()))
    manifest_sha = hashlib.sha256(manifest_text.encode("utf-8")).hexdigest()
    protocol["campaign_sha256"] = manifest_sha
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomically(manifest_path, manifest_text)
    write_text_atomically(protocol_path, _json_text(protocol))
    return manifest_sha


def _main(argv: list[str] | None = None) -> int:
    """Expose blank/compare/freeze/pin-receipt as ``python -m evals.adjudication_pair``."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("command", choices=["blank", "compare", "freeze", "pin-receipt"])
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--slack", type=int, default=3)
    args = parser.parse_args(argv)
    paths: list[Path] = list(args.paths)
    try:
        if args.command == "blank":
            if len(paths) != 3:
                parser.error("blank expects CASES RATER OUTPUT")
            cases, rater_path, output = paths
            output.write_text(blank_sheet(cases, rater_path.name), encoding="utf-8")
            return 0
        if args.command == "compare":
            if len(paths) != 3:
                parser.error("compare expects LABELS_A LABELS_B OUTPUT")
            labels_a, labels_b, output = paths
            resolution, agreement = compare_labels(labels_a, labels_b, slack=args.slack)
            _write_json(output, resolution)
            sys.stdout.write(json.dumps(agreement, sort_keys=True) + "\n")
            return 0
        if args.command == "pin-receipt":
            if len(paths) != 3:
                parser.error("pin-receipt expects MANIFEST PROTOCOL RECEIPT")
            manifest_path, protocol_path, receipt_path = paths
            manifest_sha = pin_receipt(manifest_path, protocol_path, receipt_path)
            sys.stdout.write(json.dumps({"campaign_sha256": manifest_sha}, sort_keys=True) + "\n")
            return 0
        if len(paths) != 6:
            parser.error("freeze expects MANIFEST CASES LABELS_A LABELS_B RESOLUTION OUTPUT")
        manifest_path, cases_doc, label_a_path, label_b_path, resolution_doc, receipt_out = paths
        receipt = freeze_receipt(
            manifest_path=manifest_path,
            cases_path=cases_doc,
            labels_a=label_a_path,
            labels_b=label_b_path,
            resolution_path=resolution_doc,
            output_path=receipt_out,
            slack=args.slack,
        )
        sys.stdout.write(
            json.dumps({"receipt_sha256": _sha256(receipt_out)}, sort_keys=True) + "\n"
        )
        sys.stdout.write(json.dumps(receipt["agreement"], sort_keys=True) + "\n")
        return 0
    except (OSError, ValueError, KeyError) as exc:
        sys.stderr.write(f"adjudication refused: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(_main())
