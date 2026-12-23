"""Changed-line coverage: the universe, the accounting, and what an incomplete one means.

A review can reach a verdict without every changed hunk ever being read, and nothing
recorded that. The invariant: every changed hunk of the authoritative PR diff
(``parse_diff_scope``) is **covered** only when an observed read returned at least one of
its added lines. Delivery on its own is not evidence. A hunk that adds no line (a
deletion) has no added line a read could return, so delivery stays its evidence there. A
hunk nothing covers is *uncovered*, not *unknown*, and so is every hunk of a run with no
observed read at all. Policy exclusions (generated files) are listed but do not count
against completeness.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.support.approval import packet_approval

if TYPE_CHECKING:
    from mergecraft.evidence.packet import CoverageSection

_TWO_FILES = (
    "diff --git a/src/a.py b/src/a.py\n"
    "--- a/src/a.py\n"
    "+++ b/src/a.py\n"
    "@@ -1,2 +1,3 @@\n"
    " keep\n"
    "+added\n"
    " keep\n"
    "@@ -10,2 +11,2 @@\n"
    "-old\n"
    "+new\n"
    " keep\n"
    "diff --git a/src/b.py b/src/b.py\n"
    "--- a/src/b.py\n"
    "+++ b/src/b.py\n"
    "@@ -5,0 +6,4 @@\n"
    "+one\n"
    "+two\n"
    "+three\n"
    "+four\n"
)


# Added-line ranges a read returned, one entry per hunk of ``_TWO_FILES``.
_COVERED = {
    "src/a.py": [(2, 2), (11, 11)],
    "src/b.py": [(6, 9)],
}


def _only(diff: str, path: str) -> str:
    """Return the sections of ``diff`` that belong to ``path`` (a delivered subset)."""
    chunks = diff.split("diff --git ")
    kept = [c for c in chunks if c and f"a/{path} " in c]
    return "".join("diff --git " + c for c in kept)


# ── the universe ──────────────────────────────────────────────────────────────


def test_universe_lists_every_hunk_with_its_new_side_range() -> None:
    from mergecraft.evidence.coverage import Hunk, coverage_universe

    assert coverage_universe(_TWO_FILES) == [
        Hunk("src/a.py", 1, 3),
        Hunk("src/a.py", 11, 12),
        Hunk("src/b.py", 6, 9),
    ]


def test_universe_keeps_a_deleted_only_hunk() -> None:
    from mergecraft.evidence.coverage import coverage_universe

    diff = (
        "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n"
        "@@ -4,2 +3,0 @@\n-gone\n-gone too\n"
    )

    hunks = coverage_universe(diff)

    assert len(hunks) == 1
    assert hunks[0].path == "src/a.py"


def test_universe_follows_a_rename_to_the_new_path() -> None:
    from mergecraft.evidence.coverage import coverage_universe

    diff = (
        "diff --git a/old/name.py b/new/name.py\nsimilarity index 90%\n"
        "rename from old/name.py\nrename to new/name.py\n"
        "--- a/old/name.py\n+++ b/new/name.py\n@@ -1,2 +1,2 @@\n-a\n+b\n keep\n"
    )

    assert [h.path for h in coverage_universe(diff)] == ["new/name.py"]


def test_universe_excludes_binary_headers() -> None:
    from mergecraft.evidence.coverage import coverage_universe

    diff = (
        "diff --git a/img.png b/img.png\nindex 111..222 100644\n"
        "Binary files a/img.png and b/img.png differ\n" + _TWO_FILES
    )

    assert {h.path for h in coverage_universe(diff)} == {"src/a.py", "src/b.py"}


def test_universe_is_not_confused_by_no_newline_at_end_of_file() -> None:
    from mergecraft.evidence.coverage import Hunk, coverage_universe

    diff = (
        "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n"
        "@@ -1 +1 @@\n-old\n\\ No newline at end of file\n+new\n\\ No newline at end of file\n"
    )

    assert coverage_universe(diff) == [Hunk("src/a.py", 1, 1)]


def test_universe_of_an_empty_diff_is_empty() -> None:
    from mergecraft.evidence.coverage import coverage_universe

    assert coverage_universe("") == []


# ── accounting ────────────────────────────────────────────────────────────────


def test_a_fully_read_diff_is_complete() -> None:
    from mergecraft.evidence.coverage import account_coverage

    section = account_coverage(authoritative_diff=_TWO_FILES, covered_lines=_COVERED)

    assert section.complete is True
    assert section.hunks_total == 3
    assert section.hunks_covered == 3
    assert section.lines_total == section.lines_covered == 3 + 2 + 4
    assert section.uncovered == []


def test_a_hunk_missing_from_the_delivered_diff_is_uncovered_not_unknown() -> None:
    from mergecraft.evidence.coverage import account_coverage

    section = account_coverage(
        authoritative_diff=_TWO_FILES,
        delivered_diff=_only(_TWO_FILES, "src/a.py"),
        covered_lines={"src/a.py": [(2, 2), (11, 11)]},
    )

    assert section.complete is False
    assert (section.hunks_total, section.hunks_covered) == (3, 2)
    assert (section.lines_total, section.lines_covered) == (9, 5)
    [row] = section.uncovered
    assert (row.path, row.start_line, row.end_line, row.cause) == (
        "src/b.py",
        6,
        9,
        "not_delivered",
    )


def test_an_unobserved_run_cannot_claim_completeness() -> None:
    """Delivery only writes a file: with no observed read nothing vouches it was opened."""
    from mergecraft.evidence.coverage import account_coverage

    section = account_coverage(
        authoritative_diff=_TWO_FILES,
        delivered_diff=_TWO_FILES,
        reads_observed=False,
    )

    assert section.complete is False
    assert {row.cause for row in section.uncovered} == {"not_observed"}
    assert section.hunks_covered == 0


def test_not_observed_does_not_hide_a_hunk_that_was_never_delivered() -> None:
    from mergecraft.evidence.coverage import account_coverage

    section = account_coverage(
        authoritative_diff=_TWO_FILES,
        delivered_diff=_only(_TWO_FILES, "src/a.py"),
        reads_observed=False,
    )

    assert {(row.path, row.cause) for row in section.uncovered} == {
        ("src/a.py", "not_observed"),
        ("src/b.py", "not_delivered"),
    }


def test_an_observed_run_is_complete_when_every_hunk_was_read() -> None:
    from mergecraft.evidence.coverage import account_coverage

    section = account_coverage(
        authoritative_diff=_TWO_FILES,
        delivered_diff=_TWO_FILES,
        reads_observed=True,
        covered_lines=_COVERED,
    )

    assert section.complete is True
    assert section.hunks_covered == 3


def test_a_file_with_no_inline_patch_is_listed_and_never_cleared() -> None:
    from mergecraft.evidence.coverage import account_coverage

    section = account_coverage(
        authoritative_diff=_TWO_FILES,
        unreviewable_paths=["big/huge.py"],
        covered_lines=_COVERED,
    )

    assert section.complete is False
    [row] = section.uncovered
    assert (row.path, row.cause) == ("big/huge.py", "no_inline_patch")
    assert section.hunks_total == 4, "the unseen file counts as one unreviewed hunk"
    assert section.hunks_covered == 3


def test_a_truncated_file_listing_is_uncovered_with_its_own_cause() -> None:
    from mergecraft.evidence.coverage import account_coverage

    section = account_coverage(
        authoritative_diff=_TWO_FILES, diff_truncated=True, covered_lines=_COVERED
    )

    assert section.complete is False
    assert [r.cause for r in section.uncovered] == ["diff_truncated"]


def test_a_generated_hunk_removed_by_policy_is_listed_but_does_not_make_the_run_incomplete() -> (
    None
):
    from mergecraft.evidence.coverage import account_coverage

    generated = (
        "diff --git a/pkg/generated/api.py b/pkg/generated/api.py\n"
        "--- a/pkg/generated/api.py\n+++ b/pkg/generated/api.py\n"
        "@@ -1,2 +1,2 @@\n-a\n+b\n keep\n"
    )

    section = account_coverage(
        authoritative_diff=_TWO_FILES + generated,
        delivered_diff=_TWO_FILES,
        covered_lines=_COVERED,
    )

    assert section.complete is True
    [row] = section.uncovered
    assert (row.path, row.cause) == ("pkg/generated/api.py", "excluded_generated")
    assert section.hunks_covered == 3
    assert section.hunks_total == 4


def test_a_delivered_generated_hunk_is_simply_covered() -> None:
    from mergecraft.evidence.coverage import account_coverage

    generated = (
        "diff --git a/pkg/generated/api.py b/pkg/generated/api.py\n"
        "--- a/pkg/generated/api.py\n+++ b/pkg/generated/api.py\n"
        "@@ -1,2 +1,2 @@\n-a\n+b\n keep\n"
    )

    section = account_coverage(
        authoritative_diff=_TWO_FILES + generated,
        covered_lines={**_COVERED, "pkg/generated/api.py": [(1, 2)]},
    )

    assert section.complete is True
    assert section.uncovered == []


def test_no_diff_at_all_is_complete_with_nothing_to_cover() -> None:
    from mergecraft.evidence.coverage import account_coverage

    section = account_coverage(authoritative_diff="")

    assert section.complete is True
    assert section.hunks_total == 0


# ── the line on the check ─────────────────────────────────────────────────────


def test_summary_line_states_hunks_and_the_outcome_it_causes() -> None:
    from mergecraft.evidence.coverage import account_coverage, coverage_summary_line

    section = account_coverage(
        authoritative_diff=_TWO_FILES,
        delivered_diff=_only(_TWO_FILES, "src/a.py"),
        covered_lines={"src/a.py": [(2, 2), (11, 11)]},
    )

    line = coverage_summary_line(section, on_incomplete="inconclusive")

    assert line.startswith("Coverage: 2/3 hunks, 1 uncovered → inconclusive")
    assert "src/b.py:6-9" in line


def test_summary_line_for_the_warn_policy_says_it_only_warns() -> None:
    from mergecraft.evidence.coverage import account_coverage, coverage_summary_line

    section = account_coverage(
        authoritative_diff=_TWO_FILES, delivered_diff=_only(_TWO_FILES, "src/a.py")
    )

    assert "→ warn" in coverage_summary_line(section, on_incomplete="warn")


def test_summary_line_caps_the_listed_ranges_and_counts_the_overflow() -> None:
    from mergecraft.evidence.coverage import account_coverage, coverage_summary_line

    paths = [f"src/f{n:02d}.py" for n in range(25)]
    diff = "".join(
        f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n@@ -1 +1 @@\n-a\n+b\n" for p in paths
    )

    section = account_coverage(authoritative_diff=diff, delivered_diff="")
    line = coverage_summary_line(section, on_incomplete="inconclusive")

    assert "25 uncovered" in line
    assert "src/f00.py:1" in line
    assert "src/f24.py" not in line
    assert "more" in line


def test_summary_line_for_a_complete_run_is_just_the_count() -> None:
    from mergecraft.evidence.coverage import account_coverage, coverage_summary_line

    line = coverage_summary_line(
        account_coverage(authoritative_diff=_TWO_FILES, covered_lines=_COVERED),
        on_incomplete="inconclusive",
    )

    assert line == "Coverage: 3/3 hunks"


# ── the outcome ───────────────────────────────────────────────────────────────


def _classify(**overrides: object) -> tuple[object, str | None]:
    from mergecraft.agents.shared import AgentResult
    from mergecraft.main_outcome import _classify_outcome

    kwargs: dict[str, object] = {
        "result": AgentResult(success=True, terminal_submission_received=True),
        "setup_reason": "",
        "setup_policy": "warn",
        "prep_reason": None,
        "mode": "Review",
        "verdict_protocol": "enforce",
        "terminal_publication_receipt": True,
    }
    kwargs.update(overrides)
    return _classify_outcome(**kwargs)  # type: ignore[arg-type]


def test_an_incomplete_coverage_reason_turns_a_submitted_verdict_inconclusive() -> None:
    from mergecraft.run_outcome import RunOutcome

    outcome, reason = _classify(coverage_incomplete_reason="Coverage: 2/3 hunks, 1 uncovered")

    assert outcome is RunOutcome.inconclusive
    assert reason is not None
    assert "Coverage: 2/3 hunks" in reason


def test_a_complete_run_is_unchanged() -> None:
    from mergecraft.run_outcome import RunOutcome

    outcome, reason = _classify(coverage_incomplete_reason=None)

    assert outcome is RunOutcome.passed
    assert reason is None


def test_coverage_does_not_mask_an_agent_failure() -> None:
    from mergecraft.agents.shared import AgentResult
    from mergecraft.run_outcome import RunOutcome

    outcome, reason = _classify(
        result=AgentResult(success=False, error="agent crashed"),
        coverage_incomplete_reason="Coverage: 2/3 hunks, 1 uncovered",
    )

    assert outcome is RunOutcome.failed
    assert reason == "agent crashed"


def test_a_blocker_still_wins_over_incomplete_coverage() -> None:
    """Blockers are never masked: an incomplete run with a Major finding is ``failure``."""
    from mergecraft.analyzers.finding import make_finding
    from mergecraft.evidence.build import build_packet
    from mergecraft.evidence.coverage import account_coverage

    blocker = make_finding(
        tool="agent",
        rule_id="agent:terminal",
        category="Security & Privacy",
        severity="Major",
        confidence="certain",
        message="Unchecked input reaches the shell.",
        path="src/a.py",
        start_line=2,
        end_line=2,
        source="agent",
        evidence=["x"],
        remediation="Validate it.",
        fingerprint="cov-blocker-1",
    )
    incomplete = account_coverage(
        authoritative_diff=_TWO_FILES, delivered_diff=_only(_TWO_FILES, "src/a.py")
    )
    packet = build_packet(
        change_id="acme/demo#7",
        agent_id="claude",
        agent_version="0",
        model="m",
        files_changed=["src/a.py"],
        findings=[blocker],
        deterministic_checks=[],
        coverage=incomplete,
    )

    assert packet_approval(packet, run_succeeded=False, tier="trusted").verdict == "failure"
    clean = packet.model_copy(update={"findings": []})
    assert packet_approval(clean, run_succeeded=False, tier="trusted").verdict == "neutral"


# ── the setting ───────────────────────────────────────────────────────────────


def test_the_default_policy_is_inconclusive() -> None:
    from mergecraft.config.settings import RepoSettings

    assert RepoSettings().review.coverage.on_incomplete == "inconclusive"


def test_the_yaml_spelling_is_on_incomplete_and_accepts_warn() -> None:
    from mergecraft.config.settings import RepoSettings

    settings = RepoSettings.model_validate({"review": {"coverage": {"onIncomplete": "warn"}}})

    assert settings.review.coverage.on_incomplete == "warn"


def test_an_unknown_policy_value_is_rejected() -> None:
    from pydantic import ValidationError

    from mergecraft.config.settings import RepoSettings

    with pytest.raises(ValidationError):
        RepoSettings.model_validate({"review": {"coverage": {"onIncomplete": "ignore"}}})


def test_the_gate_reason_follows_the_pinned_policy() -> None:
    from mergecraft.evidence.coverage import account_coverage, coverage_gate_reason

    incomplete = account_coverage(
        authoritative_diff=_TWO_FILES,
        delivered_diff=_only(_TWO_FILES, "src/a.py"),
        covered_lines={"src/a.py": [(2, 2), (11, 11)]},
    )
    complete = account_coverage(authoritative_diff=_TWO_FILES, covered_lines=_COVERED)

    assert coverage_gate_reason(incomplete, on_incomplete="inconclusive") is not None
    assert coverage_gate_reason(incomplete, on_incomplete="warn") is None
    assert coverage_gate_reason(complete, on_incomplete="inconclusive") is None
    assert coverage_gate_reason(None, on_incomplete="inconclusive") is None


def test_read_counts_sit_beside_delivery_and_qualify_a_complete_line() -> None:
    # #1517: every hunk delivered is "complete", which a reader took for "all read".
    from mergecraft.evidence.coverage import account_coverage, coverage_summary_line

    section = account_coverage(
        authoritative_diff=_TWO_FILES, added_lines=(4, 9), covered_lines=_COVERED
    )

    assert section.complete is True
    assert (section.added_lines_read, section.added_lines_total) == (4, 9)
    assert coverage_summary_line(section, on_incomplete=None) == (
        "Coverage: 3/3 hunks delivered; 4/9 added lines read"
    )


def test_read_counts_are_unknown_when_no_read_was_observed() -> None:
    from mergecraft.evidence.coverage import account_coverage

    section = account_coverage(
        authoritative_diff=_TWO_FILES, reads_observed=False, added_lines=(0, 9)
    )

    assert section.added_lines_read is None
    assert section.added_lines_total is None


def test_a_fully_read_change_keeps_the_plain_summary_line() -> None:
    from mergecraft.evidence.coverage import account_coverage, coverage_summary_line

    section = account_coverage(
        authoritative_diff=_TWO_FILES, added_lines=(9, 9), covered_lines=_COVERED
    )

    assert coverage_summary_line(section, on_incomplete=None) == "Coverage: 3/3 hunks"


def test_modeless_terminal_submission_cannot_skip_coverage() -> None:
    """Run 48425756189 reported no review mode and passed with 0/318."""
    from mergecraft.run_outcome import RunOutcome

    outcome, _ = _classify(mode=None, coverage_incomplete_reason="Coverage: 0/318 hunks")
    assert outcome is RunOutcome.inconclusive


_RENAME_ONLY = (
    "diff --git a/old_name.py b/new_name.py\n"
    "similarity index 100%\n"
    "rename from old_name.py\n"
    "rename to new_name.py\n"
)


def test_a_fully_read_change_has_no_fresh_approval_gap() -> None:
    from mergecraft.evidence.coverage import account_coverage, fresh_approval_gap

    section = account_coverage(
        authoritative_diff=_TWO_FILES, covered_lines=_COVERED, added_lines=(6, 6)
    )

    assert fresh_approval_gap(section) is None


def test_missing_or_unread_coverage_is_a_fresh_approval_gap() -> None:
    from mergecraft.evidence.coverage import account_coverage, fresh_approval_gap

    unread = account_coverage(authoritative_diff=_TWO_FILES, reads_observed=False)

    assert fresh_approval_gap(None) == "no changed-line coverage was recorded"
    assert (fresh_approval_gap(unread) or "").startswith("Coverage: 0/3 hunks, ")


def test_a_change_with_no_hunk_still_needs_an_observed_read() -> None:
    """A rename has nothing to read, which is not evidence that the diff was opened."""
    from mergecraft.evidence.coverage import account_coverage, fresh_approval_gap

    unopened = account_coverage(authoritative_diff=_RENAME_ONLY, reads_observed=False)
    opened = account_coverage(authoritative_diff=_RENAME_ONLY, added_lines=(0, 0))

    assert unopened.complete is True
    assert fresh_approval_gap(unopened) == "no observed read of the diff"
    assert fresh_approval_gap(opened) is None


_NO_HUNK_CHANGES = pytest.mark.parametrize(
    ("diff", "changed"),
    [
        (_RENAME_ONLY, "new_name.py"),
        ("diff --git a/run.sh b/run.sh\nold mode 100644\nnew mode 100755\n", "run.sh"),
        (
            "diff --git a/logo.png b/logo.png\nindex 1111111..2222222 100644\n"
            "Binary files a/logo.png and b/logo.png differ\n",
            "logo.png",
        ),
    ],
    ids=["rename", "mode", "binary"],
)


def _no_hunk_section_after(tmp_path: Path, diff: str, command: str) -> CoverageSection:
    from mergecraft.evidence.coverage import coverage_section_for_state
    from mergecraft.evidence.trajectory import record_tool_call
    from mergecraft.mcp.tool_state import init_tool_state, primary_repo_state

    diff_file = tmp_path / "pr.diff"
    diff_file.write_text(diff)
    state = init_tool_state(owner="a", name="b", dir=str(tmp_path))
    primary_repo_state(state).diff_path = str(diff_file)
    state.coverage.authoritative_diff = diff
    record_tool_call(
        state,
        tool="shell",
        arguments={"command": command.format(diff=diff_file)},
        ok=True,
        outcome_ok=True,
    )
    section = coverage_section_for_state(state)
    assert section is not None
    assert section.hunks_total == 0
    return section


@_NO_HUNK_CHANGES
def test_a_read_of_an_unrelated_file_does_not_back_a_change_with_no_hunk(
    tmp_path: Path, diff: str, changed: str
) -> None:
    """Reading some other file is observed, but it shows nothing of the change."""
    from mergecraft.evidence.coverage import fresh_approval_gap

    section = _no_hunk_section_after(tmp_path, diff, "cat README.md")

    assert section.added_lines_read is None
    assert fresh_approval_gap(section) == "no observed read of the diff"


@_NO_HUNK_CHANGES
@pytest.mark.parametrize("command", ["cat {diff}", "cat {changed}"], ids=["diff", "changed-file"])
def test_a_read_of_the_diff_or_a_changed_file_backs_a_change_with_no_hunk(
    tmp_path: Path, diff: str, changed: str, command: str
) -> None:
    from mergecraft.evidence.coverage import fresh_approval_gap

    section = _no_hunk_section_after(tmp_path, diff, command.replace("{changed}", changed))

    assert section.added_lines_read == 0
    assert fresh_approval_gap(section) is None


def test_fresh_approval_gap_does_not_trust_a_stored_complete_flag() -> None:
    from mergecraft.evidence.coverage import account_coverage, fresh_approval_gap

    unread = account_coverage(authoritative_diff=_TWO_FILES, reads_observed=False)
    forged = unread.model_copy(update={"complete": True})

    assert fresh_approval_gap(forged) is not None
