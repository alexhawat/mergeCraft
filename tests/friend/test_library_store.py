"""The library directory: names, modes, safe reads and atomic writes (D1, D2, D4)."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest

PIPELINE: dict[str, Any] = {
    "agents": {
        "reviewer": {"role": "reviewer", "modelChain": ["anthropic/claude-sonnet"]},
        "verifier": {"role": "verifier", "modelChain": ["anthropic/claude-sonnet"]},
    },
    "models": ["anthropic/claude-sonnet"],
}


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes are not available on Windows")
def test_directory_is_0700_and_the_file_is_0600(tmp_path: Path) -> None:
    from mergecraft.friend.library import save

    library = tmp_path / "library"
    path = save("two-eyes", PIPELINE, directory=library)
    assert stat.S_IMODE(library.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_write_then_load_round_trips(tmp_path: Path) -> None:
    from mergecraft.friend.library import load, pipeline_keys, save

    path = save("two-eyes", PIPELINE, directory=tmp_path / "library")
    assert path.name == "two-eyes.yaml"
    assert load("two-eyes", directory=tmp_path / "library") == pipeline_keys(PIPELINE)


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.parametrize("name", ["../escape", "a/b", "Upper", "", "a" * 64])
def test_bad_names_are_refused(tmp_path: Path, name: str) -> None:
    from mergecraft.friend.library import LibraryError, save

    with pytest.raises(LibraryError) as caught:
        save(name, PIPELINE, directory=tmp_path / "library")
    assert caught.value.status == 400
    assert not (tmp_path / "library").exists() or not any((tmp_path / "library").glob("*"))


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_a_symlink_inside_the_directory_is_not_followed(tmp_path: Path) -> None:
    from mergecraft.friend.library import LibraryError, load

    library = tmp_path / "library"
    library.mkdir()
    outside = tmp_path / "outside.yaml"
    outside.write_text("agents: {}\n", encoding="utf-8")
    (library / "linked.yaml").symlink_to(outside)
    with pytest.raises(LibraryError):
        load("linked", directory=library)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_a_hand_edited_file_with_trust_is_refused_naming_trust(tmp_path: Path) -> None:
    from mergecraft.friend.library import LibraryError, load, save

    library = tmp_path / "library"
    path = save("two-eyes", PIPELINE, directory=library)
    text = path.read_text(encoding="utf-8")
    path.write_text(text + "trust:\n  selfReview: full\n", encoding="utf-8")
    with pytest.raises(LibraryError) as caught:
        load("two-eyes", directory=library)
    assert caught.value.status == 422
    assert caught.value.code == "not-a-pipeline"
    assert "trust" in caught.value.message


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_an_oversize_file_is_refused(tmp_path: Path) -> None:
    from mergecraft.friend.library import LibraryError, load

    library = tmp_path / "library"
    library.mkdir()
    (library / "huge.yaml").write_text(
        "# " + "x" * (256 * 1024) + "\nagents: {}\n", encoding="utf-8"
    )
    with pytest.raises(LibraryError) as caught:
        load("huge", directory=library)
    assert caught.value.status == 422


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_a_duplicate_key_file_is_refused(tmp_path: Path) -> None:
    from mergecraft.friend.library import LibraryError, load

    library = tmp_path / "library"
    library.mkdir()
    (library / "dup.yaml").write_text("agents: {}\nagents: {}\n", encoding="utf-8")
    with pytest.raises(LibraryError) as caught:
        load("dup", directory=library)
    assert caught.value.status == 422


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_list_returns_names_sorted_with_modification_times(tmp_path: Path) -> None:
    from mergecraft.friend.library import list_entries, save

    library = tmp_path / "library"
    save("zulu", PIPELINE, directory=library)
    save("alpha", PIPELINE, directory=library)
    entries = list_entries(directory=library)
    assert [entry["name"] for entry in entries] == ["alpha", "zulu"]
    assert all(entry["modified"] for entry in entries)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_delete_removes_only_that_file(tmp_path: Path) -> None:
    from mergecraft.friend.library import delete, list_entries, save

    library = tmp_path / "library"
    save("one", PIPELINE, directory=library)
    save("two", PIPELINE, directory=library)
    delete("one", directory=library)
    assert [entry["name"] for entry in list_entries(directory=library)] == ["two"]
    assert (library / "two.yaml").is_file()
