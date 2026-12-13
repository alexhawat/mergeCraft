"""Action-side Jev advisory (``jev.gha_advisory.build_jev_advisory_section``).

The review record shows exactly one of: nothing (Jev disabled — byte-identical
to a no-Jev run), an honest skip (no credential, no diff), or the shadow
screening + judge sections. CI makes zero live TypeSafe calls (D14).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from mergecraft.mcp.context import (
    PayloadEvent,
    RepoIdentity,
    ResolvedPayload,
    ToolContext,
)
from mergecraft.mcp.tool_state import init_tool_state
from mergecraft.modes import compute_modes
from mergecraft.utils.github import GitHubClient
from tests.jev.support import inject_recorded_jev_client

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.config.settings import RepoSettings

_DIFF = "diff --git a/demo.py b/demo.py\n--- a/demo.py\n+++ b/demo.py\n@@ -0,0 +1 @@\n+print(1)\n"


def _ctx(tmp_path: Path, *, with_diff: bool) -> ToolContext:
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    if with_diff:
        diff = tmp_path / "pr.diff"
        diff.write_text(_DIFF, encoding="utf-8")
        state.repos[state.primary_repo_key].diff_path = str(diff)
    return ToolContext(
        agent_id="opencode",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(
            event=PayloadEvent(trigger="pull_request", issue_number=42, is_pr=True),
        ),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("opencode"),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(tmp_path),
    )


def _settings(*, enabled: bool) -> RepoSettings:
    from mergecraft.config.settings import default_settings

    settings = default_settings()
    return settings.model_copy(update={"jev": settings.jev.model_copy(update={"enabled": enabled})})


@pytest.mark.asyncio
async def test_disabled_jev_renders_nothing(tmp_path: Path) -> None:
    from mergecraft.jev.gha_advisory import build_jev_advisory_section

    section = await build_jev_advisory_section(
        settings=_settings(enabled=False),
        tool_context=_ctx(tmp_path, with_diff=True),
        review_body="body",
    )
    assert section is None


@pytest.mark.asyncio
async def test_missing_credential_renders_an_honest_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    from mergecraft.jev.gha_advisory import build_jev_advisory_section

    section = await build_jev_advisory_section(
        settings=_settings(enabled=True),
        tool_context=_ctx(tmp_path, with_diff=True),
        review_body="body",
    )
    assert section is not None
    assert "credential_absent" in section
    assert "did not run" in section


@pytest.mark.asyncio
async def test_missing_diff_renders_an_honest_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TYPESAFE_API_KEY", "mc-test-jev-key")
    from mergecraft.jev.gha_advisory import build_jev_advisory_section

    section = await build_jev_advisory_section(
        settings=_settings(enabled=True),
        tool_context=_ctx(tmp_path, with_diff=False),
        review_body="body",
    )
    assert section is not None
    assert "no_diff" in section


@pytest.mark.asyncio
async def test_full_shadow_screen_renders_screening_and_judge_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TYPESAFE_API_KEY", "mc-test-jev-key")
    inject_recorded_jev_client(monkeypatch, "unit_happy.json")
    from mergecraft.jev.gha_advisory import build_jev_advisory_section

    section = await build_jev_advisory_section(
        settings=_settings(enabled=True),
        tool_context=_ctx(tmp_path, with_diff=True),
        review_body="## Review\n\nThis adds a blocker.\n",
    )
    assert section is not None
    assert "Jev screening" in section
    assert "shadow, advisory" in section
    assert "Jev judge" in section
    assert (tmp_path / "jev-shadow.jsonl").is_file()
