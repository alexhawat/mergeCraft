"""How promotion credit enters the coverage gate, and what it never does there."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mergecraft.config.settings import RepoSettings
from mergecraft.config.settings_snapshot import RepoSettingsSnapshot
from mergecraft.evidence.coverage import (
    account_coverage,
    coverage_gate_reason,
    coverage_summary_line,
)
from mergecraft.evidence.diff_coverage import DiffCoverageBreakdown, FileDiffCoverage, LineRange
from mergecraft.evidence.trajectory import record_tool_call
from mergecraft.mcp.verdict import diff_coverage_nudge_for_state
from mergecraft.review.promotion_credit import PromotionCredit
from tests.evidence.test_coverage_accounting import _TWO_FILES
from tests.mcp.test_checkout_degraded_diff import _checkout, _ctx_for, _pr_repo, _StubGitHub

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from mergecraft.evidence.packet import CoverageSection

_READ_A = {"src/a.py": [(2, 2), (11, 11)]}


def _credit(
    *paths: str, withheld: frozenset[str] | set[str] = frozenset(), pulls: tuple[int, ...] = (7,)
) -> PromotionCredit:
    return PromotionCredit(
        pulls=pulls, credited_paths=frozenset(paths), withheld_paths=frozenset(withheld)
    )


def _account(credit: PromotionCredit | None, **overrides: Any) -> CoverageSection:
    options: dict[str, Any] = {
        "authoritative_diff": _TWO_FILES,
        "delivered_diff": _TWO_FILES,
        "reads_observed": True,
        "covered_lines": _READ_A,
        "credit": credit,
        **overrides,
    }
    return account_coverage(**options)


def test_a_credited_file_need_not_be_read_again_and_is_counted_apart() -> None:
    section = _account(_credit("src/a.py", "src/b.py", pulls=(7, 9)))

    assert section.complete is True
    assert (section.hunks_covered, section.hunks_credited, section.hunks_total) == (2, 1, 3)
    assert section.credited_pulls == [7, 9]
    assert coverage_gate_reason(section, on_incomplete="inconclusive") is None
    line = coverage_summary_line(section, on_incomplete="inconclusive")
    assert line is not None
    assert "2/3 hunks read, 1 credited from 2 reviewed pull request(s)" in line


def test_a_withheld_file_still_has_to_be_read() -> None:
    section = _account(_credit("src/a.py", withheld={"src/b.py"}))

    assert section.complete is False
    assert section.hunks_credited == 0
    assert section.credited_pulls == []
    assert [row.path for row in section.uncovered] == ["src/b.py"]
    assert coverage_gate_reason(section, on_incomplete="inconclusive") is not None


def test_a_path_the_history_did_not_name_is_read_not_credited() -> None:
    section = _account(_credit("src/a.py", '"src/b.py"'))

    assert section.hunks_credited == 0
    assert [row.path for row in section.uncovered] == ["src/b.py"]


def test_a_run_that_read_nothing_is_not_carried_by_credit() -> None:
    credit = _credit("src/a.py", "src/b.py", "big.bin")

    section = _account(credit, reads_observed=False, covered_lines={})

    assert section.complete is False
    assert section.hunks_credited == 0
    assert len(section.uncovered) == 3


def test_files_github_could_not_show_are_never_credited() -> None:
    credit = _credit("src/a.py", "src/b.py", "big.bin")

    section = _account(credit, unreviewable_paths=["big.bin"], diff_truncated=True)

    assert section.complete is False
    assert {row.cause for row in section.uncovered} == {"no_inline_patch", "diff_truncated"}


def test_without_credit_the_section_is_unchanged() -> None:
    section = _account(None)

    assert section.complete is False
    assert section.hunks_credited == 0
    line = coverage_summary_line(section, on_incomplete="inconclusive")
    assert line is not None
    assert "credited" not in line


async def _checkout_promotion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, enabled: bool
) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    """Check out a PR whose only change is ``feature.py``, then read something else."""
    asked: dict[str, Any] = {}

    async def _evaluate(*_args: Any, **kwargs: Any) -> PromotionCredit:
        asked.update(kwargs)
        return _credit("feature.py", withheld={"must-read.py"})

    monkeypatch.setattr("mergecraft.review.promotion_credit.evaluate_promotion_credit", _evaluate)
    repo = _pr_repo(tmp_path)
    ctx = _ctx_for(repo, _StubGitHub(), tmp_path)
    settings = {"review": {"promotionCredit": {"enabled": enabled, "headBranches": ["feature"]}}}
    ctx.repo_settings_snapshot = RepoSettingsSnapshot(
        settings=RepoSettings.model_validate(settings),
        config_hash="pinned",
        repo_root=repo,
        operator_owned=True,
    )
    is_error, payload = await _checkout(ctx)
    assert is_error is False
    assert isinstance(payload, dict)
    record_tool_call(ctx.tool_state, tool="shell", arguments={"command": "cat README.md"}, ok=True)
    return ctx, payload, asked


async def test_checkout_records_credit_and_tells_the_reviewer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, payload, asked = await _checkout_promotion(tmp_path, monkeypatch, enabled=True)

    assert (asked["base"], asked["head_ref"]) == ("origin/base", "feature")
    assert (asked["same_repo"], asked["operator_owned"]) == (True, True)
    assert payload["promotionCredit"]["reviewedPulls"] == [7]
    assert payload["promotionCredit"]["mustReadPaths"] == ["must-read.py"]
    assert ctx.tool_state.coverage.promotion_credit == _credit(
        "feature.py", withheld={"must-read.py"}
    )


async def test_checkout_asks_for_no_credit_when_the_setting_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, payload, asked = await _checkout_promotion(tmp_path, monkeypatch, enabled=False)

    assert asked == {}
    assert "promotionCredit" not in payload
    assert ctx.tool_state.coverage.promotion_credit is None


async def test_the_nudge_names_only_files_credit_does_not_cover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, _payload, _asked = await _checkout_promotion(tmp_path, monkeypatch, enabled=True)
    state = ctx.tool_state
    breakdown = DiffCoverageBreakdown(
        files=tuple(
            FileDiffCoverage(
                path=name,
                ranges=(LineRange(1, 5),),
                covered=(),
                unread=(LineRange(1, 5),),
            )
            for name in ("feature.py", "must-read.py")
        ),
        observed=True,
    )

    def promotion_reads(_state: object, *, part_ranges: str) -> DiffCoverageBreakdown:
        assert part_ranges == ""
        return breakdown

    monkeypatch.delenv("MERGECRAFT_SPLIT_PART_RANGES", raising=False)
    monkeypatch.setattr("mergecraft.evidence.coverage.gate_read_breakdown", promotion_reads)

    nudge = diff_coverage_nudge_for_state(state)

    assert nudge is not None
    assert "must-read.py" in nudge
    assert "feature.py" not in nudge
