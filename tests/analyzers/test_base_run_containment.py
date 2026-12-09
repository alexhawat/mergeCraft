"""One analyzer's failure while the base is analysed costs only that analyzer.

The reproductions this file carries:

* with ``baseComparison: full`` and a diff large enough for the base run, an
  analyzer whose output parser raised ``TypeError`` (or any exception outside
  ``KeyError``, ``OSError`` and ``ValueError``) at the base revision aborted the
  whole analyzer pipeline: no analyzer finding of the head run was reported;
* an analyzer whose head output could not be parsed read as ``clean``.

The contract: any ``Exception`` from one analyzer's base run is contained to that
analyzer. Its head findings are all reported (it gets no suppression), the other
analyzers keep theirs, and the run state records
``base comparison incomplete: <analyzer id> (<exception type>)``. ``BaseException``
still propagates. Output that cannot be parsed is a ``tool-error`` row and makes
the catalogue ``incomplete``, never ``clean``.
"""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.analyzers.finding import make_finding

if TYPE_CHECKING:
    from pathlib import Path

_ADDED_LINES = 20
_CRASH_TOOL = "bandit"
_HEALTHY_TOOL = "ruff"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=test@example.invalid", "-c", "user.name=Test", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _repo(tmp_path: Path) -> tuple[Path, str, str]:
    """A git repository whose head adds twenty lines to ``src/app.py``."""
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    _git(root, "init", "-q")
    (root / "src" / "app.py").write_text("keep = 1\n", encoding="utf-8")
    (root / "src" / "old.py").write_text("import os\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    base = _git(root, "rev-parse", "HEAD")
    body = "".join(f"value_{n} = {n}\n" for n in range(_ADDED_LINES))
    (root / "src" / "app.py").write_text(f"keep = 1\n{body}", encoding="utf-8")
    _git(root, "commit", "-qam", "head")
    return root, base, _git(root, "diff", base, "HEAD")


def _finding(tool: str, *, path: str = "src/app.py", line: int = 2, rule: str = "") -> Any:
    return make_finding(
        tool=tool,
        rule_id=rule or f"{tool}-rule",
        category="Security & Privacy",
        severity="Major",
        confidence="likely",
        message=f"{tool} finding",
        path=path,
        start_line=line,
        end_line=line,
        source="analyzer",
    )


def _crash(exc_type: type[BaseException]) -> BaseException:
    if exc_type is json.JSONDecodeError:
        return json.JSONDecodeError("Expecting value", "not json", 0)
    return exc_type("boom from parser at base")


def _run_pipeline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    base_crash: type[BaseException],
) -> Any:
    from mergecraft.analyzers import adapters, pipeline
    from mergecraft.analyzers.registry import get_manifest
    from mergecraft.config.settings import AnalyzersSettings

    root, base, diff = _repo(tmp_path)
    monkeypatch.setattr(
        pipeline,
        "detect_enabled",
        lambda **_: [get_manifest(tool) for tool in (_HEALTHY_TOOL, _CRASH_TOOL)],
    )

    def run_adapter(**kwargs: Any) -> adapters.AdapterRunResult:
        tool = str(kwargs["tool_id"])
        at_head = str(kwargs["repo_root"]) == str(root)
        if at_head:
            return adapters.AdapterRunResult(findings=[_finding(tool)])
        if tool == _CRASH_TOOL:
            raise _crash(base_crash)
        return adapters.AdapterRunResult(findings=[])

    monkeypatch.setattr(adapters, "run_adapter", run_adapter)
    return pipeline.run_analyzer_pipeline(
        repo_root=root,
        changed_files=["src/app.py"],
        tier="trusted",
        diff_text=diff,
        base_ref=base,
        shell="restricted",
        analyzers_settings=AnalyzersSettings(baseComparison="full"),
    )


@pytest.mark.xfail(reason="green after W4", strict=True)
@pytest.mark.parametrize(
    "crash_type",
    [TypeError, AttributeError, RuntimeError, json.JSONDecodeError],
    ids=lambda t: t.__name__,
)
def test_base_run_crash_is_contained_and_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, crash_type: type[Exception]
) -> None:
    try:
        state = _run_pipeline(tmp_path, monkeypatch, base_crash=crash_type)
    except Exception as exc:  # the defect: one base-run parser error aborted every analyzer
        pytest.fail(f"one analyzer's base run aborted the pipeline: {exc!r}")

    reported_tools = {row["tool"] for row in state.findings}
    assert reported_tools == {_HEALTHY_TOOL, _CRASH_TOOL}
    expected_note = f"base comparison incomplete: {_CRASH_TOOL} ({crash_type.__name__})"
    assert expected_note in (state.pre_merge_summary or ""), state.pre_merge_summary
    assert {row.id: row.status for row in state.analyzers} == {
        _HEALTHY_TOOL: "failed",
        _CRASH_TOOL: "failed",
    }


def _apply_with_real_base_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    base_outcome: dict[str, Any],
) -> tuple[list[Any], list[Any]]:
    """Run ``_apply_baseline_suppression`` with a real base worktree and scripted adapters.

    Both analyzers report one pre-existing hit on the untouched ``src/old.py`` at head
    and (unless scripted otherwise) at base.
    """
    from mergecraft.analyzers import adapters, pipeline
    from mergecraft.analyzers.registry import get_manifest

    root, base, diff = _repo(tmp_path)
    head = [
        _finding(tool, path="src/old.py", line=1, rule=f"{tool}-old")
        for tool in (_HEALTHY_TOOL, _CRASH_TOOL)
    ]

    def run_adapter(**kwargs: Any) -> adapters.AdapterRunResult:
        tool = str(kwargs["tool_id"])
        outcome = base_outcome.get(tool)
        if isinstance(outcome, BaseException):
            raise outcome
        return adapters.AdapterRunResult(
            findings=[_finding(tool, path="src/old.py", line=1, rule=f"{tool}-old")]
        )

    monkeypatch.setattr(adapters, "run_adapter", run_adapter)
    reported = pipeline._apply_baseline_suppression(
        list(head),
        repo_root=root,
        manifests=[get_manifest(tool) for tool in (_HEALTHY_TOOL, _CRASH_TOOL)],
        changed_files=["src/app.py"],
        diff_text=diff,
        base_comparison="full",
        tier="trusted",
        base_ref=base,
        offline=False,
        allow_repo_binaries=True,
        base_run_performed=True,
        head_succeeded_manifest_ids=frozenset({_HEALTHY_TOOL, _CRASH_TOOL}),
    )
    return head, reported


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_a_base_run_crash_costs_only_that_analyzers_suppression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    try:
        head, reported = _apply_with_real_base_run(
            tmp_path, monkeypatch, base_outcome={_CRASH_TOOL: TypeError("boom")}
        )
    except Exception as exc:
        pytest.fail(f"the base-run crash escaped: {exc!r}")

    healthy, crashed = head
    assert crashed in reported, "the crashed analyzer's pre-existing hit must be reported"
    assert healthy not in reported, "the healthy analyzer keeps its suppression"


def _stub_unparsable_ruff(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Let the real ``run_adapter`` reach its parse step for ruff with garbage output."""
    from mergecraft.analyzers import adapters as adapters_mod
    from mergecraft.analyzers.registry import get_manifest
    from mergecraft.analyzers.resolve import AnalyzerPlan
    from mergecraft.analyzers.run import AnalyzerOutcome

    plan = AnalyzerPlan(manifest_id="ruff", mode="repo-native", argv=("ruff",))
    out_path = tmp_path / "ruff.out"
    out_path.write_text("not valid json {", encoding="utf-8")
    sandbox = type("Decision", (), {"can_run": True, "skip_reason": None, "context": None})()

    monkeypatch.setattr(adapters_mod, "get_manifest", get_manifest)
    monkeypatch.setattr(
        "mergecraft.analyzers.registry.filter_changed_files_for_manifest",
        lambda _manifest, changed: list(changed),
    )
    monkeypatch.setattr(adapters_mod, "resolve_analyzer", lambda **_: plan)
    monkeypatch.setattr(adapters_mod, "provision_managed_argv", lambda _plan, **_: plan)
    monkeypatch.setattr(adapters_mod, "plan_sandbox", lambda **_: sandbox)
    monkeypatch.setattr(adapters_mod, "finalize_plan", lambda _plan, **_: plan)
    monkeypatch.setattr(
        adapters_mod,
        "run_plan",
        lambda _plan, **_: AnalyzerOutcome(
            name="ruff",
            command="ruff",
            status="passed",
            output="not valid json {",
            exit_code=0,
            output_path=str(out_path),
        ),
    )


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_unparsable_output_is_not_clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mergecraft.analyzers import adapters, pipeline
    from mergecraft.analyzers.registry import get_manifest

    _stub_unparsable_ruff(monkeypatch, tmp_path)
    real_run_adapter = adapters.run_adapter

    def run_adapter(**kwargs: Any) -> adapters.AdapterRunResult:
        if kwargs["tool_id"] == "ruff":
            return real_run_adapter(**kwargs)
        return adapters.AdapterRunResult(findings=[])

    monkeypatch.setattr(adapters, "run_adapter", run_adapter)
    monkeypatch.setattr(
        pipeline, "detect_enabled", lambda **_: [get_manifest(t) for t in ("ruff", "bandit")]
    )
    root = tmp_path / "repo"
    root.mkdir()

    state = pipeline.run_analyzer_pipeline(
        repo_root=root,
        changed_files=["src/app.py"],
        tier="trusted",
        shell="restricted",
    )

    rows = {row.id: row.status for row in state.analyzers}
    assert rows["ruff"] == "tool-error", rows
    assert str(pipeline.catalog_scan_status(state)) == "incomplete"


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_unparsable_contract_tool_output_is_a_tool_error() -> None:
    from mergecraft.analyzers.contracts import _unparsable_result

    result = _unparsable_result("buf", ValueError("bad payload"), exit_code=0)

    assert result.skipped is True
    assert result.tool_error is True
    assert "bad payload" not in (result.skip_reason or "")


# Characterisation: behaviour that must not change.


def test_keyboard_interrupt_in_the_base_run_still_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(KeyboardInterrupt):
        _apply_with_real_base_run(
            tmp_path, monkeypatch, base_outcome={_CRASH_TOOL: KeyboardInterrupt()}
        )


def test_a_healthy_base_run_still_suppresses_a_preexisting_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _head, reported = _apply_with_real_base_run(tmp_path, monkeypatch, base_outcome={})

    assert reported == []


def test_empty_output_is_still_reported_as_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An analyzer that produced nothing did not run; it is not a tool error."""
    from mergecraft.analyzers import adapters as adapters_mod

    _stub_unparsable_ruff(monkeypatch, tmp_path)
    (tmp_path / "ruff.out").write_text("", encoding="utf-8")

    result = adapters_mod.run_adapter(
        tool_id="ruff", repo_root=tmp_path, changed_files=["src/app.py"], tier="trusted"
    )

    assert result.skipped is True
    assert result.tool_error is False
    assert "did not run" in (result.skip_reason or "")
