"""``catalog-pins.yml`` files staleness, and only staleness, as a tracking issue.

``scripts/sync_catalog_pins.py --check`` exits 1 and prints a sentinel line when
a generated copy lags ``uv.lock``; it exits 2 or 3 for a broken input or a bug.
The measuring step must report only "exit 1 with the sentinel" as
``stale=true`` and fail the job on everything else, so a broken lock, a broken
script or an import-time crash (also exit 1, but no sentinel) is never filed as
an ordinary "lags uv.lock" issue. The step's own shell runs here against a
stand-in interpreter.

The issue steps keep one tracking issue: they create it only when no open issue
carries its exact title, refresh that issue in place while stale, close it once
fresh, and fail without touching any issue when the search fails. Their shell
runs against a stand-in ``gh`` that records each call, answers ``issue list``
from a fixture of issues with decoys (a closed issue with the same title, open
issues with other titles, one sharing a label), honours ``--state``,
``--search ... in:title`` and ``--label`` the way the GitHub search does, and
applies the step's own ``--jq`` expression with the real ``jq``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING, Any, Final

import pytest
from scripts.sync_catalog_pins import STALE_SENTINEL

from tests.ci.workflow_support import load_workflow

if TYPE_CHECKING:
    from pathlib import Path

_WORKFLOW: Final = "catalog-pins.yml"


def _workflow() -> dict[str, Any]:
    doc: dict[str, Any] = load_workflow(_WORKFLOW)
    return doc


def _job() -> dict[str, Any]:
    job: dict[str, Any] = _workflow()["jobs"]["catalog-pins"]
    return job


def _title() -> str:
    return str(_workflow()["env"]["ISSUE_TITLE"])


def _bash() -> list[str]:
    """The shell GitHub runs a ``run:`` step with on Linux."""
    bash = shutil.which("bash")
    assert bash is not None
    return [bash, "--noprofile", "--norc", "-eo", "pipefail", "-c"]


# --- measure step ---------------------------------------------------------------


def _measure_script() -> str:
    steps = [step for step in _job()["steps"] if step.get("id") == "measure"]
    assert len(steps) == 1, "catalog-pins.yml must have exactly one measure step"
    return str(steps[0]["run"])


def _run_measure(
    tmp_path: Path, exit_code: int, output_lines: tuple[str, ...] = ("checker output",)
) -> tuple[subprocess.CompletedProcess[str], str]:
    python = tmp_path / ".venv-dev" / "bin" / "python"
    python.parent.mkdir(parents=True)
    body = "".join(f"echo {json.dumps(line)} >&2\n" for line in output_lines)
    python.write_text(f"#!/bin/sh\n{body}exit {exit_code}\n", encoding="utf-8")
    python.chmod(0o755)
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    completed = subprocess.run(
        [*_bash(), _measure_script()],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return completed, output.read_text(encoding="utf-8")


def test_an_in_step_check_reports_fresh(tmp_path: Path) -> None:
    completed, output = _run_measure(tmp_path, 0)

    assert completed.returncode == 0, completed.stderr
    assert output == "stale=false\n"
    assert "checker output" in completed.stdout


def test_exit_1_with_the_sentinel_reports_stale(tmp_path: Path) -> None:
    completed, output = _run_measure(tmp_path, 1, ("stale typos.yaml", STALE_SENTINEL))

    assert completed.returncode == 0, completed.stderr
    assert output == "stale=true\n"
    assert "stale typos.yaml" in completed.stdout


def test_exit_1_without_the_sentinel_fails_the_job(tmp_path: Path) -> None:
    """An import-time crash exits 1 too; without the sentinel it is not staleness."""
    traceback = (
        "Traceback (most recent call last):",
        "ModuleNotFoundError: No module named 'not_a_module'",
    )
    completed, output = _run_measure(tmp_path, 1, traceback)

    assert completed.returncode == 1
    assert output == ""
    assert "::error::sync_catalog_pins.py --check exited 1 without reporting a stale copy" in (
        completed.stdout
    )
    assert "No module named 'not_a_module'" in completed.stdout


@pytest.mark.parametrize("exit_code", [2, 3, 127])
def test_any_other_exit_fails_the_job_instead_of_filing_an_issue(
    tmp_path: Path, exit_code: int
) -> None:
    completed, output = _run_measure(tmp_path, exit_code, ("broken", STALE_SENTINEL))

    assert completed.returncode == exit_code
    assert output == ""
    assert f"::error::sync_catalog_pins.py --check failed with exit {exit_code}" in (
        completed.stdout
    )


def test_the_job_only_runs_on_main_with_issue_write_only() -> None:
    job = _job()

    assert job["if"] == "github.ref == 'refs/heads/main'"
    assert job["permissions"] == {"contents": "read", "issues": "write"}


# --- tracking issue: one issue, refreshed in place, closed when fresh ----------

_GH_STUB: Final = r"""
import json, os, subprocess, sys

args = sys.argv[1:]
with open(os.environ["GH_CALLS"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\n")
if args[:2] != ["issue", "list"]:
    raise SystemExit(0)
if os.environ.get("GH_LIST_FAILS"):
    sys.stderr.write("gh: search unavailable\n")
    raise SystemExit(1)


def option(name, default=None):
    return args[args.index(name) + 1] if name in args else default


issues = json.loads(os.environ["GH_ISSUES"])
state = option("--state", "open")
if state != "all":
    issues = [issue for issue in issues if issue["state"] == state]
search = option("--search")
if search is not None:
    if not search.endswith(" in:title"):
        sys.stderr.write("stand-in gh: only `<text> in:title` searches are modelled\n")
        raise SystemExit(2)
    words = search[: -len(" in:title")].lower().split()
    issues = [i for i in issues if all(word in i["title"].lower() for word in words)]
label = option("--label")
if label is not None:
    issues = [issue for issue in issues if label in issue["labels"]]
fields = option("--json", "").split(",")
payload = json.dumps([{field: issue[field] for field in fields} for issue in issues])
jq = option("--jq")
if jq is None:
    sys.stdout.write(payload)
    raise SystemExit(0)
completed = subprocess.run(["jq", "-r", jq], input=payload, capture_output=True, text=True)
sys.stdout.write(completed.stdout)
sys.stderr.write(completed.stderr)
raise SystemExit(completed.returncode)
"""


def _issues(*, tracking_open: bool) -> list[dict[str, Any]]:
    """Decoys every search must step past, plus the open tracking issue when present."""
    title = _title()
    issues: list[dict[str, Any]] = [
        {"number": 12, "title": title, "state": "closed", "labels": []},
        {"number": 7, "title": f"{title} (follow-up)", "state": "open", "labels": []},
        {
            "number": 8,
            "title": "Self-review Action pin on main is stale",
            "state": "open",
            "labels": [],
        },
        {"number": 9, "title": "Bump vulture", "state": "open", "labels": ["catalog-pins"]},
    ]
    if tracking_open:
        issues.append({"number": 41, "title": title, "state": "open", "labels": []})
    return issues


def _issue_step(stale: bool) -> dict[str, Any]:
    wanted = f"steps.measure.outputs.stale == '{'true' if stale else 'false'}'"
    steps = [step for step in _job()["steps"] if step.get("if") == wanted]
    assert len(steps) == 1, f"catalog-pins.yml must have exactly one step guarded by {wanted}"
    return steps[0]


def _run_issue_step(
    tmp_path: Path, *, stale: bool, tracking_open: bool, list_fails: bool = False
) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
    """Run the step the measure output selects, against a stand-in ``gh`` on PATH."""
    assert shutil.which("jq") is not None, "the issue-step tests apply --jq with jq"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\n{_GH_STUB}", encoding="utf-8")
    gh.chmod(0o755)
    calls = tmp_path / "gh-calls"
    calls.write_text("", encoding="utf-8")
    (tmp_path / "catalog-pins.log").write_text("stale typos.yaml\n", encoding="utf-8")
    step = _issue_step(stale)
    env = {
        **os.environ,
        **{key: "stand-in" for key in step.get("env", {})},
        **_workflow()["env"],
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "GH_CALLS": str(calls),
        "GH_ISSUES": json.dumps(_issues(tracking_open=tracking_open)),
        "GH_LIST_FAILS": "1" if list_fails else "",
    }
    completed = subprocess.run(
        [*_bash(), str(step["run"])],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    recorded = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()]
    return completed, recorded


def _expected_search() -> list[str]:
    """The search both issue steps must run, matching the title the create step uses."""
    return [
        "issue",
        "list",
        "--state",
        "open",
        "--search",
        f"{_title()} in:title",
        "--json",
        "number,title",
        "--jq",
        "map(select(.title == env.ISSUE_TITLE)) | .[0].number // empty",
    ]


def test_stale_with_no_open_issue_creates_exactly_one(tmp_path: Path) -> None:
    completed, calls = _run_issue_step(tmp_path, stale=True, tracking_open=False)

    assert completed.returncode == 0, completed.stderr
    assert calls == [
        _expected_search(),
        ["issue", "create", "--title", _title(), "--body-file", "issue-body.md"],
    ]
    assert "stale typos.yaml" in (tmp_path / "issue-body.md").read_text(encoding="utf-8")


def test_stale_with_an_open_issue_refreshes_it_and_creates_none(tmp_path: Path) -> None:
    completed, calls = _run_issue_step(tmp_path, stale=True, tracking_open=True)

    assert completed.returncode == 0, completed.stderr
    assert calls == [_expected_search(), ["issue", "edit", "41", "--body-file", "issue-body.md"]]


def test_fresh_with_an_open_issue_closes_it(tmp_path: Path) -> None:
    completed, calls = _run_issue_step(tmp_path, stale=False, tracking_open=True)

    assert completed.returncode == 0, completed.stderr
    assert calls[0] == _expected_search()
    assert calls[1][:4] == ["issue", "close", "41", "--comment"]
    assert len(calls) == 2


def test_fresh_with_no_open_issue_does_nothing(tmp_path: Path) -> None:
    completed, calls = _run_issue_step(tmp_path, stale=False, tracking_open=False)

    assert completed.returncode == 0, completed.stderr
    assert calls == [_expected_search()]


@pytest.mark.parametrize("stale", [True, False], ids=["stale", "fresh"])
def test_a_failed_issue_search_fails_the_job_and_touches_no_issue(
    tmp_path: Path, stale: bool
) -> None:
    completed, calls = _run_issue_step(tmp_path, stale=stale, tracking_open=True, list_fails=True)

    assert completed.returncode != 0
    assert "gh: search unavailable" in completed.stderr
    assert calls == [_expected_search()]
