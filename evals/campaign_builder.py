"""Select campaign pull requests by rule and build their cases.

The operator fixes the repositories, the merge window and the campaign id.
Everything after that is mechanical: the candidates of each class, the recorded
draw, the neutral case ids, each case's patch and pre-patch tree, the case list
and the raters' sheet. Nobody chooses a case, and nothing printed says which
class a case came from, so an operator who also labels stays blind.

``build`` writes the cases, ``exclude`` leaves out one drawn case with a written
reason, and ``manifest`` turns the settled labels into the answer key, the
manifest and the repeat protocol. The selection rules are in
``docs/eval-methodology.md`` ("Case selection protocol").

Module: evals.campaign_builder
Depends: evals.campaign_selection, mergecraft.evals.campaign, pydantic

Exports:
    Classes:
        SelectionRules — The operator's fixed inputs.
    Functions:
        build_campaign — Select, draw and write every case.
        exclude_case — Leave one drawn case out with a written reason.
        write_manifest — Write baselines, manifest and protocol from the settled labels.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import shutil
import sys
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from evals.adjudication_pair import blank_sheet
from evals.campaign_cases import validate_case_list
from evals.campaign_selection import (
    CLASSES,
    REPAIR_DAYS,
    Candidate,
    CaseClass,
    GitHub,
    RepositorySelection,
    git,
    github_clone_url,
    select_repository,
    write_context,
)
from evals.repeated_detection import RepeatProtocol, context_sha256
from mergecraft.evals.campaign import (
    MAX_ATTEMPTS_PER_CASE,
    MAX_SAMPLE_FRACTION,
    MIN_SAMPLE_POPULATION,
    BenchmarkCampaignManifest,
    CampaignSample,
    case_draw_error,
    exclusion_reason_code,
    max_exclusions,
    sample_seed,
)
from mergecraft.evals.labelling import label_status_for_resolver
from mergecraft.evals.release import RELEASE_BAR_CASES_PER_CLASS
from mergecraft.utils.atomic_write import write_text_atomically

if TYPE_CHECKING:
    from collections.abc import Callable

REPETITIONS = 3
MIN_LANGUAGES = 4
_MAX_REPOSITORY_SHARE = 0.25
#: Pull requests of these repositories were reviewed by mergeCraft.
_CONTAMINATED = frozenset({"alexhawat/mergecraft", "sevn-bot/tripll"})
_UNPINNED = "0" * 64


class SelectionRules(BaseModel):
    """What the operator fixes before anything is selected."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    campaign_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    repositories: list[str] = Field(min_length=1)
    merged_from: date
    merged_to: date
    clean_cases: int = Field(default=36, ge=1)
    defective_cases: int = Field(default=36, ge=1)
    #: Skip a pull request whose pre-patch tree is larger: the tree is published.
    max_context_bytes: int = Field(default=10_000_000, gt=0)

    @model_validator(mode="after")
    def _valid(self) -> SelectionRules:
        names = [name.casefold() for name in self.repositories]
        if any(re.fullmatch(r"[\w.-]+/[\w.-]+", name) is None for name in names):
            raise ValueError("each repository must be one owner/name pair")
        if len(set(names)) != len(names):
            raise ValueError("a repository is listed twice")
        reviewed = sorted(_CONTAMINATED & set(names))
        if reviewed:
            raise ValueError("mergeCraft has reviewed this repository: " + ", ".join(reviewed))
        if self.merged_from > self.merged_to:
            raise ValueError("merged_from is after merged_to")
        return self

    def size(self, case_class: CaseClass) -> int:
        """Return how many cases of a class are drawn."""
        return self.clean_cases if case_class == "clean" else self.defective_cases

    def repository_cap(self, case_class: CaseClass) -> int:
        """Return the most candidates one repository may add to a class.

        No draw can then give it more than a quarter of the class, also after
        the most exclusions a draw allows.
        """
        kept = self.size(case_class) - max_exclusions(self.size(case_class))
        return max(1, int(_MAX_REPOSITORY_SHARE * kept))

    def population_floor(self, case_class: CaseClass) -> int:
        """Return the fewest candidates a class needs before it can be drawn."""
        return max(MIN_SAMPLE_POPULATION, math.ceil(self.size(case_class) / MAX_SAMPLE_FRACTION))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomically(path, json.dumps(payload, indent=2, sort_keys=True) + "\n")


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path.name} must hold a JSON object")
    return payload


def _populations(
    rules: SelectionRules, selections: list[RepositorySelection]
) -> dict[CaseClass, dict[str, Candidate]]:
    """Return each class's candidates by pull-request URL, or say what is missing."""
    populations: dict[CaseClass, dict[str, Candidate]] = {
        name: {
            candidate.pull_url: candidate
            for selection in selections
            for candidate in selection.candidates
            if candidate.case_class == name
        }
        for name in CLASSES
    }
    short = [
        f"{name}: {len(found)} candidates, {rules.population_floor(name)} needed, at most "
        f"{rules.repository_cap(name)} from one repository"
        for name, found in populations.items()
        if len(found) < rules.population_floor(name)
    ]
    if short:
        rows = [
            f"  {selection.repository}: "
            + ", ".join(
                f"{sum(c.case_class == name for c in selection.candidates)} {name}"
                for name in CLASSES
            )
            for selection in selections
        ]
        raise ValueError(
            "too few candidates to draw from ("
            + "; ".join(short)
            + "). Add repositories or widen the window.\n"
            + "\n".join(rows)
        )
    languages = {c.language for found in populations.values() for c in found.values()}
    if len(languages) < MIN_LANGUAGES:
        raise ValueError(
            f"the candidates cover {len(languages)} languages; at least {MIN_LANGUAGES} needed"
        )
    return populations


def _provenance(candidate: Candidate, selector: str) -> dict[str, Any]:
    return {
        "source_repo": candidate.repository,
        "pull_url": candidate.pull_url,
        "base_sha": candidate.base_sha,
        "head_sha": candidate.head_sha,
        "fix_commit_url": (
            f"https://github.com/{candidate.repository}/commit/{candidate.fix_sha}"
            if candidate.fix_sha
            else None
        ),
        "licence_spdx": candidate.licence_spdx,
        "licence_url": candidate.licence_url,
        "selected_by": selector,
        "class": candidate.case_class,
        "language": candidate.language,
        "excluded_reason": None,
    }


def build_campaign(
    rules_path: Path,
    out: Path,
    clones: Path,
    *,
    github: GitHub | None = None,
    clone_url: Callable[[str], str] = github_clone_url,
    today: date | None = None,
) -> int:
    """Select the candidates, draw the cases and write them below ``out``.

    Args:
        rules_path (Path): The operator's ``SelectionRules`` document.
        out (Path): New directory for the campaign inputs.
        clones (Path): Where repository clones are kept between runs.
        github (GitHub | None): GitHub access; a test passes a stub.
        clone_url (Callable[[str], str]): Where to clone a repository from.
        today (date | None): The current date; a test fixes it.

    Returns:
        int: How many cases were written.

    Raises:
        ValueError: ``out`` exists, the window is too recent, or a class has too
            few candidates.
    """
    if out.exists():
        raise ValueError(f"{out} already exists; a campaign is drawn once")
    rules = SelectionRules.model_validate_json(rules_path.read_bytes())
    if rules.merged_to + timedelta(days=REPAIR_DAYS) > (today or datetime.now(UTC).date()):
        raise ValueError(f"the window must end at least {REPAIR_DAYS} days ago")
    client = github or GitHub()
    clones.mkdir(parents=True, exist_ok=True)
    selections = []
    for repository in rules.repositories:
        sys.stderr.write(f"selecting from {repository}\n")
        selections.append(
            select_repository(
                repository,
                github=client,
                clones=clones,
                clone_url=clone_url(repository),
                merged_from=rules.merged_from,
                merged_to=rules.merged_to,
                caps={name: rules.repository_cap(name) for name in CLASSES},
                max_context_bytes=rules.max_context_bytes,
            )
        )
    return write_draw(rules, selections, out, clones)


def write_draw(
    rules: SelectionRules, selections: list[RepositorySelection], out: Path, clones: Path
) -> int:
    """Materialize one draw from already selected, capped populations."""
    if out.exists():
        raise ValueError("a campaign is drawn once")
    populations = _populations(rules, selections)
    samples = {
        name: CampaignSample(
            seed=sample_seed(list(found), rules.campaign_id),
            population=sorted(found),
            size=rules.size(name),
        )
        for name, found in populations.items()
    }
    drawn = [
        (populations[name][url], samples[name].selector)
        for name in CLASSES
        for url in samples[name].draw()
    ]
    # The order follows from the draw, so a case id says nothing about its class.
    drawn.sort(key=lambda item: item[0].pull_url)
    order = sample_seed([candidate.pull_url for candidate, _ in drawn], rules.campaign_id)
    random.Random(order).shuffle(drawn)

    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".campaign-build-", dir=out.parent) as staging:
        root = Path(staging) / "inputs"
        entries = []
        for number, (candidate, selector) in enumerate(drawn, start=1):
            case_id = f"case-{number:03d}"
            case_dir = root / "cases" / case_id
            clone = clones / candidate.clone_name
            write_context(clone, candidate.base_sha, case_dir / "repo")
            (case_dir / "task.patch").write_bytes(candidate.patch(clone))
            entries.append({"case_id": case_id, "provenance": _provenance(candidate, selector)})
        cases = {"schema_version": "1.0.0", "campaign_id": rules.campaign_id, "cases": entries}
        validate_case_list(cases)
        _write_json(root / "cases.json", cases)
        _write_json(
            root / "selection.json",
            {
                "rules": rules.model_dump(mode="json"),
                "repositories": [selection.record() for selection in selections],
                "samples": {name: sample.model_dump() for name, sample in samples.items()},
            },
        )
        sheet = blank_sheet(root / "cases.json", "both raters use this sheet")
        (root / "sheet.md").write_text(sheet, encoding="utf-8")
        root.rename(out)
    return len(entries)


def _drop_case(path: Path, case_id: str) -> None:
    """Remove one case from a label file or resolution, when it is there."""
    if not path.is_file():
        return
    document = _read_json(path)
    if isinstance(document.get("cases"), dict) and document["cases"].pop(case_id, None) is not None:
        _write_json(path, document)


def exclude_case(root: Path, case_id: str, reason: str) -> None:
    """Leave one drawn case out of the campaign, before the manifest is written.

    The case keeps its place in the case list with the reason. It leaves the
    recorded draw, the label files, the resolution, the sheet and ``cases/``.

    Args:
        root (Path): The campaign inputs ``build_campaign`` wrote.
        case_id (str): The case to leave out.
        reason (str): Starts with one of the allowed exclusion words.

    Raises:
        ValueError: The reason, the case or the timing does not allow it.
    """
    if (root / "manifest.json").exists():
        raise ValueError("the manifest is written; no case may be left out any more")
    if exclusion_reason_code(reason) is None:
        raise ValueError(
            "the reason must start with unavailable, not-a-pull-request, duplicate or "
            "labelling-impossible, then optionally ': ' and free text"
        )
    cases = _read_json(root / "cases.json")
    selection = _read_json(root / "selection.json")
    entry = next((row for row in cases["cases"] if row["case_id"] == case_id), None)
    if entry is None or entry["provenance"]["excluded_reason"] is not None:
        raise ValueError(f"{case_id} is not a case of this campaign")
    provenance = entry["provenance"]
    sample = selection["samples"][provenance["class"]]
    if len(sample["excluded"]) >= max_exclusions(sample["size"]):
        raise ValueError(f"{case_id} may not be left out: its draw has no exclusion left")
    sample["excluded"][provenance["pull_url"]] = reason.strip()
    provenance["excluded_reason"] = reason.strip()
    validate_case_list(cases)
    _write_json(root / "cases.json", cases)
    _write_json(root / "selection.json", selection)
    for path in (*sorted((root / "labels").glob("*.json")), root / "resolution.json"):
        _drop_case(path, case_id)
    sheet = blank_sheet(root / "cases.json", "both raters use this sheet")
    (root / "sheet.md").write_text(sheet, encoding="utf-8")
    shutil.rmtree(root / "cases" / case_id)


def _issues(case_id: str, final: Any, patch: str) -> list[dict[str, Any]]:
    """Turn one settled label into the case's answer key."""
    if not isinstance(final, dict) or final.get("class") not in CLASSES:
        raise ValueError(f"{case_id} has no settled label")
    locations = final.get("locations")
    if not isinstance(locations, list) or bool(locations) != (final["class"] == "defective"):
        raise ValueError(f"{case_id}: a defective case, and only that, needs locations")
    issues = []
    for number, location in enumerate(locations, start=1):
        path, _, line = str(location).rpartition(":")
        if not path or re.fullmatch(r"[1-9][0-9]*", line) is None:
            raise ValueError(f"{case_id}: {location!r} is not path:line")
        if f"\n+++ b/{path}" not in patch and f"\n--- a/{path}" not in patch:
            raise ValueError(f"{case_id}: {path} is not a file this pull request changes")
        issues.append(
            {
                "id": f"{case_id}-{number}",
                "path": path,
                "start_line": int(line),
                "end_line": int(line),
                "title": f"defect labelled at {location}",
                "provenance": "human",
            }
        )
    return issues


def _tree_id(root: Path) -> str:
    """Return the git tree id of the case files, the campaign's corpus commit."""
    with tempfile.TemporaryDirectory(prefix="campaign-tree-") as scratch:
        root = root.resolve()  # git reads a relative work tree from its own directory
        store = Path(scratch) / "store.git"
        git(None, "init", "--quiet", "--bare", str(store))
        arguments = (f"--work-tree={root}", "-c", "core.bare=false", "-c", "core.autocrlf=false")
        git(store, *arguments, "add", "--force", "--all", "cases", cwd=root)
        return git(store, "write-tree").decode("ascii").strip()


def write_manifest(
    root: Path,
    *,
    models: list[str],
    review_budget_usd: float,
    ceiling_usd: float,
    timeout_seconds: int,
    token_limit: int,
    unversioned_models: list[str] | None = None,
    operator_custody: bool = False,
) -> dict[str, int]:
    """Write the answer keys, the manifest and the repeat protocol.

    The label receipt is pinned afterwards: ``adjudication-freeze``, then
    ``campaign-pin-receipt``.

    Args:
        root (Path): The campaign inputs, with ``resolution.json`` settled.
        models (list[str]): Two pinned models of two providers.
        review_budget_usd (float): Cost bound of one review.
        ceiling_usd (float): Approved spend for the whole campaign.
        timeout_seconds (int): Time bound of one review.
        token_limit (int): Advisory token target of one review.
        unversioned_models (list[str] | None): Those of ``models`` whose provider
            publishes no versioned identifier; the report discloses them.
        operator_custody (bool): Whether the operator is also one of the raters and
            keeps the private files or runs the labelling server; the report
            discloses it.

    Returns:
        dict[str, int]: Settled cases per class.

    Raises:
        ValueError: A label is open or malformed, or the campaign would be refused.
    """
    if (root / "manifest.json").exists():
        raise ValueError("the manifest already exists")
    cases = _read_json(root / "cases.json")
    selection = _read_json(root / "selection.json")
    resolution = _read_json(root / "resolution.json")
    entries = {
        row["case_id"]: row["provenance"]
        for row in cases["cases"]
        if row["provenance"]["excluded_reason"] is None
    }
    settled = resolution.get("cases")
    if not isinstance(settled, dict) or set(settled) != set(entries):
        raise ValueError("resolution.json must settle exactly the cases of the campaign")
    reserved = len(models) * len(entries) * REPETITIONS * review_budget_usd
    if reserved > ceiling_usd:
        raise ValueError(
            f"{len(models) * len(entries) * REPETITIONS} reviews at ${review_budget_usd:.2f} "
            f"reserve ${reserved:.2f}, more than the ceiling of ${ceiling_usd:.2f}"
        )
    raters = sorted({name for row in settled.values() for name in row["raters"]})
    status = label_status_for_resolver(
        resolution.get("resolved_by"),
        raters,
        unanimous=all(
            len({json.dumps(label, sort_keys=True) for label in row["raters"].values()}) == 1
            for row in settled.values()
        ),
    )
    baselines: dict[str, str] = {}
    counts: dict[str, int] = dict.fromkeys(CLASSES, 0)
    rows = []
    for case_id, provenance in sorted(entries.items()):
        patch = (root / "cases" / case_id / "task.patch").read_bytes()
        issues = _issues(case_id, settled[case_id].get("final"), patch.decode("utf-8"))
        counts["defective" if issues else "clean"] += 1
        text = json.dumps({"closed_world": True, "issues": issues}, indent=2, sort_keys=True)
        baselines[case_id] = text + "\n"
        rows.append(
            {
                "case_id": case_id,
                "patch_path": f"cases/{case_id}/task.patch",
                "patch_sha256": _sha256(patch),
                "baseline_path": f"cases/{case_id}/baseline.json",
                "baseline_sha256": _sha256(baselines[case_id].encode("utf-8")),
                "closed_world": True,
                "label_status": status,
                "provenance": provenance,
            }
        )
    document = {
        "schema_version": "1.0.0",
        "campaign_id": cases["campaign_id"],
        "corpus_commit": "0" * 40,
        "cases": rows,
        "detection_label_receipt_path": "receipts/labels.json",
        "detection_label_receipt_sha256": _UNPINNED,
        "scoring": "location",
        "models": models,
        "model_pins": {model: model for model in models},
        "unversioned_models": unversioned_models or [],
        "operator_custody": operator_custody,
        "per_review_timeout_seconds": timeout_seconds,
        "per_review_token_limit": token_limit,
        "per_review_cost_budget_usd": review_budget_usd,
        "retry_limit": 0,
        "expected_case_count": len(rows),
        "total_campaign_spend_ceiling_usd": ceiling_usd,
        "samples": [selection["samples"][name] for name in CLASSES],
        "max_attempts_per_case": MAX_ATTEMPTS_PER_CASE,
    }
    error = case_draw_error(BenchmarkCampaignManifest.model_validate(document))
    if error is not None:
        raise ValueError(error)
    for case_id, text in baselines.items():
        write_text_atomically(root / "cases" / case_id / "baseline.json", text)
    document["corpus_commit"] = _tree_id(root)
    manifest = BenchmarkCampaignManifest.model_validate(document)
    protocol = RepeatProtocol.model_validate(
        {
            "schema_version": "1.0.0",
            "campaign_manifest": "manifest.json",
            "campaign_sha256": _UNPINNED,
            "split": "held-out",
            "repetitions": REPETITIONS,
            "context_sha256": {
                case_id: context_sha256(root / "cases" / case_id / "repo") for case_id in entries
            },
        }
    )
    _write_json(root / "manifest.json", manifest.model_dump(mode="json", by_alias=True))
    payload = protocol.model_dump(mode="json")
    payload["campaign_sha256"] = _sha256((root / "manifest.json").read_bytes())
    _write_json(root / "protocol.json", payload)
    return counts


def _main(argv: list[str] | None = None) -> int:
    """Expose build/exclude/manifest as ``python -m evals.campaign_builder``."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="Select, draw and write the cases.")
    build.add_argument("rules", type=Path)
    build.add_argument("out", type=Path)
    build.add_argument("--clones", type=Path, required=True)
    exclude = commands.add_parser("exclude", help="Leave one drawn case out.")
    exclude.add_argument("root", type=Path)
    exclude.add_argument("case_id")
    exclude.add_argument("reason")
    manifest = commands.add_parser("manifest", help="Write the manifest from the settled labels.")
    manifest.add_argument("root", type=Path)
    manifest.add_argument("--model", action="append", required=True, dest="models")
    manifest.add_argument(
        "--unversioned-model", action="append", default=[], dest="unversioned_models"
    )
    manifest.add_argument("--operator-custody", action="store_true")
    manifest.add_argument("--review-budget-usd", type=float, required=True)
    manifest.add_argument("--ceiling-usd", type=float, required=True)
    manifest.add_argument("--timeout-seconds", type=int, default=1800)
    manifest.add_argument("--token-limit", type=int, default=2_000_000)
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            count = build_campaign(args.rules, args.out, args.clones)
            sys.stdout.write(f"{count} cases written to {args.out}; label from sheet.md only\n")
        elif args.command == "exclude":
            exclude_case(args.root, args.case_id, args.reason)
            sys.stdout.write(f"{args.case_id} left out\n")
        else:
            counts = write_manifest(
                args.root,
                models=args.models,
                review_budget_usd=args.review_budget_usd,
                ceiling_usd=args.ceiling_usd,
                timeout_seconds=args.timeout_seconds,
                token_limit=args.token_limit,
                unversioned_models=args.unversioned_models,
                operator_custody=args.operator_custody,
            )
            sys.stdout.write(json.dumps(counts, sort_keys=True) + "\n")
            if min(counts.values()) < RELEASE_BAR_CASES_PER_CLASS:
                sys.stderr.write(
                    f"below the release bar of {RELEASE_BAR_CASES_PER_CLASS} cases per class\n"
                )
    except (OSError, ValidationError, ValueError, KeyError) as exc:
        sys.stderr.write(f"campaign builder refused: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
