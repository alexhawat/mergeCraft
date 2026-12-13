"""The confined file layer for the two pipeline files (plan 0011, W1.1).

Every test imports ``mergecraft.friend.safe_files`` inside its body: the module
does not exist in the RED wave, and a module-level import would turn the red into
a collection error (K-RED 3). The route-level suite
(``test_save_path_confinement.py``) is the one that fails on its assertions.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

CONFIG = ".mergecraft/config.yaml"
WORKFLOW = ".github/workflows/mergecraft.yml"
SECRET = "PRECIOUS-OUTSIDE-CONTENT\n"

CASES = (
    "mergecraft-dir",
    "config-file",
    "github-dir",
    "workflows-dir",
    "workflow-file",
    "in-repo",
)


def _root(tmp_path: Path) -> Path:
    """Return an empty workspace root below *tmp_path*."""
    root = tmp_path / "repo"
    root.mkdir()
    return root


def _outside_file(tmp_path: Path, name: str) -> Path:
    target = tmp_path / name
    target.write_text(SECRET, encoding="utf-8")
    return target


def _mergecraft_dir(root: Path, tmp_path: Path) -> tuple[Path, str]:
    outside = tmp_path / "outside_mergecraft_dir"
    outside.mkdir()
    target = outside / "config.yaml"
    target.write_text(SECRET, encoding="utf-8")
    (root / ".mergecraft").symlink_to(outside)
    return target, CONFIG


def _config_file(root: Path, tmp_path: Path) -> tuple[Path, str]:
    target = _outside_file(tmp_path, "outside_config.yaml")
    (root / ".mergecraft").mkdir()
    (root / ".mergecraft" / "config.yaml").symlink_to(target)
    return target, CONFIG


def _github_dir(root: Path, tmp_path: Path) -> tuple[Path, str]:
    outside = tmp_path / "outside_github_dir"
    (outside / "workflows").mkdir(parents=True)
    target = outside / "workflows" / "mergecraft.yml"
    target.write_text(SECRET, encoding="utf-8")
    (root / ".github").symlink_to(outside)
    return target, WORKFLOW


def _workflows_dir(root: Path, tmp_path: Path) -> tuple[Path, str]:
    outside = tmp_path / "outside_workflows_dir"
    outside.mkdir()
    target = outside / "mergecraft.yml"
    target.write_text(SECRET, encoding="utf-8")
    (root / ".github").mkdir()
    (root / ".github" / "workflows").symlink_to(outside)
    return target, WORKFLOW


def _workflow_file(root: Path, tmp_path: Path) -> tuple[Path, str]:
    target = _outside_file(tmp_path, "outside_workflow.yml")
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / ".github" / "workflows" / "mergecraft.yml").symlink_to(target)
    return target, WORKFLOW


def _in_repo_link(root: Path, tmp_path: Path) -> tuple[Path, str]:
    del tmp_path
    inside = root / "ci" / "real.yml"
    inside.parent.mkdir()
    inside.write_text(SECRET, encoding="utf-8")
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / ".github" / "workflows" / "mergecraft.yml").symlink_to(inside)
    return inside, WORKFLOW


BUILDERS: dict[str, Callable[[Path, Path], tuple[Path, str]]] = {
    "mergecraft-dir": _mergecraft_dir,
    "config-file": _config_file,
    "github-dir": _github_dir,
    "workflows-dir": _workflows_dir,
    "workflow-file": _workflow_file,
    "in-repo": _in_repo_link,
}


def test_confined_path_accepts_a_plain_relative_path(tmp_path: Path) -> None:
    from mergecraft.friend.safe_files import confined_path

    root = _root(tmp_path)
    (root / ".mergecraft").mkdir()
    (root / ".mergecraft" / "config.yaml").write_text("a: 1\n", encoding="utf-8")

    assert confined_path(root, CONFIG) == root / CONFIG


def test_confined_path_refuses_a_directory_where_a_file_belongs(tmp_path: Path) -> None:
    from mergecraft.friend.safe_files import UnsafePath, confined_path

    root = _root(tmp_path)
    (root / ".mergecraft" / "config.yaml").mkdir(parents=True)

    with pytest.raises(UnsafePath) as caught:
        confined_path(root, CONFIG)

    assert CONFIG in str(caught.value)
    assert str(tmp_path) not in str(caught.value)


@pytest.mark.parametrize("case", CASES)
def test_confined_path_refuses_each_linked_component(tmp_path: Path, case: str) -> None:
    from mergecraft.friend.safe_files import UnsafePath, confined_path

    root = _root(tmp_path)
    _target, relative = BUILDERS[case](root, tmp_path)

    with pytest.raises(UnsafePath) as caught:
        confined_path(root, relative)

    assert relative in str(caught.value)
    assert str(tmp_path) not in str(caught.value)
    assert SECRET.strip() not in str(caught.value)


def test_confined_read_never_opens_the_target(tmp_path: Path) -> None:
    from mergecraft.friend.safe_files import UnsafePath, read_confined_bytes, read_confined_text

    root = _root(tmp_path)
    target = _outside_file(tmp_path, "outside.txt")
    (root / ".mergecraft").mkdir()
    (root / ".mergecraft" / "config.yaml").symlink_to(target)

    with pytest.raises(UnsafePath):
        read_confined_bytes(root, CONFIG)
    with pytest.raises(UnsafePath):
        read_confined_text(root, CONFIG)

    assert target.read_text(encoding="utf-8") == SECRET


def test_confined_read_answers_missing_and_plain_files(tmp_path: Path) -> None:
    from mergecraft.friend.safe_files import read_confined_bytes, read_confined_text

    root = _root(tmp_path)
    (root / ".mergecraft").mkdir()
    (root / ".mergecraft" / "config.yaml").write_text("a: 1\n", encoding="utf-8")

    assert read_confined_bytes(root, WORKFLOW) is None
    assert read_confined_text(root, WORKFLOW) == ""
    assert read_confined_bytes(root, CONFIG) == b"a: 1\n"
    assert read_confined_text(root, CONFIG) == "a: 1\n"


def _temporaries(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file() and path.name.endswith(".tmp")]


def test_write_pipeline_files_creates_missing_directories_safely(tmp_path: Path) -> None:
    from mergecraft.friend.safe_files import write_pipeline_files

    root = _root(tmp_path)

    write_pipeline_files(root, {CONFIG: "config: 1\n", WORKFLOW: "name: mergecraft\n"})

    assert (root / CONFIG).read_text(encoding="utf-8") == "config: 1\n"
    assert (root / WORKFLOW).read_text(encoding="utf-8") == "name: mergecraft\n"
    assert not (root / CONFIG).is_symlink()
    assert _temporaries(root) == []


def test_write_pipeline_files_leaves_an_unchanged_file_alone(tmp_path: Path) -> None:
    from mergecraft.friend.safe_files import write_pipeline_files

    root = _root(tmp_path)
    (root / ".mergecraft").mkdir()
    config = root / CONFIG
    config.write_text("config: 1\n", encoding="utf-8")
    before = config.stat()

    write_pipeline_files(root, {CONFIG: "config: 1\n", WORKFLOW: "name: mergecraft\n"})

    after = config.stat()
    assert after.st_ino == before.st_ino
    assert after.st_mtime_ns == before.st_mtime_ns


def test_second_replace_failure_restores_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.friend.safe_files import PipelineWriteFailed, write_pipeline_files

    root = _root(tmp_path)
    (root / ".mergecraft").mkdir(parents=True)
    (root / ".github" / "workflows").mkdir(parents=True)
    config = root / CONFIG
    workflow = root / WORKFLOW
    config.write_text("config: 1\n", encoding="utf-8")
    workflow.write_text("name: old\n", encoding="utf-8")
    config_before = config.read_bytes()
    workflow_before = workflow.read_bytes()

    real_replace = os.replace

    def failing_replace(
        source: str | os.PathLike[str], destination: str | os.PathLike[str]
    ) -> None:
        if Path(str(destination)).name == "mergecraft.yml":
            raise OSError(28, "No space left on device", str(destination))
        real_replace(source, destination)

    monkeypatch.setattr("mergecraft.friend.safe_files.os.replace", failing_replace)

    with pytest.raises(PipelineWriteFailed):
        write_pipeline_files(root, {CONFIG: "config: 2\n", WORKFLOW: "name: new\n"})

    assert config.read_bytes() == config_before
    assert workflow.read_bytes() == workflow_before
    assert _temporaries(root) == []


def test_a_failed_write_removes_the_files_it_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.friend.safe_files import PipelineWriteFailed, write_pipeline_files

    root = _root(tmp_path)

    def failing_replace(_source: object, destination: object) -> None:
        raise OSError(13, "Permission denied", str(destination))

    monkeypatch.setattr("mergecraft.friend.safe_files.os.replace", failing_replace)

    with pytest.raises(PipelineWriteFailed):
        write_pipeline_files(root, {CONFIG: "config: 1\n", WORKFLOW: "name: mergecraft\n"})

    assert not (root / CONFIG).exists()
    assert not (root / WORKFLOW).exists()
    assert not (root / ".mergecraft").exists()
    assert not (root / ".github").exists()
    assert _temporaries(root) == []


def test_write_pipeline_files_refuses_a_link_before_writing_anything(tmp_path: Path) -> None:
    from mergecraft.friend.safe_files import UnsafePath, write_pipeline_files

    root = _root(tmp_path)
    target = _outside_file(tmp_path, "outside.txt")
    (root / ".mergecraft").mkdir()
    (root / ".mergecraft" / "config.yaml").symlink_to(target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()

    with pytest.raises(UnsafePath):
        write_pipeline_files(root, {CONFIG: "config: 1\n", WORKFLOW: "name: mergecraft\n"})

    assert hashlib.sha256(target.read_bytes()).hexdigest() == digest
    assert not (root / WORKFLOW).exists()


def test_a_leftover_sibling_temporary_does_not_block_a_save(tmp_path: Path) -> None:
    from mergecraft.friend.safe_files import write_pipeline_files

    root = _root(tmp_path)
    (root / ".mergecraft").mkdir()
    (root / ".mergecraft" / "config.yaml").write_text("config: 1\n", encoding="utf-8")
    stale = root / ".mergecraft" / ".config.yaml.friend.tmp"
    stale.write_text("stale\n", encoding="utf-8")

    write_pipeline_files(root, {CONFIG: "config: 2\n", WORKFLOW: "name: mergecraft\n"})

    assert (root / CONFIG).read_text(encoding="utf-8") == "config: 2\n"
    assert (root / WORKFLOW).is_file()


def test_a_restore_never_writes_through_a_leaf_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.friend.safe_files import PipelineWriteFailed, write_pipeline_files

    root = _root(tmp_path)
    (root / ".mergecraft").mkdir(parents=True)
    (root / ".github" / "workflows").mkdir(parents=True)
    config = root / CONFIG
    workflow = root / WORKFLOW
    config.write_text("config: 1\n", encoding="utf-8")
    workflow.write_text("name: old\n", encoding="utf-8")
    victim = tmp_path / "victim.txt"
    victim.write_text("NOT-ME\n", encoding="utf-8")
    real_replace = os.replace

    def failing_replace(
        source: str | os.PathLike[str], destination: str | os.PathLike[str]
    ) -> None:
        if Path(str(destination)).name == "mergecraft.yml":
            # Between the two renames, the leaf becomes a link out of the workspace.
            config.unlink()
            config.symlink_to(victim)
            raise OSError(28, "No space left on device", str(destination))
        real_replace(source, destination)

    monkeypatch.setattr("mergecraft.friend.safe_files.os.replace", failing_replace)

    with pytest.raises(PipelineWriteFailed):
        write_pipeline_files(root, {CONFIG: "config: 2\n", WORKFLOW: "name: new\n"})

    assert victim.read_text(encoding="utf-8") == "NOT-ME\n"
    assert not config.is_symlink()
    assert config.read_text(encoding="utf-8") == "config: 1\n"


def test_a_restore_that_fails_is_reported_and_leaves_no_temporary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.friend.safe_files import PipelineWriteFailed, write_pipeline_files

    root = _root(tmp_path)
    (root / ".mergecraft").mkdir(parents=True)
    (root / ".github" / "workflows").mkdir(parents=True)
    config = root / CONFIG
    workflow = root / WORKFLOW
    config.write_text("config: 1\n", encoding="utf-8")
    workflow.write_text("name: old\n", encoding="utf-8")
    real_replace = os.replace
    seen = {"workflow_failed": False}

    def failing_replace(
        source: str | os.PathLike[str], destination: str | os.PathLike[str]
    ) -> None:
        name = Path(str(destination)).name
        if name == "mergecraft.yml":
            seen["workflow_failed"] = True
            raise OSError(28, "No space left on device", str(destination))
        if name == "config.yaml" and seen["workflow_failed"]:
            raise OSError(28, "No space left on device", str(destination))
        real_replace(source, destination)

    monkeypatch.setattr("mergecraft.friend.safe_files.os.replace", failing_replace)

    with pytest.raises(PipelineWriteFailed) as caught:
        write_pipeline_files(root, {CONFIG: "config: 2\n", WORKFLOW: "name: new\n"})

    assert caught.value.restored is False
    assert "could not be restored" in str(caught.value)
    assert "both files are unchanged" not in str(caught.value)
    assert config.read_text(encoding="utf-8") == "config: 2\n"
    assert _temporaries(root) == []
