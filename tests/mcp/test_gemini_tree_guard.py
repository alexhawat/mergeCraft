"""During a Gemini run, mergeCraft's own tools do not bring the CLI's context files into its tree.

The run starts on a tree without ``GEMINI.md`` (the base branch, say) and the
Gemini reviewer then calls ``checkout_pr`` (with the Gemini caller header, so the
call is bound as a Gemini call). The checkout checks the target commit's tree with the
Gemini context-file rule before switching to it and is refused when the rule
trips; the refusal sticks on the tool state, so the Gemini run ends refused and
every further Gemini tool call is refused. Tools whose effect on the tree
cannot be checked beforehand are refused for the Gemini caller. Another
reviewer on the same tree is never blocked: its operation proceeds and ends
the Gemini run instead. Outside a Gemini run nothing changes.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Any, Literal

import pytest
from tests.mcp.test_checkout import _ctx_for, _git, _StubGitHub
from tests.support.tool_context import give_review_scope

from mergecraft.mcp import gemini_tree_guard
from mergecraft.mcp.checkout import checkout_pr_tool
from mergecraft.mcp.gemini_tree_guard import bind_gemini_caller, enter_gemini_run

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
    enter_gemini_run(ctx.tool_state, repo)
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
    # The command did not run and the tree is unchanged: an ordinary tool
    # error, the Gemini run goes on.
    assert ctx.tool_state.gemini_tree_refusal is None


def test_dependency_installation_is_refused_during_a_gemini_run(tmp_path: Path) -> None:
    from mergecraft.mcp.dependencies import start_installation

    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = _gemini_ctx(repo, head, tmp_path)

    with bind_gemini_caller(), pytest.raises(RuntimeError, match="gemini run refused:"):
        start_installation(ctx)

    assert ctx.tool_state.dependency_installation is None
    assert ctx.tool_state.gemini_tree_refusal is None


@pytest.mark.asyncio
async def test_awaiting_an_install_that_never_started_is_refused_too(tmp_path: Path) -> None:
    from mergecraft.mcp import shared
    from mergecraft.mcp.dependencies import await_dependency_installation_tool

    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = give_review_scope(_gemini_ctx(repo, head, tmp_path))
    real_guard = shared.guard_mutating_tool
    shared.guard_mutating_tool = lambda *_a, **_kw: None  # type: ignore[assignment]
    try:
        with bind_gemini_caller():
            result = await await_dependency_installation_tool(ctx).execute({})
    finally:
        shared.guard_mutating_tool = real_guard  # type: ignore[assignment]

    assert result.is_error is True
    assert "gemini run refused:" in result.content[0]["text"]
    assert ctx.tool_state.dependency_installation is None
    assert ctx.tool_state.gemini_tree_refusal is None


def _static_ctx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: Literal["trusted", "untrusted"]
) -> Any:
    from mergecraft.mcp import static_checks
    from mergecraft.review_checks import StaticCheckConfig

    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = give_review_scope(_gemini_ctx(repo, head, tmp_path))
    ctx.trust_tier = tier
    ctx.static_checks = [StaticCheckConfig(name="lint", command="true")]
    ctx.static_checks_enabled = True
    seen: list[str] = []

    async def _isolated(_ctx: Any, *, checks: Any, root: Any) -> Any:
        seen.append("isolated")
        return [], [], "withheld in this test"

    def _in_place(*_args: Any, **_kwargs: Any) -> Any:
        seen.append("in-place")
        return []

    monkeypatch.setattr(static_checks, "_run_untrusted_checks", _isolated)
    monkeypatch.setattr(static_checks, "run_checks", _in_place)
    return ctx, seen


@pytest.mark.asyncio
async def test_the_gemini_callers_gates_run_in_the_isolated_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Trusted gates would run in place; the Gemini reviewer's use the copy-on-write view."""
    from mergecraft.mcp import static_checks

    ctx, seen = _static_ctx(tmp_path, monkeypatch, "trusted")

    with bind_gemini_caller():
        result = await static_checks.run_static_checks_tool(ctx).execute({})

    assert result.is_error is False, result.content[0]["text"]
    assert seen == ["isolated"]
    assert ctx.tool_state.gemini_tree_refusal is None


@pytest.mark.asyncio
async def test_a_peers_gates_run_unchanged_and_in_place_end_the_gemini_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Gemini run never changes what another reviewer's tools do."""
    from mergecraft.mcp import static_checks

    ctx, seen = _static_ctx(tmp_path, monkeypatch, "trusted")

    result = await static_checks.run_static_checks_tool(ctx).execute({})

    assert result.is_error is False, result.content[0]["text"]
    assert seen == ["in-place"]
    assert ctx.tool_state.gemini_tree_refusal is not None


@pytest.mark.asyncio
async def test_a_peers_isolated_gates_leave_the_gemini_run_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.mcp import static_checks

    ctx, seen = _static_ctx(tmp_path, monkeypatch, "untrusted")

    result = await static_checks.run_static_checks_tool(ctx).execute({})

    assert result.is_error is False, result.content[0]["text"]
    assert seen == ["isolated"]
    assert ctx.tool_state.gemini_tree_refusal is None


def test_a_clone_inside_the_tree_is_refused_and_one_outside_is_not(tmp_path: Path) -> None:
    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = _gemini_ctx(repo, head, tmp_path)

    with bind_gemini_caller():
        gemini_tree_guard.refuse_checkout_into_tree(ctx, tmp_path / "elsewhere" / "x")
        with pytest.raises(RuntimeError, match="gemini run refused:"):
            gemini_tree_guard.refuse_checkout_into_tree(ctx, repo / "vendor" / "x")
    assert ctx.tool_state.gemini_tree_refusal is None

    gemini_tree_guard.refuse_checkout_into_tree(ctx, repo / "vendor" / "x")
    assert ctx.tool_state.gemini_tree_refusal is not None, "another caller's clone ends the run"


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

    gemini_tree_guard.refuse_uninspectable(ctx, "the shell tool")

    assert ctx.tool_state.gemini_tree_refusal is not None


@pytest.mark.asyncio
async def test_after_the_gemini_run_another_reviewer_checks_out_freely(
    tmp_path: Path,
) -> None:
    """With the guard removed, a fail-over reviewer's checkout is not affected at all."""
    repo, head = _origin_with_pr(tmp_path, _PLANTS["root"])
    ctx = _gemini_ctx(repo, head, tmp_path)
    ctx.tool_state.gemini_tree_guards.clear()
    ctx.tool_state.gemini_tree_refusal = "gemini run refused: earlier"

    result = await checkout_pr_tool(ctx).execute({"pull_number": 1})

    assert result.is_error is False, result.content[0]["text"]
    assert (repo / "GEMINI.md").is_file()
    assert ctx.tool_state.gemini_tree_refusal == "gemini run refused: earlier"


# ---------------------------------------------------------------------------
# Further guard paths
# ---------------------------------------------------------------------------


def test_a_gemini_call_with_no_run_in_progress_is_checked_against_the_checkout(
    tmp_path: Path,
) -> None:
    """A marked call never passes unchecked, even when no guard is registered."""
    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = _ctx_for(repo, _StubGitHub(head_sha=head, reviews=[]), tmp_path, mode="Review")
    assert ctx.tool_state.gemini_tree_guards == {}

    with bind_gemini_caller(), pytest.raises(RuntimeError, match="gemini run refused:"):
        gemini_tree_guard.refuse_uninspectable(ctx, "the shell tool")

    # Another caller with no Gemini run in progress is not concerned.
    gemini_tree_guard.refuse_uninspectable(ctx, "the shell tool")
    assert ctx.tool_state.gemini_tree_refusal is None


@pytest.mark.asyncio
async def test_checkout_repo_into_the_tree_is_refused_for_the_gemini_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.mcp import xrepo
    from mergecraft.types import XrepoConfig

    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = _gemini_ctx(repo, head, tmp_path)
    # The run's temp dir inside the checkout puts the clone in the tree.
    ctx.tmpdir = str(repo / "tmp")
    ctx.xrepo = XrepoConfig(mode="explicit", read=["demo2"], write=[])

    async def _no_repo(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the clone must not start")

    monkeypatch.setattr(type(ctx.scm), "get_repo", _no_repo, raising=False)

    with bind_gemini_caller():
        result = await xrepo.checkout_repo_tool(ctx).execute({"repo": "demo2"})

    assert result.is_error is True
    assert "gemini run refused:" in result.content[0]["text"]
    assert not (repo / "tmp" / "xrepo" / "demo2").exists()
    assert ctx.tool_state.gemini_tree_refusal is None


def _analyzer_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    tier: Literal["trusted", "untrusted"],
    gemini_caller: bool,
) -> tuple[Any, dict[str, Any]]:
    """Run ``run_analyzers`` with the pipeline replaced; return what the pipeline saw."""
    import asyncio
    import contextlib

    from mergecraft.analyzers import pipeline, resolve
    from mergecraft.mcp.analyzers import run_analyzers_tool

    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = give_review_scope(_gemini_ctx(repo, head, tmp_path))
    ctx.trust_tier = tier
    seen: dict[str, Any] = {}

    def _pipeline(**kwargs: Any) -> Any:
        seen["tier"] = kwargs["tier"]
        seen["withheld"] = resolve._REPO_TOOLS_WITHHELD.get()
        seen["in_place_operations"] = ctx.tool_state.in_place_operations
        raise RuntimeError("pipeline replaced in this test")

    monkeypatch.setattr(pipeline, "run_analyzer_pipeline", _pipeline)

    async def _call() -> Any:
        return await run_analyzers_tool(ctx).execute({"changed_files": ["change.py"]})

    with bind_gemini_caller() if gemini_caller else contextlib.nullcontext():
        asyncio.run(_call())
    return ctx, seen


def test_a_peers_analyzers_run_as_without_a_gemini_run_and_end_it_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, seen = _analyzer_call(tmp_path, monkeypatch, tier="trusted", gemini_caller=False)

    assert seen == {"tier": "trusted", "withheld": None, "in_place_operations": 1}
    assert ctx.tool_state.gemini_tree_refusal is not None


def test_a_peers_read_only_analyzers_leave_the_gemini_run_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, seen = _analyzer_call(tmp_path, monkeypatch, tier="untrusted", gemini_caller=False)

    assert seen == {"tier": "untrusted", "withheld": None, "in_place_operations": 0}
    assert ctx.tool_state.gemini_tree_refusal is None


def test_the_gemini_callers_analyzers_run_read_only_with_a_truthful_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.mcp.gemini_tree_guard import GEMINI_READ_ONLY_REASON

    ctx, seen = _analyzer_call(tmp_path, monkeypatch, tier="trusted", gemini_caller=True)

    assert seen == {
        "tier": "untrusted",
        "withheld": GEMINI_READ_ONLY_REASON,
        "in_place_operations": 0,
    }
    assert ctx.tool_state.gemini_tree_refusal is None


def _repo_with_type_checker(tmp_path: Path) -> Path:
    import stat

    repo = tmp_path / "typed"
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / "mypy.ini").write_text("[mypy]\n", encoding="utf-8")
    tool = repo / ".venv" / "bin" / "mypy"
    tool.write_text("#!/bin/sh\necho mypy 1.0\n", encoding="utf-8")
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    return repo


def test_a_withheld_repository_tool_reads_truthfully_and_peers_resolve_unchanged(
    tmp_path: Path,
) -> None:
    """Same inputs: repo-native without the Gemini read-only scope, a truthful skip with it."""
    from mergecraft.analyzers.registry import get_manifest
    from mergecraft.analyzers.resolve import resolve_analyzer, withhold_repo_tools
    from mergecraft.mcp.gemini_tree_guard import GEMINI_READ_ONLY_REASON

    repo = _repo_with_type_checker(tmp_path)
    manifest = get_manifest("mypy")
    kwargs: dict[str, Any] = {
        "manifest": manifest,
        "repo_root": repo,
        "repo_has_tool": True,
        "repo_tool_path": str(repo / ".venv" / "bin" / "mypy"),
        "tier": "trusted",
    }

    peer = resolve_analyzer(**kwargs)
    no_gemini = resolve_analyzer(**kwargs)
    with withhold_repo_tools(GEMINI_READ_ONLY_REASON):
        gemini = resolve_analyzer(**{**kwargs, "tier": "untrusted"})

    assert peer == no_gemini
    assert peer.mode == "repo-native"
    assert gemini.mode == "skip"
    assert gemini.reason is not None
    assert GEMINI_READ_ONLY_REASON in gemini.reason
    assert "not installed" not in gemini.reason


# ---------------------------------------------------------------------------
# A Gemini review runs to its verdict on a clean repository
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["trusted", "untrusted"])
async def test_a_gemini_review_flow_on_a_clean_repository_records_nothing_sticky(
    tier: Literal["trusted", "untrusted"], tmp_path: Path
) -> None:
    """checkout_pr, run_analyzers, read-only git and the verdict, as the Review mode asks."""
    from mergecraft.mcp.analyzers import run_analyzers_tool
    from mergecraft.mcp.git import git_tool
    from mergecraft.mcp.verdict import submit_review_verdict_tool

    repo, head = _origin_with_pr(tmp_path, lambda work: _write(work / "src" / "app.py", "x = 2\n"))
    ctx = _ctx_for(
        repo, _StubGitHub(head_sha=head, reviews=[]), tmp_path, mode="Review", trust_tier=tier
    )
    enter_gemini_run(ctx.tool_state, repo)
    with bind_gemini_caller():
        checkout = await checkout_pr_tool(ctx).execute({"pull_number": 1})
        analyzers = await run_analyzers_tool(ctx).execute({"changed_files": ["change.py"]})
        log = await git_tool(ctx).execute({"command": "log", "args": ["--oneline", "-1"]})
        verdict = await submit_review_verdict_tool(ctx).execute(
            {
                "verdict": "request_changes",
                "summary": "One finding.",
                "findings": [
                    {
                        "path": "src/app.py",
                        "line": 1,
                        "severity": "Major",
                        "body": "Probe finding to record a verdict.",
                    }
                ],
            }
        )

    for name, result in (("checkout_pr", checkout), ("run_analyzers", analyzers), ("git", log)):
        assert result.is_error is False, (name, result.content[0]["text"])
    assert "gemini run refused" not in verdict.content[0]["text"]
    assert ctx.tool_state.terminal_submission is not None, verdict.content[0]["text"]
    assert ctx.tool_state.gemini_tree_refusal is None
