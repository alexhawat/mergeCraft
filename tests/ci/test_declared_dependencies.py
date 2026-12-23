"""``pyproject.toml`` must declare every third-party import and nothing unused.

This module pins the dependency contract in both directions:

- every third-party top-level import in ``src/mergecraft/`` maps to a declared
  direct dependency (runtime or an extra), and
- every declared runtime dependency is imported somewhere or allowlisted with
  a written reason, and every runtime specifier is a bounded range ``>=L,<U``
  (exact pins live in ``uv.lock`` only).
"""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from collections.abc import Mapping
from importlib.metadata import packages_distributions
from typing import Final

from tests.ci.workflow_support import REPO_ROOT

_PYPROJECT: Final = REPO_ROOT / "pyproject.toml"
_SOURCE_ROOT: Final = REPO_ROOT / "src" / "mergecraft"

# Runtime dependencies that are deliberately declared without a direct import.
# Each entry must say why; an unexplained entry fails the test below.
_ALLOWLISTED_RUNTIME: Final[dict[str, str]] = {
    "anyio": "transitive runtime requirement of httpx and starlette; the bounded range is policy",
    "pydantic-settings": (
        "the settings migration adopts it later; declared ahead of the first import"
    ),
    "cryptography": (
        "Fernet authenticated encryption protects split reservation admission "
        "bundles in scripts/split_review.py; imported lazily outside src/mergecraft"
    ),
}

# Top-level import roots that ship only under an optional extra (PyPI name).
_OPTIONAL_EXTRA_IMPORT_ROOTS: Final[dict[str, str]] = {
    "agents": "openai-agents",
    # logfire 5.4 ships the import in logfire-sdk, installed by the tracing extra.
    "logfire": "logfire",
    "openai": "openai",
}

_NAME_SPLIT: Final = re.compile(r"[<>=!~\[; ]")
_REQUIREMENT: Final = re.compile(
    r"^(?P<name>[A-Za-z0-9._-]+)(?P<extras>\[[^\]]*\])?\s*(?P<spec>.*)$"
)


def _normalize(name: str) -> str:
    return name.lower().replace("_", "-").replace(".", "-")


def _requirement_name(requirement: str) -> str:
    return _normalize(_NAME_SPLIT.split(requirement.strip(), maxsplit=1)[0])


def _runtime_requirements() -> list[str]:
    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    return list(data["project"]["dependencies"])


def _declared_distributions() -> set[str]:
    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    declared = {_requirement_name(entry) for entry in data["project"]["dependencies"]}
    for requirements in data["project"].get("optional-dependencies", {}).values():
        declared.update(_requirement_name(entry) for entry in requirements)
    return declared


def _import_roots() -> dict[str, set[str]]:
    roots: dict[str, set[str]] = {}
    for path in sorted(_SOURCE_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    roots.setdefault(alias.name.split(".")[0], set()).add(
                        str(path.relative_to(REPO_ROOT))
                    )
            elif isinstance(node, ast.ImportFrom):
                if node.level or not node.module:
                    continue
                roots.setdefault(node.module.split(".")[0], set()).add(
                    str(path.relative_to(REPO_ROOT))
                )
    return roots


def _third_party_roots() -> dict[str, set[str]]:
    stdlib = set(sys.stdlib_module_names)
    return {
        root: files
        for root, files in _import_roots().items()
        if root not in stdlib and root != "mergecraft" and not root.startswith("_")
    }


def _resolves(root: str, mapping: Mapping[str, list[str]], declared: set[str]) -> bool:
    """True when a top-level module belongs to a declared distribution."""
    extra_dist = _OPTIONAL_EXTRA_IMPORT_ROOTS.get(root)
    if extra_dist is not None and _normalize(extra_dist) in declared:
        return True
    installed = [_normalize(name) for name in mapping.get(root, [])]
    if installed:
        return any(name in declared for name in installed)
    # An optional extra that is not installed has no metadata to map through;
    # fall back to the distribution name the module ships under.
    normalized = _normalize(root)
    return normalized in declared or any(name.startswith(f"{normalized}-") for name in declared)


def test_logfire_extra_can_supply_its_import_via_logfire_sdk() -> None:
    mapping = {"logfire": ["logfire-sdk"]}
    assert _resolves("logfire", mapping, {"logfire"})
    assert not _resolves("logfire", mapping, set())


def test_every_third_party_import_is_declared() -> None:
    declared = _declared_distributions()
    mapping = packages_distributions()
    undeclared = {
        root: sorted(files)
        for root, files in _third_party_roots().items()
        if not _resolves(root, mapping, declared)
    }
    assert not undeclared, (
        f"these third-party imports are not backed by a declared direct dependency: {undeclared}"
    )


def test_every_runtime_dependency_is_used_or_allowlisted() -> None:
    mapping = packages_distributions()
    imported: set[str] = set()
    for root in _third_party_roots():
        imported.update(_normalize(name) for name in mapping.get(root, []))
    unused = [
        name
        for name in sorted({_requirement_name(entry) for entry in _runtime_requirements()})
        if name not in imported and name not in _ALLOWLISTED_RUNTIME
    ]
    assert not unused, (
        "declared runtime dependencies with no import and no allowlist reason: "
        f"{unused}; remove them or add a reasoned allowlist entry"
    )
    unreasoned = [name for name, reason in _ALLOWLISTED_RUNTIME.items() if not reason.strip()]
    assert not unreasoned, f"allowlisted dependency {unreasoned[0]} needs a written reason"


def test_runtime_specifiers_are_bounded_ranges() -> None:
    malformed: dict[str, str] = {}
    for requirement in _runtime_requirements():
        head = requirement.split(";", 1)[0].strip()
        match = _REQUIREMENT.match(head)
        if match is None:
            malformed[requirement] = requirement
            continue
        specifier = match.group("spec").strip()
        has_lower = ">=" in specifier
        has_upper = "<" in specifier and "<=" not in specifier and "!=" not in specifier
        if "==" in specifier or not (has_lower and has_upper):
            malformed[match.group("name").lower()] = requirement.strip()
    assert not malformed, (
        "every runtime dependency must be a bounded range >=L,<U with no == pin "
        f"(uv.lock holds exact pins): {malformed}"
    )
    httpcore = [
        requirement
        for requirement in _runtime_requirements()
        if _requirement_name(requirement) == "httpcore"
    ]
    assert len(httpcore) == 1, f"httpcore must be declared once: {httpcore!r}"
    declared = _REQUIREMENT.match(httpcore[0])
    assert declared is not None
    assert declared.group("spec") == ">=1.0.9,<1.1", (
        f"httpcore must stay >=1.0.9,<1.1 (private backend subclass): {httpcore[0]!r}"
    )
