"""Which mentions keep a tracked markdown file from being an orphan."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.ci.workflow_support import REPO_ROOT
from tests.docs.support import load_script_module

_RED = pytest.mark.xfail(reason="green after W5", strict=True)


def _module() -> Any:
    return load_script_module(REPO_ROOT / "scripts" / "check_repo_hygiene.py")


def _orphans(files: dict[str, str]) -> list[str]:
    found: list[str] = _module().find_orphans(sorted(files), files)
    return found


@pytest.mark.parametrize(
    "listing",
    [
        pytest.param("CHANGELOG.md", marks=_RED),
        pytest.param("llms.txt", marks=_RED),
        pytest.param("llms-full.txt", marks=_RED),
        "docs/README.md",
        "docs/manifest.yaml",
    ],
)
def test_a_changelog_or_an_index_is_not_a_reader(listing: str) -> None:
    files = {
        "README.md": f"See {listing}.\n",
        listing: "docs/lonely.md\n",
        "docs/lonely.md": "# Lonely\n",
    }
    assert _orphans(files) == ["docs/lonely.md"]


@_RED
def test_a_shared_file_name_does_not_count_as_a_mention() -> None:
    files = {
        "README.md": "Read docs/install.md, or install.md for short.\n",
        "docs/install.md": "# Install\n",
        "docs/extra/install.md": "# Another\n",
    }
    assert _orphans(files) == ["docs/extra/install.md"]


@_RED
def test_a_longer_file_name_does_not_count_as_a_mention() -> None:
    files = {
        "README.md": "Read docs/live-cost.md.\n",
        "docs/live-cost.md": "# Live cost\n",
        "docs/cost.md": "# Cost\n",
    }
    assert _orphans(files) == ["docs/cost.md"]


@_RED
def test_documents_that_only_name_each_other_are_orphans() -> None:
    files = {
        "README.md": "# Project\n",
        "docs/a.md": "See docs/b.md.\n",
        "docs/b.md": "See docs/a.md.\n",
    }
    assert _orphans(files) == ["docs/a.md", "docs/b.md"]


@_RED
def test_a_nested_readme_nobody_names_is_not_a_reader() -> None:
    files = {
        "README.md": "# Project\n",
        "docs/extra/README.md": "See docs/extra/guide.md.\n",
        "docs/extra/guide.md": "# Guide\n",
    }
    assert _orphans(files) == ["docs/extra/guide.md"]


@_RED
def test_a_test_is_a_reader_of_its_own_fixtures_only() -> None:
    files = {
        "README.md": "# Project\n",
        "tests/test_x.py": '"docs/page.md", "sample.md"\n',
        "tests/fixtures/sample.md": "# Fixture\n",
        "docs/page.md": "# Page\n",
    }
    assert _orphans(files) == ["docs/page.md"]


@pytest.mark.parametrize(
    "readers",
    [
        {"README.md": "[page](docs/guide/page.md)\n"},
        {"README.md": "[page](./docs/guide/page.md#section)\n"},
        {"README.md": "https://github.com/o/r/blob/main/docs/guide/page.md\n"},
        {"src/loader.py": 'PAGE = "docs/guide/page.md"\n'},
        {"README.md": "docs/hub.md", "docs/hub.md": "[page](guide/page.md)\n"},
        {"README.md": "docs/guide/hub.md", "docs/guide/hub.md": "[page](page.md)\n"},
        {"SECURITY.md": "docs/hub.md", "docs/hub.md": "[page](guide/../guide/page.md)\n"},
    ],
    ids=["path", "dotted", "url", "loader", "relative", "sibling", "parent"],
)
def test_a_reachable_reader_that_names_the_path_is_enough(readers: dict[str, str]) -> None:
    # A second ``page.md`` keeps the bare file name from being unique.
    files = {**readers, "docs/guide/page.md": "# Page\n", "tests/fixtures/page.md": "# Other\n"}
    assert "docs/guide/page.md" not in _orphans(files)


def test_a_unique_file_name_is_a_mention() -> None:
    files = {"src/loader.py": 'ROOT / "prompts" / "tone.md"\n', "prompts/tone.md": "# Tone\n"}
    assert _orphans(files) == []


@pytest.mark.parametrize(
    "reason",
    ["", pytest.param("used", marks=_RED), pytest.param("   loaded by it     ", marks=_RED)],
)
def test_an_exemption_needs_a_real_reason(tmp_path: Path, reason: str) -> None:
    module = _module()
    errors = module.validate_exemptions((module.Exemption("docs/x.md", reason),), tmp_path)
    assert len(errors) == 1
    assert "reason" in errors[0]


def test_every_committed_exemption_is_valid() -> None:
    module = _module()
    assert module.validate_exemptions(module.EXEMPTIONS, REPO_ROOT) == []
