"""Architecture stage labels are enforced by import reachability.

``docs/architecture.md`` labels each pipeline stage with where it runs: the
Action, the CLI only, or deferred. The label is checked against the static
import closure of the Action entry point, so a stage cannot be moved into or
out of the Action without the page saying so.
"""

from __future__ import annotations

import ast
import importlib
import re
from pathlib import Path
from types import ModuleType

import pytest

from tests.ci.workflow_support import REPO_ROOT

ARCHITECTURE = REPO_ROOT / "docs" / "architecture.md"
SRC = REPO_ROOT / "src"

_BACKTICK = re.compile(r"`([^`]+)`")
_CITED_PATH = re.compile(r"^[a-z_][a-z0-9_]*(?:/[a-z0-9_]+)*(?:\.py|/)$")
_LABELS = {"Action", "CLI-only", "deferred"}


def _read() -> str:
    return ARCHITECTURE.read_text(encoding="utf-8")


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _stage_rows() -> list[list[str]]:
    """Return the stage table rows, header included, between its two sections."""
    text = _read()
    assert "## One run, end to end" in text, "docs/architecture.md lost its stage section"
    section = text.split("## One run, end to end", 1)[1].split("## Supporting packages", 1)[0]
    rows = [line for line in section.splitlines() if line.startswith("|")]
    assert rows, "the stage table is missing"
    return [_cells(line) for line in rows]


def _header() -> list[str]:
    return _stage_rows()[0]


def _data_rows() -> list[list[str]]:
    rows = _stage_rows()[1:]
    return [row for row in rows if not set("".join(row)) <= set("-: ")]


def _label(row: list[str]) -> str:
    return row[-1]


def _cited_paths(row: list[str]) -> list[str]:
    """Return backticked module or package paths cited anywhere in a row."""
    paths: list[str] = []
    for cell in row[:-1]:
        for token in _BACKTICK.findall(cell):
            cleaned = token.strip()
            if _CITED_PATH.match(cleaned) and cleaned not in paths:
                paths.append(cleaned)
    return paths


def _module_name(cited: str) -> str:
    path = cited[:-1] if cited.endswith("/") else cited
    if path.endswith(".py"):
        path = path[:-3]
    return "mergecraft." + path.replace("/", ".")


def _module_index(root: Path, package: str = "mergecraft") -> dict[str, Path]:
    """Map every module name below ``root/<package>`` to its file."""
    index: dict[str, Path] = {}
    package_root = root / package
    for path in package_root.rglob("*.py"):
        parts = list(path.relative_to(root).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        index[".".join(parts)] = path
    return index


def _imports_of(name: str, index: dict[str, Path]) -> set[str]:
    """Return module-level and function-level imports of one module, plus literal imports."""
    path = index.get(name)
    if path is None:
        return set()
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = _resolve(name, node.level or 0, node.module)
            found.add(base)
            found.update(f"{base}.{alias.name}" for alias in node.names if alias.name != "*")
        elif isinstance(node, ast.Call):
            func = node.func
            func_name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if func_name == "import_module" and node.args:
                value = node.args[0]
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    found.add(value.value)
    return found


def _resolve(base: str, level: int, target: str | None) -> str:
    if not level:
        return target or ""
    parts = base.split(".")
    parts = parts[: len(parts) - level]
    if target:
        parts.extend(target.split("."))
    return ".".join(parts)


def _import_closure(roots: list[str], index: dict[str, Path]) -> set[str]:
    """Static import closure from *roots*: relative imports, parents, literal dynamic roots."""
    seen: set[str] = set()
    stack = list(roots)
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        for imported in _imports_of(current, index):
            stack.append(imported)
            if imported in index:
                parts = imported.split(".")
                stack.extend(".".join(parts[:depth]) for depth in range(1, len(parts)))
    return {name for name in seen if name in index}


_ACTION_CLOSURE: set[str] | None = None
_CLI_CLOSURE: set[str] | None = None


def _action_closure() -> set[str]:
    global _ACTION_CLOSURE
    if _ACTION_CLOSURE is None:
        _ACTION_CLOSURE = _import_closure(
            ["mergecraft.main", "mergecraft.cli.gha_cmd"], _module_index(SRC)
        )
    return _ACTION_CLOSURE


def _cli_closure() -> set[str]:
    global _CLI_CLOSURE
    if _CLI_CLOSURE is None:
        from mergecraft.cli.command_catalog import COMMANDS

        roots = [f"mergecraft.cli.{entry.module}" for entry in COMMANDS.values()]
        roots.append("mergecraft.cli.app")
        _CLI_CLOSURE = _import_closure(roots, _module_index(SRC))
    return _CLI_CLOSURE


def _in_closure(cited: str, closure: set[str]) -> bool:
    module = _module_name(cited)
    if cited.endswith("/"):
        return any(name == module or name.startswith(f"{module}.") for name in closure)
    return module in closure


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_every_stage_row_has_a_runs_in_label() -> None:
    """The stage table carries a 'Runs in' column with one of the three labels."""
    assert "Runs in" in _header(), "the stage table has no 'Runs in' column"
    bad = [row[0] for row in _data_rows() if _label(row) not in _LABELS]
    assert not bad, f"rows without a valid 'Runs in' label: {bad}"


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_action_rows_are_reachable() -> None:
    """Every module a stage says the Action runs is in the Action's import closure."""
    assert "Runs in" in _header(), "the stage table has no 'Runs in' column"
    closure = _action_closure()
    problems = [
        f"{row[0]!r} says Action runs {cited}"
        for row in _data_rows()
        if _label(row) == "Action"
        for cited in _cited_paths(row)
        if not _in_closure(cited, closure)
    ]
    assert not problems, problems


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_cli_only_rows_are_unreachable_from_the_action() -> None:
    """A CLI-only stage is outside the Action closure and inside the CLI's."""
    action = _action_closure()
    cli = _cli_closure()
    rows = [row for row in _data_rows() if _label(row) == "CLI-only"]
    problems = [
        f"{row[0]!r}: {cited} {'runs in the Action' if _in_closure(cited, action) else ''}"
        f"{'' if _in_closure(cited, cli) else ' is unreachable from every CLI command'}"
        for row in rows
        for cited in _cited_paths(row)
        if _in_closure(cited, action) or not _in_closure(cited, cli)
    ]
    assert rows, "no stage row is labelled CLI-only"
    assert not problems, problems


def _function_names(row: list[str]) -> list[str]:
    names: list[str] = []
    for cell in row[:-1]:
        for token in _BACKTICK.findall(cell):
            cleaned = token.strip()
            if re.fullmatch(r"_?[a-z][a-z0-9_]*", cleaned) and "_" in cleaned:
                names.append(cleaned)
    return names


def _import_cited_module(cited: str) -> ModuleType:
    return importlib.import_module(_module_name(cited))


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_deferred_rows_name_their_switch() -> None:
    """A deferred stage names the switch that keeps it off."""
    rows = [row for row in _data_rows() if _label(row) == "deferred"]
    problems: list[str] = []
    for row in rows:
        cited = _cited_paths(row)
        functions = _function_names(row)
        if not cited:
            problems.append(f"{row[0]!r} cites no module")
            continue
        if not functions:
            problems.append(f"{row[0]!r} cites no switch")
            continue
        module = _import_cited_module(cited[0])
        problems.extend(
            f"{module.__name__} has no {name}" for name in functions if not hasattr(module, name)
        )
    assert rows, "no stage row is labelled deferred"
    assert not problems, problems


def test_deferred_screenshots_switch_stays_off() -> None:
    """The documented screenshot switch returns False for a default spec."""
    from mergecraft.verify.models import VerificationInput
    from mergecraft.verify.runner import _screenshots_allowed

    spec = VerificationInput.model_construct()
    assert _screenshots_allowed(spec) is False


def _write_fixture_package(root: Path) -> None:
    package = root / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "main.py").write_text(
        "def run():\n    from . import helper  # function-level import\n",
        encoding="utf-8",
    )
    (package / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")


def test_reachability_helper_sees_function_level_imports(tmp_path: Path) -> None:
    """The closure helper follows imports made inside a function body."""
    _write_fixture_package(tmp_path)
    closure = _import_closure(["pkg.main"], _module_index(tmp_path, package="pkg"))
    assert "pkg.helper" in closure
