"""Compare repository-backed review inputs with an actual pull-request checkout.

The saved patch already displays embedded CR and replacement characters. It
does not say whether those characters came from invalid or original text.
Only the supplied-file case therefore compares against that stored rendering.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mergecraft.diff.hidden_text import head_pointers, pointer_limitations, textless_limitations
from mergecraft.diff.sections import diff_lines, parse_diff, read_patch
from mergecraft.utils.source_resolve import (
    ResolvedWorkspace,
    SourceResolverSpec,
    materialize_resolved_diff,
)
from tests.mcp.test_checkout_textless_sections import _PNG, _commit, _git, _run

cases: dict[str, tuple[dict[str, bytes], dict[str, bytes]]] = {
    "binary": ({"a.bin": b"\x00\xff\x00", "a.png": _PNG}, {}),
    "empty": ({"new": b""}, {"old": b""}),
    "pointer": (
        {
            "large.png": b"version https://git-lfs.github.com/spec/v1\noid sha256:"
            + b"9" * 64
            + b"\nsize 10\n"
        },
        {},
    ),
    "encodings": (
        {
            "wide.txt": "data\n".encode("utf-16"),
            "wider.txt": "data\n".encode("utf-32"),
            "latin.txt": b"caf\xe9\n",
        },
        {},
    ),
    "boundaries": (
        {
            "a.py": b"ok\rhidden\nend\r\n\x0b\x0c\x1c\x1d\x1e\xc2\x85\xe2\x80\xa8\xe2\x80\xa9\n",
            "big": b"x" * 100000 + b"\n",
        },
        {},
    ),
    "base-attr": ({"a.py": b"abc\n"}, {".gitattributes": b"*.py -diff\n"}),
    "nested-attr": ({"pkg/f.txt": b"abc\n", "pkg/.gitattributes": b"*.txt -diff\n"}, {}),
    "custom-attr": (
        {
            "script.py": b"print(1)\n",
            "lines.txt": b"two\r\nlines\r\n",
            "encoded.wide": "wide text\n".encode("utf-16"),
            "unchanged.raw": b"keep\r\n",
            "a.filtered": b"hello\n",
            "forced.data": b"text\x00line\n",
            ".gitattributes": (
                b"*.py diff=custom\n*.txt text eol=lf\n*.wide working-tree-encoding=UTF-16\n"
                b"*.raw -text\n*.filtered filter=custom\n*.data diff\n"
            ),
        },
        {},
    ),
    "utf8": ({"x.txt": "text with � already present\n".encode()}, {}),
    "head-attr": ({"a.py": b"abc\n", ".gitattributes": b"*.py binary\n"}, {}),
    "rename": (
        {"new": b"abc\n", "n2": b"hello\n" * 45 + b"new\n"},
        {"old": b"abc\n", "o2": b"hello\n" * 45},
    ),
    "mode": ({"x": b"123\n"}, {"x": b"123\n", "delete": b"x\n"}),
    "submodule": ({}, {}),
}


def _sections(text: str) -> list[tuple[str | None, str | None, str, bool, list[str]]]:
    return [
        (
            f.old_path,
            f.new_path,
            f.status,
            f.binary,
            [
                line
                for line in diff_lines(f.text, keepends=True)
                if line.startswith(("+", "-", " ", "@@"))
            ],
        )
        for f in parse_diff(text).files
    ]


@pytest.mark.parametrize("case", sorted(cases))
async def test_checkout_and_local_sources_agree(tmp_path: Path, case: str) -> None:
    head, base = cases[case]
    repo, origin, clone = tmp_path / "work", tmp_path / "origin.git", tmp_path / "clone"
    repo.mkdir()

    def init(path: Path) -> None:
        _git(path, "init", "-q", "-b", "base")
        _git(path, "config", "user.email", "test@example.invalid")
        _git(path, "config", "user.name", "Test")

    init(repo)
    if case == "submodule":
        sub = repo / "sub"
        sub.mkdir()
        init(sub)
        _commit(sub, {"f": b"one"}, "base")
    _commit(repo, {"README": b"init\n", **base}, "base")
    _git(repo, "checkout", "-qb", "feature")
    if case == "submodule":
        _commit(repo / "sub", {"f": b"two"}, "head")
    if case == "mode":
        (repo / "x").chmod(0o755)
    for name in set(base) - set(head):
        (repo / name).unlink()
    _commit(repo, head, "head")
    _git(repo, "clone", "-q", "--bare", str(repo), str(origin))
    _git(repo, "push", "-q", str(origin), "feature:refs/pull/1/head")
    _git(tmp_path, "clone", "-q", str(origin), str(clone))
    _, result, _ = await _run(clone, tmp_path)
    saved = Path(result["diffPath"])
    action = read_patch(saved)
    unavailable = set(result.get("unreviewablePaths", []))
    assert set(head_pointers(action)) <= unavailable
    gaps = unavailable - set(head_pointers(action))
    expected = (
        set(result.get("coverageLimitations", []))
        | set(textless_limitations(gaps))
        | set(pointer_limitations(action))
    )
    expected_paths = set(head) | set(base)
    if case == "submodule":
        expected_paths.add("sub")
    assert {
        path for section in parse_diff(action).files for path in section.paths
    } == expected_paths
    # A saved diff cannot recover the original bytes from these two renderings.
    rendered = {
        note
        for note in expected
        if note.startswith(
            (
                "contains carriage returns inside lines: ",
                "file not in UTF-8, some characters replaced: ",
            )
        )
    }
    observed = {}
    wanted = {}
    for mode, spec in [
        ("base", SourceResolverSpec(base="base")),
        ("refs", SourceResolverSpec(base="base", head="feature")),
        ("range", SourceResolverSpec(commit_range="base..feature")),
        ("file", SourceResolverSpec()),
        ("staged", SourceResolverSpec(staged=True)),
        ("unstaged", SourceResolverSpec(unstaged=True)),
    ]:
        if mode == "staged":
            # Compare the feature index against the original base tree.
            _git(repo, "symbolic-ref", "HEAD", "refs/heads/base")
        if mode == "unstaged":
            # Keep additions as intent-to-add so Git sees the same post-image.
            _git(repo, "read-tree", "base")
            if set(head) - set(base):
                _git(repo, "add", "-N", "--", *sorted(set(head) - set(base)))
        local = materialize_resolved_diff(
            ResolvedWorkspace(cwd=repo, git_common_dir=None, cloned=False),
            spec=spec,
            out_dir=tmp_path / mode,
            diff_file=saved if mode == "file" else None,
        )
        text = read_patch(local.path)
        observed[mode] = (_sections(text), set(local.coverage_limitations))
        limits = expected if mode != "file" else expected.difference(rendered)
        wanted[mode] = (_sections(action), limits)
    assert observed == wanted
