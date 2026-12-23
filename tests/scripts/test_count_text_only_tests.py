"""Unit tests for ``scripts/count_text_only_tests.py`` (text-only measure)."""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from _pytest.capture import CaptureFixture
    from _pytest.monkeypatch import MonkeyPatch

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _ROOT / "scripts" / "count_text_only_tests.py"
_FIXTURE_REPO = Path(__file__).resolve().parent / "fixtures" / "test_honesty" / "text_only_repo"

_EXPECTED = {
    "tests/test_categories.py::test_source_text_path_literal": "source-text",
    "tests/test_categories.py::test_docs_path_literal": "docs",
    "tests/test_categories.py::test_docs_yaml_load_of_read_text": "docs",
    "tests/test_categories.py::test_workflow_config_path_literal": "workflow-config",
    "tests/test_categories.py::test_other_json_loads_of_open": "other",
    "tests/test_categories.py::test_other_tomllib_loads_of_read_bytes": "other",
    "tests/test_categories.py::test_same_file_helper_reads_docs": "docs",
    "tests/test_categories.py::test_imports_mergecraft_without_calling_is_counted": "docs",
    "tests/test_categories.py::test_whitelisted_fixtures_are_counted": "source-text",
    "tests/test_categories.py::test_same_file_fixture_reads_docs": "docs",
    "tests/test_categories.py::test_static_directory_lookup_alone_is_still_text_only": "source-text",
}


def _load_counter() -> Any:
    assert _SCRIPT.is_file(), "scripts/count_text_only_tests.py is missing"
    spec = importlib.util.spec_from_file_location("count_text_only_tests", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["count_text_only_tests"] = module
    spec.loader.exec_module(module)
    return module


def test_categories_and_exclusions_match_the_definition() -> None:
    module = _load_counter()
    found = module.scan_text_only(_FIXTURE_REPO)
    actual = {item.fingerprint: item.category for item in found}
    assert actual == _EXPECTED


def test_static_directory_lookup_alone_is_still_counted() -> None:
    found = _load_counter().scan_text_only(_FIXTURE_REPO)
    match = [
        item
        for item in found
        if item.fingerprint
        == "tests/test_categories.py::test_static_directory_lookup_alone_is_still_text_only"
    ]
    assert len(match) == 1
    assert match[0].category == "source-text"


@pytest.mark.parametrize(
    ("call", "reads"),
    [
        ('open("results", "w")', False),
        ('io.open("results", "w")', False),
        ('io.open("out", "rt")', True),
        ('gzip.open("out", mode="rb")', True),
        ('Path("results").open("w")', False),
        ('Path("out").open("r")', True),
        ("path.open()", True),
    ],
)
def test_the_open_mode_is_read_from_the_right_argument(call: str, reads: bool) -> None:
    node = ast.parse(call, mode="eval").body
    assert _load_counter()._is_read_call(node) is reads


def test_summary_prints_all_four_categories_and_the_total(
    monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    module = _load_counter()
    monkeypatch.setattr(module, "REPO", _FIXTURE_REPO)
    assert module.main(["--summary"]) == 0
    out = capsys.readouterr().out
    assert "source-text: 3" in out
    assert "docs: 5" in out
    assert "workflow-config: 1" in out
    assert "other: 2" in out
    assert "total: 11" in out
    assert "ratcheted" in out
    assert "5" in out.split("ratcheted", 1)[1]


def test_two_runs_produce_identical_output(
    monkeypatch: MonkeyPatch, capsys: CaptureFixture[str]
) -> None:
    module = _load_counter()
    monkeypatch.setattr(module, "REPO", _FIXTURE_REPO)
    first_scan = [item.fingerprint for item in module.scan_text_only(_FIXTURE_REPO)]
    second_scan = [item.fingerprint for item in module.scan_text_only(_FIXTURE_REPO)]
    assert first_scan == second_scan

    assert module.main(["--summary"]) == 0
    first = capsys.readouterr().out
    assert module.main(["--summary"]) == 0
    second = capsys.readouterr().out
    assert first == second
    assert first.strip()


def _write(tmp_path: Path, rel: str, text: str) -> None:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_prune_writes_initial_baseline_from_the_full_scan(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    module = _load_counter()
    monkeypatch.setattr(module, "REPO", _FIXTURE_REPO)
    baseline = tmp_path / "text_only_tests_baseline.json"
    monkeypatch.setattr(module, "BASELINE_PATH", baseline)
    assert module.main(["--prune"]) == 0
    payload = json.loads(baseline.read_text(encoding="utf-8"))
    assert payload["total"] == 5
    assert set(payload["fingerprints"]) == {
        "tests/test_categories.py::test_source_text_path_literal",
        "tests/test_categories.py::test_whitelisted_fixtures_are_counted",
        "tests/test_categories.py::test_other_json_loads_of_open",
        "tests/test_categories.py::test_other_tomllib_loads_of_read_bytes",
        "tests/test_categories.py::test_static_directory_lookup_alone_is_still_text_only",
    }


def test_prune_only_drops_entries_and_never_adds_new_ones(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    module = _load_counter()
    _write(
        tmp_path,
        "tests/test_keep.py",
        'from pathlib import Path\n\ndef test_keep() -> None:\n    _ = Path("src/keep.py").read_text()\n',
    )
    _write(
        tmp_path,
        "tests/test_new.py",
        'from pathlib import Path\n\ndef test_new() -> None:\n    _ = Path("src/new.py").read_text()\n',
    )
    monkeypatch.setattr(module, "REPO", tmp_path)
    baseline = tmp_path / "text_only_tests_baseline.json"
    monkeypatch.setattr(module, "BASELINE_PATH", baseline)
    baseline.write_text(
        json.dumps(
            {
                "total": 2,
                "fingerprints": [
                    "tests/test_keep.py::test_keep",
                    "tests/test_gone.py::test_gone",
                ],
            }
        ),
        encoding="utf-8",
    )
    assert module.main(["--prune"]) == 0
    payload = json.loads(baseline.read_text(encoding="utf-8"))
    assert payload == {
        "total": 1,
        "fingerprints": ["tests/test_keep.py::test_keep"],
    }
