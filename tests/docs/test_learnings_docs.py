"""Learnings docs must match the persistence the code actually offers.

``mergecraft.utils.learnings.persist_is_ephemeral()`` is true while only the
workspace-local write exists: in the Action the file lands in the job's checkout
and is lost when the job ends. The docs may therefore promise a later run sees a
learning only when a maintainer commits ``.mergecraft/learnings.md``.
"""

from __future__ import annotations

import pytest

from mergecraft.utils.learnings import persist_is_ephemeral
from tests.ci.workflow_support import REPO_ROOT

REVIEW_CHECKS = REPO_ROOT / "docs" / "REVIEW-CHECKS.md"
GLOSSARY = REPO_ROOT / "docs" / "glossary.md"
LEARNINGS_PATH = ".mergecraft/learnings.md"
_BANNED = ("permanently", "durable", "loaded into every run")


def _review_checks_memory_section() -> str:
    text = REVIEW_CHECKS.read_text(encoding="utf-8")
    start = text.index("## 7. Memory across runs")
    end = text.find("\n## ", start + 1)
    return text[start:end]


def _glossary_learnings_entry() -> str:
    text = GLOSSARY.read_text(encoding="utf-8")
    start = text.index("### Learnings")
    end = text.find("\n### ", start + 1)
    return text[start:end]


def test_learnings_sections_are_found() -> None:
    """The extractors must reach both passages, or the assertions below prove nothing."""
    assert LEARNINGS_PATH in _review_checks_memory_section()
    assert LEARNINGS_PATH in _glossary_learnings_entry()


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_learnings_docs_match_ephemeral_persistence() -> None:
    """While persistence is workspace-local, the docs must not promise more."""
    if not persist_is_ephemeral():
        pytest.fail(
            "learnings now have a durable persist path; update REVIEW-CHECKS.md section 7 "
            "and the glossary Learnings entry, then update this test"
        )
    sections = {
        "docs/REVIEW-CHECKS.md section 7": _review_checks_memory_section(),
        "docs/glossary.md Learnings": _glossary_learnings_entry(),
    }
    offenders: list[str] = []
    for label, text in sections.items():
        lowered = text.lower()
        for banned in _BANNED:
            if banned in lowered:
                offenders.append(
                    f"{label} promises {banned!r} although persist_is_ephemeral() is true"
                )
        if LEARNINGS_PATH not in text:
            offenders.append(f"{label} must name {LEARNINGS_PATH}")
        if "commit" not in lowered:
            offenders.append(
                f"{label} must say a later run sees the learning only when a maintainer "
                f"commits {LEARNINGS_PATH}"
            )
    assert not offenders, "\n".join(offenders)
