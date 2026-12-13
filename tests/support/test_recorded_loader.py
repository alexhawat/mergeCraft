"""The recorded-capture loader (D9) reads a labelled corpus and refuses an unlabelled one."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import httpx
import pytest

from tests.support.recorded import (
    DEFAULT_CORPUS_ROOT,
    Capture,
    RecordedCaptureError,
    capture_exists,
    load_capture,
    recorded_github_error,
    recorded_stream,
)

if TYPE_CHECKING:
    from pathlib import Path

_MANIFEST: dict[str, object] = {
    "schema": 1,
    "source": "claude-code",
    "scenario": "ok",
    "tool": "claude",
    "tool_version": "test-only",
    "captured_on": "2026-01-02",
    "command": ["claude", "--print", "<PROMPT>"],
    "exit_code": 0,
    "http_status": None,
    "headers": {},
    "sanitisation": [{"rule": "token", "count": 1}],
    "truncated_by_capture": False,
    "notes": "",
}


def _write_stream_capture(root: Path, *, manifest: dict[str, object] | None = None) -> Path:
    directory = root / "claude-code" / "ok"
    directory.mkdir(parents=True)
    (directory / "manifest.json").write_text(
        json.dumps(_MANIFEST if manifest is None else manifest), encoding="utf-8"
    )
    (directory / "stream.ndjson").write_text(
        '{"type": "result", "result": "ok"}\n{"type": "result", "result": "done"}\n',
        encoding="utf-8",
    )
    (directory / "stderr.txt").write_text("warning: test capture\n", encoding="utf-8")
    return directory


def _write_github_capture(root: Path) -> Path:
    directory = root / "github-rest" / "review_422_unanchorable"
    directory.mkdir(parents=True)
    manifest = {
        **_MANIFEST,
        "source": "github-rest",
        "scenario": "review_422_unanchorable",
        "tool": "github-rest",
        "tool_version": "2022-11-28",
        "http_status": 422,
        "headers": {
            "retry-after": "1",
            "x-request-id": "drop-me",
            "content-type": "application/json; charset=utf-8",
        },
        "exit_code": None,
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    body: dict[str, object] = {"message": "Unprocessable Entity"}
    body["errors"] = ["Pull request review thread line must be part of the diff"]
    (directory / "response.json").write_text(json.dumps(body), encoding="utf-8")
    return directory


def test_the_default_root_is_the_committed_corpus() -> None:
    """Tests that need a real capture read the repository corpus, not a private path."""
    assert DEFAULT_CORPUS_ROOT.parts[-2:] == ("fixtures", "recorded")


def test_loads_a_stream_capture_from_a_tmp_corpus(tmp_path: Path) -> None:
    _write_stream_capture(tmp_path)

    capture = load_capture("claude-code", "ok", corpus_root=tmp_path)

    assert isinstance(capture, Capture)
    assert capture.manifest["tool_version"] == "test-only"
    assert capture.manifest["captured_on"] == "2026-01-02"
    assert capture.stdout_lines == (
        '{"type": "result", "result": "ok"}',
        '{"type": "result", "result": "done"}',
    )
    assert capture.stderr == "warning: test capture\n"
    assert capture.body is None


def test_stream_lines_split_on_newline_only(tmp_path: Path) -> None:
    """A carriage return inside a line stays: the corpus is not ``str.splitlines`` text."""
    directory = _write_stream_capture(tmp_path)
    (directory / "stream.ndjson").write_bytes(b'{"a": 1}\r\n{"b": 2}')

    capture = load_capture("claude-code", "ok", corpus_root=tmp_path)

    assert capture.stdout_lines == ('{"a": 1}\r', '{"b": 2}')


@pytest.mark.parametrize("missing", ["tool_version", "captured_on"])
def test_refuses_a_manifest_without_its_label(tmp_path: Path, missing: str) -> None:
    manifest = {key: value for key, value in _MANIFEST.items() if key != missing}
    _write_stream_capture(tmp_path, manifest=manifest)

    with pytest.raises(RecordedCaptureError, match=missing):
        load_capture("claude-code", "ok", corpus_root=tmp_path)


def test_capture_exists_is_false_for_an_absent_scenario(tmp_path: Path) -> None:
    _write_stream_capture(tmp_path)

    assert capture_exists("claude-code", "ok", corpus_root=tmp_path) is True
    assert capture_exists("claude-code", "rate_limit", corpus_root=tmp_path) is False


def test_recorded_stream_returns_the_lines(tmp_path: Path) -> None:
    _write_stream_capture(tmp_path)

    assert recorded_stream("claude-code", "ok", corpus_root=tmp_path) == [
        '{"type": "result", "result": "ok"}',
        '{"type": "result", "result": "done"}',
    ]


def test_recorded_github_error_carries_status_body_and_allowed_headers(tmp_path: Path) -> None:
    _write_github_capture(tmp_path)

    error = recorded_github_error(
        "review_422_unanchorable", source="github-rest", corpus_root=tmp_path
    )

    assert isinstance(error, httpx.HTTPStatusError)
    assert error.response.status_code == 422
    assert error.response.json()["errors"] == [
        "Pull request review thread line must be part of the diff"
    ]
    assert error.response.headers["retry-after"] == "1"
    assert error.response.headers["content-type"].startswith("application/json")
    assert "x-request-id" not in error.response.headers


def test_a_github_capture_refuses_a_stream_read(tmp_path: Path) -> None:
    _write_github_capture(tmp_path)

    with pytest.raises(RecordedCaptureError, match=r"stream\.ndjson"):
        recorded_stream("github-rest", "review_422_unanchorable", corpus_root=tmp_path)
