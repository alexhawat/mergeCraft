"""Who may write the review-history cache, and which job may unpack it.

GitHub gives a run with a low-trust trigger read-only access to the default
branch's caches, and lets ``push``, ``schedule``, ``workflow_dispatch`` and a few
others save there. Extracting a cache can also write outside the named path. So
one scheduled workflow saves the index, and one job without secrets unpacks it for
both workflows that use it.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from mergecraft.history.index import create_index, save_index
from mergecraft.history.location import INDEX_FILE_NAME
from mergecraft.history.record import HISTORY_SCHEMA_VERSION
from tests.ci.workflow_support import (
    REPO_ROOT,
    WORKFLOWS,
    as_list,
    assert_third_party_uses_sha_pinned,
    job,
    load_workflow,
    read_text,
    workflow_on,
)

if TYPE_CHECKING:
    from pathlib import Path

_WRITER = "history-index.yml"
_REVIEW = "mergecraft.yml"
_READER = "history-restore.yml"
_READER_USES = f"./.github/workflows/{_READER}"
_DOGFOOD = "docs/artifacts/dogfood-mergecraft.yml"
_PREFIX = f"mergecraft-history-v{HISTORY_SCHEMA_VERSION}-"
_PATH = "${{ runner.temp }}/mergecraft/history/" + INDEX_FILE_NAME
_KEY = _PREFIX + "${{ github.run_id }}-${{ github.run_attempt }}"
_RESTORE = "Restore the review history index"
_CHECK = "Check the restored review history index"
_DOWNLOAD = "Download the checked review history index"
_RETRY = f"{_DOWNLOAD} (retry)"
_ACCEPT = "Accept the review history index"
_HANDOFF = "python3 -I scripts/history_index_handoff.py accept"
_ARTIFACT = "mergecraft-history-index.sqlite3"
_ENABLED = (
    "github.event_name == 'pull_request_target' && env.IS_SAME_REPO == 'true' && "
    "vars.HISTORY_INDEX_ENABLED == 'true'"
)
# Triggers GitHub lets save into the default branch's cache scope, minus the
# ones a pull request author can cause.
_SAVING_TRIGGERS = {"schedule", "workflow_dispatch"}


def _writer() -> dict[str, Any]:
    assert (WORKFLOWS / _WRITER).is_file(), f"{_WRITER} does not exist"
    return load_workflow(_WRITER)


def _writer_job() -> dict[str, Any]:
    jobs = _writer()["jobs"]
    assert list(jobs) == ["restore", "index"]
    return job(_writer(), "index")


def _steps(block: dict[str, Any]) -> list[dict[str, Any]]:
    steps = block.get("steps") or []
    assert steps
    return steps


def _named(steps: list[dict[str, Any]], name: str) -> dict[str, Any]:
    found = [step for step in steps if step.get("name") == name]
    assert len(found) == 1, f"expected one step named {name!r}, found {len(found)}"
    return found[0]


def _uses(steps: list[dict[str, Any]], action: str) -> list[dict[str, Any]]:
    return [step for step in steps if str(step.get("uses", "")).split("@")[0] == action]


def _review_steps() -> list[dict[str, Any]]:
    return _steps(job(load_workflow(_REVIEW), "review"))


def _dogfood() -> dict[str, Any]:
    loaded = yaml.safe_load(read_text(_DOGFOOD))
    assert isinstance(loaded, dict)
    return loaded


def _text(value: object) -> str:
    return " ".join(str(value).split())


# --- The writer -------------------------------------------------------------


def test_writer_has_only_triggers_that_may_save_and_no_pull_request_can_cause() -> None:
    triggers = workflow_on(_writer())
    assert set(triggers) == _SAVING_TRIGGERS
    assert list(triggers["workflow_dispatch"]["inputs"]) == ["full"]
    assert triggers["workflow_dispatch"]["inputs"]["full"]["type"] == "boolean"


def test_writer_runs_on_main_and_its_schedule_waits_for_the_operator() -> None:
    allowed = (
        "github.ref == 'refs/heads/main' && (github.event_name == 'workflow_dispatch' "
        "|| vars.HISTORY_INDEX_ENABLED == 'true')"
    )
    assert _text(_writer_job()["if"]) == f"!cancelled() && {allowed}"
    assert _text(job(_writer(), "restore")["if"]) == f"{allowed} && !inputs.full"


def test_writer_starts_from_nothing_when_the_restore_did_not_run() -> None:
    assert _writer_job()["needs"] == "restore"
    assert _text(_writer_job()["if"]).startswith("!cancelled() && ")


def test_writer_permissions_are_exactly_two_read_scopes() -> None:
    expected = {"contents": "read", "pull-requests": "read"}
    assert _writer()["permissions"] == expected
    assert _writer_job().get("permissions", expected) == expected
    minted = _uses(_steps(_writer_job()), "actions/create-github-app-token")
    assert len(minted) == 1
    scopes = {
        name: value for name, value in minted[0]["with"].items() if name.startswith("permission-")
    }
    assert scopes == {"permission-issues": "read", "permission-pull-requests": "read"}


def test_writer_never_checks_out_a_pull_request_ref() -> None:
    checkouts = _uses(_steps(_writer_job()), "actions/checkout")
    assert [step.get("with") for step in checkouts] == [{"persist-credentials": False}]
    source = read_text(f".github/workflows/{_WRITER}")
    assert "github.event.pull_request" not in source
    assert "github.head_ref" not in source


def test_writer_passes_values_through_env() -> None:
    scripts = [step["run"] for step in _steps(_writer_job()) if "run" in step]
    assert len(scripts) == 4
    assert [script for script in scripts if "${{" in script] == []
    sync = _named(_steps(_writer_job()), "Update the review history index")
    assert set(sync["env"]) == {"GH_TOKEN", "MERGECRAFT_REVIEWER_BOT_LOGIN"}


def test_writer_runs_do_not_overlap_and_are_not_cancelled() -> None:
    assert _writer()["concurrency"] == {"group": "history-index", "cancel-in-progress": False}


def test_writer_job_unpacks_no_cache() -> None:
    """A cache another job saved could replace the tools this job runs."""
    steps = _steps(_writer_job())
    setup = _uses(steps, "astral-sh/setup-uv")
    assert [step["with"]["enable-cache"] for step in setup] == [False]
    assert _uses(steps, "./.github/actions/bootstrap") == []
    assert _uses(steps, "actions/cache/restore") == []


def test_writer_saves_with_versioned_unique_key() -> None:
    save = _uses(_steps(_writer_job()), "actions/cache/save")
    assert [step["with"] for step in save] == [{"path": _PATH, "key": _KEY}]


def test_writer_saves_last_and_only_an_index_that_passed_the_check() -> None:
    steps = _steps(_writer_job())
    names = [step.get("name") for step in steps]
    assert names[-5:] == [
        _CHECK,
        "Mint App token",
        "Update the review history index",
        "Check the updated index",
        "Save the index",
    ]
    assert steps[-2]["id"] == "updated"
    assert steps[-1]["if"] == "steps.updated.outputs.status == 'valid'"
    assert "continue-on-error" not in steps[-3]
    assert "continue-on-error" not in steps[-4], "a run without the App's login loses findings"


def test_full_rebuild_starts_without_the_old_index() -> None:
    """``sync --full`` refuses a rebuild that one bounded run cannot finish."""
    assert _text(job(_writer(), "restore")["if"]).endswith("&& !inputs.full")
    assert "--full" not in _named(_steps(_writer_job()), "Update the review history index")["run"]


def test_writer_checks_the_accepted_index_again_before_the_sync_opens_it() -> None:
    names = [step.get("name") for step in _steps(_writer_job())]
    at = names.index(_DOWNLOAD)
    assert names[at : at + 4] == [_DOWNLOAD, _RETRY, _ACCEPT, _CHECK]
    assert _named(_steps(_writer_job()), _ACCEPT)["run"] == f"{_HANDOFF} --writable"


# --- The job that unpacks the cache ------------------------------------------


def _reader_steps() -> list[dict[str, Any]]:
    doc = load_workflow(_READER)
    assert list(doc["jobs"]) == ["restore"]
    return _steps(job(doc, "restore"))


def test_restoring_job_holds_no_secret_and_no_write_scope() -> None:
    doc = load_workflow(_READER)
    source = read_text(f".github/workflows/{_READER}")
    assert doc["permissions"] == {"contents": "read"}
    assert "permissions" not in job(doc, "restore")
    assert "${{ secrets" not in source
    assert "github.token" not in source
    assert "id-token" not in source
    assert list(workflow_on(doc)) == ["workflow_call"]
    assert set(workflow_on(doc)["workflow_call"]) == {"outputs"}, "it takes no input and no secret"
    assert [step for step in _reader_steps() if "env" in step] == []
    checkouts = _uses(_reader_steps(), "actions/checkout")
    assert [step["with"] for step in checkouts] == [{"persist-credentials": False}]
    assert_third_party_uses_sha_pinned(_READER)


def test_restoring_job_cannot_save_a_cache_whoever_calls_it() -> None:
    assert load_workflow(_READER)["cache-mode"] == "read"
    assert [
        step["with"]["enable-cache"] for step in _uses(_reader_steps(), "astral-sh/setup-uv")
    ] == [False]


def test_restoring_job_checks_the_index_and_uploads_one_plain_file() -> None:
    steps = _reader_steps()
    restore, seal, upload = steps[-3:]
    assert restore["name"] == _RESTORE
    assert restore["with"] == {"path": _PATH, "key": _KEY, "restore-keys": f"{_PREFIX}\n"}
    assert seal["id"] == "seal"
    assert seal["run"].endswith("python scripts/history_index_handoff.py seal")
    assert upload["if"] == "steps.seal.outputs.status == 'valid'"
    assert upload["with"] == {
        "name": _ARTIFACT,
        "path": "${{ runner.temp }}/history-handoff/" + _ARTIFACT,
        "archive": False,
        "if-no-files-found": "error",
        "overwrite": True,
        "retention-days": 1,
    }
    assert not _ARTIFACT.startswith("mergecraft-evidence-"), "the verdict reads that pattern"


def test_restoring_job_cannot_fail_its_caller() -> None:
    block = job(load_workflow(_READER), "restore")
    assert block["continue-on-error"] is True
    assert block["timeout-minutes"] <= 10


@pytest.mark.parametrize("document", [_WRITER, _REVIEW, _DOGFOOD])
def test_callers_pass_no_secret_and_grant_only_read(document: str) -> None:
    doc = _dogfood() if document == _DOGFOOD else load_workflow(document)
    callers = [block for block in doc["jobs"].values() if block.get("uses") == _READER_USES]
    assert len(callers) == 1
    assert callers[0]["permissions"] == {"contents": "read"}
    assert set(callers[0]) <= {"name", "needs", "if", "permissions", "uses"}


@pytest.mark.parametrize("document", [_WRITER, _REVIEW, _DOGFOOD])
def test_jobs_with_credentials_take_the_file_without_unpacking(document: str) -> None:
    source, block = {
        _WRITER: ("restore", _writer_job()),
        _REVIEW: ("history", job(load_workflow(_REVIEW), "review")),
        _DOGFOOD: ("history", job(_dogfood(), "review")),
    }[document]
    steps = _steps(block)
    download = _named(steps, _DOWNLOAD)
    accept = _named(steps, _ACCEPT)
    retry = _named(steps, _RETRY)
    at = steps.index(download)
    assert steps[at : at + 3] == [download, retry, accept]
    assert retry["if"] == "steps.history_download.outcome == 'failure'"
    assert retry["with"] == download["with"]
    assert retry["continue-on-error"] is True
    assert download["with"] == {
        "name": _ARTIFACT,
        "path": "${{ runner.temp }}/history-handoff",
        "skip-decompress": True,
    }
    assert download["continue-on-error"] is True
    assert _text(download["if"]).endswith(f"needs.{source}.outputs.status == 'valid'")
    assert accept["env"] == {
        "HISTORY_STATUS": f"${{{{ needs.{source}.outputs.status }}}}",
        "HISTORY_SHA256": f"${{{{ needs.{source}.outputs.sha256 }}}}",
    }
    assert source in as_list(block["needs"])


# --- Every workflow ---------------------------------------------------------


def test_only_the_writer_saves_this_prefix_and_only_one_job_unpacks_it() -> None:
    """The combined action saves too, and a shorter restore prefix would match."""
    _writer()
    savers: set[str] = set()
    readers: set[str] = set()
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        for block in (load_workflow(path.name).get("jobs") or {}).values():
            for step in block.get("steps") or []:
                action = str(step.get("uses", "")).split("@")[0]
                if not action.startswith("actions/cache"):
                    continue
                if "mergecraft-history" not in str(step.get("with")):
                    continue
                (readers if action == "actions/cache/restore" else savers).add(path.name)
    assert savers == {_WRITER}
    assert readers == {_READER}


def test_no_workflow_asks_for_cache_writes_its_trigger_does_not_have() -> None:
    _writer()
    offenders = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        doc = load_workflow(path.name)
        modes = [block.get("cache-mode") for block in (doc, *(doc.get("jobs") or {}).values())]
        offenders += [path.name for mode in modes if str(mode).startswith("write")]
    assert offenders == []


def test_review_workflow_cannot_save_any_cache() -> None:
    """A manual review started on main would otherwise be able to."""
    doc = load_workflow(_REVIEW)
    assert doc.get("cache-mode") == "read"
    assert [name for name, block in doc["jobs"].items() if "cache-mode" in block] == []


# --- The review job ---------------------------------------------------------


def test_index_is_restored_only_for_a_same_repo_pull_request() -> None:
    """A manual run is left out: its own branch's caches would be searched first."""
    assert "head.repo.full_name == github.repository" in str(
        job(load_workflow(_REVIEW), "review")["env"]["IS_SAME_REPO"]
    )
    assert _text(job(load_workflow(_REVIEW), "history")["if"]) == (
        "vars.HISTORY_INDEX_ENABLED == 'true' && github.event_name == 'pull_request_target' && "
        "github.event.pull_request.head.repo.full_name == github.repository && "
        "needs.changes.outputs.image_only != 'true' && "
        "github.event.pull_request.draft == false && "
        "github.event.pull_request.user.login != 'dependabot[bot]'"
    )
    assert _text(_named(_review_steps(), _ACCEPT)["if"]) == _ENABLED
    assert _text(_named(_review_steps(), _DOWNLOAD)["if"]) == (
        f"{_ENABLED} && needs.history.outputs.status == 'valid'"
    )


def test_review_does_not_depend_on_how_the_restore_ended() -> None:
    review = job(load_workflow(_REVIEW), "review")
    assert _text(review["if"]).startswith("always() && ")
    assert "history" not in _text(review["if"])
    others = [
        name
        for name, block in load_workflow(_REVIEW)["jobs"].items()
        if name != "review" and "history" in as_list(block.get("needs"))
    ]
    assert others == []
    for name in (_DOWNLOAD, _RETRY, _ACCEPT):
        step = _named(_review_steps(), name)
        assert step["continue-on-error"] is True
        assert step["timeout-minutes"] <= 5


@pytest.mark.parametrize("name", ["review-codex", "review-backstop", "split-part", "approval-gate"])
def test_skipped_restore_does_not_skip_a_later_job(name: str) -> None:
    """The implicit ``success()`` is false when any job further up was skipped."""
    condition = _text(job(load_workflow(_REVIEW), name)["if"])
    assert condition.startswith(("always()", "!cancelled()"))


def test_review_job_restores_no_cache_and_does_not_open_the_index() -> None:
    assert [s for s in _review_steps() if str(s.get("uses", "")).startswith("actions/cache")] == []
    assert _named(_review_steps(), _ACCEPT)["run"] == _HANDOFF
    assert "history check" not in str(_review_steps())


def test_index_is_accepted_before_any_step_that_handles_the_pull_request() -> None:
    steps = _review_steps()
    accepted = steps.index(_named(steps, _ACCEPT))
    actions = [
        index
        for index, step in enumerate(steps)
        if str(step.get("uses", "")).startswith("alexhawat/mergeCraft@")
    ]
    assert actions
    assert accepted < min(actions)


def test_only_the_review_step_learns_whether_the_index_can_be_used() -> None:
    names = {_DOWNLOAD, _RETRY, _ACCEPT}
    _named(_review_steps(), _ACCEPT)
    readers = [
        step for step in _review_steps() if step.get("name") not in names and "history" in str(step)
    ]
    assert [str(step.get("uses", "")).split("@")[0] for step in readers] == ["alexhawat/mergeCraft"]
    named = {key: value for key, value in readers[0]["env"].items() if "history" in str(value)}
    assert named == {"MERGECRAFT_HISTORY_STATUS": "${{ steps.history.outputs.status }}"}


def test_cache_actions_use_the_repository_pins() -> None:
    _writer()
    pins = {
        step["uses"].split("@")[1]
        for name in ("ci.yml", "ci-cd.yml", _WRITER, _READER)
        for block in load_workflow(name)["jobs"].values()
        for step in block.get("steps") or []
        if str(step.get("uses", "")).startswith("actions/cache")
    }
    assert len(pins) == 1
    assert_third_party_uses_sha_pinned(_WRITER)


def test_dogfood_copy_matches() -> None:
    steps = _steps(job(_dogfood(), "review"))
    for name in (_DOWNLOAD, _RETRY, _ACCEPT):
        assert _named(steps, name) == _named(_review_steps(), name)
    names = [step.get("name") for step in steps]
    assert names.index(_ACCEPT) < names.index("mergeCraft PR review")
    assert _dogfood().get("cache-mode") == "read"


# --- The check step, run for real -------------------------------------------


def _good(path: Path) -> None:
    _save(path, "acme/demo")


def _other_repository(path: Path) -> None:
    _save(path, "other/repo")


def _corrupt(path: Path) -> None:
    path.write_bytes(b"not a database")


def _absent(path: Path) -> None:
    assert not path.exists()


def _save(path: Path, repository: str) -> None:
    with closing(create_index(repository)) as connection:
        save_index(connection, path)


_REAL_CLI = f'exec "{sys.executable}" -m mergecraft "${{@:5}}"'


def _run_check(
    tmp_path: Path, *, uv: str = _REAL_CLI
) -> tuple[subprocess.CompletedProcess[str], str, str]:
    """Run the step's own script with ``uv`` replaced; return the run and its files."""
    script = _named(_steps(_writer_job()), _CHECK)["run"]
    tools = tmp_path / "bin"
    tools.mkdir()
    shim = tools / "uv"
    shim.write_text(f"#!/usr/bin/env bash\n{uv}\n", encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    output, summary = tmp_path / "output", tmp_path / "summary"
    output.touch()
    summary.touch()
    done = subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=REPO_ROOT,
        env={
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_ACTIONS": "true",
            "GITHUB_REPOSITORY": "acme/demo",
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(summary),
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return done, output.read_text(encoding="utf-8"), summary.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("prepare", "status", "kept"),
    [
        (_good, "valid", True),
        (_other_repository, "rejected", False),
        (_corrupt, "rejected", False),
        (_absent, "absent", False),
    ],
)
def test_check_step_succeeds_whatever_was_restored(
    tmp_path: Path, prepare: Any, status: str, kept: bool
) -> None:
    index = tmp_path / "mergecraft" / "history" / INDEX_FILE_NAME
    index.parent.mkdir(parents=True)
    prepare(index)
    done, output, summary = _run_check(tmp_path)
    assert done.returncode == 0, done.stderr
    assert output == f"status={status}\n"
    assert len(summary.splitlines()) == 1
    assert index.exists() is kept


@pytest.mark.parametrize(
    "uv", ["exit 3", 'echo \'{"status": "unknown"}\'', "exit 0", "echo not json", "echo '[1]'"]
)
def test_index_that_could_not_be_checked_is_removed(tmp_path: Path, uv: str) -> None:
    index = tmp_path / "mergecraft" / "history" / INDEX_FILE_NAME
    index.parent.mkdir(parents=True)
    _good(index)
    done, output, summary = _run_check(tmp_path, uv=uv)
    assert done.returncode == 0, done.stderr
    assert output == "status=rejected\n"
    assert "could not be checked" in summary
    assert not index.exists()
