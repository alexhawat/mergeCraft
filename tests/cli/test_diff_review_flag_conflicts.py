"""Flag pairs that select two different review inputs are refused (§X11; D7).

Each conflict exits 2, names both flags and starts no git process. The one
documented combination, ``--staged --unstaged`` (every uncommitted change),
stays allowed.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from tests.support.cli_text import compact_cli_text
from typer.testing import CliRunner

from mergecraft.cli.app import app

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

runner = CliRunner()
_ENV = {"NO_COLOR": "1", "TERM": "dumb"}

#: Each conflict as (left token list, right token list), using placeholders for paths.
PAIRS: list[tuple[list[str], list[str]]] = [
    (["--base", "main"], ["--staged"]),
    (["--base", "main"], ["--unstaged"]),
    (["--head", "HEAD"], ["--staged"]),
    (["--head", "HEAD"], ["--unstaged"]),
    (["--diff", "{diff}"], ["--token", "dummy"]),
    (["--repo", "file://{repo}"], ["--staged"]),
    (["--repo", "file://{repo}"], ["--unstaged"]),
    (["--repo", "{repo}"], ["--cwd", "{repo}"]),
    (["--range", "main..HEAD"], ["--staged"]),
    (["--range", "main..HEAD"], ["--unstaged"]),
    (["--range", "main..HEAD"], ["--base", "main"]),
    (["--range", "main..HEAD"], ["--head", "HEAD"]),
    (["--diff", "{diff}"], ["--range", "main..HEAD"]),
    (["--diff", "{diff}"], ["--staged"]),
    (["--diff", "{diff}"], ["--unstaged"]),
    (["--diff", "{diff}"], ["--base", "main"]),
    (["--diff", "{diff}"], ["--head", "HEAD"]),
    (["--diff", "{diff}"], ["--repo", "{repo}"]),
]


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "a.py").write_text("one\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    (repo / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    return repo


def _render(tokens: list[str], diff_file: Path, repo: Path) -> list[str]:
    return [token.format(diff=diff_file, repo=repo) for token in tokens]


def _git_spy(calls: list[Any]) -> Any:
    """Return a ``subprocess.run`` wrapper that records each argv and delegates."""
    real_run = subprocess.run

    def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(args[0] if args else kwargs.get("args"))
        return real_run(*args, **kwargs)

    return spy


@pytest.mark.parametrize(
    ("left", "right"),
    PAIRS,
    ids=["-".join(left[0:1] + right[0:1]) for left, right in PAIRS],
)
def test_conflicting_flags_exit_2_before_git(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    left: list[str],
    right: list[str],
) -> None:
    """Both orderings exit 2 naming both flags, and no git process starts."""
    repo = _repo(tmp_path)
    diff_file = tmp_path / "empty.diff"
    diff_file.write_text("", encoding="utf-8")
    left_args = _render(left, diff_file, repo)
    right_args = _render(right, diff_file, repo)

    for ordered in (left_args + right_args, right_args + left_args):
        calls: list[Any] = []
        with monkeypatch.context() as patch:
            patch.setattr(subprocess, "run", _git_spy(calls))
            result = runner.invoke(
                app,
                ["review", "--dry-run", "--cwd", str(repo), *ordered],
                env=_ENV,
            )
        output = compact_cli_text(result.stdout + result.stderr)

        assert result.exit_code == 2, output
        assert "cannot be used together" in output
        assert left[0] in output
        assert right[0] in output
        git_calls = [
            call
            for call in calls
            if isinstance(call, (list, tuple)) and call and str(call[0]).endswith("git")
        ]
        assert git_calls == []


def test_staged_and_unstaged_together_still_reviews_every_uncommitted_change(
    tmp_path: Path,
) -> None:
    """Characterisation: ``--staged --unstaged`` stays allowed."""
    repo = _repo(tmp_path)
    _git(repo, "add", "a.py")
    (repo / "a.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    (repo / "b.py").write_text("new\n", encoding="utf-8")

    result = runner.invoke(
        app,
        ["review", "--dry-run", "--staged", "--unstaged", "--cwd", str(repo)],
        env=_ENV,
    )
    output = compact_cli_text(result.stdout + result.stderr)

    assert result.exit_code == 0, output
    assert "cannot be used together" not in output
    assert "- a.py" in output
    assert "- b.py" in output


def test_all_source_pairs_accounted_for() -> None:
    from itertools import combinations

    from typer import _click
    from typer.core import TyperGroup
    from typer.main import get_command

    root = get_command(app)
    assert isinstance(root, TyperGroup)
    review = root.get_command(_click.Context(root), "review")
    assert review is not None
    inputs = {
        str(opts[0])
        for param in review.params
        if (opts := getattr(param, "opts", None))
        and getattr(param, "rich_help_panel", None) in {"Source", "Diff selection"}
    }
    allowed = {
        "--cwd": ("--base", "--head", "--staged", "--unstaged", "--range", "--diff", "--token"),
        "--token": ("--base", "--head", "--staged", "--unstaged", "--range", "--repo"),
        "--repo": ("--base", "--head", "--range"),
        "--base": ("--head",),
        "--staged": ("--unstaged",),
    }
    pairs = {frozenset((a, b)) for a, others in allowed.items() for b in others}
    pairs.update(frozenset((left[0], right[0])) for left, right in PAIRS)
    assert pairs == {frozenset(pair) for pair in combinations(inputs, 2)}


@pytest.mark.parametrize("remote", [True, False])
def test_head_uses_trunk(tmp_path: Path, remote: bool) -> None:
    repo = _repo(tmp_path)
    _git(repo, "branch", "-m", "trunk")
    bare = tmp_path / "bare.git"
    _git(repo, "clone", "--bare", str(repo), str(bare))
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "fetch", "origin")
    _git(repo, "remote", "set-head", "origin", "trunk")
    _git(repo, "checkout", "-b", "topic")
    _git(repo, "commit", "-am", "topic")
    _git(repo, "push", "origin", "topic")
    args = ["--repo", bare.as_uri()] if remote else ["--cwd", str(repo)]
    result = runner.invoke(app, ["review", "--dry-run", "--head", "topic", *args], env=_ENV)
    assert result.exit_code == 0, result.output
    assert "no review ran" in result.output.lower()


def test_head_alone_ignores_own_upstream_when_no_origin_head(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "checkout", "-b", "topic")
    (repo / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    _git(repo, "commit", "-am", "topic change")
    _git(repo, "push", "-u", "origin", "topic")

    result = runner.invoke(
        app, ["review", "--dry-run", "--cwd", str(repo), "--head", "topic"], env=_ENV
    )
    output = compact_cli_text(result.stdout + result.stderr)
    assert result.exit_code == 0, output
    assert "Base ref: `main`" in output, output
    assert "a.py" in output, output
    assert "no changes to review" not in output, output


def test_plain_review_uses_remote_default_branch_over_upstream(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    (repo / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    _git(repo, "commit", "-am", "feature")
    bare = tmp_path / "bare.git"
    _git(repo, "clone", "--bare", str(repo), str(bare))
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "fetch", "origin")
    _git(repo, "remote", "set-head", "origin", "main")
    _git(repo, "branch", "--set-upstream-to=origin/feature", "feature")

    result = runner.invoke(app, ["review", "--dry-run", "--cwd", str(repo)], env=_ENV)
    output = compact_cli_text(result.stdout + result.stderr)
    assert result.exit_code == 0, output
    assert "Base ref: `origin/main`" in output, output
    assert "a.py" in output, output


def test_agent_preview(tmp_path: Path) -> None:
    import json

    repo = _repo(tmp_path)
    result = runner.invoke(
        app, ["review", "--dry-run", "--unstaged", "--agent", "--cwd", str(repo)], env=_ENV
    )
    assert result.exit_code == 0, result.output
    verdict = next(
        row for row in map(json.loads, result.stdout.splitlines()) if row["event"] == "verdict"
    )
    assert verdict["dry_run"] is True
    assert verdict["outcome"] is None
    assert verdict["exit_code"] == 0


def test_remote_without_default_requests_base(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    bare = tmp_path / "bare.git"
    _git(repo, "clone", "--bare", str(repo), str(bare))
    _git(bare, "symbolic-ref", "HEAD", "refs/heads/gone")
    result = runner.invoke(
        app, ["review", "--dry-run", "--repo", bare.as_uri(), "--head", "main"], env=_ENV
    )
    assert result.exit_code != 0
    assert "--base" in result.output


def test_preview_json_envelope(tmp_path: Path) -> None:
    import json

    repo = _repo(tmp_path)
    result = runner.invoke(
        app, ["--format", "json", "review", "--dry-run", "--unstaged", "--cwd", str(repo)], env=_ENV
    )
    assert result.exit_code == 0, result.output
    envelope = json.loads(result.stdout)
    assert envelope["dry_run"] is True
    assert envelope["outcome"] is None
    assert envelope["schema_version"] == "1.1.0"
