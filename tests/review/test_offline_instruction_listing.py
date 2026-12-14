"""An offline review states what its instruction files prove, instead of leaving it unset.

No pull request lists changed files on ``mergecraft review``. The operator's
own trusted workspace has nothing to treat as evidence (an empty listing); any
other source, such as a cloned remote, proves nothing (``"*"``). A listing
left unset reads as "never computed", which the Gemini driver refuses on.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from mergecraft.config.settings import RepoSettings
from mergecraft.mcp.tool_state import init_tool_state
from mergecraft.review import offline_agent
from mergecraft.utils.github import GitHubClient
from mergecraft.utils.offline_diff import DiffMaterialization

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ("tier", "expected"),
    [("trusted", frozenset()), ("untrusted", "*")],
    ids=["own-workspace", "cloned-remote"],
)
def test_offline_preparation_sets_the_listing_from_the_trust_tier(
    tier: str, expected: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MERGECRAFT_MODEL", raising=False)
    monkeypatch.setattr(
        offline_agent,
        "load_repo_settings",
        lambda **_: RepoSettings(models=["anthropic/claude-sonnet"]),
    )
    patch = tmp_path / "diff.patch"
    patch.write_text("diff --git a/a b/a\n", encoding="utf-8")

    prepared = offline_agent._prepare_offline_agent(
        github=GitHubClient(token=""),
        cwd=tmp_path,
        materialization=DiffMaterialization(path=patch, base_ref="HEAD", line_count=1, empty=False),
        prompt="review",
        model=None,
        tmpdir=tmp_path,
        resolved_tier=tier,  # type: ignore[arg-type]
        shell="restricted",  # type: ignore[arg-type]
        run_bounds=None,
        on_finding=None,
        analyzer_run=None,
    )

    assert prepared.tool_context.tool_state.pr_untrusted_instruction_paths == expected


def test_a_fresh_tool_state_has_no_computed_listing() -> None:
    state = init_tool_state(owner="acme", name="demo", dir=".")

    assert state.pr_untrusted_instruction_paths is None
