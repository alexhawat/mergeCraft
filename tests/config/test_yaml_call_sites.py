"""Documents from a repository, a user or a request are read by the bounded loader.

A direct PyYAML load has no depth or size bound, so each one that stays is
listed here with the reason its input is trusted.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_PACKAGE = Path(__file__).resolve().parents[2] / "src" / "mergecraft"

_DIRECT_LOADERS = frozenset(
    {
        "compose",
        "compose_all",
        "full_load",
        "full_load_all",
        "load",
        "load_all",
        "safe_load",
        "safe_load_all",
        "unsafe_load",
        "unsafe_load_all",
    }
)

#: ``{module: (calls, why the input is trusted)}``.
_TRUSTED_INPUT = {
    "analyzers/agentsec/policy.py": (1, "rule files shipped in the package"),
    "analyzers/antislop/policy.py": (1, "rule files shipped in the package"),
    "pins.py": (2, "workflow defaults shipped with mergeCraft"),
}


def _direct_loads(source: str) -> int:
    tree = ast.parse(source)
    aliases = {"yaml"}
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases.update(
                item.asname for item in node.names if item.name == "yaml" and item.asname
            )
        elif isinstance(node, ast.ImportFrom) and node.module == "yaml":
            imported.update(
                item.asname or item.name for item in node.names if item.name in _DIRECT_LOADERS
            )
    count = 0
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr in _DIRECT_LOADERS
            and isinstance(node.value, ast.Name)
            and node.value.id in aliases
        ) or (
            isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in imported
        ):
            count += 1
    return count


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import yaml\nyaml.safe_load(text)\n", 1),
        ("import yaml as y\ny.load(text, Loader=y.SafeLoader)\n", 1),
        ("from yaml import safe_load as read\nread(text)\n", 1),
        ("import yaml\nread = yaml.safe_load\n", 1),
        ("import yaml\nyaml.safe_dump(value)\n", 0),
    ],
)
def test_the_scan_finds_each_way_to_call_pyyaml(source: str, expected: int) -> None:
    assert _direct_loads(source) == expected


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_only_shipped_files_are_read_by_a_direct_pyyaml_load() -> None:
    found = {}
    for path in sorted(_PACKAGE.rglob("*.py")):
        count = _direct_loads(path.read_text(encoding="utf-8"))
        if count:
            found[path.relative_to(_PACKAGE).as_posix()] = count

    assert found == {name: calls for name, (calls, _reason) in _TRUSTED_INPUT.items()}
