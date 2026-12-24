"""What the docs say about split review matches the settings the code reads."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from mergecraft.config.settings import RepoSettings, SplitReviewSettings

_ROOT = Path(__file__).resolve().parents[2]


def _words(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_the_unreleased_notes_state_the_mode_this_repository_uses() -> None:
    changelog = (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    unreleased = _words(changelog.split("## [Unreleased]", 1)[1].split("\n## [", 1)[0])
    config = yaml.safe_load((_ROOT / ".mergecraft" / "config.yaml").read_text(encoding="utf-8"))
    mode = RepoSettings.model_validate(config).review.split_review.mode
    stated = re.findall(r"this repository (?:remains|runs) in `(\w+)`", unreleased)
    # Released notes are history, so an empty Unreleased section states nothing.
    assert set(stated) <= {mode}


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_the_split_review_section_states_the_default_and_every_mode() -> None:
    guide = (_ROOT / "docs" / "workflows.md").read_text(encoding="utf-8")
    _, _, rest = guide.partition("### Split review (experimental)\n")
    section = rest.split("\n### ", 1)[0]
    default = SplitReviewSettings().mode
    modes = SplitReviewSettings.model_json_schema()["properties"]["mode"]["enum"]
    assert f"off by default (`{default}`)" in _words(section)
    assert re.findall(r"^\| `(\w+)` \|", section, re.MULTILINE) == modes
