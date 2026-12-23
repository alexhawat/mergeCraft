"""D5/D6 — the enterprise audit log module, writer and env setting are removed.

A terminal verdict writes no audit file with or without
``MERGECRAFT_AUDIT_ROOT``; the audit module and its environment setting are
gone. ``mergecraft init`` still ignores the legacy path because old files may
exist; the existing init gitignore tests cover that behaviour.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from mergecraft.mcp.tool_state import TerminalSubmission, init_tool_state


def _recorded() -> TerminalSubmission:
    return TerminalSubmission(
        id="artifact-rc",
        verdict="request_changes",
        summary="please fix tests",
        findings=[],
        payload_hash="hash",
        submitted_at="2026-01-01T00:00:00+00:00",
        attempt_id=1,
    )


@pytest.mark.xfail(reason="green after W4", strict=True)
@pytest.mark.parametrize("with_env", [True, False], ids=["with-env", "without-env"])
def test_a_terminal_verdict_writes_no_audit_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_env: bool
) -> None:
    from mergecraft.mcp.verdict import after_terminal_submission_recorded

    if with_env:
        monkeypatch.setenv("MERGECRAFT_AUDIT_ROOT", str(tmp_path / "audit-root"))
    else:
        monkeypatch.delenv("MERGECRAFT_AUDIT_ROOT", raising=False)
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = SimpleNamespace(tool_state=init_tool_state(owner="acme", name="demo", dir=str(workspace)))

    after_terminal_submission_recorded(ctx, _recorded(), replayed=False)  # type: ignore[arg-type]

    assert list(tmp_path.rglob("audit.jsonl")) == []


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_an_existing_legacy_audit_file_is_never_touched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.mcp.verdict import after_terminal_submission_recorded

    monkeypatch.setenv("MERGECRAFT_AUDIT_ROOT", str(tmp_path / "audit-root"))
    workspace = tmp_path / "workspace"
    legacy = workspace / ".mergecraft" / "audit.jsonl"
    legacy.parent.mkdir(parents=True)
    legacy.write_text('{"legacy": true}\n', encoding="utf-8")
    before = legacy.read_bytes()
    ctx = SimpleNamespace(tool_state=init_tool_state(owner="acme", name="demo", dir=str(workspace)))

    after_terminal_submission_recorded(ctx, _recorded(), replayed=False)  # type: ignore[arg-type]

    assert legacy.read_bytes() == before
    assert list(workspace.rglob("audit.jsonl")) == [legacy]
    assert not (tmp_path / "audit-root").exists()


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_the_audit_module_is_removed() -> None:
    assert importlib.util.find_spec("mergecraft.enterprise.audit") is None


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_audit_root_is_no_longer_a_paths_setting() -> None:
    from mergecraft.config.env import PathsEnv
    from mergecraft.enterprise import __all__ as enterprise_exports

    assert "audit_root" not in PathsEnv.model_fields
    assert "audit" not in enterprise_exports
