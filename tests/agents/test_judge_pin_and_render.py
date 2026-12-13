"""Judge pin precedence (operator pin > harness map > run model) and the
advisory verdicts renderer that turns recorded verdicts into review Markdown.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mergecraft.agents.verifier import (
    JUDGE_MODEL_ENV_VAR,
    configured_judge_model,
    judge_pin,
    render_judge_verdicts_section,
)

if TYPE_CHECKING:
    import pytest


def test_configured_judge_model_prefers_env_over_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(JUDGE_MODEL_ENV_VAR, "openai/gpt-terra")
    assert (
        configured_judge_model(config_model="opencode-go/deepseek-v4.1-flash") == "openai/gpt-terra"
    )


def test_configured_judge_model_falls_back_to_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(JUDGE_MODEL_ENV_VAR, raising=False)
    assert (
        configured_judge_model(config_model="opencode-go/deepseek-v4.1-flash")
        == "opencode-go/deepseek-v4.1-flash"
    )


def test_unknown_configured_judge_model_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(JUDGE_MODEL_ENV_VAR, raising=False)
    assert configured_judge_model(config_model="unknown/misspelled-model") is None


def test_configured_judge_model_treats_blank_as_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(JUDGE_MODEL_ENV_VAR, "   ")
    assert configured_judge_model(config_model="  ") is None


def test_judge_pin_prefers_the_operator_pin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(JUDGE_MODEL_ENV_VAR, raising=False)
    pin = judge_pin(
        provider="claude",
        resolved_model="anthropic/claude-opus-4-8",
        configured_model="anthropic/claude-sonnet",
    )
    assert pin.model == "anthropic/claude-sonnet"
    assert pin.model_pinned is True


def test_judge_pin_harness_map_without_operator_pin() -> None:
    pin = judge_pin(provider="claude", resolved_model="anthropic/claude-opus-4-8")
    assert pin.model == "claude-sonnet-5"
    assert pin.model_pinned is True


def test_judge_pin_unpinned_harness_records_the_run_model() -> None:
    pin = judge_pin(provider="opencode", resolved_model="nous/tencent/hy3")
    assert pin.model == "nous/tencent/hy3"
    assert pin.model_pinned is False


def _verdict_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "fingerprint": "a1b2c3d4e5f60718",
        "verdict": "confirm",
        "reason": "Reproduced by reading the caller.",
        "deterministic_checks": ["run_analyzers"],
        "publishable": True,
        "escalated_to_human": False,
        "recorded_withdrawn": False,
        "pin": {
            "provider": "claude",
            "model": "claude-sonnet-5",
            "model_pinned": True,
            "judge_version": "1.1.0",
            "rubric_version": "1.0.0",
        },
    }
    row.update(overrides)
    return row


def test_render_judge_verdicts_section_is_absent_without_verdicts() -> None:
    assert render_judge_verdicts_section([]) is None


def test_render_judge_verdicts_section_renders_a_table() -> None:
    section = render_judge_verdicts_section([_verdict_row()])
    assert section is not None
    assert "LLM judge verdicts" in section
    assert "claude-sonnet-5" in section
    assert "confirm" in section
    assert "Reproduced by reading the caller." in section
    assert "Advisory only" in section
    assert "secondary" in section


def test_render_judge_verdicts_section_names_the_downgrade_target() -> None:
    section = render_judge_verdicts_section(
        [_verdict_row(verdict="downgrade", new_severity="Minor")]
    )
    assert section is not None
    assert "downgrade → Minor" in section


def test_render_judge_verdicts_section_marks_escalations() -> None:
    section = render_judge_verdicts_section(
        [_verdict_row(verdict="drop", escalated_to_human=True, publishable=True)]
    )
    assert section is not None
    assert "escalated" in section


def test_render_judge_verdicts_section_escapes_table_pipes() -> None:
    section = render_judge_verdicts_section([_verdict_row(reason="a | b")])
    assert section is not None
    assert "a \\| b" in section
