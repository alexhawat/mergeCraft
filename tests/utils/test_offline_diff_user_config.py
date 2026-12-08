"""The local diff is byte-identical under hostile user git configuration (§C2; D5).

Colour, path prefixes and relative paths are operator preferences that must not
change what mergeCraft reviews. Every scenario materializes the same tree twice:
once with an empty global config, once with one hostile key set.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from mergecraft.cli.app import app
from mergecraft.utils.offline_diff import materialize_diff, summarize_diff
from mergecraft.utils.source_resolve import (
    ResolvedWorkspace,
    SourceResolverSpec,
    materialize_resolved_diff,
)
from tests.support.cli_text import compact_cli_text

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

runner = CliRunner()
_ENV = {"NO_COLOR": "1", "TERM": "dumb"}

MODES = ["default", "staged", "unstaged", "range"]

#: Configurations that corrupt today's diff: every one of these must be made
#: byte-identical by the pinned flags.
REPRODUCING: list[tuple[tuple[tuple[str, str], ...], list[str]]] = [
    ((("color.ui", "always"),), MODES),
    ((("color.diff", "always"),), MODES),
    ((("diff.mnemonicPrefix", "true"),), ["default", "staged", "unstaged"]),
    ((("diff.noprefix", "true"),), MODES),
    ((("diff.srcPrefix", "X/"), ("diff.dstPrefix", "Y/")), MODES),
]

#: Configurations that already leave the materialized bytes alone. They pass
#: today and must keep passing; they are characterisation, not RED.
STABLE: list[tuple[tuple[tuple[str, str], ...], str]] = [
    *(((("diff.relative", "true"),), mode) for mode in MODES),
    ((("diff.mnemonicPrefix", "true"),), "range"),
]


def _case_id(item: tuple[tuple[tuple[str, str], ...], str]) -> str:
    config, mode = item
    return f"{config[0][0]}-{mode}"


REPRODUCING_PARAMS = [(config, mode) for config, modes in REPRODUCING for mode in modes]
STABLE_PARAMS = list(STABLE)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "a.py").write_text("one\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _empty_config(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    config = tmp_path / "gitconfig"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    return config


def _set(config: Path, pairs: tuple[tuple[str, str], ...]) -> None:
    for key, value in pairs:
        subprocess.run(
            ["git", "config", "--file", str(config), key, value],
            check=True,
            capture_output=True,
        )


def _prepare(repo: Path, mode: str) -> None:
    if mode in {"default", "staged", "unstaged"}:
        (repo / "a.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    if mode == "staged":
        _git(repo, "add", "a.py")
    if mode == "range":
        _git(repo, "checkout", "-q", "-b", "feature")
        (repo / "a.py").write_text("one\ntwo\n", encoding="utf-8")
        _git(repo, "add", "a.py")
        _git(repo, "commit", "-q", "-m", "feature")
        _git(repo, "checkout", "-q", "feature")


def _materialize(repo: Path, out_dir: Path, mode: str) -> bytes:
    workspace = ResolvedWorkspace(cwd=repo, git_common_dir=None, cloned=False)
    if mode == "default":
        spec = SourceResolverSpec(cwd=repo)
    elif mode == "staged":
        spec = SourceResolverSpec(cwd=repo, staged=True)
    elif mode == "unstaged":
        spec = SourceResolverSpec(cwd=repo, unstaged=True)
    elif mode == "range":
        spec = SourceResolverSpec(cwd=repo, commit_range="main..feature")
    else:  # pragma: no cover - guarded by the parametrize list
        raise AssertionError(mode)
    return materialize_resolved_diff(workspace, spec=spec, out_dir=out_dir).path.read_bytes()


@pytest.mark.xfail(reason="green after W4", strict=True)
@pytest.mark.parametrize(
    ("hostile", "mode"),
    REPRODUCING_PARAMS,
    ids=[_case_id(item) for item in REPRODUCING_PARAMS],
)
def test_diff_is_identical_under_user_config(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    mode: str,
    hostile: tuple[tuple[str, str], ...],
) -> None:
    """Colour and prefix preferences never change the materialized bytes."""
    repo = _init_repo(tmp_path)
    _prepare(repo, mode)
    config = _empty_config(tmp_path, monkeypatch)

    clean = _materialize(repo, tmp_path / "clean", mode)

    _set(config, hostile)
    changed = _materialize(repo, tmp_path / "hostile", mode)

    assert changed == clean
    assert b"\x1b" not in changed


@pytest.mark.parametrize(
    ("hostile", "mode"), STABLE_PARAMS, ids=[_case_id(item) for item in STABLE_PARAMS]
)
def test_stable_configurations_stay_identical(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    mode: str,
    hostile: tuple[tuple[str, str], ...],
) -> None:
    """Configurations that do not touch this path stay byte-identical."""
    repo = _init_repo(tmp_path)
    _prepare(repo, mode)
    config = _empty_config(tmp_path, monkeypatch)

    clean = _materialize(repo, tmp_path / "clean", mode)

    _set(config, hostile)
    changed = _materialize(repo, tmp_path / "hostile", mode)

    assert changed == clean
    assert b"\x1b" not in changed


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_untracked_addition_has_standard_prefixes(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """An untracked addition keeps ``a/`` and ``b/`` under ``diff.mnemonicPrefix``."""
    repo = _init_repo(tmp_path)
    (repo / "un.py").write_text("value = 1\n", encoding="utf-8")
    config = _empty_config(tmp_path, monkeypatch)
    _set(config, (("diff.mnemonicPrefix", "true"),))

    result = materialize_diff(cwd=repo, out_dir=tmp_path / "out", base="main")
    text = result.path.read_text(encoding="utf-8")

    assert "diff --git a/un.py b/un.py" in text


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_review_summary_under_color_ui(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """``color.ui=always`` no longer turns a real diff into ``(empty diff)``."""
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    config = _empty_config(tmp_path, monkeypatch)
    _set(config, (("color.ui", "always"),))

    result = runner.invoke(
        app,
        ["review", "--dry-run", "--base", "main", "--cwd", str(repo)],
        env=_ENV,
    )
    output = compact_cli_text(result.stdout + result.stderr)

    assert result.exit_code == 0, output
    assert "- a.py" in output
    assert "(empty diff)" not in output


def test_external_diff_driver_still_neutralised(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """``diff.external`` cannot run a script, and the diff still arrives."""
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    marker = tmp_path / "external-ran"
    script = tmp_path / "external.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\nexit 0\n", encoding="utf-8")
    script.chmod(0o700)
    config = _empty_config(tmp_path, monkeypatch)
    _set(config, (("diff.external", str(script)),))

    result = materialize_diff(cwd=repo, out_dir=tmp_path / "out", base="main")
    text = result.path.read_text(encoding="utf-8")

    assert not marker.exists()
    assert "+two" in text


def test_status_and_plain_log_get_no_diff_flags() -> None:
    """Non-patch commands do not receive the diff-hardening flags."""
    from mergecraft.utils.git_hardening import git_argv

    for args in (["status"], ["log", "-1", "--oneline"]):
        argv = git_argv(args)
        for flag in ("--no-color", "--no-relative", "--src-prefix=a/", "--dst-prefix=b/"):
            assert flag not in argv


def test_quoted_unicode_path_still_parsed(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """``core.quotePath=true`` survives the hardening and is summarized unquoted."""
    repo = _init_repo(tmp_path)
    (repo / "café.py").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "café.py")
    _git(repo, "commit", "-q", "-m", "unicode")
    (repo / "café.py").write_text("one\ntwo\n", encoding="utf-8")
    config = _empty_config(tmp_path, monkeypatch)
    _set(config, (("core.quotePath", "true"),))

    result = materialize_diff(cwd=repo, out_dir=tmp_path / "out", base="main")

    assert "café.py" in summarize_diff(result.path.read_text(encoding="utf-8"))
