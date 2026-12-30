"""The checkout's review diff carries the text of every readable change.

Git leaves a changed file's lines out of a diff when it treats the file as binary,
by its content or by an attribute in the reviewed tree. These tests run the real
checkout against a real repository and read the result at the approval gate.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from tests.mcp.test_checkout_degraded_diff import (
    _checkout,
    _ctx_for,
    _fail_merge_base_diff,
    _git,
    _StubGitHub,
)

from mergecraft.evidence.coverage import coverage_section_for_state, state_fresh_approval_gap
from mergecraft.evidence.trajectory import record_tool_call
from mergecraft.mcp.tool_state import primary_repo_state

_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfe\x00"


def _repo(
    tmp_path: Path,
    head: dict[str, bytes],
    *,
    base: dict[str, bytes] | None = None,
    removed: str | None = None,
    gitlink: str | None = None,
) -> tuple[Path, str]:
    """Return a clone whose pull request 1 adds *head* on top of *base*, and its first commit."""
    origin, work, clone = tmp_path / "origin.git", tmp_path / "work", tmp_path / "clone"
    work.mkdir()
    _git(work, "init", "-q", "-b", "base")
    _git(work, "config", "user.email", "test@example.invalid")
    _git(work, "config", "user.name", "Test")
    _commit(work, {"README.md": b"base\n", **(base or {})}, "base")
    if gitlink is not None:
        (work / gitlink).mkdir()
        _git(work, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},{gitlink}")
        _git(work, "commit", "-q", "-m", "submodule")
    _git(work, "checkout", "-q", "-b", "feature")
    _commit(work, {"first.py": b"first = 1\n"}, "first")
    first = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=work, text=True).strip()
    if removed is not None:
        (work / removed).unlink()
    _commit(work, head, "feature")
    if gitlink is not None:
        _git(work, "update-index", "--cacheinfo", f"160000,{'2' * 40},{gitlink}")
        _git(work, "commit", "-q", "-m", "bump")
    _git(work, "clone", "-q", "--bare", str(work), str(origin))
    _git(work, "push", "-q", str(origin), "feature:refs/pull/1/head")
    _git(tmp_path, "clone", "-q", str(origin), str(clone))
    return clone, first


def _commit(work: Path, files: dict[str, bytes], message: str) -> None:
    for name, content in files.items():
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", message)


def _text(path: str | None) -> str:
    assert path is not None
    return Path(path).read_text(encoding="utf-8")


async def _run(repo: Path, tmp_path: Path) -> tuple[Any, dict[str, Any], str]:
    ctx = _ctx_for(repo, _StubGitHub(), tmp_path)
    is_error, result = await _checkout(ctx)
    assert is_error is False, result
    assert isinstance(result, dict)
    return ctx, result, _text(result["diffPath"])


def _read(ctx: Any, command: str) -> None:
    path = Path(primary_repo_state(ctx.tool_state).dir) / command.removeprefix("cat ")
    record_tool_call(
        ctx.tool_state,
        tool="shell",
        arguments={"command": command},
        ok=True,
        output=path.read_text(encoding="utf-8"),
    )


@pytest.mark.parametrize("rule", ["*.py -diff", "*.py binary"])
@pytest.mark.parametrize("where", ["head", "base"])
async def test_an_attribute_cannot_remove_code_from_the_review(
    tmp_path: Path, rule: str, where: str
) -> None:
    attributes = {".gitattributes": f"{rule}\n".encode()}
    code = {"src/app.py": b"first = 1\nsecond = 2\n"}
    head = {**attributes, **code} if where == "head" else code
    repo, _ = _repo(tmp_path, head, base=attributes if where == "base" else None)

    ctx, result, diff = await _run(repo, tmp_path)

    assert "+second = 2\n" in diff
    assert "Binary files" not in diff
    assert "unreviewablePaths" not in result
    # Reading everything except the once-hidden file must not reach an approval.
    for path in ("first.py", ".gitattributes"):
        _read(ctx, f"cat {path}")
    gap = state_fresh_approval_gap(ctx.tool_state)
    assert gap is not None
    assert "src/app.py" in gap
    _read(ctx, f"cat {result['diffPath']}")
    assert state_fresh_approval_gap(ctx.tool_state) is None


async def test_a_renamed_file_keeps_its_rename_and_its_lines(tmp_path: Path) -> None:
    body = "".join(f"line_{n} = {n}\n" for n in range(40))
    repo, _ = _repo(
        tmp_path,
        {"new.py": f"{body}added = 1\n".encode()},
        base={".gitattributes": b"*.py -diff\n", "old.py": body.encode()},
        removed="old.py",
    )

    _, _, diff = await _run(repo, tmp_path)

    assert "rename from old.py\nrename to new.py\n" in diff
    assert "+added = 1\n" in diff


async def test_source_that_cannot_be_shown_is_unreviewable(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path, {"run.sh": b"echo one\n# \x00\xff\necho two\n", "logo.png": _PNG})

    ctx, result, diff = await _run(repo, tmp_path)

    assert result["unreviewablePaths"] == ["run.sh"]
    assert "Binary files /dev/null and b/logo.png differ" in diff
    _read(ctx, f"cat {result['diffPath']}")
    gap = state_fresh_approval_gap(ctx.tool_state)
    assert gap is not None
    assert "run.sh" in gap


# Text that a tool reads, then bytes that nobody can.
_MIXED = b"run = 1\n__END__\n" + bytes(range(256)) * 8


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("Gemfile", _MIXED),
        ("config.ru", _MIXED),
        ("lib/x.erb", _MIXED),
        ("x.phtml", _MIXED),
        ("x.psm1", _MIXED),
        ("x.rake", _MIXED),
        ("x.inc", _MIXED),
        ("x.mk", _MIXED),
        ("x.cmake", _MIXED),
        ("CMakeLists.txt", _MIXED),
        ("x.jsp", _MIXED),
        ("deploy", _MIXED),
        ("module.psm1", ("run = 1\n" * 9).encode("utf-16")),
        ("page.cshtml", ("run = 1\n" * 9).encode("utf-16")),
    ],
)
async def test_a_file_without_readable_text_is_unreviewable_whatever_its_name(
    tmp_path: Path, name: str, content: bytes
) -> None:
    repo, _ = _repo(tmp_path, {name: content, "logo.png": _PNG})

    ctx, result, _ = await _run(repo, tmp_path)

    assert result.get("unreviewablePaths") == [name]
    _read(ctx, f"cat {result['diffPath']}")
    gap = state_fresh_approval_gap(ctx.tool_state)
    assert gap is not None
    assert name in gap


async def test_text_under_an_opaque_name_is_unreviewable(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path, {"logo.png": b"import os\n" * 50 + b"# \x00\xff\n"})

    _, result, _ = await _run(repo, tmp_path)

    assert result.get("unreviewablePaths") == ["logo.png"]


@pytest.mark.parametrize("name", ["tool", "Gemfile", "app.py", "data.bin"])
async def test_a_large_file_pointer_is_unreviewable_whatever_its_name(
    tmp_path: Path, name: str
) -> None:
    pointer = f"version https://hawser.github.com/spec/v1\noid sha256:{'a' * 64}\nsize 9\n"
    repo, _ = _repo(tmp_path, {name: pointer.encode()}, base={name: b"run = 1\n"})

    ctx, result, _ = await _run(repo, tmp_path)

    assert result.get("unreviewablePaths") == [name]
    _read(ctx, f"cat {result['diffPath']}")
    assert state_fresh_approval_gap(ctx.tool_state) is not None


async def test_marked_source_with_invalid_bytes_is_unreviewable(tmp_path: Path) -> None:
    """Without a NUL only the attribute hides it, and its bytes still can't be shown."""
    repo, _ = _repo(
        tmp_path, {".gitattributes": b"*.py binary\n", "app.py": b"one = 1\n# \xff\ntwo = 2\n"}
    )

    ctx, result, diff = await _run(repo, tmp_path)

    assert result["unreviewablePaths"] == ["app.py"]
    assert "\ufffd" not in diff
    _read(ctx, f"cat {result['diffPath']}")
    gap = state_fresh_approval_gap(ctx.tool_state)
    assert gap is not None
    assert "app.py" in gap


async def test_a_nul_in_readable_source_is_shown_as_a_symbol(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path, {"run.sh": b"echo one\n# \x00\necho two\n"})

    _, result, diff = await _run(repo, tmp_path)

    assert "+# \u2400\n+echo two\n" in diff
    assert "\x00" not in diff
    assert "unreviewablePaths" not in result


async def test_an_image_changes_nothing_for_the_reviewer(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path, {".gitattributes": b"*.png binary\n", "logo.png": _PNG})

    ctx, result, diff = await _run(repo, tmp_path)

    assert "Binary files /dev/null and b/logo.png differ" in diff
    assert "unreviewablePaths" not in result
    _read(ctx, f"cat {result['diffPath']}")
    section = coverage_section_for_state(ctx.tool_state)
    assert section is not None
    assert section.complete is True


async def test_gitmodules_cannot_leave_a_submodule_change_out(tmp_path: Path) -> None:
    modules = b'[submodule "lib"]\n\tpath = lib\n\turl = ./lib\n\tignore = all\n'
    repo, _ = _repo(tmp_path, {"app.py": b"x = 1\n"}, base={".gitmodules": modules}, gitlink="lib")

    _, _, diff = await _run(repo, tmp_path)

    assert f"-Subproject commit {'1' * 40}\n+Subproject commit {'2' * 40}\n" in diff


async def test_the_incremental_diff_shows_the_same_lines(tmp_path: Path) -> None:
    from mergecraft.mcp.checkout import _write_incremental_diff

    repo, first = _repo(tmp_path, {".gitattributes": b"*.py -diff\n", "app.py": b"second = 2\n"})
    ctx, _, _ = await _run(repo, tmp_path)

    incremental = _write_incremental_diff(
        cwd=primary_repo_state(ctx.tool_state).dir,
        temp=str(tmp_path),
        pull_number=1,
        prior_sha=first,
        git_token="",
    )

    assert incremental.status == "ok"
    assert "+second = 2\n" in _text(incremental.path)


async def test_the_files_api_fallback_names_source_sent_without_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.mcp.checkout import _EMPTY_BLOB_SHA

    repo, _ = _repo(tmp_path, {"app.py": b"second = 2\n"})
    _fail_merge_base_diff(monkeypatch)
    counts = {"additions": 0, "deletions": 0, "status": "added"}
    files = [
        {"filename": "app.py", "sha": "a" * 40, **counts},
        {"filename": "pkg/__init__.py", "sha": _EMPTY_BLOB_SHA, **counts},
        {"filename": "logo.png", "sha": "c" * 40, **counts},
    ]

    is_error, result = await _checkout(_ctx_for(repo, _StubGitHub(pages={1: files}), tmp_path))

    assert is_error is False, result
    assert isinstance(result, dict)
    assert result["unreviewablePaths"] == ["app.py"]


async def test_the_files_api_fallback_names_every_file_sent_without_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.mcp.checkout import _EMPTY_BLOB_SHA

    repo, _ = _repo(tmp_path, {"app.py": b"second = 2\n"})
    _fail_merge_base_diff(monkeypatch)
    counts = {"additions": 0, "deletions": 0}
    files = [
        {"filename": "Gemfile", "sha": "a" * 40, "status": "added", **counts},
        {"filename": "deploy", "sha": "b" * 40, "status": "modified", **counts},
        {"filename": "empty", "sha": _EMPTY_BLOB_SHA, "status": "added", **counts},
        {"filename": "logo.png", "sha": "c" * 40, "status": "added", **counts},
        {"filename": "libx.so.1", "sha": "d" * 40, "status": "added", **counts},
        {"filename": "gone", "sha": "e" * 40, "status": "removed", **counts},
    ]

    is_error, result = await _checkout(_ctx_for(repo, _StubGitHub(pages={1: files}), tmp_path))

    assert is_error is False, result
    assert isinstance(result, dict)
    assert result.get("unreviewablePaths") == ["Gemfile", "deploy"]


async def test_opaque_files_listed_separately_from_coverage(tmp_path: Path) -> None:
    code = [
        "so",
        "dll",
        "dylib",
        "exe",
        "o",
        "a",
        "pyc",
        "pyd",
        "class",
        "jar",
        "whl",
        "wasm",
        "gz",
        "so.1.2",
        "ZIP",
    ]
    names = [f"lib.{ext}" for ext in code] + ["a.py.png", "bun.lockb"]
    repo, _ = _repo(
        tmp_path,
        {**dict.fromkeys(names, _PNG), "text.png": b"readable\n"},
        base={"lib.so": _PNG + b"x", "old.png": _PNG + b"deleted"},
        removed="old.png",
    )
    ctx, result, _ = await _run(repo, tmp_path)
    assert "unreviewablePaths" not in result
    _read(ctx, f"cat {result['diffPath']}")
    assert state_fresh_approval_gap(ctx.tool_state) is None
    expected = [
        f"`{path}` ({len(_PNG)} bytes{', can carry code' if path.startswith('lib.') else ''})"
        for path in sorted(names)
    ]
    assert result.get("opaqueFiles") == expected
    assert ctx.tool_state.coverage.opaque_files == expected


def test_opaque_notice_reaches_record_step_summary_and_cli() -> None:
    from mergecraft.cli.review_output import review_text
    from mergecraft.evidence.build import build_packet
    from mergecraft.findings.record_render import render_deterministic_review_block
    from mergecraft.review.offline_result import OfflineReviewResult
    from mergecraft.utils.step_summary import render_step_summary

    packet = build_packet(
        change_id="a/b#1",
        agent_id="claude",
        agent_version="1.0",
        model="model",
        files_changed=["x.exe"],
        findings=[],
        deterministic_checks=[],
    )
    notes = ["`x.exe` (21 bytes, can carry code)"]
    expected = "### Not readable as text, not reviewed\n\n- " + notes[0]
    body = render_deterministic_review_block(packet=packet, opaque_files=notes)
    assert expected in body
    assert body.index("### Pre-merge checks") < body.index("**Trust tier:**") < body.index(expected)
    assert expected in render_step_summary(
        packet=packet, outcome_label="success", opaque_files=notes
    )
    assert expected in review_text(OfflineReviewResult(success=True, opaque_files=notes))


def test_unstaged_opaque_notice_uses_worktree_size_only_for_local_sources(tmp_path: Path) -> None:
    from mergecraft.diff.hidden_text import opaque_files

    patch = "diff --git a/lib.so b/lib.so\nBinary files a/lib.so and b/lib.so differ\n"
    (tmp_path / "lib.so").write_bytes(_PNG)
    assert opaque_files(patch, root=tmp_path, worktree=True) == [
        f"`lib.so` ({len(_PNG)} bytes, can carry code)"
    ]
    assert opaque_files(patch, root=None, worktree=True) == [
        "`lib.so` (size unavailable, can carry code)"
    ]
