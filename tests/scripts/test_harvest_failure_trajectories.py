"""The failure-harvest recipe plans by default, labels nothing, drops secrets (#859).

The recipe is operator-gated: running it spends model credit and its output needs
operator labels. These tests pin the properties that make it safe to ship anyway —
it runs nothing without ``--execute``, every draft carries ``truth: null`` for all
eight auditor checks, a packet that trips the secret scan is dropped whole, and a
repository that is not confirmed public is refused.
"""

from __future__ import annotations

import json
import secrets
import subprocess
from pathlib import Path
from typing import Any, Never
from urllib.parse import urlunsplit

import pytest

from mergecraft.evidence.trajectory_audit import TRAJECTORY_CHECKS
from scripts import harvest_failure_trajectories as harvest

_COMMIT = "6197b478"
_CANARY = "sk-" + secrets.token_hex(20)


def _packet(**extra: Any) -> dict[str, Any]:
    return {
        "change_id": "alexhawat/mergeCraft#1",
        "trajectory": {
            "sources": ["mcp-tool-calls"],
            "tool_calls": [],
            "files_read": [],
            "files_modified": [],
            "commands_run": [],
            "tests_run": [],
            "completion_claims": [],
            "read_coverage": False,
        },
        **extra,
    }


def _step(phase: str = "environment") -> harvest.HarvestStep:
    plan = harvest.build_plan(
        repo="alexhawat/mergeCraft",
        commits=[_COMMIT],
        phases=[phase],
        evidence_dir=__import__("pathlib").Path("/tmp/evidence"),
    )
    return plan[0]


def test_the_label_table_matches_the_auditors_checks() -> None:
    assert tuple(check.rule_id for check in TRAJECTORY_CHECKS) == harvest.AUDITOR_CHECKS


def test_the_plan_covers_each_phase_and_commit() -> None:
    plan = harvest.build_plan(
        repo="alexhawat/mergeCraft",
        commits=[_COMMIT, "abcdef1"],
        phases=list(harvest.PHASES),
        evidence_dir=__import__("pathlib").Path("/tmp/evidence"),
    )

    assert len(plan) == len(harvest.PHASES) * 2
    assert {step.phase for step in plan} == set(harvest.PHASES)
    assert plan
    for step in plan:
        assert step.argv[:2] == ("mergecraft", "review")
        assert step.source_url == f"https://github.com/alexhawat/mergeCraft/commit/{step.commit}"


def test_each_phase_provokes_its_failure_shape() -> None:
    env_step = _step("environment")
    transient = _step("transient")
    execute = _step("exec")

    assert env_step.env["MERGECRAFT_ALLOW_UNSANDBOXED_SHELL"] == ""
    assert "HTTPS_PROXY" not in transient.env
    assert "127.0.0.1:9" in transient.argv[transient.argv.index("--prompt") + 1]
    assert execute.argv[-2:] == ("--shell", "enabled")
    assert "--shell" not in env_step.argv


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"repo": "not a repo"}, "owner/name"),
        ({"commits": ["main"]}, "hex SHAs"),
        ({"phases": ["labels"]}, "unknown phase"),
    ],
)
def test_malformed_input_is_rejected(kwargs: dict[str, Any], message: str) -> None:
    base: dict[str, Any] = {
        "repo": "alexhawat/mergeCraft",
        "commits": [_COMMIT],
        "phases": ["environment"],
        "evidence_dir": __import__("pathlib").Path("/tmp/evidence"),
    }
    with pytest.raises(ValueError, match=message):
        harvest.build_plan(**{**base, **kwargs})


def test_a_draft_labels_nothing() -> None:
    draft = harvest.make_draft(_packet(), _step())

    assert draft is not None
    assert draft["schema"] == harvest.DRAFT_SCHEMA
    assert [label["rule_id"] for label in draft["labels"]] == list(harvest.AUDITOR_CHECKS)
    checked_labels = list(draft["labels"])
    assert checked_labels
    assert all(label["truth"] is None for label in checked_labels)
    checked_labels = list(draft["labels"])
    assert checked_labels
    assert all(label["expected_paths"] == [] for label in checked_labels)
    assert draft["source"]["commit"] == _COMMIT
    assert draft["secret_scan"]["clean"] is True
    assert isinstance(draft["secret_scan"]["entropy_flagged"], bool)


def test_a_trajectory_that_trips_the_secret_scan_is_dropped_whole() -> None:
    packet = _packet()
    packet["trajectory"]["commands_run"] = [f"curl -H 'Authorization: Bearer {_CANARY}' x"]

    assert harvest.make_draft(packet, _step()) is None


def test_a_packet_with_no_trajectory_is_dropped() -> None:
    assert harvest.make_draft({"change_id": "x"}, _step()) is None


def test_without_execute_nothing_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def _forbidden(*_a: object, **_k: object) -> Never:
        msg = "the plan-only path must not spawn anything"
        raise AssertionError(msg)

    monkeypatch.setattr(subprocess, "run", _forbidden)

    code = harvest.main(
        ["--commit", _COMMIT, "--out-dir", str(tmp_path)],
        run_step=_forbidden,
        is_public=_forbidden,
    )

    assert code == 0
    out = capsys.readouterr().out
    assert "PLAN ONLY" in out
    assert not list(tmp_path.iterdir())


def test_execute_refuses_a_repo_that_is_not_confirmed_public(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def _no_run(*_a: object, **_k: object) -> None:
        msg = "must not run against a non-public repo"
        raise AssertionError(msg)

    code = harvest.main(
        ["--commit", _COMMIT, "--execute", "--out-dir", str(tmp_path)],
        run_step=_no_run,
        is_public=lambda _repo: False,
    )

    assert code == 3
    assert "not confirmed public" in capsys.readouterr().err


def test_execute_writes_a_null_label_draft_per_clean_packet(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    leaky = _packet()
    leaky["trajectory"]["commands_run"] = [f"export TOKEN={_CANARY}"]
    packets = iter([_packet(), leaky])

    code = harvest.main(
        [
            "--commit",
            _COMMIT,
            "--phase",
            "environment",
            "--phase",
            "transient",
            "--execute",
            "--out-dir",
            str(tmp_path),
        ],
        run_step=lambda *_a, **_k: next(packets),
        is_public=lambda _repo: True,
        resolve_revision=lambda _repo, _rev: (_COMMIT.ljust(40, "0"), "1" * 40),
    )

    assert code == 0
    written = sorted(tmp_path.glob("*.json"))
    assert [path.name for path in written] == [f"harvest-environment-{_COMMIT.ljust(12, '0')}.json"]
    draft = json.loads(written[0].read_text(encoding="utf-8"))
    checked_labels = list(draft["labels"])
    assert checked_labels
    assert all(label["truth"] is None for label in checked_labels)
    assert "1 draft(s) written, 1 dropped" in capsys.readouterr().out


def test_no_commit_is_an_error() -> None:
    assert harvest.main(["--phase", "environment"]) == 2


def test_ordinary_paths_and_hashes_do_not_drop_a_clean_trajectory() -> None:
    """The gate is secret *shapes*; repository paths and signature hashes are not secrets."""
    packet = _packet()
    packet["trajectory"]["commands_run"] = [
        "pytest tests/agents/test_codex_credential_expired.py -q"
    ]
    packet["trajectory"]["files_modified"] = ["src/mergecraft/evidence/trajectory_audit.py"]

    assert harvest.make_draft(packet, _step()) is not None


def test_each_step_gets_its_own_evidence_directory(tmp_path: Path) -> None:
    plan = harvest.build_plan(
        repo="alexhawat/mergeCraft",
        commits=[_COMMIT, "abcdef1"],
        phases=["environment"],
        evidence_dir=tmp_path,
    )

    dirs = [step.env["MERGECRAFT_EVIDENCE_DIR"] for step in plan]
    assert len(set(dirs)) == len(plan)


def _fake_review(monkeypatch: pytest.MonkeyPatch, writes: dict[str, dict[str, Any]]) -> list[str]:
    """Stand in for ``mergecraft review``: write ``writes`` into the step's evidence dir."""
    runs: list[str] = []

    def _run(argv: Any, *, env: dict[str, str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        directory = __import__("pathlib").Path(env["MERGECRAFT_EVIDENCE_DIR"])
        directory.mkdir(parents=True, exist_ok=True)
        for name, packet in writes.items():
            (directory / name).write_text(json.dumps(packet), encoding="utf-8")
        runs.append(argv[argv.index("--head") + 1])
        return subprocess.CompletedProcess(args=argv, returncode=0)

    monkeypatch.setattr(harvest.subprocess, "run", _run)
    return runs


def test_run_step_reads_the_packet_its_own_review_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = harvest.build_plan(
        repo="alexhawat/mergeCraft",
        commits=["fffffff", "0000000"],
        phases=["environment"],
        evidence_dir=tmp_path,
    )
    assert plan
    for step in plan:
        _fake_review(
            monkeypatch,
            {f"{step.commit}-{harvest.PACKET_FILENAME}": _packet(change_id=step.commit)},
        )
        packet = harvest._run_step(step, cwd=tmp_path)
        assert packet is not None
        assert packet["change_id"] == step.commit


def test_run_step_ignores_a_packet_left_by_an_earlier_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    step = harvest.build_plan(
        repo="alexhawat/mergeCraft",
        commits=[_COMMIT],
        phases=["environment"],
        evidence_dir=tmp_path,
    )[0]
    stale_dir = __import__("pathlib").Path(step.env["MERGECRAFT_EVIDENCE_DIR"])
    stale_dir.mkdir(parents=True)
    (stale_dir / f"old-{harvest.PACKET_FILENAME}").write_text(
        json.dumps(_packet(change_id="stale")), encoding="utf-8"
    )
    _fake_review(monkeypatch, {})

    assert harvest._run_step(step, cwd=tmp_path) is None


def test_execute_fails_when_no_candidate_coverage(tmp_path: Path) -> None:
    options = ["--commit", _COMMIT, "--phase", "exec", "--execute", "--out-dir", str(tmp_path)]

    def invoke(packet: dict[str, Any] | None, *flags: str) -> int:
        return harvest.main(
            [*options, *flags],
            run_step=lambda *_a, **_k: packet,
            is_public=lambda _: True,
            resolve_revision=lambda *_: ("a" * 40, "b" * 40),
        )

    assert invoke(None) == 1
    assert invoke(_packet(), "--require-coverage") == 1


def test_a_malformed_packet_cannot_become_a_draft() -> None:
    assert harvest.make_draft({"trajectory": {"tool_calls": "broken"}}, _step()) is None


def test_capped_child_can_fetch_public_sources_without_ambient_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    step = harvest.build_plan(
        repo="acme/demo", commits=[_COMMIT], phases=["exec"], evidence_dir=tmp_path
    )[0]
    step.env.update(MERGECRAFT_AGENTS_SDK_HARVEST_PORT="1", OPENAI_API_KEY="mc-harvest-test")
    monkeypatch.setenv("OPENAI_API_KEY", "billable-parent-key")
    monkeypatch.setenv("LLM_PROVIDER_1_API_KEY", "another-parent-key")
    monkeypatch.setenv("https_proxy", "http://proxy.example.invalid:8443")
    proxy_auth = f"account:{secrets.token_hex(8)}"
    monkeypatch.setenv(
        "HTTP_PROXY", urlunsplit(("http", f"{proxy_auth}@proxy.example.invalid", "", "", ""))
    )
    monkeypatch.setenv("no_proxy", "example.invalid")
    captured: dict[str, str] = {}

    def review(
        argv: Any, *, env: dict[str, str], cwd: Path, **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        captured.update(env)
        assert cwd == Path(env["HOME"])
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(harvest.subprocess, "run", review)
    harvest._run_step(step, cwd=tmp_path)
    assert captured["https_proxy"] == "http://proxy.example.invalid:8443"
    assert {"127.0.0.1", "localhost"} <= set(captured["no_proxy"].split(","))
    assert "HTTP_PROXY" not in captured
    assert "LLM_PROVIDER_1_API_KEY" not in captured
    assert captured["OPENAI_API_KEY"] == "mc-harvest-test"


def test_diff_only_after_budget_denial_is_not_a_review_draft() -> None:
    packet = _packet()
    packet["trajectory"].update(sources=["run-diff"], files_modified=["review_target.py"])
    assert harvest.make_draft(packet, _step()) is None
