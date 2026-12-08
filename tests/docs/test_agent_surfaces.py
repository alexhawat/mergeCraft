"""RD3 — LLM-agent install surface contracts.

Pins ``AGENTS-mergecraft.md``, the consumer skill, plugin manifests, slash commands, Copilot
instructions, ``llms.txt``, and the README agent section.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
from scripts.consumer_install_pins import documented_release

from tests.ci.workflow_support import REPO_ROOT, read_text
from tests.docs.support import (
    AGENT_SECTION_MARKER_RE,
    action_uses_pattern,
    git_ref_exists,
    readme_agent_section_region,
)

AGENTS_MD = REPO_ROOT / "AGENTS-mergecraft.md"
SKILL_MD = REPO_ROOT / "skills" / "mergecraft" / "SKILL.md"
SKILLS_LOCK = REPO_ROOT / "skills-lock.json"
PLUGIN_JSON = REPO_ROOT / ".claude-plugin" / "plugin.json"
MARKETPLACE_JSON = REPO_ROOT / ".claude-plugin" / "marketplace.json"
SETUP_CMD = REPO_ROOT / "commands" / "mergecraft-setup.md"
REVIEW_CMD = REPO_ROOT / "commands" / "mergecraft-review.md"
COPILOT_INSTRUCTIONS = REPO_ROOT / ".github" / "copilot-instructions.md"
LLMS_TXT = REPO_ROOT / "llms.txt"
README = REPO_ROOT / "README.md"
GITIGNORE = REPO_ROOT / ".gitignore"

_RELEASE_INSTALL = f"uv tool install mergecraft-action=={documented_release(REPO_ROOT)}"
_VERSIONED_GIT_REF = re.compile(
    r"git\+https://github\.com/alexhawat/mergeCraft@([^\s\"')]+)",
    re.IGNORECASE,
)


def _read(path: Path) -> str:
    assert path.is_file(), f"missing {path.relative_to(REPO_ROOT)} (RD3.2)"
    return path.read_text(encoding="utf-8")


def _assert_no_unresolvable_version_pins(text: str, *, label: str) -> None:
    assert "@pre-0.0.1" not in text, f"{label} must not teach @pre-0.0.1 (D11)"
    for match in _VERSIONED_GIT_REF.finditer(text):
        ref = match.group(1)
        if ref.startswith("v") and not git_ref_exists(ref):
            pytest.fail(f"{label} pins git+…@{ref} but tag {ref!r} does not exist (D11)")
    for match in action_uses_pattern.finditer(text):
        ref = match.group(1)
        if ref.startswith("v") and not git_ref_exists(ref):
            pytest.fail(f"{label} pins uses:…@{ref} but tag {ref!r} does not exist (D11)")


def _development_section(agents_text: str) -> str:
    match = re.search(
        r"^##\s+.*(?:Working on|Development|Contributing)[^\n]*\n(.*?)(?=^## |\Z)",
        agents_text,
        re.MULTILINE | re.IGNORECASE | re.DOTALL,
    )
    assert match, (
        "AGENTS-mergecraft.md needs a development/contributor section for this repo (RD3.2)"
    )
    return match.group(1)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def test_agents_md_exists_and_teaches_review_not_diff_review_as_primary() -> None:
    text = _read(AGENTS_MD)
    assert "mergecraft review" in text, (
        "AGENTS-mergecraft.md must teach mergecraft review as primary (D10)"
    )
    assert "mergecraft init" in text, (
        "AGENTS-mergecraft.md must document mergecraft init for consumer setup"
    )
    if "diff-review" in text:
        assert "alias" in text.lower(), (
            "AGENTS-mergecraft.md must describe diff-review as a deprecated alias when mentioned (D10)"
        )


def test_agents_md_stops_on_interactive_auth() -> None:
    text = _read(AGENTS_MD).lower()
    assert "mergecraft provider auth" in text, (
        "AGENTS-mergecraft.md must document mergecraft provider auth"
    )
    assert "never" in text, "AGENTS-mergecraft.md must tell agents never to invent credentials"
    assert any(token in text for token in ("credential", "secret", "token")), (
        "AGENTS-mergecraft.md must warn about credential/secret handling before interactive auth"
    )


def test_agents_md_install_ref_resolves() -> None:
    text = _read(AGENTS_MD)
    assert _RELEASE_INSTALL in text, (
        "AGENTS-mergecraft.md must teach the published pinned CLI install"
    )
    _assert_no_unresolvable_version_pins(text, label="AGENTS-mergecraft.md")


def test_agents_md_this_repo_uses_make() -> None:
    region = _development_section(_read(AGENTS_MD)).lower()
    assert "make lint" in region, "AGENTS-mergecraft.md contributor section must name make lint"
    assert "make test" in region, "AGENTS-mergecraft.md contributor section must name make test"


def test_skill_frontmatter() -> None:
    text = _read(SKILL_MD)
    assert re.search(r"^---\s*\n.*?^name:\s*mergecraft\s*$", text, re.MULTILINE | re.DOTALL), (
        "skills/mergecraft/SKILL.md must declare YAML frontmatter name: mergecraft"
    )
    assert re.search(r"^description:\s*.+$", text, re.MULTILINE), (
        "skills/mergecraft/SKILL.md must declare a description: field"
    )


def test_skill_lock_hash_matches() -> None:
    assert SKILL_MD.is_file(), f"missing {SKILL_MD.relative_to(REPO_ROOT)} (RD3.2)"
    lock = json.loads(SKILLS_LOCK.read_text(encoding="utf-8"))
    entry = lock.get("skills", {}).get("mergecraft")
    assert isinstance(entry, dict), "skills-lock.json must carry a mergecraft entry (RD3.2)"
    expected = _sha256_file(SKILL_MD)
    assert entry.get("computedHash") == expected, (
        "skills-lock.json mergecraft.computedHash must equal SHA-256 of SKILL.md (D17)"
    )


def test_plugin_manifests() -> None:
    plugin = json.loads(_read(PLUGIN_JSON))
    assert plugin.get("name") == "mergecraft", ".claude-plugin/plugin.json must name mergecraft"
    skills_ref = plugin.get("skills") or plugin.get("skill")
    assert skills_ref == "./skills/mergecraft", (
        ".claude-plugin/plugin.json must point skills at ./skills/mergecraft (D8)"
    )
    assert MARKETPLACE_JSON.is_file(), f"missing {MARKETPLACE_JSON.relative_to(REPO_ROOT)} (RD3.2)"


def test_slash_commands_exist() -> None:
    assert SETUP_CMD.is_file(), f"missing {SETUP_CMD.relative_to(REPO_ROOT)} (RD3.2)"
    assert REVIEW_CMD.is_file(), f"missing {REVIEW_CMD.relative_to(REPO_ROOT)} (RD3.2)"


# --- plugin version (the manifest must track the package) ---------------------

_RELEASE_TREE_FILES = (
    "pyproject.toml",
    "server.json",
    "uv.lock",
    "README.md",
    "AGENTS-mergecraft.md",
    "SECURITY.md",
    "skills-lock.json",
    "llms-full.txt",
    "docs/agents.md",
    "docs/install.md",
    "docs/mcp.md",
    "docs/opencode.md",
    "docs/consumer-release.json",
    ".claude-plugin/plugin.json",
    "scripts/bump-version.sh",
    "scripts/consumer_install_pins.py",
)


def _copy_release_tree(destination: Path) -> None:
    for relative in _RELEASE_TREE_FILES:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / relative, target)
    shutil.copytree(
        REPO_ROOT / "skills",
        destination / "skills",
        ignore=shutil.ignore_patterns("__pycache__"),
    )


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_plugin_version_matches_pyproject() -> None:
    """The plugin manifest's version is the package version, not a second source."""
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    plugin = json.loads(_read(PLUGIN_JSON))
    assert plugin.get("version") == project["project"]["version"], (
        ".claude-plugin/plugin.json version must equal pyproject.toml project.version"
    )


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_bump_version_script_updates_the_plugin_manifest(tmp_path: Path) -> None:
    """A release bump rewrites the plugin manifest like server.json."""
    _copy_release_tree(tmp_path)
    documented = json.loads(
        (tmp_path / "docs" / "consumer-release.json").read_text(encoding="utf-8")
    )["version"]
    new_version = "9.9.9.dev0"
    result = subprocess.run(
        ["bash", str(tmp_path / "scripts" / "bump-version.sh"), documented, new_version],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    plugin = json.loads((tmp_path / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert plugin["version"] == new_version, (
        "scripts/bump-version.sh must rewrite .claude-plugin/plugin.json version"
    )
    server = json.loads((tmp_path / "server.json").read_text(encoding="utf-8"))
    assert server["version"] == new_version, "the script must still rewrite server.json"


def test_copilot_instructions_point_at_agents_md() -> None:
    text = _read(COPILOT_INSTRUCTIONS)
    assert "AGENTS-mergecraft.md" in text, (
        ".github/copilot-instructions.md must point contributors/agents at AGENTS-mergecraft.md (D7)"
    )


# Marker + region parsing live in tests.docs.support so this file and
# test_agent_packages.py agree on what "the agent section" means.
_AGENT_SECTION_HEADING_RE = AGENT_SECTION_MARKER_RE
_readme_agent_section_region = readme_agent_section_region


def test_readme_has_agent_section() -> None:
    text = read_text("README.md")
    assert _AGENT_SECTION_HEADING_RE.search(text), (
        "README must ship a For LLM / Agents section, as an H2 or a <details> block (D2)"
    )
    region = _readme_agent_section_region(text)
    assert region is not None, "README agent section must contain copy/paste prompts"
    assert "mergecraft init" in region, (
        "README agent prompts must mention mergecraft init for consumer setup"
    )


def test_quickstart_opens_before_agent_reference() -> None:
    text = read_text("README.md")
    assert text.index("## Quickstart") < text.index("## For LLM / Agents")
    assert "(docs/agents.md)" in text


def test_agent_section_anchor_survives() -> None:
    text = read_text("README.md")
    assert 'id="for-agents"' in text or "id='for-agents'" in text, (
        'README must keep <span id="for-agents"> above the agent section (D2)'
    )
    llms = _read(LLMS_TXT)
    assert "README.md#for-agents" in llms, (
        "llms.txt must keep README.md#for-agents anchor link (D2)"
    )


def test_agent_prompts_are_fenced_not_quoted() -> None:
    region = read_text("docs/agents.md")
    prompts_region_match = re.search(
        r"##\s+One-line setup prompts[^\n]*\n(.*?)(?=\n### |\n## |\Z)",
        region,
        re.DOTALL,
    )
    assert prompts_region_match, "agent section must document one-line setup prompts"
    prompts_region = prompts_region_match.group(1)
    blockquote_prompts = re.findall(r"^>\s+", prompts_region, re.MULTILINE)
    fenced_blocks = re.findall(r"^```", prompts_region, re.MULTILINE)
    assert not blockquote_prompts, (
        "agent setup prompts must not use blockquotes — GitHub copy button needs fences"
    )
    assert fenced_blocks, "agent setup prompts must use fenced code blocks"


def test_readme_agent_badges() -> None:
    text = read_text("README.md")
    assert "skills/mergecraft/SKILL.md" in text, (
        "README must link or badge skills/mergecraft/SKILL.md (RD3.2)"
    )
    assert "llms.txt" in text, "README must link or badge llms.txt (RD3.2)"


def test_llms_txt_lists_required_urls() -> None:
    text = _read(LLMS_TXT)
    required = (
        "README.md",
        "AGENTS-mergecraft.md",
        "docs/REVIEW-CHECKS.md",
        "docs/ANALYZERS.md",
        "skills/mergecraft/SKILL.md",
    )
    missing = [item for item in required if item not in text]
    assert not missing, f"llms.txt must list required paths: {missing}"


def test_claude_md_still_gitignored() -> None:
    """Pin, expected GREEN: tracked agent entry is AGENTS-mergecraft.md, not CLAUDE.md (D6)."""
    gitignore = GITIGNORE.read_text(encoding="utf-8")
    assert "CLAUDE.md" in gitignore, ".gitignore must ignore CLAUDE.md (D6)"
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "CLAUDE.md"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    assert tracked.returncode != 0, "CLAUDE.md must not be tracked (D6)"


def test_cursor_tree_still_gitignored() -> None:
    """Pin, expected GREEN: consumer skill replaces tracked .cursor/rules (D7)."""
    gitignore = GITIGNORE.read_text(encoding="utf-8")
    assert "/.cursor/" in gitignore, ".gitignore must ignore /.cursor/ (D7)"
    tracked = subprocess.run(
        ["git", "ls-files", ".cursor/rules/mergecraft.mdc"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert tracked.stdout.strip() == "", "no tracked .cursor/rules/mergecraft.mdc (D7)"


def test_no_tracked_dot_claude_rules() -> None:
    """Pin, expected GREEN: .claude/ stays a local operator tree (D7)."""
    tracked = subprocess.run(
        ["git", "ls-files", ".claude/"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert tracked.stdout.strip() == "", "no tracked files under .claude/ (D7)"
