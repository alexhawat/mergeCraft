"""Action-layer wiring for risk grade and same-head skip (#1489, #1490)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.review_policy.test_same_head_review import _completed_body
from tests.support.publication import HEAD_SHA, RecordingReviewGitHub, publication_ctx

from mergecraft.action.review_policy import _same_head_skip_gate, _superseded_head_gate
from mergecraft.action.review_pull import _resolve_run_risk_config, _resolve_run_risk_grade
from mergecraft.action.review_state import RunContext
from mergecraft.config.settings import RepoSettings


@pytest.mark.asyncio
async def test_same_head_skip_gate_returns_none_without_pull_request(tmp_path: Path) -> None:
    tctx = publication_ctx(tmp_path, github=RecordingReviewGitHub(), trust_tier="trusted")
    run = RunContext(
        settings=RepoSettings(),
        tool_state=tctx.tool_state,
        tool_context=tctx,
        gh_event={},
    )
    assert await _same_head_skip_gate(run) is None


@pytest.mark.parametrize("history", ["empty", "other-head", "other-author", "unavailable"])
async def test_same_head_gate_requires_authenticated_history_on_bound_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, history: str
) -> None:
    """An absent, unverified or wrong-head record keeps the normal dispatch path open."""
    sha = "f" * 40
    tctx = publication_ctx(tmp_path, github=RecordingReviewGitHub(), trust_tier="trusted")
    run = RunContext(
        settings=RepoSettings(),
        tool_state=tctx.tool_state,
        tool_context=tctx,
        gh_event={"pull_request": {"number": 7, "head": {"sha": sha}}},
    )
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("MERGECRAFT_REVIEWER_BOT_LOGIN", "mergecraft-app[bot]")

    async def list_reviews(
        _self: RecordingReviewGitHub, owner: str, repo: str, pull_number: int, **_kwargs: Any
    ) -> list[dict[str, Any]]:
        assert (owner, repo) == ("acme", "demo")
        assert pull_number == 7
        if history == "empty":
            return []
        if history == "unavailable":
            raise httpx.ReadTimeout("listing unavailable")
        return [
            {
                "commit_id": "b" * 40 if history == "other-head" else sha,
                "state": "COMMENTED",
                "body": f"{_completed_body()}\n*via mergecraft*",
                "user": {
                    "login": "contributor" if history == "other-author" else "mergecraft-app[bot]"
                },
            }
        ]

    monkeypatch.setattr(RecordingReviewGitHub, "list_reviews", list_reviews)
    assert await _same_head_skip_gate(run) is None
    assert tctx.tool_state.triage is None


def _superseded_run(tmp_path: Path, *, event_sha: str) -> tuple[RunContext, Any]:
    tctx = publication_ctx(tmp_path, github=RecordingReviewGitHub(), trust_tier="trusted")
    run = RunContext(
        settings=RepoSettings(),
        tool_state=tctx.tool_state,
        tool_context=tctx,
        gh_event={"pull_request": {"number": 7, "head": {"sha": event_sha}}},
    )
    return run, tctx


def _live_head(monkeypatch: pytest.MonkeyPatch, sha: str | None) -> list[int]:
    calls: list[int] = []

    async def get_pull(
        _self: RecordingReviewGitHub, owner: str, repo: str, pull_number: int
    ) -> dict[str, Any]:
        assert (owner, repo) == ("acme", "demo")
        calls.append(pull_number)
        if sha is None:
            raise httpx.ReadTimeout("pull lookup unavailable")
        return {"number": pull_number, "head": {"sha": sha}}

    monkeypatch.setattr(RecordingReviewGitHub, "get_pull", get_pull)
    return calls


@pytest.mark.parametrize("event_name", ["pull_request", "pull_request_target"])
async def test_superseded_head_gate_skips_a_run_whose_head_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event_name: str
) -> None:
    """A run started for an older head must not review the newer one in its place."""
    old, new = "a" * 40, "b" * 40
    run, tctx = _superseded_run(tmp_path, event_sha=old)
    monkeypatch.setenv("GITHUB_EVENT_NAME", event_name)
    calls = _live_head(monkeypatch, new)

    skipped = await _superseded_head_gate(run)

    assert skipped is not None
    assert old[:12] in skipped.reason
    assert new[:12] in skipped.reason
    assert calls == [7]
    assert tctx.tool_state.triage is not None
    assert tctx.tool_state.triage.tier == "skip"
    assert tctx.tool_state.triage.recognizer == "supersededHead"


@pytest.mark.parametrize(
    ("live", "event_name"),
    [
        ("a" * 40, "pull_request_target"),
        ("A" * 40, "pull_request_target"),
        (None, "pull_request_target"),
        ("not-a-sha", "pull_request_target"),
        ("b" * 40, "workflow_dispatch"),
    ],
)
async def test_superseded_head_gate_keeps_the_normal_path_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live: str | None, event_name: str
) -> None:
    """Same head, an unreadable or malformed live head, or a dispatch: review as usual."""
    run, tctx = _superseded_run(tmp_path, event_sha="a" * 40)
    monkeypatch.setenv("GITHUB_EVENT_NAME", event_name)
    _live_head(monkeypatch, live)

    assert await _superseded_head_gate(run) is None
    assert tctx.tool_state.triage is None


async def test_superseded_head_gate_returns_none_without_pull_request(tmp_path: Path) -> None:
    tctx = publication_ctx(tmp_path, github=RecordingReviewGitHub(), trust_tier="trusted")
    run = RunContext(
        settings=RepoSettings(), tool_state=tctx.tool_state, tool_context=tctx, gh_event={}
    )
    assert await _superseded_head_gate(run) is None


@pytest.mark.asyncio
async def test_resolve_run_risk_grade_sets_classification(tmp_path: Path) -> None:
    tctx = publication_ctx(tmp_path, github=RecordingReviewGitHub(), trust_tier="trusted")
    run = RunContext(
        settings=RepoSettings(),
        tool_state=tctx.tool_state,
        tool_context=tctx,
        settings_snapshot_operator_owned=True,
        gh_event={
            "pull_request": {
                "number": 7,
                "head": {"sha": HEAD_SHA},
                "base": {"ref": "main", "sha": "b" * 40},
            }
        },
    )
    await _resolve_run_risk_grade(run)
    assert run.tool_state.risk_classification is not None
    assert run.tool_state.risk_settings is not None


@pytest.mark.parametrize(
    "status", [None, 404, 403], ids=["missing-base-sha", "missing-config", "unreadable-config"]
)
async def test_risk_config_falls_back_to_defaults_without_readable_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int | None
) -> None:
    """The head's Jev mode and overrides cannot take effect when base settings are unavailable."""
    tctx = publication_ctx(tmp_path, github=RecordingReviewGitHub(), trust_tier="trusted")
    base_sha = "c" * 40 if status is not None else ""
    run = RunContext(
        settings=RepoSettings.model_validate(
            {
                "risk": {"mode": "jev"},
                "blastRadiusOverride": {"source_without_tests": {"lane": "low"}},
            }
        ),
        tool_state=tctx.tool_state,
        tool_context=tctx,
        settings_snapshot_operator_owned=False,
        gh_event={
            "pull_request": {
                "number": 7,
                "base": {"ref": "main", "sha": base_sha},
                "head": {"sha": HEAD_SHA},
            }
        },
    )

    refs: list[str] = []

    async def get(_self: RecordingReviewGitHub, path: str, **kwargs: Any) -> dict[str, Any]:
        assert path == "/repos/acme/demo/contents/.mergecraft/config.yaml"
        assert status is not None
        refs.append(kwargs["params"]["ref"])
        request = httpx.Request("GET", f"https://api.github.com{path}")
        response = httpx.Response(status, request=request)
        raise httpx.HTTPStatusError("base config unavailable", request=request, response=response)

    monkeypatch.setattr(RecordingReviewGitHub, "get", get)
    await _resolve_run_risk_config(run)
    assert refs == ([base_sha] if base_sha else [])
    assert tctx.tool_state.risk_settings is not None
    assert tctx.tool_state.risk_settings.mode == "deterministic"
    assert tctx.tool_state.blast_rule_set == {}
