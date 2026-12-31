"""Nothing that prompts, publishes, gates, deduplicates or suppresses can read review history."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

_GATE_AND_SUPPRESSION_MODULES = (
    "mergecraft.agents.gates",
    "mergecraft.findings.dedup",
    "mergecraft.findings.ledger_model",
    "mergecraft.memory",
    "mergecraft.memory.feedback",
    "mergecraft.memory.store",
)
_PROMPT_MODULES = (
    "mergecraft.agents.reviewer",
    "mergecraft.agents.verifier",
    "mergecraft.modes",
    "mergecraft.utils.instructions",
)
_PUBLICATION_MODULES = (
    "mergecraft.action.review_finalize",
    "mergecraft.action.review_publish",
    "mergecraft.action.review_record",
    "mergecraft.action.review_verdict",
    "mergecraft.evidence.packet",
    "mergecraft.evidence.run_packet",
    "mergecraft.findings.ledger",
    "mergecraft.findings.ledger_io",
    "mergecraft.findings.record_render",
    "mergecraft.mcp.review",
    "mergecraft.mcp.review_body",
    "mergecraft.mcp.review_publish",
    "mergecraft.review.outcome_resolution",
)
_CALL_SITE = "mergecraft.action.review_precedent"
_SRC = Path(__file__).resolve().parents[2] / "src"


@pytest.mark.parametrize(
    "module", [*_GATE_AND_SUPPRESSION_MODULES, *_PROMPT_MODULES, *_PUBLICATION_MODULES]
)
def test_gate_and_suppression_modules_do_not_import_history(module: str) -> None:
    script = (
        "import importlib, sys\n"
        f"importlib.import_module({module!r})\n"
        "print(sorted(n for n in sys.modules if n.startswith('mergecraft.history')))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"


def _imported(tree: ast.Module) -> set[str]:
    """Return every module an import statement names, wherever it stands."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _importers(package: str) -> dict[str, set[str]]:
    """Return the modules outside ``package`` that import it, also inside a function."""
    found: dict[str, set[str]] = {}
    for path in sorted((_SRC / "mergecraft").rglob("*.py")):
        name = ".".join(path.relative_to(_SRC).with_suffix("").parts).removesuffix(".__init__")
        if name == package or name.startswith(f"{package}."):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        wanted = {
            item for item in _imported(tree) if item == package or item.startswith(f"{package}.")
        }
        if wanted:
            found[name] = wanted
    return found


def test_history_has_four_importers() -> None:  # honesty: allow text-only lazy imports
    importers = _importers("mergecraft.history")
    assert set(importers) == {
        _CALL_SITE,
        "mergecraft.cli.history_cmd",
        "mergecraft.cli.init_cmd",
        "mergecraft.mcp.public",
    }
    # ``init`` needs one constant, the directory to ignore.
    assert {item.split(".")[2] for item in importers["mergecraft.cli.init_cmd"]} == {"location"}


def test_call_site_has_one_importer() -> None:  # honesty: allow text-only lazy imports
    assert set(_importers(_CALL_SITE)) == {"mergecraft.main"}
