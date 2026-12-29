"""Verify and publish a single approved evidence pair. Never merge it."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from evals.quality_report import render_quality_report
from evals.repeated_detection import summarize_campaign
from mergecraft.analyzers.redact import redact_known_secret_patterns

_REPO = "alexhawat/mergeCraft"
_REMOTE = f"https://github.com/{_REPO}.git"
_INPUT = "evals/campaigns/published"
_RESULT = "evals/results/campaigns/published"
_FIELDS = "url,baseRefName,headRefName,headRefOid,isCrossRepository,state,statusCheckRollup"


def _seal(root: Path, path: Path, data: bytes) -> None:
    # Keep interrupted writes outside both scanned evidence trees.
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        staged = Path(tmp) / "new"
        staged.write_bytes(data)
        try:
            os.link(staged, path)
        except FileExistsError:
            if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
                raise ValueError("publication receipt drift") from None


def _targets(summary: dict[str, Any]) -> dict[str, Any]:
    targets = {}
    for provider in summary["providers"]:
        counts = provider["counts"]
        n, k = counts["clean_reviews"], counts["clean_findings"]
        targets[provider["model"]] = {"findings": k, "reviews": n, "met": n > 0 and 10 * k <= n}
    return targets


def _run(cwd: Path, *args: str) -> str:
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "SYSTEMROOT") if k in os.environ}
    if args[0] in {"gh", "git"}:
        env.update(
            {
                k: os.environ[k]
                for k in ("GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK")
                if k in os.environ
            }
        )
        env["GIT_TERMINAL_PROMPT"] = "0"
    if args[:2] == ("git", "commit-tree"):
        timestamp = (cwd / ".git" / "publication-time").read_text()
        env.update(GIT_AUTHOR_DATE=timestamp, GIT_COMMITTER_DATE=timestamp)
    try:
        return subprocess.run(
            args, cwd=cwd, env=env, capture_output=True, check=True, timeout=300, text=True
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("publication command failed or outcome uncertain") from error


def _gate(stage: Path) -> None:
    _run(
        stage,
        sys.executable,
        "-I",
        "-m",
        "mergecraft",
        "eval",
        "gate",
        "--require-published-detection",
        _RESULT,
        "--published-manifest-root",
        _INPUT,
    )


def _stage(root: Path, stage: Path) -> str:
    digest = hashlib.sha256()
    credentials = [
        v
        for k, v in os.environ.items()
        if len(v) >= 8 and k.upper().endswith(("_TOKEN", "_API_KEY", "_SECRET", "_PASSWORD"))
    ]
    for folder, prefix in (("inputs", _INPUT), ("results", _RESULT)):
        source = root / folder
        if source.is_symlink() or not source.is_dir():
            raise ValueError("missing publication directory")
        for path in sorted(source.rglob("*")):
            rel = path.relative_to(source)
            if (
                folder == "inputs"
                and len(rel.parts) >= 3
                and rel.parts[0] == "cases"
                and rel.parts[2] == "repo"
            ):
                continue
            if (
                path.is_symlink()
                or not re.fullmatch(r"[a-zA-Z0-9_./-]+", rel.as_posix())
                or path.name.startswith(".")
            ):
                raise ValueError("unsafe publication path")
            if path.is_dir():
                continue
            if not path.is_file() or path.suffix not in {
                ".json",
                ".jsonl",
                ".md",
                ".patch",
                ".txt",
                ".diff",
            }:
                raise ValueError("unexpected evidence file")
            data = path.read_bytes()
            content = data.decode()
            if (
                "\0" in content
                or redact_known_secret_patterns(content) != content
                or "hitl_blind_" in content
                or any(value in content for value in credentials)
            ):
                raise ValueError("possible disclosure in sealed evidence")
            name = f"{prefix}/{rel.as_posix()}"
            dest = stage / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    if (
        not (stage / _INPUT / "manifest.json").is_file()
        or not (stage / _RESULT / "report.md").is_file()
    ):
        raise ValueError("incomplete evidence pair")
    _gate(stage)
    return digest.hexdigest()


def prepare(root: Path) -> str:
    """Recompute reports and return the exact pair digest for disclosure review."""
    inputs, results = root / "inputs", root / "results"
    if any(p.is_symlink() or not p.is_dir() for p in (inputs, results)):
        raise ValueError("missing campaign trees")
    summary = summarize_campaign(inputs / "protocol.json", results / "runs")
    report = render_quality_report(summary, json.loads((inputs / "cases.json").read_bytes()))
    _seal(root, results / "summary.json", (json.dumps(summary, indent=2) + "\n").encode())
    _seal(root, results / "report.md", report.encode())
    _seal(root, results / "quality-targets.json", json.dumps(_targets(summary), indent=2).encode())
    with tempfile.TemporaryDirectory() as tmp:
        return _stage(root, Path(tmp))


def _git(stage: Path, *args: str) -> str:
    return _run(stage, "git", *args)


def _fetch(stage: Path, branch: str) -> str:
    _git(stage, "fetch", "--no-tags", "--depth=1", _REMOTE, f"refs/heads/{branch}")
    return _git(stage, "rev-parse", "FETCH_HEAD")


def _trees(stage: Path, ref: str) -> str:
    return _git(stage, "ls-tree", "-r", ref, "--", _INPUT, _RESULT)


def _approved(root: Path, stage: Path, digest: str) -> str:
    if _stage(root, stage) != digest:
        raise ValueError("approved evidence changed")
    _git(stage, "init", "-q", "--object-format=sha1")
    _git(stage, "add", "-f", "--", _INPUT, _RESULT)
    tree = _trees(stage, _git(stage, "write-tree"))
    # Compare Git blob IDs to the approved bytes, including files with line endings.
    for row in tree.splitlines():
        meta, name = row.split("\t", 1)
        data = (stage / name).read_bytes()
        oid = hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
        if meta != f"100644 blob {oid}":
            raise ValueError("publication bytes changed in Git")
    return tree


def _request(stage: Path, branch: str) -> dict[str, Any] | None:
    rows = json.loads(
        _run(
            stage,
            "gh",
            "pr",
            "list",
            "--repo",
            _REPO,
            "--state",
            "all",
            "--head",
            branch,
            "--json",
            _FIELDS,
        )
    )
    if not rows:
        return None
    pr: dict[str, Any] = rows[0]
    if (
        len(rows) != 1
        or pr["isCrossRepository"]
        or pr["baseRefName"] != "test"
        or pr["headRefName"] != branch
        or pr["state"] not in {"OPEN", "MERGED"}
    ):
        raise ValueError("unexpected evidence PR")
    return pr


def _check_head(stage: Path, sha: str, expected: str) -> None:
    if _trees(stage, sha) != expected:
        raise ValueError("remote publication pair changed")
    parents = _git(stage, "cat-file", "-p", sha).split("\n\n", 1)[0].splitlines()
    bases = [line[7:] for line in parents if line.startswith("parent ")]
    if len(bases) != 1:
        raise ValueError("unexpected evidence history")
    _git(stage, "fetch", "--no-tags", "--depth=1", _REMOTE, bases[0])
    if _trees(stage, bases[0]) or _git(
        stage,
        "diff",
        "--name-only",
        bases[0],
        sha,
        "--",
        ".",
        f":(exclude){_INPUT}",
        f":(exclude){_RESULT}",
    ):
        raise ValueError("unexpected changes in publication")


def publish(root: Path, digest: str) -> str:
    """Reconcile the approved branch and open at most one PR into test."""
    branch = f"evidence/{digest}"
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        expected = _approved(root, stage, digest)
        pr = _request(stage, branch)
        if pr and (
            not (root / "publication-head.json").is_file()
            or json.loads((root / "publication-head.json").read_bytes())
            != [digest, pr["headRefOid"]]
        ):
            raise ValueError("unexpected evidence revision")
        if pr and pr["state"] == "MERGED":
            return str(pr["url"])
        if not _git(stage, "ls-remote", "--heads", _REMOTE, f"refs/heads/{branch}"):
            if pr:
                raise ValueError("publication head missing")
            base = _fetch(stage, "test")
            if _trees(stage, base):
                raise ValueError("publication already present on test")
            _git(stage, "read-tree", base)
            _git(stage, "add", "-f", "--", _INPUT, _RESULT)
            # Rebuild the same commit if the push was interrupted before reaching GitHub.
            clock = root / "publication-base"
            _seal(root, clock, base.encode())
            (stage / ".git" / "publication-time").write_text(f"@{int(clock.stat().st_mtime)} +0000")
            sha = _git(
                stage,
                "commit-tree",
                _git(stage, "write-tree"),
                "-p",
                base,
                "-m",
                "Publish detection evidence",
            )
            if _trees(stage, sha) != expected:
                raise ValueError("publication index changed")
            _seal(root, root / "publication-head.json", json.dumps([digest, sha]).encode())
            _git(stage, "push", _REMOTE, f"{sha}:refs/heads/{branch}")
        head = _fetch(stage, branch)
        if not (root / "publication-head.json").is_file() or json.loads(
            (root / "publication-head.json").read_bytes()
        ) != [digest, head]:
            raise ValueError("unrecognized publication branch")
        _check_head(stage, head, expected)
        if not pr:
            _seal(root, root / "publication-intent.json", json.dumps([digest, head]).encode())
            marker = root / "publication-requested"
            try:
                marker.touch(exist_ok=False)
            except FileExistsError:
                raise ValueError("unconfirmed PR creation, reconcile with GitHub") from None
            _run(
                stage,
                "gh",
                "pr",
                "create",
                "--repo",
                _REPO,
                "--base",
                "test",
                "--head",
                branch,
                "--title",
                "Publish detection evidence",
                "--body",
                f"Approved pair SHA-256 `{digest}`. Requires operator review and merge.",
            )
            pr = _request(stage, branch)
        if not pr or pr["headRefOid"] != head:
            raise ValueError("unconfirmed publication head")
        return str(pr["url"])


def monitor(root: Path, digest: str, url: str) -> str:
    """Observe CI and promotion, recording a verified handoff for 0059."""
    branch = f"evidence/{digest}"
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        expected = _approved(root, stage, digest)
        pr = _request(stage, branch)
        if (
            not pr
            or pr["url"] != url
            or json.loads((root / "publication-head.json").read_bytes())
            != [digest, pr["headRefOid"]]
        ):
            raise ValueError("missing approved PR")
        if pr["state"] == "OPEN":
            head = _fetch(stage, branch)
            if head != pr["headRefOid"]:
                raise ValueError("publication head changed")
            _check_head(stage, head, expected)
            states = [
                row.get("conclusion") or row.get("state") or "PENDING"
                for row in pr["statusCheckRollup"]
            ]
            if any(
                s not in {"SUCCESS", "SKIPPED", "NEUTRAL", "PENDING", "EXPECTED"} for s in states
            ):
                return "ci_failed"
            if "SUCCESS" not in states or any(s in {"PENDING", "EXPECTED"} for s in states):
                return "ci_pending"
            return "await_merge"
        main = _fetch(stage, "main")
        trees = _trees(stage, main)
        if not trees:
            return "await_promotion"
        if trees != expected:
            raise ValueError("promotion mismatch")
        _gate(stage)
        summary = json.loads((stage / _RESULT / "summary.json").read_bytes())
        receipt = root / "handoff.json"
        if receipt.is_symlink():
            raise ValueError("unsafe promotion receipt")
        published = main
        if receipt.exists():
            recorded = json.loads(receipt.read_bytes())
            if (
                not isinstance(recorded, dict)
                or not isinstance(recorded.get("published"), str)
                or not re.fullmatch("[0-9a-f]{40}", recorded["published"])
            ):
                raise ValueError("invalid promotion receipt")
            published = recorded["published"]
            if published != main:
                # A later unrelated commit must not replace the first verified SHA.
                _git(stage, "fetch", "--no-tags", "--depth=1", _REMOTE, published)
                if _trees(stage, published) != expected:
                    raise ValueError("recorded promotion mismatch")
        handoff = {
            "measured": summary["mergecraft_commit"],
            "published": published,
            "pr": url,
            "digest": digest,
            "report": f"{_RESULT}/report.md",
            "gate": "pass",
            "quality": _targets(summary),
        }
        _seal(root, receipt, json.dumps(handoff, sort_keys=True).encode())
        return "complete"
