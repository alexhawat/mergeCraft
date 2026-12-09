"""``scripts/sync_catalog_pins.py`` keeps the catalog's copies of locked pins in step.

``typos``, ``vulture`` and ``bandit`` take their version from ``uv.lock``. The
catalog manifests and ``docs/dev/local-analyzers.md`` carry generated copies:
``make catalog-pins`` rewrites them and ``make catalog-pins-check`` reports a
stale one. Every case here builds a synthetic tree, so a real Dependabot bump of
the lock never changes what these tests expect.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from scripts.sync_catalog_pins import (
    CATALOG_DIR,
    LOCAL_ANALYZERS_DOC,
    UV_LOCK,
    PinSyncError,
    entrypoint,
    lock_versions,
    main,
)

from scripts import sync_catalog_pins

if TYPE_CHECKING:
    from pathlib import Path

_MANIFEST = """id: {tool}
category: lint
command:
  - {tool}
default_enabled: auto
version: "{version}"
runtime: repo-native
provenance: {{}}
"""

_DOC = """# Local repo-native analyzers

| Analyzer | Catalog version | Install path |
| --- | --- | --- |
| `vulture` | `{vulture}` | `pyproject.toml` dev extra |
| `typos` | `{typos}` | same dev extra |
| `jscpd` | `4.1.0` | npm tooling |
"""


def _lock(**versions: str | tuple[str, ...]) -> str:
    blocks = ["version = 1", "revision = 3", 'requires-python = ">=3.11"', ""]
    for package, pinned in versions.items():
        for version in (pinned,) if isinstance(pinned, str) else pinned:
            blocks.extend(
                [
                    "[[package]]",
                    f'name = "{package}"',
                    f'version = "{version}"',
                    'source = { registry = "https://pypi.org/simple" }',
                    "",
                ]
            )
    return "\n".join(blocks)


_LOCK_IN_STEP: dict[str, str | tuple[str, ...]] = {
    "typos": "1.52.2",
    "vulture": "2.16",
    "bandit": "1.9.4",
}
_CATALOG_IN_STEP = {"typos": "1.52.2", "vulture": "2.16", "bandit": "1.9.4"}
_DOC_IN_STEP = {"typos": "1.52.2", "vulture": "2.16"}


def _tree(
    root: Path,
    *,
    lock: dict[str, str | tuple[str, ...]] | None = None,
    catalog: dict[str, str] | None = None,
    doc: dict[str, str] | None = None,
) -> Path:
    """Write a synthetic repo; each argument defaults to the in-step 1.52.2 / 2.16 / 1.9.4."""
    lock = _LOCK_IN_STEP if lock is None else lock
    catalog = _CATALOG_IN_STEP if catalog is None else catalog
    doc = _DOC_IN_STEP if doc is None else doc
    (root / CATALOG_DIR).mkdir(parents=True)
    (root / LOCAL_ANALYZERS_DOC).parent.mkdir(parents=True)
    (root / UV_LOCK).write_text(_lock(**lock), encoding="utf-8")
    for tool, version in catalog.items():
        (root / CATALOG_DIR / f"{tool}.yaml").write_text(
            _MANIFEST.format(tool=tool, version=version), encoding="utf-8"
        )
    (root / LOCAL_ANALYZERS_DOC).write_text(_DOC.format(**doc), encoding="utf-8")
    return root


def _snapshot(root: Path) -> dict[str, str]:
    """Every file under *root*; undecodable bytes survive so a broken input still compares."""
    return {
        str(path.relative_to(root)): path.read_bytes().decode("utf-8", "surrogateescape")
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _bumped(**overrides: str) -> dict[str, str | tuple[str, ...]]:
    """The in-step lock with *overrides* applied, as a Dependabot lock bump would."""
    return {**_LOCK_IN_STEP, **overrides}


def test_an_in_step_tree_passes_the_check_and_is_not_rewritten(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path)
    before = _snapshot(root)

    assert main(["--check", "--root", str(root)]) == 0
    assert main(["--root", str(root)]) == 0

    assert _snapshot(root) == before
    assert capsys.readouterr().err == ""


def test_a_lock_bump_is_reported_stale_and_regenerated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The #1691 shape: Dependabot moved typos in the lock and nothing else."""
    root = _tree(tmp_path, lock=_bumped(typos="1.53.0"))
    before = _snapshot(root)

    assert main(["--check", "--root", str(root)]) == 1
    err = capsys.readouterr().err
    assert f"stale {CATALOG_DIR / 'typos.yaml'}: version '1.52.2' -> '1.53.0'" in err
    assert f"stale {LOCAL_ANALYZERS_DOC}: typos '1.52.2' -> '1.53.0'" in err
    assert "make catalog-pins" in err
    assert "vulture" not in err
    assert "bandit" not in err
    assert _snapshot(root) == before, "--check must not write"

    assert main(["--root", str(root)]) == 0

    after = _snapshot(root)
    manifest_key = str(CATALOG_DIR / "typos.yaml")
    assert after[manifest_key] == before[manifest_key].replace(
        'version: "1.52.2"', 'version: "1.53.0"'
    )
    doc_key = str(LOCAL_ANALYZERS_DOC)
    assert after[doc_key] == before[doc_key].replace("`1.52.2`", "`1.53.0`")
    unchanged = {key for key in before if key not in {manifest_key, doc_key}}
    assert {key: after[key] for key in unchanged} == {key: before[key] for key in unchanged}
    assert main(["--check", "--root", str(root)]) == 0


def test_a_minor_bump_that_shares_a_prefix_is_still_stale(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """vulture 2.16 -> 2.17: the catalog copy is compared exactly, not by prefix."""
    root = _tree(tmp_path, lock=_bumped(vulture="2.17"))

    assert main(["--check", "--root", str(root)]) == 1
    err = capsys.readouterr().err
    assert f"stale {CATALOG_DIR / 'vulture.yaml'}: version '2.16' -> '2.17'" in err
    assert f"stale {LOCAL_ANALYZERS_DOC}: vulture '2.16' -> '2.17'" in err

    assert main(["--root", str(root)]) == 0
    manifest = (root / CATALOG_DIR / "vulture.yaml").read_text(encoding="utf-8")
    assert 'version: "2.17"' in manifest
    assert "| `vulture` | `2.17` |" in (root / LOCAL_ANALYZERS_DOC).read_text(encoding="utf-8")


def test_bandit_has_no_doc_row_so_only_its_manifest_moves(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, lock=_bumped(bandit="1.9.5"))
    doc_before = (root / LOCAL_ANALYZERS_DOC).read_text(encoding="utf-8")

    assert main(["--check", "--root", str(root)]) == 1
    err = capsys.readouterr().err
    assert f"stale {CATALOG_DIR / 'bandit.yaml'}: version '1.9.4' -> '1.9.5'" in err
    assert str(LOCAL_ANALYZERS_DOC) not in err

    assert main(["--root", str(root)]) == 0
    assert 'version: "1.9.5"' in (root / CATALOG_DIR / "bandit.yaml").read_text(encoding="utf-8")
    assert (root / LOCAL_ANALYZERS_DOC).read_text(encoding="utf-8") == doc_before


def test_a_package_missing_from_the_lock_fails_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, lock={"typos": "1.52.2", "vulture": "2.16"})
    before = _snapshot(root)

    assert main(["--root", str(root)]) == 2

    assert "sync_catalog_pins: uv.lock has no package 'bandit'" in capsys.readouterr().err
    assert _snapshot(root) == before


def test_a_forked_lock_resolution_has_no_single_version_to_copy() -> None:
    with pytest.raises(PinSyncError) as excinfo:
        lock_versions(_lock(typos=("1.52.2", "1.53.0")), ("typos",))

    assert str(excinfo.value) == (
        "uv.lock locks 'typos' at more than one version: ['1.52.2', '1.53.0']"
    )


def test_a_manifest_without_a_version_line_fails_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, lock=_bumped(typos="1.53.0"))
    manifest = root / CATALOG_DIR / "typos.yaml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace('version: "1.52.2"\n', ""),
        encoding="utf-8",
    )

    assert main(["--root", str(root)]) == 2

    assert (
        f"{CATALOG_DIR / 'typos.yaml'}: expected exactly one top-level `version:` line, found 0"
    ) in capsys.readouterr().err
    assert 'version: "1.53.0"' not in manifest.read_text(encoding="utf-8")


def test_a_doc_without_the_tool_row_fails_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, lock=_bumped(typos="1.53.0"))
    doc = root / LOCAL_ANALYZERS_DOC
    doc.write_text(
        "\n".join(
            line for line in doc.read_text(encoding="utf-8").splitlines() if "`typos`" not in line
        ),
        encoding="utf-8",
    )

    assert main(["--check", "--root", str(root)]) == 2

    assert f"{LOCAL_ANALYZERS_DOC}: expected one `typos` table row, found 0" in (
        capsys.readouterr().err
    )


def _break_lock_missing(root: Path) -> None:
    (root / UV_LOCK).unlink()


def _break_lock_unreadable(root: Path) -> None:
    (root / UV_LOCK).unlink()
    (root / UV_LOCK).mkdir()


def _break_lock_toml(root: Path) -> None:
    (root / UV_LOCK).write_text("garbage = [\n", encoding="utf-8")


def _break_lock_encoding(root: Path) -> None:
    (root / UV_LOCK).write_bytes(b'version = 1\nname = "\xff\xfe"\n')


def _break_manifest_missing(root: Path) -> None:
    (root / CATALOG_DIR / "vulture.yaml").unlink()


def _break_manifest_unreadable(root: Path) -> None:
    (root / CATALOG_DIR / "vulture.yaml").unlink()
    (root / CATALOG_DIR / "vulture.yaml").mkdir()


def _break_doc_missing(root: Path) -> None:
    (root / LOCAL_ANALYZERS_DOC).unlink()


_BROKEN_INPUTS = {
    "missing lock": (_break_lock_missing, f"{UV_LOCK}: cannot read"),
    "unreadable lock": (_break_lock_unreadable, f"{UV_LOCK}: cannot read"),
    "invalid TOML lock": (_break_lock_toml, f"{UV_LOCK}: invalid TOML"),
    "non-UTF-8 lock": (_break_lock_encoding, f"{UV_LOCK}: not UTF-8"),
    "missing manifest": (_break_manifest_missing, f"{CATALOG_DIR / 'vulture.yaml'}: cannot read"),
    "unreadable manifest": (
        _break_manifest_unreadable,
        f"{CATALOG_DIR / 'vulture.yaml'}: cannot read",
    ),
    "missing doc": (_break_doc_missing, f"{LOCAL_ANALYZERS_DOC}: cannot read"),
}


@pytest.mark.parametrize("mode", [["--check"], []], ids=["check", "write"])
@pytest.mark.parametrize("case", list(_BROKEN_INPUTS))
def test_a_missing_or_unreadable_input_exits_2_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str, mode: list[str]
) -> None:
    """Exit 1 means "stale" to catalog-pins.yml; a broken input must never look like that."""
    breaker, message = _BROKEN_INPUTS[case]
    root = _tree(tmp_path, lock=_bumped(typos="1.53.0"))
    breaker(root)
    before = _snapshot(root)

    assert main([*mode, "--root", str(root)]) == 2

    err = capsys.readouterr().err
    assert err.startswith(f"sync_catalog_pins: {message}"), err
    assert len(err.strip().splitlines()) == 1, err
    assert _snapshot(root) == before


def test_an_unexpected_error_never_exits_with_the_stale_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bug in the planner surfaces as a traceback and exit 3, never as exit 1 ("stale")."""

    def _boom(_root: Path) -> list[object]:
        msg = "planner bug"
        raise RuntimeError(msg)

    monkeypatch.setattr(sync_catalog_pins, "plan_updates", _boom)
    root = _tree(tmp_path)

    assert entrypoint(["--check", "--root", str(root)]) == 3

    err = capsys.readouterr().err
    assert "Traceback" in err
    assert "RuntimeError: planner bug" in err
