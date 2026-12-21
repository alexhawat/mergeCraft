"""Release hooks update real consumer copies and keep dev installs publishable."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from scripts.consumer_install_pins import (
    INSTALL_PIN,
    RELEASE_ASSET,
    RELEASE_DOCS,
    SECURITY_DOC,
    SUPPORTED_RELEASE,
    documented_release,
    pin_paths,
    plan_pin_updates,
)

from tests.ci.workflow_support import REPO_ROOT
from tests.docs.support import load_script_module
from tests.release.test_prepare_version_bump import _prepare_tree, _run_bump, _snapshot


def _assert_consumers(root: Path, expected: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert documented_release(root) == expected
    paths = pin_paths(root)
    assert paths
    for path in paths:
        text = path.read_text()
        assert set(INSTALL_PIN.findall(text)) == {expected}, path
        assert set(RELEASE_DOCS.findall(text)) == {expected}, path
    asset_mismatches = [
        (path, set(RELEASE_ASSET.findall(text)))
        for path in paths
        if (text := path.read_text())
        and (found := set(RELEASE_ASSET.findall(text)))
        and found != {expected}
    ]
    assert not asset_mismatches, f"release-asset links drifted: {asset_mismatches}"
    assert any(RELEASE_ASSET.findall(path.read_text()) for path in paths), (
        "the release surfaces must carry a release-asset link"
    )
    assert SUPPORTED_RELEASE.findall((root / SECURITY_DOC).read_text()) == [expected]
    lock = json.loads((root / "skills-lock.json").read_text())
    entries = [
        entry for entry in lock["skills"].values() if entry.get("source") == "alexhawat/mergeCraft"
    ]
    assert entries
    for entry in entries:
        assert (
            entry["computedHash"]
            == hashlib.sha256((root / entry["skillPath"]).read_bytes()).hexdigest()
        )

    assert all(path.name != "llms-full.txt" for path in paths), (
        "llms-full.txt is built at release and is not a tracked consumer pin input"
    )
    assert not (root / "llms-full.txt").exists()
    skills = load_script_module("scripts/gen_agent_packages.py")
    monkeypatch.setattr(skills, "REPO_ROOT", root)
    monkeypatch.setattr(skills, "SOURCE_SKILL", root / "skills/mergecraft/SKILL.md")
    monkeypatch.setattr(skills, "HARNESS_MANIFEST", root / "skills/harnesses.yaml")
    monkeypatch.delenv("MERGECRAFT_AGENT_PACKAGES_REF", raising=False)
    manifest = yaml.safe_load((root / "skills/harnesses.yaml").read_text(encoding="utf-8"))
    rows = {
        str(row["id"]): row
        for row in manifest.get("harnesses") or []
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    }
    packages = list(skills.render_all().items())
    assert packages
    release_only = sorted(
        harness for harness, _ in packages if rows.get(harness, {}).get("release_only")
    )
    leaked = [
        harness
        for harness in release_only
        if (root / "skills" / harness / "mergecraft/SKILL.md").exists()
    ]
    assert not leaked, f"release-only harnesses must not be tracked: {leaked}"
    tracked = [(h, g) for h, g in packages if h not in release_only]
    mismatched = [
        harness
        for harness, generated in tracked
        if (
            root
            / str(
                rows.get(harness, {}).get("skill_path") or f"skills/{harness}/mergecraft/SKILL.md"
            )
        ).read_text()
        != generated
    ]
    assert not mismatched, f"tracked packages drifted from the generator: {mismatched}"


def test_prepare_publish_dev_and_next_release_keep_consumer_versions_coherent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _prepare_tree(tmp_path)
    first = _run_bump(root, documented_release(root), "9.9.9a9")
    assert first.returncode == 0, first.stderr
    _assert_consumers(root, "9.9.9a9", monkeypatch)
    before = {path: path.read_bytes() for path in pin_paths(root)}
    shutil.copy2(REPO_ROOT / "scripts/post-release.sh", root / "scripts/post-release.sh")
    post = subprocess.run(
        ["bash", "scripts/post-release.sh", "", "9.9.9a9"], cwd=root, capture_output=True, text=True
    )
    assert post.returncode == 0, post.stderr
    assert 'version = "9.9.9a10.dev0"' in (root / "pyproject.toml").read_text()
    assert all(path.read_bytes() == content for path, content in before.items())
    assert plan_pin_updates(root, "9.9.9a10.dev0") == {}
    _assert_consumers(root, "9.9.9a9", monkeypatch)

    # The independent gate catches a version-only bump even with all old pins
    # internally consistent; the next real prepare repairs all consumer copies.
    assert plan_pin_updates(root, "9.9.9a10")
    second = _run_bump(root, "9.9.9a10.dev0", "9.9.9a10")
    assert second.returncode == 0, second.stderr
    assert plan_pin_updates(root, "9.9.9a10") == {}
    _assert_consumers(root, "9.9.9a10", monkeypatch)


@pytest.mark.parametrize(
    "damage", ["stale-pin", "missing-surface", "missing-skill-lock", "stale-security-doc"]
)
def test_consumer_input_errors_abort_before_any_version_file_changes(
    tmp_path: Path, damage: str
) -> None:
    root = _prepare_tree(tmp_path)
    path = root / "docs/mcp.md"
    if damage == "stale-pin":
        path.write_text(INSTALL_PIN.sub("mergecraft-action==0.0.1", path.read_text()))
    elif damage == "missing-surface":
        path.unlink()
    elif damage == "stale-security-doc":
        security = root / SECURITY_DOC
        security.write_text(
            SUPPORTED_RELEASE.sub("pre-release (currently `0.0.1`)", security.read_text())
        )
    else:
        (root / "skills-lock.json").write_text('{"skills": {}}\n')
    before = _snapshot(root)
    failed = _run_bump(root, documented_release(root), "9.9.9a9")
    assert failed.returncode != 0
    assert _snapshot(root) == before
