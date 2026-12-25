"""RS1.7 — CLI review context wiring (RS2, F11/D19)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from mergecraft.modes import Mode
from mergecraft.review.offline_agent import _resolve_offline_instructions
from tests.context.review_skill_support import (
    INSTRUCTION_BUNDLE_BYTE_CAP,
    init_repo_with_skill,
    render_prompt,
    resolve_offline_instructions,
    review_section,
)
from tests.context.support import REPO_INSTRUCTIONS_HEADER, section_text

if TYPE_CHECKING:
    from mergecraft.types import AgentId


def test_cli_review_renders_the_review_skills_section(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_repo_with_skill(repo, body="CLI review skill body.\n")
    resolved = resolve_offline_instructions(repo)
    assert "REVIEW SKILLS" in resolved.full
    assert "CLI review skill body." in review_section(resolved.full)
    assert REPO_INSTRUCTIONS_HEADER not in resolved.full


def test_cli_review_populates_review_skill_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_repo_with_skill(repo, body="CLI review skill body.\n")
    resolved = resolve_offline_instructions(repo)
    review_skills = list(resolved.extra.get("review_skills") or [])
    assert review_skills == [".github/skills/code-review/SKILL.md"]


def test_cli_review_resolves_skill_references(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    marker = "CLI_RESOLVED_REFERENCE"
    init_repo_with_skill(
        repo,
        body="See [checks](references/checks.md).\n",
        references={"checks.md": f"# Checks\n\n{marker}\n"},
    )
    resolved = resolve_offline_instructions(repo)
    assert marker in review_section(resolved.full)


def test_untrusted_cli_source_fences_the_discovered_skill(tmp_path: Path) -> None:
    """D19 control — wiring ``repo_root`` must not bypass the untrusted fence."""
    repo = tmp_path / "repo"
    marker = "UNTRUSTED_CLI_SKILL"
    init_repo_with_skill(repo, body=f"{marker}\n")
    resolved = resolve_offline_instructions(repo, wired=True, trust_tier="untrusted")
    assert marker not in review_section(resolved.full)
    assert any(marker in block for block in _fenced_blocks(resolved.full))


def test_cli_review_respects_the_bundle_cap(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    (repo / "AGENTS.md").write_text("Z" * 200_000 + "\n", encoding="utf-8")
    init_repo_with_skill(repo, body="Small CLI review skill.\n")
    # instruction_bundle_byte_cap applies to the review-context bundle only,
    # not the full assembled prompt (system, procedure, learnings, etc.).
    bundle = render_prompt(repo, byte_cap=INSTRUCTION_BUNDLE_BYTE_CAP)
    assert len(bundle.encode("utf-8")) <= INSTRUCTION_BUNDLE_BYTE_CAP


def test_cli_review_honors_instruction_extra_filenames(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    marker = "TEAM_INSTRUCTION_MARKER"
    config_dir = repo / ".mergecraft"
    config_dir.mkdir(parents=True)
    (config_dir / "config.yaml").write_text(
        "review:\n  instructionExtraFilenames:\n    - TEAM.md\n",
        encoding="utf-8",
    )
    (repo / "TEAM.md").write_text(f"{marker}\n", encoding="utf-8")
    init_repo_with_skill(repo, body="CLI review skill body.\n")
    resolved = resolve_offline_instructions(repo)
    repo_section = section_text(resolved.full, REPO_INSTRUCTIONS_HEADER)
    assert marker in repo_section


@pytest.mark.parametrize("retry", [False, True], ids=["primary", "retry"])
def test_both_call_sites_are_wired(tmp_path: Path, retry: bool) -> None:
    repo = tmp_path / "repo"
    init_repo_with_skill(repo, body=f"Offline call site retry={retry}\n")
    resolved = resolve_offline_instructions(repo, retry=retry)
    assert "REVIEW SKILLS" in resolved.full
    assert resolved.extra.get("review_skills")


@pytest.mark.parametrize("agent_id", ["codex", "opencode", "claude"])
def test_a_local_review_is_not_told_to_read_changes_at_a_commit(
    tmp_path: Path, agent_id: AgentId
) -> None:
    """No commit read counts in a local review, whose changes may be uncommitted."""
    repo = tmp_path / "repo"
    init_repo_with_skill(repo, body="CLI review skill body.\n")
    prepared = SimpleNamespace(
        setup_script_skip_reason="",
        trust_tier="trusted",
        settings=SimpleNamespace(review=None),
    )

    prompt = _resolve_offline_instructions(
        cast("Any", prepared),
        cwd=repo,
        shell="restricted",
        prompt="review this diff",
        modes=[Mode(name="Review", description="Review", prompt="review")],
        agent_id=agent_id,
        output_schema=None,
        changed_paths=[],
    ).full

    assert "show HEAD:" not in prompt
    assert "read_diff" in prompt
    assert (
        "the output of `git show`, `git diff`, `git grep` and `git blame` does not count" in prompt
    )


def _fenced_blocks(prompt: str) -> list[str]:
    from tests.context.support import fenced_blocks

    return fenced_blocks(prompt)
