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
    (repo / "a.py").write_text("one\n\nthree\n", encoding="utf-8")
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
        (repo / "a.py").write_text("one\n\ntwo\nthree\n", encoding="utf-8")
    if mode == "staged":
        _git(repo, "add", "a.py")
    if mode == "range":
        _git(repo, "checkout", "-q", "-b", "feature")
        (repo / "a.py").write_text("one\n\ntwo\n", encoding="utf-8")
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


def test_untracked_addition_has_standard_prefixes(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """An untracked addition keeps ``a/`` and ``b/`` under ``diff.mnemonicPrefix``."""
    repo = _init_repo(tmp_path)
    (repo / "un.py").write_text("value = 1\n", encoding="utf-8")
    config = _empty_config(tmp_path, monkeypatch)
    _set(config, (("diff.mnemonicPrefix", "true"),))

    result = materialize_diff(cwd=repo, out_dir=tmp_path / "out", base="main")
    text = result.path.read_text(encoding="utf-8")

    assert "diff --git a/un.py b/un.py" in text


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


# --- Output-affecting diff settings (round-3 review) ------------------------


def _identical_under(
    repo: Path,
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    pairs: tuple[tuple[str, str], ...],
) -> tuple[bytes, bytes]:
    """Materialize with an empty global config, then with *pairs*, and return both."""
    config = _empty_config(tmp_path, monkeypatch)
    clean = _materialize(repo, tmp_path / "clean", "default")
    _set(config, pairs)
    changed = _materialize(repo, tmp_path / "hostile", "default")
    return clean, changed


def test_diff_is_identical_under_diff_renames_false(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """``diff.renames=false`` cannot turn a rename into a delete plus an add."""
    repo = _init_repo(tmp_path)
    (repo / "old.py").write_text("line\n", encoding="utf-8")
    _git(repo, "add", "old.py")
    _git(repo, "commit", "-q", "-m", "old")
    _git(repo, "mv", "old.py", "renamed.py")

    clean, changed = _identical_under(repo, tmp_path, monkeypatch, (("diff.renames", "false"),))

    assert changed == clean


def test_diff_is_identical_under_diff_renames_copies(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """``diff.renames=copies`` cannot pair an addition with another file."""
    repo = _init_repo(tmp_path)
    lines = [f"line{index}" for index in range(1, 41)]
    (repo / "source.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _git(repo, "add", "source.py")
    _git(repo, "commit", "-q", "-m", "source")
    lines[20] = "changed"
    (repo / "source.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (repo / "copy.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _git(repo, "add", "source.py", "copy.py")

    clean, changed = _identical_under(repo, tmp_path, monkeypatch, (("diff.renames", "copies"),))

    assert changed == clean


def test_diff_is_identical_under_diff_context(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """``diff.context`` cannot widen the hunks."""
    repo = _init_repo(tmp_path)
    lines = [f"line{index}" for index in range(1, 61)]
    (repo / "ctx.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _git(repo, "add", "ctx.py")
    _git(repo, "commit", "-q", "-m", "ctx")
    lines[9] = "changed9"
    lines[19] = "changed19"
    (repo / "ctx.py").write_text("\n".join(lines) + "\n", encoding="utf-8")

    clean, changed = _identical_under(repo, tmp_path, monkeypatch, (("diff.context", "8"),))

    assert changed == clean


def test_diff_is_identical_under_diff_algorithm(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """``diff.algorithm`` cannot redraw the hunks."""
    repo = _init_repo(tmp_path)
    old = "e\ne\ne\na\nc\ne\nc\ne\nb\nd\ne\nc\n"
    new = "e\ne\ne\na\nc\ne\nc\nc\ne\nb\nb\ne\nb\nd\nc\n"
    (repo / "algo.py").write_text(old, encoding="utf-8")
    _git(repo, "add", "algo.py")
    _git(repo, "commit", "-q", "-m", "algo")
    (repo / "algo.py").write_text(new, encoding="utf-8")

    clean, changed = _identical_under(
        repo, tmp_path, monkeypatch, (("diff.algorithm", "patience"),)
    )

    assert changed == clean


def test_diff_is_identical_under_diff_inter_hunk_context(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """``diff.interHunkContext`` cannot merge nearby hunks."""
    repo = _init_repo(tmp_path)
    lines = [f"line{index}" for index in range(1, 61)]
    (repo / "hunk.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _git(repo, "add", "hunk.py")
    _git(repo, "commit", "-q", "-m", "hunk")
    lines[9] = "changed9"
    lines[19] = "changed19"
    (repo / "hunk.py").write_text("\n".join(lines) + "\n", encoding="utf-8")

    clean, changed = _identical_under(
        repo, tmp_path, monkeypatch, (("diff.interHunkContext", "10"),)
    )

    assert changed == clean


def _git_allow_file(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "protocol.file.allow=always", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def test_diff_is_identical_under_diff_ignore_submodules(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """``diff.ignoreSubmodules=all`` cannot drop a submodule bump."""
    source = tmp_path / "subsource"
    source.mkdir()
    _git(source, "init", "-q", "-b", "main")
    _git(source, "config", "user.email", "test@example.invalid")
    _git(source, "config", "user.name", "Test")
    (source / "data.txt").write_text("one\n", encoding="utf-8")
    _git(source, "add", ".")
    _git(source, "commit", "-q", "-m", "one")

    repo = _init_repo(tmp_path)
    _git_allow_file(repo, "submodule", "add", str(source), "sub")
    _git(repo, "commit", "-q", "-m", "submodule")

    (source / "data.txt").write_text("two\n", encoding="utf-8")
    _git(source, "commit", "-q", "-am", "two")
    bumped = _git(source, "rev-parse", "HEAD").stdout.strip()
    _git_allow_file(repo / "sub", "fetch", "-q", "origin")
    _git(repo / "sub", "checkout", "-q", bumped)

    clean, changed = _identical_under(
        repo, tmp_path, monkeypatch, (("diff.ignoreSubmodules", "all"),)
    )

    assert b"Subproject commit" in clean
    assert changed == clean


def test_diff_is_identical_under_diff_order_file(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """``diff.orderFile`` cannot reorder the files in the diff."""
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("a\n", encoding="utf-8")
    (repo / "b.py").write_text("b\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "files")
    (repo / "a.py").write_text("a2\n", encoding="utf-8")
    (repo / "b.py").write_text("b2\n", encoding="utf-8")
    order = tmp_path / "order.txt"
    order.write_text("b.py\na.py\n", encoding="utf-8")

    clean, changed = _identical_under(
        repo, tmp_path, monkeypatch, (("diff.orderFile", str(order)),)
    )

    assert changed == clean


# --- Configuration read from the global file or the environment (§X10) -----

_CONFIG_CASES = [
    ("diff.suppressBlankEmpty", "true"),
    ("core.abbrev", "12"),
]


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.parametrize(("key", "value"), _CONFIG_CASES, ids=[key for key, _ in _CONFIG_CASES])
@pytest.mark.parametrize("mode", MODES)
def test_diff_is_identical_under_diff_output_config_key(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    mode: str,
    key: str,
    value: str,
) -> None:
    """``diff.suppressBlankEmpty`` and ``core.abbrev`` in the global config change nothing."""
    repo = _init_repo(tmp_path)
    _prepare(repo, mode)
    config = _empty_config(tmp_path, monkeypatch)

    clean = _materialize(repo, tmp_path / "clean", mode)

    _set(config, ((key, value),))
    changed = _materialize(repo, tmp_path / "hostile", mode)

    assert changed == clean


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.parametrize(("key", "value"), _CONFIG_CASES, ids=[key for key, _ in _CONFIG_CASES])
@pytest.mark.parametrize("mechanism", ["count", "parameters"])
@pytest.mark.parametrize("mode", MODES)
def test_diff_is_identical_under_config_environment_mechanism(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    mode: str,
    mechanism: str,
    key: str,
    value: str,
) -> None:
    """Git's ``GIT_CONFIG_COUNT`` / ``GIT_CONFIG_PARAMETERS`` cannot change the diff."""
    repo = _init_repo(tmp_path)
    _prepare(repo, mode)
    _empty_config(tmp_path, monkeypatch)

    clean = _materialize(repo, tmp_path / "clean", mode)

    monkeypatch.delenv("GIT_CONFIG_PARAMETERS", raising=False)
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    if mechanism == "count":
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", key)
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", value)
    else:
        monkeypatch.setenv("GIT_CONFIG_PARAMETERS", f"'{key}={value}'")
    changed = _materialize(repo, tmp_path / "hostile", mode)

    assert changed == clean
