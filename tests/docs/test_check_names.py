"""Every backticked name a doc calls a check is a real check or a real workflow job.

Consumer docs name the checks a consumer's branch rules can require: the two
check-runs mergeCraft publishes (``mergecraft`` and ``mergecraft-approval``) and
the jobs the shipped example workflows define. A backticked name followed by
"check", "status check" or "required check" that is none of those is advice a
reader cannot follow.

This repository's own docs may also name a job from ``.github/workflows/``.
Names that are not checks are excluded with a reason below.
"""

from __future__ import annotations

import itertools
import re
from pathlib import Path

import yaml

from mergecraft.utils.status_checks import APPROVAL_CHECK, COMPLETION_CHECK
from tests.ci.workflow_support import REPO_ROOT

# `name` check / `name` status check / `name` required check (D13 names the
# singular forms; plural "checks" is prose such as "`mergecraft` checks the ...").
_CHECK_REF = re.compile(r"`([^`\n]+)`\s+(?:status check|required check|check)\b(?!s)")

# Backticked text that is not a check name, with the reason it is excluded.
_EXCLUDED: dict[str, str] = {
    "neutral": "a check conclusion, not a name",
    "pinBump.requireChecks": "the config key that lists required checks",
    "review.fastPath.reapproval": "the config key whose list holds required checks",
}

_MAKE_PREFIX = "make "
_MATRIX_REF = re.compile(r"\$\{\{\s*matrix\.([A-Za-z0-9_-]+)\s*\}\}")


def _expand_matrix_name(name: str, matrix: dict[str, object]) -> set[str]:
    """Expand ``${{ matrix.<key> }}`` placeholders in a job name."""
    keys = _MATRIX_REF.findall(name)
    if not keys:
        return {name}
    value_sets: list[list[str]] = []
    for key in keys:
        values = matrix.get(key)
        if not isinstance(values, list):
            return {name}
        value_sets.append([str(value) for value in values])
    expanded: set[str] = set()
    for combination in itertools.product(*value_sets):
        rendered = name
        for key, value in zip(keys, combination, strict=True):
            placeholder = r"\$\{\{\s*matrix\." + re.escape(key) + r"\s*\}\}"
            rendered = re.sub(placeholder, value, rendered, count=1)
        expanded.add(rendered)
    return expanded


def _job_names(pattern: str) -> set[str]:
    """Return job ids and expanded job names from every workflow matching *pattern*."""
    names: set[str] = set()
    for path in sorted(REPO_ROOT.glob(pattern)):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            continue
        jobs = data.get("jobs")
        if not isinstance(jobs, dict):
            continue
        for job_id, job in jobs.items():
            names.add(job_id)
            if not isinstance(job, dict):
                continue
            name = job.get("name")
            if not isinstance(name, str):
                continue
            strategy = job.get("strategy")
            matrix = strategy.get("matrix") if isinstance(strategy, dict) else None
            if isinstance(matrix, dict):
                names.update(_expand_matrix_name(name, matrix))
            else:
                names.add(name)
    return names


def _allowed_consumer() -> set[str]:
    return {COMPLETION_CHECK, APPROVAL_CHECK} | _job_names("examples/workflows/*.yml")


def _allowed_dev() -> set[str]:
    return _allowed_consumer() | _job_names(".github/workflows/*.yml")


def _hits(paths: list[Path]) -> list[tuple[Path, int, str]]:
    hits: list[tuple[Path, int, str]] = []
    for path in paths:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").split("\n"), start=1):
            for match in _CHECK_REF.finditer(line):
                name = match.group(1)
                if name.startswith(_MAKE_PREFIX) or name in _EXCLUDED:
                    continue
                hits.append((path, lineno, name))
    return hits


def _consumer_paths() -> list[Path]:
    return [
        REPO_ROOT / "README.md",
        *(
            path
            for path in sorted((REPO_ROOT / "docs").glob("*.md"))
            if path.name != "changelog-archive.md"
        ),
    ]


def _dev_paths() -> list[Path]:
    return [
        *(sorted((REPO_ROOT / "docs" / "dev").glob("*.md"))),
        REPO_ROOT / ".github" / "CONTRIBUTING.md",
    ]


def _offenders(hits: list[tuple[Path, int, str]], allowed: set[str]) -> list[str]:
    def known(name: str) -> bool:
        if name in allowed:
            return True
        # A reusable-workflow caller reports ``<caller job> / <called job>``.
        caller = name.split(" / ", 1)[0]
        return caller in allowed

    return [
        f"{path.relative_to(REPO_ROOT)}:{lineno} names `{name}`"
        for path, lineno, name in hits
        if not known(name)
    ]


def test_check_name_scan_sees_known_hits() -> None:
    """The scan must reach the known-good hits, or a broken regex would pass silently."""
    names = {name for _, _, name in _hits(_consumer_paths())}
    assert COMPLETION_CHECK in names, "scan found none of the completion-check mentions"
    assert APPROVAL_CHECK in names, "scan found none of the approval-check mentions"


def test_every_consumer_check_name_is_real() -> None:
    """A consumer doc must not name a check that no workflow or the Action produces."""
    allowed = _allowed_consumer()
    offenders = _offenders(_hits(_consumer_paths()), allowed)
    assert not offenders, (
        "consumer docs name a check nothing produces (allowed: "
        f"{', '.join(sorted(allowed))}):\n" + "\n".join(offenders)
    )


def test_dev_docs_check_names_are_real_jobs_too() -> None:
    """This repository's docs may name its own jobs; those jobs must exist."""
    allowed = _allowed_dev()
    offenders = _offenders(_hits(_dev_paths()), allowed)
    assert not offenders, (
        "docs/dev or .github/CONTRIBUTING.md names a check/job nothing produces (allowed: "
        f"{', '.join(sorted(allowed))}):\n" + "\n".join(offenders)
    )
