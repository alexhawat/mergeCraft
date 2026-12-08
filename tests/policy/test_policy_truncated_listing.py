"""A truncated file listing is reported as unevaluated policy.

When the files API hits its page cap the checkout knows later files were never
listed. Policy evaluates the paths it does know and must say that the rest were
never judged, so a pull request cannot hide a violating file behind the page cap
and get a silent pass.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from mergecraft.mcp.tool_state import init_tool_state, primary_repo_state
from tests.support.policy_fixtures import rule, write_policy
from tests.support.tool_context import make_tool_context

TRUNCATED_LISTING_REASON = "green after W2"

_RULE_UNEVALUATED = "policy.unevaluated"


def _repo_with_rule(tmp_path: Path, *, with_rules: bool = True) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for command in (
        ["init", "-q"],
        ["config", "user.email", "test@example.com"],
        ["config", "user.name", "Test"],
    ):
        subprocess.run(["git", *command], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    if with_rules:
        write_policy(repo, rules=[rule("app-owner", scope={"path": "src/app.py"})])
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=repo, check=True, capture_output=True)
    return repo


def _state_ctx(repo: Path, *, diff_path: Path, truncated: bool) -> Any:
    state = init_tool_state(owner="acme", name="demo", dir=str(repo))
    primary = primary_repo_state(state)
    primary.diff_path = str(diff_path)
    state.coverage.diff_truncated = truncated
    ctx = make_tool_context(repo, trust_tier="trusted", tool_state=state)
    ctx.tool_state.diff_coverage_nudge_sent = True
    return ctx


def _app_diff(tmp_path: Path) -> Path:
    path = tmp_path / "pr-1.diff"
    path.write_text(
        "diff --git a/src/app.py b/src/app.py\n"
        "--- a/src/app.py\n"
        "+++ b/src/app.py\n"
        "@@ -1 +1 @@\n"
        "-VALUE = 1\n"
        "+VALUE = 2\n",
        encoding="utf-8",
    )
    return path


@pytest.mark.xfail(reason=TRUNCATED_LISTING_REASON, strict=True)
def test_a_truncated_listing_records_one_unevaluated_row(tmp_path: Path) -> None:
    """The known path is evaluated and one row says later paths were never seen."""
    from mergecraft.policy.review import ensure_policy_evaluated

    repo = _repo_with_rule(tmp_path)
    ctx = _state_ctx(repo, diff_path=_app_diff(tmp_path), truncated=True)

    rows = ensure_policy_evaluated(ctx)

    rule_ids = [str(row.rule_id) for row in rows]
    assert "app-owner" in rule_ids
    unevaluated = [row for row in rows if str(row.rule_id) == _RULE_UNEVALUATED]
    assert len(unevaluated) == 1
    assert unevaluated[0].severity == "Major"
    text = " ".join([str(unevaluated[0].message), *map(str, unevaluated[0].evidence)])
    assert "truncat" in text.lower()


def test_a_complete_listing_records_no_unevaluated_row(tmp_path: Path) -> None:
    """Nothing is reported unevaluated when the listing was complete."""
    from mergecraft.policy.review import ensure_policy_evaluated

    repo = _repo_with_rule(tmp_path)
    ctx = _state_ctx(repo, diff_path=_app_diff(tmp_path), truncated=False)

    rows = ensure_policy_evaluated(ctx)

    assert _RULE_UNEVALUATED not in [str(row.rule_id) for row in rows]
    assert "app-owner" in [str(row.rule_id) for row in rows]


def test_no_policy_tree_truncated_listing_stays_silent(tmp_path: Path) -> None:
    """A repository with no policy to evaluate reports no unevaluated policy."""
    from mergecraft.policy.review import ensure_policy_evaluated

    repo = _repo_with_rule(tmp_path, with_rules=False)
    ctx = _state_ctx(repo, diff_path=_app_diff(tmp_path), truncated=True)

    assert ensure_policy_evaluated(ctx) == []
