"""Capture script scenarios, index completeness and new identifier rules (W4).

D5: the dry run lists ``error_exit0`` with the nonexistent-model provocation for
each provider and ``review_422_object_form`` in the GitHub scenarios.
D6: the written index has a row for every (source, scenario), including the
sources and scenarios a run did not select.
D8: the sanitiser rewrites the Codex, OpenCode, request, organisation and
project identifiers the new streams carry, each with a placeholder and count.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from tests.scripts.test_capture_external_shapes import _env, _fake_cli
from tests.scripts.test_capture_sanitiser import _sanitiser

if TYPE_CHECKING:
    from types import ModuleType

    from _pytest.capture import CaptureFixture
    from _pytest.monkeypatch import MonkeyPatch

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _script() -> ModuleType:
    """Load the capture script from its source file."""
    path = _SCRIPTS / "capture_external_shapes.py"
    spec = importlib.util.spec_from_file_location("capture_external_shapes", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_dry_run_lists_error_exit0_with_a_model_provocation_for_every_provider(
    capsys: CaptureFixture[str],
) -> None:
    module = _script()

    code = module.main(["--dry-run", "--providers", "all", "--github-repo", "acme/demo"])

    assert code == 0
    lines = capsys.readouterr().out.splitlines()
    by_source = {
        source: [line for line in lines if line.startswith(f"{source}/error_exit0:")]
        for source in module.PROVIDER_SOURCES
    }
    assert all(len(matches) == 1 for matches in by_source.values()), by_source
    missing = [
        source
        for source, matches in by_source.items()
        if not any("nonexistent" in line for line in matches)
    ]
    assert not missing, f"error_exit0 lines without a model provocation: {missing}"
    for source, match in (("codex", "--model"), ("gemini-cli", "-m"), ("opencode", "--model")):
        line = by_source[source][0]
        assert match in line
    opencode_line = by_source["opencode"][0]
    assert opencode_line.index("nonexistent") < opencode_line.index("<PROMPT>")


def test_dry_run_lists_review_422_object_form(capsys: CaptureFixture[str]) -> None:
    module = _script()

    assert "review_422_object_form" in module.GITHUB_SCENARIOS
    code = module.main(["--dry-run", "--providers", "none", "--github-repo", "acme/demo"])

    assert code == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(
        line.startswith(f"{module.GITHUB_SOURCE}/review_422_object_form:") for line in lines
    ), lines


def test_index_has_a_row_for_every_source_and_scenario(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    module = _script()
    bin_dir = tmp_path / "bin"
    _fake_cli(bin_dir, "claude")
    _env(bin_dir, monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    code = module.main(["--providers", "claude-code", "--scenarios", "ok", "--out", str(out)])

    assert code == 0
    rows = {
        (entry["source"], entry["scenario"]): entry
        for entry in json.loads((out / "index.json").read_text(encoding="utf-8"))["captures"]
    }
    expected = {
        (source, scenario)
        for source in module.PROVIDER_SOURCES
        for scenario in module.PROVIDER_SCENARIOS
    } | {(module.GITHUB_SOURCE, scenario) for scenario in module.GITHUB_SCENARIOS}
    assert set(rows) == expected
    other_keys = expected - {("claude-code", "ok")}
    wrong_status = [key for key in other_keys if rows[key]["status"] != "not_captured"]
    wrong_reason = [key for key in other_keys if rows[key]["reason"] != module.NOT_SELECTED]
    assert not wrong_status, [(key, rows[key]) for key in wrong_status]
    assert not wrong_reason, [(key, rows[key]) for key in wrong_reason]


_IDENTIFIER_SAMPLES: tuple[tuple[str, dict[str, Any], str], ...] = (
    (
        "codex-thread",
        {"type": "thread.started", "thread_id": "thread-capture-abc123"},
        "thread-capture-abc123",
    ),
    (
        "codex-item",
        {
            "type": "item.started",
            "item_id": "item-capture-abc123",
            "item": {"type": "tool_call", "tool": "shell"},
        },
        "item-capture-abc123",
    ),
    (
        "codex-call",
        {
            "type": "item.completed",
            "item": {"type": "mcp_tool_call", "call_id": "callpart-capture-abc123"},
        },
        "callpart-capture-abc123",
    ),
    (
        "opencode-session",
        {"type": "step_start", "sessionID": "session-capture-abc123"},
        "session-capture-abc123",
    ),
    (
        "opencode-message",
        {
            "type": "text",
            "sessionID": "o1",
            "messageID": "message-capture-abc123",
            "part": {"text": "hi"},
        },
        "message-capture-abc123",
    ),
    (
        "opencode-call",
        {
            "type": "tool_use",
            "sessionID": "o1",
            "part": {"callID": "callpart-capture-abc123", "type": "tool"},
        },
        "callpart-capture-abc123",
    ),
    (
        "request-id",
        {"type": "result", "request_id": "request-capture-abc123"},
        "request-capture-abc123",
    ),
    (
        "x-request-id",
        {"headers": {"x-request-id": "xrequest-capture-abc123"}},
        "xrequest-capture-abc123",
    ),
    (
        "organization-id",
        {
            "error": {
                "message": "no",
                "organization_id": "orgid-capture-abc123",
            }
        },
        "orgid-capture-abc123",
    ),
    (
        "project-id",
        {"error": {"message": "no", "project_id": "project-capture-abc123"}},
        "project-capture-abc123",
    ),
)


@pytest.mark.parametrize(
    ("document", "raw"),
    [(sample[1], sample[2]) for sample in _IDENTIFIER_SAMPLES],
    ids=[sample[0] for sample in _IDENTIFIER_SAMPLES],
)
def test_sanitiser_rewrites_each_new_identifier_and_counts_it(
    document: dict[str, Any], raw: str
) -> None:
    module = _sanitiser()
    stream = json.dumps(document) + "\n" + json.dumps(document) + "\n"

    result = module.sanitise_capture(stream)

    assert raw not in result.content
    lines = [json.loads(line) for line in result.content.splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0] == lines[1], "the same identifier must get one placeholder in one capture"
    rules = {entry["rule"]: entry["count"] for entry in result.rules}
    assert sum(rules.values()) >= 1, rules
