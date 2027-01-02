"""Regression checks for lazy package exports and supplemental type checking."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tokenize
from pathlib import Path
from types import SimpleNamespace

import pytest

from mergecraft.evals.live_detection.tracing import maybe_configure_logfire
from mergecraft.tracing.exporters import build_remote_sink
from mergecraft.tracing.sinks import NullSink

_ROOT = Path(__file__).resolve().parents[2]
_MODULES = (
    "src/mergecraft/__init__.py",
    "src/mergecraft/agents/__init__.py",
    "src/mergecraft/enterprise/__init__.py",
    "src/mergecraft/evals/live_detection/tracing.py",
    "src/mergecraft/tracing/exporters.py",
)


def _fresh_import(probe: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", "import mergecraft.enterprise as enterprise\n" + probe],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=_ROOT,
        check=False,
    )


def test_enterprise_lazy_exports_resolve_submodules_and_dir() -> None:
    result = _fresh_import("""
from importlib import import_module

names = {"proxy", "controls", "certificates", "residency", "runtime", "telemetry"}
assert set(enterprise.__all__) == names
assert names <= set(dir(enterprise))
for name in sorted(names):
    module = getattr(enterprise, name)
    assert module is import_module(f"mergecraft.enterprise.{name}")
""")
    assert result.returncode == 0, result.stderr


def test_enterprise_import_without_eager_submodule_side_effects() -> None:
    result = _fresh_import("""
import sys

dir(enterprise)
print([name for name in sys.modules if name.startswith("mergecraft.enterprise.")])
""")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"


def test_unknown_enterprise_attribute() -> None:
    import mergecraft.enterprise as enterprise

    name = "nonexistent_export"
    with pytest.raises(AttributeError, match=name):
        getattr(enterprise, name)


def test_tracing_modules_report_zero_pyright_diagnostics() -> None:
    pyright = shutil.which("pyright")
    assert pyright is not None, "Install the pinned dev extra"
    result = subprocess.run(
        [pyright, "--outputjson", *_MODULES],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=_ROOT,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    report = json.loads(result.stdout)
    summary = report["summary"]
    assert summary["filesAnalyzed"] == len(_MODULES)
    assert summary["errorCount"] == summary["warningCount"] == 0, report["generalDiagnostics"]


def test_no_blanket_pyright_ignore_added() -> None:  # honesty: allow text-only pragma audit
    ignores = []
    for path in _MODULES:
        with (_ROOT / path).open("rb") as source:
            for token in tokenize.tokenize(source.readline):
                if token.type != tokenize.COMMENT:
                    continue
                match = re.match(r"#\s*((?:pyright|type)\s*:\s*ignore(?:\[.*?\])?)", token.string)
                if match:
                    ignores.append((path, match[1]))
    # The agent registry has a pre-existing, rule-specific mapping annotation.
    assert ignores == [("src/mergecraft/agents/__init__.py", "type: ignore[assignment]")]


@pytest.mark.parametrize("sink", ["logfire", "otel"])
def test_missing_tracing_extra(monkeypatch: pytest.MonkeyPatch, sink: str) -> None:
    monkeypatch.setenv("LOGFIRE_TOKEN", "PLACEHOLDER_LOGFIRE_TOKEN")
    monkeypatch.setitem(sys.modules, "logfire", None)
    monkeypatch.setitem(sys.modules, "opentelemetry", None)
    maybe_configure_logfire()
    assert isinstance(build_remote_sink(SimpleNamespace(type=sink)), NullSink)


def test_enterprise_dir_after_from_import() -> None:
    from mergecraft import enterprise
    from mergecraft.enterprise import proxy

    assert proxy is sys.modules["mergecraft.enterprise.proxy"]
    assert dir(enterprise) == sorted(set(vars(enterprise)).union(enterprise.__all__))
