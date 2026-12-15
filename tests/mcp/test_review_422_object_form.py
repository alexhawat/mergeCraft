"""The object-form review-thread 422 keeps every anchorable inline comment.

An object-form 422 whose ``field`` is ``pull_request_review_thread.line``
names no comment index. The publisher re-checks each inline comment against the
diff, demotes the ones that cannot anchor and re-sends the rest once. A second
refusal falls to the exhausted body-only path with ``publicationIncomplete``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from tests.support.github_error_bodies import github_http_error
from tests.support.publication import (
    HEAD_SHA,
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    submit_verdict,
)

from mergecraft.mcp.inline_anchors import (
    is_comments_anchor_422_response,
    parse_comment_422_index,
)
from mergecraft.mcp.review_publish import publish_pull_request_review

if TYPE_CHECKING:
    from pathlib import Path

    import httpx

    from mergecraft.mcp.context import ToolContext

_REVIEW_URL = "https://api.github.com/repos/acme/demo/pulls/7/reviews"
_LINE_12_PATCH = "@@ -10,4 +10,4 @@\n line 10\n line 11\n+added 12\n line 13\n"
_OBJECT_KIND = "review_422_thread_object_no_index"


class _ObjectFormGitHub(RecordingReviewGitHub):
    def __init__(self, rejects: Any) -> None:
        super().__init__()
        self._rejects = rejects
        self.attempts: list[dict[str, Any]] = []

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        self.attempts.append(dict(payload))
        if self._rejects(payload):
            raise github_http_error(_OBJECT_KIND, method="POST", url=_REVIEW_URL)
        return await super().create_review(owner, repo, pull_number, **payload)

    async def get(self, path: str, **kwargs: Any) -> Any:
        del kwargs
        if path.endswith("/files"):
            return [{"filename": "src/app.py", "patch": _LINE_12_PATCH}]
        return {}

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        del pull_number
        repo_ref = {"full_name": f"{owner}/{repo}"}
        return {
            "head": {"ref": "feature", "sha": HEAD_SHA, "repo": repo_ref},
            "base": {"ref": "main", "sha": "0" * 40, "repo": repo_ref},
        }


def _ctx(tmp_path: Path, github: _ObjectFormGitHub) -> ToolContext:
    return publication_ctx(tmp_path, github=github, trust_tier="trusted")


def _lines(payload: dict[str, Any]) -> list[int | None]:
    return [
        int(comment["line"]) if isinstance(comment.get("line"), int) else None
        for comment in payload.get("comments") or []
    ]


def _rejects_line_20(payload: dict[str, Any]) -> bool:
    return any(line == 20 for line in _lines(payload))


def _rejects_any_comment(payload: dict[str, Any]) -> bool:
    return bool(payload.get("comments"))


@pytest.mark.xfail(reason="green after W8", strict=True)
def test_object_form_thread_field_is_an_anchor_422_with_no_index() -> None:
    error = github_http_error(_OBJECT_KIND, method="POST", url=_REVIEW_URL)
    response: httpx.Response = error.response

    assert is_comments_anchor_422_response(response) is True
    assert parse_comment_422_index(response) is None


@pytest.mark.asyncio
@pytest.mark.xfail(reason="green after W8", strict=True)
async def test_object_form_422_keeps_the_anchorable_comment_inline(
    tmp_path: Path,
) -> None:
    github = _ObjectFormGitHub(_rejects_line_20)
    ctx = _ctx(tmp_path, github)
    await submit_verdict(
        ctx, "request_changes", [finding("line 12", line=12), finding("line 20", line=20)]
    )

    response = await publish_pull_request_review(ctx)

    assert response["success"] is True
    assert [_lines(payload) for payload in github.attempts] == [[12, 20], [12]]
    final = github.review_payloads[-1]
    assert final["event"] == "REQUEST_CHANGES"
    assert _lines(final) == [12]
    assert "line 20" in str(final.get("body") or "")
    assert "line 20" not in str(final.get("comments") or "")


@pytest.mark.asyncio
@pytest.mark.xfail(reason="green after W8", strict=True)
async def test_object_form_second_refusal_exhausts_to_body_only_with_incomplete(
    tmp_path: Path,
) -> None:
    github = _ObjectFormGitHub(_rejects_any_comment)
    ctx = _ctx(tmp_path, github)
    await submit_verdict(
        ctx, "request_changes", [finding("line 12", line=12), finding("line 20", line=20)]
    )

    response = await publish_pull_request_review(ctx)

    assert response["success"] is True
    attempts_with_comments = [payload for payload in github.attempts if payload.get("comments")]
    assert [_lines(payload) for payload in attempts_with_comments] == [[12, 20], [12]]
    final = github.review_payloads[-1]
    assert "comments" not in final
    body = str(final.get("body") or "")
    assert "line 12" in body
    assert "line 20" in body
    assert response.get("publicationIncomplete")
    assert len(list(ctx.tool_state.publication_incomplete)) == 2
