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
_KEY = "a" * 32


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
    admissions_key: str = _KEY,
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
        admissions_key=admissions_key,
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
    assert isinstance(result["admissions"], str)
    admitted = split_review.decrypt_admissions(result["admissions"], _KEY)
    assert len(admitted) == 5
    assert "SECRET_ADMISSION" not in result["admissions"]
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
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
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
    monkeypatch.setenv("SPLIT_ADMISSIONS_KEY", _KEY)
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
    assert "concurrency=2" in text
    assert "admissions=" in text
    admitted_line = next(line for line in text.splitlines() if line.startswith("admissions="))
    bundle = admitted_line.split("=", 1)[1]
    assert bundle.startswith(split_review.ADMISSIONS_BUNDLE_PREFIX)
    assert len(split_review.decrypt_admissions(bundle, _KEY)) == 5
    plan_text = out.read_text(encoding="utf-8")
    plan = json.loads(plan_text)
    assert plan["automatic"] is True
    for surface in (text, plan_text, summary.read_text(encoding="utf-8")):
        assert "SECRET_ADMISSION" not in surface
        assert "part:1:initial" not in surface
    assert "automatic split review" in summary.read_text(encoding="utf-8")
    captured = capsys.readouterr()
    assert "SECRET_ADMISSION" not in captured.out + captured.err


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
    def __init__(self, *, fail: str | None = None, plan: dict[str, Any] | None = None) -> None:
        self.fail = fail
        reservation = (plan or {}).get("reservation") or {}
        self.launch_id = str(reservation.get("launch_id") or "")
        self.plan_digest = str(reservation.get("plan_digest") or "")
        self.begin_calls: list[dict[str, Any]] = []
        self.complete_calls: list[dict[str, Any]] = []
        self.throttle_calls: list[dict[str, Any]] = []

    def begin(self, **kwargs: Any) -> dict[str, Any]:
        self.begin_calls.append(kwargs)
        if self.fail is not None:
            raise split_review.ReservationClientError(self.fail, "service unavailable")
        retry = int(kwargs.get("execution_attempt", 1)) == 2
        part = kwargs.get("part")
        change_id = str(kwargs["change_id"])
        return {
            "schema_version": 1,
            "kind": "mergecraft-split-reservation-admission",
            "admitted": True,
            "idempotent": False,
            "repository": change_id.rsplit("#", 1)[0],
            "change_id": change_id,
            "plan_digest": kwargs["plan_digest_value"],
            "reservation_id": "res-part-1" if part == 1 else f"res-{part}",
            "launch_id": kwargs["launch_id"],
            "head_sha": kwargs["head_sha"],
            "reservation_kind": "retry" if retry else kwargs["kind"],
            "part": part,
            "retry": retry,
            "execution_attempt": 2 if retry else 1,
            "run_id": kwargs["run_id"],
            "run_attempt": kwargs["run_attempt"],
            "job": kwargs["job"],
            "state": "active",
            "max_runs": 6,
            "effective_concurrency": 2,
            "active_leases": 1,
            "used_runs": 3,
        }

    def complete(self, **kwargs: Any) -> dict[str, Any]:
        self.complete_calls.append(kwargs)
        change_id = str(kwargs["change_id"])
        return {
            "schema_version": 1,
            "kind": "mergecraft-split-reservation-completion",
            "repository": change_id.rsplit("#", 1)[0],
            "change_id": change_id,
            "head_sha": kwargs["head_sha"],
            "launch_id": self.launch_id,
            "plan_digest": self.plan_digest,
            "reservation_id": kwargs["reservation_id"],
            "run_id": kwargs["run_id"],
            "run_attempt": kwargs["run_attempt"],
            "job": kwargs["job"],
            "state": "completed",
            "outcome": kwargs["outcome"],
            "active_leases": 0,
            "effective_concurrency": 2,
            "used_runs": 3,
        }

    def report_throttle(self, **kwargs: Any) -> dict[str, Any]:
        self.throttle_calls.append(kwargs)
        change_id = str(kwargs["change_id"])
        return {
            "schema_version": 1,
            "kind": "mergecraft-split-reservation-throttle",
            "repository": change_id.rsplit("#", 1)[0],
            "change_id": change_id,
            "head_sha": kwargs["head_sha"],
            "launch_id": kwargs["launch_id"],
            "part": kwargs["part"],
            "run_id": kwargs["run_id"],
            "run_attempt": kwargs["run_attempt"],
            "job": kwargs["job"],
            "execution_attempt": kwargs["execution_attempt"],
            "changed": True,
            "effective_concurrency": 1,
            "previous_concurrency": 2,
            "idempotent": False,
        }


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
    fake = _FakeClient(plan=plan)
    monkeypatch.setattr(split_review, "_reservation_client_from_env", lambda: fake)
    monkeypatch.setenv("GITHUB_RUN_ID", "1001")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv(
        "SPLIT_ADMISSIONS_ENCRYPTED",
        split_review.encrypt_admissions(
            [
                {
                    "purpose": "part:1:initial",
                    "kind": "part",
                    "part": 1,
                    "execution_attempt": 1,
                    "token": "SECRET_ADMISSION_part_1_initial",
                }
            ],
            _KEY,
        ),
    )
    monkeypatch.setenv("SPLIT_ADMISSIONS_KEY", _KEY)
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
    assert oct(lease.stat().st_mode & 0o777) == "0o600"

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
        "SPLIT_ADMISSIONS_ENCRYPTED",
        split_review.encrypt_admissions(
            [
                {
                    "purpose": "part:1:initial",
                    "kind": "part",
                    "part": 1,
                    "execution_attempt": 1,
                    "token": "SECRET_ADMISSION_part_1_initial",
                }
            ],
            _KEY,
        ),
    )
    monkeypatch.setenv("SPLIT_ADMISSIONS_KEY", _KEY)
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


def test_automatic_verdict_requires_valid_reservation_and_publishes_only_the_review(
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
    reserved.pop("admissions")
    reserved["plan_digest"] = split_review.plan_digest(plan)
    plan["reservation"] = reserved
    assert split_review.reservation_state_problem(plan) is None
    assert legacy._verdict(plan, records)[0] == "success"
    # The verdict job publishes only the review; reuse of the existing approval
    # route means no new checks scope or check-run publication by this job.
    assert not hasattr(split_review, "publish_approval_check")
    doc = load_workflow(_WORKFLOW)
    assert job(doc, "split-verdict")["permissions"] == {
        "contents": "read",
        "actions": "read",
        "pull-requests": "write",
    }
    monkeypatch.setattr(split_review.subprocess, "run", lambda *a, **k: None)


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
    assert env["SPLIT_ADMISSIONS_KEY"] == "${{ secrets.MERGECRAFT_SPLIT_ADMISSIONS_KEY }}"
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
    assert action_steps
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
    assert (
        begin["env"]["SPLIT_ADMISSIONS_ENCRYPTED"] == "${{ needs.review.outputs.split_admissions }}"
    )
    assert begin["env"]["SPLIT_ADMISSIONS_KEY"] == "${{ secrets.MERGECRAFT_SPLIT_ADMISSIONS_KEY }}"
    assert "ACTIONS_ID_TOKEN" not in json.dumps(begin)
    retry = next(step for step in part_steps if step.get("id") == "reserve_retry")
    assert "--retry" in retry["run"]
    assert "steps.check_part.outcome == 'failure'" in retry["if"]
    actions = [
        step
        for step in part_steps
        if isinstance(step.get("uses"), str) and step["uses"].startswith("alexhawat/mergeCraft@")
    ]
    assert [step["id"] for step in actions] == ["review_part", "review_part_retry"]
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
    assert "checks" not in verdict["permissions"]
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
    assert (
        fail_step["env"]["APPROVAL_VERDICT"]
        == "${{ needs.review-backstop.outputs.approval_verdict }}"
    )
    split_step = next(
        step
        for step in gate["steps"]
        if step.get("name") == "Fail when the automatic split review would not approve"
    )
    assert "needs.split-verdict.outputs.approval_verdict" in split_step["env"]["APPROVAL_VERDICT"]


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
    assert auto_steps
    assert all("split_admissions" not in json.dumps(step.get("env") or {}) for step in auto_steps)
    part_begin = next(
        step for step in job(doc, "split-part")["steps"] if step.get("id") == "reserve_part"
    )
    assert "SPLIT_ADMISSIONS_KEY" in part_begin["env"]
    assert "SPLIT_ADMISSIONS_ENCRYPTED" in part_begin["env"]
    assert "SPLIT_ADMISSIONS" not in part_begin["env"]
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
    assert manual_step["if"] == (
        "github.event_name == 'workflow_dispatch' && "
        "needs.changes.outputs.image_only != 'true' && env.HAS_AUTH == 'true'"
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
        if step.get("name") == "Fail when the automatic split review would not approve"
    )
    assert "needs.split-verdict.outputs.approval_verdict" in auto_step["env"]["APPROVAL_VERDICT"]
    assert auto_step["env"]["RUN_SHA"] == "${{ github.event.pull_request.head.sha }}"
    assert "github.event_name == 'pull_request_target'" in auto_step["if"]
    assert "needs.review.outputs.split_selected == 'true'" in auto_step["if"]
    ordinary_step = next(
        step
        for step in gate["steps"]
        if step.get("name") == "Fail when mergeCraft would not approve"
    )
    assert (
        ordinary_step["env"]["APPROVAL_VERDICT"]
        == "${{ needs.review-backstop.outputs.approval_verdict }}"
    )
    assert "needs.review.outputs.split_selected != 'true'" in ordinary_step["if"]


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


def test_missing_encryption_key_falls_back_before_any_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path / "repo", hunks=3)
    monkeypatch.chdir(_repo.path)
    fake = _FakeReservation()
    result = _decide(tmp_path, base=base, head=head, fake=fake, admissions_key="")
    assert (result["selected"], result["code"]) == (False, "missing_admissions_key")
    assert fake.calls == []
    short = _decide(tmp_path, base=base, head=head, fake=fake, admissions_key="too-short")
    assert (short["selected"], short["code"]) == (False, "missing_admissions_key")
    assert fake.calls == []


def test_admission_bundle_is_authenticated_and_bound_to_the_key() -> None:
    rows = [
        {
            "purpose": "part:1:initial",
            "kind": "part",
            "part": 1,
            "execution_attempt": 1,
            "token": "SECRET_ADMISSION_ONE",
        }
    ]
    bundle = split_review.encrypt_admissions(rows, _KEY)
    assert "SECRET_ADMISSION_ONE" not in bundle
    assert split_review.decrypt_admissions(bundle, _KEY) == rows
    with pytest.raises(split_review.SplitReviewError, match="authentication"):
        split_review.decrypt_admissions(bundle, "f" * 32)
    tampered = bundle[:-4] + ("AAAA" if not bundle.endswith("AAAA") else "BBBB")
    with pytest.raises(split_review.SplitReviewError):
        split_review.decrypt_admissions(tampered, _KEY)
    with pytest.raises(split_review.SplitReviewError, match="key"):
        split_review.encrypt_admissions(rows, "short")
    with pytest.raises(split_review.SplitReviewError, match="malformed"):
        split_review.decrypt_admissions("not-a-bundle", _KEY)


def test_begin_run_retry_uses_the_same_in_run_attempt_and_never_reruns_completed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _reserved_plan(tmp_path, monkeypatch)
    fake = _FakeClient(plan=plan)
    monkeypatch.setattr(split_review, "_reservation_client_from_env", lambda: fake)
    monkeypatch.setenv("GITHUB_RUN_ID", "1001")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("SPLIT_ADMISSIONS_KEY", _KEY)
    admitted = [
        {
            "purpose": "part:1:initial",
            "kind": "part",
            "part": 1,
            "execution_attempt": 1,
            "token": "SECRET_ADMISSION_part_1_initial",
        },
        {
            "purpose": "part:1:retry",
            "kind": "retry",
            "part": 1,
            "execution_attempt": 2,
            "token": "SECRET_ADMISSION_part_1_retry",
        },
    ]
    monkeypatch.setenv(
        "SPLIT_ADMISSIONS_ENCRYPTED", split_review.encrypt_admissions(admitted, _KEY)
    )
    output = tmp_path / "output"
    output.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    root = Path.cwd()
    initial = root / "lease.json"
    retry = root / "lease-retry.json"
    base_args = [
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
    ]
    assert split_review.main([*base_args, "--out", str(initial)]) == 0
    assert split_review.main([*base_args, "--retry", "--out", str(retry)]) == 0
    assert fake.begin_calls[0]["admission_token"] == "SECRET_ADMISSION_part_1_initial"
    assert fake.begin_calls[0]["execution_attempt"] == 1
    assert fake.begin_calls[0]["run_attempt"] == "1"
    assert fake.begin_calls[1]["admission_token"] == "SECRET_ADMISSION_part_1_retry"
    assert fake.begin_calls[1]["execution_attempt"] == 2
    assert fake.begin_calls[1]["run_attempt"] == "1"
    assert "SECRET_ADMISSION" not in output.read_text(encoding="utf-8")
    # A new workflow attempt cannot replay the plan's admissions.
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    assert split_review.main([*base_args, "--out", str(root / "stale.json")]) == 1
    assert not (root / "stale.json").exists()
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    # Missing or tampered encryption key fails closed before any admission use.
    monkeypatch.setenv("SPLIT_ADMISSIONS_KEY", "wrong-key-" + "x" * 30)
    assert split_review.main([*base_args, "--out", str(root / "wrong.json")]) == 1


def test_auto_head_event_sha_and_pr_number_are_used_for_every_auto_step() -> None:
    doc = load_workflow(_WORKFLOW)
    review = job(doc, "review")
    assert review["outputs"]["split_head_sha"] == "${{ github.event.pull_request.head.sha }}"
    assert review["outputs"]["split_pr_number"] == "${{ github.event.pull_request.number }}"
    assert review["outputs"]["split_concurrency"] == "${{ steps.auto_split.outputs.concurrency }}"
    auto = next(step for step in review["steps"] if step.get("id") == "auto_split")
    assert auto["env"]["SPLIT_HEAD"] == "${{ github.event.pull_request.head.sha }}"
    part = job(doc, "split-part")
    for step_id in ("check_part", "check_part_retry"):
        step = next(step for step in part["steps"] if step.get("id") == step_id)
        assert step["env"]["HEAD_SHA"] == "${{ needs.review.outputs.split_head_sha || github.sha }}"
        assert '--head "${HEAD_SHA}"' in step["run"]
        assert "${GITHUB_SHA}" not in step["run"]
    integration = job(doc, "split-integration")
    stage = next(step for step in integration["steps"] if step.get("id") == "integration")
    assert (
        stage["env"]["PR_NUMBER"]
        == "${{ needs.split-plan.outputs.pr_number || needs.review.outputs.split_pr_number }}"
    )
    assert stage["env"]["HEAD_SHA"] == "${{ needs.review.outputs.split_head_sha || github.sha }}"
    assert '--head "${HEAD_SHA}"' in stage["run"]
    assert "${GITHUB_SHA}" not in stage["run"]
    record = next(step for step in integration["steps"] if step.get("id") == "record_integration")
    assert record["env"]["HEAD_SHA"] == "${{ needs.review.outputs.split_head_sha || github.sha }}"
    assert '--head "${HEAD_SHA}"' in record["run"]
    assert "${GITHUB_SHA}" not in record["run"]
    verdict = next(
        step for step in job(doc, "split-verdict")["steps"] if step.get("id") == "verdict"
    )
    assert verdict["env"]["HEAD_SHA"] == "${{ needs.review.outputs.split_head_sha || github.sha }}"
    assert (
        verdict["env"]["PR_NUMBER"]
        == "${{ needs.split-plan.outputs.pr_number || needs.review.outputs.split_pr_number }}"
    )
    assert '--head "${HEAD_SHA}"' in verdict["run"]
    assert "${GITHUB_SHA}" not in verdict["run"]
    gate = job(doc, "approval-gate")
    split_step = next(
        step
        for step in gate["steps"]
        if step.get("name") == "Fail when the automatic split review would not approve"
    )
    assert "github.event.pull_request.head.sha" in split_step["env"]["RUN_SHA"]


def test_permissions_match_the_base_workflow_exactly() -> None:
    doc = load_workflow(_WORKFLOW)
    assert doc.get("permissions") == {"contents": "read"}
    base_permissions: dict[str, Any] = {
        "changes": None,
        "image-review": {
            "actions": "read",
            "contents": "read",
            "pull-requests": "write",
        },
        "wait-for-ci": {"contents": "read", "checks": "read"},
        "review": {
            "contents": "read",
            "actions": "read",
            "pull-requests": "write",
            "issues": "write",
            "checks": "write",
            "id-token": "write",
        },
        "review-codex": {
            "contents": "read",
            "actions": "read",
            "pull-requests": "write",
            "issues": "write",
            "checks": "write",
            "id-token": "write",
        },
        "review-backstop": {
            "contents": "read",
            "actions": "read",
            "pull-requests": "write",
            "issues": "write",
            "checks": "write",
            "id-token": "write",
        },
        "review-sonnet": {
            "contents": "read",
            "actions": "read",
            "pull-requests": "write",
            "issues": "write",
            "id-token": "write",
        },
        "split-plan": {
            "contents": "read",
            "actions": "read",
            "pull-requests": "read",
        },
        "split-part": {
            "contents": "read",
            "actions": "read",
            "pull-requests": "read",
            "issues": "read",
        },
        "split-integration": {
            "contents": "read",
            "actions": "read",
            "pull-requests": "read",
            "issues": "read",
        },
        "split-verdict": {
            "contents": "read",
            "actions": "read",
            "pull-requests": "write",
        },
        "approval-gate": {
            "contents": "read",
            "checks": "read",
            "actions": "read",
        },
    }
    actual = {
        name: block.get("permissions")
        for name, block in doc["jobs"].items()
        if isinstance(block, dict)
    }
    assert actual == base_permissions


def test_retry_route_permissions() -> None:  # honesty: allow text-only workflow
    doc = load_workflow(_WORKFLOW)
    part_steps = job(doc, "split-part")["steps"]
    ids = [step.get("id") for step in part_steps if isinstance(step, dict)]
    assert ids.index("complete_part") < ids.index("reserve_retry")
    assert ids.index("reserve_retry") < ids.index("review_part_retry")
    assert ids.index("review_part_retry") < ids.index("check_part_retry")
    check_first = next(step for step in part_steps if step.get("id") == "check_part")
    assert check_first.get("continue-on-error") is True
    reserve_retry = next(step for step in part_steps if step.get("id") == "reserve_retry")
    assert "steps.check_part.outcome == 'failure'" in reserve_retry["if"]
    review_retry = next(step for step in part_steps if step.get("id") == "review_part_retry")
    assert (
        review_retry["if"] == "always() && !cancelled() && steps.reserve_retry.outcome == 'success'"
    )
    complete_first = next(step for step in part_steps if step.get("id") == "complete_part")
    assert "CHECK_OUTCOME" in complete_first["env"]
    # check-part exits success for a part with a recorded objection, finished or not,
    # so the retry condition can never fire for it.
    assert job(doc, "split-verdict")["permissions"] == {
        "contents": "read",
        "actions": "read",
        "pull-requests": "write",
    }
    assert "publish_approval_check" not in Path(scripts_path()).read_text(encoding="utf-8")
    gate = job(doc, "approval-gate")
    ordinary = next(
        step
        for step in gate["steps"]
        if step.get("name") == "Fail when mergeCraft would not approve"
    )
    assert "needs.review.outputs.split_selected != 'true'" in ordinary["if"]
    split_route = next(
        step
        for step in gate["steps"]
        if step.get("name") == "Fail when the automatic split review would not approve"
    )
    condition = " ".join(str(split_route["if"]).split())
    assert "github.event_name == 'pull_request_target'" in condition
    assert "needs.review.outputs.split_selected == 'true'" in condition
    assert "needs.split-verdict.outputs.approval_verdict" in split_route["env"]["APPROVAL_VERDICT"]


def scripts_path() -> str:
    return str(Path(__file__).resolve().parents[2] / "scripts" / "split_review.py")


def test_worker_waits_for_concurrency_and_encrypted_admissions_stay_host_only() -> None:
    doc = load_workflow(_WORKFLOW)
    strategy = job(doc, "split-part")["strategy"]
    assert "needs.review.outputs.split_concurrency || '4'" in str(strategy["max-parallel"])
    part_steps = job(doc, "split-part")["steps"]
    reserve = next(step for step in part_steps if step.get("id") == "reserve_part")
    assert "--wait-seconds 3300" in reserve["run"]
    assert "SPLIT_ADMISSIONS_ENCRYPTED" in reserve["env"]
    assert "SPLIT_ADMISSIONS_KEY" in reserve["env"]
    action_steps = [
        step
        for step in part_steps
        if isinstance(step.get("uses"), str) and step["uses"].startswith("alexhawat/mergeCraft@")
    ]
    action_envs = [json.dumps(action.get("env") or {}) for action in action_steps]
    assert action_envs
    assert all("SPLIT_ADMISSIONS" not in env for env in action_envs)
    assert all("MERGECRAFT_SPLIT_ADMISSIONS_KEY" not in env for env in action_envs)
    assert action_steps
    assert all("admission_token" not in json.dumps(action) for action in action_steps)
    integration = job(doc, "split-integration")["steps"]
    reserve_integration = next(
        step for step in integration if step.get("id") == "reserve_integration"
    )
    assert "SPLIT_ADMISSIONS_ENCRYPTED" in reserve_integration["env"]
    assert "SPLIT_ADMISSIONS_KEY" in reserve_integration["env"]
    assert "--wait-seconds 3300" in reserve_integration["run"]
    review_step = next(
        step for step in job(doc, "review")["steps"] if step.get("id") == "auto_split"
    )
    assert (
        review_step["env"]["SPLIT_ADMISSIONS_KEY"]
        == "${{ secrets.MERGECRAFT_SPLIT_ADMISSIONS_KEY }}"
    )


class _StoreClient:
    """Offline reservation client wired straight to the real transactional store."""

    def __init__(self, store: Any) -> None:
        self.store = store
        self.seen: list[str] = []

    def _wrap(self, fn: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return cast("dict[str, Any]", fn(**kwargs))
        except Exception as err:
            code = getattr(err, "code", "error")
            message = getattr(err, "message", str(err))
            status = getattr(err, "status", 409)
            raise split_review.ReservationClientError(
                str(code), str(message), status=int(status)
            ) from err

    def reserve_plan(self, **kwargs: Any) -> dict[str, Any]:
        return self._wrap(
            self.store.reserve_plan,
            repository="acme/demo",
            change_id=kwargs["change_id"],
            head_sha=kwargs["head_sha"],
            base_sha=kwargs["base_sha"],
            plan_digest=kwargs["plan_digest_value"],
            parts=kwargs["parts"],
            max_runs=kwargs["max_runs"],
            concurrency=kwargs["concurrency"],
            run_id=kwargs["run_id"],
            run_attempt=kwargs["run_attempt"],
            job=kwargs["job"],
        )

    def begin(self, **kwargs: Any) -> dict[str, Any]:
        self.seen.append(kwargs["admission_token"])
        return self._wrap(
            self.store.begin,
            admission_token=kwargs["admission_token"],
            change_id=kwargs["change_id"],
            head_sha=kwargs["head_sha"],
            plan_digest=kwargs["plan_digest_value"],
            launch_id=kwargs["launch_id"],
            kind=kwargs["kind"],
            part=kwargs["part"],
            run_id=kwargs["run_id"],
            run_attempt=kwargs["run_attempt"],
            job=kwargs["job"],
            execution_attempt=kwargs["execution_attempt"],
        )

    def complete(self, **kwargs: Any) -> dict[str, Any]:
        return self._wrap(
            self.store.complete,
            admission_token=kwargs["admission_token"],
            change_id=kwargs["change_id"],
            head_sha=kwargs["head_sha"],
            reservation_id=kwargs["reservation_id"],
            run_id=kwargs["run_id"],
            run_attempt=kwargs["run_attempt"],
            job=kwargs["job"],
            outcome=kwargs["outcome"],
        )

    def report_throttle(self, **kwargs: Any) -> dict[str, Any]:
        return self._wrap(
            self.store.report_throttle,
            admission_token=kwargs["admission_token"],
            change_id=kwargs["change_id"],
            head_sha=kwargs["head_sha"],
            launch_id=kwargs["launch_id"],
            part=kwargs["part"],
            run_id=kwargs["run_id"],
            run_attempt=kwargs["run_attempt"],
            job=kwargs["job"],
            execution_attempt=kwargs["execution_attempt"],
        )


def test_offline_end_to_end_auto_route_reserves_runs_in_run_retry_and_rejects_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import split_reservation_service as service

    monkeypatch.chdir(tmp_path)
    _repo, base, head = _repo_with_hunks(tmp_path / "repo", hunks=3, max_runs=6)
    monkeypatch.chdir(_repo.path)
    store = service.ReservationStore(tmp_path / "ledger.sqlite3")
    client = _StoreClient(store)
    result = _decide(tmp_path, base=base, head=head, fake=cast("Any", client))
    assert result["selected"] is True
    plan = result["plan"]
    (Path.cwd() / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setattr(split_review, "_reservation_client_from_env", lambda: client)
    monkeypatch.setenv("GITHUB_RUN_ID", "1001")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("SPLIT_ADMISSIONS_KEY", _KEY)
    monkeypatch.setenv("SPLIT_ADMISSIONS_ENCRYPTED", result["admissions"])
    output = tmp_path / "output"
    output.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    lease = Path.cwd() / "lease.json"
    retry_lease = Path.cwd() / "lease-retry.json"
    args = [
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
    ]
    assert split_review.main([*args, "--out", str(lease)]) == 0
    assert (
        split_review.main(["complete-run", "--lease", str(lease), "--outcome", "unfinished"]) == 0
    )
    assert split_review.main([*args, "--retry", "--out", str(retry_lease)]) == 0
    retried = json.loads(retry_lease.read_text(encoding="utf-8"))
    assert retried["retry"] is True
    assert retried["execution_attempt"] == 2
    assert retried["run_attempt"] == "1"
    assert (
        split_review.main(["complete-run", "--lease", str(retry_lease), "--outcome", "finished"])
        == 0
    )
    # Initial admission is single-use and a rerun attempt cannot replay the plan.
    assert split_review.main([*args, "--out", str(Path.cwd() / "again.json")]) == 1
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    assert split_review.main([*args, "--out", str(Path.cwd() / "stale.json")]) == 1
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    # Integration admission works in the same run and is single-use too.
    assert (
        split_review.main(
            [
                "begin-run",
                "--plan",
                "plan.json",
                "--kind",
                "integration",
                "--job",
                "split-integration",
                "--wait-seconds",
                "0",
                "--out",
                str(Path.cwd() / "integration-lease.json"),
            ]
        )
        == 0
    )
    conn = store._connect()
    try:
        # 2 parts + integration reserved up front, plus one retry consumed.
        assert store._used(conn, "acme/demo", _CHANGE, head) == 4
    finally:
        conn.close()
    output_text = output.read_text(encoding="utf-8")
    plan_text = (Path.cwd() / "plan.json").read_text(encoding="utf-8")
    surfaces = [output_text, plan_text]
    assert all(token not in surface for surface in surfaces for token in client.seen)
    lease_files = [lease, retry_lease, Path.cwd() / "integration-lease.json"]
    assert all(oct(path.stat().st_mode & 0o777) == "0o600" for path in lease_files)


def test_trusted_split_interpreter_is_installed_before_reviewer_and_retry_respects_cancel() -> None:
    doc = load_workflow(_WORKFLOW)
    for job_name in ("split-part", "split-integration"):
        steps = job(doc, job_name)["steps"]
        action_index = next(
            index
            for index, step in enumerate(steps)
            if isinstance(step.get("uses"), str)
            and step["uses"].startswith("alexhawat/mergeCraft@")
        )
        setup_uv = next(
            index
            for index, step in enumerate(steps)
            if isinstance(step.get("uses"), str) and step["uses"].startswith("astral-sh/setup-uv@")
        )
        runtime = next(step for step in steps if step.get("id") == "reservation_runtime")
        runtime_index = steps.index(runtime)
        assert setup_uv < runtime_index < action_index
        assert runtime["run"].find("mergecraft-split-runtime") > 0
        assert "$HOME" in runtime["run"] or "${HOME}" in runtime["run"]
        assert "UV_NO_CONFIG=1" in runtime["run"]
        assert "cryptography==51.0.1" in runtime["run"]
        assert "workspace" not in runtime["run"]
        after_reviewer = steps[action_index + 1 :]
        assert after_reviewer
        assert not any("pip install" in str(step.get("run", "")) for step in after_reviewer)
        trusted_steps = [
            step
            for step in steps
            if isinstance(step.get("run"), str) and "RESERVATION_PYTHON" in step["run"]
        ]
        assert trusted_steps
        assert all(
            step["env"]["RESERVATION_PYTHON"] == "${{ steps.reservation_runtime.outputs.python }}"
            for step in trusted_steps
        )
        assert not any("python3 -I" in str(step.get("run", "")) for step in trusted_steps)
    part_steps = job(doc, "split-part")["steps"]
    reserve_retry = next(step for step in part_steps if step.get("id") == "reserve_retry")
    review_retry = next(step for step in part_steps if step.get("id") == "review_part_retry")
    assert "!cancelled()" in reserve_retry["if"]
    assert "!cancelled()" in review_retry["if"]
    assert reserve_retry["env"]["RESERVATION_PYTHON"] == (
        "${{ steps.reservation_runtime.outputs.python }}"
    )


def test_cryptography_dependency_is_declared_and_locked() -> (
    None
):  # honesty: allow text-only dependency contract
    root = Path(__file__).resolve().parents[2]
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    lock = (root / "uv.lock").read_text(encoding="utf-8")
    assert '"cryptography>=50.0.0,<52.0"' in pyproject
    assert '{ name = "cryptography", version = "51.0.1"' in lock


class _MutatedClient(_FakeClient):
    def __init__(
        self,
        *,
        plan: dict[str, Any] | None = None,
        begin_override: object = None,
        complete_override: object = None,
        throttle_override: object = None,
        replace_begin: bool = False,
        replace_complete: bool = False,
        replace_throttle: bool = False,
    ) -> None:
        super().__init__(plan=plan)
        self.begin_override = begin_override
        self.complete_override = complete_override
        self.throttle_override = throttle_override
        self.replace_begin = replace_begin
        self.replace_complete = replace_complete
        self.replace_throttle = replace_throttle

    def begin(self, **kwargs: Any) -> Any:
        response = super().begin(**kwargs)
        if self.replace_begin:
            return self.begin_override
        if isinstance(self.begin_override, dict):
            response.update(self.begin_override)
        return response

    def complete(self, **kwargs: Any) -> Any:
        response = super().complete(**kwargs)
        if self.replace_complete:
            return self.complete_override
        if isinstance(self.complete_override, dict):
            response.update(self.complete_override)
        return response

    def report_throttle(self, **kwargs: Any) -> Any:
        response = super().report_throttle(**kwargs)
        if self.replace_throttle:
            return self.throttle_override
        if isinstance(self.throttle_override, dict):
            response.update(self.throttle_override)
        return response


def _begin_cli_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: dict[str, Any], *, attempt: str = "1"
) -> dict[str, str]:
    monkeypatch.setenv("GITHUB_RUN_ID", "1001")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", attempt)
    monkeypatch.setenv("SPLIT_ADMISSIONS_KEY", _KEY)
    admissions = [
        {
            "purpose": "part:1:initial",
            "kind": "part",
            "part": 1,
            "execution_attempt": 1,
            "token": "SECRET_ADMISSION_part_1_initial",
        },
        {
            "purpose": "part:1:retry",
            "kind": "retry",
            "part": 1,
            "execution_attempt": 2,
            "token": "SECRET_ADMISSION_part_1_retry",
        },
    ]
    monkeypatch.setenv(
        "SPLIT_ADMISSIONS_ENCRYPTED", split_review.encrypt_admissions(admissions, _KEY)
    )
    output = tmp_path / "output"
    output.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    return {
        "plan": json.dumps(plan),
        "output": str(output),
    }


@pytest.mark.parametrize(
    ("replace", "override"),
    [
        (True, None),
        (True, {}),
        (True, {"admitted": False}),
        (False, {"state": "planned"}),
        (False, {"reservation_id": ""}),
        (False, {"head_sha": "b" * 40}),
        (False, {"launch_id": "wrong-launch"}),
        (False, {"reservation_kind": "retry"}),
        (False, {"part": 2}),
        (False, {"retry": True}),
        (False, {"execution_attempt": 2}),
        (False, {"kind": "wrong-kind"}),
        (False, {"schema_version": 99}),
        (False, {"repository": "other/repo"}),
        (False, {"change_id": "acme/demo#999"}),
        (False, {"plan_digest": "d" * 64}),
        (False, {"run_id": "9999"}),
        (False, {"run_attempt": "2"}),
        (False, {"job": "split-integration"}),
    ],
    ids=[
        "none",
        "empty-object",
        "not-admitted",
        "not-active",
        "empty-reservation-id",
        "wrong-head",
        "wrong-launch",
        "wrong-kind-field",
        "wrong-part",
        "wrong-retry",
        "wrong-attempt",
        "wrong-response-kind",
        "wrong-schema",
        "wrong-repository",
        "wrong-change-id",
        "wrong-plan-digest",
        "wrong-run-id",
        "wrong-run-attempt",
        "wrong-job",
    ],
)
def test_malformed_begin_response_never_writes_lease_or_starts_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replace: bool,
    override: object,
) -> None:
    plan = _reserved_plan(tmp_path, monkeypatch)
    _begin_cli_env(tmp_path, monkeypatch, plan)
    client = _MutatedClient(plan=plan, begin_override=override, replace_begin=replace)
    monkeypatch.setattr(split_review, "_reservation_client_from_env", lambda: client)
    lease = Path.cwd() / "malformed-lease.json"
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
        == 1
    )
    assert not lease.exists()


@pytest.mark.parametrize(
    ("replace", "override"),
    [
        (True, None),
        (True, {}),
        (False, {"state": "active"}),
        (False, {"outcome": "finished"}),
        (False, {"reservation_id": "another-reservation"}),
        (False, {"kind": "wrong-kind"}),
        (False, {"schema_version": 99}),
        (False, {"repository": "other/repo"}),
        (False, {"change_id": "acme/demo#999"}),
        (False, {"head_sha": "b" * 40}),
        (False, {"launch_id": "wrong-launch"}),
        (False, {"plan_digest": "d" * 64}),
        (False, {"run_id": "9999"}),
        (False, {"run_attempt": "2"}),
        (False, {"job": "split-integration"}),
    ],
    ids=[
        "none",
        "empty-object",
        "not-completed",
        "wrong-outcome",
        "wrong-reservation",
        "wrong-kind",
        "wrong-schema",
        "wrong-repository",
        "wrong-change-id",
        "wrong-head",
        "wrong-launch",
        "wrong-plan-digest",
        "wrong-run-id",
        "wrong-run-attempt",
        "wrong-job",
    ],
)
def test_malformed_complete_response_fails_closed_before_retry_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replace: bool,
    override: object,
) -> None:
    plan = _reserved_plan(tmp_path, monkeypatch)
    env = _begin_cli_env(tmp_path, monkeypatch, plan)
    good = _FakeClient(plan=plan)
    monkeypatch.setattr(split_review, "_reservation_client_from_env", lambda: good)
    lease = Path.cwd() / "lease.json"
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
    output = Path(env["output"])
    before = output.read_text(encoding="utf-8")
    bad = _MutatedClient(plan=plan, complete_override=override, replace_complete=replace)
    monkeypatch.setattr(split_review, "_reservation_client_from_env", lambda: bad)
    assert (
        split_review.main(["complete-run", "--lease", str(lease), "--outcome", "unfinished"]) == 1
    )
    assert "completed=" not in output.read_text(encoding="utf-8")[len(before) :]


@pytest.mark.parametrize(
    ("replace", "override"),
    [
        (True, None),
        (True, {}),
        (False, {"changed": "yes"}),
        (False, {"effective_concurrency": 0}),
        (False, {"previous_concurrency": 0}),
        (False, {"changed": False}),
        (False, {"idempotent": "no"}),
        (False, {"repository": "other/repo"}),
        (False, {"change_id": "acme/demo#999"}),
        (False, {"head_sha": "b" * 40}),
        (False, {"launch_id": "wrong-launch"}),
        (False, {"part": 2}),
        (False, {"run_id": "9999"}),
        (False, {"run_attempt": "2"}),
        (False, {"job": "split-integration"}),
        (False, {"execution_attempt": 2}),
    ],
    ids=[
        "none",
        "empty-object",
        "changed-not-bool",
        "effective-zero",
        "previous-zero",
        "changed-mismatch",
        "idempotent-not-bool",
        "wrong-repository",
        "wrong-change-id",
        "wrong-head",
        "wrong-launch",
        "wrong-part",
        "wrong-run-id",
        "wrong-run-attempt",
        "wrong-job",
        "wrong-attempt",
    ],
)
def test_malformed_throttle_response_fails_closed_without_writing_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    replace: bool,
    override: object,
) -> None:
    plan = _reserved_plan(tmp_path, monkeypatch)
    env = _begin_cli_env(tmp_path, monkeypatch, plan)
    good = _FakeClient(plan=plan)
    monkeypatch.setattr(split_review, "_reservation_client_from_env", lambda: good)
    lease = Path.cwd() / "lease.json"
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
    record = Path.cwd() / "record.json"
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
    output = Path(env["output"])
    before = output.read_text(encoding="utf-8")
    capsys.readouterr()
    bad = _MutatedClient(plan=plan, throttle_override=override, replace_throttle=replace)
    monkeypatch.setattr(split_review, "_reservation_client_from_env", lambda: bad)
    assert (
        split_review.main(["report-throttle", "--lease", str(lease), "--record", str(record)]) == 1
    )
    assert "throttled=true" not in output.read_text(encoding="utf-8")[len(before) :]
    assert "::error title=mergecraft split review::" in capsys.readouterr().err
