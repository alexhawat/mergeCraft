"""The withdrawal writer lands inside the section the reader scans.

``withdrawn_fingerprints`` stops at the next ``## `` heading, so a marker appended at
end-of-file sits outside it. The writer inserts as the last line of the withdrawn
section, creates the heading when it is missing, and never writes the same marker twice.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from mergecraft.agents.verifier import record_withdrawn_finding
from mergecraft.analyzers.scope import withdrawn_fingerprints
from mergecraft.review_taxonomy import WITHDRAWN_FINDINGS_HEADING

if TYPE_CHECKING:
    from pathlib import Path

_RED = pytest.mark.xfail(reason="green after W4", strict=True)
A = "a" * 24
B = "b" * 24


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".mergecraft" / "learnings.md"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    return path


@_RED
def test_marker_lands_inside_section_before_next_heading(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        f"# Learnings\n\n{WITHDRAWN_FINDINGS_HEADING}\n\n"
        f"- old <!-- mergecraft-finding:v1:{A} -->\n\n## Conventions\n\n- use uv\n",
    )

    record_withdrawn_finding(learnings_path=path, reason="new reason", fingerprint=B)

    text = path.read_text(encoding="utf-8")
    assert withdrawn_fingerprints(text) == {A, B}
    assert "## Conventions\n\n- use uv\n" in text
    before_conventions = text.split("## Conventions", 1)[0]
    assert f"mergecraft-finding:v1:{B}" in before_conventions


@_RED
def test_duplicate_marker_written_once(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        f"# Learnings\n\n{WITHDRAWN_FINDINGS_HEADING}\n\n"
        f"- first <!-- mergecraft-finding:v1:{A} -->\n",
    )

    record_withdrawn_finding(learnings_path=path, reason="same reason", fingerprint=A)
    record_withdrawn_finding(learnings_path=path, reason="same reason", fingerprint=A)

    text = path.read_text(encoding="utf-8")
    assert text.count(f"mergecraft-finding:v1:{A}") == 1


def test_section_last_appends_at_end(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        f"# Learnings\n\n## Conventions\n\n- use uv\n\n{WITHDRAWN_FINDINGS_HEADING}\n\n"
        f"- old <!-- mergecraft-finding:v1:{A} -->\n",
    )

    record_withdrawn_finding(learnings_path=path, reason="new reason", fingerprint=B)

    text = path.read_text(encoding="utf-8")
    assert withdrawn_fingerprints(text) == {A, B}
    assert text.rstrip().endswith("-->")
    assert text.index(f"v1:{A}") < text.index(f"v1:{B}")
    assert "## Conventions\n\n- use uv\n" in text


def test_no_section_creates_heading(tmp_path: Path) -> None:
    path = _write(tmp_path, "# Learnings\n\n## Conventions\n\n- use uv\n")

    record_withdrawn_finding(learnings_path=path, reason="new reason", fingerprint=B)

    text = path.read_text(encoding="utf-8")
    assert WITHDRAWN_FINDINGS_HEADING in text
    assert withdrawn_fingerprints(text) == {B}
