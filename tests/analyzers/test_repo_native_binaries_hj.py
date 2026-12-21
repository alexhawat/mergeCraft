"""Batch HJ RED — repo-native analyzer binaries #427.

Pins D8: after ``make setup``, ``find_repo_binary`` resolves ``vulture``,
``typos``, ``markdownlint``, and ``jscpd`` at their pinned versions.
``knip`` and ``tsc`` remain intentionally skipped (vendor JS / no first-party
``tsconfig``). Implementation lands in W20.

The Python tools' pin lives in ``uv.lock``, so the installed ``vulture`` and
``typos`` are checked against the lock, not against the catalog's generated
``version:`` copy: a Dependabot bump moves the lock and the installed binary
together and must pass unedited. The copy is kept in step by
``make catalog-pins`` (``scripts/sync_catalog_pins.py``), checked on ``main``
on a schedule. The npm tools have no generated copy and still match the catalog.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from scripts.sync_catalog_pins import SYNCED_PINS, UV_LOCK, lock_versions

if TYPE_CHECKING:
    from collections.abc import Callable

from mergecraft.analyzers.detect import RepoToolResolution, find_repo_binary, resolve_repo_tool
from mergecraft.analyzers.manifest import AnalyzerManifest
from mergecraft.analyzers.registry import load_catalog

_REPO_ROOT = Path(__file__).resolve().parents[2]
_LOCAL_ANALYZERS_DOC = _REPO_ROOT / "docs" / "local-analyzers.md"
_INSTALLED_TOOL_IDS = ("vulture", "typos", "markdownlint", "jscpd")
_DOCUMENTED_SKIP_IDS = ("knip", "tsc")
_ALL_HJ_TOOL_IDS = _INSTALLED_TOOL_IDS + _DOCUMENTED_SKIP_IDS
# Catalog id -> uv.lock package for the tools whose catalog version is generated.
_LOCKED_PACKAGES = {pin.manifest_id: pin.package for pin in SYNCED_PINS}


def _manifest(tool_id: str) -> AnalyzerManifest:
    by_id = {manifest.id: manifest for manifest in load_catalog()}
    assert tool_id in by_id, f"{tool_id} missing from analyzer catalog"
    return by_id[tool_id]


def _command_binary(manifest: AnalyzerManifest) -> str:
    assert manifest.command, f"{manifest.id} must declare a command"
    return manifest.command[0]


def _resolution_or_skip(manifest: AnalyzerManifest) -> RepoToolResolution:
    """Return the repo-native resolution, or skip when the binary is genuinely absent.

    These two tests assume a completed ``make setup`` (their own names say so:
    ``..._after_make_setup``), which for the npm-backed tools here (``jscpd``,
    ``markdownlint``) means an ``npm ci`` this checkout has not necessarily
    run. Skip only that case — "not installed at all" — never a resolution
    that exists but is wrong: the wrong location or a version mismatching the
    catalog must still fail, since that is exactly the regression these tests
    exist to catch (#427 — a PATH hit standing in for the pinned repo copy).
    """
    binary = _command_binary(manifest)
    resolution = find_repo_binary(_REPO_ROOT, binary)
    if resolution is None:
        pytest.skip(
            f"{binary} not installed under repo tooling (node_modules/.bin) — "
            f"run `make setup` (npm ci) to install {manifest.id} locally"
        )
    assert resolution is not None
    return resolution


def _catalog_version_matches(reported: str | None, catalog_version: str) -> bool:
    if reported is None:
        return False
    normalized = catalog_version.strip().strip('"').strip("'")
    return normalized in reported or reported.startswith(normalized)


def _reports_exact_version(reported: str | None, version: str) -> bool:
    """True when one whitespace token of ``--version`` output is exactly *version*.

    Exact, not a prefix: ``vulture 2.17`` must not satisfy a ``2.1`` pin, and
    ``typos-cli 1.53.0`` must not satisfy ``1.53``.
    """
    if reported is None:
        return False
    tokens = {token.strip("(),").removeprefix("v") for token in reported.split()}
    return version in tokens


def _locked_version(tool_id: str) -> str:
    package = _LOCKED_PACKAGES[tool_id]
    lock_text = (_REPO_ROOT / UV_LOCK).read_text(encoding="utf-8")
    return lock_versions(lock_text, (package,))[package]


def _pin_source(
    tool_id: str, manifest: AnalyzerManifest
) -> tuple[str, str, Callable[[str | None, str], bool]]:
    """Where *tool_id*'s pin lives, its value, and how an installed version must match it.

    The Python tools answer to ``uv.lock`` exactly; the npm tools to their
    hand-kept catalog ``version:`` with the historical prefix match.
    """
    if tool_id in _LOCKED_PACKAGES:
        return "uv.lock", _locked_version(tool_id), _reports_exact_version
    return "catalog", manifest.version, _catalog_version_matches


def _engine_version_for_binary(repo_root: Path, binary: str) -> str | None:
    """Return the nested npm engine version when the catalog pin tracks the library."""
    if binary != "markdownlint":
        return None
    for prefix in _repo_tooling_prefixes(repo_root):
        package_json = prefix.parent / "markdownlint" / "package.json"
        if not package_json.is_file():
            continue
        payload = json.loads(package_json.read_text(encoding="utf-8"))
        version = payload.get("version")
        return version if isinstance(version, str) else None
    return None


def _resolved_version(repo_root: Path, binary: str, manifest: AnalyzerManifest) -> str | None:
    resolution = find_repo_binary(repo_root, binary)
    if resolution is None:
        return None
    engine = _engine_version_for_binary(repo_root, binary)
    if engine is not None:
        return engine
    return resolution.version


def _repo_tooling_prefixes(repo_root: Path) -> tuple[Path, ...]:
    repo_root = repo_root.resolve()
    prefixes: list[Path] = [
        repo_root / ".venv-dev" / "bin",
        repo_root / ".venv" / "bin",
        repo_root / "venv" / "bin",
        repo_root / "node_modules" / ".bin",
        repo_root / "node_modules",
    ]
    for package_json in repo_root.glob("packages/*/package.json"):
        prefixes.append(package_json.parent / "node_modules" / ".bin")
        prefixes.append(package_json.parent / "node_modules")
    for package_json in repo_root.glob("*/package.json"):
        if package_json.parent == repo_root:
            continue
        prefixes.append(package_json.parent / "node_modules" / ".bin")
        prefixes.append(package_json.parent / "node_modules")
    return tuple(prefixes)


def _is_under_repo_tooling(repo_root: Path, tool_path: str) -> bool:
    resolved = Path(tool_path).resolve()
    for prefix in _repo_tooling_prefixes(repo_root):
        with_prefix = prefix.resolve()
        try:
            resolved.relative_to(with_prefix)
        except ValueError:
            continue
        return True
    return False


# --- #427 install contract ---------------------------------------------------


@pytest.mark.parametrize("tool_id", _INSTALLED_TOOL_IDS)
def test_find_repo_binary_resolves_after_make_setup(tool_id: str) -> None:
    """``make setup`` must leave each catalog tool resolvable from the checkout.

    Skips (rather than fails) only when the binary is genuinely not installed
    locally — see ``_resolution_or_skip``. Every assertion below still runs,
    and still fails, once a resolution exists: this test's contract (repo-local
    path, correct pin) is not weakened, only the "not installed yet" case is.
    """
    manifest = _manifest(tool_id)
    binary = _command_binary(manifest)
    resolution = _resolution_or_skip(manifest)
    path = Path(resolution.path)
    assert path.is_file()
    assert os.access(path, os.X_OK)
    assert _is_under_repo_tooling(_REPO_ROOT, resolution.path), (
        f"{binary} must resolve from .venv-dev/bin, .venv/bin, or */node_modules/.bin, not arbitrary PATH"
    )
    reported = _resolved_version(_REPO_ROOT, binary, manifest)
    source, pinned, matches = _pin_source(tool_id, manifest)
    assert matches(reported, pinned), (
        f"{binary} version {reported!r} must match {source} {pinned!r}"
    )


@pytest.mark.parametrize("tool_id", _INSTALLED_TOOL_IDS)
def test_resolve_repo_tool_succeeds_after_make_setup(tool_id: str) -> None:
    """Offline review must not skip the four installed repo-native analyzers.

    Skips only when the binary is genuinely absent (see ``_resolution_or_skip``);
    a ``resolve_repo_tool`` call that comes back with a skip reason for any
    other cause still fails below via ``assert skip is None, skip``.
    """
    manifest = _manifest(tool_id)
    binary = _command_binary(manifest)
    _resolution_or_skip(manifest)
    resolution, skip = resolve_repo_tool(
        tool_id,
        repo_root=_REPO_ROOT,
        command_binary=binary,
    )
    assert skip is None, skip
    assert resolution is not None
    assert Path(resolution.path).is_file()


@pytest.mark.xfail(reason="green after W7", strict=True)
def test_knip_and_tsc_skip_documented() -> None:
    """D8 written skip: vendor JS under ``docker/agent-clis``, no first-party ``tsconfig``."""
    assert _LOCAL_ANALYZERS_DOC.is_file(), (
        "docs/local-analyzers.md must document which repo-native tools are installed vs skipped"
    )
    text = _LOCAL_ANALYZERS_DOC.read_text(encoding="utf-8").casefold()
    for term in ("knip", "tsc", "docker/agent-clis", "tsconfig"):
        assert term.casefold() in text, f"missing {term!r} in {_LOCAL_ANALYZERS_DOC}"
    assert "vendor" in text or "vendored" in text


# --- compatibility pins (pass on baseline; guard W20 scope) ------------------


@pytest.mark.parametrize("tool_id", _ALL_HJ_TOOL_IDS)
def test_manifests_stay_repo_native_without_darwin_provenance(tool_id: str) -> None:
    """D8: do not flip ``runtime: repo-native`` or add darwin provenance."""
    manifest = _manifest(tool_id)
    assert manifest.runtime == "repo-native"
    assert manifest.provenance == {}


@pytest.mark.parametrize("tool_id", _INSTALLED_TOOL_IDS)
def test_missing_binaries_skip_with_named_reason_today(
    tool_id: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Consumer repos without the tool must still skip with the standard reason."""
    monkeypatch.setenv("PATH", "")
    manifest = _manifest(tool_id)
    binary = _command_binary(manifest)
    resolution, skip = resolve_repo_tool(
        tool_id,
        repo_root=tmp_path,
        command_binary=binary,
    )
    assert resolution is None
    assert skip is not None
    assert f"skipped {tool_id}:" in skip
    assert "not found in repo PATH or tooling" in skip


@pytest.mark.parametrize("tool_id", _DOCUMENTED_SKIP_IDS)
def test_knip_and_tsc_still_skip_when_binary_absent(tool_id: str) -> None:
    """Until W20 documents the skip, absent binaries use the repo-native miss reason."""
    manifest = _manifest(tool_id)
    binary = _command_binary(manifest)
    resolution, skip = resolve_repo_tool(
        tool_id,
        repo_root=_REPO_ROOT,
        command_binary=binary,
    )
    assert resolution is None
    assert skip is not None
    assert f"skipped {tool_id}:" in skip
    assert "not found in repo PATH or tooling" in skip


@pytest.mark.parametrize("binary", ["markdownlint", "jscpd", "tsc", "knip", "vulture", "typos"])
def test_an_ambient_path_binary_is_refused_for_repo_local_tools(
    binary: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#427 — a PATH hit is not a substitute for the repo's pinned tool.

    These six are installed *into the checkout* (``node_modules/.bin`` /
    ``.venv/bin``). Before this, ``find_repo_binary`` fell back to
    ``shutil.which``, so a system copy — Homebrew's ``markdownlint``, the GitHub
    runner's ``/usr/local/bin/tsc`` — resolved and ran against the consumer's
    code at an unpinned version of unverified provenance. The repo providing
    nothing must mean skip, not "use whatever is on PATH".
    """
    fake_bin = tmp_path / "sysbin"
    fake_bin.mkdir()
    planted = fake_bin / binary
    planted.write_text("#!/bin/sh\necho 1.0.0\n", encoding="utf-8")
    planted.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake_bin))

    # A repo root that provides no tooling of its own.
    empty_repo = tmp_path / "repo"
    empty_repo.mkdir()

    assert shutil.which(binary) == str(planted), "planted binary must be on PATH"
    assert find_repo_binary(empty_repo, binary) is None


def test_a_toolchain_binary_still_resolves_from_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rule is scoped: ``cargo`` (clippy) and ``go`` (govulncheck) have no
    repo-local install convention, so they must keep resolving from PATH or
    those analyzers would skip everywhere instead of being hardened.
    """
    fake_bin = tmp_path / "sysbin"
    fake_bin.mkdir()
    planted = fake_bin / "cargo"
    planted.write_text("#!/bin/sh\necho cargo 1.99.0\n", encoding="utf-8")
    planted.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake_bin))

    empty_repo = tmp_path / "repo"
    empty_repo.mkdir()

    resolution = find_repo_binary(empty_repo, "cargo")
    assert resolution is not None
    assert resolution.path == str(planted)


def test_catalog_versions_are_pinned_for_installed_tools() -> None:
    """W20 pins for the npm tools, whose catalog ``version:`` is hand-kept."""
    expected = {
        "markdownlint": "0.42.2",
        "jscpd": "4.1.0",
    }
    items = list(expected.items())
    assert items
    for tool_id, version in items:
        assert _manifest(tool_id).version == version


@pytest.mark.parametrize("tool_id", ["vulture", "typos"])
def test_python_tools_catalog_version_is_a_generated_copy(tool_id: str) -> None:
    """vulture and typos have a ``uv.lock`` source, so their catalog copy is generated.

    Their version is checked against the lock above, not as a literal here;
    the generator must own their ``version:`` line so the copy cannot be
    forgotten when the lock moves.
    """
    assert tool_id in _LOCKED_PACKAGES, (
        f"{tool_id} must be listed in scripts/sync_catalog_pins.py SYNCED_PINS"
    )
    assert re.fullmatch(r"\d+(\.\d+)+", _manifest(tool_id).version), (
        f"{tool_id} catalog version {_manifest(tool_id).version!r} is not an exact version"
    )


@pytest.mark.parametrize(
    ("reported", "version", "matches"),
    [
        ("typos-cli 1.53.0", "1.53.0", True),
        ("vulture 2.16", "2.16", True),
        ("vulture 2.17", "2.16", False),
        ("vulture 2.16.1", "2.16", False),
        ("typos-cli 1.53.0", "1.53", False),
        ("typos-cli 1.52.2", "1.53.0", False),
        (None, "1.53.0", False),
    ],
)
def test_installed_version_must_equal_the_lock_exactly(
    reported: str | None, version: str, matches: bool
) -> None:
    """The lock comparison is token-exact, unlike the catalog prefix match it replaced."""
    assert _reports_exact_version(reported, version) is matches


def test_knip_and_tsc_catalog_versions_document_skip_targets() -> None:
    """Skip documentation must name the catalog ids W20 leaves uninstalled."""
    assert _manifest("knip").version == "5.42.0"
    assert _manifest("tsc").version == "5.8.3"
    assert re.search(r"\d+\.\d+", _manifest("knip").version)
    assert re.search(r"\d+\.\d+", _manifest("tsc").version)
