"""Read the sanitised recorded captures under ``tests/fixtures/recorded``.

The corpus is written by ``scripts/capture_external_shapes.py`` and is the one
source a parser test may read an external provider stream or GitHub error body
from (D9). Every function takes the corpus root so a test can build a
``tmp_path`` corpus; the default is the committed corpus.

Layout (D2)::

    <root>/<source>/<scenario>/manifest.json     # every capture
    <root>/<source>/<scenario>/stream.ndjson     # provider captures
    <root>/<source>/<scenario>/stderr.txt        # provider captures
    <root>/<source>/<scenario>/response.json     # github-rest captures
    <root>/index.json                            # every (source, scenario)

A capture whose manifest is missing ``tool_version`` or ``captured_on`` is
refused: an unlabelled shape is a hand-written shape.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import httpx

DEFAULT_CORPUS_ROOT: Final[Path] = Path(__file__).resolve().parents[1] / "fixtures" / "recorded"

#: Response headers a capture may carry (D3). Everything else is dropped.
ALLOWED_HEADERS: Final[tuple[str, ...]] = (
    "retry-after",
    "x-ratelimit-remaining",
    "x-ratelimit-reset",
    "content-type",
)

#: Sources that record a provider CLI stream rather than a GitHub response.
STREAM_SOURCES: Final[tuple[str, ...]] = ("claude-code", "codex", "gemini-cli", "opencode")

GITHUB_SOURCE: Final[str] = "github-rest"

_REQUIRED_MANIFEST_FIELDS: Final[tuple[str, ...]] = ("tool_version", "captured_on")

_GITHUB_REVIEW_URL: Final[str] = "https://api.github.com/repos/acme/demo/pulls/1/reviews"


class RecordedCaptureError(LookupError):
    """A capture is absent or its manifest does not meet the recorded contract."""


@dataclass(frozen=True, slots=True)
class Capture:
    """One parsed capture: its manifest plus whichever artefact form it holds."""

    manifest: dict[str, Any]
    stdout_lines: tuple[str, ...] = ()
    stderr: str = ""
    body: dict[str, Any] | None = None
    headers: dict[str, str] = field(default_factory=dict)


def capture_dir(
    source: str,
    scenario: str,
    *,
    corpus_root: Path | str | None = None,
) -> Path:
    """Return the directory holding ``source``/``scenario`` under ``corpus_root``."""
    root = Path(corpus_root) if corpus_root is not None else DEFAULT_CORPUS_ROOT
    return root / source / scenario


def capture_exists(
    source: str,
    scenario: str,
    *,
    corpus_root: Path | str | None = None,
) -> bool:
    """Return True when ``source``/``scenario`` has a manifest on disk."""
    return (capture_dir(source, scenario, corpus_root=corpus_root) / "manifest.json").is_file()


def load_capture(
    source: str,
    scenario: str,
    *,
    corpus_root: Path | str | None = None,
) -> Capture:
    """Load and validate one capture.

    Raises ``RecordedCaptureError`` when the directory, the manifest or a
    required manifest field is missing, so a parser test can never silently
    fall back to an unlabelled shape.
    """
    directory = capture_dir(source, scenario, corpus_root=corpus_root)
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file():
        raise RecordedCaptureError(f"no recorded capture for {source}/{scenario}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise RecordedCaptureError(f"{manifest_path} is not a JSON object")
    for required in _REQUIRED_MANIFEST_FIELDS:
        if not manifest.get(required):
            raise RecordedCaptureError(
                f"capture {source}/{scenario} has no {required} in its manifest"
            )

    if source == GITHUB_SOURCE:
        response_path = directory / "response.json"
        body = (
            json.loads(response_path.read_text(encoding="utf-8"))
            if response_path.is_file()
            else None
        )
        raw_headers = manifest.get("headers") or {}
        headers = {
            str(name).lower(): str(value)
            for name, value in raw_headers.items()
            if str(name).lower() in ALLOWED_HEADERS
        }
        return Capture(manifest=manifest, body=body, headers=headers)

    stream_path = directory / "stream.ndjson"
    stdout_lines: tuple[str, ...] = ()
    if stream_path.is_file():
        # Read bytes and decode: universal-newline translation would rewrite a
        # "\r\n" inside a stream line before it is split on "\n".
        text = stream_path.read_bytes().decode("utf-8")
        # Stream text is split on "\n" only, never with str.splitlines.
        stdout_lines = tuple(line for line in text.split("\n") if line != "")
    stderr_path = directory / "stderr.txt"
    stderr = stderr_path.read_bytes().decode("utf-8") if stderr_path.is_file() else ""
    return Capture(manifest=manifest, stdout_lines=stdout_lines, stderr=stderr)


def recorded_stream(
    source: str,
    scenario: str,
    *,
    corpus_root: Path | str | None = None,
) -> list[str]:
    """Return the captured stdout lines for a provider stream capture."""
    capture = load_capture(source, scenario, corpus_root=corpus_root)
    if not capture.stdout_lines:
        raise RecordedCaptureError(f"capture {source}/{scenario} holds no stream.ndjson")
    return list(capture.stdout_lines)


def recorded_github_error(
    scenario: str,
    *,
    source: str = GITHUB_SOURCE,
    corpus_root: Path | str | None = None,
) -> httpx.HTTPStatusError:
    """Return the captured GitHub error as an ``httpx.HTTPStatusError``."""
    capture = load_capture(source, scenario, corpus_root=corpus_root)
    status = capture.manifest.get("http_status")
    if not isinstance(status, int) or status < 400:
        raise RecordedCaptureError(
            f"capture {source}/{scenario} is not an error response (http_status={status!r})"
        )
    request = httpx.Request("POST", _GITHUB_REVIEW_URL)
    response = httpx.Response(
        status,
        request=request,
        json=capture.body,
        headers=dict(capture.headers),
    )
    return httpx.HTTPStatusError(
        f"{status} from recorded GitHub capture {scenario}",
        request=request,
        response=response,
    )


__all__ = [
    "ALLOWED_HEADERS",
    "DEFAULT_CORPUS_ROOT",
    "GITHUB_SOURCE",
    "STREAM_SOURCES",
    "Capture",
    "RecordedCaptureError",
    "capture_dir",
    "capture_exists",
    "load_capture",
    "recorded_github_error",
    "recorded_stream",
]
