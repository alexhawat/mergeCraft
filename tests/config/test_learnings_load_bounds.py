"""Learnings load leniently, capped, and report the truncation.

A non-UTF-8 byte in ``.mergecraft/learnings.md`` used to stop the run at load; an
oversized file used to load whole. Both now degrade: replacement characters and a
line-boundary cap, with one warning naming the file and the sizes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from loguru import logger

from mergecraft.config.settings import load_learnings, load_repo_settings
from mergecraft.utils.learnings import MAX_LEARNINGS_LENGTH

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _learnings_path(tmp_path: Path) -> Path:
    path = tmp_path / ".mergecraft" / "learnings.md"
    path.parent.mkdir(parents=True)
    return path


def _capture_warnings() -> tuple[list[str], int]:
    messages: list[str] = []
    sink_id = logger.add(
        lambda message: messages.append(message.record["message"]), level="WARNING"
    )
    return messages, sink_id


async def test_non_utf8_learnings_degrades(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mergecraft.analyzers import adapters, pipeline

    _learnings_path(tmp_path).write_bytes(b"# L\n\xff\n")
    monkeypatch.setattr(pipeline, "detect_enabled", lambda **_: [])
    monkeypatch.setattr(adapters, "run_adapter", lambda **_: adapters.AdapterRunResult(findings=[]))

    settings: Any = None
    raised: Exception | None = None
    try:
        settings = load_repo_settings(root=tmp_path)
    except UnicodeDecodeError as err:  # the crash this test pins down
        raised = err
    assert raised is None, f"load_repo_settings raised {raised!r}"
    assert settings.learnings is not None
    assert "\ufffd" in settings.learnings

    from mergecraft.config.settings import AnalyzersSettings

    state: Any = None
    try:
        state = pipeline.run_analyzer_pipeline(
            repo_root=tmp_path,
            changed_files=[],
            tier="trusted",
            shell="restricted",
            analyzers_settings=AnalyzersSettings(),
            offline=True,
        )
    except UnicodeDecodeError as err:  # the crash this test pins down
        raised = err
    assert raised is None, f"run_analyzer_pipeline raised {raised!r}"
    assert state.findings == []


def test_oversized_learnings_capped_at_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    body = "".join(f"- note {index:06d} padding padding\n" for index in range(20_000))
    path = _learnings_path(tmp_path)
    path.write_text(f"# Learnings\n\n## Active\n\n{body}", encoding="utf-8")
    assert len(path.read_text(encoding="utf-8")) > MAX_LEARNINGS_LENGTH
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    messages, sink_id = _capture_warnings()

    try:
        loaded, _headings = load_learnings(root=tmp_path)
        settings = load_repo_settings(root=tmp_path)
        out = capsys.readouterr().out
    finally:
        logger.remove(sink_id)

    full = path.read_text(encoding="utf-8")
    assert loaded is not None
    assert len(loaded) <= MAX_LEARNINGS_LENGTH
    assert loaded == full[: len(loaded)]
    assert full[len(loaded)] == "\n", "the cap cuts at a line boundary, never mid-line"
    assert loaded.splitlines()[-1].endswith("padding"), "the last kept line is complete"
    assert settings.learnings == loaded
    warnings = " ".join(messages)
    assert str(path) in warnings
    assert "::warning::" in out
    assert path.name in out
    # The workflow annotation is written raw: the loguru sink may be redacted by a
    # global filter, so the sizes are asserted on the annotation, not the log line.
    assert str(MAX_LEARNINGS_LENGTH) in out
    assert "600024" in out
