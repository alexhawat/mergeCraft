"""The six roster commands keep their refusal messages (D1 regression guard)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from tests.cli.support_agent_roster import (
    bootstrap_review_repo,
    plain_cli_output,
    register_nous_model,
    write_config,
)
from tests.cli.support_provider_registry import NOUS_DEEPSEEK_V4
from tests.support.cli_text import compact_cli_text
from typer.testing import CliRunner

from mergecraft.cli.app import app

if TYPE_CHECKING:
    from pathlib import Path

    from _pytest.monkeypatch import MonkeyPatch

runner = CliRunner()
_DUMB_ENV = {"TERM": "dumb", "NO_COLOR": "1"}

REVIEWER_CONFIG = """\
models:
  - anthropic/claude-sonnet
agents:
  reviewer:
    role: reviewer
    modelChain:
      - anthropic/claude-sonnet
  reviewer2:
    role: reviewer
    after: reviewer
    modelChain:
      - anthropic/claude-sonnet
"""


def _invoke(*argv: str) -> Any:
    return runner.invoke(app, list(argv), env=_DUMB_ENV)


def _output(result: Any) -> str:
    return compact_cli_text(result.stdout + result.stderr)


def _run(tmp_path: Path, monkeypatch: MonkeyPatch, body: str, *argv: str) -> Any:
    write_config(tmp_path, body)
    monkeypatch.chdir(tmp_path)
    result = _invoke(*argv)
    assert result.exit_code != 0, plain_cli_output(result.stdout + result.stderr)
    return result


def test_duplicate_create_message(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        REVIEWER_CONFIG,
        "agent",
        "create",
        "reviewer2",
        "--role",
        "reviewer",
    )
    assert "agent 'reviewer2' already exists" in _output(result)


def test_last_required_binding_delete_message(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    body = """\
models:
  - anthropic/claude-sonnet
agents:
  reviewer:
    role: reviewer
    modelChain:
      - anthropic/claude-sonnet
"""
    result = _run(tmp_path, monkeypatch, body, "agent", "delete", "reviewer")
    assert (
        "cannot delete the last 'reviewer' binding — the pipeline requires at least one"
        in _output(result)
    )


def test_unknown_agent_message(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    result = _run(tmp_path, monkeypatch, REVIEWER_CONFIG, "agent", "delete", "ghost")
    assert "unknown agent 'ghost'" in _output(result)


def test_unknown_after_message(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        REVIEWER_CONFIG,
        "agent",
        "set-after",
        "reviewer",
        "ghost",
    )
    assert "unknown after agent 'ghost'" in _output(result)


def test_after_cycle_message(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        REVIEWER_CONFIG,
        "agent",
        "set-after",
        "reviewer",
        "reviewer2",
    )
    assert "after: cycle detected" in _output(result)


def test_remove_model_refuses_emptying_the_chain(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        REVIEWER_CONFIG,
        "agent",
        "remove-model",
        "reviewer2",
        "p0",
    )
    assert "modelChain must not become empty" in _output(result)


def test_assign_past_the_end_names_the_next_slot(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    bootstrap_review_repo(tmp_path, monkeypatch)
    first = register_nous_model(tmp_path, _invoke)
    assert first == "nous/tencent/hy3"
    add = _invoke("model", "add", "--provider", "nous", NOUS_DEEPSEEK_V4)
    assert add.exit_code == 0, add.stdout + add.stderr

    for slot, slug in (("p0", first), ("p1", f"nous/{NOUS_DEEPSEEK_V4}")):
        assigned = _invoke("agent", "assign-model", "reviewer", slot, slug)
        assert assigned.exit_code == 0, assigned.stdout + assigned.stderr

    result = _invoke("agent", "assign-model", "reviewer", "p3", first)
    assert result.exit_code != 0
    assert "cannot assign p3 on a 2-long chain; next assignable slot is p2" in _output(result)
