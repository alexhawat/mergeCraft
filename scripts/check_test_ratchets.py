#!/usr/bin/env python3
"""Ratchet checks for test honesty, text-only tests and pyright test errors.

Default mode (run by ``make lint``): for each committed baseline (test honesty,
text-only tests, pyright tests) and for the ``# honesty: allow`` count, the head
must not exceed the base (``MERGECRAFT_TEST_TYPE_BASE``, default ``origin/main``):
the count cannot grow, no fingerprint (or pyright file entry) may be absent from
the base's file, and pyright file entries cannot rise. With no reachable base it
runs in-tree checks only and prints that it did. It also fails when the
committed text-only baseline is stale (run ``make test-honesty-prune``) or when a
new ratcheted text-only test is not baselined and has no
``# honesty: allow text-only <reason>`` on its ``def`` line.

``--pyright`` mode (``make pyright-tests-ratchet``): run ``pyright --outputjson
tests`` and fail when a file's error count is above its baseline entry, a file
absent from the baseline has errors, or the total rose. ``--pyright --prune``
writes ``scripts/pyright_tests_baseline.json`` from the current scan, lowering
entries only (it refuses to raise one or add a file).

Module: scripts.check_test_ratchets
Depends: argparse, json, os, pathlib, re, subprocess, sys, count_text_only_tests

Exports:
    main — CLI entry.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))
from count_text_only_tests import (  # noqa: E402  # import after sys.path bootstrap
    RATCHETED_CATEGORIES,
    scan_text_only,
)

REPO = Path(__file__).resolve().parents[1]
BASE_ENV = "MERGECRAFT_TEST_TYPE_BASE"
DEFAULT_BASE = "origin/main"
_ALLOW_COMMENT = re.compile(r"#\s*honesty:\s*allow", re.IGNORECASE)
_HONESTY_FILE = "scripts/test_honesty_baseline.json"
_TEXT_ONLY_FILE = "scripts/text_only_tests_baseline.json"
_PYRIGHT_FILE = "scripts/pyright_tests_baseline.json"


def _path(rel: str) -> Path:
    return REPO / rel


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )


def _resolve_base(base: str) -> str | None:
    result = _git("rev-parse", "--verify", f"{base}^{{commit}}")
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def _base_file(base: str, rel: str) -> str | None:
    result = _git("show", f"{base}:{rel}")
    if result.returncode != 0:
        return None
    return result.stdout


def _load_json_file(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} must hold a JSON object")
    return data


def _fingerprints(data: dict[str, Any], *, label: str) -> list[str]:
    entries = data.get("fingerprints")
    if not isinstance(entries, list) or not all(isinstance(item, str) for item in entries):
        raise ValueError(f"{label}: fingerprints must be a list of strings")
    return entries


def _count_field(data: dict[str, Any], keys: tuple[str, ...]) -> int | None:
    for key in keys:
        value = data.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _check_fingerprint_baseline(
    rel: str,
    *,
    count_keys: tuple[str, ...],
    base_text: str | None,
) -> list[str]:
    path = _path(rel)
    if not path.is_file():
        return [f"missing baseline file {rel}"]
    errors: list[str] = []
    try:
        head = _load_json_file(path)
        head_fps = _fingerprints(head, label=rel)
    except (OSError, ValueError) as exc:
        return [f"{rel}: invalid baseline ({exc})"]
    documented = _count_field(head, count_keys)
    if documented is not None and documented != len(head_fps):
        errors.append(
            f"{rel}: count field {documented} does not match {len(head_fps)} fingerprints"
        )
    if len(set(head_fps)) != len(head_fps):
        errors.append(f"{rel}: duplicate fingerprints in baseline")
    if base_text is None:
        return errors
    try:
        base = json.loads(base_text)
        if not isinstance(base, dict):
            raise ValueError("base baseline is not a JSON object")
        base_fps = _fingerprints(base, label=f"base {rel}")
    except (ValueError, json.JSONDecodeError) as exc:
        return [*errors, f"{rel}: invalid base baseline ({exc})"]
    if len(head_fps) > len(base_fps):
        errors.append(f"{rel}: baseline grew from {len(base_fps)} to {len(head_fps)} entries")
    new_entries = sorted(set(head_fps) - set(base_fps))
    for fingerprint in new_entries:
        errors.append(f"{rel}: fingerprint not in base: {fingerprint}")
    return errors


def _check_pyright_baseline(rel: str, *, base_text: str | None) -> list[str]:
    path = _path(rel)
    if not path.is_file():
        return [f"missing baseline file {rel}"]
    errors: list[str] = []
    try:
        head = _load_json_file(path)
        head_files_raw = head.get("files")
        head_total = head.get("total")
        if not isinstance(head_files_raw, dict) or not isinstance(head_total, int):
            raise ValueError("pyright baseline requires integer total and object files")
        head_files = {str(key): int(value) for key, value in head_files_raw.items()}
    except (OSError, ValueError, TypeError) as exc:
        return [f"{rel}: invalid baseline ({exc})"]
    if head_total != sum(head_files.values()):
        errors.append(
            f"{rel}: total {head_total} does not match sum of file entries "
            f"{sum(head_files.values())}"
        )
    if base_text is None:
        return errors
    try:
        base = json.loads(base_text)
        if not isinstance(base, dict):
            raise ValueError("base baseline is not a JSON object")
        base_files_raw = base.get("files")
        base_total = base.get("total")
        if not isinstance(base_files_raw, dict) or not isinstance(base_total, int):
            raise ValueError("base pyright baseline requires integer total and object files")
        base_files = {str(key): int(value) for key, value in base_files_raw.items()}
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        return [*errors, f"{rel}: invalid base baseline ({exc})"]
    if head_total > base_total:
        errors.append(f"{rel}: total rose from {base_total} to {head_total}")
    for file_path, count in sorted(head_files.items()):
        if file_path not in base_files:
            errors.append(f"{rel}: file entry not in base: {file_path}")
            continue
        if count > base_files[file_path]:
            errors.append(f"{rel}: {file_path} rose from {base_files[file_path]} to {count}")
    return errors


def _allow_count_base(base: str) -> int:
    result = _git(
        "grep", "-n", "-I", "-E", r"#[[:space:]]*honesty:[[:space:]]*allow", base, "--", "tests"
    )
    if result.returncode not in {0, 1}:
        return 0
    return sum(1 for line in result.stdout.splitlines() if _ALLOW_COMMENT.search(line))


def _current_test_files() -> list[Path]:
    files = _git("ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "tests")
    if files.returncode == 0:
        names = [name for name in files.stdout.split("\0") if name]
        return [_path(name) for name in names if _path(name).is_file()]
    tests_root = REPO / "tests"
    if not tests_root.is_dir():
        return []
    return sorted(
        path for path in tests_root.rglob("*") if path.is_file() and "__pycache__" not in path.parts
    )


def _allow_count_current() -> int:
    total = 0
    for path in _current_test_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        total += sum(1 for line in text.splitlines() if _ALLOW_COMMENT.search(line))
    return total


def _check_text_only_in_tree() -> list[str]:
    rel = _TEXT_ONLY_FILE
    path = _path(rel)
    if not path.is_file():
        return [f"missing baseline file {rel}"]
    try:
        baseline = _load_json_file(path)
        baseline_fps = _fingerprints(baseline, label=rel)
    except (OSError, ValueError) as exc:
        return [f"{rel}: invalid baseline ({exc})"]
    errors: list[str] = []
    documented = _count_field(baseline, ("total", "violation_count"))
    if documented is not None and documented != len(baseline_fps):
        errors.append(
            f"{rel}: count field {documented} does not match {len(baseline_fps)} fingerprints"
        )
    current = sorted(
        item.fingerprint for item in scan_text_only(REPO) if item.category in RATCHETED_CATEGORIES
    )
    baseline_set = set(baseline_fps)
    current_set = set(current)
    new = sorted(current_set - baseline_set)
    for fingerprint in new:
        errors.append(
            f"{rel}: new text-only test not baselined: {fingerprint} "
            "(cover it through its entry point, or add `# honesty: allow text-only <reason>` "
            "on the def line)"
        )
    stale = sorted(baseline_set - current_set)
    if stale:
        errors.append(
            f"{rel}: {len(stale)} stale fingerprint(s) match no current text-only test; "
            "run `make test-honesty-prune`."
        )
    return errors


def _run_base_check(base_name: str) -> int:
    errors: list[str] = []
    base = _resolve_base(base_name)
    if base is None:
        print(
            f"check_test_ratchets: base {base_name!r} is not reachable; "
            "running in-tree checks only.",
            file=sys.stderr,
        )
    else:
        errors.extend(
            _check_fingerprint_baseline(
                _HONESTY_FILE,
                count_keys=("violation_count",),
                base_text=_base_file(base, _HONESTY_FILE),
            )
        )
        errors.extend(
            _check_fingerprint_baseline(
                _TEXT_ONLY_FILE,
                count_keys=("total", "violation_count"),
                base_text=_base_file(base, _TEXT_ONLY_FILE),
            )
        )
        errors.extend(
            _check_pyright_baseline(
                _PYRIGHT_FILE,
                base_text=_base_file(base, _PYRIGHT_FILE),
            )
        )
        base_allows = _allow_count_base(base)
        current_allows = _allow_count_current()
        if current_allows > base_allows:
            errors.append(f"honesty: allow count grew from {base_allows} to {current_allows}")
    errors.extend(_check_text_only_in_tree())
    if errors:
        print("check_test_ratchets FAILED:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    if base is not None:
        print("check_test_ratchets OK")
    return 0


def _normalise_pyright_path(raw: str) -> str:
    path = Path(raw)
    if path.is_absolute():
        try:
            return path.resolve().relative_to(REPO.resolve()).as_posix()
        except ValueError:
            return path.as_posix()
    posix = path.as_posix()
    return posix.removeprefix("./")


def _run_pyright() -> tuple[int, dict[str, int] | None, str]:
    try:
        completed = subprocess.run(
            ["pyright", "--outputjson", "tests"],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return 2, None, f"cannot run pyright: {exc}"
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        detail = completed.stderr.strip() or completed.stdout.strip()
        return 2, None, f"pyright did not return JSON ({exc}): {detail[:500]}"
    diagnostics = payload.get("generalDiagnostics", [])
    if not isinstance(diagnostics, list):
        return 2, None, "pyright JSON has no generalDiagnostics list"
    counts: Counter[str] = Counter()
    for diagnostic in diagnostics:
        if not isinstance(diagnostic, dict):
            continue
        if diagnostic.get("severity") != "error":
            continue
        raw = diagnostic.get("file")
        if isinstance(raw, str) and raw:
            counts[_normalise_pyright_path(raw)] += 1
    ordered = {path: counts[path] for path in sorted(counts) if counts[path] > 0}
    return 0, ordered, ""


def _write_pyright_baseline(files: dict[str, int]) -> None:
    payload = {"total": sum(files.values()), "files": files}
    _path(_PYRIGHT_FILE).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _run_pyright_check(*, prune: bool) -> int:
    code, current, detail = _run_pyright()
    if code != 0 or current is None:
        print(f"check_test_ratchets: {detail}", file=sys.stderr)
        return code or 2
    path = _path(_PYRIGHT_FILE)
    if not path.is_file():
        if prune:
            _write_pyright_baseline(current)
            print(
                f"check_test_ratchets: wrote initial pyright baseline ({sum(current.values())} errors)"
            )
            return 0
        if current:
            print(
                f"check_test_ratchets FAILED: missing {_PYRIGHT_FILE} "
                "(run `make pyright-tests-ratchet -- --prune`)",
                file=sys.stderr,
            )
            return 1
        print("check_test_ratchets: pyright tests have no errors")
        return 0
    try:
        baseline = _load_json_file(path)
        files_raw = baseline.get("files")
        total = baseline.get("total")
        if not isinstance(files_raw, dict) or not isinstance(total, int):
            raise ValueError("pyright baseline requires integer total and object files")
        baseline_files = {str(key): int(value) for key, value in files_raw.items()}
    except (OSError, ValueError, TypeError) as exc:
        print(f"check_test_ratchets: invalid {_PYRIGHT_FILE}: {exc}", file=sys.stderr)
        return 2
    current_total = sum(current.values())
    errors: list[str] = []
    if current_total > total:
        errors.append(f"{_PYRIGHT_FILE}: total rose from {total} to {current_total}")
    for file_path, count in sorted(current.items()):
        if file_path not in baseline_files:
            errors.append(f"{_PYRIGHT_FILE}: {file_path} has {count} error(s) and no entry")
        elif count > baseline_files[file_path]:
            errors.append(
                f"{_PYRIGHT_FILE}: {file_path} rose from {baseline_files[file_path]} to {count}"
            )
    if prune:
        if errors:
            print("check_test_ratchets: refusing to raise pyright baseline:", file=sys.stderr)
            for error in errors:
                print(f"  - {error}", file=sys.stderr)
            return 1
        _write_pyright_baseline(current)
        print(f"check_test_ratchets: pruned pyright baseline: total {total} -> {current_total}")
        return 0
    if errors:
        print("check_test_ratchets FAILED:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print(f"check_test_ratchets: pyright tests ratchet OK ({current_total} baselined errors)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pyright",
        action="store_true",
        help="Run pyright tests and enforce scripts/pyright_tests_baseline.json.",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="With --pyright, lower baseline entries to the current counts (never upward).",
    )
    args = parser.parse_args(argv)
    if args.prune and not args.pyright:
        print("check_test_ratchets: --prune requires --pyright", file=sys.stderr)
        return 2
    if args.pyright:
        return _run_pyright_check(prune=args.prune)
    base_name = os.environ.get(BASE_ENV) or DEFAULT_BASE
    return _run_base_check(base_name)


if __name__ == "__main__":
    raise SystemExit(main())
