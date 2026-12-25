"""Which files instruction discovery reads, decided by rule.

Discovery reads this repository's own guidance and nothing else. The scope is a
set of rules rather than a list of exact directory names:

* a hidden directory is read only when it is ``.github``, ``.cursor`` or
  ``.windsurf``;
* a dependency, vendored, environment, build-output or specimen directory is
  skipped under every spelling of its name;
* a test tree contributes the files in its own directory only;
* a nested repository or environment is skipped whatever it is called;
* a symbolic link is read only when it ends at a file discovery would read under
  that file's own path, and a review skill's linked reference only when it ends
  inside the same skill's ``references/`` directory.

Every case builds real files under ``tmp_path`` and checks both the discovered
path list and the rendered trusted-tier bundle.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.context import instruction_discovery as discovery

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_MARKER = "SCOPED_INSTRUCTION_MARKER"
_CONTROL = "ROOT_GUIDANCE_MARKER"


def _text(rel_path: str, marker: str) -> str:
    if rel_path.endswith("SKILL.md"):
        return f"---\nname: scoped\ndescription: d\n---\n{marker}\n"
    return f"# Guidance\n\n{marker}\n"


def _write(root: Path, rel_path: str, text: str) -> None:
    path = root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _link(root: Path, rel_path: str, target: str) -> None:
    path = root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(target, path)


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _write(root, "README.md", "readme\n")
    return root


def _rels(root: Path, extra_filenames: tuple[str, ...] = ()) -> list[str]:
    return [
        path.relative_to(root).as_posix()
        for path in discovery.discover_instruction_paths(root, extra_filenames=extra_filenames)
    ]


def _bundle(root: Path, extra_filenames: tuple[str, ...] = ()) -> tuple[str, Any]:
    return discovery.assemble_review_instruction_bundle(
        repo_root=root,
        trust_tier="trusted",
        repo="acme/demo",
        commit_sha="0" * 40,
        extra_filenames=extra_filenames,
    )


_OUT_OF_SCOPE = [
    # vendored code, under every spelling
    "Vendor/pkg/AGENTS.md",
    "vendors/pkg/AGENTS.md",
    "src/pip/_vendor/pkg/AGENTS.md",
    "thirdparty/lib/CLAUDE.md",
    "3rdparty/lib/AGENTS.md",
    "ThirdParty/lib/AGENTS.md",
    "Third-Party/lib/GEMINI.md",
    "external/lib/AGENTS.md",
    "extern/lib/AGENTS.md",
    "deps/lib/AGENTS.md",
    "Pods/Lib/AGENTS.md",
    "Carthage/Checkouts/Lib/AGENTS.md",
    "Node_Modules/pkg/AGENTS.md",
    # environments and tool state
    "env/lib/AGENTS.md",
    ".env/lib/AGENTS.md",
    "virtualenv/lib/AGENTS.md",
    ".venv-3.12/lib/AGENTS.md",
    "venv312/lib/AGENTS.md",
    ".conda/pkgs/AGENTS.md",
    "__pypackages__/3.12/lib/AGENTS.md",
    ".yarn/cache/pkg/AGENTS.md",
    ".pnpm-store/v3/AGENTS.md",
    ".terraform/modules/net/AGENTS.md",
    ".gradle/caches/AGENTS.md",
    ".cargo/registry/AGENTS.md",
    ".direnv/python/AGENTS.md",
    ".pixi/envs/default/AGENTS.md",
    ".config/AGENTS.md",
    ".cache/tool/CLAUDE.md",
    # build and generator output
    "out/AGENTS.md",
    "docs/_build/html/AGENTS.md",
    "generated/AGENTS.md",
    "generated/review/SKILL.md",
    "src/generated/CLAUDE.md",
    "pkg.egg-info/AGENTS.md",
    "tmp/AGENTS.md",
    # specimens: fixtures, examples, samples, templates
    "tests/fixture/AGENTS.md",
    "tests/Fixtures/AGENTS.md",
    "test_data/AGENTS.md",
    "pkg/test-data/AGENTS.md",
    "examples/AGENTS.md",
    "examples/demo/AGENTS.md",
    "example/AGENTS.md",
    "samples/app/CLAUDE.md",
    "sample/AGENTS.md",
    "templates/project/AGENTS.md",
    "template/AGENTS.md",
    "src/ui/__snapshots__/AGENTS.md",
    "src/__mocks__/AGENTS.md",
    # below a test tree's own directory
    "test/data/AGENTS.md",
    "tests/test_data/AGENTS.md",
    "tests/resources/AGENTS.md",
    "tests/cases/a/AGENTS.md",
    "tests/golden/AGENTS.md",
    "tests/mocks/AGENTS.md",
    "tests/unit/AGENTS.md",
    "spec/support/AGENTS.md",
    "src/pkg/__tests__/data/AGENTS.md",
    "integration_tests/cases/AGENTS.md",
    "IntegrationTests/Cases/AGENTS.md",
    "tests/unit/review/SKILL.md",
    # every instruction shape, inside a skipped directory
    "Vendor/pkg/.github/copilot-instructions.md",
    "examples/demo/.windsurf/rules/style.md",
    "examples/demo/review/SKILL.md",
    "external/lib/.github/skills/rv/SKILL.md",
]

_IN_SCOPE = [
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    "services/api/AGENTS.md",
    "docs/sub/GEMINI.md",
    "packages/web/AGENTS.md",
    "lib/core/CLAUDE.md",
    "docs/review/SKILL.md",
    ".github/copilot-instructions.md",
    ".github/skills/rv/SKILL.md",
    ".cursor/rules/team.md",
    ".windsurf/rules/style.md",
    "app/.windsurf/rules/style.md",
    # a test tree's own directory
    "tests/AGENTS.md",
    "src/pkg/tests/CLAUDE.md",
    # names that only resemble a skipped role
    "environments/prod/AGENTS.md",
    "latest/AGENTS.md",
    "contest/AGENTS.md",
    "vendoring-notes/AGENTS.md",
    "exemplar/AGENTS.md",
]


@pytest.mark.parametrize("rel_path", _OUT_OF_SCOPE, ids=_OUT_OF_SCOPE)
def test_a_file_outside_the_scope_is_not_read(tmp_path: Path, rel_path: str) -> None:
    root = _repo(tmp_path)
    _write(root, "AGENTS.md", f"{_CONTROL}\n")
    _write(root, rel_path, _text(rel_path, _MARKER))

    rendered, _record = _bundle(root)

    assert _rels(root) == ["AGENTS.md"]
    assert _CONTROL in rendered
    assert _MARKER not in rendered


@pytest.mark.parametrize("rel_path", _IN_SCOPE, ids=_IN_SCOPE)
def test_a_repository_authored_file_is_read(tmp_path: Path, rel_path: str) -> None:
    root = _repo(tmp_path)
    _write(root, rel_path, _text(rel_path, _MARKER))

    rendered, _record = _bundle(root)

    assert _rels(root) == [rel_path]
    assert _MARKER in rendered


@pytest.mark.parametrize(
    "marker", [".git/HEAD", ".git", "pyvenv.cfg", "conda-meta/history"], ids=str
)
@pytest.mark.parametrize("rel_path", ["AGENTS.md", "docs/CLAUDE.md"])
def test_a_nested_repository_or_environment_is_not_read(
    tmp_path: Path, marker: str, rel_path: str
) -> None:
    """The directory name says nothing here: the marker entry decides."""
    root = _repo(tmp_path)
    _write(root, "AGENTS.md", f"{_CONTROL}\n")
    _write(root, f"lib/copy/{marker}", "gitdir: elsewhere\n")
    _write(root, f"lib/copy/{rel_path}", _text(rel_path, _MARKER))

    rendered, _record = _bundle(root)

    assert _rels(root) == ["AGENTS.md"]
    assert _MARKER not in rendered


def test_the_walk_does_not_enter_out_of_scope_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo(tmp_path)
    _write(root, "AGENTS.md", f"{_CONTROL}\n")
    _write(root, "tests/unit/deep/AGENTS.md", _text("AGENTS.md", _MARKER))
    _write(root, ".cache/tool/AGENTS.md", _text("AGENTS.md", _MARKER))
    _write(root, "lib/copy/.git/HEAD", "ref: refs/heads/main\n")
    _write(root, "lib/copy/src/AGENTS.md", _text("AGENTS.md", _MARKER))
    scanned: list[str] = []
    real_scandir = os.scandir

    def _recording_scandir(path: str = ".") -> Iterator[os.DirEntry[str]]:
        scanned.append(os.fspath(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", _recording_scandir)
    rels = _rels(root)

    entered = [path for path in scanned if "/unit" in path or "/.cache" in path or "/copy" in path]
    assert rels == ["AGENTS.md"]
    assert str(root / "tests") in scanned
    assert entered == []


# Symbolic links: a link is a second name for a file discovery reads anyway.


@pytest.mark.parametrize(
    ("link_rel", "target", "target_rel"),
    [
        ("AGENTS.md", "docs/guide.md", "docs/guide.md"),
        ("docs/AGENTS.md", "../vendor/pkg/AGENTS.md", "vendor/pkg/AGENTS.md"),
        ("docs/CLAUDE.md", "../examples/demo/CLAUDE.md", "examples/demo/CLAUDE.md"),
        ("CLAUDE.md", "tests/unit/AGENTS.md", "tests/unit/AGENTS.md"),
        ("GEMINI.md", ".claude/GEMINI.md", ".claude/GEMINI.md"),
    ],
    ids=["other-file", "vendored", "specimen", "below-test-tree", "hidden-directory"],
)
def test_a_link_to_a_file_outside_the_scope_is_not_read(
    tmp_path: Path, link_rel: str, target: str, target_rel: str
) -> None:
    root = _repo(tmp_path)
    _write(root, target_rel, _text(target_rel, _MARKER))
    _link(root, link_rel, target)

    rendered, record = _bundle(root)
    notices = " ".join(record.refusals)

    assert _rels(root) == []
    assert _MARKER not in rendered
    assert link_rel in notices
    assert str(tmp_path) not in notices


def test_a_link_into_a_nested_repository_is_not_read(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _write(root, "lib/copy/.git/HEAD", "ref: refs/heads/main\n")
    _write(root, "lib/copy/AGENTS.md", _text("AGENTS.md", _MARKER))
    _link(root, "AGENTS.md", "lib/copy/AGENTS.md")

    rendered, record = _bundle(root)

    assert _rels(root) == []
    assert _MARKER not in rendered
    assert "AGENTS.md" in " ".join(record.refusals)


def test_a_link_to_a_file_in_scope_is_read_under_both_names(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _write(root, "services/api/AGENTS.md", _text("AGENTS.md", _MARKER))
    _link(root, "docs/CLAUDE.md", "../services/api/AGENTS.md")

    rendered, record = _bundle(root)

    assert _rels(root) == ["docs/CLAUDE.md", "services/api/AGENTS.md"]
    assert rendered.count(_MARKER) == 2
    assert record.refusals == ()


def test_a_link_to_an_extra_filename_follows_the_configured_names(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _write(root, "TEAM.md", _text("TEAM.md", _MARKER))
    _link(root, "CLAUDE.md", "TEAM.md")

    configured, _record = _bundle(root, extra_filenames=("TEAM.md",))
    unconfigured, _other = _bundle(root)

    assert _rels(root, extra_filenames=("TEAM.md",)) == ["CLAUDE.md", "TEAM.md"]
    assert _MARKER in configured
    assert _rels(root) == []
    assert _MARKER not in unconfigured


def test_the_read_requires_the_file_the_link_chain_ended_at(tmp_path: Path) -> None:
    """A link re-pointed between discovery and the read is not followed."""
    root = _repo(tmp_path)
    _write(root, "AGENTS.md", "# Guidance\n\nACCEPTED_TARGET\n")
    _write(root, "docs/guide.md", _text("docs/guide.md", _MARKER))
    link = root / "CLAUDE.md"
    link.symlink_to("AGENTS.md")
    accepted = discovery._instruction_body(
        link, "CLAUDE.md", repo_root=root, resolved_rel="AGENTS.md"
    )
    link.unlink()
    link.symlink_to("docs/guide.md")

    swapped = discovery._instruction_body(
        link, "CLAUDE.md", repo_root=root, resolved_rel="AGENTS.md"
    )

    assert accepted is not None
    assert "ACCEPTED_TARGET" in accepted
    assert swapped is None


# Review-skill references.

_SKILL = ".github/skills/rv/SKILL.md"
_SKILL_TEXT = "---\nname: rv\ndescription: d\n---\nSee [guide](references/guide.md).\n"


@pytest.mark.parametrize(
    ("target", "target_rel"),
    [
        ("../notes.md", ".github/skills/rv/notes.md"),
        ("../../../../docs/guide.md", "docs/guide.md"),
        ("../../other/references/guide.md", ".github/skills/other/references/guide.md"),
    ],
    ids=["skill-directory", "elsewhere-in-the-repository", "another-skill"],
)
def test_a_linked_reference_outside_the_skills_references_is_not_inlined(
    tmp_path: Path, target: str, target_rel: str
) -> None:
    root = _repo(tmp_path)
    _write(root, _SKILL, _SKILL_TEXT)
    _write(root, target_rel, _text(target_rel, _MARKER))
    _link(root, ".github/skills/rv/references/guide.md", target)

    rendered, record = _bundle(root)

    assert _MARKER not in rendered
    assert record.references == ()
    assert "references/guide.md" in " ".join(record.refusals)


def test_a_linked_reference_inside_the_skills_references_is_inlined(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _write(root, _SKILL, _SKILL_TEXT)
    _write(root, ".github/skills/rv/references/shared/full.md", _text("full.md", _MARKER))
    _link(root, ".github/skills/rv/references/guide.md", "shared/full.md")

    rendered, record = _bundle(root)

    assert _MARKER in rendered
    assert record.references == (".github/skills/rv/references/shared/full.md",)
    assert record.refusals == ()


def test_a_reference_in_a_nested_repository_is_not_inlined(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _write(root, _SKILL, "---\nname: rv\ndescription: d\n---\nSee [g](references/sub/guide.md).\n")
    _write(root, ".github/skills/rv/references/sub/.git", "gitdir: elsewhere\n")
    _write(root, ".github/skills/rv/references/sub/guide.md", _text("guide.md", _MARKER))

    rendered, record = _bundle(root)

    assert _MARKER not in rendered
    assert record.references == ()
