"""The pin automation's contracts, exercised by running its shell snippets.

The subjects are read back out of ``$GITHUB_OUTPUT`` and the push/PR behaviour
is read from recording ``git``, ``gh`` and ``make`` stubs. Both stages push and
open a PR against ``test`` with the App token; merging stays human.
"""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING, Any

from tests.ci.workflow_support import REPO_ROOT, job, load_workflow

if TYPE_CHECKING:
    from pathlib import Path

_WORKFLOW = "bump-action-pin.yml"
_JOB = "prepare"
_SUBJECT_CAP = 72
_DIGEST = "sha256:" + "a" * 64
_MANIFEST_COMMIT = "b" * 40
_APP_TOKEN = "not-a-real-token"
_STUB_PREAMBLE = (
    "set -euo pipefail\n"
    'make() { printf "%s base=%s\\n" "$*" "${RELEASE_BASE_BRANCH:-}" >> "$MAKE_CALL_LOG"; return 0; }\n'
    'git() { printf "%s\\n" "$*" >> "$GIT_CALL_LOG"; case "$1" in diff) return 1 ;; esac; return 0; }\n'
    'gh() { printf "%s\\n" "$*" >> "$GH_CALL_LOG"; '
    'case "$*" in *"pr list"*) return 0 ;; *"pr create"*) echo "https://example.test/pr/1" ;; esac; return 0; }\n'
)


def _steps() -> list[dict[str, Any]]:
    return list(job(load_workflow(_WORKFLOW), _JOB)["steps"])


def _workflow_env() -> dict[str, str]:
    """The workflow-level ``env:`` every step inherits on a runner."""
    return {str(k): str(v) for k, v in (load_workflow(_WORKFLOW).get("env") or {}).items()}


def _make_calls(step_name: str, tmp_path: Path) -> str:
    log = tmp_path / f"{step_name.lower().replace(' ', '-')}.make"
    return log.read_text(encoding="utf-8") if log.exists() else ""


def _run_step(
    step: dict[str, Any],
    *,
    env: dict[str, str],
    tmp_path: Path,
) -> tuple[subprocess.CompletedProcess[str], str, str, str, str]:
    """Execute one step's ``run`` body under stubs.

    Returns ``(process, step_summary, git_calls, gh_calls, github_output)``.
    """
    label = str(step.get("name", "step")).lower().replace(" ", "-")
    summary_path = tmp_path / f"{label}.summary"
    output_path = tmp_path / f"{label}.output"
    git_log = tmp_path / f"{label}.git"
    gh_log = tmp_path / f"{label}.gh"
    script = _STUB_PREAMBLE + str(step["run"]) + "\n"
    full_env = {
        **os.environ,
        **_workflow_env(),
        **env,
        "MAKE_CALL_LOG": str(tmp_path / f"{label}.make"),
        "GITHUB_OUTPUT": str(output_path),
        "GITHUB_STEP_SUMMARY": str(summary_path),
        "GIT_CALL_LOG": str(git_log),
        "GH_CALL_LOG": str(gh_log),
    }
    proc = subprocess.run(
        ["bash", "-c", script],
        cwd=REPO_ROOT,
        env=full_env,
        capture_output=True,
        text=True,
        check=False,
    )
    summary = summary_path.read_text(encoding="utf-8") if summary_path.exists() else ""
    calls = git_log.read_text(encoding="utf-8") if git_log.exists() else ""
    gh_calls = gh_log.read_text(encoding="utf-8") if gh_log.exists() else ""
    output = output_path.read_text(encoding="utf-8") if output_path.exists() else ""
    return proc, summary, calls, gh_calls, output


def _step_named(name: str) -> dict[str, Any]:
    for step in _steps():
        if step.get("name") == name:
            return step
    raise AssertionError(f"step {name!r} missing from {_WORKFLOW}")


def _title_from_output(github_output: str) -> str:
    for line in github_output.splitlines():
        if line.startswith("title="):
            return line[len("title=") :]
    raise AssertionError(f"step did not write a title to $GITHUB_OUTPUT: {github_output!r}")


def _title_for_stage(stage: str, tmp_path: Path) -> str:
    env = {
        "STAGE": stage,
        "IMAGE_DIGEST": _DIGEST,
        "SHORT": "abcd1234",
        "MANIFEST_COMMIT": _MANIFEST_COMMIT,
        "SOURCE_REVISION": "c" * 40,
        "GH_TOKEN": _APP_TOKEN,
    }
    proc, _summary, _calls, _gh_calls, output = _run_step(
        _step_named("Prepare the change"), env=env, tmp_path=tmp_path
    )
    assert proc.returncode == 0, (
        f"stage={stage} prepare snippet failed:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    return _title_from_output(output)


def test_manifest_stage_subject_is_within_the_commit_cap(tmp_path: Path) -> None:
    title = _title_for_stage("manifest", tmp_path)
    assert title.startswith("chore(action): ")
    assert len(title) <= _SUBJECT_CAP, (
        f"stage=manifest subject is {len(title)} characters (cap {_SUBJECT_CAP}): {title!r}"
    )


def test_pin_stage_subject_is_within_the_commit_cap(tmp_path: Path) -> None:
    title = _title_for_stage("pin", tmp_path)
    assert title.startswith("chore(action): ")
    assert len(title) <= _SUBJECT_CAP, (
        f"stage=pin subject is {len(title)} characters (cap {_SUBJECT_CAP}): {title!r}"
    )


def _pin_env() -> dict[str, str]:
    return {
        "EVENT": "workflow_dispatch",
        "INPUT_STAGE": "pin",
        "INPUT_MANIFEST": _MANIFEST_COMMIT,
        "MERGED_COMMIT": "",
        "STAGE": "pin",
        "IMAGE_DIGEST": "",
        "SHORT": "",
        "MANIFEST_COMMIT": _MANIFEST_COMMIT,
        "SOURCE_REVISION": "",
        "GH_TOKEN": _APP_TOKEN,
        "BRANCH": f"chore/action-pin-{_MANIFEST_COMMIT[:8]}",
        "TITLE": "chore(action): pin self-review to verified manifest bbbbbbbb",
        "PR_URL": "",
    }


def test_pin_stage_pushes_the_branch(tmp_path: Path) -> None:
    proc, _summary, calls, _gh_calls, _output = _run_step(
        _step_named("Push the branch"), env=_pin_env(), tmp_path=tmp_path
    )
    assert proc.returncode == 0, f"push step failed:\n{proc.stdout}\n{proc.stderr}"
    pushes = [line for line in calls.splitlines() if line.startswith("push")]
    assert pushes, "the pin stage must push its branch; it invoked no push"


def test_pin_stage_opens_a_pr_with_the_app_token(tmp_path: Path) -> None:
    step = _step_named("Open the pull request")
    assert (step.get("env") or {}).get("GH_TOKEN") == "${{ steps.app-token.outputs.token }}"
    proc, _summary, _calls, gh_calls, output = _run_step(step, env=_pin_env(), tmp_path=tmp_path)
    assert proc.returncode == 0, f"PR step failed:\n{proc.stdout}\n{proc.stderr}"
    assert "pr create" in gh_calls, f"no PR was opened; gh called: {gh_calls!r}"
    assert "url=https://example.test/pr/1" in output


def _stage_for(event: str, input_stage: str, tmp_path: Path) -> str:
    env = {
        "EVENT": event,
        "INPUT_STAGE": input_stage,
        "INPUT_MANIFEST": _MANIFEST_COMMIT if input_stage == "pin" else "",
        "MANIFEST_SHA": _MANIFEST_COMMIT if event == "pull_request" else "",
    }
    # One directory per run: the stubs append to their logs and to the output file.
    run_dir = tmp_path / f"{event}-{input_stage or 'none'}"
    run_dir.mkdir()
    proc, _summary, _calls, _gh_calls, output = _run_step(
        _step_named("Resolve the stage and its inputs"), env=env, tmp_path=run_dir
    )
    assert proc.returncode == 0, f"stage step failed:\n{proc.stdout}\n{proc.stderr}"
    stages = [line[len("stage=") :] for line in output.splitlines() if line.startswith("stage=")]
    assert len(stages) == 1, output
    return stages[0]


def test_a_merged_manifest_pr_starts_the_pin_stage(tmp_path: Path) -> None:
    """The stage decides the checkout: ``pin`` reads ``test``, anything else ``main``."""
    assert _stage_for("pull_request", "", tmp_path) == "pin"
    assert _stage_for("workflow_dispatch", "pin", tmp_path) == "pin"
    assert _stage_for("workflow_dispatch", "manifest", tmp_path) == "manifest"


def test_both_stages_open_their_pr_against_test(tmp_path: Path) -> None:
    """Only ``test`` merges into ``main``; a PR into ``main`` from here never could."""
    manifest_env = {
        **_pin_env(),
        "STAGE": "manifest",
        "BRANCH": "chore/action-manifest-abcd1234",
        "SOURCE_REVISION": "c" * 40,
        "IMAGE_DIGEST": _DIGEST,
    }
    for env in (_pin_env(), manifest_env):
        # One directory per run: the stubs append to their logs.
        run_dir = tmp_path / env["STAGE"]
        run_dir.mkdir()
        proc, _summary, _calls, gh_calls, _output = _run_step(
            _step_named("Open the pull request"), env=env, tmp_path=run_dir
        )
        assert proc.returncode == 0, f"PR step failed:\n{proc.stdout}\n{proc.stderr}"
        creates = [line for line in gh_calls.splitlines() if line.startswith("pr create")]
        assert len(creates) == 1, gh_calls
        assert creates[0].startswith(f"pr create --base test --head {env['BRANCH']} ")


def test_the_pin_stage_prepares_against_test(tmp_path: Path) -> None:
    """C is merged into ``test`` and is not on ``main`` until the next promotion."""
    name = "Prepare the change"
    proc, _summary, _calls, _gh_calls, output = _run_step(
        _step_named(name), env=_pin_env(), tmp_path=tmp_path
    )
    assert proc.returncode == 0, f"prepare step failed:\n{proc.stdout}\n{proc.stderr}"
    assert _make_calls(name, tmp_path).splitlines() == ["action-pin-prepare base=test"]
    assert f"branch=chore/action-pin-{_MANIFEST_COMMIT[:8]}" in output


def test_the_manifest_stage_does_not_choose_a_pin_base(tmp_path: Path) -> None:
    name = "Prepare the change"
    env = {**_pin_env(), "STAGE": "manifest", "SHORT": "abcd1234", "IMAGE_DIGEST": _DIGEST}
    proc, _summary, _calls, _gh_calls, _output = _run_step(
        _step_named(name), env=env, tmp_path=tmp_path
    )
    assert proc.returncode == 0, f"prepare step failed:\n{proc.stdout}\n{proc.stderr}"
    assert _make_calls(name, tmp_path).splitlines() == ["action-manifest-prepare base="]


def test_pr_bodies_say_how_the_change_reaches_main(tmp_path: Path) -> None:
    """The body is written to a file handed to ``gh``; read it through the stub."""
    step = dict(_step_named("Open the pull request"))
    step["run"] = str(step["run"]).replace('rm -f "$body_file"', 'cat "$body_file"')
    proc, _summary, _calls, _gh_calls, _output = _run_step(step, env=_pin_env(), tmp_path=tmp_path)
    assert proc.returncode == 0, f"PR step failed:\n{proc.stdout}\n{proc.stderr}"
    assert "merged into `test`" in proc.stdout
    assert "It reaches `main` with the next promotion of `test`" in proc.stdout
    assert "Merge with a **merge commit**, not a squash." in proc.stdout


def test_pin_stage_summary_says_merge_with_a_merge_commit(tmp_path: Path) -> None:
    proc, summary, _calls, _gh_calls, _output = _run_step(
        _step_named("Summarise the next step"), env=_pin_env(), tmp_path=tmp_path
    )
    assert proc.returncode == 0, f"summary step failed:\n{proc.stdout}\n{proc.stderr}"
    assert "Merge it with a merge commit" in summary
    assert _MANIFEST_COMMIT in summary


def test_header_says_merging_stays_human() -> None:
    header = (REPO_ROOT / ".github" / "workflows" / _WORKFLOW).read_text(encoding="utf-8")
    assert "What stays human: merging" in header
    assert "never merges" in header
