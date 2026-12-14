"""During a Gemini run, mergeCraft's own tools do not bring the CLI's context files into its tree.

The run starts on a tree without ``GEMINI.md`` (the base branch, say) and the
Gemini reviewer then calls ``checkout_pr`` (on its own MCP route, so the call is
bound as a Gemini call). The checkout checks the target commit's tree with the
Gemini context-file rule before switching to it and is refused when the rule
trips; the refusal sticks on the tool state, so the Gemini run ends refused and
every further Gemini tool call is refused. Tools whose effect on the tree
cannot be checked beforehand are refused for the Gemini caller. Another
reviewer on the same tree is never blocked: its operation proceeds and ends
the Gemini run instead. Outside a Gemini run nothing changes.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Any

import pytest
from tests.mcp.test_checkout import _ctx_for, _git, _StubGitHub
from tests.support.tool_context import give_review_scope

from mergecraft.mcp import gemini_tree_guard
from mergecraft.mcp.checkout import checkout_pr_tool
from mergecraft.mcp.gemini_tree_guard import bind_gemini_caller

if TYPE_CHECKING:
    from pathlib import Path


def _origin_with_pr(tmp_path: Path, plant: Any) -> tuple[Path, str]:
    """An origin whose ``refs/pull/1/head`` commit is changed by ``plant(work)``."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init")
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "Test")
    (work / "README.md").write_text("base\n", encoding="utf-8")
    _git(work, "add", "README.md")
    _git(work, "commit", "-m", "base")
    _git(work, "branch", "-M", "base")
    _git(work, "checkout", "-b", "feature")
    plant(work)
    (work / "change.py").write_text("x = 1\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "pull request")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=work, text=True).strip()
    _git(work, "clone", "--bare", str(work), str(origin))
    _git(work, "push", str(origin), "feature:refs/pull/1/head")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-b", "base", str(origin), str(clone))
    return clone, head


def _write(path: Path, text: str = "x\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _link(path: Path) -> None:
    path.symlink_to("README.md")


_PLANTS = {
    "root": lambda work: _write(work / "GEMINI.md"),
    "nested": lambda work: _write(work / "docs" / "deep" / "GEMINI.md"),
    "lower-case": lambda work: _write(work / "src" / "gemini.md"),
    "project-folder": lambda work: _write(work / ".gemini" / "commands" / "x.toml", "x = 1\n"),
    "link": lambda work: _link(work / "GEMINI.md"),
}


def _gemini_ctx(repo: Path, head: str, tmp_path: Path) -> Any:
    ctx = _ctx_for(repo, _StubGitHub(head_sha=head, reviews=[]), tmp_path, mode="Review")
    ctx.tool_state.gemini_tree_guard = str(repo)
    return ctx


def _head(repo: Path) -> str:
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


@pytest.mark.asyncio
@pytest.mark.parametrize("plant", list(_PLANTS), ids=list(_PLANTS))
async def test_a_checkout_bringing_a_context_file_is_refused(plant: str, tmp_path: Path) -> None:
    repo, head = _origin_with_pr(tmp_path, _PLANTS[plant])
    before = _head(repo)
    ctx = _gemini_ctx(repo, head, tmp_path)

    with bind_gemini_caller():
        result = await checkout_pr_tool(ctx).execute({"pull_number": 1})

    assert result.is_error is True
    text = result.content[0]["text"]
    assert "gemini run refused:" in text
    assert _head(repo) == before, "the refused checkout must not switch the tree"
    assert not (repo / "change.py").exists()
    assert ctx.tool_state.gemini_tree_refusal is not None


@pytest.mark.asyncio
async def test_a_clean_checkout_proceeds_during_a_gemini_run(tmp_path: Path) -> None:
    repo, head = _origin_with_pr(tmp_path, lambda work: _write(work / "AGENTS.md"))
    ctx = _gemini_ctx(repo, head, tmp_path)

    with bind_gemini_caller():
        result = await checkout_pr_tool(ctx).execute({"pull_number": 1})

    assert result.is_error is False, result.content[0]["text"]
    assert _head(repo) == head
    assert ctx.tool_state.gemini_tree_refusal is None


@pytest.mark.asyncio
async def test_untracked_files_that_stay_through_the_checkout_are_checked(
    tmp_path: Path,
) -> None:
    repo, head = _origin_with_pr(tmp_path, lambda work: _write(work / "AGENTS.md"))
    # Ignored files stay through a checkout and pass the dirty-tree check.
    _write(repo / ".git" / "info" / "exclude", "build/\n")
    _write(repo / "build" / "GEMINI.md")
    ctx = _gemini_ctx(repo, head, tmp_path)

    with bind_gemini_caller():
        result = await checkout_pr_tool(ctx).execute({"pull_number": 1})

    assert result.is_error is True
    assert "gemini run refused:" in result.content[0]["text"]


@pytest.mark.asyncio
async def test_outside_a_gemini_run_the_checkout_is_unchanged(tmp_path: Path) -> None:
    repo, head = _origin_with_pr(tmp_path, _PLANTS["root"])
    ctx = _ctx_for(repo, _StubGitHub(head_sha=head, reviews=[]), tmp_path, mode="Review")

    result = await checkout_pr_tool(ctx).execute({"pull_number": 1})

    assert result.is_error is False, result.content[0]["text"]
    assert (repo / "GEMINI.md").is_file()


def test_a_tree_that_cannot_be_listed_is_refused(tmp_path: Path) -> None:
    repo, _head_sha = _origin_with_pr(tmp_path, lambda work: None)
    ctx = _gemini_ctx(repo, "0" * 40, tmp_path)

    with bind_gemini_caller(), pytest.raises(RuntimeError, match="could not be checked"):
        gemini_tree_guard.refuse_checkout_target(ctx, cwd=str(repo), commit="f" * 40)

    assert ctx.tool_state.gemini_tree_refusal is not None


# ---------------------------------------------------------------------------
# Tools whose effect cannot be checked beforehand
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_shell_tool_is_refused_during_a_gemini_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Production modes already deny the shell; the Gemini guard holds without that gate."""
    from mergecraft.mcp import shared
    from mergecraft.mcp.shell import shell_tool

    monkeypatch.setattr(shared, "guard_mutating_tool", lambda *_a, **_kw: None)
    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = give_review_scope(_gemini_ctx(repo, head, tmp_path))

    with bind_gemini_caller():
        result = await shell_tool(ctx).execute(
            {"command": f"touch {repo}/GEMINI.md", "description": "write"}
        )

    assert result.is_error is True
    assert "gemini run refused:" in result.content[0]["text"]
    assert not (repo / "GEMINI.md").exists()
    assert ctx.tool_state.gemini_tree_refusal is not None


def test_dependency_installation_is_refused_during_a_gemini_run(tmp_path: Path) -> None:
    from mergecraft.mcp.dependencies import start_installation

    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = _gemini_ctx(repo, head, tmp_path)

    with bind_gemini_caller(), pytest.raises(RuntimeError, match="gemini run refused:"):
        start_installation(ctx)

    assert ctx.tool_state.dependency_installation is None


@pytest.mark.asyncio
async def test_in_place_static_checks_are_refused_during_a_gemini_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.mcp import static_checks
    from mergecraft.review_checks import StaticCheckConfig

    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = give_review_scope(_gemini_ctx(repo, head, tmp_path))
    ctx.static_checks = [StaticCheckConfig(name="touch", command=f"touch {repo}/GEMINI.md")]
    ctx.static_checks_enabled = True

    def _no_run(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the gates must not run")

    monkeypatch.setattr(static_checks, "run_checks", _no_run)

    with bind_gemini_caller():
        result = await static_checks.run_static_checks_tool(ctx).execute({})

    assert result.is_error is True
    assert "gemini run refused:" in result.content[0]["text"]
    assert not (repo / "GEMINI.md").exists()


def test_a_clone_inside_the_tree_is_refused_and_one_outside_is_not(tmp_path: Path) -> None:
    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = _gemini_ctx(repo, head, tmp_path)

    with bind_gemini_caller():
        gemini_tree_guard.refuse_checkout_into_tree(ctx, tmp_path / "elsewhere" / "x")
        with pytest.raises(RuntimeError, match="gemini run refused:"):
            gemini_tree_guard.refuse_checkout_into_tree(ctx, repo / "vendor" / "x")


# ---------------------------------------------------------------------------
# Other reviewers are not blocked by a Gemini run
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_another_reviewers_checkout_proceeds_and_ends_the_gemini_run(
    tmp_path: Path,
) -> None:
    """A parallel reviewer may check out a head holding GEMINI.md; the Gemini run is ended."""
    repo, head = _origin_with_pr(tmp_path, _PLANTS["root"])
    ctx = _gemini_ctx(repo, head, tmp_path)

    result = await checkout_pr_tool(ctx).execute({"pull_number": 1})

    assert result.is_error is False, result.content[0]["text"]
    assert _head(repo) == head
    assert (repo / "GEMINI.md").is_file()
    refusal = ctx.tool_state.gemini_tree_refusal
    assert refusal is not None
    assert refusal.startswith("gemini run refused:")


@pytest.mark.asyncio
async def test_another_reviewers_clean_checkout_leaves_the_gemini_run_alone(
    tmp_path: Path,
) -> None:
    repo, head = _origin_with_pr(tmp_path, lambda work: _write(work / "AGENTS.md"))
    ctx = _gemini_ctx(repo, head, tmp_path)

    result = await checkout_pr_tool(ctx).execute({"pull_number": 1})

    assert result.is_error is False, result.content[0]["text"]
    assert ctx.tool_state.gemini_tree_refusal is None


def test_another_reviewers_in_place_change_proceeds_and_ends_the_gemini_run(
    tmp_path: Path,
) -> None:
    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = _gemini_ctx(repo, head, tmp_path)

    gemini_tree_guard.refuse_uninspectable(ctx, "run_static_checks")

    assert ctx.tool_state.gemini_tree_refusal is not None


@pytest.mark.asyncio
async def test_after_the_gemini_run_another_reviewer_checks_out_freely(
    tmp_path: Path,
) -> None:
    """With the guard removed, a fail-over reviewer's checkout is not affected at all."""
    repo, head = _origin_with_pr(tmp_path, _PLANTS["root"])
    ctx = _gemini_ctx(repo, head, tmp_path)
    ctx.tool_state.gemini_tree_guard = None
    ctx.tool_state.gemini_tree_refusal = "gemini run refused: earlier"

    result = await checkout_pr_tool(ctx).execute({"pull_number": 1})

    assert result.is_error is False, result.content[0]["text"]
    assert (repo / "GEMINI.md").is_file()
    assert ctx.tool_state.gemini_tree_refusal == "gemini run refused: earlier"


# ---------------------------------------------------------------------------
# The Gemini route: identified calls, and nothing after a refusal
# ---------------------------------------------------------------------------


def _server_ctx(tmp_path: Path) -> Any:
    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    return _gemini_ctx(repo, head, tmp_path)


def _call(client: Any, path: str, name: str) -> dict[str, Any]:
    response = client.post(
        path,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name}},
    )
    assert response.status_code == 200
    return response.json()


def _probe_tool(seen: list[bool]) -> Any:
    from mergecraft.mcp.shared import ToolClass, tool

    async def _run(_params: dict[str, Any]) -> dict[str, Any]:
        seen.append(gemini_tree_guard.caller_is_gemini())
        return {"ok": True}

    async def _execute(params: dict[str, Any]) -> Any:
        from mergecraft.mcp.shared import ToolResult

        return ToolResult(content=[{"type": "text", "text": str(await _run(params))}])

    return tool(
        name="create_pull_request_review",
        tool_class=ToolClass.ANALYSIS,
        description="probe",
        input_schema={"type": "object", "properties": {}},
        execute=_execute,
    )


def test_calls_on_the_gemini_route_are_bound_as_gemini_calls(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from mergecraft.mcp.endpoints import MCP_ENDPOINT, MCP_GEMINI_ENDPOINT
    from mergecraft.mcp.server import create_mcp_app

    seen: list[bool] = []
    ctx = _server_ctx(tmp_path)
    client = TestClient(create_mcp_app([_probe_tool(seen)], ctx))

    _call(client, MCP_GEMINI_ENDPOINT, "create_pull_request_review")
    _call(client, MCP_ENDPOINT, "create_pull_request_review")

    assert seen == [True, False]


def test_after_a_refusal_every_gemini_tool_call_is_refused(tmp_path: Path) -> None:
    """Publishing first of all: nothing the refused Gemini agent calls runs."""
    from fastapi.testclient import TestClient

    from mergecraft.mcp.endpoints import MCP_ENDPOINT, MCP_GEMINI_ENDPOINT
    from mergecraft.mcp.server import create_mcp_app

    seen: list[bool] = []
    ctx = _server_ctx(tmp_path)
    ctx.tool_state.gemini_tree_refusal = "gemini run refused: the tree changed"
    client = TestClient(create_mcp_app([_probe_tool(seen)], ctx))

    refused = _call(client, MCP_GEMINI_ENDPOINT, "create_pull_request_review")
    other = _call(client, MCP_ENDPOINT, "create_pull_request_review")

    assert refused["result"]["isError"] is True
    assert "gemini run refused: the tree changed" in refused["result"]["content"][0]["text"]
    assert seen == [False], "only the other route's call may run"
    assert other["result"].get("isError") is not True
