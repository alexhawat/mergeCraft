"""W3.2-1 — the macOS / Python 3.12-3.13 / optional-extras matrix stays outside the required graph."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from tests.ci.workflow_support import REPO_ROOT, job, load_workflow, workflow_on

if TYPE_CHECKING:
    from pathlib import Path

_MATRIX = "ci-matrix.yml"
_REQUIRED = [
    line.strip()
    for line in (REPO_ROOT / "scripts" / "ci_required_verify_checks.txt")
    .read_text(encoding="utf-8")
    .splitlines()
    if line.strip() and not line.startswith("#")
]
_NEW_JOBS = ["compat-smoke", "compat-unit", "extras", "macos-unit"]


def _matrix_values(doc: dict[str, Any], job_id: str, key: str) -> list[str]:
    return [str(v) for v in job(doc, job_id)["strategy"]["matrix"][key]]


def test_the_matrix_covers_the_advertised_interpreters_macos_and_the_extras() -> None:
    doc = load_workflow(_MATRIX)
    assert _matrix_values(doc, "compat-smoke", "python") == ["3.12", "3.13"]
    assert _matrix_values(doc, "compat-unit", "python") == ["3.12", "3.13"]
    assert job(doc, "macos-unit")["runs-on"] == "macos-latest"
    extras = job(doc, "extras")
    assert extras["runs-on"] == "ubuntu-24.04"
    setup = next(s for s in extras["steps"] if s.get("uses") == "./.github/actions/bootstrap")
    assert "agents" in setup["env"]["MERGECRAFT_UV_EXTRAS"]
    assert "harbor" not in setup["env"]["MERGECRAFT_UV_EXTRAS"]


def test_the_classifiers_the_package_advertises_are_the_ones_the_matrix_runs() -> None:
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for version in ("3.12", "3.13"):
        assert f"Programming Language :: Python :: {version}" in pyproject


@pytest.mark.parametrize("job_id", _NEW_JOBS)
def test_no_new_job_name_collides_with_a_required_check(job_id: str) -> None:
    name = str(job(load_workflow(_MATRIX), job_id)["name"])
    rendered = re.sub(r"\$\{\{[^}]*\}\}", "X", name)
    assert not rendered.startswith("Verify"), "the Verify prefix is reserved for required checks"
    assert _REQUIRED
    assert all(rendered != re.sub(r"\$\{\{[^}]*\}\}", "X", req) for req in _REQUIRED)


def test_required_check_names_and_jobs_in_ci_yml_are_untouched() -> None:
    ci = load_workflow("ci.yml")
    names = {str(j.get("name")) for j in ci["jobs"].values() if isinstance(j, dict)}
    for expected in (
        "Verify (static + build py${{ matrix.python }})",
        "Verify (tests py${{ matrix.python }} ${{ matrix.group }}/2)",
        "Verify (security audit py${{ matrix.python }})",
        "Verify (coverage gate py3.14)",
    ):
        assert expected in names


def test_the_required_graph_does_not_wait_on_the_matrix() -> None:
    ci = load_workflow("ci.yml")
    needs = {str(n) for j in ci["jobs"].values() for n in _as_list(j.get("needs"))}
    assert needs.isdisjoint(_NEW_JOBS), "a required job must not depend on the matrix"
    assert "ci-matrix" not in (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")


def _as_list(value: object) -> list[object]:
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


@pytest.mark.parametrize("job_id", _NEW_JOBS)
def test_every_matrix_job_is_bounded_and_does_not_persist_credentials(job_id: str) -> None:
    body = job(load_workflow(_MATRIX), job_id)
    assert 0 < int(body["timeout-minutes"]) <= 45
    checkouts = [
        step for step in body["steps"] if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert checkouts
    for step in checkouts:
        assert step["with"]["persist-credentials"] is False


def test_heavy_legs_run_nightly_and_on_prs_that_change_platform_support() -> None:
    doc = load_workflow(_MATRIX)
    on = workflow_on(doc)
    assert "schedule" in on
    assert "push" not in on, "nightly covers main; a push to main must not run the matrix"
    for job_id in ("compat-unit", "macos-unit"):
        body = job(doc, job_id)
        assert body["needs"] == "scope"
        assert body["if"] == "needs.scope.outputs.full == 'true'"
    assert any(s.get("id") == "scope" for s in job(doc, "scope")["steps"])


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    result = subprocess.run(
        ["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _matrix_scope_for_change(
    tmp_path: Path, base_files: dict[str, str], head_files: dict[str, str]
) -> str:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "commit.gpgsign", "false")
    for name, content in base_files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    if not base_files:
        (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "checkout", "-q", "-b", "feature")
    for name, content in head_files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")
    step = next(
        candidate
        for candidate in job(load_workflow(_MATRIX), "scope")["steps"]
        if candidate.get("id") == "scope"
    )
    script = tmp_path / "scope.sh"
    script.write_text(step["run"], encoding="utf-8")
    output = tmp_path / "github-output"
    output.write_text("", encoding="utf-8")
    result = subprocess.run(
        ["/bin/bash", str(script)],
        cwd=repo,
        env={
            **os.environ,
            "EVENT": "pull_request",
            "BASE_REF": "main",
            "BEFORE": "",
            "HEAD_SHA": _git(repo, "rev-parse", "HEAD"),
            "GITHUB_OUTPUT": str(output),
            "RUNNER_TEMP": str(tmp_path),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return output.read_text(encoding="utf-8")


def test_scope_widens_only_for_platform_files_and_the_requires_python_line(
    tmp_path: Path,
) -> None:
    pyproject = '[project]\nname = "mergecraft"\nrequires-python = ">=3.11"\n'
    cases = [
        (
            "makefile",
            {"Makefile": "all:\n\techo base\n"},
            {"Makefile": "all:\n\techo head\n"},
            "false",
        ),
        ("uv-lock", {"uv.lock": "version = 1\n"}, {"uv.lock": "version = 2\n"}, "false"),
        (
            "pyproject-other",
            {"pyproject.toml": pyproject},
            {"pyproject.toml": pyproject.replace("mergecraft", "mergecraft2")},
            "false",
        ),
        (
            "requires-python",
            {"pyproject.toml": pyproject},
            {"pyproject.toml": pyproject.replace(">=3.11", ">=3.12")},
            "true",
        ),
        (
            "matrix",
            {f".github/workflows/{_MATRIX}": "# base\n"},
            {f".github/workflows/{_MATRIX}": "# head\n"},
            "true",
        ),
        (
            "bootstrap",
            {".github/actions/bootstrap/action.yml": "name: base\n"},
            {".github/actions/bootstrap/action.yml": "name: head\n"},
            "true",
        ),
    ]
    outcomes = [
        (
            name,
            _matrix_scope_for_change(
                tmp_path / name,
                base_files or {"README.md": "base\n"},
                head_files,
            ),
            expected,
        )
        for name, base_files, head_files, expected in cases
    ]
    mismatches = [
        (name, output, expected)
        for name, output, expected in outcomes
        if output != f"full={expected}\n"
    ]
    assert mismatches == []


def test_default_token_is_read_only() -> None:
    assert load_workflow(_MATRIX)["permissions"] == {"contents": "read"}


# -- matrix known-failures list --------------------------------------------------------


def _known_failures() -> list[str]:
    text = (REPO_ROOT / ".github" / "matrix-known-failures.txt").read_text(encoding="utf-8")
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]


def _still_exists(node: str) -> bool:
    path, _, test = node.partition("::")
    source = REPO_ROOT / path
    pattern = rf"def {re.escape(test.split('[')[0])}\b"
    return source.is_file() and re.search(pattern, source.read_text("utf-8")) is not None


def test_the_macos_debt_list_names_only_tests_that_still_exist() -> None:
    # The list may be empty: its lines are deleted as the tests are fixed.
    gone = [node for node in _known_failures() if not _still_exists(node)]
    assert gone == [], f"tests no longer exist, delete their lines: {gone}"


@pytest.mark.parametrize("job_id", ["compat-unit", "macos-unit"])
def test_every_unit_leg_deselects_the_debt_list_through_pytest_addopts(job_id: str) -> None:
    step = next(
        s
        for s in job(load_workflow(_MATRIX), job_id)["steps"]
        if str(s.get("name", "")).startswith("Unit tests")
    )
    assert "scripts/ci_known_failures_addopts.sh .github/matrix-known-failures.txt" in step["run"]
    assert "PYTEST_ADDOPTS" in step["run"]


def test_the_addopts_helper_emits_one_quoted_deselect_per_node(tmp_path: Path) -> None:
    listing = tmp_path / "known.txt"
    listing.write_text(
        "# comment\n\ntests/a.py::test_one\ntests/b.py::test_two[x y]\n", encoding="utf-8"
    )
    out = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "ci_known_failures_addopts.sh"), str(listing)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert shlex.split(out) == [
        "--deselect",
        "tests/a.py::test_one",
        "--deselect",
        "tests/b.py::test_two[x y]",
    ]


# -- the cache a PR seeds must never hold head coverage under the base key (CIR-F7) ----


def test_no_workflow_seeds_the_base_coverage_cache_from_a_pull_request() -> None:
    """A PR run must never write mergecraft-coverage-main-<sha> from its own coverage."""
    offenders: list[tuple[str, str]] = []
    for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")):
        doc = load_workflow(path.name)
        on_block = workflow_on(doc)
        if not isinstance(on_block, dict) or "pull_request" not in on_block:
            continue
        for name, spec in (doc.get("jobs") or {}).items():
            if not isinstance(spec, dict):
                continue
            for step in spec.get("steps") or []:
                if not isinstance(step, dict):
                    continue
                uses = str(step.get("uses", ""))
                key = str((step.get("with") or {}).get("key", ""))
                saves = uses.startswith("actions/cache/save") or (
                    uses.startswith("actions/cache@") and "path" in (step.get("with") or {})
                )
                if saves and "coverage-main" in key:
                    offenders.append((path.name, str(name)))
    assert offenders == []
