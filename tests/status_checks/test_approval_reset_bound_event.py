"""Comment and dispatch runs bind their pull request and reset the approval check.

Characterisation for the §Y6 gap: ``_bind_action_event`` fetches and binds the
target pull request, then the reset posts ``mergecraft-approval`` in progress on
the bound head. When the fetch fails the run stays unbound and posts no approval.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.action.review_prep import _bind_action_event, _post_approval_reset_at_start
from mergecraft.config.settings import RepoSettings
from mergecraft.main import RunContext
from mergecraft.mcp.tool_state import init_tool_state
from mergecraft.utils.github import RunContextData
from mergecraft.utils.status_checks import APPROVAL_CHECK

if TYPE_CHECKING:
    from pathlib import Path

    from _pytest.monkeypatch import MonkeyPatch

_HEAD = "c" * 40


def _run_context_data() -> RunContextData:
    return RunContextData.model_validate(
        {
            "repo": {"owner": "acme", "name": "demo", "data": {}},
            "repoSettings": RepoSettings().model_dump(by_alias=True),
            "apiToken": "",
            "oss": True,
            "plan": "none",
        }
    )


class _FakeScm:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.posts: list[dict[str, Any]] = []
        self.get_pulls: list[tuple[str, str, int]] = []

    async def get_pull(self, owner: str, repo: str, number: int) -> dict[str, Any]:
        self.get_pulls.append((owner, repo, number))
        if self.fail:
            msg = "simulated fetch failure"
            raise RuntimeError(msg)
        repo_info = {"full_name": "acme/demo", "id": 1}
        return {
            "number": number,
            "head": {"ref": "feature", "sha": _HEAD, "repo": repo_info},
            "base": {"ref": "main", "sha": "b" * 40, "repo": repo_info},
        }

    async def post(self, path: str, **kwargs: Any) -> dict[str, Any]:
        body = kwargs.get("json")
        if path.endswith("/check-runs") and isinstance(body, dict):
            self.posts.append(dict(body))
        return {"id": 99}

    async def aclose(self) -> None:
        return None


async def _bind_and_reset(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    *,
    event_name: str,
    event: dict[str, Any],
    fail: bool = False,
    prompt: str = "Review pull request #7. Please review.",
) -> tuple[RunContext, _FakeScm]:
    monkeypatch.setenv("GITHUB_EVENT_NAME", event_name)
    scm = _FakeScm(fail=fail)
    ctx = RunContext(
        settings=RepoSettings(),
        tool_state=init_tool_state(owner="acme", name="demo", dir=str(tmp_path)),
        run_context=_run_context_data(),
        gh_event=event,
        payload={
            "statusChecks": "enabled",
            "push": "restricted",
            "shell": "restricted",
            "prompt": prompt,
        },
        scm=scm,  # type: ignore[arg-type]  # — scripted SCM fake for the binding call
    )
    await _bind_action_event(ctx, event_name=event_name)
    await _post_approval_reset_at_start(ctx)
    return ctx, scm


_EVENTS: dict[str, dict[str, Any]] = {
    "issue_comment": {
        "action": "created",
        "issue": {
            "number": 7,
            "body": "",
            "pull_request": {"url": "https://api.github.com/repos/acme/demo/pulls/7"},
        },
        "comment": {"author_association": "OWNER", "body": "@mergecraft review"},
    },
    "workflow_dispatch": {"action": "workflow_dispatch", "inputs": {}},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("event_name", ["issue_comment", "workflow_dispatch"])
async def test_comment_and_dispatch_runs_bind_their_pr_and_post_in_progress_approval(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    event_name: str,
) -> None:
    ctx, scm = await _bind_and_reset(
        tmp_path,
        monkeypatch,
        event_name=event_name,
        event=dict(_EVENTS[event_name]),
    )

    assert scm.get_pulls == [("acme", "demo", 7)]
    assert isinstance((ctx.gh_event or {}).get("pull_request"), dict)
    assert ctx.tool_state is not None
    assert ctx.tool_state.pr_number == 7
    assert len(scm.posts) == 1
    post = scm.posts[0]
    assert post.get("name") == APPROVAL_CHECK
    assert post.get("status") == "in_progress"
    assert post.get("head_sha") == _HEAD


@pytest.mark.asyncio
@pytest.mark.parametrize("event_name", ["issue_comment", "workflow_dispatch"])
async def test_a_failed_bind_fetch_leaves_the_run_unbound_and_posts_no_approval(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    event_name: str,
) -> None:
    ctx, scm = await _bind_and_reset(
        tmp_path,
        monkeypatch,
        event_name=event_name,
        event=dict(_EVENTS[event_name]),
        fail=True,
    )

    assert scm.get_pulls == [("acme", "demo", 7)]
    assert not isinstance((ctx.gh_event or {}).get("pull_request"), dict)
    assert ctx.tool_state is not None
    assert ctx.tool_state.pr_number is None
    assert scm.posts == []


@pytest.mark.asyncio
async def test_an_unbound_run_never_posts_an_approval(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    event = {
        "action": "created",
        "issue": {"number": 8, "body": ""},
        "comment": {"author_association": "OWNER", "body": "@mergecraft review"},
    }

    _ctx, scm = await _bind_and_reset(
        tmp_path,
        monkeypatch,
        event_name="issue_comment",
        event=event,
        prompt="Look at issue #8",
    )

    assert scm.get_pulls == []
    assert scm.posts == []
