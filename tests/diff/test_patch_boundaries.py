"""Git, files and the saved review agree on the boundaries of a patch."""

from __future__ import annotations

import ast
import asyncio
import random
from pathlib import Path

import pytest

from mergecraft.diff import diff_lines, parse_diff
from mergecraft.mcp.checkout import _git_review_diff
from mergecraft.mcp.verdict import _looks_like_unified_diff, _scope_read_breakdown
from mergecraft.policy.review import _changed_paths
from mergecraft.utils.offline_diff import (
    git_range_diff_with_limitations,
    materialize_diff,
    read_diff_file,
)
from tests.mcp.test_checkout_textless_sections import _repo, _run
from tests.utils.test_offline_diff_filters_and_env import _init_repo, _isolate_home
from tests.utils.test_offline_diff_textless_sections import _change, _materialize

_CONTENT = (
    b'"""\rdiff --git a/.env b/.env\rnew file mode 100644\r--- /dev/null\r+++ b/.env'
    b'\r@@ -0,0 +1,3 @@\r"""\nprint(42)\n'
)
_NOTICE = "contains carriage returns inside lines: a.py"


@pytest.mark.parametrize("mode", ["default", "base", "staged", "unstaged", "range", "refs", "file"])
def test_review_shows_the_whole_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    if mode == "file":
        supplied = tmp_path / "input.diff"
        supplied.write_bytes(
            b"diff --git a/a.py b/a.py\n@@ -0,0 +1,2 @@\n+"
            + _CONTENT.replace(b"\nprint", b"\n+print")
        )
        built = materialize_diff(cwd=repo, out_dir=tmp_path / "out", diff_file=supplied)
    else:
        _change(repo, mode, _CONTENT)
        built = _materialize(repo, tmp_path / "out", mode)
    patch = built.path.read_bytes()
    assert b"+print(42)\n" in patch
    assert b'"""\\rdiff --git' in patch
    assert built.coverage_limitations == (_NOTICE,)


def test_raw_patch_preserves_git_line_endings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    rng = random.Random(4809)
    rows = [
        rng.randbytes(20).replace(b"\x1b", b"C").replace(b"\x00", b"A").replace(b"\n", b"B")
        + separator.encode()
        + b"tail\r\n"
        for separator in ("\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029")
    ]
    _change(repo, "range", b"".join(rows))
    action, unreadable = _git_review_diff(["main..feature"], cwd=str(repo))
    assert unreadable == []
    local, _ = git_range_diff_with_limitations(cwd=repo, range_spec="main..feature")
    assert parse_diff(local).files == parse_diff(action).files
    added = [line for line in diff_lines(local, keepends=True) if line.startswith("+")][1:]
    assert added == ["+" + row.decode("utf-8", "replace") for row in rows]
    patch = tmp_path / "raw.diff"
    patch.write_bytes(action.encode())
    assert read_diff_file(patch) == action


def test_windows_source_keeps_crlf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    _change(repo, "staged", b"a\r\nb\r\n")
    built = _materialize(repo, tmp_path / "out", "staged")
    assert "+a\r\n+b\r\n" in read_diff_file(built.path)
    assert built.coverage_limitations == ()


async def test_checkout_reports_rendering_changes(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path, {"a.py": _CONTENT})
    _, result, text = await _run(repo, tmp_path)
    assert '+"""\\rdiff --git' in text
    assert result["coverageLimitations"] == [_NOTICE]


async def test_raw_saved_scope_uses_git_boundaries(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path, {"a.py": _CONTENT})
    ctx, result, _ = await _run(repo, tmp_path)
    path = Path(result["diffPath"])
    raw, _ = _git_review_diff(["origin/base...HEAD"], cwd=str(repo))
    await asyncio.to_thread(path.write_bytes, raw.encode())
    assert _changed_paths(str(path)) == ["a.py", "first.py"]
    scope = _scope_read_breakdown(ctx.tool_state)
    assert scope is not None
    assert scope[0].total_lines == 3


def test_verdict_accepts_markers_only_at_line_starts() -> None:
    assert not _looks_like_unified_diff("plain\rdiff --git a/x b/x")
    assert _looks_like_unified_diff("header\ndiff --git a/x b/x")


# File I/O is spread across the CLI, checkout, verdict and evidence paths.
_PATCH_IO = {
    "utils/offline_diff": "read_diff_file materialize_diff",
    "utils/source_resolve": "materialize_resolved_diff",
    "offline_review": "build_offline_review_prompt _run_shadow_jev_review materialize _collect_local_evidence",
    "review/roster_execution": "run_file_group_reviewers",
    "review/offline_stages": "run_offline_analyze",
    "review/offline_agent": "_build_offline_run_context",
    "review/offline_result": "_emit_offline_packet",
    "policy/review": "_changed_paths",
    "policy/evidence_producers": "_diff_changed_paths",
    "cli/review_output": "dispatch_review_output",
    "mcp/review_publish": "_load_inline_anchor_index publish_github_review",
    "mcp/commit_info": "_run",
    "mcp/convergence_runtime": "prepare_inline_comment_for_publish",
    "mcp/review_threads": "_incremental_changed_lines",
    "mcp/git": "_bounded_preview _shown_whole_lines _run",
    "mcp/analyzers": "_load_diff_text _state_diff_text",
    "mcp/verification": "_run_lane _run",
    "jev/gha_advisory": "_read_diff_text",
    "mcp/checkout": "_write_incremental_diff _checkout _author_patch_identity",
    "mcp/verdict": "_scope_read_breakdown validate_review_scope_evidence reject_diff_that_does_not_match_the_pr",
    "ci/coverage": "coverage_inputs_from_context",
    "scm/artifact_provenance": "require_workflow_untouched",
    "evidence/run_packet": "_read_diff_text _read_coverage_scope",
    "evidence/coverage": "_delivered_diff",
    "utils/git_hardening": "_hardened_run_text",
    "diff/sections": "parse_diff diff_lines read_patch",
}


def test_patch_io_never_uses_universal_newlines(tmp_path: Path) -> None:
    raw = tmp_path / "raw.diff"
    raw.write_bytes(b"diff --git a/x b/x\n@@ -0,0 +1 @@\n+left\rright\r\n")
    assert diff_lines(read_diff_file(raw), keepends=True)[1:] == [
        "@@ -0,0 +1 @@\n",
        "+left\rright\r\n",
    ]

    root = Path(__file__).resolve().parents[2] / "src/mergecraft"
    violations = []
    for module, names in _PATCH_IO.items():
        path = root / f"{module}.py"
        functions = [
            node
            for node in ast.walk(ast.parse(path.read_bytes()))
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        targets = set(names.split())
        missing = targets - {fn.name for fn in functions}
        violations.extend(f"{module}: missing {name}" for name in sorted(missing))
        for fn in functions:
            if fn.name not in targets:
                continue
            for node in ast.walk(fn):
                if not isinstance(node, ast.Call):
                    continue
                call = ast.unparse(node.func)
                if call in {
                    "command.split",
                    "target.write_text",
                    "output.write_text",
                    "file_path.read_text",
                    "str(err).splitlines",
                    "(fetch_err or 'git fetch failed').splitlines",
                }:
                    continue
                if (
                    call.endswith((".read_text", ".write_text", ".splitlines"))
                    or (call.endswith(".split") and fn.name != "diff_lines")
                    or (
                        call.endswith("open") and not any(k.arg == "newline" for k in node.keywords)
                    )
                    or (
                        call == "subprocess.run"
                        and any(
                            k.arg in {"text", "encoding", "universal_newlines"}
                            for k in node.keywords
                        )
                    )
                ):
                    violations.append(f"{module}:{node.lineno} {call}")
    assert violations == []


def test_plain_patch_names_the_affected_file_only(tmp_path: Path) -> None:
    supplied = tmp_path / "input.diff"
    supplied.write_bytes(
        b"--- x.py\n+++ x.py\n@@ -1 +1 @@\n-old\n+ok\r\n"
        b"--- a.py\n+++ a.py\n@@ -1 +1 @@\n-old\n+inline\rtext\n"
    )
    built = materialize_diff(cwd=tmp_path, out_dir=tmp_path / "out", diff_file=supplied)
    assert built.coverage_limitations == (_NOTICE,)
    assert b"+inline\\rtext\n" in built.path.read_bytes()


def test_git_preview_uses_git_lines_for_its_window() -> None:
    from mergecraft.mcp.git import _bounded_preview, _shown_whole_lines

    patch = "+first\rcontinued\u2028still one\n+second\r\n"
    preview, total, clipped = _bounded_preview(patch, max_lines=2, saved_to="out")
    assert (total, clipped) == (2, False)
    assert preview == "+first\rcontinued\u2028still one\n+second"
    assert _shown_whole_lines(patch, 1) == 1
