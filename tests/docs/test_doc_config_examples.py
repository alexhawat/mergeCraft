"""Every configuration-shaped YAML block in the docs validates against ``RepoSettings``.

A copy-pasteable ``.mergecraft/config.yaml`` excerpt is a promise: the schema is
``extra="forbid"`` and typed, so a stale key or a string where the model wants an
object is a configuration error for the reader. The selection below is narrow on
purpose — a mapping with at least one ``RepoSettings`` field name or alias at the
top level, and none of the workflow keys — so workflow snippets and payload
examples are not mistaken for configuration. A block whose every top-level key is
unknown cannot be told apart from a non-configuration example and is not selected;
a stale key added beside a real one is still caught.

Generated pages are skipped: their content is the generator's contract and the
generator's own tests hold it.
"""

from __future__ import annotations

import re
from typing import NamedTuple

import yaml

from mergecraft.config.settings import RepoSettings
from tests.ci.workflow_support import REPO_ROOT

_FENCE = re.compile(r"^```(?:yaml|yml)\s*$")
_WORKFLOW_KEYS = frozenset({"on", "jobs", "steps", "uses", "name"})
_MANIFEST = REPO_ROOT / "docs" / "manifest.yaml"


class _Block(NamedTuple):
    path: str
    line: int
    body: str


def _generated_pages() -> set[str]:
    data = yaml.safe_load(_MANIFEST.read_text(encoding="utf-8"))
    return {
        str(REPO_ROOT / row["path"])
        for row in data.get("pages", [])
        if isinstance(row, dict) and row.get("generator")
    }


def _known_keys() -> set[str]:
    fields = RepoSettings.model_fields
    return set(fields) | {field.alias for field in fields.values() if field.alias}


def _yaml_blocks() -> list[_Block]:
    generated = _generated_pages()
    paths = [REPO_ROOT / "README.md", *sorted((REPO_ROOT / "docs").rglob("*.md"))]
    blocks: list[_Block] = []
    for path in paths:
        relative = path.relative_to(REPO_ROOT)
        if relative.parts[:2] == ("docs", "dev"):
            continue
        if str(path) in generated:
            continue
        lines = path.read_text(encoding="utf-8").split("\n")
        index = 0
        while index < len(lines):
            if not _FENCE.match(lines[index]):
                index += 1
                continue
            start = index
            body: list[str] = []
            index += 1
            while index < len(lines) and not lines[index].startswith("```"):
                body.append(lines[index])
                index += 1
            blocks.append(_Block(str(path.relative_to(REPO_ROOT)), start + 1, "\n".join(body)))
            index += 1
    return blocks


def _config_shaped() -> list[_Block]:
    known = _known_keys()
    shaped: list[_Block] = []
    for block in _yaml_blocks():
        try:
            data = yaml.safe_load(block.body)
        except yaml.YAMLError:
            continue
        if not isinstance(data, dict) or not data:
            continue
        keys = set(data)
        if keys & _WORKFLOW_KEYS:
            continue
        if keys & known:
            shaped.append(block)
    return shaped


def test_config_example_selector_finds_the_known_blocks() -> None:
    """The selector must reach real configuration, or the scan below proves nothing."""
    shaped = _config_shaped()
    assert len(shaped) >= 20, (
        "the config-block selector found only "
        f"{len(shaped)} blocks; check the fence/keys heuristic against README and docs"
    )
    first_lines = {block.body.splitlines()[0] for block in shaped}
    assert "trust:" in first_lines
    assert "tracing:" in first_lines


def test_every_config_shaped_block_validates() -> None:
    """Each configuration-shaped block must pass ``RepoSettings.model_validate``."""
    failures: list[str] = []
    for block in _config_shaped():
        data = yaml.safe_load(block.body)
        try:
            RepoSettings.model_validate(data)
        except Exception as error:
            message = " ".join(str(error).split())[:300]
            failures.append(f"{block.path}:{block.line} ({block.body.splitlines()[0]}): {message}")
    assert not failures, (
        "configuration-shaped YAML blocks do not validate against RepoSettings:\n"
        + "\n".join(failures)
    )
