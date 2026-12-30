"""Offline publication with an isolated Git remote."""

import json
import subprocess
from pathlib import Path

import pytest

from evals import campaign_publish as pub


def test_quality() -> None:
    assert pub._targets(
        {
            "providers": [
                {"model": "a", "counts": {"clean_reviews": 10, "clean_findings": 1}},
                {"model": "b", "counts": {"clean_reviews": 9, "clean_findings": 1}},
            ]
        }
    ) == {
        "a": {"findings": 1, "reviews": 10, "met": True},
        "b": {"findings": 1, "reviews": 9, "met": False},
    }


def test_missing(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="missing"):
        pub.publish(tmp_path, "0" * 64)


def test_publication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    (home / ".gitconfig").write_text("[user]\nname = Fixture\nemail = test@example.invalid\n")
    remote = tmp_path / "remote"
    remote.mkdir()

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=remote, text=True).strip()

    git("init", "-b", "test")
    git("commit", "--allow-empty", "-m", "base")
    git("branch", "main")
    root = tmp_path / "local"
    inputs = root / "inputs"
    results = root / "results"
    results.mkdir(parents=True)
    repo = inputs / "cases" / "case-001" / "repo"
    repo.mkdir(parents=True)
    (repo / "ignore").write_text("private")
    (inputs / "manifest.json").write_text("{}")
    (inputs / "cases.json").write_text("{}")
    monkeypatch.setattr(pub, "_REMOTE", str(remote))
    monkeypatch.setattr(
        pub, "summarize_campaign", lambda *_: {"mergecraft_commit": "a" * 40, "providers": []}
    )
    monkeypatch.setattr(pub, "render_quality_report", lambda *_: "report")
    monkeypatch.setattr(pub, "_gate", lambda *_: None)

    def interrupt(source: Path, destination: Path) -> None:
        # Simulate the files left by termination before TemporaryDirectory cleanup.
        stranded = source.parent.parent / "interrupted"
        stranded.mkdir()
        (stranded / "new").write_bytes(source.read_bytes())
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(pub.os, "link", interrupt)
        with pytest.raises(InterruptedError):
            pub.prepare(root)
    assert not (results / "summary.json").exists()
    digest = pub.prepare(root)
    assert pub.prepare(root) == digest
    with pytest.raises(ValueError, match="changed"):
        pub.publish(root, "a" * 64)
    branch = "evidence/" + digest
    pr: dict[str, object] = {}
    run = pub._run

    def call(cwd: Path, *args: str) -> str:
        if args[0] == "git":
            return run(cwd, *args)
        if args[2] == "list":
            return json.dumps([pr] if pr else [])
        assert args[2] == "create"
        assert "--base" in args
        assert "test" in args
        assert not pr
        pr.update(
            url="link",
            baseRefName="test",
            headRefName=branch,
            isCrossRepository=False,
            headRefOid=git("rev-parse", branch),
            state="OPEN",
            statusCheckRollup=[],
        )
        raise ValueError("lost response")

    monkeypatch.setattr(pub, "_run", call)
    with pytest.raises(ValueError, match="lost response"):
        pub.publish(root, digest)
    assert pub.publish(root, digest) == "link"
    assert "ignore" not in git("ls-tree", "-r", branch)
    for check, status in (
        ("PENDING", "ci_pending"),
        ("FAILURE", "ci_failed"),
        ("SUCCESS", "await_merge"),
    ):
        pr["statusCheckRollup"] = [{"state": check}]
        assert pub.monitor(root, digest, "link") == status
    pr["state"] = "MERGED"
    assert pub.monitor(root, digest, "link") == "await_promotion"
    git("branch", "-f", "main", branch)
    assert pub.monitor(root, digest, "link") == "complete"
    assert json.loads((root / "handoff.json").read_bytes())["published"] == git("rev-parse", branch)
    saved = (root / "handoff.json").read_bytes()
    git("switch", "main")
    git("commit", "--allow-empty", "-m", "unrelated change")
    assert git("rev-parse", "main") != git("rev-parse", branch)
    assert pub.monitor(root, digest, "link") == "complete"
    assert (root / "handoff.json").read_bytes() == saved
    (root / "handoff.json").write_text(
        json.dumps(json.loads(saved) | {"published": git("rev-parse", "test")})
    )
    with pytest.raises(ValueError, match="promotion"):
        pub.monitor(root, digest, "link")
    (results / "report.md").write_text("hitl_blind_" + "c" * 64)
    with pytest.raises(ValueError, match="disclosure"):
        pub.publish(root, digest)
    (results / "report.md").write_text("drift")
    with pytest.raises(ValueError, match="drift"):
        pub.prepare(root)
    (inputs / "oops.json").symlink_to(inputs / "cases.json")
    with pytest.raises(ValueError, match="unsafe"):
        pub.publish(root, digest)
