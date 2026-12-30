"""Nothing that gates, deduplicates or suppresses can read review history."""

from __future__ import annotations

import subprocess
import sys

import pytest

_GATE_AND_SUPPRESSION_MODULES = (
    "mergecraft.agents.gates",
    "mergecraft.findings.dedup",
    "mergecraft.findings.ledger_model",
    "mergecraft.memory",
)


@pytest.mark.parametrize("module", _GATE_AND_SUPPRESSION_MODULES)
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
