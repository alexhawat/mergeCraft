"""Find potential pytest consumers without importing code from a pull request."""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from pathlib import Path


def _module(path: Path) -> str:
    parts = path.with_suffix("").parts
    if parts[0] == "src":
        parts = parts[1:]
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def imports(path: Path, source: bytes) -> set[str]:
    """Collect absolute and package-relative imports, including conditional imports."""
    package = _module(path.parent / "__init__.py").split(".")
    dependencies: set[str] = set()
    # Expressions cannot contain import statements. Skip their subtrees.
    pending: list[ast.AST] = [ast.parse(source, filename=str(path))]
    while pending:
        node = pending.pop()
        pending.extend(
            child for child in ast.iter_child_nodes(node) if not isinstance(child, ast.expr)
        )
        if isinstance(node, ast.Import):
            dependencies.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            parts = package[: len(package) + 1 - node.level] if node.level else []
            if node.module:
                parts.append(node.module)
            prefix = ".".join(parts)
            dependencies.add(prefix)
            dependencies.update(f"{prefix}.{item.name}" for item in node.names)
    # Importing a submodule executes each package initializer.
    for name in tuple(dependencies):
        while "." in name:
            name = name.rsplit(".", 1)[0]
            dependencies.add(name)
    # Script loaders and subprocess invocations often use a path literal.
    for stem in re.findall(rb"\b([a-zA-Z_]\w*)\.py\b", source):
        dependencies.add("scripts." + stem.decode("ascii"))
    return dependencies


def build_graph() -> dict[str, set[str]]:
    """Map import names to direct consumers, including inherited pytest fixtures."""
    graph: dict[str, set[str]] = defaultdict(set)
    for root in ("src/mergecraft", "scripts", "evals", "tests"):
        for path in Path(root).rglob("*.py"):
            if path.is_symlink() or "fixtures" in path.parts:
                continue
            dependencies = imports(path, path.read_bytes())
            if root == "tests":
                dependencies.update(_module(p / "conftest.py") for p in path.parents if p.parts)
            for name in dependencies:
                graph[name].add(str(path))
    return graph


def consumers(path: str, graph: dict[str, set[str]]) -> set[str]:
    """Return all reachable test modules, even through cyclic imports."""
    pending = [path]
    seen: set[str] = set()
    tests: set[str] = set()
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        file = Path(current)
        if current.startswith("tests/") and (file.match("test_*.py") or file.match("*_test.py")):
            tests.add(current)
        pending.extend(graph.get(_module(file), ()))
        if current.startswith("scripts/"):
            pending.extend(graph.get(file.stem, ()))
    return tests
