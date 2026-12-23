"""The durations checker's id-coverage and marker rules stay correct (#1364).

Since the durations file is an untracked CI cache, the full collection-based
95% check runs in ``test-durations.yml``; these cheap unit tests cover the pure
helpers the checker and workflow rely on.
"""

from __future__ import annotations

import importlib.util
from typing import Any

from tests.ci.workflow_support import REPO_ROOT


def _script() -> Any:
    path = REPO_ROOT / "scripts" / "check_test_durations.py"
    spec = importlib.util.spec_from_file_location("check_test_durations", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_unsafe_ids_flags_scanner_markers() -> None:
    marker = "# " + "gitleaks" + ":allow"
    other = "# " + "trufflehog" + ":ignore"
    flagged = _script().unsafe_ids(
        [f"tests/a.py::test_x[x = 1  {marker}]", f"tests/a.py::t[{other}]", "tests/a.py::ok"]
    )
    assert len(flagged) == 2


def test_coverage_is_the_fraction_of_ids_with_a_duration() -> None:
    script = _script()
    assert script.coverage({"a", "b", "c", "d"}, {"a", "b", "c", "x"}) == 0.75
    assert script.coverage(set(), {"a"}) == 0.0
