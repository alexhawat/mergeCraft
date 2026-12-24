"""Cursor Cloud refuses pull-request runs before a client is created.

Cursor Cloud starts on a branch of the base repository and cannot see mergeCraft's
local tools, so a run bound to a pull request is refused on every trust tier —
and refused when the pull request binding or trust tier cannot be determined.
The refusal has the form and chain outcome of a refused Gemini run; a run
without a pull request still starts.
"""

from __future__ import annotations

import json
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
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)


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


_DISPATCH_EVENT = {"trigger": "workflow_dispatch", "is_pr": None, "authorPermission": "write"}
_MENTIONS = (
    "Review pull request 7",
    "Review pull request #7",
    "review PULL REQUEST #7 again",
    "Review pull-request #7",
    "Review pull request number 7",
    "Review pull request **#7**",
    "Look at pull requests 7 and 8",
    "Review PR 7",
    "Review PR #7",
    "Review pr#7",
    "Review PR-7",
    "Review PR no. 7",
    "Review PRs #7 and #8",
    "PR: 7",
    "review #7",
    "gh pr checkout 7",
    "Review pull/7",
    "Review pulls/7",
    "check out refs/pull/7/head",
    "review https://github.com/acme/demo/pull/7",
    "review https://github.com/acme/demo/pull/7/files",
    "review https://api.github.com/repos/acme/demo/pulls/7",
    "review https://git.example.test/acme/demo/pulls/7",
    "review https://bitbucket.example.test/acme/demo/pull-requests/7",
    "review https://dev.example.test/acme/_git/demo/pullrequest/7",
    "review https://gitlab.example.test/acme/demo/-/merge_requests/7",
)
_OTHER_WORDS = (
    "Review the latest branch.",
    "Review branch release/2.4 of the demo service.",
    "Review src/app/main.py lines 10 to 40",
    "Fix issue #7",
    "See https://github.com/acme/demo/issues/7",
    "Summarise how we handle pull requests. List 3 risks.",
    "Update the PR template",
    "Plan sprint 7 and expr-7",
    "Report changes since Apr 7",
)


def _dispatch_ctx(tmp_path: Path, *, prompt: str, event: dict[str, Any] | None = None) -> Any:
    payload = {
        "event": event if event is not None else dict(_DISPATCH_EVENT),
        "prompt": prompt,
        "shell": "restricted",
        "push": "restricted",
    }
    return _raw_ctx(tmp_path, None, raw_payload=payload)


def _write_dispatch_event(
    tmp_path: Path, monkeypatch: MonkeyPatch, inputs: dict[str, object]
) -> None:
    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps({"inputs": inputs}), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", _MENTIONS)
async def test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request(
    tmp_path: Path, monkeypatch: MonkeyPatch, prompt: str
) -> None:
    calls = _install_fake_client(monkeypatch)

    result = await cursor_module._run(_dispatch_ctx(tmp_path, prompt=prompt))

    assert calls == []
    _assert_refused(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", _OTHER_WORDS)
async def test_cursor_runs_a_dispatch_prompt_without_a_pull_request(
    tmp_path: Path, monkeypatch: MonkeyPatch, prompt: str
) -> None:
    calls = _install_fake_client(monkeypatch)
    _write_dispatch_event(tmp_path, monkeypatch, {"prompt": prompt, "branch": "main", "retries": 3})

    result = await cursor_module._run(_dispatch_ctx(tmp_path, prompt=prompt))

    assert result.success is True
    assert "create" in calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "inputs",
    [
        {"pr": "7"},
        {"pr_number": "7"},
        {"pr_number": 7},
        {"prNumber": "7"},
        {"pull_number": "7"},
        {"pull_request": "#7"},
        {"target-pr": "7"},
        {"prs": ["7", "8"]},
        {"pr_url": "https://git.example.test/acme/demo/pull/7"},
        {"ref": "refs/pull/7/head"},
        {"notes": "please look at PR 7"},
        {"nested": {"pr": 7}},
    ],
    ids=lambda inputs: json.dumps(inputs),
)
async def test_cursor_refuses_a_dispatch_input_that_names_a_pull_request(
    tmp_path: Path, monkeypatch: MonkeyPatch, inputs: dict[str, object]
) -> None:
    from mergecraft.utils.payload import resolve_native_event

    calls = _install_fake_client(monkeypatch)
    _write_dispatch_event(tmp_path, monkeypatch, inputs)
    event = resolve_native_event()
    assert event is not None

    result = await cursor_module._run(
        _dispatch_ctx(tmp_path, prompt="Review the change.", event=event)
    )

    assert calls == []
    _assert_refused(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["event-inputs", "event-instructions", "is-pr-false"])
async def test_cursor_reads_every_part_of_a_dispatch(
    tmp_path: Path, monkeypatch: MonkeyPatch, source: str
) -> None:
    calls = _install_fake_client(monkeypatch)
    ctx = _dispatch_ctx(tmp_path, prompt="Review the change.")
    if source == "event-inputs":
        ctx.payload["event"]["inputs"] = {"pr_number": 7}
    elif source == "event-instructions":
        ctx.payload["eventInstructions"] = "Review PR 7"
    else:
        ctx.payload["event"]["is_pr"] = False
        ctx.payload["prompt"] = "Review PR 7"

    result = await cursor_module._run(ctx)

    assert calls == []
    _assert_refused(result)


# Cases that wait for the implementation
_PENDING = frozenset(
    {
        "test_cursor_reads_every_part_of_a_dispatch[event-inputs]",
        "test_cursor_reads_every_part_of_a_dispatch[event-instructions]",
        "test_cursor_reads_every_part_of_a_dispatch[is-pr-false]",
        'test_cursor_refuses_a_dispatch_input_that_names_a_pull_request[{"nested": {"pr": 7}}]',
        'test_cursor_refuses_a_dispatch_input_that_names_a_pull_request[{"notes": "please look at PR 7"}]',
        'test_cursor_refuses_a_dispatch_input_that_names_a_pull_request[{"pr": "7"}]',
        'test_cursor_refuses_a_dispatch_input_that_names_a_pull_request[{"prNumber": "7"}]',
        'test_cursor_refuses_a_dispatch_input_that_names_a_pull_request[{"pr_number": "7"}]',
        'test_cursor_refuses_a_dispatch_input_that_names_a_pull_request[{"pr_number": 7}]',
        'test_cursor_refuses_a_dispatch_input_that_names_a_pull_request[{"pr_url": "https://git.example.test/acme/demo/pull/7"}]',
        'test_cursor_refuses_a_dispatch_input_that_names_a_pull_request[{"prs": ["7", "8"]}]',
        'test_cursor_refuses_a_dispatch_input_that_names_a_pull_request[{"pull_number": "7"}]',
        'test_cursor_refuses_a_dispatch_input_that_names_a_pull_request[{"pull_request": "#7"}]',
        'test_cursor_refuses_a_dispatch_input_that_names_a_pull_request[{"ref": "refs/pull/7/head"}]',
        'test_cursor_refuses_a_dispatch_input_that_names_a_pull_request[{"target-pr": "7"}]',
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[Look at pull requests 7 and 8]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[PR: 7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[Review PR #7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[Review PR 7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[Review PR no. 7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[Review PR-7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[Review PRs #7 and #8]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[Review pr#7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[Review pull request **#7**]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[Review pull request 7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[Review pull request number 7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[Review pull-request #7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[Review pull/7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[Review pulls/7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[check out refs/pull/7/head]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[gh pr checkout 7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[review #7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[review https://api.github.com/repos/acme/demo/pulls/7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[review https://bitbucket.example.test/acme/demo/pull-requests/7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[review https://dev.example.test/acme/_git/demo/pullrequest/7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[review https://git.example.test/acme/demo/pulls/7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[review https://github.com/acme/demo/pull/7/files]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[review https://github.com/acme/demo/pull/7]",
        "test_cursor_refuses_a_dispatch_prompt_that_names_a_pull_request[review https://gitlab.example.test/acme/demo/-/merge_requests/7]",
    }
)


@pytest.fixture(autouse=True)
def _mark_pending(request: pytest.FixtureRequest) -> None:
    if request.node.name in _PENDING:
        request.node.add_marker(pytest.mark.xfail(reason="green after W2", strict=True))


# End of the waiting cases
