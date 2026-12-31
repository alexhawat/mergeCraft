"""The Action trust phase binds enterprise controls from the event it bound.

A comment on a pull request carries no pull-request base in its raw payload; the
trust phase fetches the pull request and binds it into the event. These tests
drive the real ``_bind_action_trust`` against a git checkout and check that the
controls bound for a non-trusted run come from that bound event's base, or from
the commit the workflow ran from when the pull request could not be bound.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mergecraft.action import review_prep
from mergecraft.action.inputs import _PROVIDER_CREDENTIAL_ENV_KEYS
from mergecraft.config.settings import RepoSettings, load_repo_settings
from mergecraft.enterprise.controls import EnterpriseSettings
from mergecraft.enterprise.runtime import current_enterprise_settings
from mergecraft.main import RunContext
from mergecraft.mcp.tool_state import init_tool_state
from mergecraft.scm.github import GitHubScmAdapter
from mergecraft.tracing.review_context import ReviewContext, bind_review_context
from mergecraft.utils.github import RunContextData
from tests.enterprise.base_config_repo import make_pr_checkout

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

_BASE = 'enterprise:\n  telemetry: "off"\n  allowedRegions: [eu]\n  retentionDays: 7\n'
_HEAD = 'enterprise:\n  telemetry: "on"\n  allowedRegions: [us]\n  retentionDays: 365\n'
_OPERATOR_BLOCK = EnterpriseSettings(telemetry="off", allowedRegions=("eu",), retentionDays=7)


class _PullClient:
    """Answers the pull-request fetch the trust phase makes for a comment event."""

    def __init__(self, pull: dict[str, Any] | None) -> None:
        self._pull = pull

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        if self._pull is None:
            raise RuntimeError("pull request lookup failed")
        return dict(self._pull)

    async def aclose(self) -> None:
        return None


def _pull(base_sha: str, *, fork: bool) -> dict[str, Any]:
    base_repo = {"full_name": "acme/demo", "fork": False}
    head_repo = {"full_name": "someone/demo", "fork": True} if fork else base_repo
    return {
        "number": 7,
        "head": {"ref": "feature", "sha": "a" * 40, "repo": head_repo},
        "base": {"ref": "main", "sha": base_sha, "repo": base_repo},
    }


def _comment_event() -> dict[str, Any]:
    return {
        "issue": {"number": 7, "pull_request": {"url": "https://example.invalid/pulls/7"}},
        "comment": {"body": "@mergecraft review", "author_association": "OWNER"},
        "repository": {"full_name": "acme/demo"},
    }


async def _bind(
    monkeypatch: pytest.MonkeyPatch, root: Path, *, pull: dict[str, Any] | None
) -> RunContext:
    for key in sorted(_PROVIDER_CREDENTIAL_ENV_KEYS):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.chdir(root)
    run_context = RunContextData.model_validate(
        {
            "repo": {"owner": "acme", "name": "demo", "data": {}},
            "repoSettings": RepoSettings().model_dump(by_alias=True),
            "apiToken": "",
            "oss": True,
            "plan": "none",
        }
    )
    ctx = RunContext(
        settings=load_repo_settings(root=root, load_learnings_files=False),
        tool_state=init_tool_state(owner="acme", name="demo", dir=str(root)),
        run_context=run_context,
        gh_event=_comment_event(),
        pr_number=7,
        payload={"push": "restricted", "shell": "restricted"},
        scm=GitHubScmAdapter(_PullClient(pull)),  # type: ignore[arg-type] — stub client, only get_pull is used
    )
    await review_prep._bind_action_trust(ctx)
    return ctx


async def test_comment_on_a_fork_pull_request_binds_the_pull_request_base_controls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "repo"
    base_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)

    ctx = await _bind(monkeypatch, root, pull=_pull(base_sha, fork=True))

    assert ctx.trust_tier == "untrusted"
    assert current_enterprise_settings() == _OPERATOR_BLOCK


async def test_comment_whose_pull_request_is_not_bound_uses_the_workflow_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "repo"
    operator_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)
    monkeypatch.setenv("GITHUB_SHA", operator_sha)

    context = ReviewContext(source="action", trigger="issue_comment")
    with bind_review_context(context):
        ctx = await _bind(monkeypatch, root, pull=None)
        bound = current_enterprise_settings()

    assert ctx.trust_tier == "untrusted"
    assert bound == _OPERATOR_BLOCK


async def test_comment_on_a_same_repository_pull_request_keeps_its_own_controls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "repo"
    base_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)

    ctx = await _bind(monkeypatch, root, pull=_pull(base_sha, fork=False))

    assert ctx.trust_tier == "trusted"
    assert current_enterprise_settings().allowed_regions == ("us",)
