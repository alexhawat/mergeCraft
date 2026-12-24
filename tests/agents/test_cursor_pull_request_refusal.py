"""Cursor Cloud refuses pull-request runs before a client is created.

Cursor Cloud starts on a branch of the base repository and cannot see mergeCraft's
local tools, so a run bound to a pull request is refused on every trust tier —
and refused when the pull request binding or trust tier cannot be determined.
The refusal has the form and chain outcome of a refused Gemini run; a run
without a pull request still starts.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal

import pytest
from tests.agents.conftest import make_agent_run_context

from mergecraft.agents import cursor as cursor_module
from mergecraft.agents.resolution.chain import (
    is_failover_eligible,
    is_retryable_failure,
    may_advance_chain,
)
from mergecraft.agents.shared import AgentResult, refused_result
from mergecraft.config.settings import RepoSettings
from mergecraft.mcp.context import PayloadEvent

if TYPE_CHECKING:
    from pathlib import Path

    from _pytest.monkeypatch import MonkeyPatch


def _install_fake_client(monkeypatch: MonkeyPatch) -> list[str]:
    """Replace CursorCloudClient with a recording fake, returning its calls."""
    calls: list[str] = []

    class _Client:
        def __init__(self, *, api_key: str) -> None:
            calls.append(f"init:{api_key}")

        async def create_cloud_agent(self, **payload: object) -> dict[str, str]:
            calls.append("create")
            return {"id": "run-123"}

        async def get_run(self, run_id: str) -> dict[str, object]:
            calls.append("get_run")
            return {"id": run_id, "status": "completed", "result": "cursor cloud review complete"}

        async def list_artifacts(self, run_id: str) -> list[dict[str, str]]:
            calls.append("list_artifacts")
            return []

    monkeypatch.setattr(cursor_module, "CursorCloudClient", _Client)
    return calls


def _raw_ctx(
    tmp_path: Path,
    event: dict[str, Any] | None,
    *,
    tier: str | None = "trusted",
    pr_number: int | None = None,
    raw_payload: dict[str, Any] | None = None,
) -> Any:
    ctx = make_agent_run_context(tmp_path, resolved_model="cursor/cloud-agent")
    if raw_payload is not None:
        ctx.payload = raw_payload
    else:
        ctx.payload = {
            "event": event if event is not None else {},
            "shell": "restricted",
            "push": "restricted",
            "prompt": "Review pull request #7. Please review.",
        }
    ctx.tool_state.trust_tier = tier
    ctx.tool_state.pr_number = pr_number
    return ctx


def _resolved_ctx(
    tmp_path: Path,
    *,
    is_pr: bool,
    trigger: str = "issue_comment_created",
    tier: str | None = "trusted",
    pr_number: int | None = None,
) -> Any:
    ctx = make_agent_run_context(tmp_path, resolved_model="cursor/cloud-agent")
    ctx.payload = replace(
        ctx.payload,
        event=PayloadEvent(trigger=trigger, is_pr=is_pr, issue_number=pr_number),
    )
    ctx.tool_state.trust_tier = tier
    ctx.tool_state.pr_number = pr_number
    return ctx


@pytest.fixture(autouse=True)
def _cursor_key(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("CURSOR_API_KEY", "placeholder-cursor-key")


def _assert_refused(
    result: AgentResult, *, tier: Literal["trusted", "untrusted"] = "trusted"
) -> None:
    from mergecraft.agents.gates import decide_approval

    assert result.success is False
    assert result.error is not None
    assert result.error.startswith("cursor run refused:")
    assert result.metadata.get("retryable") is False
    assert result.metadata.get("failover_eligible") is True
    assert is_retryable_failure(result) is False
    assert is_failover_eligible(result) is True
    assert may_advance_chain(result) is True
    assert decide_approval([], run_succeeded=result.success, tier=tier) != "success"


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["trusted", "untrusted"])
@pytest.mark.parametrize(
    "shape",
    [
        "resolved-is-pr",
        "resolved-pr-number",
        "raw-is-pr",
        "raw-comment-on-pr",
        "raw-pr-number-only",
    ],
)
async def test_cursor_refuses_bound_pull_request_on_every_tier(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    tier: Literal["trusted", "untrusted"],
    shape: str,
) -> None:
    calls = _install_fake_client(monkeypatch)
    if shape == "resolved-is-pr":
        ctx = _resolved_ctx(tmp_path, is_pr=True, tier=tier)
    elif shape == "resolved-pr-number":
        ctx = _resolved_ctx(tmp_path, is_pr=False, tier=tier, pr_number=7)
    elif shape == "raw-is-pr":
        ctx = _raw_ctx(
            tmp_path,
            {"trigger": "pull_request_synchronize", "is_pr": True, "issue_number": 7},
            tier=tier,
        )
    elif shape == "raw-comment-on-pr":
        ctx = _raw_ctx(
            tmp_path,
            {"trigger": "issue_comment_created", "is_pr": True, "issue_number": 7},
            tier=tier,
            pr_number=7,
        )
    else:
        ctx = _raw_ctx(
            tmp_path,
            {"trigger": "issue_comment_created", "is_pr": False},
            tier=tier,
            pr_number=7,
        )

    result = await cursor_module._run(ctx)

    assert calls == [], "Cursor built a cloud client for a pull-request run"
    _assert_refused(result, tier=tier)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event", "raw_payload"),
    [
        ({"trigger": "workflow_dispatch", "is_pr": None}, None),
        ({"trigger": "workflow_dispatch"}, None),
        (None, {"shell": "restricted", "push": "restricted", "prompt": "review"}),
        (None, {"event": None, "shell": "restricted", "push": "restricted"}),
    ],
    ids=["is-pr-null", "is-pr-missing", "event-missing", "event-null"],
)
async def test_cursor_refuses_when_pull_request_binding_cannot_be_determined(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    event: dict[str, Any] | None,
    raw_payload: dict[str, Any] | None,
) -> None:
    calls = _install_fake_client(monkeypatch)
    ctx = _raw_ctx(tmp_path, event, tier="trusted", raw_payload=raw_payload)

    result = await cursor_module._run(ctx)

    assert calls == [], "Cursor built a cloud client when PR binding was unknown"
    _assert_refused(result, tier="trusted")


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", [None, "", "unknown-tier"], ids=["none", "empty", "unknown-word"])
async def test_cursor_refuses_when_trust_tier_is_unknown(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    tier: str | None,
) -> None:
    calls = _install_fake_client(monkeypatch)
    ctx = _resolved_ctx(tmp_path, is_pr=False, tier=tier)

    result = await cursor_module._run(ctx)

    assert calls == [], "Cursor built a cloud client for an unknown trust tier"
    _assert_refused(result, tier="trusted")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event", "prompt"),
    [
        (
            {"trigger": "workflow_dispatch", "is_pr": None, "authorPermission": "write"},
            "Review the latest branch.",
        ),
        (
            {"trigger": "unknown", "is_pr": None, "authorPermission": "write"},
            "Review this push.",
        ),
    ],
    ids=["dispatch-without-pr", "push-schedule-native"],
)
async def test_cursor_starts_without_a_pull_request(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    event: dict[str, Any],
    prompt: str,
) -> None:
    calls = _install_fake_client(monkeypatch)
    ctx = _resolved_ctx(tmp_path, is_pr=False, tier="trusted")

    result = await cursor_module._run(ctx)

    assert result.success is True
    assert "create" in calls, "Cursor did not create its cloud agent for a non-PR run"

    calls.clear()
    raw_ctx = _raw_ctx(
        tmp_path,
        event,
        tier="trusted",
        raw_payload={
            "event": event,
            "prompt": prompt,
            "shell": "restricted",
            "push": "restricted",
        },
    )
    raw_result = await cursor_module._run(raw_ctx)

    assert raw_result.success is True
    assert "create" in calls, "Cursor refused a native Action non-PR event"


@pytest.mark.asyncio
async def test_cursor_refused_outcome_advances_chain_like_refused_gemini(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    from mergecraft.agents.resolution.chain import run_with_model_chain

    _install_fake_client(monkeypatch)
    ctx = _resolved_ctx(tmp_path, is_pr=True, tier="trusted")
    refused_cursor = await cursor_module._run(ctx)
    refused_gemini = refused_result("gemini run refused: example")

    for refused in (refused_cursor, refused_gemini):
        assert refused.success is False
        assert refused.metadata.get("retryable") is False
        assert refused.metadata.get("failover_eligible") is True
        assert may_advance_chain(refused) is True

    settings = RepoSettings.model_validate(
        {"models": ["cursor/cloud-agent", "anthropic/claude-opus"]}
    )
    for refused in (refused_cursor, refused_gemini):
        calls: list[str] = []

        async def _run_once(
            slug: str,
            *,
            _refused: AgentResult = refused,
            _calls: list[str] = calls,
        ) -> AgentResult:
            _calls.append(slug)
            if slug == "cursor/cloud-agent":
                return _refused
            return AgentResult(
                success=True,
                output="reviewed",
                terminal_submission_received=True,
                terminal_submission_id="second-ok",
            )

        winner, result = await run_with_model_chain(settings=settings, run_once=_run_once)
        assert calls == ["cursor/cloud-agent", "anthropic/claude-opus"]
        assert winner == "anthropic/claude-opus"
        assert result.success is True
