"""Bound the text of integer scalars before any base is converted."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from tests.support.oversized_integers import OVERSIZED_INTEGERS
from typer.testing import CliRunner

from mergecraft.cli.app import app
from mergecraft.cli.exits import CLI_CONFIGURATION_EXIT_CODE

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.parametrize("kind", OVERSIZED_INTEGERS)
def test_validate_refuses_oversized_integer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.chdir(tmp_path)
    config = tmp_path / ".mergecraft/config.yaml"
    config.parent.mkdir()
    config.write_text(f"providersEnvIndexHighWater: {OVERSIZED_INTEGERS[kind]}\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["config", "validate"])
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE
    assert "integer literal is too long" in result.output
    assert OVERSIZED_INTEGERS[kind][:40] not in result.output
