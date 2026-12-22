#!/usr/bin/env python3
"""Generate the shared Agent Skills package and release-only harness packages.

Module: scripts.gen_agent_packages
Depends: argparse, hashlib, io, json, os, re, subprocess, sys, tarfile, tempfile, pathlib

Reads ``skills/harnesses.yaml`` and renders every verified harness package from
``skills/mergecraft/SKILL.md``, rewriting ``../../`` relative links to absolute
GitHub blob URLs so copied skills still resolve. Harnesses whose rendered body
is identical share one tracked package (``skills/shared/mergecraft/SKILL.md``);
harnesses whose installer needs its own path are marked ``release_only`` and
built into release assets by ``--release-assets`` instead of being tracked.
``--check`` validates them from a temporary directory, so a bad release-only
package fails before a release builds it.
``make agent-packages`` / ``agent-packages-check`` call this entry point via
``uv run python`` (requires the ``mergecraft`` package on ``PYTHONPATH``).

Exports:
    main — regenerate (default), ``--check``, or ``--release-assets`` packages.
    SOURCE_SKILL — canonical source skill path.
    HARNESS_MANIFEST — harness declaration consumed by tests and docs.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any

import yaml

from mergecraft.utils.git_ref import git_ref_exists

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_SKILL = REPO_ROOT / "skills" / "mergecraft" / "SKILL.md"
HARNESS_MANIFEST = REPO_ROOT / "skills" / "harnesses.yaml"
GITHUB_REPO = "alexhawat/mergeCraft"
_RELATIVE_LINK = re.compile(r"\(\.\./\.\./([^)]+)\)")
_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)

DEFAULT_BLOB_REF = "pre-0.0.1"
CONSUMER_RELEASE_PATH = REPO_ROOT / "docs" / "consumer-release.json"
_REF_TOKEN = "{{DOCUMENTATION_REF}}"


def _release_documentation_ref() -> str:
    """Return the release tag the consumer install pins (``v<consumer-release version>``)."""
    version = json.loads(CONSUMER_RELEASE_PATH.read_text(encoding="utf-8"))["version"]
    return f"v{version}"


DOCUMENTATION_REF = _release_documentation_ref()


def _blob_ref() -> str:
    env_ref = os.environ.get("MERGECRAFT_AGENT_PACKAGES_REF", "").strip()
    if env_ref:
        if git_ref_exists(env_ref, cwd=REPO_ROOT):
            return env_ref
        raise ValueError(
            f"documentation ref {env_ref!r} does not resolve; fetch it before generating packages"
        )
    # Package links point at the release tag the consumer install pins, so the docs
    # a skill links to match the CLI it installs. Deterministic in shallow clones;
    # a release may explicitly override it with its own ref.
    return DOCUMENTATION_REF


def _blob_url(rel_path: str, *, ref: str) -> str:
    clean = rel_path.lstrip("/")
    return f"https://github.com/{GITHUB_REPO}/blob/{ref}/{clean}"


def _rewrite_links(body: str, *, ref: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        rel = match.group(1)
        if rel.endswith("/"):
            rel = f"{rel}README.md"
        return f"({_blob_url(rel, ref=ref)})"

    return _RELATIVE_LINK.sub(_replace, body)


def _load_manifest() -> dict[str, Any]:
    raw = yaml.safe_load(HARNESS_MANIFEST.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        msg = f"expected mapping in {HARNESS_MANIFEST}"
        raise TypeError(msg)
    return raw


def _harness_rows(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    harnesses = manifest.get("harnesses") or []
    if not isinstance(harnesses, list):
        msg = "skills/harnesses.yaml harnesses: must be a list"
        raise TypeError(msg)
    rows: list[dict[str, Any]] = []
    for row in harnesses:
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            rows.append(row)
    return rows


def _harness_by_id(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["id"]: row for row in _harness_rows(manifest)}


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    match = _FRONTMATTER.match(text)
    if not match:
        msg = f"{SOURCE_SKILL}: missing YAML frontmatter"
        raise ValueError(msg)
    front_raw = match.group(1)
    body = text[match.end() :]
    parsed = yaml.safe_load(front_raw)
    if not isinstance(parsed, dict):
        msg = f"{SOURCE_SKILL}: frontmatter must be a mapping"
        raise TypeError(msg)
    return parsed, body


def _render_frontmatter(data: dict[str, Any]) -> str:
    dumped = yaml.safe_dump(data, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{dumped}\n---\n"


def _render_skill(harness_row: dict[str, Any], *, ref: str) -> str:
    source_text = SOURCE_SKILL.read_text(encoding="utf-8")
    frontmatter, body = _parse_frontmatter(source_text)
    body = _rewrite_links(body, ref=ref).replace(_REF_TOKEN, ref)

    env_vars = harness_row.get("required_environment_variables")
    if isinstance(env_vars, list):
        frontmatter = dict(frontmatter)
        frontmatter["required_environment_variables"] = [str(item) for item in env_vars]

    install_section = harness_row.get("install_section")
    if isinstance(install_section, str) and install_section.strip():
        body = install_section.replace("<ref>", ref).rstrip() + "\n" + body

    return _render_frontmatter(frontmatter) + body


def _package_paths(manifest: dict[str, Any]) -> dict[str, Path]:
    paths: dict[str, Path] = {}
    for row in _harness_rows(manifest):
        harness_id = row["id"]
        if row.get("fallback") == "agents-md":
            continue
        if not row.get("source"):
            continue
        skill_path = row.get("skill_path")
        if isinstance(skill_path, str) and skill_path.strip():
            paths[harness_id] = REPO_ROOT / skill_path
        else:
            paths[harness_id] = REPO_ROOT / "skills" / harness_id / "mergecraft" / "SKILL.md"
    return paths


def _tracked_harness_ids(manifest: dict[str, Any]) -> list[str]:
    return [
        row["id"]
        for row in _harness_rows(manifest)
        if row.get("fallback") != "agents-md" and row.get("source") and not row.get("release_only")
    ]


def _release_harness_ids(manifest: dict[str, Any]) -> list[str]:
    return [
        row["id"]
        for row in _harness_rows(manifest)
        if row.get("fallback") != "agents-md" and row.get("source") and row.get("release_only")
    ]


def render_all(*, ref: str | None = None) -> dict[str, str]:
    """Render every per-harness package body keyed by harness id."""
    manifest = _load_manifest()
    resolved_ref = ref if ref is not None else _blob_ref()
    rows_by_id = _harness_by_id(manifest)
    return {
        harness_id: _render_skill(rows_by_id[harness_id], ref=resolved_ref)
        for harness_id in _package_paths(manifest)
    }


def _tracked_outputs(manifest: dict[str, Any], rendered: dict[str, str]) -> dict[Path, str]:
    package_paths = _package_paths(manifest)
    outputs: dict[Path, str] = {}
    for harness_id in _tracked_harness_ids(manifest):
        path = package_paths[harness_id]
        body = rendered[harness_id]
        existing = outputs.get(path)
        if existing is not None and existing != body:
            msg = f"{harness_id}: rendered body differs from another harness sharing {path}"
            raise ValueError(msg)
        outputs[path] = body
    return outputs


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _update_skills_lock(
    manifest: dict[str, Any],
    rendered: dict[str, str],
) -> None:
    lock_path = REPO_ROOT / "skills-lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    skills = lock.setdefault("skills", {})
    source_hash = _sha256_text(SOURCE_SKILL.read_text(encoding="utf-8"))
    mergecraft_entry = skills.setdefault("mergecraft", {})
    if isinstance(mergecraft_entry, dict):
        mergecraft_entry["computedHash"] = source_hash

    package_paths = _package_paths(manifest)
    tracked_ids = _tracked_harness_ids(manifest)
    desired_keys = {f"mergecraft-{harness_id}" for harness_id in tracked_ids}
    for key in list(skills):
        if key.startswith("mergecraft-") and key not in desired_keys:
            del skills[key]
    for harness_id in tracked_ids:
        relative = package_paths[harness_id].relative_to(REPO_ROOT).as_posix()
        skills[f"mergecraft-{harness_id}"] = {
            "source": GITHUB_REPO,
            "sourceType": "local",
            "skillPath": relative,
            "computedHash": _sha256_text(rendered[harness_id]),
        }

    lock_path.write_text(
        json.dumps(lock, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _write(manifest: dict[str, Any], rendered: dict[str, str]) -> None:
    outputs = _tracked_outputs(manifest, rendered)
    for out_path, body in sorted(outputs.items()):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(body, encoding="utf-8")
        print(f"wrote {out_path.relative_to(REPO_ROOT)}")
    _update_skills_lock(manifest, rendered)


def _write_release_assets(
    manifest: dict[str, Any],
    rendered: dict[str, str],
    out_dir: Path,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for harness_id in _release_harness_ids(manifest):
        asset = out_dir / f"mergecraft-skill-{harness_id}.tar.gz"
        body = rendered[harness_id].encode("utf-8")
        info = tarfile.TarInfo(name="mergecraft/SKILL.md")
        info.size = len(body)
        info.mode = 0o644
        with tarfile.open(asset, "w:gz") as archive:
            archive.addfile(info, io.BytesIO(body))
        print(f"wrote {asset}")


def _validate_packages(
    package_paths: dict[str, Path],
    *,
    harness_rows: dict[str, dict[str, Any]],
) -> int:
    failures: list[str] = []
    validated: set[Path] = set()
    for harness_id, skill_path in sorted(package_paths.items()):
        if skill_path in validated:
            continue
        validated.add(skill_path)
        if harness_rows.get(harness_id, {}).get("skip_validate"):
            continue
        skill_dir = skill_path.parent
        proc = subprocess.run(
            [
                "uv",
                "tool",
                "run",
                "--from",
                "skills-ref",
                "agentskills",
                "validate",
                str(skill_dir),
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stdout + proc.stderr).strip() or f"exit {proc.returncode}"
            failures.append(f"{harness_id}: {detail}")
    if failures:
        for line in failures:
            print(line, file=sys.stderr)
        return 1
    return 0


def _validate_all_packages(
    manifest: dict[str, Any],
    rendered: dict[str, str],
) -> int:
    """Validate the tracked packages and the untracked release-only ones."""
    package_paths = _package_paths(manifest)
    paths = {harness_id: package_paths[harness_id] for harness_id in _tracked_harness_ids(manifest)}
    with tempfile.TemporaryDirectory(prefix="mergecraft-agent-packages-") as tmp:
        for harness_id in _release_harness_ids(manifest):
            # The validator requires the directory name to match the skill name.
            skill_path = Path(tmp) / harness_id / "mergecraft" / "SKILL.md"
            skill_path.parent.mkdir(parents=True)
            skill_path.write_text(rendered[harness_id], encoding="utf-8")
            paths[harness_id] = skill_path
        return _validate_packages(paths, harness_rows=_harness_by_id(manifest))


def main(argv: list[str] | None = None) -> int:
    """CLI: render tracked packages, verify them, or build release-only assets."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero when tracked packages differ from rendered output.",
    )
    parser.add_argument(
        "--skip-validate",
        action="store_true",
        help="Skip skills-ref validation (used only in tests).",
    )
    parser.add_argument(
        "--release-assets",
        default=None,
        help="Write release-only harness packages as tar.gz assets into this directory.",
    )
    args = parser.parse_args(argv)

    manifest = _load_manifest()
    ref = _blob_ref()
    rendered = render_all(ref=ref)
    if args.release_assets is not None:
        _write_release_assets(manifest, rendered, Path(args.release_assets))
        return 0

    if args.check:
        outputs = _tracked_outputs(manifest, rendered)
        drift: list[str] = []
        for out_path, expected in sorted(outputs.items()):
            if not out_path.is_file():
                drift.append(f"missing {out_path.relative_to(REPO_ROOT)}")
                continue
            actual = out_path.read_text(encoding="utf-8")
            if actual != expected:
                drift.append(f"drift {out_path.relative_to(REPO_ROOT)}")
        if drift:
            for line in drift:
                print(line, file=sys.stderr)
            return 1
        if not args.skip_validate:
            return _validate_all_packages(manifest, rendered)
        return 0

    _write(manifest, rendered)
    if not args.skip_validate:
        return _validate_all_packages(manifest, rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
