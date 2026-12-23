"""Shadow split planning is recorded evidence only, inside the existing trusted route.

The tests parse the real workflow, execute its reporting script, and drive the real
``shadow-plan`` command against synthetic repositories. No live model, credential or
GitHub API call is made.
"""

from __future__ import annotations

import inspect
import json
import os
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest

from scripts import split_review
from tests.ci.workflow_support import job, load_workflow, workflow_on

_WORKFLOW = "mergecraft.yml"
_REVIEW_JOB = "review"
_MERGECRAFT_ACTION = "alexhawat/mergeCraft@"
_BASELINE_JOBS = {
    "changes",
    "image-review",
    "wait-for-ci",
    "review",
    "review-codex",
    "review-backstop",
    "review-sonnet",
    "split-plan",
    "split-part",
    "split-integration",
    "split-verdict",
    "approval-gate",
}
_BASELINE_MERGECRAFT_STEPS = 7
_BINDING_MODEL = "opencode-go/deepseek-v4.1-flash"
_BINDING_HARNESS = "opencode"
_IMAGE_DIGEST = "sha256:" + "a" * 64


def _steps(job_name: str = _REVIEW_JOB) -> list[dict[str, Any]]:
    steps = job(load_workflow(_WORKFLOW), job_name).get("steps")
    assert isinstance(steps, list), f"{job_name} job steps must be a list"
    return [step for step in steps if isinstance(step, dict)]


def _step(job_name: str, *, step_id: str) -> dict[str, Any] | None:
    for step in _steps(job_name):
        if step.get("id") == step_id:
            return step
    return None


def _shadow_step(step_id: str) -> dict[str, Any]:
    step = _step(_REVIEW_JOB, step_id=step_id)
    assert step is not None, f"review job has no step with id {step_id!r}"
    return step


def _script(step: dict[str, Any]) -> str:
    run = step.get("run")
    assert isinstance(run, str), f"step {step.get('name')!r} has no shell script"
    assert run.strip(), f"step {step.get('name')!r} has an empty shell script"
    return run


class _Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q", "-b", "base")

    def git(self, *args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.run(
            ["git", *identity, *args],
            cwd=self.path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def write(self, relative: str, text: str) -> None:
        target = self.path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")


def _base_files(
    *,
    mode: str = "shadow",
    threshold: int = 400,
    ignore_paths: list[str] | None = None,
) -> dict[str, str]:
    ignored = ignore_paths or []
    ignore_block = ""
    if ignored:
        ignore_block = "  ignorePaths:\n" + "".join(f"    - {pattern}\n" for pattern in ignored)
    config = (
        "models:\n"
        "- opencode-go/deepseek-v4.1-flash\n"
        "providers:\n"
        "- label: opencode-go\n"
        "  harness: opencode\n"
        "  envIndex: 9\n"
        "review:\n"
        f"  splitReview:\n    mode: {mode}\n    threshold:\n      hunks: {threshold}\n"
        f"{ignore_block}"
    )
    return {
        ".mergecraft/config.yaml": config,
        "action.yml": (
            "runs:\n  using: docker\n"
            f'  image: "docker://ghcr.io/alexhawat/mergecraft@{_IMAGE_DIGEST}"\n'
        ),
        "docker/agent-clis/package.json": json.dumps({"dependencies": {"@opencode/cli": "2.5.1"}}),
        "README.md": "base\n",
    }


def _make_repo(
    tmp_path: Path,
    *,
    mode: str = "shadow",
    hunks: int = 401,
    threshold: int = 400,
    ignore_paths: list[str] | None = None,
    hostile_ignored: bool = False,
    raw_diff_sentinel: bool = False,
) -> tuple[_Repo, str, str]:
    repo = _Repo(tmp_path)
    for relative, text in _base_files(
        mode=mode, threshold=threshold, ignore_paths=ignore_paths
    ).items():
        repo.write(relative, text)
    base = repo.commit("base")
    repo.git("switch", "-qc", "head")
    if hostile_ignored:
        repo.write("docs/pwn](evil.example)@team<!--.md", "ignored change\n")
    for number in range(hunks):
        line = f"changed {number}\n"
        if raw_diff_sentinel and number == 0:
            line = "RAW_DIFF_SECRET_SENTINEL\n"
        repo.write(f"src/file_{number:03d}.py", line)
    head = repo.commit("head")
    return repo, base, head


def _run_shadow(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    base: str,
    head: str,
    *,
    summary: Path,
    output: Path,
    action_sha: str | None = None,
    out_path: Path | None = None,
    subprocess_calls: list[Any] | None = None,
) -> int:
    command = getattr(split_review, "_cmd_shadow_plan", None)
    assert callable(command), "shadow-plan command is not implemented"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    for secret in (
        "OPENCODE_GO_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "CODEX_AUTH_JSON",
    ):
        monkeypatch.delenv(secret, raising=False)
    if subprocess_calls is not None:
        original = split_review.subprocess.run

        def recording(*args: Any, **kwargs: Any) -> Any:
            subprocess_calls.append(args[0] if args else kwargs.get("args"))
            return original(*args, **kwargs)

        monkeypatch.setattr(split_review.subprocess, "run", recording)
    out = out_path or tmp_path / "split-shadow-plan.json"
    return split_review.main(
        [
            "shadow-plan",
            "--repo",
            "acme/demo",
            "--pr",
            "7",
            "--base",
            base,
            "--head",
            head,
            "--model",
            _BINDING_MODEL,
            "--action-sha",
            action_sha or base,
            "--out",
            str(out),
        ]
    )


def test_shadow_adds_no_job_no_extra_review_step_and_no_check_name_change() -> None:
    doc = load_workflow(_WORKFLOW)
    assert set(doc["jobs"]) == _BASELINE_JOBS
    starts = [
        step
        for job in doc["jobs"].values()
        if isinstance(job, dict)
        for step in job.get("steps") or []
        if isinstance(step, dict)
        and isinstance(step.get("uses"), str)
        and step["uses"].startswith(_MERGECRAFT_ACTION)
    ]
    assert len(starts) == _BASELINE_MERGECRAFT_STEPS
    assert job(doc, _REVIEW_JOB)["name"] == "mergecraft review attempts"
    assert job(doc, "approval-gate")["name"] == "mergecraft review"
    on = workflow_on(doc)
    assert isinstance(on, dict)
    assert set(on["workflow_dispatch"]["inputs"]) == {
        "prompt",
        "read_full_diff",
        "split_parts",
        "split_only",
        "split_carry",
    }


def test_shadow_runs_before_the_single_review_call_and_leaves_its_inputs_unchanged() -> None:
    steps = _steps()
    shadow = _shadow_step("shadow_plan")
    action_indexes = [
        index
        for index, step in enumerate(steps)
        if isinstance(step.get("uses"), str) and step["uses"].startswith(_MERGECRAFT_ACTION)
    ]
    assert len(action_indexes) == 1, "shadow must not add a model-call step to review"
    assert steps.index(shadow) < action_indexes[0]
    review_call = steps[action_indexes[0]]
    assert review_call["id"] == "mergecraft_opencode_go"
    with_block = review_call["with"]
    assert with_block["prompt"] == "${{ steps.prompt.outputs.text }}"
    assert with_block["model"] == _BINDING_MODEL
    assert with_block["model_pin"] == "enabled"
    assert with_block["status_checks"] == "enabled"
    assert review_call.get("continue-on-error") is True
    assert _MERGECRAFT_ACTION not in json.dumps(shadow)


def test_shadow_is_same_repo_pull_request_only_and_needs_no_provider_secret() -> None:
    doc = load_workflow(_WORKFLOW)
    shadow = _shadow_step("shadow_plan")
    condition = " ".join(str(shadow.get("if", "")).split())
    assert "github.event_name == 'pull_request_target'" in condition
    assert "github.event.pull_request.head.repo.full_name == github.repository" in condition
    assert "secrets." not in json.dumps(shadow)
    assert "HAS_AUTH" not in json.dumps(shadow)
    assert shadow.get("continue-on-error") is True
    assert shadow.get("timeout-minutes") == 5
    review_if = " ".join(str(job(doc, _REVIEW_JOB).get("if", "")).split())
    assert "!inputs.split_parts" in review_if
    assert "needs.changes.outputs.image_only != 'true'" in review_if
    upload = _shadow_step("shadow_upload")
    assert upload.get("continue-on-error") is True
    assert "secrets." not in json.dumps(upload)


def test_shadow_upload_is_head_bound_and_records_the_plan_file() -> None:
    upload = _shadow_step("shadow_upload")
    assert isinstance(upload.get("uses"), str)
    assert upload["uses"].startswith("actions/upload-artifact@")
    with_block = upload["with"]
    assert isinstance(with_block, dict)
    assert "github.event.pull_request.head.sha" in str(with_block["name"])
    assert "split-shadow-plan.json" in str(with_block["path"])
    assert with_block.get("if-no-files-found") == "error"
    assert with_block.get("retention-days") == 14
    condition = " ".join(str(upload.get("if", "")).split())
    assert "always()" in condition
    assert "steps.shadow_plan.outputs.written == 'true'" in condition


def test_shadow_execution_without_credentials_records_head_bound_artifact_and_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, base, head = _make_repo(tmp_path, hunks=401)
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    calls: list[Any] = []
    code = _run_shadow(
        monkeypatch,
        tmp_path,
        base,
        head,
        summary=summary,
        output=output,
        subprocess_calls=calls,
    )
    assert code == 0
    assert calls, "shadow planning should use git only"
    for call in calls:
        assert isinstance(call, (list, tuple))
        assert call[0] == "git", f"shadow planning spawned a non-git tool: {call!r}"
    artifact_path = tmp_path / "split-shadow-plan.json"
    result = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert result["schema_version"] == 1
    assert result["head"]["sha"] == head
    assert result["binding"]["model"] == _BINDING_MODEL
    assert result["binding"]["harness"] == _BINDING_HARNESS
    assert result["binding"]["harness_version"] == "2.5.1"
    assert result["binding"]["action_image"] == _IMAGE_DIGEST
    assert result["status"] == "no_valid_sizing"
    text = summary.read_text(encoding="utf-8")
    assert "Observed" in text
    assert "Predicted" in text
    assert "No review was started" in text
    assert "written=true" in output.read_text(encoding="utf-8")
    assert repo.git("rev-parse", "HEAD") == head


@pytest.mark.parametrize("mode", ["off", "manual", "auto"])
def test_shadow_command_does_nothing_outside_shadow_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _, base, head = _make_repo(tmp_path, mode=mode, hunks=401)
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    code = _run_shadow(monkeypatch, tmp_path, base, head, summary=summary, output=output)
    assert code == 0
    assert not (tmp_path / "split-shadow-plan.json").exists()
    assert summary.read_text(encoding="utf-8") == ""
    assert "written=true" not in output.read_text(encoding="utf-8")


def test_shadow_planning_failure_is_reported_without_changing_the_verdict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, _base, _head = _make_repo(tmp_path, hunks=1)
    repo.write(
        ".mergecraft/config.yaml",
        "review:\n  splitReview:\n    mode: shadow\n    notASetting: true\n",
    )
    broken_base = repo.commit("invalid base config")
    repo.write("src/change.py", "change\n")
    head = repo.commit("head")
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    code = _run_shadow(monkeypatch, tmp_path, broken_base, head, summary=summary, output=output)
    assert code == 1
    artifact = json.loads((tmp_path / "split-shadow-plan.json").read_text(encoding="utf-8"))
    assert artifact["status"] == "error"
    assert artifact["head"]["sha"] == head
    text = summary.read_text(encoding="utf-8")
    assert "failed" in text.lower()
    assert "unchanged" in text.lower()
    assert "written=true" in output.read_text(encoding="utf-8")
    captured = capsys.readouterr()
    shown = captured.out + captured.err
    assert "::warning title=mergecraft split shadow plan::" in shown
    assert "::error" not in shown


def _run_report_script(
    script: str, env: dict[str, str], summary: Path
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "GITHUB_STEP_SUMMARY": str(summary),
            **env,
        },
    )


def test_shadow_report_reports_planning_and_upload_failures_without_failing(
    tmp_path: Path,
) -> None:
    report = _shadow_step("shadow_report")
    assert report.get("continue-on-error") is True
    assert "always()" in " ".join(str(report.get("if", "")).split())
    script = _script(report)
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")

    denied = _run_report_script(
        script,
        {
            "PLAN_OUTCOME": "success",
            "PLAN_WRITTEN": "true",
            "UPLOAD_OUTCOME": "failure",
        },
        summary,
    )
    assert denied.returncode == 0, denied.stderr
    text = summary.read_text(encoding="utf-8")
    assert "upload failed" in text.lower()
    assert "unchanged" in text.lower()

    failed = _run_report_script(
        script,
        {
            "PLAN_OUTCOME": "failure",
            "PLAN_WRITTEN": "false",
            "UPLOAD_OUTCOME": "skipped",
        },
        summary,
    )
    assert failed.returncode == 0, failed.stderr
    text = summary.read_text(encoding="utf-8")
    assert "planning failed" in text.lower()
    assert "unchanged" in text.lower()


def test_shadow_summary_escapes_hostile_filename_and_keeps_secrets_and_diff_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, base, head = _make_repo(
        tmp_path,
        hunks=2,
        threshold=1,
        ignore_paths=["docs/*"],
        hostile_ignored=True,
        raw_diff_sentinel=True,
    )
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "SUPER_SECRET_SENTINEL_VALUE")
    code = _run_shadow(monkeypatch, tmp_path, base, head, summary=summary, output=output)
    assert code == 0
    text = summary.read_text(encoding="utf-8")
    artifact = (tmp_path / "split-shadow-plan.json").read_text(encoding="utf-8")
    for surface in (text, artifact):
        assert "SUPER_SECRET_SENTINEL_VALUE" not in surface
        assert "RAW_DIFF_SECRET_SENTINEL" not in surface
    assert "](evil.example)" not in text
    assert "<!--" not in text
    assert "@team" not in text
    assert "Ignored" in text or "ignored" in text


def test_shadow_docs_describe_the_operator_view_and_recovery() -> None:
    path = Path(__file__).resolve().parents[2] / "docs" / "workflows.md"
    text = path.read_text(encoding="utf-8")
    assert "shadow" in text
    assert "mergecraft-split-shadow-plan" in text
    assert "Observed" in text
    assert "Predicted" in text


def test_shadow_setup_failure_is_isolated_and_reported_with_a_warning(
    tmp_path: Path,
) -> None:
    setup = _shadow_step("shadow_uv")
    assert isinstance(setup.get("uses"), str)
    assert setup["uses"].startswith("astral-sh/setup-uv@")
    assert setup.get("continue-on-error") is True
    setup_condition = " ".join(str(setup.get("if", "")).split())
    assert "github.event_name == 'pull_request_target'" in setup_condition
    assert "github.event.pull_request.head.repo.full_name == github.repository" in setup_condition
    shadow_condition = " ".join(str(_shadow_step("shadow_plan").get("if", "")).split())
    assert "steps.shadow_uv.outcome == 'success'" in shadow_condition
    report = _shadow_step("shadow_report")
    env = report.get("env")
    assert isinstance(env, dict)
    assert env.get("UV_OUTCOME") == "${{ steps.shadow_uv.outcome }}"
    report_condition = " ".join(str(report.get("if", "")).split())
    assert "steps.shadow_uv.outcome != 'skipped'" in report_condition
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")
    done = _run_report_script(
        _script(report),
        {
            "UV_OUTCOME": "failure",
            "PLAN_OUTCOME": "skipped",
            "PLAN_WRITTEN": "false",
            "UPLOAD_OUTCOME": "skipped",
        },
        summary,
    )
    assert done.returncode == 0, done.stderr
    assert "::warning" in done.stdout
    assert "setup failed" in done.stdout.lower()
    text = summary.read_text(encoding="utf-8")
    assert "setup failed" in text.lower()
    assert "unchanged" in text.lower()


def test_shadow_missing_pinned_commit_does_not_expose_raw_git_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_repo(tmp_path, hunks=1)
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    missing = "0" * 40
    code = _run_shadow(monkeypatch, tmp_path, missing, "1" * 40, summary=summary, output=output)
    assert code == 1
    artifact = (tmp_path / "split-shadow-plan.json").read_text(encoding="utf-8")
    text = summary.read_text(encoding="utf-8")
    for surface in (artifact, text):
        assert "fatal:" not in surface
        assert "Not a valid object" not in surface
        assert "diff --git" not in surface
        assert "ls-tree" not in surface
    parsed = json.loads(artifact)
    assert parsed["status"] == "error"
    assert parsed["reasons"]


def test_shadow_fetches_the_pinned_head_after_a_force_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin_path = tmp_path / "origin"
    origin = _Repo(origin_path)
    for relative, text in _base_files(threshold=1).items():
        origin.write(relative, text)
    base = origin.commit("base")
    origin.git("switch", "-qc", "feature")
    origin.write("src/a.py", "a\n")
    origin.write("src/b.py", "b\n")
    head = origin.commit("pinned head")
    origin.git("update-ref", "refs/pull/7/head", head)
    origin.write("src/later.py", "later\n")
    origin.commit("force pushed branch away from the pinned head")

    workspace = tmp_path / "work"
    subprocess.run(
        [
            "git",
            "clone",
            "-q",
            "--branch",
            "base",
            "--single-branch",
            "--no-local",
            str(origin.path),
            str(workspace),
        ],
        check=True,
        capture_output=True,
    )
    present = subprocess.run(
        ["git", "cat-file", "-e", f"{head}^{{commit}}"],
        cwd=workspace,
        check=False,
        capture_output=True,
    )
    assert present.returncode != 0, "fixture must start without the pinned head object"
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    code = _run_shadow(monkeypatch, workspace, base, head, summary=summary, output=output)
    assert code == 0
    artifact = json.loads((workspace / "split-shadow-plan.json").read_text(encoding="utf-8"))
    assert artifact["head"]["sha"] == head
    assert artifact["status"] == "no_valid_sizing"
    fetched = subprocess.run(
        ["git", "cat-file", "-e", f"{head}^{{commit}}"],
        cwd=workspace,
        check=False,
        capture_output=True,
    )
    assert fetched.returncode == 0


def test_binding_harness_is_resolved_from_base_model_routing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.agents.resolution.runtime import resolve_harness
    from mergecraft.analyzers.settings_pin import repo_settings_from_text

    monkeypatch.chdir(tmp_path)
    binding_fn = getattr(split_review, "binding_from_base", None)
    assert callable(binding_fn), "binding_from_base is not implemented"
    assert "harness" not in inspect.signature(binding_fn).parameters
    repo = _Repo(tmp_path)
    for relative, text in _base_files().items():
        repo.write(relative, text)
    base = repo.commit("base")
    settings = repo_settings_from_text(_base_files()[".mergecraft/config.yaml"])
    expected = resolve_harness(settings, _BINDING_MODEL)
    binding = cast("dict[str, Any]", binding_fn(base, model=_BINDING_MODEL, action_sha=base))
    assert binding["harness"] == expected
    assert binding["harness"] == _BINDING_HARNESS


def test_dogfood_mirror_disposition_is_documented() -> None:
    path = Path(__file__).resolve().parents[2] / "docs" / "artifacts" / "dogfood-main-landing.md"
    text = path.read_text(encoding="utf-8")
    assert "dogfood-mergecraft.yml" in text
    normalized = " ".join(text.lower().split())
    assert "shadow" in normalized
    assert "does not include" in normalized


def test_shadow_step_passes_the_real_action_pin_to_the_planner() -> None:
    shadow = _shadow_step("shadow_plan")
    env = shadow.get("env")
    assert isinstance(env, dict)
    assert env.get("SHADOW_ACTION_SHA") == "${{ env.MERGECRAFT_ACTION_SHA }}"
    script = _script(shadow)
    assert '--action-sha "${SHADOW_ACTION_SHA}"' in script


def test_binding_reads_action_files_at_the_pin_not_a_newer_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    repo = _Repo(tmp_path)
    for relative, text in _base_files().items():
        repo.write(relative, text)
    pin = repo.commit("action pin")
    newer_digest = "sha256:" + "f" * 64
    repo.write(
        "action.yml",
        "runs:\n  using: docker\n"
        f'  image: "docker://ghcr.io/alexhawat/mergecraft@{newer_digest}"\n',
    )
    repo.write(
        "docker/agent-clis/package.json",
        json.dumps({"dependencies": {"@opencode/cli": "9.9.9"}}),
    )
    base = repo.commit("newer base")
    binding_fn = getattr(split_review, "binding_from_base", None)
    assert callable(binding_fn)
    assert "action_sha" in inspect.signature(binding_fn).parameters
    binding = cast(
        "dict[str, Any]",
        binding_fn(base, model=_BINDING_MODEL, action_sha=pin),
    )
    assert binding["action_image"] == _IMAGE_DIGEST
    assert binding["harness_version"] == "2.5.1"


@pytest.mark.parametrize("bad_pin", ["short", "not-a-sha", "0" * 40])
def test_binding_rejects_an_invalid_or_unavailable_action_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_pin: str
) -> None:
    monkeypatch.chdir(tmp_path)
    repo = _Repo(tmp_path)
    for relative, text in _base_files().items():
        repo.write(relative, text)
    base = repo.commit("base")
    binding_fn = getattr(split_review, "binding_from_base", None)
    assert callable(binding_fn)
    assert "action_sha" in inspect.signature(binding_fn).parameters
    with pytest.raises(split_review.SplitReviewError, match="Action"):
        binding_fn(base, model=_BINDING_MODEL, action_sha=bad_pin)


@pytest.mark.parametrize(
    "image_line",
    [
        '  image: "docker://ghcr.io/someone/other@sha256:' + "c" * 64 + '"\n',
        '  image: "docker://ghcr.io/alexhawat/mergecraft:latest"\n',
    ],
    ids=["wrong-image", "mutable-tag"],
)
def test_binding_rejects_a_mismatched_action_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, image_line: str
) -> None:
    monkeypatch.chdir(tmp_path)
    repo = _Repo(tmp_path)
    for relative, text in _base_files().items():
        repo.write(relative, text)
    repo.write("action.yml", "runs:\n  using: docker\n" + image_line)
    base = repo.commit("mismatched action")
    binding_fn = getattr(split_review, "binding_from_base", None)
    assert callable(binding_fn)
    assert "action_sha" in inspect.signature(binding_fn).parameters
    with pytest.raises(split_review.SplitReviewError, match="Action"):
        binding_fn(base, model=_BINDING_MODEL, action_sha=base)


@pytest.mark.parametrize("mode", ["off", "manual", "auto"])
def test_shadow_mode_check_skips_head_and_action_lookups_outside_shadow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
) -> None:
    _, base, _head = _make_repo(tmp_path, mode=mode, hunks=401)
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    calls: list[Any] = []
    code = _run_shadow(
        monkeypatch,
        tmp_path,
        base,
        "1" * 40,
        action_sha="2" * 40,
        summary=summary,
        output=output,
        subprocess_calls=calls,
    )
    assert code == 0
    assert not (tmp_path / "split-shadow-plan.json").exists()
    assert summary.read_text(encoding="utf-8") == ""
    assert "written=true" not in output.read_text(encoding="utf-8")
    shown = capsys.readouterr()
    assert "::warning" not in shown.out + shown.err
    assert "::error" not in shown.out + shown.err
    fetches = [call for call in calls if isinstance(call, (list, tuple)) and "fetch" in call]
    assert not fetches


def test_shadow_write_failure_emits_warning_not_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, base, head = _make_repo(tmp_path, hunks=401)
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    missing_out = tmp_path / "missing-dir" / "split-shadow-plan.json"
    code = _run_shadow(
        monkeypatch,
        tmp_path,
        base,
        head,
        summary=summary,
        output=output,
        out_path=missing_out,
    )
    assert code == 1
    assert not missing_out.exists()
    assert "written=false" in output.read_text(encoding="utf-8")
    shown = capsys.readouterr()
    text = shown.out + shown.err
    assert "::warning title=mergecraft split shadow plan::" in text
    assert "::error" not in text
