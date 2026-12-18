"""Negative text-only fixtures: each D7 exclusion keeps a test out of the count."""

from __future__ import annotations

import importlib
import runpy
import subprocess
from pathlib import Path

from mergecraft import cli
from scripts import helper  # pyright: ignore[reportAttributeAccessIssue]


def test_calls_mergecraft_product() -> None:
    cli.run_review()  # pyright: ignore[reportAttributeAccessIssue]
    _ = Path("docs/guide.md").read_text(encoding="utf-8")


def test_calls_scripts_module() -> None:
    helper.do_work()
    _ = Path("docs/guide.md").read_text(encoding="utf-8")


def test_calls_subprocess() -> None:
    subprocess.run(["true"], check=False)
    _ = Path("docs/guide.md").read_text(encoding="utf-8")


def test_calls_cli_runner_invoke() -> None:
    from typer.testing import CliRunner

    CliRunner().invoke(
        cli.app,
        ["--help"],  # pyright: ignore[reportAttributeAccessIssue]
    )
    _ = Path("docs/guide.md").read_text(encoding="utf-8")


def test_calls_runpy() -> None:
    runpy.run_path("script.py")
    _ = Path("docs/guide.md").read_text(encoding="utf-8")


def test_calls_importlib() -> None:
    importlib.import_module("mergecraft")
    _ = Path("docs/guide.md").read_text(encoding="utf-8")


def test_takes_fixture_defined_outside_file(outside_fixture: int) -> None:
    assert outside_fixture
    _ = Path("docs/guide.md").read_text(encoding="utf-8")


def _product_helper() -> None:
    cli.run_review()  # pyright: ignore[reportAttributeAccessIssue]
    _ = Path("docs/guide.md").read_text(encoding="utf-8")


def test_helper_calling_mergecraft_is_excluded() -> None:
    _product_helper()
