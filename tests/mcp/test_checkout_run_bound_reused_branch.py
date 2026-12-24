"""A pull request never adopts the checkpoint of an earlier one on the same head branch.

The Actions API fills a workflow run's ``pull_requests`` from the pull requests
*currently* open on the run's head branch, not from the pull request the run
reviewed. So when a head branch is reused — a pull request merges, the branch is
restarted from the base and a new pull request opens from it — every run of the
merged pull request is listed as a run of the new one.

Matching on ``pull_requests[].number`` alone made the new pull request adopt the
merged one's checkpoint. Its first review was then an "incremental" review since
the merged head (alexhawat/mergeCraft#1713: one changed file, reviewed as 116
files and 53,000 diff lines), which overran the diff budget, ended ``neutral``
and started the Codex fallback; the merged pull request's runs were also counted
as the new one's rounds, and its sticky progress comment id was adopted.

A run created before the pull request existed cannot have reviewed it. This
suite pins that such a run is never trusted, and that the answer stays
fail-closed when the creation time needed to tell the two apart is unreadable.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from tests.mcp.test_checkout_run_bound_checkpoint import (
    _PR_CREATED_AT,
    _PR_NUMBER,
    _capture_warnings,
    _ctx,
    _recover,
    _run,
    _scm_with_runs,
    _trusted_run,
)

from mergecraft.mcp import checkout as checkout_module

if TYPE_CHECKING:
    from pathlib import Path

_MERGED_PR_HEAD = "a" * 40
_THIS_PR_HEAD = "b" * 40
# The earlier pull request's review ran, and that pull request merged, before
# this one was opened from the same branch.
_BEFORE_THIS_PR = "2026-09-28T21:52:19Z"
_AFTER_THIS_PR = "2026-09-29T08:00:03Z"


def _merged_pr_run(
    *, run_id: int = 90, created_at: str = _BEFORE_THIS_PR
) -> tuple[dict[str, Any], dict[str, Any], bytes]:
    """A review run of the merged pull request, as the Actions API lists it now.

    The run's ``pull_requests`` names *this* pull request (``_PR_NUMBER``), the
    one open on the reused head branch, although the run reviewed the merged one.
    """
    return _trusted_run(
        run_id=run_id,
        head_sha=_MERGED_PR_HEAD,
        progress_comment_id=4242,
        created_at=created_at,
    )


async def test_a_run_of_an_earlier_pr_on_the_same_branch_is_not_a_checkpoint(
    tmp_path: Path,
) -> None:
    """The first review of a pull request on a reused branch is a full review.

    Before the fix this returned the merged pull request's head as
    ``reviewed_head_sha`` with round index 1 and its sticky comment id.
    """
    scm = _scm_with_runs([_merged_pr_run()])

    state = await _recover(scm, tmp_path)

    assert state == checkout_module.RunBoundReviewState()
    assert state.reviewed_head_sha == ""
    assert state.round_index == 0
    assert state.progress_comment_id is None
    assert state.prior_heads == ()


async def test_an_earlier_prs_run_is_never_read(tmp_path: Path) -> None:
    """The stale run is dropped by the filter, before its artefact is fetched."""
    scm = _scm_with_runs([_merged_pr_run(run_id=90)])

    await _recover(scm, tmp_path)

    artefact_requests = [path for path, _ in scm.requests if path.endswith("/artifacts")]
    assert artefact_requests == []


async def test_only_this_prs_own_runs_count_on_a_reused_branch(tmp_path: Path) -> None:
    """A re-review reads this pull request's checkpoint and counts only its rounds."""
    own = _trusted_run(
        run_id=101,
        head_sha=_THIS_PR_HEAD,
        progress_comment_id=555,
        created_at=_AFTER_THIS_PR,
    )
    scm = _scm_with_runs(
        [
            own,
            _merged_pr_run(run_id=90),
            _merged_pr_run(run_id=80, created_at="2026-09-27T21:43:12Z"),
        ]
    )

    state = await _recover(scm, tmp_path)

    assert state.reviewed_head_sha == _THIS_PR_HEAD
    assert state.round_index == 1
    assert state.prior_heads == (_THIS_PR_HEAD,)
    assert state.progress_comment_id == 555


async def test_a_run_created_in_the_same_second_as_the_pr_is_its_own(tmp_path: Path) -> None:
    """The bound is "created before the PR": the ``opened`` run can share its second."""
    own = _trusted_run(
        run_id=101,
        head_sha=_THIS_PR_HEAD,
        progress_comment_id=555,
        created_at=_PR_CREATED_AT,
    )

    state = await _recover(_scm_with_runs([own]), tmp_path)

    assert state.reviewed_head_sha == _THIS_PR_HEAD
    assert state.round_index == 1


async def test_the_bound_compares_instants_not_timestamp_spellings(tmp_path: Path) -> None:
    """A run stamped with a UTC offset is placed by the instant it names.

    ``2026-09-29T10:00:03+02:00`` is 08:00:03Z, three seconds after the pull
    request was created, though it sorts after a later ``Z`` timestamp as text;
    ``2026-09-29T09:30:00+02:00`` is 07:30:00Z, before it.
    """
    own = _trusted_run(
        run_id=101,
        head_sha=_THIS_PR_HEAD,
        progress_comment_id=555,
        created_at="2026-09-29T10:00:03+02:00",
    )
    stale = _merged_pr_run(run_id=90, created_at="2026-09-29T09:30:00+02:00")

    state = await _recover(_scm_with_runs([own, stale]), tmp_path)

    assert state.reviewed_head_sha == _THIS_PR_HEAD
    assert state.round_index == 1


@pytest.mark.parametrize("run_created_at", ["", "not-a-timestamp"])
async def test_a_run_with_no_readable_creation_time_is_not_trusted(
    tmp_path: Path, run_created_at: str
) -> None:
    """A run that cannot be placed relative to the pull request is not its review."""
    scm = _scm_with_runs([_merged_pr_run(created_at=run_created_at)])

    state = await _recover(scm, tmp_path)

    assert state == checkout_module.RunBoundReviewState()


@pytest.mark.parametrize("pull_created_at", ["", "not-a-timestamp"])
async def test_a_pr_with_no_readable_creation_time_is_fail_closed_and_says_so(
    tmp_path: Path, pull_created_at: str
) -> None:
    """Without the pull request's creation time no run can be told apart: no checkpoint."""
    own = _trusted_run(
        run_id=101,
        head_sha=_THIS_PR_HEAD,
        progress_comment_id=555,
        created_at=_AFTER_THIS_PR,
    )
    scm = _scm_with_runs([own])

    with _capture_warnings() as warnings:
        state = await _recover(scm, tmp_path, pull_created_at=pull_created_at)

    assert state == checkout_module.RunBoundReviewState()
    assert len(warnings) == 1, warnings
    assert "no readable creation time" in warnings[0]
    assert f"PR #{_PR_NUMBER}" in warnings[0]
    assert scm.requests == [], "nothing is listed when the runs could not be told apart"


async def test_the_trusted_gate_passes_the_prs_creation_time_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The self-review gate drops the earlier pull request's run and its sticky id."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_target")
    scm = _scm_with_runs([_merged_pr_run()])
    ctx = _ctx(tmp_path, scm, trigger="pull_request_opened")

    state = await checkout_module._consume_run_bound_review_state(
        ctx, pull_number=_PR_NUMBER, pull_created_at=_PR_CREATED_AT
    )

    assert state == checkout_module.RunBoundReviewState()
    assert ctx.tool_state.run_bound_progress_comment_id is None


def test_filter_keeps_the_untimed_rows_out_and_orders_newest_first() -> None:
    """The filter itself: stale and untimed rows out, the rest newest first."""
    created_at = checkout_module._parse_github_timestamp(_PR_CREATED_AT)
    assert created_at is not None
    runs = [
        _run(1, created_at="2026-09-29T09:00:00Z"),
        _run(2, created_at=_BEFORE_THIS_PR),
        _run(3, created_at="2026-09-29T12:00:00Z"),
        {**_run(4), "created_at": None},
    ]

    trusted = checkout_module._filter_trusted_runs(
        runs, pull_number=_PR_NUMBER, pull_created_at=created_at
    )

    assert [row["id"] for row in trusted] == [3, 1]
