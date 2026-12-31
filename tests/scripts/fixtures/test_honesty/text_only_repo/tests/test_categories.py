"""Positive text-only fixtures: every category and permitted helper shape."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import tomllib
import yaml


def _read_helper(rel: str) -> str:
    return Path(rel).read_text(encoding="utf-8")


@pytest.fixture
def local_doc() -> str:
    return Path("docs/local.md").read_text(encoding="utf-8")


def test_source_text_path_literal() -> None:
    _ = Path("src/mergecraft/cli.py").read_text(encoding="utf-8")


def test_docs_path_literal() -> None:
    _ = Path("README.md").read_text(encoding="utf-8")


def test_docs_yaml_load_of_read_text() -> None:
    _ = yaml.safe_load(Path("docs/guide.md").read_text(encoding="utf-8"))


def test_workflow_config_path_literal() -> None:
    _ = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")


def test_other_json_loads_of_open() -> None:
    with open("data.json", encoding="utf-8") as handle:
        _ = json.loads(handle.read())


def test_other_tomllib_loads_of_read_bytes() -> None:
    _ = tomllib.loads(Path("data.toml").read_bytes().decode("utf-8"))


def test_same_file_helper_reads_docs() -> None:
    assert _read_helper("docs/guide.md")


def test_imports_mergecraft_without_calling_is_counted() -> None:
    from mergecraft import cli as _cli

    _ = _cli
    _ = Path("docs/guide.md").read_text(encoding="utf-8")


def test_whitelisted_fixtures_are_counted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    request: pytest.FixtureRequest,
    repo_root: Path,
) -> None:
    _ = tmp_path, monkeypatch, capsys, request, repo_root
    _ = Path("src/mergecraft/cli.py").read_text(encoding="utf-8")


def test_same_file_fixture_reads_docs(local_doc: str) -> None:
    assert local_doc


def test_static_directory_lookup_alone_is_still_text_only() -> None:
    from mergecraft.friend.server import static_directory

    _ = (static_directory() / "src/mergecraft/friend/static/index.html").read_text(encoding="utf-8")
