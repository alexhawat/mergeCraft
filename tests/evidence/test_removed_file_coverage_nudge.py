"""The verdict pre-flight asks for the same sections the coverage gate counts.

Two pull requests that mostly removed files ended inconclusive with 6/104 and 29/120
hunks read, although no reviewer objected to them. The pre-flight let each verdict
through: removed lines did not count as unread, a re-review was measured against its new
commits only, and a review posted without ``submit_review_verdict`` skipped it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from mergecraft.evidence.coverage import coverage_section_for_state
from mergecraft.evidence.trajectory import record_tool_call
from mergecraft.mcp.review import create_pull_request_review_tool
from mergecraft.mcp.tool_state import ToolState, init_tool_state, primary_repo_state
from mergecraft.mcp.verdict import diff_coverage_nudge_for_state
from tests.support.publication import RecordingReviewGitHub, publication_ctx

if TYPE_CHECKING:
    from pathlib import Path

_EDIT = (
    "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n"
    "@@ -1,2 +1,3 @@\n one\n+added\n two\n"
)


def _removed(path: str, lines: int) -> str:
    body = "".join(f"-line {index}\n" for index in range(lines))
    return (
        f"diff --git a/{path} b/{path}\ndeleted file mode 100644\n--- a/{path}\n+++ /dev/null\n"
        f"@@ -1,{lines} +0,0 @@\n{body}"
    )


def _state(tmp_path: Path, diff_text: str) -> tuple[ToolState, Path]:
    diff_path = tmp_path / "pr-7.diff"
    diff_path.write_text(diff_text, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    repo = primary_repo_state(state)
    repo.diff_path = str(diff_path)
    repo.issue_number = 7
    state.coverage.authoritative_diff = diff_text
    return state, diff_path


def _read(state: ToolState, command: str) -> None:
    record_tool_call(state, tool="shell", arguments={"command": command}, ok=True, outcome_ok=True)


def test_the_nudge_repeats_while_most_removed_lines_are_unread(tmp_path: Path) -> None:
    diff = _EDIT + "".join(_removed(f"docs/old-{index}.md", 100) for index in range(5))
    state, diff_path = _state(tmp_path, diff)
    _read(state, f"sed -n '1,7p' {diff_path}")

    first = diff_coverage_nudge_for_state(state)
    second = diff_coverage_nudge_for_state(state)

    assert first is not None
    assert "500 of 500 removed lines" in first
    assert "`docs/old-4.md` (deleted file" in first
    assert "one-time nudge" not in first
    assert second is not None, "one refusal must not be enough while 500 removed lines are unread"
    assert "will not fire again" in (diff_coverage_nudge_for_state(state) or "")
    assert diff_coverage_nudge_for_state(state) is None, "the cap still holds"


def test_the_nudge_stops_once_the_removed_files_were_shown(tmp_path: Path) -> None:
    diff = _EDIT + _removed("docs/old.md", 500)
    state, diff_path = _state(tmp_path, diff)
    _read(state, f"sed -n '1,7p' {diff_path}")
    assert diff_coverage_nudge_for_state(state) is not None

    _read(state, f"cat {diff_path}")

    assert diff_coverage_nudge_for_state(state) is None


def test_a_small_unread_removal_still_gets_exactly_one_nudge(tmp_path: Path) -> None:
    state, diff_path = _state(tmp_path, _EDIT + _removed("docs/old.md", 20))
    _read(state, f"sed -n '1,7p' {diff_path}")

    assert "one-time nudge" in (diff_coverage_nudge_for_state(state) or "")
    assert diff_coverage_nudge_for_state(state) is None


def test_a_removal_inside_an_edited_file_is_named_until_its_diff_was_shown(tmp_path: Path) -> None:
    diff = (
        "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n"
        "@@ -1,2 +1,3 @@\n one\n+added\n two\n"
        "@@ -20,3 +21,2 @@\n twenty\n-gone\n end\n"
    )
    state, diff_path = _state(tmp_path, diff)
    _read(state, "cat src/app.py")

    nudge = diff_coverage_nudge_for_state(state)

    section = coverage_section_for_state(state)
    assert section is not None
    assert (section.hunks_covered, section.hunks_total) == (1, 2)
    assert "`src/app.py` (removed lines" in (nudge or "")

    state.diff_coverage_nudge_sent = False
    _read(state, f"cat {diff_path}")
    assert diff_coverage_nudge_for_state(state) is None


def test_a_re_review_is_asked_for_the_whole_change_the_gate_counts(tmp_path: Path) -> None:
    full = _EDIT + _removed("docs/old.md", 300)
    state, diff_path = _state(tmp_path, full)
    incremental = tmp_path / "pr-7-incremental.diff"
    incremental.write_text(_EDIT, encoding="utf-8")
    primary_repo_state(state).incremental_diff_path = str(incremental)
    _read(state, f"cat {incremental}")

    nudge = diff_coverage_nudge_for_state(state)

    section = coverage_section_for_state(state)
    assert section is not None
    assert not section.complete
    assert nudge is not None, "the gate will refuse this run, so the pre-flight must say so first"
    assert "`docs/old.md` (deleted file" in nudge
    assert "whole pull request" in nudge
    assert str(diff_path) in nudge

    _read(state, f"cat {diff_path}")
    assert diff_coverage_nudge_for_state(state) is None


def test_a_removed_file_the_reviewer_never_received_is_not_asked_for(tmp_path: Path) -> None:
    state, diff_path = _state(tmp_path, _EDIT)
    state.coverage.authoritative_diff = _EDIT + _removed("docs/old.md", 300)
    _read(state, f"cat {diff_path}")

    assert diff_coverage_nudge_for_state(state) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "verdict",
    [{"approved": True}, {"request_changes": True, "comments": [{"path": "src/app.py"}]}],
    ids=["approve", "request-changes"],
)
async def test_a_review_posted_directly_passes_the_same_pre_flight(
    tmp_path: Path, verdict: dict[str, object]
) -> None:
    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted", mode="Review")
    diff_path = tmp_path / "removed.diff"
    diff = _EDIT + _removed("docs/old.md", 300)
    diff_path.write_text(diff, encoding="utf-8")
    primary_repo_state(ctx.tool_state).diff_path = str(diff_path)
    ctx.tool_state.coverage.authoritative_diff = diff
    _read(ctx.tool_state, f"sed -n '1,7p' {diff_path}")

    result = await create_pull_request_review_tool(ctx).execute(
        {"pull_number": 7, "body": "Looks fine.", **verdict}
    )

    assert "diff coverage pre-flight" in str(result)
    assert "docs/old.md" in str(result)
    assert ctx.tool_state.terminal_submission is None
    assert github.review_payloads == []
