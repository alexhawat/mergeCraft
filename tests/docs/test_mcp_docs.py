"""MP1.7 — public MCP install/docs contracts."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from tests.ci.workflow_support import REPO_ROOT
from tests.docs.support import readme_agent_section_region
from tests.mcp.public_mcp_support import PUBLIC_TOOL_NAMES

_MCP_PAGE = REPO_ROOT / "docs" / "mcp.md"
_MCP_TOOLS_PAGE = REPO_ROOT / "docs" / "mcp-tools.md"
_README = REPO_ROOT / "README.md"
_SKILL = REPO_ROOT / "skills" / "mergecraft" / "SKILL.md"
_MANIFEST = REPO_ROOT / "docs" / "manifest.yaml"


def _read(path: Path) -> str:
    file_path = path
    assert file_path.is_file(), f"missing {file_path.relative_to(REPO_ROOT)} (MP7)"
    return file_path.read_text(encoding="utf-8")


def _manifest_paths() -> set[str]:
    data = yaml.safe_load(_MANIFEST.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    docs = data.get("pages") or data.get("docs")
    assert isinstance(docs, list)
    paths: set[str] = set()
    for row in docs:
        if isinstance(row, dict) and isinstance(row.get("path"), str):
            paths.add(row["path"])
    return paths


def test_mcp_page_exists_and_is_manifested() -> None:
    assert _MCP_PAGE.is_file()
    assert "docs/mcp.md" in _manifest_paths()


def test_mcp_page_stdio_auth_mentions_local_scope() -> None:
    text = _read(_MCP_PAGE)
    assert "--scope local" in text or "--scope both" in text


def test_mcp_page_answers_three_questions() -> None:
    text = _read(_MCP_PAGE).lower()
    for heading in (
        "what",
        "connect",
        "never",
    ):
        assert heading in text, f"docs/mcp.md must answer '{heading}'"


def test_mcp_page_has_separate_openai_and_anthropic_sections() -> None:
    text = _read(_MCP_PAGE)
    headings = [line.lower() for line in text.splitlines() if line.startswith("#")]
    openai = [line for line in headings if re.search(r"openai|chatgpt", line)]
    anthropic = [line for line in headings if re.search(r"anthropic|claude", line)]
    assert openai
    assert anthropic
    assert set(openai).isdisjoint(anthropic)


def test_readme_agent_section_links_docs_mcp() -> None:
    # Shared parser: the section may be an H2 or a collapsed <details> block.
    section = readme_agent_section_region(_read(_README))
    assert section is not None, "README needs an agent/LLM section"
    assert "docs/mcp.md" in section


def test_skill_mentions_stdio_public_and_keeps_runtime_http_bearer() -> None:
    text = _read(_SKILL)
    lowered = text.lower()
    assert "--role public" in lowered or "role public" in lowered
    assert "stdio" in lowered
    assert "bearer" in lowered
    assert "/mcp/reviewer" in lowered or "reviewer" in lowered


def test_generated_mcp_tools_page_matches_public_tool_names() -> None:
    text = _read(_MCP_TOOLS_PAGE)
    assert PUBLIC_TOOL_NAMES
    for name in PUBLIC_TOOL_NAMES:
        assert name in text


def test_readme_has_mcp_name_ownership_string() -> None:
    text = _read(_README)
    assert "mcp-name: io.github.alexhawat/mergecraft" in text


_COUNTED_PAGES = (
    "docs/_mcp_reviewer_tools.md",
    "docs/agent-loop.md",
    "docs/agents.md",
    "docs/distribution.md",
    "docs/mcp-tools.md",
    "docs/mcp.md",
    "docs/opencode.md",
    "integrations/opencode/README.md",
    "integrations/opencode/commands/mergecraft/mcp.md",
    "llms.txt",
    "server.json",
    "skills/mergecraft/SKILL.md",
    "skills/shared/mergecraft/SKILL.md",
)


@pytest.mark.parametrize("page", _COUNTED_PAGES)
def test_pages_that_count_the_public_tools_agree_with_the_catalog(page: str) -> None:
    words = ("six", "seven", "eight", "nine", "ten", "eleven", "twelve")
    counted = re.findall(
        rf"\b({'|'.join(words)})[- ](?:review-only |semantic |public )?tools?\b",
        _read(REPO_ROOT / page),
        re.IGNORECASE,
    )
    assert counted, "premise: the page states a count"
    assert {word.lower() for word in counted} == {words[len(PUBLIC_TOOL_NAMES) - 6]}
