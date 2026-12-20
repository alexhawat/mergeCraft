"""The wheel exclusion list is exactly the import closure's outside modules.

The installed proof is ``make test-wheel-corpus``: a fresh runtime-only virtualenv
must expose the installed CLI and reject modules no installed command imports.
"""

from __future__ import annotations

import importlib.util
import sys
import tomllib
from types import ModuleType

from mergecraft.cli.command_catalog import COMMANDS
from tests.ci.workflow_support import REPO_ROOT

_PYPROJECT = REPO_ROOT / "pyproject.toml"
_SCRIPT = REPO_ROOT / "scripts" / "check_wheel_contents.py"


def _load_closure_module() -> ModuleType:
    assert _SCRIPT.is_file(), "scripts/check_wheel_contents.py is missing"
    spec = importlib.util.spec_from_file_location("wheel_closure_test", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["wheel_closure_test"] = module
    spec.loader.exec_module(module)
    return module


def _normalize(pattern: str) -> str:
    return pattern.strip().removeprefix("./").lstrip("/")


def _exclude_patterns() -> set[str]:
    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    wheel = data["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert isinstance(wheel, dict)
    exclude = wheel.get("exclude")
    assert isinstance(exclude, list), "the wheel target declares no `exclude` list"
    return {_normalize(str(pattern)) for pattern in exclude}


def _closure_paths() -> tuple[set[str], set[str]]:
    module = _load_closure_module()
    closure = module.real_tree_closure(REPO_ROOT)
    known = module._modules(REPO_ROOT / "src" / "mergecraft", "mergecraft")
    inside = {str(known[name].relative_to(REPO_ROOT)) for name in closure}
    outside = {str(known[name].relative_to(REPO_ROOT)) for name in set(known) - closure}
    return inside, outside


def test_wheel_excludes_every_module_outside_the_closure() -> None:
    _inside, outside = _closure_paths()
    explicit = {pattern for pattern in _exclude_patterns() if "*" not in pattern}
    assert explicit == outside, (
        f"extra excluded paths: {sorted(explicit - outside)}; "
        f"missing excluded paths: {sorted(outside - explicit)}"
    )


def test_wheel_keeps_every_module_inside_the_closure() -> None:
    inside, _outside = _closure_paths()
    excluded = {pattern for pattern in _exclude_patterns() if "*" not in pattern}
    overlap = inside & excluded
    assert not overlap, f"reachable modules are excluded from the wheel: {sorted(overlap)}"


def test_wheel_excludes_maintainer_and_eval_only_modules() -> None:
    excluded = _exclude_patterns()
    for relative in (
        "src/mergecraft/cli/eval_cmd.py",
        "src/mergecraft/cli/eval_gate_cmd.py",
        "src/mergecraft/cli/eval_detection_cmd.py",
        "src/mergecraft/evals/scoring.py",
        "src/mergecraft/evals/convergence_benchmark.py",
        "src/mergecraft/analyzers/catalog_docs.py",
    ):
        assert relative in excluded, f"{relative} is not excluded from the wheel"
    for relative in (
        "src/mergecraft/agents_sdk/mcp_stdio.py",
        "src/mergecraft/evals/eval_metadata.py",
        "src/mergecraft/evals/faithfulness.py",
    ):
        assert relative not in excluded, f"{relative} is reachable and must ship"


def test_only_the_maintainer_commands_are_left_out_of_the_wheel() -> None:
    # The closure starts from the commands that are not excluded, so it cannot notice an
    # installed command that was excluded by mistake.
    commands = {f"src/mergecraft/cli/{entry.module}.py" for entry in COMMANDS.values()}
    assert commands & _exclude_patterns() == {"src/mergecraft/cli/eval_cmd.py"}


def test_every_exclude_pattern_matches_a_path_on_disk() -> None:
    missing = [
        pattern for pattern in sorted(_exclude_patterns()) if not list(REPO_ROOT.glob(pattern))
    ]
    assert not missing, f"exclude patterns match nothing on disk: {missing}"


def test_unused_eval_force_include_data_is_not_packaged() -> None:
    wheel = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))["tool"]["hatch"]["build"][
        "targets"
    ]["wheel"]
    force_include = wheel.get("force-include", {})
    for relative in ("evals/cases/adversarial", "evals/corpora/recall_pass_corpus.json"):
        assert relative not in force_include
    artifacts = wheel.get("artifacts", [])
    assert "src/mergecraft/evals/cases/**/*.json" in artifacts
    assert "src/mergecraft/evals/fixtures/**/*.json" in artifacts
