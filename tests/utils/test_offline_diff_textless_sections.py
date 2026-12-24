"""``mergecraft review`` shows the text of a file the tree marks as binary."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from mergecraft.utils.source_resolve import (
    ResolvedWorkspace,
    SourceResolverSpec,
    materialize_resolved_diff,
)
from tests.utils.test_offline_diff_filters_and_env import _git, _init_repo, _isolate_home

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.utils.offline_diff import DiffMaterialization


_SPECS: dict[str, SourceResolverSpec] = {
    "default": SourceResolverSpec(),
    "base": SourceResolverSpec(base="main"),
    "staged": SourceResolverSpec(staged=True),
    "unstaged": SourceResolverSpec(unstaged=True),
    "range": SourceResolverSpec(commit_range="main..feature"),
    "refs": SourceResolverSpec(base="main", head="feature"),
}


def _materialize(repo: Path, out: Path, mode: str) -> DiffMaterialization:
    workspace = ResolvedWorkspace(cwd=repo, git_common_dir=None, cloned=False)
    spec = replace(_SPECS[mode], cwd=repo)
    return materialize_resolved_diff(workspace, spec=spec, out_dir=out)


def _change(repo: Path, mode: str, content: bytes, *, name: str = "a.py") -> None:
    if mode in {"range", "refs"}:
        _git(repo, "checkout", "-q", "-b", "feature")
    (repo / name).write_bytes(content)
    if mode in {"staged", "range", "refs"}:
        _git(repo, "add", name)
    if mode in {"range", "refs"}:
        _git(repo, "commit", "-q", "-m", "feature")


@pytest.mark.parametrize("mode", sorted(_SPECS))
def test_every_source_shows_the_changed_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path, attributes="*.py -diff\n")
    _change(repo, mode, b"one\n\nthree\nhidden = 1\n")

    built = _materialize(repo, tmp_path / "out", mode)

    text = built.path.read_text(encoding="utf-8")
    assert "+hidden = 1\n" in text
    assert "Binary files" not in text
    assert built.coverage_limitations == ()


@pytest.mark.parametrize("mode", sorted(_SPECS))
def test_source_without_readable_text_is_a_limitation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    _change(repo, mode, b"one\n# \x00\xff\n")

    built = _materialize(repo, tmp_path / "out", mode)

    assert built.coverage_limitations == ("file without readable text not reviewed: a.py",)


_MIXED = b"run = 1\n__END__\n" + bytes(range(256)) * 8


@pytest.mark.parametrize("name", ["Gemfile", "page.erb", "deploy", "module.psm1"])
@pytest.mark.parametrize("mode", sorted(_SPECS))
@pytest.mark.xfail(reason="green after W3", strict=True)
def test_every_source_names_a_file_without_readable_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, name: str
) -> None:
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    (repo / name).write_text("run = 0\n", encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", "tracked")
    _change(repo, mode, _MIXED, name=name)

    built = _materialize(repo, tmp_path / "out", mode)

    assert built.coverage_limitations == (f"file without readable text not reviewed: {name}",)


@pytest.mark.parametrize("mode", sorted(_SPECS))
@pytest.mark.xfail(reason="green after W3", strict=True)
def test_every_source_names_a_large_file_pointer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    (repo / "tool").write_text("run = 0\n", encoding="utf-8")
    _git(repo, "add", "tool")
    _git(repo, "commit", "-q", "-m", "tracked")
    pointer = f"version https://git-lfs.github.com/spec/v1\noid sha256:{'a' * 64}\nsize 9\n"
    _change(repo, mode, pointer.encode(), name="tool")

    built = _materialize(repo, tmp_path / "out", mode)

    assert built.coverage_limitations == ("large-file pointer not reviewed: tool",)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_a_supplied_diff_names_its_files_without_readable_text(tmp_path: Path) -> None:
    from mergecraft.utils.offline_diff import materialize_diff

    source = tmp_path / "input.diff"
    source.write_text(
        "".join(
            f"diff --git a/{name} b/{name}\nindex 1..2 100644\n"
            f"Binary files a/{name} and b/{name} differ\n"
            for name in ("Gemfile", "logo.png")
        ),
        encoding="utf-8",
    )

    built = materialize_diff(cwd=tmp_path, out_dir=tmp_path / "out", diff_file=source)

    assert built.coverage_limitations == ("file without readable text not reviewed: Gemfile",)


def test_an_untracked_file_shows_its_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path, attributes="*.py -diff\n")
    (repo / "new.py").write_text("hidden = 1\n", encoding="utf-8")

    built = _materialize(repo, tmp_path / "out", "default")

    assert "+hidden = 1\n" in built.path.read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", ["range", "refs", "base"])
def test_gitmodules_cannot_leave_a_submodule_change_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    (repo / "lib").mkdir()
    (repo / ".gitmodules").write_text(
        '[submodule "lib"]\n\tpath = lib\n\turl = ./lib\n\tignore = all\n', encoding="utf-8"
    )
    _git(repo, "add", ".gitmodules")
    _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},lib")
    _git(repo, "commit", "-q", "-m", "submodule")
    _git(repo, "checkout", "-q", "-b", "feature")
    _git(repo, "update-index", "--cacheinfo", f"160000,{'2' * 40},lib")
    _git(repo, "commit", "-q", "-m", "bump")

    built = _materialize(repo, tmp_path / "out", mode)

    assert f"+Subproject commit {'2' * 40}\n" in built.path.read_text(encoding="utf-8")
