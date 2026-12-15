"""Unparsable analyzer output at exit 0 makes the scan incomplete.

Any exception from a parser on non-empty output at exit 0 is a tool error: the
adapter returns ``tool_error=True`` with a generic reason (no raw output) and
the pipeline row is ``tool-error``, so ``catalog_scan_status`` is ``incomplete``.
Empty output keeps its per-analyzer rule, a parsed clean scan is ``clean`` and a
non-zero exit keeps ``nonzero_exit_result``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.analyzers import adapters, pipeline
from mergecraft.analyzers.adapters import AdapterRunResult, run_adapter
from mergecraft.analyzers.registry import get_manifest
from mergecraft.analyzers.resolve import AnalyzerPlan
from mergecraft.analyzers.run import AnalyzerOutcome

if TYPE_CHECKING:
    from pathlib import Path

_TOOL_ID = "ruff"
_RAW_OUTPUT = "not valid json {"
_DIFF = (
    "diff --git a/src/app.py b/src/app.py\n"
    "--- a/src/app.py\n"
    "+++ b/src/app.py\n"
    "@@ -1,2 +1,3 @@\n"
    " keep\n"
    "+added\n"
    " keep\n"
)


def _stub_adapter_chain(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    output_text: str,
    exit_code: int = 0,
    parser_error: type[BaseException] | None = None,
) -> AdapterRunResult:
    from mergecraft.analyzers import adapters as adapters_mod

    plan = AnalyzerPlan(manifest_id=_TOOL_ID, mode="repo-native", argv=("ruff",))
    out_path = tmp_path / f"{_TOOL_ID}.out"
    out_path.write_text(output_text, encoding="utf-8")

    class _SandboxDecision:
        can_run = True
        skip_reason = None
        context = None

    if parser_error is not None:

        def _raise(*_args: Any, **_kwargs: Any) -> Any:
            raise parser_error("boom from parser")

        monkeypatch.setattr(adapters_mod, "parse_output_file", _raise)

    monkeypatch.setattr(adapters_mod, "get_manifest", get_manifest)
    monkeypatch.setattr(
        adapters_mod,
        "filter_changed_files_for_manifest",
        lambda _manifest, changed_files: list(changed_files),
    )
    monkeypatch.setattr(adapters_mod, "resolve_analyzer", lambda **_kwargs: plan)
    monkeypatch.setattr(adapters_mod, "provision_managed_argv", lambda p, **_kwargs: p)
    monkeypatch.setattr(adapters_mod, "plan_sandbox", lambda **_kwargs: _SandboxDecision())
    monkeypatch.setattr(adapters_mod, "finalize_plan", lambda p, **_kwargs: p)
    monkeypatch.setattr(
        adapters_mod,
        "run_plan",
        lambda _plan, **_kwargs: AnalyzerOutcome(
            name=_TOOL_ID,
            command="ruff",
            status="passed",
            output=output_text,
            exit_code=exit_code,
            output_path=str(out_path),
        ),
    )
    try:
        return run_adapter(
            tool_id=_TOOL_ID,
            repo_root=tmp_path,
            changed_files=["src/app.py"],
            tier="trusted",
        )
    except Exception as exc:
        pytest.fail(f"unparsable output escaped as {type(exc).__name__}: {exc}")


def _pipeline_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    result: AdapterRunResult,
) -> Any:
    monkeypatch.setattr(
        pipeline,
        "detect_enabled",
        lambda **_kwargs: [get_manifest(_TOOL_ID), get_manifest("bandit")],
    )

    def _adapter(**kwargs: Any) -> AdapterRunResult:
        if kwargs["tool_id"] == _TOOL_ID:
            return result
        return AdapterRunResult(findings=[])

    monkeypatch.setattr(adapters, "run_adapter", _adapter)
    return pipeline.run_analyzer_pipeline(
        repo_root=tmp_path,
        changed_files=["src/app.py"],
        tier="trusted",
        diff_text=_DIFF,
        shell="restricted",
    )


@pytest.mark.parametrize("exc_type", [KeyError, ValueError], ids=["keyerror", "valueerror"])
def test_value_and_key_errors_are_already_tool_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc_type: type[BaseException]
) -> None:
    result = _stub_adapter_chain(
        monkeypatch, tmp_path, output_text=_RAW_OUTPUT, parser_error=exc_type
    )

    assert result.skipped is True
    assert result.tool_error is True
    reason = result.skip_reason or ""
    assert "failed to parse analyzer output" in reason
    assert _RAW_OUTPUT not in reason


@pytest.mark.xfail(reason="green after W6", strict=True)
def test_type_error_on_non_empty_output_is_a_tool_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _stub_adapter_chain(
        monkeypatch, tmp_path, output_text=_RAW_OUTPUT, parser_error=TypeError
    )

    assert result.skipped is True
    assert result.tool_error is True
    reason = result.skip_reason or ""
    assert "failed to parse analyzer output" in reason
    assert _RAW_OUTPUT not in reason


@pytest.mark.parametrize(
    "exc_type",
    [
        KeyError,
        ValueError,
        pytest.param(TypeError, marks=pytest.mark.xfail(reason="green after W6", strict=True)),
    ],
)
def test_unparsable_output_row_is_tool_error_and_scan_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc_type: type[BaseException]
) -> None:
    result = _stub_adapter_chain(
        monkeypatch, tmp_path, output_text=_RAW_OUTPUT, parser_error=exc_type
    )

    state = _pipeline_state(tmp_path, monkeypatch, result)

    row = next(row for row in state.analyzers if row.id == _TOOL_ID)
    assert row.status == "tool-error"
    assert _RAW_OUTPUT not in (row.reason or "")
    assert str(pipeline.catalog_scan_status(state)) == "incomplete"


@pytest.mark.parametrize(
    "tool_id",
    [
        "bandit",
        "buf",
        "cargo-deny",
        "checkmake",
        "clippy",
        "luacheck",
        "mypy",
        "trufflehog",
        "tsc",
        "vulture",
        "yamllint",
    ],
)
def test_empty_output_keeps_each_analyzers_clean_rule(tmp_path: Path, tool_id: str) -> None:
    from mergecraft.analyzers.parsers import parse_output

    manifest = get_manifest(tool_id)

    assert parse_output("", manifest=manifest, repo_root=tmp_path) == []


def test_empty_output_for_other_analyzers_stays_a_did_not_run_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _stub_adapter_chain(monkeypatch, tmp_path, output_text="")

    assert result.skipped is True
    assert result.tool_error is False
    assert "did not run" in (result.skip_reason or "")


def test_a_parsed_clean_scan_is_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _stub_adapter_chain(monkeypatch, tmp_path, output_text="[]")

    assert result.skipped is False
    assert result.findings == []
    state = _pipeline_state(tmp_path, monkeypatch, result)
    assert str(pipeline.catalog_scan_status(state)) == "clean"


def test_nonzero_exit_keeps_nonzero_exit_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _stub_adapter_chain(
        monkeypatch, tmp_path, output_text=_RAW_OUTPUT, exit_code=2, parser_error=None
    )

    assert result.skipped is True
    assert result.tool_error is True
    reason = result.skip_reason or ""
    assert "analyzer exited 2" in reason
    assert "failed to parse" not in reason
