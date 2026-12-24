"""Every summary of a review names the analyzers that did not finish.

The notice is information only: the verdict, the conclusion and the exit code of
the same run without an unfinished analyzer stay as they are.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from typer.testing import CliRunner

import mergecraft.main as main_mod
from mergecraft.agents.shared import AgentResult
from mergecraft.cli.app import app
from mergecraft.config.settings import RepoSettings
from mergecraft.mcp.analyzers import _store_run_state
from mergecraft.mcp.tool_state import AnalyzerRunKey, AnalyzerRunState, AnalyzerStatusRow
from mergecraft.offline_review import OfflineReviewResult
from tests.support.cli_text import compact_cli_text
from tests.support.publication import (
    RecordingReviewGitHub,
    publication_ctx,
    run_ctx_for,
    submit_verdict,
)

if TYPE_CHECKING:
    from pathlib import Path

_TOOL = "osv-scanner"
_REASON = "no egress for the advisory service"
_PATCH = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-old\n+new\n"
_ENV = {"NO_COLOR": "1", "TERM": "dumb"}
runner = CliRunner()


def _scope(name: str) -> AnalyzerRunKey:
    return AnalyzerRunKey(
        repo_root="/repo",
        changed_files=(name,),
        tier="trusted",
        shell="disabled",
        mode="auto",
        inline_budget=8,
        offline=True,
        base_ref=None,
        diff_digest=name,
    )


def _state(name: str, *rows: AnalyzerStatusRow) -> AnalyzerRunState:
    return AnalyzerRunState(
        ran=True, analyzers=list(rows), pre_merge_summary="1 ran", covered_scope=_scope(name)
    )


def _unfinished() -> AnalyzerStatusRow:
    return AnalyzerStatusRow(_TOOL, "unavailable", reason=_REASON, could_not_run=True)


# ── the Action: review body, step summary, check run ─────────────────────────


class _GitHub(RecordingReviewGitHub):
    def __init__(self) -> None:
        super().__init__()
        self.checks: dict[str, dict[str, Any]] = {}

    async def post(self, path: str, **kwargs: Any) -> Any:
        if path.endswith("/check-runs"):
            self.checks[kwargs["json"]["name"]] = kwargs["json"]
        return {"id": 1}


async def _action_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, planted: bool, status_checks: bool
) -> tuple[str, str, dict[str, dict[str, Any]], Any]:
    """Finish one approving Action run; return its body, step summary, checks and result."""
    summary = tmp_path / "summary.md"
    summary.touch()
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    github = _GitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted", pr_approve_enabled=True)
    ctx.payload.status_checks = status_checks
    ctx.payload.event.is_pr = True
    ctx.payload.event.issue_number = 7
    # The unfinished run belongs to the first of two scopes, so the later scope's
    # own summary line says nothing about it.
    ruff = AnalyzerStatusRow("ruff", "passed")
    _store_run_state(ctx, _state("one", ruff, *([_unfinished()] if planted else [])))
    _store_run_state(ctx, _state("two", ruff))
    await submit_verdict(ctx, "approve")
    run = main_mod.RunContext(
        settings=RepoSettings(),
        tool_context=ctx,
        tool_state=ctx.tool_state,
        run_ctx=run_ctx_for(ctx),
        tmpdir=ctx.tmpdir,
    )
    result = await main_mod._finalize(run, AgentResult(success=True, output="ok"))
    body = "\n".join(github.review_bodies.values())
    return body, summary.read_text(encoding="utf-8"), github.checks, result


def _analyzer_line(text: str) -> str:
    return next(line for line in text.splitlines() if line.startswith("- **Analyzers:**"))


@pytest.mark.asyncio
@pytest.mark.parametrize("status_checks", [False, True], ids=["checks-off", "checks-on"])
@pytest.mark.xfail(reason="green after W3", strict=True)
async def test_the_action_names_the_analyzer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status_checks: bool
) -> None:
    body, summary, checks, _result = await _action_review(
        tmp_path, monkeypatch, planted=True, status_checks=status_checks
    )

    assert _TOOL in _analyzer_line(body)
    assert _TOOL in _analyzer_line(summary)
    line = f"analyzers: incomplete ({_TOOL}: {_REASON})"
    naming = [name for name, check in checks.items() if line in check["output"]["summary"]]
    assert sorted(naming) == (["mergecraft", "mergecraft-approval"] if status_checks else [])
    assert len(checks) == len(naming)


@pytest.mark.asyncio
async def test_an_unfinished_analyzer_does_not_change_the_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = []
    for planted in (False, True):
        folder = tmp_path / str(planted)
        folder.mkdir()
        _body, _summary, checks, result = await _action_review(
            folder, monkeypatch, planted=planted, status_checks=True
        )
        seen.append((result.outcome, {name: row["conclusion"] for name, row in checks.items()}))

    assert seen[0] == seen[1]
    assert seen[0][1]["mergecraft-approval"] == "success"


# ── the CLI: text and JSON ───────────────────────────────────────────────────


def _cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *args: str,
    before: tuple[str, ...] = (),
    planted: bool = True,
    success: bool = True,
    stub_analyzers: bool = True,
) -> Any:
    """Run ``mergecraft review`` on a patch with the analyzers and the agent stubbed."""
    patch = tmp_path / "change.patch"
    patch.write_text(_PATCH, encoding="utf-8")

    async def analyze(**_kwargs: Any) -> AnalyzerRunState:
        return _state("one", AnalyzerStatusRow("ruff", "passed"), *([_unfinished()] * planted))

    async def review(**_kwargs: Any) -> OfflineReviewResult:
        return OfflineReviewResult(
            success=success,
            output="the review text",
            error=None if success else "agent stopped",
            structured_output='{"findings": []}',
        )

    if stub_analyzers:
        monkeypatch.setattr("mergecraft.review.offline_stages.run_offline_analyze", analyze)
    monkeypatch.setattr("mergecraft.offline_review.run_offline_agent_review", review)
    monkeypatch.setattr("mergecraft.offline_review.resolve_model", lambda **_: "test-model")
    command = [*before, "review", "--diff", str(patch), "--cwd", str(tmp_path), *args]
    return runner.invoke(app, command, env=_ENV)


def _said(result: Any) -> str:
    return compact_cli_text(result.stdout + result.stderr)


@pytest.mark.parametrize("success", [True, False], ids=["finished", "failed"])
@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_cli_text_names_the_analyzer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, success: bool
) -> None:
    result = _cli(tmp_path, monkeypatch, success=success)

    assert "the review text" in _said(result)
    assert f"analyzers: incomplete ({_TOOL}: {_REASON})" in _said(result)


def test_the_exit_code_is_the_same_with_an_unfinished_analyzer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean = _cli(tmp_path, monkeypatch, planted=False)
    planted = _cli(tmp_path, monkeypatch)

    assert "analyzers: incomplete" not in _said(clean)
    assert (clean.exit_code, planted.exit_code) == (0, 0)


@pytest.mark.parametrize("planted", [True, False])
@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_cli_json_lists_the_analyzer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, planted: bool
) -> None:
    result = _cli(tmp_path, monkeypatch, before=("--format", "json"), planted=planted)

    payload = json.loads(result.stdout)
    listed = [{"id": _TOOL, "reason": _REASON}] if planted else []
    assert payload.get("unfinished_analyzers") == listed
    assert payload["schema_version"] == "1.2.0"


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_a_findings_file_keeps_its_shape_and_the_terminal_names_the_analyzer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "findings.json"

    result = _cli(tmp_path, monkeypatch, "--json", str(target))

    assert json.loads(target.read_text(encoding="utf-8")) == {"findings": []}
    assert f"analyzers: incomplete ({_TOOL}: {_REASON})" in _said(result)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_an_incomplete_report_lists_the_analyzer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "findings.json"

    _cli(tmp_path, monkeypatch, "--json", str(target), success=False)

    report = json.loads(target.read_text(encoding="utf-8"))
    assert report["completion_status"] == "incomplete"
    assert report.get("unfinished_analyzers") == [{"id": _TOOL, "reason": _REASON}]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_an_analyzer_stage_that_fails_as_a_whole_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(**_kwargs: Any) -> AnalyzerRunState:
        raise RuntimeError("worker pool stopped")

    monkeypatch.setattr("mergecraft.review.offline_stages.run_analyzer_pipeline", fail)

    result = _cli(tmp_path, monkeypatch, before=("--format", "json"), stub_analyzers=False)

    listed = json.loads(result.stdout).get("unfinished_analyzers")
    assert listed == [{"id": "catalog", "reason": "worker pool stopped"}]
