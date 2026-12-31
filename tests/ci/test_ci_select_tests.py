"""PR-tier pytest selection helper (#1493)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from scripts import ci_select_tests
from tests.ci.workflow_support import REPO_ROOT, as_list, job, load_workflow


def _select(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    *,
    changed: list[str],
    present: list[str],
) -> str:
    """Run the selector in a scratch tree where only ``present`` paths exist."""
    for name in present:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ci_select_tests, "_changed_files", lambda _base: changed)
    monkeypatch.setattr(sys, "argv", ["ci_select_tests.py"])
    assert ci_select_tests.main() == 0
    return capsys.readouterr().out.strip()


def test_tests_for_path_maps_src_tests_and_ci_touchpoints() -> None:
    assert ci_select_tests._tests_for_path("src/mergecraft/review/budget_trend.py") == {
        "tests/review/test_budget_trend.py"
    }
    assert ci_select_tests._tests_for_path("tests/review/test_budget_trend.py") == {
        "tests/review/test_budget_trend.py"
    }
    assert (
        ci_select_tests._tests_for_path("tests/analyzers/fixtures/native/biome-minimal.json")
        == set()
    )
    assert ci_select_tests._tests_for_path("tests/analyzers/support.py") == set()
    for touchpoint in (".github/workflows/ci.yml", "Makefile"):
        assert ci_select_tests._tests_for_path(touchpoint) == {"tests/ci"}
    assert ci_select_tests._tests_for_path("README.md") == set()


def test_main_falls_back_when_git_diff_unavailable(tmp_path: Path) -> None:
    script = REPO_ROOT / "scripts" / "ci_select_tests.py"
    run = subprocess.run(
        [sys.executable, str(script), "--base", "nonexistent-ref-for-diff"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0
    assert run.stdout.strip() == "tests"


def test_main_selects_the_mapped_test_and_the_anchor(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    selected = _select(
        monkeypatch,
        capsys,
        tmp_path,
        changed=["src/mergecraft/review/budget_trend.py"],
        present=["tests/review/test_budget_trend.py", "tests/ci/test_ci_select_tests.py"],
    )
    assert selected == "tests/ci/test_ci_select_tests.py tests/review/test_budget_trend.py"


def test_a_workflow_only_change_narrows_to_the_ci_contract_tests(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    selected = _select(
        monkeypatch,
        capsys,
        tmp_path,
        changed=[".github/workflows/ci.yml", "Makefile"],
        present=["tests/ci/test_ci_select_tests.py"],
    )
    assert selected == "tests/ci tests/ci/test_ci_select_tests.py"


@pytest.mark.parametrize(
    "changed",
    [
        ["uv.lock", "src/mergecraft/review/budget_trend.py"],
        ["pyproject.toml", "tests/review/test_budget_trend.py"],
        ["scripts/gen_docs.py"],
        ["src/mergecraft/review/has_no_same_named_test.py"],
        [],
    ],
    ids=["lockfile", "pyproject", "scripts-only", "src-without-test", "no-changes"],
)
def test_main_runs_everything_when_the_change_cannot_be_narrowed(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    changed: list[str],
) -> None:
    """A dependency change, or nothing that maps to an existing test, is not narrowed."""
    selected = _select(
        monkeypatch,
        capsys,
        tmp_path,
        changed=changed,
        present=["tests/review/test_budget_trend.py", "tests/ci/test_ci_select_tests.py"],
    )
    assert selected == "tests"


def test_main_runs_all_for_deleted_nodes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    selected = _select(
        monkeypatch,
        capsys,
        tmp_path,
        changed=["src/mergecraft/review/kept.py", "tests/review/test_deleted.py"],
        present=["tests/review/test_kept.py"],
    )
    assert selected == "tests"


def test_main_runs_everything_when_a_selected_path_has_whitespace(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A space-separated list cannot carry such a path as one node."""
    selected = _select(
        monkeypatch,
        capsys,
        tmp_path,
        changed=["tests/review/test_a b.py"],
        present=["tests/review/test_a b.py"],
    )
    assert selected == "tests"


def test_the_required_shards_still_run_the_whole_unit_lane() -> None:
    """The selection is an extra early signal; it must not narrow a required check."""
    ci = load_workflow("ci.yml")
    steps = job(ci, "test")["steps"]
    shard = next(step for step in steps if str(step.get("name", "")).startswith("Unit tests"))
    assert shard["run"] == "make test"
    assert "MERGECRAFT_TEST_NODES" not in shard["env"]
    assert steps
    assert all("ci_select_tests" not in str(step.get("run", "")) for step in steps)
    assert "changed-tests" not in as_list(job(ci, "static")["needs"])


def test_the_selection_reaches_pytest_as_data_through_make_test() -> None:
    """Changed file names must never be spliced into a shell script."""
    fast = job(load_workflow("ci.yml"), "changed-tests")
    assert "github.event_name == 'pull_request'" in fast["if"]
    run = next(step for step in fast["steps"] if step.get("name") == "Changed tests")
    assert run["run"] == "make test", "keeps make test's markers, xdist and seed"
    assert run["env"]["MERGECRAFT_TEST_NODES"] == "${{ steps.pr_tests.outputs.nodes }}"
    assert run["if"] == "steps.pr_tests.outputs.nodes != 'tests'", (
        "an un-narrowed selection would repeat the whole lane the shards already run"
    )
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    assert "$(PYTEST) $${MERGECRAFT_TEST_NODES:-tests} " in makefile


@pytest.mark.parametrize(
    "changed",
    ["scripts/new.sh", "tests/conftest.py", "tests/fixtures/f.json", "src/mergecraft/new.py"],
)
def test_unmapped_path_forces_full_run_and_explains_why(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    changed: str,
) -> None:
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    selected = _select(
        monkeypatch,
        capsys,
        tmp_path,
        changed=["tests/test_a.py", changed],
        present=["tests/test_a.py"],
    )
    assert selected == "tests"
    assert changed in summary.read_text()


def test_transitive_imports_are_selected(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    for name, source in {
        "src/mergecraft/core.py": "raise AssertionError",
        "src/mergecraft/use.py": "from . import core",
        "tests/test_reader.py": "from mergecraft.use import example",
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    selected = _select(
        monkeypatch,
        capsys,
        tmp_path,
        changed=["src/mergecraft/core.py"],
        present=["tests/test_unrelated.py"],
    )
    assert selected == "tests/test_reader.py"


def test_changed_files_preserve_names_and_both_sides_of_renames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    def git(*args: str) -> None:
        subprocess.run(["git", *args], check=True)

    git("init", "-q")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Test")
    (tmp_path / "before").write_text("content")
    git("add", ".")
    git("commit", "-qm", "base")
    git("update-ref", "refs/remotes/origin/test", "HEAD")
    git("mv", "before", "after\nname")
    git("commit", "-qm", "rename")
    assert set(ci_select_tests._changed_files("test")) == {"before", "after\nname"}


def test_inherited_fixtures_and_cycles_are_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    for name, source in {
        "src/mergecraft/a.py": "import mergecraft.b",
        "src/mergecraft/b.py": "from mergecraft import a",
        "tests/sub/conftest.py": "if TYPE_CHECKING:\n    import mergecraft.a",
        "tests/sub/test_feature.py": "",
        "tests/test_unrelated.py": "",
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    graph = ci_select_tests.build_graph()
    assert ci_select_tests.consumers("src/mergecraft/b.py", graph) == {"tests/sub/test_feature.py"}


@pytest.mark.parametrize("filename", ["ci.yml", "ci-test.yml"])
def test_failed_selector_discards_partial_output(tmp_path: Path, filename: str) -> None:
    import os

    steps = job(load_workflow(filename), "changed-tests")["steps"]
    script = next(step["run"] for step in steps if step.get("id") == "pr_tests")
    output = tmp_path / "output"
    summary = tmp_path / "summary"
    subprocess.run(
        [
            "bash",
            "-ec",
            "git() { return 0; }\npython3() { echo partial; return 1; }\n" + script,
        ],
        env={**os.environ, "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(summary)},
        cwd=tmp_path,
        check=True,
    )
    assert output.read_text().splitlines() == ["nodes=tests"]
    assert "full suite" in summary.read_text()


def test_package_initializers_and_file_loaders_select_indirect_users(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    for name, source in {
        "tests/test_import.py": "import mergecraft.review.engine",
        "tests/support.py": 'module = load_script_module(root / "scripts" / "generate.py")',
        "tests/test_file.py": "from tests.support import module",
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    graph = ci_select_tests.build_graph()
    assert ci_select_tests.consumers("src/mergecraft/review/__init__.py", graph) == {
        "tests/test_import.py"
    }
    assert ci_select_tests.consumers("scripts/generate.py", graph) == {"tests/test_file.py"}


def test_action_contract_is_repository_wide(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert (
        _select(
            monkeypatch,
            capsys,
            tmp_path,
            changed=["action.yml"],
            present=["tests/action/test_action.py", "tests/pins/test_digest.py"],
        )
        == "tests"
    )
