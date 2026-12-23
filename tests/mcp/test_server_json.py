"""MP1.4 — generated ``server.json`` contracts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tests.ci.workflow_support import REPO_ROOT
from tests.docs.support import ci_steps, load_script_module

if TYPE_CHECKING:
    import pytest

_SCHEMA_PATH = REPO_ROOT / "tests" / "fixtures" / "mcp" / "server.schema.2025-12-11.json"
_SERVER_JSON = REPO_ROOT / "server.json"
_RUNTIME_TOOL_SAMPLES = ("push_branch", "checkout_pr")


def _load_schema() -> dict[str, Any]:
    assert _SCHEMA_PATH.is_file(), f"missing vendored schema {_SCHEMA_PATH.relative_to(REPO_ROOT)}"
    return json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))


def _validate_server_json(data: dict[str, Any]) -> None:
    import jsonschema

    jsonschema.validate(instance=data, schema=_load_schema())


def test_server_json_exists_and_matches_schema() -> None:
    assert _SERVER_JSON.is_file(), "repo-root server.json missing (MP4)"
    data = json.loads(_SERVER_JSON.read_text(encoding="utf-8"))
    _validate_server_json(data)


def test_server_json_name_is_io_github_alexhawat_mergecraft() -> None:
    data = json.loads(_SERVER_JSON.read_text(encoding="utf-8"))
    assert data.get("name") == "io.github.alexhawat/mergecraft"


def test_server_json_package_is_pypi_and_stdio_public() -> None:
    data = json.loads(_SERVER_JSON.read_text(encoding="utf-8"))
    packages = data.get("packages")
    assert isinstance(packages, list), data
    assert packages, data
    pkg = packages[0]
    assert pkg.get("registryType") == "pypi"
    assert pkg.get("identifier") == "mergecraft-action"
    transport = pkg.get("transport") or {}
    assert transport.get("type") == "stdio"
    package_args = pkg.get("packageArguments") or []
    command_text = json.dumps(package_args)
    assert "mcp" in command_text
    assert "public" in command_text
    assert "stdio" in command_text


def test_server_json_package_arguments_not_under_transport_args() -> None:
    data = json.loads(_SERVER_JSON.read_text(encoding="utf-8"))
    pkg = data["packages"][0]
    transport = pkg.get("transport") or {}
    assert "args" not in transport, transport
    package_args = pkg.get("packageArguments")
    assert isinstance(package_args, list), pkg
    positional_values = [
        item["value"]
        for item in package_args
        if isinstance(item, dict) and item.get("type") == "positional"
    ]
    named_args = {
        item["name"]: item.get("value")
        for item in package_args
        if isinstance(item, dict) and item.get("type") == "named"
    }
    assert positional_values == ["mcp", "serve"], package_args
    assert named_args.get("--role") == "public", package_args
    assert named_args.get("--transport") == "stdio", package_args


def test_server_json_does_not_advertise_runtime_tool_names() -> None:
    data = json.loads(_SERVER_JSON.read_text(encoding="utf-8"))
    blob = json.dumps(data)
    assert _RUNTIME_TOOL_SAMPLES
    for name in _RUNTIME_TOOL_SAMPLES:
        assert name not in blob


def test_make_mcp_server_json_check_in_ci_steps() -> None:
    assert "mcp-server-json-check" in ci_steps()


def test_generator_check_detects_drift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The drift gate fails on a stale manifest, and passes on a fresh one.

    The check runs against copies in ``tmp_path``, never the working tree: the
    previous version rewrote the repository's ``server.json`` for the duration
    of a subprocess, which another test reading that file could observe under
    parallel execution and fail on a manifest that was not theirs.
    """
    gen = load_script_module("scripts/gen_mcp_server_json.py")
    assert hasattr(gen, "main"), gen
    assert _SERVER_JSON.is_file(), "server.json must exist before drift check"

    server_copy = tmp_path / "server.json"
    tools_copy = tmp_path / "mcp-tools.md"
    server_copy.write_text(_SERVER_JSON.read_text(encoding="utf-8"), encoding="utf-8")
    tools_copy.write_text(gen.MCP_TOOLS_MD_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    # ``_check_or_write`` reports a path relative to ``REPO_ROOT``, so the
    # patched root keeps the copies addressable while the real tree stays
    # untouched.
    monkeypatch.setattr(gen, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(gen, "SERVER_JSON_PATH", server_copy)
    monkeypatch.setattr(gen, "MCP_TOOLS_MD_PATH", tools_copy)

    assert gen.main(["--check"]) == 0, "premise: the copies start in sync with the render"

    original = server_copy.read_text(encoding="utf-8")
    server_copy.write_text(
        original.replace("mergecraft-action", "mergecraft-action-drift", 1),
        encoding="utf-8",
    )
    assert gen.main(["--check"]) != 0, "a drifted manifest must fail the check"
