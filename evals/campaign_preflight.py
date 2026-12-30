"""Private, resumable probes and a single approved six-language draw.

Module: evals.campaign_preflight
Depends: evals.campaign_builder, evals.campaign_selection
Exports: probe, draw, verify_draw, validate_patch
"""

from __future__ import annotations

import argparse
import fcntl
import json
import re
import sys
import tempfile
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from pydantic import Field, TypeAdapter

from evals.adjudication_pair import blank_sheet
from evals.campaign_builder import (
    _CONTAMINATED,
    MIN_LANGUAGES,
    SelectionRules,
    _read_json,
    _sha256,
    _write_json,
    write_draw,
)
from evals.campaign_cases import validate_case_list
from evals.campaign_selection import (
    _LANGUAGE_BY_SUFFIX,
    CLASSES,
    REPAIR_DAYS,
    GitHub,
    RepositorySelection,
    SelectionError,
    _is_source,
    github_clone_url,
    select_repository,
)
from evals.repeated_detection import context_sha256
from mergecraft.evals.campaign import ALLOWED_CASE_LICENCES, exclusion_reason_code, max_exclusions

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

LANGUAGES = ("Python", "JavaScript", "TypeScript", "Rust", "Java", "Go")
_HEADERS = ("--- ", "+++ ", "rename from ", "rename to ", "copy from ", "copy to ")
_METADATA = (".md", ".rst", ".txt", ".json", ".toml", ".lock")
POLICY = {
    "version": "six-languages-v1",
    "languages": list(LANGUAGES),
    "suffixes": {k: v for k, v in _LANGUAGE_BY_SUFFIX.items() if v in LANGUAGES},
    "metadata": list(_METADATA),
}
_SELECTION = TypeAdapter(RepositorySelection)


class Preflight(SelectionRules):
    """Candidate discovery list plus separate operator exposure records."""

    discover: bool = False
    clear: list[str]
    reviewed: list[str]
    excluded: list[str]
    clean_cases: int = Field(default=36, ge=36, le=36)
    defective_cases: int = Field(default=48, ge=48, le=48)


def _language(path: str) -> str | None:
    name = PurePosixPath(path)
    if not path or path.startswith("/") or ".." in name.parts or any(ord(c) < 32 for c in path):
        raise ValueError("uncertain path")
    suffix = name.suffix.lower()
    language = _LANGUAGE_BY_SUFFIX.get(suffix)
    if language in LANGUAGES:
        return language if _is_source(path) else None
    if language:
        raise ValueError("outside campaign languages")
    if suffix in _METADATA or name.name in {
        "LICENSE",
        "README",
        "NOTICE",
        ".gitignore",
        ".editorconfig",
    }:
        return None
    raise ValueError("uncertain file type")


def validate_patch(patch: bytes | str) -> str:
    """Check all paths, then count changed lines by side, including deletions."""
    text = patch.decode("utf-8") if isinstance(patch, bytes) else patch
    counts: Counter[str] = Counter()
    if not text.startswith("diff --git ") or "\x00" in text:
        raise ValueError("uncertain patch format")
    for section in ("\n" + text).split("\ndiff --git ")[1:]:
        header, *lines = section.split("\n")
        if not header.startswith("a/") or header.count(" b/") != 1:
            raise ValueError("uncertain diff paths")
        old, new = header[2:].split(" b/")
        before, after = _language(old), _language(new)
        in_hunk = False
        for line in lines:
            if line.startswith("@@ "):
                in_hunk = True
            elif in_hunk:
                if line.startswith("-") and before:
                    counts[before] += 1
                elif line.startswith("+") and after:
                    counts[after] += 1
            elif line.startswith(("Binary files ", "GIT binary patch")):
                raise ValueError("uncertain binary change")
            elif line.startswith(_HEADERS):
                prefix = next(key for key in _HEADERS if line.startswith(key))
                expected = old if prefix in ("--- ", "rename from ", "copy from ") else new
                actual = line[len(prefix) :].rstrip("\t")
                if prefix in ("--- ", "+++ "):
                    if actual == "/dev/null":
                        continue
                    expected = ("a/" if prefix == "--- " else "b/") + expected
                if actual != expected:
                    raise ValueError("uncertain patch path mismatch")
    if not counts:
        raise ValueError("no eligible source")
    return min(counts, key=lambda lang: (-counts[lang], lang))


def _digest(payload: Any) -> str:
    return _sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())


@contextmanager
def _lock(root: Path) -> Iterator[Path]:
    checkout = Path(__file__).resolve().parents[1]
    root = root.resolve()
    if root.is_relative_to(checkout) or checkout.is_relative_to(root):
        raise ValueError("choose a separate campaign directory")
    if not root.is_dir() or root.stat().st_mode & 0o077:
        raise ValueError("campaign root must be an existing private directory")
    private = root / "preflight"
    if private.is_symlink() or (private / "lock").is_symlink():
        raise ValueError("invalid private storage")
    private.mkdir(mode=0o700, exist_ok=True)
    with (private / "lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield private


def _probe_one(
    private: Path, config: Preflight, name: str, github: GitHub, clone_url: Callable[[str], str]
) -> RepositorySelection:
    about = github.repository(name)
    if (
        about["full_name"] != name
        or about["private"] is not False
        or about["archived"]
        or about["disabled"]
    ):
        raise SelectionError("requires an active public repository")
    branch = about["default_branch"]
    revision = github.request(f"repos/{name}/commits/{quote(branch, safe='')}")["sha"]
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise SelectionError("missing repository revision")
    key = [
        name,
        branch,
        revision,
        str(config.merged_from),
        str(config.merged_to),
        config.max_context_bytes,
        POLICY,
    ]
    path = private / "cache" / (_digest(key) + ".json")
    if path.exists():
        cache = _read_json(path)
        if cache["key"] != key or _digest(cache["selection"]) != cache["digest"]:
            raise SelectionError("corrupt cached evidence")
        return _SELECTION.validate_python(cache["selection"])
    spdx, _ = github.licence(name, revision)
    if spdx not in ALLOWED_CASE_LICENCES:
        raise SelectionError("unknown or ineligible licence")
    clones = private / "clones"
    clones.mkdir(exist_ok=True)
    selection = select_repository(
        name,
        github=github,
        clones=clones,
        clone_url=clone_url(name),
        merged_from=config.merged_from,
        merged_to=config.merged_to,
        caps={label: config.repository_cap(label) for label in CLASSES},
        max_context_bytes=config.max_context_bytes,
        language_policy=validate_patch,
    )
    if selection.head_sha != revision or selection.default_branch != branch:
        raise SelectionError("repository changed during probe")
    data = _SELECTION.dump_python(selection, mode="json")
    _write_json(path, {"key": key, "selection": data, "digest": _digest(data), "licence": spdx})
    return selection


def _cohort(config: Preflight, pool: list[RepositorySelection]) -> list[RepositorySelection]:
    """Keep the first alphabetical witness for each attainable capped count and language set."""
    clean, defective = (config.population_floor(label) for label in CLASSES)
    states: dict[tuple[int, int, int, int], tuple[int, ...]] = {(0, 0, 0, 0): ()}
    for index, selection in enumerate(pool):
        counts = Counter(c.case_class for c in selection.candidates)
        mask = sum(
            1 << LANGUAGES.index(lang) for lang in {c.language for c in selection.candidates}
        )
        for (size, a, b, languages), ids in list(states.items()):
            if size >= 14:
                continue
            key = (
                size + 1,
                min(clean, a + counts["clean"]),
                min(defective, b + counts["defective"]),
                languages | mask,
            )
            candidate = (*ids, index)
            states[key] = min(candidate, states.get(key, candidate))
    valid = [
        (size, -mask.bit_count(), ids)
        for (size, a, b, mask), ids in states.items()
        if size >= 10 and a == clean and b == defective and mask.bit_count() >= MIN_LANGUAGES
    ]
    return [pool[i] for i in min(valid)[2]] if valid else []


def _coverage(rows: Sequence[tuple[str, str]]) -> dict[str, dict[str, int]]:
    counts = Counter(rows)
    return {label: {lang: counts[label, lang] for lang in LANGUAGES} for label in CLASSES}


def _discover(github: GitHub, config: Preflight) -> list[str]:
    """Find a bounded shortlist. Repository languages only seed discovery."""
    names = {name.casefold(): name for name in config.repositories}
    if config.discover:
        for language in LANGUAGES:
            query = f"is:public archived:false fork:false pushed:>={config.merged_to} language:{language}"
            result = github.request(
                "search/repositories",
                "--method",
                "GET",
                "-f",
                f"q={query}",
                "-f",
                "sort=updated",
                "-f",
                "per_page=10",
            )
            if result["incomplete_results"] is not False:
                raise SelectionError("incomplete project search")
            for row in result["items"]:
                name = row["full_name"]
                names.setdefault(name.casefold(), name)
    return [names[key] for key in sorted(names)]


def probe(
    root: Path, *, github: GitHub | None = None, clone_url: Callable[[str], str] = github_clone_url
) -> dict[str, Any]:
    """Return a private G1 proposal. Never sample during discovery."""
    with _lock(root) as private:
        if (private / "journal.json").exists() or (root / "inputs").exists():
            raise ValueError("campaign already started")
        config = Preflight.model_validate_json((root / "preflight.json").read_bytes())
        if config.merged_to + timedelta(days=REPAIR_DAYS) >= datetime.now(UTC).date():
            raise ValueError("incomplete repair window")
        clear = {n.casefold() for n in config.clear}
        deny = _CONTAMINATED | {n.casefold() for n in config.excluded + config.reviewed}
        pool = []
        skipped = {}
        unknown = []
        client = github or GitHub()
        # A failed refresh must never leave the old proposal available for approval.
        _write_json(
            private / "proposal.json",
            {"ready": False, "digest": None, "shortages": ["probe interrupted"]},
        )
        for name in _discover(client, config):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", name) or name.split(
                "/"
            )[1] in (".", ".."):
                raise ValueError("invalid GitHub repository")
            if name.casefold() in deny:
                skipped[name] = "excluded or previously reviewed"
                continue
            if name.casefold() not in clear:
                skipped[name] = "unknown prior exposure"
                continue
            try:
                selection = _probe_one(private, config, name, client, clone_url)
            except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
                skipped[name] = (
                    str(exc)
                    if isinstance(exc, SelectionError)
                    and not str(exc).startswith(("GitHub refused", "git "))
                    else "check gh read permissions, rate limits and history"
                )
                if skipped[name] not in {
                    "requires an active public repository",
                    "unknown or ineligible licence",
                }:
                    unknown.append(name)
                continue
            if selection.candidates:
                pool.append(selection)
            else:
                skipped[name] = "no candidates"
        chosen = _cohort(config, pool)
        rows = [(c.case_class, c.language) for s in chosen or pool for c in s.candidates]
        shortages = []
        if unknown:
            shortages.append("incomplete probes")
        if not chosen:
            shortages.append("no qualifying set of 10-14 repositories")
            if len({lang for _, lang in rows}) < MIN_LANGUAGES:
                shortages.append("fewer than four languages")
            for label in CLASSES:
                missing = config.population_floor(label) - sum(kind == label for kind, _ in rows)
                if missing > 0:
                    shortages.append(f"missing {missing} {label}")
        rules = config.model_dump(
            mode="json", exclude={"clear", "excluded", "reviewed", "discover"}
        )
        rules["repositories"] = [s.repository for s in chosen]
        report: dict[str, Any] = {
            "ready": not shortages,
            "shortages": shortages,
            "rules": rules,
            "policy": POLICY,
            "config_digest": _digest(config.model_dump(mode="json")),
            "selections": [_SELECTION.dump_python(s, mode="json") for s in chosen],
            "probes": [s.record() for s in pool],
            "skipped": skipped,
            "eligible": _coverage(rows),
        }
        report["digest"] = _digest(report)
        _write_json(private / "proposal.json", report)
        return report


def _proposal(root: Path, private: Path, approved_digest: str) -> dict[str, Any]:
    proposal = _read_json(private / "proposal.json")
    config = Preflight.model_validate_json((root / "preflight.json").read_bytes())
    if (
        proposal.pop("digest") != approved_digest
        or _digest(proposal) != approved_digest
        or not proposal["ready"]
        or proposal["policy"] != POLICY
        or proposal["config_digest"] != _digest(config.model_dump(mode="json"))
    ):
        raise ValueError("missing, incomplete or stale G1 proposal")
    return proposal


def _layout(folder: Path, expected: set[str]) -> None:
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("unsafe staged directory")
    children = list(folder.iterdir())
    if any(p.is_symlink() for p in children) or {p.name for p in children} != expected:
        raise ValueError("unexpected staged entries")


def _case_hash(case: Path, language: str, *, manifest: bool = False) -> dict[str, str]:
    expected = {"task.patch", "repo"}
    if manifest:
        expected.add("baseline.json")
        if not (case / "baseline.json").is_file():
            raise ValueError("invalid baseline")
    _layout(case, expected)
    if not (case / "task.patch").is_file() or not (case / "repo").is_dir():
        raise ValueError("invalid staged case")
    patch = (case / "task.patch").read_bytes()
    if validate_patch(patch) != language:
        raise ValueError("frozen patch language changed")
    return {"patch": _sha256(patch), "repo": context_sha256(case / "repo")}


def _seal(staging: Path, proposal: dict[str, Any], private: Path) -> dict[str, Any]:
    _layout(staging, {"cases", "selection.json", "cases.json", "sheet.md"})
    _layout(staging / "cases", {f"case-{i:03d}" for i in range(1, 85)})
    selection = _read_json(staging / "selection.json")
    cases = _read_json(staging / "cases.json")
    validate_case_list(cases)
    candidates = {
        c.pull_url: c
        for row in proposal["selections"]
        for c in _SELECTION.validate_python(row).candidates
    }
    hashes = {}
    for number, entry in enumerate(cases["cases"], start=1):
        item = entry["provenance"]
        case_id = entry["case_id"]
        if case_id != f"case-{number:03d}" or item["pull_url"] not in candidates:
            raise ValueError("unexpected staged case")
        candidate = candidates[item["pull_url"]]
        hashes[case_id] = _case_hash(staging / "cases" / case_id, candidate.language)
        if hashes[case_id]["patch"] != _sha256(
            candidate.patch(private / "clones" / candidate.clone_name)
        ):
            raise ValueError("drawn patch differs from approved revision")
    if len(hashes) != 84 or selection["rules"] != proposal["rules"]:
        raise ValueError("incomplete draw")
    return {
        "cases": cases,
        "selection": selection,
        "hashes": hashes,
        "sheet": _sha256((staging / "sheet.md").read_bytes()),
        "policy": POLICY,
    }


def _verify(root: Path, private: Path, journal: dict[str, Any], proposal: dict[str, Any]) -> str:
    inputs = root / "inputs"
    frozen = journal["frozen"]
    if frozen["policy"] != POLICY or _digest(frozen) != journal["digest"]:
        raise ValueError("changed draw record")
    cases = _read_json(inputs / "cases.json")
    validate_case_list(cases)
    selection = _read_json(inputs / "selection.json")
    _layout(
        inputs / "cases",
        {row["case_id"] for row in cases["cases"] if row["provenance"]["excluded_reason"] is None},
    )
    expected = frozen["selection"]
    drawn = []
    retained = []
    for row, original in zip(cases["cases"], frozen["cases"]["cases"], strict=True):
        item = row["provenance"]
        kind = item["class"]
        case_id = original["case_id"]
        drawn.append((kind, item["language"]))
        reason = item["excluded_reason"]
        if reason is not None:
            sample = expected["samples"][kind]
            if not exclusion_reason_code(reason) or len(sample["excluded"]) >= max_exclusions(
                sample["size"]
            ):
                raise ValueError("invalid exclusion")
            sample["excluded"][item["pull_url"]] = reason
            original["provenance"]["excluded_reason"] = reason
        else:
            if (
                _case_hash(
                    inputs / "cases" / case_id,
                    item["language"],
                    manifest=(inputs / "manifest.json").is_file(),
                )
                != frozen["hashes"][case_id]
            ):
                raise ValueError("frozen case changed")
            retained.append((kind, item["language"]))
    if cases != frozen["cases"] or selection != expected:
        raise ValueError("frozen selection changed")
    sheet = (inputs / "sheet.md").read_bytes()
    if sheet != blank_sheet(inputs / "cases.json", "both raters use this sheet").encode():
        raise ValueError("sheet changed")
    if len(retained) == len(drawn) and _sha256(sheet) != frozen["sheet"]:
        raise ValueError("sheet digest changed")
    _write_json(
        private / "coverage.json",
        {
            "eligible": proposal["eligible"],
            "drawn": _coverage(drawn),
            "retained": _coverage(retained),
        },
    )
    return str(frozen["sheet"])


def verify_draw(root: Path) -> str:
    """Check policy, patches and contexts again, permitting recorded exclusions."""
    with _lock(root) as private:
        journal = _read_json(private / "journal.json")
        proposal = _proposal(root, private, journal["approval"])
        if journal["phase"] != "complete":
            raise ValueError("incomplete draw")
        return _verify(root, private, journal, proposal)


def draw(root: Path, approved_digest: str) -> str:
    """Commit one approved population, reconciling interruptions across the rename."""
    with _lock(root) as private:
        proposal = _proposal(root, private, approved_digest)
        path = private / "journal.json"
        staging = private / "staged"
        inputs = root / "inputs"
        if staging.is_symlink() or inputs.is_symlink():
            raise ValueError("invalid draw directory")
        if path.exists():
            journal = _read_json(path)
            if journal["approval"] != approved_digest:
                raise ValueError("different approval")
        else:
            if inputs.exists() or staging.exists():
                raise ValueError("draw directory already exists")
            journal = {"phase": "building", "approval": approved_digest}
            _write_json(path, journal)
        if journal["phase"] == "building":
            if inputs.exists():
                raise ValueError("unexpected draw directory")
            if staging.exists():
                frozen = _seal(staging, proposal, private)
                if _digest(frozen) != journal.get("digest"):
                    raise ValueError("changed or unsealed staged draw")
            else:
                # Bind the complete draw before making it available for recovery.
                # A crash across the rename must never adopt unrelated staged files.
                with tempfile.TemporaryDirectory(dir=private) as temp:
                    built = Path(temp) / "draw"
                    write_draw(
                        SelectionRules.model_validate(proposal["rules"]),
                        [_SELECTION.validate_python(row) for row in proposal["selections"]],
                        built,
                        private / "clones",
                    )
                    frozen = _seal(built, proposal, private)
                    digest = _digest(frozen)
                    if "digest" in journal and journal["digest"] != digest:
                        raise ValueError("changed staged draw")
                    journal["digest"] = digest
                    _write_json(path, journal)
                    built.rename(staging)
            journal.update(phase="sealed", frozen=frozen)
            _write_json(path, journal)
        if journal["phase"] == "sealed":
            source = staging if staging.exists() else inputs
            if (
                _digest(journal["frozen"]) != journal["digest"]
                or _digest(_seal(source, proposal, private)) != journal["digest"]
            ):
                raise ValueError("changed staged draw")
            if staging.exists():
                if inputs.exists():
                    raise ValueError("draw directory already exists")
                staging.rename(inputs)
            sheet = _verify(root, private, journal, proposal)
            journal["phase"] = "complete"
            _write_json(path, journal)
            return sheet
        if journal["phase"] != "complete":
            raise ValueError("unknown draw state")
        return _verify(root, private, journal, proposal)


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--draw", metavar="G1_DIGEST", help="Draw or resume using the approved proposal digest"
    )
    action.add_argument(
        "--verify", action="store_true", help="Verify the sealed draw without probing"
    )
    args = parser.parse_args(argv)
    try:
        if args.draw is not None or args.verify:
            sheet = verify_draw(args.root) if args.draw is None else draw(args.root, args.draw)
            sys.stdout.write(json.dumps({"sheet_sha256": sheet}) + "\n")
            return 0
        report = probe(args.root)
    except (OSError, ValueError):
        sys.stderr.write("Preflight failed. Check private configuration and storage.\n")
        return 2
    sys.stdout.write(
        json.dumps({key: report[key] for key in ("ready", "digest", "shortages")}) + "\n"
    )
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(_main())
