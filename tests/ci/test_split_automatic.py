"""Automatic split routing and reservation integration contracts.

Synthetic repositories only: base settings decide the route, head-side files are data,
and reservation calls are offline mocks of the real transactional service tested in
``test_split_reservation_service.py``. No live model, credential or deployment is used.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest

from scripts import split_review
from tests.ci.workflow_support import job, load_workflow

_WORKFLOW = "mergecraft.yml"
_MODEL = "opencode-go/deepseek-v4.1-flash"
_IMAGE_DIGEST = "sha256:" + "a" * 64
_PACKAGE = "2.5.1"
_HEAD = "a" * 40
_BASE = "b" * 40
_CHANGE = "acme/demo#7"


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


def _config(
    *,
    mode: str = "auto",
    threshold: int = 2,
    max_runs: int = 6,
    concurrency: int = 2,
    max_parts: int = 4,
) -> str:
    return (
        "models:\n"
        f"- {_MODEL}\n"
        "providers:\n"
        "- label: opencode-go\n"
        "  harness: opencode\n"
        "  envIndex: 9\n"
        "review:\n"
        "  splitReview:\n"
        f"    mode: {mode}\n"
        "    threshold:\n"
        f"      hunks: {threshold}\n"
        f"    maxParts: {max_parts}\n"
        f"    concurrency: {concurrency}\n"
        f"    maxRuns: {max_runs}\n"
    )


def _sizing_table(
    *,
    max_part_hunks: int = 2,
    max_part_diff_lines: int = 2_000,
    completed: int = 190,
    measured: int = 200,
) -> str:
    row = {
        "model": _MODEL,
        "harness": "opencode",
        "harness_version": _PACKAGE,
        "action_image": _IMAGE_DIGEST,
        "coverage_implementation": "mergecraft-coverage-v1",
        "max_part_hunks": max_part_hunks,
        "max_part_diff_lines": max_part_diff_lines,
        "measured_parts": measured,
        "completed_parts": completed,
        "lower_bound": split_review.wilson_lower_bound(completed, measured),
        "method": "wilson-one-sided-95",
        "date": "2026-12-23",
    }
    return json.dumps(
        {
            "schemaVersion": 1,
            "kind": "mergecraft-split-sizing-table",
            "method": "wilson-one-sided-95",
            "minSamples": 200,
            "targetCompletion": 0.9,
            "rows": [row],
        }
    )


def _repo_with_hunks(
    tmp_path: Path,
    *,
    hunks: int = 3,
    threshold: int = 2,
    mode: str = "auto",
    max_runs: int = 6,
    concurrency: int = 2,
    include_sizing: bool = True,
    include_config: bool = True,
    head_extra: dict[str, str] | None = None,
    base_sizing_text: str | None = None,
) -> tuple[_Repo, str, str]:
    repo = _Repo(tmp_path)
    if include_config:
        repo.write(
            ".mergecraft/config.yaml",
            _config(mode=mode, threshold=threshold, max_runs=max_runs, concurrency=concurrency),
        )
    if include_sizing:
        repo.write(".mergecraft/split-sizing.json", base_sizing_text or _sizing_table())
    repo.write(
        "action.yml",
        "runs:\n  using: docker\n"
        f'  image: "docker://ghcr.io/alexhawat/mergecraft@{_IMAGE_DIGEST}"\n',
    )
    repo.write(
        "docker/agent-clis/package.json",
        json.dumps({"dependencies": {"@opencode/cli": _PACKAGE}}),
    )
    repo.write("README.md", "base\n")
    base = repo.commit("base")
    repo.git("switch", "-qc", "head")
    for number in range(hunks):
        repo.write(f"src/file_{number:03d}.py", f"changed {number}\n")
    for path, text in (head_extra or {}).items():
        repo.write(path, text)
    head = repo.commit("head")
    return repo, base, head


class _FakeReservation:
    def __init__(
        self, *, error: split_review.ReservationClientError | None = None, malformed: bool = False
    ) -> None:
        self.error = error
        self.malformed = malformed
        self.calls: list[dict[str, Any]] = []

    def reserve_plan(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        parts = int(kwargs["parts"])
        if self.malformed:
            return {"kind": "wrong"}
        reservations = [
            {"reservation_id": f"part-{number}", "kind": "part", "part": number, "state": "planned"}
            for number in range(1, parts + 1)
        ]
        reservations.append(
            {
                "reservation_id": "integration-1",
                "kind": "integration",
                "part": None,
                "state": "planned",
            }
        )
        admissions = [
            {
                "purpose": f"part:{number}:initial",
                "kind": "part",
                "part": number,
                "execution_attempt": 1,
                "token": f"SECRET_ADMISSION_part_{number}_initial",
            }
            for number in range(1, parts + 1)
        ]
        admissions.extend(
            {
                "purpose": f"part:{number}:retry",
                "kind": "retry",
                "part": number,
                "execution_attempt": 2,
                "token": f"SECRET_ADMISSION_part_{number}_retry",
            }
            for number in range(1, parts + 1)
        )
        admissions.append(
            {
                "purpose": "integration:initial",
                "kind": "integration",
                "part": None,
                "execution_attempt": 1,
                "token": "SECRET_ADMISSION_integration_initial",
            }
        )
        return {
            "schema_version": 1,
            "kind": "mergecraft-split-reservation-plan",
            "launch_id": "launch-1",
            "change_id": kwargs["change_id"],
            "head_sha": kwargs["head_sha"],
            "parts": parts,
            "integration": True,
            "max_runs": kwargs["max_runs"],
            "concurrency": kwargs["concurrency"],
            "effective_concurrency": kwargs["concurrency"],
            "used_runs_before": 0,
            "used_runs_after": parts + 1,
            "reservations": reservations,
            "admissions": admissions,
            "run_id": kwargs["run_id"],
            "run_attempt": kwargs["run_attempt"],
            "idempotent": False,
        }


def _decide(
    tmp_path: Path,
    *,
    repo: str = "acme/demo",
    pr: int = 7,
    base: str = _BASE,
    head: str = _HEAD,
    action_sha: str | None = None,
    credential: bool = True,
    service_url: str = "https://reserve.example",
    fake: _FakeReservation | None = None,
) -> dict[str, Any]:
    return split_review.build_automatic_plan(
        repo=repo,
        pr=pr,
        base=base,
        head=head,
        action_sha=action_sha or base,
        model=_MODEL,
        run_id="1001",
        run_attempt="1",
        credential_present=credential,
        service_url=service_url,
        client=cast("Any", fake or _FakeReservation()),
    )


def test_trusted_auto_above_threshold_reserves_a_fitting_plan_before_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path / "repo", hunks=3, threshold=2)
    monkeypatch.chdir(_repo.path)
    fake = _FakeReservation()
    result = _decide(tmp_path, base=base, head=head, fake=fake)
    assert result["selected"] is True
    plan = result["plan"]
    assert plan["automatic"] is True
    assert plan["change_id"] == _CHANGE
    assert len(plan["parts"]) == 2
    assert plan["reservation"]["launch_id"] == "launch-1"
    assert plan["reservation"]["plan_digest"] == split_review.plan_digest(plan)
    assert split_review.reservation_state_problem(plan) is None
    assert len(result["matrix"]) == 2
    assert len(result["admissions"]) == 5
    assert "SECRET_ADMISSION" not in json.dumps(plan)
    assert fake.calls
    assert fake.calls[0]["head_sha"] == head
    assert fake.calls[0]["max_runs"] == 6
    assert fake.calls[0]["concurrency"] == 2


@pytest.mark.parametrize(
    ("hunks", "selected", "code"),
    [(2, False, "no_runnable_plan"), (3, True, "")],
)
def test_threshold_boundary_does_not_qualify_at_the_threshold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    hunks: int,
    selected: bool,
    code: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path / "repo", hunks=hunks, threshold=2)
    monkeypatch.chdir(_repo.path)
    result = _decide(tmp_path, base=base, head=head)
    assert result["selected"] is selected
    assert result["code"] == code


def test_missing_credential_missing_row_and_infeasible_budget_fall_back_to_ordinary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path / "cred", hunks=3)
    monkeypatch.chdir(_repo.path)
    result = _decide(tmp_path, base=base, head=head, credential=False)
    assert (result["selected"], result["code"]) == (False, "missing_credential")
    _repo2, base2, head2 = _repo_with_hunks(tmp_path / "row", hunks=3, include_sizing=False)
    monkeypatch.chdir(_repo2.path)
    result = _decide(tmp_path, base=base2, head=head2)
    assert (result["selected"], result["code"]) == (False, "missing_sizing_row")
    _repo3, base3, head3 = _repo_with_hunks(tmp_path / "budget", hunks=3, max_runs=2)
    monkeypatch.chdir(_repo3.path)
    result = _decide(tmp_path, base=base3, head=head3)
    assert (result["selected"], result["code"]) == (False, "no_runnable_plan")
    assert "maxRuns" in result["reason"]


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("off", "mode_not_auto"), ("manual", "mode_not_auto"), ("shadow", "mode_not_auto")],
)
def test_only_auto_mode_selects_the_automatic_split_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, expected: str
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path / "repo", hunks=3, mode=mode)
    monkeypatch.chdir(_repo.path)
    result = _decide(tmp_path, base=base, head=head)
    assert (result["selected"], result["code"]) == (False, expected)


def test_head_side_script_and_settings_never_change_the_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(
        tmp_path / "base-auto",
        hunks=3,
        mode="auto",
        base_sizing_text=_sizing_table(max_part_hunks=4, max_part_diff_lines=2_000),
        head_extra={
            ".mergecraft/config.yaml": _config(mode="off"),
            ".mergecraft/split-sizing.json": _sizing_table(max_part_hunks=1),
            "scripts/split_review.py": "raise SystemExit('HEAD CODE MUST NOT RUN')\n",
        },
    )
    monkeypatch.chdir(_repo.path)
    result = _decide(tmp_path, base=base, head=head)
    assert result["selected"] is True
    assert result["plan"]["automatic"] is True

    _repo2, base2, head2 = _repo_with_hunks(
        tmp_path / "base-manual",
        hunks=3,
        mode="manual",
        head_extra={".mergecraft/config.yaml": _config(mode="auto")},
    )
    monkeypatch.chdir(_repo2.path)
    result = _decide(tmp_path, base=base2, head=head2)
    assert (result["selected"], result["code"]) == (False, "mode_not_auto")


def test_service_absent_unavailable_ceiling_and_malformed_responses_fall_back_before_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path / "repo", hunks=3)
    monkeypatch.chdir(_repo.path)
    absent = split_review.build_automatic_plan(
        repo="acme/demo",
        pr=7,
        base=base,
        head=head,
        action_sha=base,
        model=_MODEL,
        run_id="1001",
        run_attempt="1",
        credential_present=True,
        service_url="",
    )
    assert (absent["selected"], absent["code"]) == (False, "service_absent")
    unavailable = _decide(
        tmp_path,
        base=base,
        head=head,
        fake=_FakeReservation(
            error=split_review.ReservationClientError("service_unavailable", "down")
        ),
    )
    assert (unavailable["selected"], unavailable["code"]) == (False, "service_unavailable")
    ceiling = _decide(
        tmp_path,
        base=base,
        head=head,
        fake=_FakeReservation(
            error=split_review.ReservationClientError("ceiling_exceeded", "over ceiling")
        ),
    )
    assert (ceiling["selected"], ceiling["code"]) == (False, "ceiling_exceeded")
    malformed = _decide(tmp_path, base=base, head=head, fake=_FakeReservation(malformed=True))
    assert (malformed["selected"], malformed["code"]) == (False, "invalid_service_response")
    assert split_review.reservation_state_problem({"automatic": False}) is None
    assert split_review.reservation_state_problem({"automatic": True}) is not None


def test_auto_prepare_cli_writes_plan_and_safe_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path / "repo", hunks=3)
    monkeypatch.chdir(_repo.path)
    output = tmp_path / "output"
    summary = tmp_path / "summary"
    output.touch()
    summary.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_RUN_ID", "1001")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("SPLIT_RESERVATION_URL", "https://reserve.example")
    monkeypatch.setenv("SPLIT_RESERVATION_AUDIENCE", "aud")
    monkeypatch.setenv("SPLIT_REVIEWER_CREDENTIAL_PRESENT", "true")
    fake = _FakeReservation()

    def factory(url: str, audience: str) -> Any:
        assert url == "https://reserve.example"
        assert audience == "aud"
        return fake

    monkeypatch.setattr(split_review, "ReservationClient", factory)
    out = tmp_path / "plan.json"
    code = split_review.main(
        [
            "auto-prepare",
            "--repo",
            "acme/demo",
            "--pr",
            "7",
            "--base",
            base,
            "--head",
            head,
            "--action-sha",
            base,
            "--model",
            _MODEL,
            "--out",
            str(out),
        ]
    )
    assert code == 0
    text = output.read_text(encoding="utf-8")
    assert "selected=true" in text
    assert "total=2" in text
    assert "admissions=" in text
    plan_text = out.read_text(encoding="utf-8")
    plan = json.loads(plan_text)
    assert plan["automatic"] is True
    assert "SECRET_ADMISSION" not in plan_text
    assert "SECRET_ADMISSION" not in summary.read_text(encoding="utf-8")
    assert "automatic split review" in summary.read_text(encoding="utf-8")


def test_auto_prepare_cli_missing_credential_reports_ordinary_fallback_without_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path / "repo", hunks=3)
    monkeypatch.chdir(_repo.path)
    output = tmp_path / "output"
    output.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_RUN_ID", "1001")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("SPLIT_RESERVATION_URL", "https://reserve.example")
    monkeypatch.setenv("SPLIT_REVIEWER_CREDENTIAL_PRESENT", "false")
    out = tmp_path / "plan.json"
    code = split_review.main(
        [
            "auto-prepare",
            "--repo",
            "acme/demo",
            "--pr",
            "7",
            "--base",
            base,
            "--head",
            head,
            "--action-sha",
            base,
            "--model",
            _MODEL,
            "--out",
            str(out),
        ]
    )
    assert code == 0
    assert not out.exists()
    text = output.read_text(encoding="utf-8")
    assert "selected=false" in text
    assert "reason_code=missing_credential" in text


def test_auto_prepare_cli_missing_commit_is_ordinary_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "output"
    output.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    out = tmp_path / "plan.json"
    code = split_review.main(
        [
            "auto-prepare",
            "--repo",
            "acme/demo",
            "--pr",
            "7",
            "--base",
            "0" * 40,
            "--head",
            "1" * 40,
            "--action-sha",
            "0" * 40,
            "--model",
            _MODEL,
            "--out",
            str(out),
        ]
    )
    assert code == 0
    assert "reason_code=missing_commit" in output.read_text(encoding="utf-8")


class _FakeClient:
    def __init__(self, *, fail: str | None = None) -> None:
        self.fail = fail
        self.begin_calls: list[dict[str, Any]] = []
        self.complete_calls: list[dict[str, Any]] = []
        self.throttle_calls: list[dict[str, Any]] = []

    def begin(self, **kwargs: Any) -> dict[str, Any]:
        self.begin_calls.append(kwargs)
        if self.fail is not None:
            raise split_review.ReservationClientError(self.fail, "service unavailable")
        retry = int(kwargs.get("execution_attempt", 1)) == 2
        return {
            "admitted": True,
            "reservation_id": "res-part-1",
            "retry": retry,
            "execution_attempt": 2 if retry else 1,
            "state": "active",
        }

    def complete(self, **kwargs: Any) -> dict[str, Any]:
        self.complete_calls.append(kwargs)
        return {"state": "completed"}

    def report_throttle(self, **kwargs: Any) -> dict[str, Any]:
        self.throttle_calls.append(kwargs)
        return {"effective_concurrency": 1, "changed": True}


def _reserved_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path / "repo", hunks=3)
    monkeypatch.chdir(_repo.path)
    result = _decide(tmp_path, base=base, head=head)
    assert result["selected"] is True
    plan: dict[str, Any] = result["plan"]
    (Path.cwd() / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    return plan


def test_begin_complete_and_throttle_cli_use_the_reserved_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _reserved_plan(tmp_path, monkeypatch)
    fake = _FakeClient()
    monkeypatch.setattr(split_review, "_reservation_client_from_env", lambda: fake)
    monkeypatch.setenv("GITHUB_RUN_ID", "1001")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv(
        "SPLIT_ADMISSIONS",
        json.dumps(
            [
                {
                    "purpose": "part:1:initial",
                    "kind": "part",
                    "part": 1,
                    "execution_attempt": 1,
                    "token": "SECRET_ADMISSION_part_1_initial",
                }
            ]
        ),
    )
    output = tmp_path / "output"
    output.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    lease = tmp_path / "lease.json"
    assert (
        split_review.main(
            [
                "begin-run",
                "--plan",
                "plan.json",
                "--kind",
                "part",
                "--part",
                "1",
                "--job",
                "split-part",
                "--wait-seconds",
                "0",
                "--out",
                str(lease),
            ]
        )
        == 0
    )
    saved = json.loads(lease.read_text(encoding="utf-8"))
    assert saved["reservation_id"] == "res-part-1"
    assert saved["part"] == 1
    assert saved["admission_token"] == "SECRET_ADMISSION_part_1_initial"
    assert fake.begin_calls[0]["launch_id"] == plan["reservation"]["launch_id"]
    assert fake.begin_calls[0]["admission_token"] == "SECRET_ADMISSION_part_1_initial"
    assert "reservation_id=res-part-1" in output.read_text(encoding="utf-8")
    assert "SECRET_ADMISSION" not in output.read_text(encoding="utf-8")

    record = tmp_path / "record.json"
    record.write_text(
        json.dumps(
            {
                "part": 1,
                "result": json.dumps(
                    {"outcome": "failed", "error": {"message": "HTTP 429 rate limit"}}
                ),
            }
        ),
        encoding="utf-8",
    )
    assert (
        split_review.main(["report-throttle", "--lease", str(lease), "--record", str(record)]) == 0
    )
    assert fake.throttle_calls
    assert fake.throttle_calls[0]["part"] == 1
    assert fake.throttle_calls[0]["admission_token"] == "SECRET_ADMISSION_part_1_initial"
    assert (
        split_review.main(["complete-run", "--lease", str(lease), "--outcome", "unfinished"]) == 0
    )
    assert fake.complete_calls[0]["outcome"] == "unfinished"
    assert fake.complete_calls[0]["admission_token"] == "SECRET_ADMISSION_part_1_initial"


def test_worker_reservation_steps_fail_closed_without_service_or_plan_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _reserved_plan(tmp_path, monkeypatch)
    monkeypatch.setattr(
        split_review,
        "_reservation_client_from_env",
        lambda: _FakeClient(fail="service_unavailable"),
    )
    monkeypatch.setenv("GITHUB_RUN_ID", "1001")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv(
        "SPLIT_ADMISSIONS",
        json.dumps(
            [
                {
                    "purpose": "part:1:initial",
                    "kind": "part",
                    "part": 1,
                    "execution_attempt": 1,
                    "token": "SECRET_ADMISSION_part_1_initial",
                }
            ]
        ),
    )
    assert (
        split_review.main(
            [
                "begin-run",
                "--plan",
                "plan.json",
                "--kind",
                "part",
                "--part",
                "1",
                "--out",
                str(tmp_path / "lease.json"),
            ]
        )
        == 1
    )
    bad = dict(plan)
    bad.pop("reservation")
    bad["automatic"] = True
    (Path.cwd() / "bad.json").write_text(json.dumps(bad), encoding="utf-8")
    assert (
        split_review.main(
            [
                "begin-run",
                "--plan",
                "bad.json",
                "--kind",
                "part",
                "--part",
                "1",
                "--out",
                str(tmp_path / "lease2.json"),
            ]
        )
        == 1
    )
    # A reservation state corrupting the plan after reservation is neutral at verdict.
    tampered = {**plan, "parts": list(reversed(plan["parts"]))}
    assert split_review.reservation_state_problem(tampered) is not None


def test_automatic_verdict_requires_reservation_and_publishes_one_approval_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.ci import test_split_review as legacy

    plan = legacy._plan()
    plan["automatic"] = True
    records = legacy._records(plan)
    verdict, reasons = legacy._verdict(plan, records)
    assert verdict == "neutral"
    assert "reservation" in reasons

    reserved = _FakeReservation().reserve_plan(
        change_id=legacy._CHANGE,
        head_sha=legacy._HEAD,
        base_sha="b" * 40,
        plan_digest=split_review.plan_digest(plan),
        parts=len(plan["parts"]),
        max_runs=int(plan["max_runs"]),
        concurrency=2,
        run_id="1001",
        run_attempt="1",
        job="review",
    )
    reserved["plan_digest"] = split_review.plan_digest(plan)
    plan["reservation"] = reserved
    assert split_review.reservation_state_problem(plan) is None
    assert legacy._verdict(plan, records)[0] == "success"

    calls: list[tuple[list[str], dict[str, Any]]] = []

    class _Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(argv: list[str], **kwargs: Any) -> _Done:
        calls.append((argv, json.loads(kwargs["input"])))
        return _Done()

    monkeypatch.setattr(split_review.subprocess, "run", fake_run)
    split_review.publish_approval_check(
        repo="o/r", head_sha=legacy._HEAD, verdict="success", run_id="1001", run_attempt="1"
    )
    assert calls[0][0] == ["gh", "api", "repos/o/r/check-runs", "--input", "-"]
    payload = calls[0][1]
    assert payload["name"] == "mergecraft-approval"
    assert payload["head_sha"] == legacy._HEAD
    assert payload["conclusion"] == "success"
    assert payload["external_id"] == "1001:1"


def test_workflow_auto_route_is_trusted_base_owned_and_selects_one_path() -> None:
    doc = load_workflow(_WORKFLOW)
    review = job(doc, "review")
    permissions = review["permissions"]
    assert permissions["id-token"] == "write", "review-job OIDC must be existing"
    steps = [step for step in review["steps"] if isinstance(step, dict)]
    auto = next(step for step in steps if step.get("id") == "auto_split")
    condition = " ".join(str(auto.get("if", "")).split())
    assert "github.event_name == 'pull_request_target'" in condition
    assert "github.event.pull_request.head.repo.full_name == github.repository" in condition
    env = auto["env"]
    assert env["SPLIT_RESERVATION_URL"] == "${{ vars.MERGECRAFT_SPLIT_RESERVATION_URL }}"
    assert "secrets.OPENCODE_GO_API_KEY !=" in env["SPLIT_REVIEWER_CREDENTIAL_PRESENT"]
    assert env["SPLIT_ACTION_SHA"] == "${{ env.MERGECRAFT_ACTION_SHA }}"
    script = str(auto["run"])
    assert "scripts/split_review.py auto-prepare" in script
    assert "--action-sha" in script
    action_indexes = [
        index
        for index, step in enumerate(steps)
        if isinstance(step.get("uses"), str) and step["uses"].startswith("alexhawat/mergeCraft@")
    ]
    assert action_indexes
    action_steps = [
        step
        for step in steps
        if isinstance(step.get("uses"), str) and step["uses"].startswith("alexhawat/mergeCraft@")
    ]
    assert all(
        "steps.auto_split.outputs.selected != 'true'" in str(step.get("if", ""))
        for step in action_steps
    )
    assert steps.index(auto) < min(action_indexes)
    upload = next(step for step in steps if step.get("id") == "auto_upload")
    assert upload["if"] == "${{ steps.auto_split.outputs.selected == 'true' }}"
    assert upload["with"]["name"] == "mergecraft-split-review-plan"
    assert set(doc["jobs"]) == {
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


def test_workflow_split_jobs_use_reserved_leases_and_verdict_publishes_check() -> None:
    doc = load_workflow(_WORKFLOW)
    part = job(doc, "split-part")
    assert part["needs"] == ["split-plan", "review"]
    assert "needs.review.outputs.split_matrix" in json.dumps(part["strategy"])
    assert "needs.review.outputs.split_selected == 'true'" in part["if"]
    repo_scopes = {
        key: value
        for key, value in part["permissions"].items()
        if key in {"contents", "actions", "pull-requests", "issues"}
    }
    assert set(repo_scopes.values()) == {"read"}
    assert "id-token" not in part["permissions"]
    part_steps = part["steps"]
    begin = next(step for step in part_steps if step.get("id") == "reserve_part")
    assert "begin-run" in begin["run"]
    assert "needs.review.outputs.split_selected == 'true'" in begin["if"]
    assert begin["env"]["SPLIT_ADMISSIONS"] == "${{ needs.review.outputs.split_admissions }}"
    assert "ACTIONS_ID_TOKEN" not in json.dumps(begin)
    assert "secrets." not in json.dumps(begin)
    complete = next(step for step in part_steps if step.get("id") == "complete_part")
    assert "complete-run" in complete["run"]
    throttle = next(step for step in part_steps if step.get("id") == "throttle_part")
    assert "report-throttle" in throttle["run"]
    assert "lease-${PART}.json" in begin["run"] or "${ROOT}/lease-${PART}.json" in begin["run"]

    integration = job(doc, "split-integration")
    assert set(integration["needs"]) == {"split-plan", "split-part", "review"}
    assert "id-token" not in integration["permissions"]
    assert "write" not in integration["permissions"].values()
    integration_steps = integration["steps"]
    assert any(
        step.get("id") == "reserve_integration" and "begin-run" in str(step.get("run"))
        for step in integration_steps
    )
    assert any(
        step.get("id") == "complete_integration" and "complete-run" in str(step.get("run"))
        for step in integration_steps
    )
    verdict = job(doc, "split-verdict")
    assert verdict["permissions"]["checks"] == "write"
    assert verdict["permissions"]["pull-requests"] == "write"
    assert "split-plan" in verdict["needs"]
    assert "review" in verdict["needs"]
    gate = job(doc, "approval-gate")
    assert "needs.review.outputs.split_selected == 'true'" in gate["if"]
    fail_step = next(
        step
        for step in gate["steps"]
        if step.get("name") == "Fail when mergeCraft would not approve"
    )
    assert "needs.split-verdict.outputs.approval_verdict" in fail_step["env"]["APPROVAL_VERDICT"]


def test_only_the_review_job_requests_oidc_and_admissions_stay_out_of_artifacts() -> None:
    doc = load_workflow(_WORKFLOW)
    split_permissions = {
        name: block.get("permissions") or {}
        for name, block in doc["jobs"].items()
        if name.startswith("split-")
    }
    assert all("id-token" not in permissions for permissions in split_permissions.values())
    review = job(doc, "review")
    assert review["permissions"].get("id-token") == "write"
    assert "split_admissions" in review["outputs"]
    steps = [step for step in review["steps"] if isinstance(step, dict)]
    upload = next(step for step in steps if step.get("id") == "auto_upload")
    assert "admissions" not in json.dumps(upload)
    assert upload["with"]["path"].endswith("split-plan/split-plan.json")
    for name in ("review-codex", "review-backstop", "review-sonnet"):
        condition = " ".join(str(job(doc, name).get("if", "")).split())
        assert "needs.review.outputs.split_selected != 'true'" in condition
    auto_steps = [
        step
        for step in steps
        if step.get("id") in {"auto_split", "auto_upload", "auto_upload_report"}
    ]
    assert all("SPLIT_ADMISSIONS" not in json.dumps(step.get("env") or {}) for step in auto_steps)
    part_begin = next(
        step for step in job(doc, "split-part")["steps"] if step.get("id") == "reserve_part"
    )
    assert "secrets." not in json.dumps(part_begin)
    assert "ACTIONS_ID_TOKEN" not in json.dumps(part_begin)


def test_disabled_manual_and_split_parts_dispatch_keep_the_expected_approval_route() -> None:
    doc = load_workflow(_WORKFLOW)
    review_if = " ".join(str(job(doc, "review")["if"]).split())
    assert "!inputs.split_parts &&" in review_if
    plan_if = " ".join(str(job(doc, "split-plan")["if"]).split())
    assert "github.event_name == 'workflow_dispatch' && inputs.split_parts" in plan_if
    part_if = " ".join(str(job(doc, "split-part")["if"]).split())
    assert "github.event_name == 'workflow_dispatch' && inputs.split_parts" in part_if
    assert (
        "needs.review.result == 'success' && needs.review.outputs.split_selected == 'true'"
        in part_if
    )
    integration_if = " ".join(str(job(doc, "split-integration")["if"]).split())
    assert "needs.split-plan.result == 'success' && !inputs.split_only" in integration_if
    assert "needs.review.outputs.split_selected == 'true'" in integration_if
    verdict_if = " ".join(str(job(doc, "split-verdict")["if"]).split())
    assert "needs.split-plan.result == 'success'" in verdict_if
    assert "needs.review.outputs.split_selected == 'true'" in verdict_if
    gate = job(doc, "approval-gate")
    gate_if = " ".join(str(gate["if"]).split())
    assert "inputs.split_parts" in gate_if
    assert "needs.review.outputs.split_selected == 'true'" in gate_if
    manual_step = next(
        step
        for step in gate["steps"]
        if step.get("name") == "Fail when a manual review would not approve"
    )
    assert (
        "inputs.split_parts && needs.split-verdict.outputs.approval_verdict"
        in manual_step["env"]["APPROVAL_VERDICT"]
    )
    assert (
        "inputs.split_parts && needs.split-verdict.outputs.approval_head_sha"
        in manual_step["env"]["REVIEWED_SHA"]
    )
    auto_step = next(
        step
        for step in gate["steps"]
        if step.get("name") == "Fail when mergeCraft would not approve"
    )
    assert (
        "needs.review.outputs.split_selected == 'true' && needs.split-verdict.outputs.approval_verdict"
        in auto_step["env"]["APPROVAL_VERDICT"]
    )
    assert (
        "needs.review.outputs.split_selected == 'true' && 'split review'"
        in auto_step["env"]["APPROVAL_RUNG"]
    )


def test_uncertain_admission_receipt_falls_back_to_ordinary_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path / "repo", hunks=3)
    monkeypatch.chdir(_repo.path)

    class _NoAdmissions(_FakeReservation):
        def reserve_plan(self, **kwargs: Any) -> dict[str, Any]:
            payload = super().reserve_plan(**kwargs)
            payload["admissions"] = []
            return payload

    result = _decide(tmp_path, base=base, head=head, fake=_NoAdmissions())
    assert (result["selected"], result["code"]) == (False, "invalid_service_response")
