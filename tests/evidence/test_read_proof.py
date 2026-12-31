"""Credit is bounded by the actual lines shown, including mixed histories."""

from __future__ import annotations

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from mergecraft.agents.opencode_tool_parts import record_opencode_part
from mergecraft.agents.read_receipts import NativeReads
from mergecraft.evidence.diff_coverage import compute_diff_coverage
from mergecraft.evidence.trajectory import record_driver_exec, record_driver_read
from mergecraft.mcp.tool_call import record_trajectory
from mergecraft.mcp.tool_state import primary_repo_state
from tests.evidence.test_revision_read_credit import _ctx, _git, _repo


def _credit(ctx: Any) -> set[int]:
    state = ctx.tool_state
    diff = state.coverage.authoritative_diff
    report = compute_diff_coverage(
        diff, state.tool_calls, diff_path=primary_repo_state(state).diff_path
    )
    return {i for item in report.files[0].covered for i in range(item.start, item.end + 1)}


def _native(state: Any, driver: str, lines: list[str]) -> None:
    if driver == "claude":
        reads = NativeReads(state)
        reads.request("file", {"file_path": "big.py"})
        text = "\n".join(f"{n}→{line}" for n, line in enumerate(lines, 1))
        reads.finish("file", text, success=True)
    else:
        text = "\n".join(f"{n}: {line}" for n, line in enumerate(lines, 1))
        record_opencode_part(
            state,
            {
                "tool": "read",
                "state": {
                    "status": "completed",
                    "input": {"path": "big.py"},
                    "output": f"Read file big.py, lines 1-{len(lines)}\n{text}",
                },
            },
        )


@pytest.mark.parametrize("driver", ["claude", "opencode"])
@pytest.mark.parametrize("suffix", ["", "… [truncated]"])
def test_numbered_prefix_is_not_a_complete_line(tmp_path: Path, driver: str, suffix: str) -> None:
    ctx = _ctx(tmp_path, lines=2)
    repo = _repo(ctx)
    line = "a" * 2000
    (repo / "big.py").write_text("first\n" + line + "tail\n")
    _git(repo, "commit", "-qam", "long line")
    primary_repo_state(ctx.tool_state).checkout_sha = _git(repo, "rev-parse", "HEAD")
    ctx.tool_state.coverage.authoritative_diff = _git(repo, "diff", "old-tag", "HEAD") + "\n"
    _native(ctx.tool_state, driver, ["first", line + suffix])
    assert _credit(ctx) == {1}


def test_missing_text_cannot_prove_a_read(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, lines=3)
    record_driver_read(ctx.tool_state, path="big.py", span=(1, 3))
    assert _credit(ctx) == set()


def test_transient_checkout_edit_is_not_credited(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, lines=3)
    path = _repo(ctx) / "big.py"
    original = path.read_text()
    path.write_text("different\n" * 3)
    record_driver_exec(ctx.tool_state, command="cat big.py", exit_code=0, output=path.read_text())
    path.write_text(original)
    assert _credit(ctx) == set()


_COMMANDS = (
    "cat big.py",
    "head -n1 big.py",
    "head -n1 -n2 big.py",
    "sed -n '2,3p' big.py",
    "cat other.py # big.py",
    "cat big.py > /dev/null",
    "cat absent big.py",
)
_KINDS = (
    *_COMMANDS,
    "claude",
    "opencode",
    "gemini",
    "cut",
    "base",
    "head",
    "diff",
    "wrong",
    "failed",
)


def _exercise(ctx: Any, kind: str, blob: list[str]) -> set[int]:
    """The oracle uses command output and fixture lines, never the product parser."""
    state = ctx.tool_state
    lines = blob
    if kind in _COMMANDS:
        run = subprocess.run(
            ["sh", "-c", kind], cwd=_repo(ctx), capture_output=True, check=False, text=True
        )
        record_driver_exec(state, command=kind, exit_code=run.returncode, output=run.stdout)
        lines = run.stdout.splitlines() if run.returncode == 0 else []
    elif kind in {"claude", "opencode"}:
        lines = [*blob[:2], blob[2][:3]]
        _native(state, kind, lines)
    elif kind == "gemini":
        reads = NativeReads(state)
        reads.request("file", {"file_path": "big.py"})
        reads.finish("file", "", success=True, gemini=True)
        lines = []
    elif kind == "diff":
        diff = state.coverage.authoritative_diff.splitlines()
        shown = next(i for i, text in enumerate(diff, 1) if text == "+" + blob[-1])
        record_trajectory(
            ctx,
            "read_diff",
            {},
            ok=True,
            result={"output": diff[shown - 1], "shownLines": [shown, shown]},
        )
        lines = blob[-1:]
    elif kind in {"base", "head"}:
        rev = "old-tag" if kind == "base" else "HEAD"
        output = _git(_repo(ctx), "show", rev + ":big.py")
        lines = output.splitlines() if kind == "head" else []
        record_trajectory(
            ctx,
            "git",
            {"command": "show", "args": [rev + ":big.py"]},
            ok=True,
            result={"output": output},
        )
    else:
        lines = {"wrong": ["not the blob"], "cut": blob[1:3], "failed": []}[kind]
        record_trajectory(
            ctx,
            "shell",
            {"command": "cat big.py"},
            ok=kind != "failed",
            result={
                "output": "\n".join(lines),
                "shownLines": [2, 3] if kind == "cut" else [1, len(blob)],
            },
        )
    return {i for i, line in enumerate(blob, 1) if line in lines}


@settings(max_examples=18, deadline=None)
@given(count=st.integers(3, 10), kinds=st.lists(st.sampled_from(_KINDS), min_size=1, max_size=9))
@example(
    count=6,
    kinds=["base", "cat other.py # big.py", "head -n1 -n2 big.py", "cut", "failed", "wrong"],
)
@example(count=5, kinds=["claude", "opencode", "gemini", "cat big.py > /dev/null", "diff"])
@example(count=4, kinds=["cat absent big.py", "wrong", "head"])
def test_sequences_prove_only_returned_lines(count: int, kinds: list[str]) -> None:
    with TemporaryDirectory() as directory:
        ctx = _ctx(Path(directory), lines=count)
        blob = (_repo(ctx) / "big.py").read_text().splitlines()
        seen: set[int] = set()
        excess = []
        for kind in kinds:
            seen.update(_exercise(ctx, kind, blob))
            excess.extend((kind, line) for line in _credit(ctx) - seen)
        assert excess == []
        _exercise(ctx, "cat big.py", blob)
        assert _credit(ctx) == set(range(1, count + 1))


@pytest.mark.parametrize("driver", ["claude", "opencode"])
def test_full_numbered_file_is_credited(tmp_path: Path, driver: str) -> None:
    ctx = _ctx(tmp_path, lines=3)
    _native(ctx.tool_state, driver, (_repo(ctx) / "big.py").read_text().splitlines())
    assert _credit(ctx) == {1, 2, 3}


def test_diff_lines_must_match_the_stored_text(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, lines=3)
    record_trajectory(
        ctx, "read_diff", {}, ok=True, result={"output": "+different", "shownLines": [6, 6]}
    )
    assert _credit(ctx) == set()


def test_display_only_result_cannot_prove_committed_text(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, lines=3)
    _exercise(ctx, "gemini", [])
    assert _credit(ctx) == set()


def test_session_uses_the_same_credit_check_for_every_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.evidence import read_proof

    ctx = _ctx(tmp_path, lines=3)
    calls = []
    original = read_proof.verified_span

    def track(*args: Any, **kwargs: Any) -> tuple[int, int]:
        calls.append(kwargs["path"])
        return original(*args, **kwargs)

    monkeypatch.setattr(read_proof, "verified_span", track)
    blob = (_repo(ctx) / "big.py").read_text().splitlines()
    for kind in ("head", "claude", "opencode", "gemini", "cat big.py", "cut", "diff"):
        _exercise(ctx, kind, blob)
    assert calls == ["big.py"] * 6 + [primary_repo_state(ctx.tool_state).diff_path]


def test_gate_uses_the_delivered_diff_even_if_its_file_changes(tmp_path: Path) -> None:
    from mergecraft.evidence.coverage import gate_read_breakdown

    ctx = _ctx(tmp_path, lines=3)
    state = ctx.tool_state
    path = primary_repo_state(state).diff_path
    assert path is not None
    diff = Path(path).read_text()
    state.coverage.delivered_diffs[path] = diff
    _exercise(ctx, "diff", (_repo(ctx) / "big.py").read_text().splitlines())
    Path(path).write_text("")
    report = gate_read_breakdown(state)
    assert report is not None
    assert [(span.start, span.end) for span in report.files[0].covered] == [(3, 3)]


@pytest.mark.parametrize("command", ["cat -n", "nl -ba", "nl", "cat -b"])
def test_capped_numbered_shell_read_proves_the_complete_tail(tmp_path: Path, command: str) -> None:
    from mergecraft.mcp.shell import _cap_output, _shown_lines

    ctx = _ctx(tmp_path, lines=600)
    command += " big.py"
    printed = subprocess.check_output(command.split(), cwd=_repo(ctx), text=True)
    visible = _cap_output(printed, str(tmp_path))
    shown = _shown_lines(printed)
    assert shown is not None
    record_trajectory(
        ctx,
        "shell",
        {"command": command},
        ok=True,
        result={"output": visible, "shownLines": list(shown)},
    )
    # Each row has a six-column label, a tab, nine characters and a newline.
    assert _credit(ctx) == set(range(601 - 5000 // 17, 601))


@pytest.mark.parametrize("command", ["nl", "nl -bt", "cat -b", "cat --number-nonblank"])
def test_shell_labels_skip_blank_lines_without_losing_their_positions(
    tmp_path: Path, command: str
) -> None:
    ctx = _ctx(tmp_path, lines=5)
    repo = _repo(ctx)
    (repo / "big.py").write_text("one\n\n  three\n\nfive\n")
    _git(repo, "commit", "-qam", "include blank lines")
    primary_repo_state(ctx.tool_state).checkout_sha = _git(repo, "rev-parse", "HEAD")
    ctx.tool_state.coverage.authoritative_diff = _git(repo, "diff", "old-tag", "HEAD") + "\n"
    command += " big.py"
    output = subprocess.check_output(
        command.replace("--number-nonblank", "-b").split(), cwd=repo, text=True
    )
    record_driver_exec(ctx.tool_state, command=command, exit_code=0, output=output)
    assert _credit(ctx) == {1, 2, 3, 4, 5}


@pytest.mark.parametrize(
    ("source_row", "display_row", "credit"),
    [
        ("", " " * 7, {1, 2, 3}),
        ("", " " * 6 + "\t", {1, 2, 3}),
        ("", " " * 6, {1}),
        ("", " " * 6 + "\t ", {1}),
        ("", "     2\t", {1}),
        (" ", " " * 7, {1}),
        ("\t", " " * 6 + "\t", {1}),
        ("hidden", " " * 6 + "\t", {1}),
    ],
)
def test_nl_requires_exact_blank_row_and_keeps_nonempty_rows_numbered(
    tmp_path: Path, source_row: str, display_row: str, credit: set[int]
) -> None:
    ctx = _ctx(tmp_path, lines=3)
    repo = _repo(ctx)
    (repo / "big.py").write_text(f"one\n{source_row}\nthree\n")
    _git(repo, "commit", "-qam", "include blank line")
    primary_repo_state(ctx.tool_state).checkout_sha = _git(repo, "rev-parse", "HEAD")
    ctx.tool_state.coverage.authoritative_diff = _git(repo, "diff", "old-tag", "HEAD") + "\n"
    record_driver_exec(
        ctx.tool_state,
        command="nl big.py",
        exit_code=0,
        output=f"     1\tone\n{display_row}\n     2\tthree\n",
    )
    assert _credit(ctx) == credit
