"""Offline branch inventory and human-only deletion contract."""

from __future__ import annotations

import importlib
import json
import subprocess
from datetime import timedelta
from types import ModuleType
from urllib.parse import quote

import pytest

REPO = "alexhawat/mergeCraft"
APPLY = ["--apply", "--confirm-repo", REPO]
TIP = "a" * 40


def tool() -> ModuleType:
    """Load the operator script through the project root."""
    try:
        return importlib.import_module("scripts.branch_hygiene_report")
    except ModuleNotFoundError as exc:
        raise AssertionError("Missing branch report command") from exc


class GitHub:
    """Serve the REST responses and record the actual gh command requests."""

    def __init__(self) -> None:
        self.name = "fix/é"
        self.calls: list[tuple[str, str]] = []
        self.failure = ""
        self.pulls = 0
        self.stale = False
        self.extra: list[str] = []

    def run(self, args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert args[:2] == ["gh", "api"]
        assert kwargs["timeout"]
        method = args[args.index("--method") + 1]
        path = args[-1].removeprefix(f"repos/{REPO}/")
        assert ("--paginate" in args) == path.startswith(("branches?", "pulls?"))
        self.calls.append((method, path))
        data: object
        branch = {"name": self.name, "protected": False, "commit": {"sha": TIP}}
        if method == "DELETE":
            if self.failure:
                return subprocess.CompletedProcess(
                    args, 1, "", f"gh: private-error (HTTP {self.failure})"
                )
            return subprocess.CompletedProcess(args, 0, "", "")
        if path.startswith("branches?"):
            data = [[{**branch, "name": name} for name in self.extra], [branch]]
        elif path.startswith("pulls?"):
            self.pulls += 1
            if self.pulls > 1 and self.failure == "api":
                return subprocess.CompletedProcess(args, 1, "", "private-error")
            opened = self.pulls > 1 and self.failure == "pr"
            data = [
                [],
                [{"head": {"ref": self.name, "repo": {"full_name": REPO}}}] if opened else [],
            ]
        elif path == f"commits/{TIP}":
            data = {"commit": {"committer": {"date": "2020-01-01T00:00:00Z"}}}
        elif path in {f"compare/main...{TIP}", f"compare/test...{TIP}"}:
            ahead = path.startswith("compare/main") or self.stale
            data = {
                "status": "ahead" if ahead else "behind",
                "ahead_by": int(ahead),
                "behind_by": int(not ahead),
            }
        elif path == "branches/" + quote(self.name, safe=""):
            data = {
                **branch,
                "protected": self.failure == "protected",
                "commit": {"sha": "b" * 40 if self.failure == "tip" else TIP},
            }
        else:
            raise AssertionError(path)
        payload = (
            "\n".join(json.dumps(page) for page in data)
            if isinstance(data, list)
            else json.dumps(data)
        )
        return subprocess.CompletedProcess(args, 0, payload, "")


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    fake = GitHub()
    monkeypatch.setattr(subprocess, "run", fake.run)
    return fake


def test_encoding_control() -> None:
    assert quote("fix/é", safe="") == "fix%2F%C3%A9"


def test_protected_and_long_lived_branches_never_classified_deletable() -> None:
    script = tool()
    names = [
        "main",
        "test",
        "dep_test",
        "HEAD",
        "release/0.1",
        "pre-0.0.1",
        "chore/release-merge-back-1",
        "chore/sync-main-into-test-2160",
    ]
    names.extend(f"release/é/{i}" for i in range(310))
    categories = [
        script.classify(name, False, set(), True, timedelta(days=99), 30) for name in names
    ]
    assert categories == ["protected"] * len(names)
    assert script.classify("topic", True, set(), True, timedelta(), 30) == "protected"


def test_open_pr_head_excluded_even_when_merged_into_test() -> None:
    for repo in [REPO, "fork/mergeCraft"]:
        assert (
            tool().classify("topic", False, {(repo, "topic")}, True, timedelta(days=31), 30)
            == "open-pr-head"
        )


def test_merged_into_test_but_not_main_still_merged(
    github: GitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert tool().main(["--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["counts"]["merged"] == 1
    row = report["branches"][0]
    assert row["name"] == github.name
    assert row["owner"] == "fix"
    assert row["main"]["ahead"] == row["test"]["behind"] == 1


def test_stale_days_boundary_and_measure_prefix_order() -> None:
    classify = tool().classify
    boundary = timedelta(days=30)
    assert classify("x", False, set(), False, boundary, 30) == "active-unmerged"
    assert (
        classify("x", False, set(), False, boundary + timedelta(seconds=1), 30) == "stale-unmerged"
    )
    assert classify("measure/x", False, set(), False, boundary, 1) == "measure"
    assert classify("measure/x", False, set(), True, boundary, 1) == "merged"


def test_dry_run_issues_only_get_requests(
    github: GitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert tool().main([]) == 0
    output = capsys.readouterr().out
    assert github.name in output
    assert TIP in output
    assert "merged" in output
    assert {method for method, _ in github.calls} == {"GET"}


@pytest.mark.parametrize("failure", ["tip", "pr", "protected", "api"])
def test_apply_rechecks_tip_and_open_pr_before_delete(
    github: GitHub, capsys: pytest.CaptureFixture[str], failure: str
) -> None:
    github.failure = failure
    assert tool().main(APPLY) == int(failure == "api")
    output = capsys.readouterr()
    assert "private-error" not in output.out + output.err
    receipt = json.loads(output.out)
    assert receipt["failed" if failure == "api" else "skipped"] == [github.name]
    assert {method for method, _ in github.calls} == {"GET"}


@pytest.mark.parametrize("failure", ["", "409", "422", "500"])
def test_branch_name_with_slash_url_encoded(
    github: GitHub, capsys: pytest.CaptureFixture[str], failure: str
) -> None:
    github.failure = failure
    assert tool().main(APPLY) == int(failure == "500")
    assert github.calls[-1] == ("DELETE", "git/refs/heads/fix%2F%C3%A9")
    output = capsys.readouterr()
    assert "private-error" not in output.out + output.err
    receipt = json.loads(output.out)
    bucket = "failed" if failure == "500" else "skipped" if failure else "deleted"
    assert receipt[bucket] == [github.name]


@pytest.mark.parametrize(
    "args",
    [
        ["--apply"],
        ["--apply", "--confirm-repo", "fork/mergeCraft"],
        [*APPLY, "--limit", "0"],
        [*APPLY, "--force"],
    ],
)
def test_apply_invalid_arguments_do_not_contact_github(github: GitHub, args: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        tool().main(args)
    assert exc.value.code == 2
    assert not github.calls


@pytest.mark.parametrize("name", ["main", "release/x", "chore/sync-main", "measure/x"])
def test_no_implicit_cleanup_of_special_branches(github: GitHub, name: str) -> None:
    github.name = name
    assert tool().main(APPLY) == 0
    assert {method for method, _ in github.calls} == {"GET"}


@pytest.mark.parametrize(
    ("name", "flags", "allowed"),
    [
        ("topic", [], False),
        ("topic", ["--include-measure"], False),
        ("topic", ["--include-stale-unmerged"], True),
        ("measure/x", ["--include-stale-unmerged"], False),
        ("measure/x", ["--include-measure"], True),
        ("dep_test", ["--include-measure", "--include-stale-unmerged"], False),
    ],
)
def test_unmerged_cleanup_requires_matching_opt_in(
    github: GitHub, name: str, flags: list[str], allowed: bool
) -> None:
    github.name = name
    github.stale = True
    assert tool().main([*APPLY, *flags]) == 0
    assert [path for method, path in github.calls if method == "DELETE"] == (
        ["git/refs/heads/" + quote(name, safe="")] if allowed else []
    )


def test_order_and_attempt_limit(github: GitHub, capsys: pytest.CaptureFixture[str]) -> None:
    github.name = "a"
    github.extra = ["z", "main", "j", "test"]
    assert tool().main(["--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [row["name"] for row in report["branches"]] == ["main", "test", "a", "j", "z"]
    assert tool().main([*APPLY, "--limit", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["deleted"] == ["a"]
    assert [path for method, path in github.calls if method == "DELETE"] == ["git/refs/heads/a"]
