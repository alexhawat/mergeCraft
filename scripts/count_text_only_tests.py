#!/usr/bin/env python3
"""Count tests that only read repository files (AST, deterministic, no test imports).

A test is text-only when its body, or a helper or fixture defined in the same
file that it calls by name, reads a file (``read_text``, ``read_bytes``, ``open``,
``json``/``yaml``/``tomllib`` loads of such), and none of them calls a name
imported from ``mergecraft``, a module under ``scripts/``, ``subprocess``,
``CliRunner.invoke``, ``runpy`` or ``importlib``, and it takes no fixture defined
outside the file other than ``tmp_path``, ``monkeypatch``, ``capsys``,
``request`` and the repository-root fixture.

Categories come from the string literals of the paths read: ``source-text``
(``.py``, ``src/``, ``scripts/``), ``docs`` (``.md``, ``llms``, ``docs/``),
``workflow-config`` (``.github/``, ``action.yml``, ``Makefile``,
``pyproject.toml``, ``docker/``) and ``other``. ``source-text`` and ``other`` are
ratcheted through ``scripts/text_only_tests_baseline.json``; ``--prune`` is its
only writer and never adds a fingerprint to an existing baseline.

Module: scripts.count_text_only_tests
Depends: argparse, ast, collections, dataclasses, json, pathlib, re, sys

Exports:
    TextOnlyTest — one counted test with its path, name and category.
    scan_text_only — scan ``<root>/tests`` without importing any test module.
    summarize — counts by category plus the ratcheted total.
    main — CLI entry (``--summary``, ``--prune``, ``--json``).
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TESTS = REPO / "tests"
BASELINE_PATH = REPO / "scripts" / "text_only_tests_baseline.json"

WHITELIST_FIXTURES = frozenset(
    {"tmp_path", "monkeypatch", "capsys", "request", "repo_root", "repository_root"}
)
READ_ATTRS = frozenset({"read_text", "read_bytes", "open"})
_OPEN_MODULES = frozenset({"builtins", "bz2", "codecs", "gzip", "io", "lzma", "tarfile"})
PATH_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("source-text", (".py", "src/", "scripts/")),
    ("docs", (".md", "llms", "docs/")),
    ("workflow-config", (".github/", "action.yml", "Makefile", "pyproject.toml", "docker/")),
)
RATCHETED_CATEGORIES = frozenset({"source-text", "other"})
_ALLOW_TEXT_ONLY = re.compile(r"#\s*honesty:\s*allow\s+text-only\s+\S+", re.IGNORECASE)
_EXCLUDED_IMPORT_ROOTS = frozenset({"mergecraft", "scripts", "subprocess", "runpy", "importlib"})
# Locating the shipped static directory is a path lookup, not product behaviour.
_NON_PRODUCT_CALL_NAMES = frozenset({"static_directory"})


@dataclass(frozen=True)
class TextOnlyTest:
    """One text-only test found by the AST scan."""

    path: str
    name: str
    category: str

    @property
    def fingerprint(self) -> str:
        """Stable baseline key ``path::test``."""
        return f"{self.path}::{self.name}"


def _dotted(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _parse(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError):
        return None


def _fixture_functions(
    tree: ast.Module,
) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    fixtures: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            target = dec.func if isinstance(dec, ast.Call) else dec
            if _dotted(target) not in {"fixture", "pytest.fixture", "pytest_asyncio.fixture"}:
                continue
            fixtures[node.name] = node
            if isinstance(dec, ast.Call):
                for kw in dec.keywords:
                    if (
                        kw.arg == "name"
                        and isinstance(kw.value, ast.Constant)
                        and isinstance(kw.value.value, str)
                    ):
                        fixtures[kw.value.value] = node
    return fixtures


def _fixture_names(tree: ast.Module) -> set[str]:
    return set(_fixture_functions(tree))


def _collect_external_fixtures(root: Path) -> set[str]:
    tests_root = root / "tests"
    fixtures: set[str] = set()
    if not tests_root.is_dir():
        return fixtures
    for path in sorted(tests_root.rglob("*.py")):
        rel_parts = path.relative_to(tests_root).parts
        if path.name != "conftest.py" and "support" not in rel_parts:
            continue
        tree = _parse(path)
        if tree is not None:
            fixtures |= _fixture_names(tree)
    return fixtures


def _imported_exclusions(tree: ast.Module) -> tuple[set[str], bool]:
    excluded: set[str] = set()
    has_cli_runner = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in _EXCLUDED_IMPORT_ROOTS:
                    excluded.add(alias.asname or root)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root = mod.split(".")[0]
            if root in _EXCLUDED_IMPORT_ROOTS:
                for alias in node.names:
                    if alias.name != "*" and alias.name not in _NON_PRODUCT_CALL_NAMES:
                        excluded.add(alias.asname or alias.name)
            if mod == "typer.testing":
                for alias in node.names:
                    if alias.name == "CliRunner":
                        has_cli_runner = True
    return excluded, has_cli_runner


def _function_defs(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    return {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _call_closure(
    tree: ast.Module, test: ast.FunctionDef | ast.AsyncFunctionDef
) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    defs = _function_defs(tree)
    fixtures = _fixture_functions(tree)
    seen: set[str] = {test.name}
    order: list[ast.FunctionDef | ast.AsyncFunctionDef] = [test]
    stack: list[ast.FunctionDef | ast.AsyncFunctionDef] = [test]
    for arg in [*test.args.posonlyargs, *test.args.args, *test.args.kwonlyargs]:
        fixture = fixtures.get(arg.arg)
        if fixture is not None and fixture.name not in seen:
            seen.add(fixture.name)
            order.append(fixture)
            stack.append(fixture)
    while stack:
        fn = stack.pop()
        for node in ast.walk(fn):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in defs
            ):
                callee = node.func.id
                if callee not in seen:
                    seen.add(callee)
                    order.append(defs[callee])
                    stack.append(defs[callee])
    return order


def _open_mode_is_read_only(node: ast.Call, *, mode_index: int) -> bool:
    mode_node: ast.expr | None = None
    if len(node.args) > mode_index:
        mode_node = node.args[mode_index]
    for kw in node.keywords:
        if kw.arg == "mode":
            mode_node = kw.value
    if isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str):
        mode = mode_node.value
        return "r" in mode or "+" in mode
    return True


def _is_read_call(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Name) and func.id == "open":
        return _open_mode_is_read_only(node, mode_index=1)
    if isinstance(func, ast.Attribute) and func.attr == "open":
        # ``io.open(file, mode)`` takes the file first; ``Path.open(mode)`` does not.
        module = isinstance(func.value, ast.Name) and func.value.id in _OPEN_MODULES
        return _open_mode_is_read_only(node, mode_index=1 if module else 0)
    return isinstance(func, ast.Attribute) and func.attr in READ_ATTRS


def _has_read(functions: list[ast.FunctionDef | ast.AsyncFunctionDef]) -> bool:
    for fn in functions:
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            if _is_read_call(node):
                return True
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in {"load", "loads", "safe_load", "safe_load_all"}
                and any(
                    isinstance(inner, ast.Call) and _is_read_call(inner)
                    for arg in [*node.args, *(kw.value for kw in node.keywords)]
                    for inner in ast.walk(arg)
                )
            ):
                return True
    return False


def _is_non_product_call(name: str) -> bool:
    """True when *name* only locates assets, not product behaviour."""
    return name.rsplit(".", 1)[-1] in _NON_PRODUCT_CALL_NAMES


def _uses_excluded(
    functions: list[ast.FunctionDef | ast.AsyncFunctionDef],
    excluded: set[str],
    has_cli_runner: bool,
) -> bool:
    for fn in functions:
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            name = _dotted(node.func)
            if (
                name is not None
                and not _is_non_product_call(name)
                and name.split(".")[0] in excluded
            ):
                return True
            if (
                has_cli_runner
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "invoke"
            ):
                return True
    return False


def _fixture_params_violation(
    test: ast.FunctionDef | ast.AsyncFunctionDef,
    external_fixtures: set[str],
    same_file_fixtures: set[str],
) -> str | None:
    params = [arg.arg for arg in [*test.args.posonlyargs, *test.args.args, *test.args.kwonlyargs]]
    for param in params:
        if param in {"self", "cls"}:
            continue
        if param in WHITELIST_FIXTURES or param in same_file_fixtures:
            continue
        if param in external_fixtures:
            return param
    return None


def _names_loaded(node: ast.AST) -> set[str]:
    return {
        item.id
        for item in ast.walk(node)
        if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Load)
    }


def _referenced_strings(
    tree: ast.Module, functions: list[ast.FunctionDef | ast.AsyncFunctionDef]
) -> list[str]:
    strings: list[str] = []
    used_names: set[str] = set()
    for fn in functions:
        used_names |= _names_loaded(fn)
        for node in ast.walk(fn):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                strings.append(node.value)
    module_assigns: dict[str, ast.expr] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    module_assigns[target.id] = node.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.value is not None
        ):
            module_assigns[node.target.id] = node.value
    changed = True
    while changed:
        changed = False
        for name, value in module_assigns.items():
            if name in used_names:
                new = _names_loaded(value) - used_names
                if new:
                    used_names |= new
                    changed = True
    for name, value in module_assigns.items():
        if name in used_names:
            for node in ast.walk(value):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    strings.append(node.value)
    return strings


def _category(strings: list[str]) -> str:
    relevant = [item for item in strings if item]
    for category, patterns in PATH_PATTERNS:
        if any(any(pattern in item for pattern in patterns) for item in relevant):
            return category
    return "other"


def _def_line_allows_text_only(source_lines: list[str], line_no: int) -> bool:
    if 0 < line_no <= len(source_lines):
        return _ALLOW_TEXT_ONLY.search(source_lines[line_no - 1]) is not None
    return False


def _test_functions(tree: ast.Module) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    found: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test_"
        ):
            found.append((node.name, node))
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for member in node.body:
                if isinstance(
                    member, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and member.name.startswith("test_"):
                    found.append((f"{node.name}::{member.name}", member))
    return found


def scan_text_only(root: Path | None = None) -> list[TextOnlyTest]:
    """Return every text-only test under ``<root>/tests`` (AST only, sorted)."""
    base = root or REPO
    tests_root = base / "tests"
    if not tests_root.is_dir():
        return []
    external_fixtures = _collect_external_fixtures(base)
    records: list[TextOnlyTest] = []
    for path in sorted(tests_root.rglob("*.py")):
        rel_to_tests = path.relative_to(tests_root)
        if "fixtures" in rel_to_tests.parts or path.name == "conftest.py":
            continue
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=rel_to_tests.as_posix())
        except (OSError, SyntaxError):
            continue
        rel = path.relative_to(base).as_posix()
        source_lines = source.splitlines()
        excluded, has_cli_runner = _imported_exclusions(tree)
        same_file_fixtures = _fixture_names(tree)
        for name, fn in _test_functions(tree):
            if _def_line_allows_text_only(source_lines, fn.lineno):
                continue
            closure = _call_closure(tree, fn)
            if not _has_read(closure):
                continue
            if _uses_excluded(closure, excluded, has_cli_runner):
                continue
            if _fixture_params_violation(fn, external_fixtures, same_file_fixtures) is not None:
                continue
            category = _category(_referenced_strings(tree, closure))
            records.append(TextOnlyTest(path=rel, name=name, category=category))
    return sorted(records, key=lambda item: item.fingerprint)


def summarize(tests: list[TextOnlyTest]) -> dict[str, int]:
    """Return category counts, the total and the ratcheted (source-text + other) count."""
    counts = Counter(item.category for item in tests)
    total = len(tests)
    ratcheted = sum(counts.get(category, 0) for category in RATCHETED_CATEGORIES)
    return {
        "total": total,
        "source-text": counts.get("source-text", 0),
        "docs": counts.get("docs", 0),
        "workflow-config": counts.get("workflow-config", 0),
        "other": counts.get("other", 0),
        "ratcheted": ratcheted,
    }


def _load_baseline_fingerprints(path: Path) -> set[str] | None:
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get("fingerprints", [])
    if not isinstance(entries, list):
        raise ValueError("text-only baseline fingerprints must be a list")
    return {str(item) for item in entries if isinstance(item, str)}


def prune_baseline(path: Path = BASELINE_PATH, *, root: Path | None = None) -> int:
    """Rewrite the baseline from the full scan, dropping stale entries only."""
    current = sorted(
        item.fingerprint for item in scan_text_only(root) if item.category in RATCHETED_CATEGORIES
    )
    existing = _load_baseline_fingerprints(path)
    if existing is None:
        kept = current
    else:
        current_set = set(current)
        kept = sorted(fingerprint for fingerprint in existing if fingerprint in current_set)
    payload = {"total": len(kept), "fingerprints": kept}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    removed = 0 if existing is None else len(existing) - len(kept)
    print(
        f"text-only baseline: kept {len(kept)}, removed {removed} stale entries in {path}",
        file=sys.stderr,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Print the category counts and the reviewer-style total.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the summary as JSON.",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="Rewrite scripts/text_only_tests_baseline.json from the full scan (drops only).",
    )
    args = parser.parse_args(argv)
    if args.prune:
        return prune_baseline(BASELINE_PATH, root=REPO)
    tests = scan_text_only(REPO)
    summary = summarize(tests)
    if args.json:
        print(json.dumps(summary, indent=2))
        return 0
    print(f"text-only tests total: {summary['total']}")
    for category in ("source-text", "docs", "workflow-config", "other"):
        print(f"  {category}: {summary[category]}")
    print(f"  ratcheted (source-text + other): {summary['ratcheted']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
