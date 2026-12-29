#!/usr/bin/env python3
"""Select pytest nodes for tier-2 PR runs from changed paths (#1493)."""

from __future__ import annotations

import argparse
import html
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

if __package__:
    from .ci_import_graph import build_graph, consumers
else:
    from ci_import_graph import build_graph, consumers


def _changed_files(base_ref: str) -> list[str]:
    out = subprocess.check_output(
        ["git", "diff", "--no-renames", "--name-only", "-z", f"origin/{base_ref}...HEAD"],
    )
    return [os.fsdecode(name) for name in out.split(b"\0") if name]


# A change to these can affect any test, so it is never narrowed.
_FULL_TREE_PATHS = frozenset({"pyproject.toml", "uv.lock"})
# Always run beside a narrowed selection, so the run is never empty when every
# selected test is deselected by the unit lane's markers.
_ANCHOR = "tests/ci/test_ci_select_tests.py"


# Inputs consumed as data or loaded through scripts, not import statements.
_INDIRECT = {
    "action.yml": {"tests/action", "tests/ci"},
    "scripts/check_ruleset_drift.py": {"tests/ci"},
    "scripts/ci_tree_reuse.py": {"tests/ci"},
    "scripts/check_repo_hygiene.py": {"tests/scripts", "tests/ci"},
    "scripts/test_honesty_baseline.json": {"tests/scripts"},
    "scripts/pyright_tests_baseline.json": {"tests/scripts"},
    "evals/Makefile": {"tests/evals"},
    ".github/rulesets.policy.json": {"tests/ci"},
}


def _tests_for_path(path: str) -> set[str]:
    if path in _INDIRECT:
        return _INDIRECT[path].copy()
    if path.startswith("evals/labeled_pr_accuracy/"):
        return {"tests/evals", "tests/ci/test_split_review.py"}
    if path.startswith("src/mergecraft/analyzers/catalog/"):
        return {"tests/analyzers"}
    if path.startswith("src/mergecraft/friend/static/"):
        return {"tests/friend"}
    p = PurePosixPath(path)
    if p.parts and p.parts[0] == "tests":
        if "fixtures" in p.parts:
            return set()
        # Pytest accepts collected modules here. Fixture reports and support files
        # are inputs, so passing them as explicit nodes aborts collection.
        return {p.as_posix()} if p.match("test_*.py") or p.match("*_test.py") else set()
    if len(p.parts) >= 3 and p.parts[:2] == ("src", "mergecraft") and p.suffix == ".py":
        rel = PurePosixPath(*p.parts[2:])
        test_file = PurePosixPath("tests") / rel.parent / f"test_{rel.stem}.py"
        return {test_file.as_posix()}
    if p.parent == PurePosixPath("scripts") and p.suffix == ".py":
        return {f"tests/scripts/test_{p.stem}.py", f"tests/ci/test_{p.stem}.py"}
    if path.startswith(".github/workflows/") or path == "Makefile":
        return {"tests/ci"}
    return set()


def _report(lines: list[str], selection: str) -> None:
    report = "\n".join(["### Changed tests", *lines, f"Selected: {selection}"])
    print(report, file=sys.stderr)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as stream:
            print(report[:200000], file=stream)
    print(selection)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="main")
    parser.add_argument("--fallback", default="tests")
    args = parser.parse_args()
    lines = []
    selected: set[str] = set()
    graph = None
    full = False
    try:
        for path in _changed_files(args.base):
            label = "`" + html.escape(ascii(path)).replace("`", "&#96;") + "`"
            if path.startswith("docs/") or path in {
                "README.md",
                "evals/README.md",
                "CHANGELOG.md",
                ".github/CONTRIBUTING.md",
            }:
                lines.append(f"- {label}: documentation")
                continue
            nodes = _tests_for_path(path)
            if path.endswith(".py") and Path(path).is_file() and "fixtures" not in Path(path).parts:
                if graph is None:
                    graph = build_graph()
                nodes.update(consumers(path, graph))
            existing = sorted(n for n in nodes if Path(n).is_file() or Path(n).is_dir())
            if (
                path in _FULL_TREE_PATHS
                or not existing
                or any(not re.fullmatch(r"tests/[a-zA-Z0-9_./-]+", n) for n in existing)
            ):
                full = True
                lines.append(f"- {label}: no safe mapping, run full suite")
            else:
                selected.update(existing)
                details = ", ".join(existing[:12])
                if len(existing) > 12:
                    details += f" (+{len(existing) - 12} more)"
                lines.append(f"- {label}: {details}")
    except (OSError, SyntaxError, UnicodeError, subprocess.CalledProcessError, RecursionError):
        full = True
        lines.append("Cannot resolve changed files or imports, run full suite.")
    if selected and Path(_ANCHOR).is_file():
        selected.add(_ANCHOR)
    nodes_text = " ".join(sorted(selected))
    if full or not selected or len(nodes_text) > 64000:
        lines.append("Full suite required by an unmapped change, empty or oversized selection.")
        nodes_text = args.fallback
    _report(lines, nodes_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
