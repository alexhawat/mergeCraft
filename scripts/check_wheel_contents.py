#!/usr/bin/env python3
"""Check the built wheel against the static import closure of its entry points (D6).

The roots are ``mergecraft.cli.entrypoint``, the module of every ``COMMANDS``
entry that is not excluded, the MCP server entry points, ``mergecraft.harbor.agent``
while the ``harbor`` extra exists, and the installed ``python -m mergecraft``
entry plus the runtime resource/subprocess modules the commands reach. Every
module in the closure must be in the wheel, and no module outside it may be.

Exports:
    compute_closure — Static import closure of *roots* within a package directory.
    real_tree_closure — Closure for this repository's installed entry points.
    wheel_modules — Python module names present in a wheel.
    check_wheel — Return mismatch diagnostics for one wheel.
    main — CLI entry; exit 0 when the wheel matches the closure.
"""

from __future__ import annotations

import argparse
import ast
import sys
import tomllib
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]
_PACKAGE_ROOT = REPO_ROOT / "src" / "mergecraft"


def _modules(package_root: Path, package_name: str) -> dict[str, Path]:
    modules: dict[str, Path] = {}
    parent = package_root.parent
    for path in sorted(package_root.rglob("*.py")):
        relative = path.relative_to(parent).with_suffix("")
        parts = list(relative.parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        module = ".".join(parts)
        if module == package_name:
            continue
        modules[module] = path
    package_init = package_root / "__init__.py"
    if package_init.is_file():
        modules[package_name] = package_init
    return modules


def _find_spec_guards(test: ast.expr) -> set[str]:
    """Return module names guarded by ``if find_spec("module") is not None:``."""
    if not isinstance(test, ast.Compare):
        return set()
    if len(test.ops) != 1 or len(test.comparators) != 1:
        return set()
    if not isinstance(test.ops[0], ast.IsNot):
        return set()
    comparator = test.comparators[0]
    if not (isinstance(comparator, ast.Constant) and comparator.value is None):
        return set()
    call = test.left
    if not isinstance(call, ast.Call) or len(call.args) != 1 or call.keywords:
        return set()
    function = call.func
    is_find_spec = (isinstance(function, ast.Name) and function.id == "find_spec") or (
        isinstance(function, ast.Attribute) and function.attr == "find_spec"
    )
    if not is_find_spec:
        return set()
    argument = call.args[0]
    if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
        return {argument.value}
    return set()


class _ImportCollector(ast.NodeVisitor):
    """Collect imports, skipping those under a matching ``find_spec`` guard."""

    def __init__(self, package: str, package_name: str, known: set[str]) -> None:
        self.package = package
        self.package_name = package_name
        self.known = known
        self.guards: list[set[str]] = []
        self.found: set[str] = set()

    def _is_guarded(self, target: str) -> bool:
        return any(
            target == guarded or target.startswith(f"{guarded}.")
            for guard in self.guards
            for guarded in guard
        )

    def _record(self, target: str, aliases: tuple[str, ...] = ()) -> None:
        if target and not self._is_guarded(target):
            self.found.add(target)
        for alias in aliases:
            candidate = f"{target}.{alias}" if target else alias
            if candidate in self.known and not self._is_guarded(candidate):
                self.found.add(candidate)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if not self._is_guarded(alias.name):
                self.found.add(alias.name)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level:
            base = self.package.split(".")
            if node.level > 1:
                base = base[: -(node.level - 1)]
            target = ".".join(base + ([node.module] if node.module else []))
        else:
            target = node.module or ""
        self._record(target, tuple(alias.name for alias in node.names))

    def visit_If(self, node: ast.If) -> None:
        guarded = _find_spec_guards(node.test)
        if not guarded:
            self.generic_visit(node)
            return
        self.visit(node.test)
        self.guards.append(guarded)
        for statement in node.body:
            self.visit(statement)
        self.guards.pop()
        for statement in node.orelse:
            self.visit(statement)


def _imports(path: Path, module: str, package_name: str, known: set[str]) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = module if path.name == "__init__.py" else module.rsplit(".", 1)[0]
    collector = _ImportCollector(package, package_name, known)
    collector.visit(tree)
    return {
        item
        for item in collector.found
        if item.startswith(package_name) and not collector._is_guarded(item)
    }


def _enqueue_with_ancestors(
    module: str, closure: set[str], known: dict[str, Path], pending: list[str]
) -> None:
    parts = module.split(".")
    for end in range(1, len(parts) + 1):
        ancestor = ".".join(parts[:end])
        if ancestor in known and ancestor not in closure:
            closure.add(ancestor)
            pending.append(ancestor)


def compute_closure(
    package_root: Path, roots: Iterable[str], package_name: str = "mergecraft"
) -> set[str]:
    """Return every module reachable from *roots* through static imports."""
    known = _modules(package_root, package_name)
    closure: set[str] = set()
    pending: list[str] = []
    for root in roots:
        if root in known:
            _enqueue_with_ancestors(root, closure, known, pending)
    while pending:
        module = pending.pop()
        for dependency in _imports(known[module], module, package_name, set(known)):
            if dependency in known:
                _enqueue_with_ancestors(dependency, closure, known, pending)
    return closure


def _excluded_command_modules(repo_root: Path) -> set[str]:
    data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    wheel = data.get("tool", {}).get("hatch", {}).get("build", {}).get("targets", {})
    entries = wheel.get("wheel", {}).get("exclude", [])
    modules: set[str] = set()
    prefix = "src/mergecraft/"
    for entry in entries:
        if isinstance(entry, str) and entry.startswith(prefix) and entry.endswith(".py"):
            modules.add("mergecraft." + entry[len(prefix) : -3].replace("/", "."))
    return modules


def real_tree_closure(repo_root: Path = REPO_ROOT) -> set[str]:
    """Return the import closure of this repository's installed entry points."""
    from mergecraft.cli.command_catalog import COMMANDS

    excluded = _excluded_command_modules(repo_root)
    roots = {
        "mergecraft.cli.entrypoint",
        "mergecraft.mcp.server",
        "mergecraft.mcp.stdio",
        "mergecraft.harbor.agent",
        # Installed `python -m mergecraft` entry and the package-resource /
        # subprocess modules the installed commands invoke by string name.
        "mergecraft.__main__",
        "mergecraft.data",
        "mergecraft.analyzers.egress_bridge",
        # Documented for import by consumers (docs/agents-sdk.md); no command uses it.
        "mergecraft.agents_sdk.mcp_stdio",
    }
    for entry in COMMANDS.values():
        module = f"mergecraft.cli.{entry.module}"
        if module not in excluded:
            roots.add(module)
    return compute_closure(repo_root / "src" / "mergecraft", roots)


def wheel_modules(wheel: Path, package_name: str = "mergecraft") -> set[str]:
    """Return the module names under *package_name* stored in *wheel*."""
    prefix = f"{package_name}/"
    modules: set[str] = set()
    with zipfile.ZipFile(wheel) as archive:
        for name in archive.namelist():
            if not name.startswith(prefix) or not name.endswith(".py"):
                continue
            relative = name[len(prefix) : -3].replace("/", ".")
            if relative == "__init__" or relative.endswith(".__init__"):
                relative = relative[: -len("__init__")].rstrip(".")
            modules.add(f"{package_name}.{relative}" if relative else package_name)
    return modules


def check_wheel(
    wheel: Path,
    package_root: Path,
    roots: Iterable[str],
    package_name: str = "mergecraft",
) -> list[str]:
    """Return diagnostics for missing reachable modules and unexpected extras."""
    closure = compute_closure(package_root, roots, package_name=package_name)
    present = wheel_modules(wheel, package_name=package_name)
    errors = [
        f"{module}: module is in the wheel but outside the import closure"
        for module in sorted(present - closure)
    ]
    errors.extend(
        f"{module}: reachable module is missing from the wheel"
        for module in sorted(closure - present)
    )
    return errors


def _default_root(repo_root: Path) -> tuple[Path, set[str]]:
    return repo_root / "src" / "mergecraft", real_tree_closure(repo_root)


def main(argv: list[str] | None = None) -> int:
    """Exit 1 when a wheel does not match the closure of the installed entry points."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheels", nargs="*", type=Path, help="Wheel file(s) to inspect")
    args = parser.parse_args(argv)
    wheels = list(args.wheels)
    if not wheels:
        wheels = sorted((REPO_ROOT / "dist").glob("*.whl"))
    if not wheels:
        print("check-wheel-contents: no wheel found (run `make build`)", file=sys.stderr)
        return 1
    package_root, roots = _default_root(REPO_ROOT)
    failed = False
    for wheel in wheels:
        errors = check_wheel(wheel, package_root, roots)
        for error in errors:
            print(f"check-wheel-contents: {wheel.name}: {error}", file=sys.stderr)
        failed = failed or bool(errors)
        if not errors:
            print(f"check-wheel-contents OK: {wheel.name}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
