"""Operator input texts are capped at MAX_LEARNINGS_LENGTH on the Action path too.

The CLI path truncates a learnings file at a line boundary and warns; the Action
path carries the base commit's ``learnings.md`` and ``xrepo-learnings.md`` through
``OperatorInputs.text()`` and must apply the same cap and warning. A file over the
1 MiB resolver cap stays unreadable, and a short file is unchanged.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from loguru import logger

from mergecraft.config.settings import RepoSettings
from mergecraft.review_policy.base_inputs import (
    MAX_OPERATOR_INPUT_BYTES,
    BaseFile,
    OperatorInputs,
)
from mergecraft.utils.learnings import MAX_LEARNINGS_LENGTH
from tests.support.run_start_dispatch import (
    OperatorInputsGitHub,
    dispatch_run,
    run_start_env,
    write_checkout_inputs,
)


def _long_learnings() -> str:
    """A >MAX_LEARNINGS_LENGTH learnings body whose last kept line is complete."""
    body = "".join(f"- learning {index:06d} " + "padding " * 8 + "\n" for index in range(3000))
    assert len(body) > 150_000
    return body[:150_000]


def _line_boundary_cap(text: str) -> str:
    prefix = text[:MAX_LEARNINGS_LENGTH]
    boundary = prefix.rfind("\n")
    return prefix[:boundary] if boundary > MAX_LEARNINGS_LENGTH // 2 else prefix


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def _capture_warnings() -> tuple[list[str], int]:
    messages: list[str] = []
    sink_id = logger.add(
        lambda message: messages.append(message.record["message"]), level="WARNING"
    )
    return messages, sink_id


async def _action_dispatch(
    tmp_path: Path,
    *,
    base_files: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    from mergecraft import main as main_mod

    write_checkout_inputs(tmp_path, learnings="# HEAD ONLY\n")
    github = OperatorInputsGitHub(base_files=base_files)
    run = dispatch_run(
        tmp_path,
        github=github,
        trust_tier="untrusted",
        settings=RepoSettings(),
        xrepo=True,
    )
    with run_start_env(tmp_path, monkeypatch):
        await main_mod._prepare_agent_dispatch(run)
    return run


@pytest.mark.parametrize("name", ["learnings.md", "xrepo-learnings.md"])
def test_operator_inputs_text_caps_at_line_boundary_with_warning(
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    long_text = _long_learnings()
    expected = _line_boundary_cap(long_text)
    inputs = OperatorInputs(
        root=Path("unused"),
        source="base_sha",
        files={name: BaseFile(long_text, "present")},
    )
    messages, sink_id = _capture_warnings()
    try:
        capped = inputs.text(name)
        out = capsys.readouterr().out
    finally:
        logger.remove(sink_id)

    assert len(capped) <= MAX_LEARNINGS_LENGTH
    assert capped == expected
    assert long_text.startswith(capped)
    assert long_text[len(capped)] == "\n", "the cap cuts at a line boundary"
    joined = " ".join(messages)
    assert name in joined
    assert "truncated" in joined
    assert "::warning::" in out
    assert name in out
    assert str(len(long_text)) in out
    assert str(len(capped)) in out
    assert str(MAX_LEARNINGS_LENGTH) in out


@pytest.mark.asyncio
async def test_action_path_caps_learnings_and_xrepo_learnings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    long_text = _long_learnings()
    expected = _line_boundary_cap(long_text)
    messages, sink_id = _capture_warnings()
    try:
        run = await _action_dispatch(
            tmp_path,
            base_files={"learnings.md": long_text, "xrepo-learnings.md": long_text},
            monkeypatch=monkeypatch,
        )
        out = capsys.readouterr().out
    finally:
        logger.remove(sink_id)

    assert run.settings is not None
    assert run.settings.learnings == expected
    assert run.settings.xrepo_learnings == expected
    assert len(run.settings.learnings or "") <= MAX_LEARNINGS_LENGTH
    assert len(run.settings.xrepo_learnings or "") <= MAX_LEARNINGS_LENGTH
    assert run.tool_context is not None
    learnings_path = run.tool_context.tool_state.learnings_file_path
    xrepo_path = run.tool_context.tool_state.xrepo_learnings_file_path
    assert learnings_path is not None
    assert xrepo_path is not None
    assert _read(learnings_path) == expected
    assert _read(xrepo_path) == expected
    resolved_root = run.tool_context.tool_state.operator_inputs_root
    assert resolved_root is not None
    assert _read(str(Path(resolved_root) / ".mergecraft" / "learnings.md")) == expected
    assert _read(str(Path(resolved_root) / ".mergecraft" / "xrepo-learnings.md")) == expected
    for name in ("learnings.md", "xrepo-learnings.md"):
        assert any(name in message for message in messages), (
            f"missing truncation warning naming {name}: {messages}"
        )
        assert name in out
    assert "::warning::" in out
    assert str(len(long_text)) in out
    assert str(len(expected)) in out


@pytest.mark.asyncio
async def test_oversized_action_input_is_still_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    oversized = "x" * (MAX_OPERATOR_INPUT_BYTES + 1)
    messages, sink_id = _capture_warnings()
    try:
        run = await _action_dispatch(
            tmp_path,
            base_files={"learnings.md": oversized, "xrepo-learnings.md": "short\n"},
            monkeypatch=monkeypatch,
        )
    finally:
        logger.remove(sink_id)

    assert run.settings is not None
    assert run.settings.learnings in (None, ""), "a 1 MiB + 1 file must stay unreadable"
    assert run.settings.xrepo_learnings == "short\n"
    assert any("too large" in message for message in messages), messages


@pytest.mark.asyncio
async def test_short_action_input_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    learnings = "# Learnings\n\n- keep this note\n"
    xrepo = "# Cross-repo learnings\n\n- other note\n"
    run = await _action_dispatch(
        tmp_path,
        base_files={"learnings.md": learnings, "xrepo-learnings.md": xrepo},
        monkeypatch=monkeypatch,
    )

    assert run.settings is not None
    assert run.settings.learnings == learnings
    assert run.settings.xrepo_learnings == xrepo
    assert run.tool_context is not None
    assert _read(run.tool_context.tool_state.learnings_file_path) == learnings
    assert _read(run.tool_context.tool_state.xrepo_learnings_file_path) == xrepo
