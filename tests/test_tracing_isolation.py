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
    from tests.support.tracing import require_otlp

    monkeypatch.setenv("CI", "true")
    monkeypatch.setitem(__import__("sys").modules, "opentelemetry.exporter.otlp.proto.http.trace_exporter", None)
    with pytest.raises(ImportError):
        require_otlp()
