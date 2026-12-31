#!/usr/bin/env python3
"""Ratchet checks for test honesty, text-only tests and pyright test errors.

Default mode (run by ``make lint``): for each committed baseline (test honesty,
text-only tests, pyright tests) and for the ``# honesty: allow`` count (without the
``allow text-only`` comments, which exempt one test from one count), the head
must not exceed the base (``MERGECRAFT_TEST_TYPE_BASE``, default ``origin/main``):
the count cannot grow, no fingerprint (or pyright file entry) may be absent from
the base's file, and pyright file entries cannot rise. One exception: the change that
adds a rule to the honesty checker names it under ``rules`` in the honesty baseline and
records that rule's existing hits; once the base names the rule, its entries only fall
too. The number of accepted asserts in that file cannot rise either. With no reachable base it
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
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any


def _load_count_module() -> Any:
    path = Path(__file__).resolve().parent / "count_text_only_tests.py"
    spec = importlib.util.spec_from_file_location("_count_text_only_for_ratchets", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_COUNT = _load_count_module()

REPO = Path(__file__).resolve().parents[1]
BASE_ENV = "MERGECRAFT_TEST_TYPE_BASE"
DEFAULT_BASE = "origin/main"
# ``allow text-only`` is not counted: it is the documented way to keep a new text-only test.
_ALLOW_COMMENT = re.compile(r"#\s*honesty:\s*allow\s+(?!text-only\b)\S", re.IGNORECASE)
_HONESTY_FILE = "scripts/test_honesty_baseline.json"
_TEXT_ONLY_FILE = "scripts/text_only_tests_baseline.json"
_PYRIGHT_FILE = "scripts/pyright_tests_baseline.json"
# Rules the honesty checker had before its baseline named rules: their entries never grow.
_RULES_BEFORE_THE_LIST = frozenset(
    {
        "broad_raises",
        "conditional_assert",
        "except_swallow",
        "flake_marker",
        "rerun_config",
        "self_mock",
        "sleep_constant",
        "timeout_inflated",
    }
)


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


def _rules(data: dict[str, Any], *, label: str) -> set[str]:
    """Return the honesty rules recorded in ``data`` besides the ones older than the list."""
    rules = data.get("rules", [])
    if not isinstance(rules, list) or not all(isinstance(item, str) for item in rules):
        raise ValueError(f"{label}: rules must be a list of strings")
    return set(rules)


def _entry_rule(fingerprint: str) -> str:
    """Return the rule of a ``path:rule:anchor`` honesty fingerprint."""
    return fingerprint.split(":", 2)[1]


def _check_accepted_asserts(rel: str, *, head: dict[str, Any], base: dict[str, Any]) -> list[str]:
    """Return an error when the number of accepted asserts rose, or left the file."""
    if "accepted_asserts" not in base:
        return []
    recorded, allowed = head.get("accepted_asserts"), base["accepted_asserts"]
    if not isinstance(recorded, int) or not isinstance(allowed, int):
        return [f"{rel}: accepted_asserts must be an integer"]
    if recorded > allowed:
        return [f"{rel}: accepted asserts rose from {allowed} to {recorded}"]
    return []


def _validate_fingerprint_baseline(
    data: dict[str, Any], *, label: str, count_key: str
) -> tuple[list[str], list[str]]:
    """Validate fingerprint baseline shape; return ``(fingerprints, errors)``."""
    errors: list[str] = []
    try:
        fingerprints = _fingerprints(data, label=label)
    except ValueError as exc:
        return [], [f"{label}: invalid baseline ({exc})"]
    documented = data.get(count_key)
    if not isinstance(documented, int) or isinstance(documented, bool):
        errors.append(f"{label}: missing integer {count_key}")
    elif documented != len(fingerprints):
        errors.append(
            f"{label}: {count_key} {documented} does not match {len(fingerprints)} fingerprints"
        )
    if len(set(fingerprints)) != len(fingerprints):
        errors.append(f"{label}: duplicate fingerprints in baseline")
    return fingerprints, errors


def _check_fingerprint_baseline(
    rel: str,
    *,
    count_key: str,
    base_text: str | None,
) -> list[str]:
    path = _path(rel)
    if not path.is_file():
        return [f"missing baseline file {rel}"]
    try:
        head = _load_json_file(path)
    except (OSError, ValueError) as exc:
        return [f"{rel}: invalid baseline ({exc})"]
    head_fps, errors = _validate_fingerprint_baseline(head, label=rel, count_key=count_key)
    if base_text is None:
        return errors
    try:
        base = json.loads(base_text)
        if not isinstance(base, dict):
            raise ValueError("base baseline is not a JSON object")
        base_fps = _fingerprints(base, label=f"base {rel}")
        head_rules, base_rules = _rules(head, label=rel), _rules(base, label=f"base {rel}")
    except (ValueError, json.JSONDecodeError) as exc:
        return [*errors, f"{rel}: invalid base baseline ({exc})"]
    # Only the honesty baseline names rules; its fingerprints are ``path:rule:anchor``.
    new_rules = head_rules - base_rules - _RULES_BEFORE_THE_LIST if rel == _HONESTY_FILE else set()
    # A name invented by the candidate baseline cannot authorize its own entries.
    if rel == _HONESTY_FILE:
        permitted = {"ineffective_check", "unchecked_collection"}
        for rule in sorted(new_rules - permitted):
            errors.append(f"{rel}: unregistered new rule: {rule}")
        new_rules &= permitted
    head_fps = [fp for fp in head_fps if not new_rules or _entry_rule(fp) not in new_rules]
    for rule in sorted(base_rules - head_rules):
        errors.append(f"{rel}: rule no longer recorded: {rule}")
    errors.extend(_check_accepted_asserts(rel, head=head, base=base))
    if len(head_fps) > len(base_fps):
        errors.append(f"{rel}: baseline grew from {len(base_fps)} to {len(head_fps)} entries")
    new_entries = sorted(set(head_fps) - set(base_fps))
    for fingerprint in new_entries:
        errors.append(f"{rel}: fingerprint not in base: {fingerprint}")
    return errors


def _validate_pyright_baseline(
    data: dict[str, Any], *, label: str
) -> tuple[int, dict[str, int], list[str]]:
    """Validate ``{total, files}`` shape; return ``(total, files, errors)``."""
    errors: list[str] = []
    try:
        files_raw = data.get("files")
        total = data.get("total")
        if not isinstance(files_raw, dict) or not isinstance(total, int) or isinstance(total, bool):
            raise ValueError("pyright baseline requires integer total and object files")
        files = {str(key): int(value) for key, value in files_raw.items()}
    except (ValueError, TypeError) as exc:
        return 0, {}, [f"{label}: invalid baseline ({exc})"]
    if total != sum(files.values()):
        errors.append(
            f"{label}: total {total} does not match sum of file entries {sum(files.values())}"
        )
    return total, files, errors


def _check_pyright_baseline(rel: str, *, base_text: str | None) -> list[str]:
    path = _path(rel)
    if not path.is_file():
        return [f"missing baseline file {rel}"]
    try:
        head = _load_json_file(path)
    except (OSError, ValueError) as exc:
        return [f"{rel}: invalid baseline ({exc})"]
    head_total, head_files, errors = _validate_pyright_baseline(head, label=rel)
    if base_text is None:
        return errors
    try:
        base = json.loads(base_text)
        if not isinstance(base, dict):
            raise ValueError("base baseline is not a JSON object")
        base_total, base_files, _base_errors = _validate_pyright_baseline(base, label=f"base {rel}")
    except (ValueError, json.JSONDecodeError) as exc:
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
        "grep",
        "-n",
        "-i",
        "-I",
        "-E",
        r"#[[:space:]]*honesty:[[:space:]]*allow",
        base,
        "--",
        "tests",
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
    except (OSError, ValueError) as exc:
        return [f"{rel}: invalid baseline ({exc})"]
    baseline_fps, errors = _validate_fingerprint_baseline(baseline, label=rel, count_key="total")
    current = sorted(
        item.fingerprint
        for item in _COUNT.scan_text_only(REPO)
        if item.category in _COUNT.RATCHETED_CATEGORIES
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


def _fail(errors: list[str]) -> int:
    """Print ratchet failures and return the failure exit code."""
    print("check_test_ratchets FAILED:", file=sys.stderr)
    for error in errors:
        print(f"  - {error}", file=sys.stderr)
    return 1


def _run_base_check(base_name: str) -> int:
    errors: list[str] = []
    base = _resolve_base(base_name)
    if base is None:
        print(
            f"check_test_ratchets: base {base_name!r} is not reachable; "
            "running in-tree checks only.",
            file=sys.stderr,
        )
        errors.extend(
            _check_fingerprint_baseline(_HONESTY_FILE, count_key="violation_count", base_text=None)
        )
        errors.extend(
            _check_fingerprint_baseline(_TEXT_ONLY_FILE, count_key="total", base_text=None)
        )
        errors.extend(_check_pyright_baseline(_PYRIGHT_FILE, base_text=None))
    else:
        errors.extend(
            _check_fingerprint_baseline(
                _HONESTY_FILE,
                count_key="violation_count",
                base_text=_base_file(base, _HONESTY_FILE),
            )
        )
        errors.extend(
            _check_fingerprint_baseline(
                _TEXT_ONLY_FILE,
                count_key="total",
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
            errors.append(
                f"honesty: allow count grew from {base_allows} to {current_allows}; "
                "fix the test, or remove another allow comment"
            )
    errors.extend(_check_text_only_in_tree())
    if errors:
        return _fail(errors)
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
                "(run `make pyright-tests-ratchet PYRIGHT_TESTS_RATCHET_ARGS=--prune`)",
                file=sys.stderr,
            )
            return 1
        print("check_test_ratchets: pyright tests have no errors")
        return 0
    try:
        baseline = _load_json_file(path)
    except (OSError, ValueError) as exc:
        print(f"check_test_ratchets: invalid {_PYRIGHT_FILE}: {exc}", file=sys.stderr)
        return 2
    total, baseline_files, baseline_errors = _validate_pyright_baseline(
        baseline, label=_PYRIGHT_FILE
    )
    if baseline_errors:
        print(
            f"check_test_ratchets: invalid {_PYRIGHT_FILE}: {baseline_errors[0]}", file=sys.stderr
        )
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
        return _fail(errors)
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
