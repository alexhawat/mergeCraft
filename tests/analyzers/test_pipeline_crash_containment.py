"""One analyzer's crash is reported, never allowed to abort the whole pipeline.

*The reproduction this file carries:* an adapter that raised an unexpected
exception (``TypeError`` from a parser) propagated out of
``run_analyzer_pipeline``, so no analyzer's rows or findings were returned.

The contract: the crashing analyzer becomes a ``tool-error`` row naming the
exception type, the other analyzers still report, and a run with a tool error is
never ``clean`` — it is ``incomplete``.

Module: tests.analyzers.test_pipeline_crash_containment
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from mergecraft.analyzers.finding import make_finding

_DIFF = (
    "diff --git a/src/app.py b/src/app.py\n"
    "--- a/src/app.py\n"
    "+++ b/src/app.py\n"
    "@@ -1,2 +1,6 @@\n"
    " keep\n"
    "+one\n"
    "+two\n"
    "+three\n"
    "+four\n"
    " tail\n"
)

_CRASH_TYPES = (TypeError, AttributeError, IndexError, RuntimeError)


def _finding(tool: str = "bandit") -> Any:
    return make_finding(
        tool=tool,
        rule_id="B101",
        category="Security & Privacy",
        severity="Major",
        confidence="likely",
        message="assert used",
        path="src/app.py",
        start_line=2,
        end_line=2,
        source="analyzer",
    )


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    crash_tool: str = "ruff",
    crash_type: type[BaseException] = TypeError,
    crash_message: str = "boom from parser",
    findings_by_tool: dict[str, int] | None = None,
) -> Any:
    from mergecraft.analyzers import adapters, pipeline
    from mergecraft.analyzers.registry import get_manifest

    counts = findings_by_tool or {}
    tool_ids = ("ruff", "bandit", "vulture")
    monkeypatch.setattr(
        pipeline, "detect_enabled", lambda **_: [get_manifest(tool) for tool in tool_ids]
    )

    def run_adapter(**kwargs: Any) -> adapters.AdapterRunResult:
        tool = str(kwargs["tool_id"])
        if tool == crash_tool:
            raise crash_type(crash_message)
        return adapters.AdapterRunResult(findings=[_finding(tool)] * counts.get(tool, 0))

    monkeypatch.setattr(adapters, "run_adapter", run_adapter)
    return pipeline.run_analyzer_pipeline(
        repo_root=tmp_path,
        changed_files=["src/app.py"],
        tier="trusted",
        diff_text=_DIFF,
        shell="restricted",
    )


def _run_or_fail(**kwargs: Any) -> Any:
    try:
        return _run(**kwargs)
    except BaseException as exc:  # the defect: one parser error aborted every analyzer
        pytest.fail(f"one crashing analyzer aborted the pipeline: {exc!r}")


@pytest.mark.parametrize("crash_type", _CRASH_TYPES, ids=lambda t: t.__name__)
def test_one_crash_does_not_abort_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, crash_type: type[BaseException]
) -> None:
    state = _run_or_fail(tmp_path=tmp_path, monkeypatch=monkeypatch, crash_type=crash_type)

    assert {row.id for row in state.analyzers} == {"ruff", "bandit", "vulture"}
    assert state.ran is True


@pytest.mark.parametrize("crash_type", _CRASH_TYPES, ids=lambda t: t.__name__)
def test_crash_row_is_tool_error_naming_the_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, crash_type: type[BaseException]
) -> None:
    state = _run_or_fail(tmp_path=tmp_path, monkeypatch=monkeypatch, crash_type=crash_type)

    row = next(row for row in state.analyzers if row.id == "ruff")
    assert row.status == "tool-error", row
    assert crash_type.__name__ in (row.reason or ""), row.reason
    assert "tool errors" in (state.pre_merge_summary or "")


def test_other_analyzers_findings_survive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = _run_or_fail(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        findings_by_tool={"bandit": 1},
    )

    assert state.findings, "the surviving analyzer's finding must still be reported"
    assert state.findings[0]["tool"] == "bandit"


def test_crash_with_no_findings_is_not_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.analyzers.pipeline import catalog_scan_status

    state = _run_or_fail(tmp_path=tmp_path, monkeypatch=monkeypatch)

    status = str(catalog_scan_status(state))
    assert status != "clean", "a run with a crashing analyzer is not a clean scan"
    assert status == "incomplete"


@pytest.mark.asyncio
async def test_tool_payload_reports_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same run through the MCP tool reports ``incomplete``, not ``clean``."""
    from mergecraft.analyzers import adapters, pipeline
    from mergecraft.analyzers.registry import get_manifest
    from mergecraft.mcp.analyzers import run_analyzers_tool
    from tests.support.tool_context import make_tool_context

    ctx = make_tool_context(tmp_path, trust_tier="trusted", analyzers_settings_enabled=True)
    monkeypatch.setattr(
        pipeline,
        "detect_enabled",
        lambda **_: [get_manifest(tool) for tool in ("ruff", "bandit")],
    )

    def run_adapter(**kwargs: Any) -> adapters.AdapterRunResult:
        if kwargs["tool_id"] == "ruff":
            raise TypeError("boom from parser")
        return adapters.AdapterRunResult(findings=[])

    monkeypatch.setattr(adapters, "run_adapter", run_adapter)

    try:
        result = await run_analyzers_tool(ctx).execute({"changed_files": ["src/app.py"]})
    except BaseException as exc:
        pytest.fail(f"one crashing analyzer aborted the tool: {exc!r}")
    text = str(result.content[0]["text"])
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        pytest.fail(f"one crashing analyzer aborted the tool: {text[:300]}")

    assert "catalogScanStatus" in payload, payload
    assert payload["catalogScanStatus"] == "incomplete"
    rows = {row["id"]: row["status"] for row in payload["analyzers"]}
    assert rows["ruff"] == "tool-error"


# The credential shapes are assembled at runtime so the committed source carries no
# literal a secret scanner reads as live. The assertion is on the assembled value.
_URL_PASSWORD = "not-a-" + "secret"
_URL_TOKEN = "ghp" + "_" + "a" * 36


def _url_with_userinfo(user: str, credential: str, host: str) -> str:
    """Build ``scheme://user:credential@host/path`` from parts."""
    return "https" + "://" + user + ":" + credential + "@" + host + "/path"


@pytest.mark.parametrize(
    ("message", "credential"),
    [
        (
            "failed: " + _url_with_userinfo("user", _URL_PASSWORD, "internal.example"),
            _URL_PASSWORD,
        ),
        (
            "GET " + _url_with_userinfo("token", _URL_TOKEN, "github.com") + " failed",
            _URL_TOKEN,
        ),
    ],
    ids=["url-userinfo-password", "url-userinfo-token"],
)
def test_crash_reason_drops_url_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, message: str, credential: str
) -> None:
    """A credential embedded in a URL never reaches the row, the log or the span."""
    state = _run_or_fail(tmp_path=tmp_path, monkeypatch=monkeypatch, crash_message=message)

    reason = next(row for row in state.analyzers if row.id == "ruff").reason or ""
    assert credential not in reason
    assert "analyzer crashed" in reason


def test_crash_reason_is_bounded_and_single_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The published reason is the exception's first line, capped at 200 characters."""
    state = _run_or_fail(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        crash_message="y" * 500 + "\nsecond line must not be published",
    )

    reason = next(row for row in state.analyzers if row.id == "ruff").reason or ""
    assert "\n" not in reason
    assert "second line" not in reason
    assert len(reason) <= len("analyzer crashed: TypeError: ") + 200


def test_crash_reason_is_redacted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A secret-shaped value in the exception text never reaches the run evidence."""
    planted = "AKIAIOSFODNN7EXAMPLE"
    state = _run_or_fail(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        crash_message=f"parser failed on credential {planted}",
    )

    row = next(row for row in state.analyzers if row.id == "ruff")
    assert planted not in (row.reason or ""), "the exception text must be redacted"
    assert "analyzer crashed" in (row.reason or "")


def test_cancellation_still_propagates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard: cancellation is not an analyzer crash and is never swallowed."""
    with pytest.raises(asyncio.CancelledError):
        _run(tmp_path=tmp_path, monkeypatch=monkeypatch, crash_type=asyncio.CancelledError)


def test_oserror_still_maps_to_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard: the existing unavailable mapping is unchanged."""
    state = _run(tmp_path=tmp_path, monkeypatch=monkeypatch, crash_type=OSError)

    row = next(row for row in state.analyzers if row.id == "ruff")
    assert row.status == "unavailable"
    assert "boom from parser" in (row.reason or "")


def test_tool_error_with_findings_is_findings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guard: findings still win over a tool error in the catalog status."""
    from mergecraft.analyzers import adapters, pipeline
    from mergecraft.analyzers.registry import get_manifest

    monkeypatch.setattr(
        pipeline,
        "detect_enabled",
        lambda **_: [get_manifest(tool) for tool in ("bandit", "vulture")],
    )

    def run_adapter(**kwargs: Any) -> adapters.AdapterRunResult:
        if kwargs["tool_id"] == "bandit":
            return adapters.AdapterRunResult(
                findings=[_finding("bandit")],
                skipped=True,
                tool_error=True,
                skip_reason="tool-error bandit: analyzer exited 2",
            )
        return adapters.AdapterRunResult(findings=[])

    monkeypatch.setattr(adapters, "run_adapter", run_adapter)
    state = pipeline.run_analyzer_pipeline(
        repo_root=tmp_path,
        changed_files=["src/app.py"],
        tier="trusted",
        diff_text=_DIFF,
        shell="restricted",
    )

    assert str(pipeline.catalog_scan_status(state)) == "findings"
