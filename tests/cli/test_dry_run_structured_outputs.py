"""A dry run refuses the outputs it has no result for.

No reviewer runs in a dry run, so a findings file would read as a review without
findings. The two forms that say ``"dry_run": true`` themselves stay available.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from tests.support.cli_text import compact_cli_text
from typer.testing import CliRunner

from mergecraft.cli.app import app
from mergecraft.cli.exits import CLI_USAGE_EXIT_CODE

runner = CliRunner()
_ENV = {"NO_COLOR": "1", "TERM": "dumb"}
_red = pytest.mark.xfail(reason="green after W3", strict=True)

#: Arguments after ``review --dry-run`` ("{out}" is a file path) and the option named.
REFUSED = [
    (["--output-format", "sarif", "--output", "{out}"], "--output-format sarif"),
    (["--output-format", "sarif"], "--output-format sarif"),
    (["--output-format", "jsonl", "--output", "{out}"], "--output-format jsonl"),
    (["--output-format", "json", "--output", "{out}"], "--output-format json --output"),
    (["--output-format", "hunk"], "--output-format hunk"),
    (["--json", "{out}"], "--json"),
    (["--evidence-packet", "{out}"], "--evidence-packet"),
    (["--agent", "--output", "{out}"], "--agent --output"),
    (["--agent", "--json", "{out}"], "--json"),
]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "a.py").write_text("one\n", encoding="utf-8")
    for args in (
        ["init", "-q", "-b", "main"],
        ["add", "."],
        ["-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "base"],
    ):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    (root / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    return root


@_red
@pytest.mark.parametrize(("arguments", "option"), REFUSED, ids=[" ".join(a) for a, _ in REFUSED])
def test_an_output_a_dry_run_cannot_fill_is_refused(
    repo: Path, tmp_path: Path, arguments: list[str], option: str
) -> None:
    out = tmp_path / "out"
    rendered = [argument.format(out=out) for argument in arguments]

    result = runner.invoke(
        app, ["review", "--dry-run", "--unstaged", "--cwd", str(repo), *rendered], env=_ENV
    )

    output = compact_cli_text(result.stdout + result.stderr)
    assert result.exit_code == CLI_USAGE_EXIT_CODE, output
    assert f"--dry-run and {option} cannot be used together" in output
    assert result.stdout == ""
    assert not out.exists()


@_red
def test_the_root_json_format_does_not_leave_a_named_file_empty(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"

    result = runner.invoke(
        app,
        ["--format", "json", "review", "--dry-run", "--cwd", str(repo), "--output", str(out)],
        env=_ENV,
    )

    assert result.exit_code == CLI_USAGE_EXIT_CODE, result.output
    assert not out.exists()


def test_the_json_envelope_on_stdout_still_marks_a_dry_run(repo: Path) -> None:
    result = runner.invoke(
        app, ["--format", "json", "review", "--dry-run", "--unstaged", "--cwd", str(repo)], env=_ENV
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["dry_run"] is True


def test_the_agent_stream_on_stdout_still_marks_a_dry_run(repo: Path) -> None:
    result = runner.invoke(
        app, ["review", "--dry-run", "--unstaged", "--agent", "--cwd", str(repo)], env=_ENV
    )

    assert result.exit_code == 0, result.output
    events = [json.loads(line) for line in result.stdout.splitlines()]
    assert [event["dry_run"] for event in events if event["event"] == "verdict"] == [True]


def test_the_prompt_can_still_be_written_to_a_file(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "prompt.md"

    result = runner.invoke(
        app,
        ["review", "--dry-run", "--unstaged", "--cwd", str(repo), "--output", str(out)],
        env=_ENV,
    )

    assert result.exit_code == 0, result.output
    assert out.read_text(encoding="utf-8").startswith("Dry run: no review ran.")
