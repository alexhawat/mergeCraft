"""The approval check is reset to ``in_progress`` when a run starts.

A new run on a head must post ``mergecraft-approval`` with ``status:
in_progress`` on the bound head before triage and before any review work, so a
prior run's ``success`` does not stand while this run is still deciding. A
failed reset post is logged and recorded in the run record; the run continues
and its final check-run posts are unchanged.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

import mergecraft.main as main_mod
from mergecraft.action import review_prep
from mergecraft.utils.status_checks import APPROVAL_CHECK
from tests.support.run_main_harness import FakeAgent, run_main_for_test

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.scm.protocol import ScmProvider

_HEAD = "c" * 40
_EVENT: dict[str, Any] = {
    "action": "synchronize",
    "number": 42,
    "pull_request": {
        "number": 42,
        "title": "Reset the approval check",
        "body": "",
        "head": {"ref": "feature", "sha": _HEAD, "repo": {"full_name": "acme/demo"}},
        "base": {"ref": "main", "sha": "b" * 40, "repo": {"full_name": "acme/demo"}},
    },
    "repository": {"full_name": "acme/demo", "owner": {"login": "acme"}, "name": "demo"},
}


class _PostRecordScm:
    """Proxy an SCM provider and record check-run posts in lifecycle order."""

    def __init__(
        self,
        inner: ScmProvider,
        events: list[Any],
        *,
        fail_reset: bool = False,
    ) -> None:
        self._inner = inner
        self._events = events
        self._fail_reset = fail_reset

    async def post(self, path: str, **kwargs: Any) -> Any:
        body = kwargs.get("json")
        if path.endswith("/check-runs") and isinstance(body, dict):
            self._events.append(
                (
                    "check_post",
                    body.get("name"),
                    body.get("status"),
                    body.get("conclusion"),
                    body.get("head_sha"),
                )
            )
            if self._fail_reset and body.get("status") == "in_progress":
                self._fail_reset = False
                msg = "simulated reset post failure"
                raise RuntimeError(msg)
            await self._inner.post(path, **kwargs)
            if body.get("status") == "in_progress":
                return {"id": 42}
            return {}
        return await self._inner.post(path, **kwargs)

    async def patch(self, path: str, **kwargs: Any) -> Any:
        body = kwargs.get("json")
        if "/check-runs/" in path and isinstance(body, dict):
            self._events.append(("check_patch", path, body))
        return await self._inner.patch(path, **kwargs)

    async def aclose(self) -> None:
        await self._inner.aclose()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


async def _run_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    fail_reset: bool = False,
    agent: FakeAgent | None = None,
) -> tuple[list[Any], Any]:
    events: list[Any] = []
    real_create = review_prep.create_github_scm

    def _create(token: str, **kwargs: Any) -> Any:
        inner = real_create(token, **kwargs)
        return _PostRecordScm(inner, events, fail_reset=fail_reset)

    monkeypatch.setattr(review_prep, "create_github_scm", _create)

    async def _triage_gate(_ctx: Any) -> None:
        events.append(("triage",))

    monkeypatch.setattr(main_mod, "_triage_gate", _triage_gate)
    record = await run_main_for_test(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        event_name="pull_request",
        event_payload=_EVENT,
        env={"INPUT_STATUS_CHECKS": "enabled"},
        agent=agent or FakeAgent(),
        capture_status_checks=True,
    )
    return events, record


def _check_posts(events: list[Any]) -> list[tuple[Any, ...]]:
    return [event for event in events if event[0] == "check_post"]


@pytest.mark.asyncio
async def test_first_check_post_is_approval_in_progress_on_bound_head_before_triage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events, record = await _run_start(tmp_path, monkeypatch)

    assert record.raised is None, record.raised
    posts = _check_posts(events)
    assert posts, "the run posted no in-progress approval check at start"
    first = posts[0]
    assert first[1] == APPROVAL_CHECK
    assert first[2] == "in_progress"
    assert first[3] is None
    assert first[4] == _HEAD
    assert events.index(first) < events.index(("triage",))


@pytest.mark.asyncio
async def test_failed_reset_post_is_recorded_and_leaves_final_posts_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed_events, failed = await _run_start(tmp_path, monkeypatch, fail_reset=True)

    assert failed.raised is None, failed.raised
    assert _check_posts(failed_events), "the reset post was never attempted"
    failed_rows = [
        call
        for call in failed.tool_context.tool_state.tool_calls
        if call.tool == "orchestrator.reset_approval_check" and call.ok is False
    ]
    assert failed_rows, "the failed reset post was not recorded in the run record"
    failed_final = [
        (run.get("name"), run.get("status"), run.get("conclusion"))
        for run in failed.status_check_runs
    ]
    assert failed_final == [
        ("mergecraft", "completed", "success"),
        (APPROVAL_CHECK, "completed", "neutral"),
    ]


@pytest.mark.asyncio
async def test_pending_approval_check_is_patched_to_the_final_conclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.mcp.tool_state import primary_repo_state

    class _BoundAgent(FakeAgent):
        async def run(self, ctx: Any) -> Any:
            primary_repo_state(ctx.tool_state).checkout_sha = _HEAD
            return await super().run(ctx)

    events, record = await _run_start(tmp_path, monkeypatch, agent=_BoundAgent())

    assert record.raised is None, record.raised
    assert _check_posts(events)[0][2] == "in_progress"
    matches = [
        (path, body)
        for path, body in record.status_check_patches
        if path.endswith("/check-runs/42")
    ]
    assert matches, record.status_check_patches
    _, body = matches[-1]
    assert body["status"] == "completed"
    assert body["conclusion"] == "neutral"
    approval_posts = [run for run in record.status_check_runs if run.get("name") == APPROVAL_CHECK]
    assert approval_posts == []
