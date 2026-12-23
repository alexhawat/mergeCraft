"""Regression tests for CLI redaction and CI tracing coverage."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from mergecraft.cli.app import app
from mergecraft.utils import log


def test_cli_redaction_stays_inside_test() -> None:
    from tests.conftest import _preserve_redactor

    before = log._MESSAGE_REDACTOR
    with _preserve_redactor():
        assert CliRunner().invoke(app, ["model", "--help"]).exit_code == 0
        assert log._MESSAGE_REDACTOR is not None
    assert log._MESSAGE_REDACTOR is before


def test_ci_refuses_missing_exporter(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.conftest import _check_tracing_skip

    report = pytest.TestReport(
        nodeid="test_export",
        location=("test_export.py", 1, "test_export"),
        keywords={},
        outcome="skipped",
        longrepr=("test_export.py", 1, "Skipped: requires the tracing extra for OTLP"),
        when="call",
    )
    monkeypatch.delenv("CI", raising=False)
    _check_tracing_skip(report)
    assert report.skipped
    monkeypatch.setenv("CI", "true")
    _check_tracing_skip(report)
    assert report.failed
