"""Every config document either loads within fixed bounds or is a ``ConfigParseError``.

The cases go through the public config loaders. An error names the file and the
position, never the text of a value.
"""

from __future__ import annotations

import tomllib
import tracemalloc
from pathlib import Path

import pytest
from packaging.requirements import Requirement

from mergecraft.config.io import load_config_dict
from mergecraft.config.settings import load_repo_settings
from mergecraft.config.yaml_unique import ConfigParseError, safe_load_unique

_REPO = Path(__file__).resolve().parents[2]
_MIB = 1024 * 1024
#: The deepest nesting a document may have.
_DEPTH = 64


def _nested(levels: int) -> str:
    return "[" * levels + "]" * levels


def _merge_chain(levels: int, width: int) -> str:
    lines = ["m0: &m0 {alpha: 1}"]
    for level in range(1, levels):
        aliases = ", ".join([f"*m{level - 1}"] * width)
        lines.append(f"m{level}: &m{level} {{<<: [{aliases}]}}")
    return "\n".join(lines) + "\n"


def _merge_table(size: int) -> str:
    keys = ", ".join(f"k{index}: 1" for index in range(size))
    return f"base: &base {{{keys}}}\nrows:\n" + "- <<: *base\n" * size


UNPARSEABLE = [
    pytest.param("shell: 2026-13-45\n", "line 1, column 8", id="date"),
    pytest.param("ok: 1\nshell: " + "9" * 5000 + "\n", "line 2, column 8", id="integer"),
    pytest.param('shell: !!int ""\n', "line 1, column 8", id="empty-integer"),
    pytest.param("shell: !!bool canary\n", "line 1, column 8", id="boolean"),
    pytest.param("shell: !!timestamp canary\n", "line 1, column 8", id="timestamp"),
    pytest.param('shell: "canary \\ud800"\n', "line 1, column 8", id="surrogate"),
    pytest.param("shell: [canary\n", "line 2, column 1", id="syntax"),
]

OVER_LIMIT = [
    pytest.param("a: " + _nested(600) + "\n", id="sequences"),
    pytest.param("a: " + "{a: " * 600 + "1" + "}" * 600 + "\n", id="mappings"),
    pytest.param(f"a: &a {_nested(40)}\nb: {'[' * 40}*a{']' * 40}\n", id="depth-through-alias"),
    pytest.param(_merge_chain(8, 8), id="merge-chain"),
    pytest.param(_merge_table(1100), id="merge-table"),
]


def _load_error(path: Path, *, layered: bool) -> str:
    if layered:
        with pytest.raises(ConfigParseError) as caught:
            load_repo_settings(path=path, load_learnings_files=False)
    else:
        with pytest.raises(ConfigParseError) as caught:
            load_config_dict(path)
    return str(caught.value)


@pytest.mark.parametrize("layered", [True, False], ids=["settings", "mapping"])
@pytest.mark.parametrize(("text", "position"), UNPARSEABLE)
def test_an_unparseable_value_names_the_file_and_the_position(
    tmp_path: Path, text: str, position: str, layered: bool
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")

    message = _load_error(path, layered=layered)

    assert str(path) in message
    assert position in message
    assert "canary" not in message
    assert "999" not in message


@pytest.mark.parametrize("text", OVER_LIMIT)
def test_a_document_over_a_limit_is_refused_within_bounds(tmp_path: Path, text: str) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")

    tracemalloc.start()
    try:
        message = _load_error(path, layered=False)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert str(path) in message
    assert peak < 32 * _MIB


def test_reading_stops_at_the_first_collection_past_the_limit() -> None:
    """The rest of the document, here never closed, is not read at all."""
    with pytest.raises(ConfigParseError, match="too deeply"):
        safe_load_unique("[" * (_DEPTH + 1))


def test_nesting_at_the_limit_still_loads() -> None:
    value = safe_load_unique(_nested(_DEPTH))

    depth = 0
    while value is not None:
        depth += 1
        value = value[0] if value else None
    assert depth == _DEPTH


def test_an_earlier_merged_mapping_wins_over_a_later_one() -> None:
    loaded = safe_load_unique(
        "first: &first {modelChain: one}\n"
        "second: &second {modelChain: two, role: reviewer}\n"
        "agent: {<<: [*first, *second]}\n"
        "own: {<<: *first, modelChain: three}\n"
    )

    assert loaded["agent"] == {"modelChain": "one", "role": "reviewer"}
    assert loaded["own"] == {"modelChain": "three"}


@pytest.mark.parametrize("version", ["6.0.3", "6.0.4"])
def test_the_declared_pyyaml_range_leaves_out_unsuitable_releases(version: str) -> None:
    """6.0.3 expands merge chains without a bound; 6.0.4 lets a later merge win."""
    project = tomllib.loads((_REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = [Requirement(item) for item in project["dependencies"]]
    pyyaml = next(item for item in declared if item.name == "pyyaml")

    assert not pyyaml.specifier.contains(version)
