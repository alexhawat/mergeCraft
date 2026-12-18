"""The URI detector exception is scoped to the real URL-redaction test canary (#1217).

TruffleHog's ``URI`` detector matches basic-auth userinfo. The actual
canary is ``tests/tracing/test_redact_url.py``; it must be exempt for URI only.
The file remains scanned by other detectors, and the same detector in every
other file still reaches the review.
"""

from __future__ import annotations

import json
import re
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from tests.ci.workflow_support import REPO_ROOT, read_text

if TYPE_CHECKING:
    from pathlib import Path

_CANARY = "tests/tracing/test_redact_url.py"


def _module() -> Any:
    from scripts import ci_extended_sarif

    return ci_extended_sarif


def _finding(path: str, detector: str, line: int = 1) -> str:
    return json.dumps(
        {
            "SourceMetadata": {"Data": {"Filesystem": {"file": path, "line": line}}},
            "DetectorName": detector,
            "Verified": False,
            "Raw": "PLANTED_NOT_A_REAL_SECRET",
        }
    )


def _emit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, findings: list[tuple[str, str, int]]
) -> list[tuple[str, str]]:
    module = _module()
    stdout = "\n".join(_finding(path, detector, line) for path, detector, line in findings) + "\n"
    monkeypatch.setattr(module, "_trufflehog_scan_argv", lambda **_kwargs: ["trufflehog"])
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=["trufflehog"], returncode=0, stdout=stdout, stderr=""
        ),
    )
    out = tmp_path / "trufflehog.sarif"
    module.emit_trufflehog_sarif(out=out, repo_root=tmp_path)
    document = json.loads(out.read_text(encoding="utf-8"))
    return [
        (
            item["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
            item["ruleId"],
        )
        for item in document["runs"][0]["results"]
    ]


def test_the_real_url_redaction_canary_is_suppressed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    emitted = _emit(tmp_path, monkeypatch, [(_CANARY, "URI", line) for line in range(1, 8)])
    assert emitted == []


def test_a_real_secret_in_the_same_file_still_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    emitted = _emit(
        tmp_path,
        monkeypatch,
        [(_CANARY, "URI", 62), (_CANARY, "AWS", 70), (_CANARY, "Github", 71)],
    )
    assert emitted == [(_CANARY, "AWS"), (_CANARY, "Github")]


def test_a_uri_secret_in_any_other_file_still_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = "src/mergecraft/utils/new_secret_source.py"
    emitted = _emit(tmp_path, monkeypatch, [(other, "URI", 3), (_CANARY, "URI", 4)])
    assert emitted == [(other, "URI")]


def test_the_allowlist_is_finding_level_and_every_entry_is_reasoned() -> None:
    module = _module()
    allowed = dict(module.TRUFFLEHOG_ALLOWED_FINDINGS)
    assert (_CANARY, "URI") in allowed
    assert ("src/mergecraft/tracing/redaction.py", "URI") not in allowed
    items = list(allowed.items())
    assert items
    for (path, detector), reason in items:
        assert detector, f"{path}: an allowlist entry must name the detector, not just a path"
        assert (REPO_ROOT / path).is_file(), f"stale allowlist entry: {path}"
        assert reason.strip(), f"{path}/{detector} must record why it is exempt"
    paths = [path for path, _ in allowed]
    assert not any(path.endswith(("/", "**")) for path in paths), "no directory or glob entries"


# TruffleHog's URI detector pattern: a user and a password of 3+ characters each.
_TRUFFLEHOG_URI = re.compile(r"\b(?:[a-zA-Z][a-zA-Z0-9+.-]*)://\S{3,50}:(\S{3,50})@[-.%\w/:]+\b")


@pytest.mark.parametrize("relative", ["docs/TRACING.md", "llms-full.txt"])
def test_documented_basic_auth_examples_stay_below_the_detector(relative: str) -> None:
    """The example is too short to be a URI finding, so it needs no suppression marker.

    The in-review analyzer reports a ``trufflehog:ignore`` marker as self-silencing,
    and did not honour it on this line anyway, so the example avoids the shape instead.
    """
    lines = read_text(relative).splitlines()
    secret_shaped = [
        number for number, line in enumerate(lines, start=1) if _TRUFFLEHOG_URI.search(line)
    ]
    assert not secret_shaped, (
        f"{relative}:{secret_shaped[0]} spells a URI TruffleHog reports as a secret"
    )
    suppressed = [
        number for number, line in enumerate(lines, start=1) if "trufflehog:ignore" in line
    ]
    assert not suppressed, f"{relative}:{suppressed[0]} carries a suppression marker"
