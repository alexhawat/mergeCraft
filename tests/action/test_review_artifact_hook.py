"""The Action's publish stage emits the review artifact after the formal review."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.support.finalize_harness import run_finalize
from tests.support.publication import RecordingReviewGitHub, publication_ctx, submit_verdict
from tests.support.tool_context import bind_review_publication_scope

from mergecraft.config.settings import RepoSettings
from mergecraft.evidence.artifact import (
    ARTIFACT_TYPE_EMBEDDED_HTML,
    REVIEW_ARTIFACT_NAME,
)

_FULL_SHA = "0123456789abcdef0123456789abcdef01234567"


class _ArtifactGitHub(RecordingReviewGitHub):
    def __init__(self) -> None:
        super().__init__()
        self.artifact_calls: list[dict[str, Any]] = []

    async def put_pull_artifact(
        self,
        owner: str,
        repo: str,
        pull_number: int,
        name: str,
        *,
        body: str,
        artifact_type: str = "generic",
        commit_oid: str | None = None,
    ) -> dict[str, Any]:
        self.artifact_calls.append(
            {
                "owner": owner,
                "repo": repo,
                "pull_number": pull_number,
                "name": name,
                "body": body,
                "artifact_type": artifact_type,
                "commit_oid": commit_oid,
            }
        )
        return {"id": 11, "number": 3, "name": name, "type": artifact_type}


async def _approved_ctx(tmp_path: Path, github: _ArtifactGitHub) -> Any:
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    bind_review_publication_scope(ctx, pr_number=7, checkout_sha=_FULL_SHA)
    await submit_verdict(ctx, "approve", summary="Looks good.")
    return ctx


@pytest.mark.asyncio
async def test_finalize_publishes_artifact_pinned_to_reviewed_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _ArtifactGitHub()
    ctx = await _approved_ctx(tmp_path, github)
    settings = RepoSettings.model_validate({"review": {"artifacts": True}})

    record = await run_finalize(
        ctx,
        monkeypatch=monkeypatch,
        settings=settings,
        real_publish=True,
        real_emission=True,
    )

    assert record.result.success is True
    assert ctx.tool_state.review is not None
    assert len(github.artifact_calls) == 1
    call = github.artifact_calls[0]
    assert call["owner"] == "acme"
    assert call["repo"] == "demo"
    assert call["pull_number"] == 7
    assert call["name"] == REVIEW_ARTIFACT_NAME
    assert call["artifact_type"] == ARTIFACT_TYPE_EMBEDDED_HTML
    assert call["commit_oid"] == _FULL_SHA
    assert "acme/demo#7" in call["body"]
    assert "Agent verdict: <strong>Approve</strong>" in call["body"]
    assert _FULL_SHA in call["body"]


@pytest.mark.asyncio
async def test_finalize_does_not_publish_artifact_when_flag_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _ArtifactGitHub()
    ctx = await _approved_ctx(tmp_path, github)

    record = await run_finalize(
        ctx,
        monkeypatch=monkeypatch,
        real_publish=True,
        real_emission=True,
    )

    assert record.result.success is True
    assert github.artifact_calls == []


@pytest.mark.asyncio
async def test_artifact_failure_does_not_change_the_review_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    request = httpx.Request("PUT", "https://api.github.com/repos/acme/demo/pulls/7/artifacts/x")
    response = httpx.Response(404, request=request, json={"message": "Not Found"})

    class _FailingArtifactGitHub(_ArtifactGitHub):
        async def put_pull_artifact(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            await super().put_pull_artifact(*args, **kwargs)
            raise httpx.HTTPStatusError("not found", request=request, response=response)

    github = _FailingArtifactGitHub()
    ctx = await _approved_ctx(tmp_path, github)
    settings = RepoSettings.model_validate({"review": {"artifacts": True}})

    record = await run_finalize(
        ctx,
        monkeypatch=monkeypatch,
        settings=settings,
        real_publish=True,
        real_emission=True,
    )

    assert record.result.success is True
    assert len(github.artifact_calls) == 1
    assert len(github.review_payloads) >= 1
