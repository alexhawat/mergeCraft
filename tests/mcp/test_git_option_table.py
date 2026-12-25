"""The per-subcommand option table is complete enough to be the only parse.

Every allowlisted verb has a spec; every refused long option the raw-token
guards know is present in the table as refused; and the tool runs the spelling
the guards resolved (abbreviations rewritten, short bundles untouched).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
from mergecraft.mcp.git import git_tool
from mergecraft.mcp.git_guards import (
    _BRANCH_READONLY_FLAGS,
    _CONFIG_READONLY_FLAGS,
    _GREP_LONG_OPTIONS,
    _OUTPUT_FLAG_SPELLINGS,
    _READONLY_SUBCOMMANDS,
    _REFUSED_LONG_OPTIONS,
    _SUBCOMMAND_SHORT_FLAGS,
)
from mergecraft.mcp.tool_state import init_tool_state
from mergecraft.modes import compute_modes
from mergecraft.utils.github import GitHubClient


def _verb_specs() -> dict[str, Any]:
    from mergecraft.mcp.git_options import VERB_SPECS

    return dict(VERB_SPECS)


def _ctx(root: Path) -> ToolContext:
    return ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="pull_request"), shell="restricted"),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=init_tool_state(owner="acme", name="demo", dir=str(root)),
        mcp_server_url="",
        tmpdir=str(root),
        trust_tier="trusted",
    )


def test_every_allowlisted_verb_has_a_spec() -> None:
    specs = _verb_specs()

    assert set(specs) == set(_READONLY_SUBCOMMANDS)


@pytest.mark.parametrize(
    ("verb", "option"),
    [
        pytest.param(verb, option, id=f"{verb}-{option}")
        for verb, options in _REFUSED_LONG_OPTIONS.items()
        for option in options
    ],
)
def test_every_refused_long_option_is_in_the_table_as_refused(verb: str, option: str) -> None:
    specs = _verb_specs()

    assert verb in specs, f"no spec for {verb}"
    assert option in specs[verb].longs, f"{verb} does not list {option}"
    assert specs[verb].longs[option].value_class == "refused"


@pytest.mark.parametrize("verb", sorted(_SUBCOMMAND_SHORT_FLAGS))
def test_every_guard_declared_short_letter_is_in_the_option_table(verb: str) -> None:
    """The config-flag guard's table and the option table must not drift apart.

    ``_SUBCOMMAND_SHORT_FLAGS`` answers "does this verb define this short letter";
    the option table answers "what does the letter mean". A letter declared by the
    guard but missing from the table makes a real read-only invocation refused
    (``git diff -m``), so the two statements are pinned here.
    """
    specs = _verb_specs()

    assert verb in specs, f"no spec for {verb}"
    missing = set(_SUBCOMMAND_SHORT_FLAGS[verb]) - set(specs[verb].shorts)
    assert missing == set(), f"{verb} declares shorts the table does not know: {sorted(missing)}"


@pytest.mark.parametrize("option", sorted(_BRANCH_READONLY_FLAGS))
def test_every_blessed_branch_flag_is_in_the_table(option: str) -> None:
    """``_reject_branch_writes`` allows these; the parse must not refuse them."""
    specs = _verb_specs()

    shorts = specs["branch"].shorts
    parsed = option in specs["branch"].longs or (
        option.startswith("-") and all(letter in shorts for letter in option[1:])
    )
    assert parsed, f"branch allows {option} but the table does not know it"


@pytest.mark.parametrize("option", sorted(_CONFIG_READONLY_FLAGS))
def test_every_blessed_config_flag_is_in_the_table(option: str) -> None:
    specs = _verb_specs()

    assert option in specs["config"].longs


@pytest.mark.parametrize("option", sorted(_OUTPUT_FLAG_SPELLINGS))
@pytest.mark.parametrize("verb", ["diff", "log", "show"])
def test_every_output_flag_spelling_is_refused_in_the_table(verb: str, option: str) -> None:
    specs = _verb_specs()

    assert specs[verb].longs[option].value_class == "refused"


@pytest.mark.parametrize("option", sorted(_GREP_LONG_OPTIONS))
def test_every_grep_long_option_is_in_the_table(option: str) -> None:
    specs = _verb_specs()

    assert option in specs["grep"].longs


@pytest.mark.parametrize(
    ("verb", "option"),
    [
        pytest.param("grep", "--open-files-in-pager", id="grep-pager"),
        pytest.param("cat-file", "--textconv", id="cat-file-textconv"),
        pytest.param("diff", "--textconv", id="diff-textconv"),
        pytest.param("log", "--ext-diff", id="log-ext-diff"),
        pytest.param("show", "--output", id="show-output"),
        pytest.param("diff", "--no-index", id="diff-no-index"),
        pytest.param("ls-remote", "--server-option", id="ls-remote-server-option"),
        pytest.param("blame", "--contents", id="blame-contents"),
    ],
)
def test_named_refused_options_are_refused_in_the_table(verb: str, option: str) -> None:
    specs = _verb_specs()

    assert verb in specs, f"no spec for {verb}"
    assert option in specs[verb].longs, f"{verb} does not list {option}"
    assert specs[verb].longs[option].value_class == "refused"


def test_abbreviating_tables_list_negations_they_allow() -> None:
    specs = _verb_specs()

    assert "ls-remote" in specs
    assert specs["ls-remote"].abbreviates is True
    assert "--no-upload-pack" in specs["ls-remote"].longs
    assert specs["ls-remote"].longs["--no-upload-pack"].value_class != "refused"


@pytest.mark.parametrize(
    ("command", "args", "expected"),
    [
        pytest.param(
            "ls-remote",
            ["--sor=refname", "origin"],
            ["ls-remote", "--sort=refname", "origin"],
            id="abbreviated-long-value-is-canonicalised",
        ),
        pytest.param(
            "ls-remote",
            ["--sor", "refname", "origin"],
            ["ls-remote", "--sort", "refname", "origin"],
            id="abbreviated-long-separate-value-keeps-its-binding",
        ),
        pytest.param(
            "grep",
            ["--after=3", "x"],
            ["grep", "--after-context=3", "x"],
            id="abbreviated-grep-context-is-canonicalised",
        ),
    ],
)
async def test_forwarded_argv_is_canonical(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    args: list[str],
    expected: list[str],
) -> None:
    """The argv git runs names the option the guards resolved, with its own binding."""
    calls = _record_git(tmp_path, monkeypatch)

    result = await git_tool(_ctx(tmp_path)).execute({"command": command, "args": args})

    assert result.is_error is False, result.content[0]["text"]
    assert [call for call in calls if call[0] == command] == [expected], json.dumps(calls)


@pytest.mark.parametrize(
    ("command", "args", "expected"),
    [
        pytest.param(
            "grep",
            ["-nPfpatterns.txt"],
            ["grep", "-nPfpatterns.txt"],
            id="short-bundle-is-forwarded-as-written",
        ),
        pytest.param(
            "log",
            ["-5", "--oneline"],
            ["log", "-5", "--oneline"],
            id="documented-log-invocation-is-unchanged",
        ),
    ],
)
async def test_forwarded_argv_keeps_checked_short_bundles_and_documented_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    args: list[str],
    expected: list[str],
) -> None:
    """A short bundle is the letters git reads; the parser checked the same ones."""
    calls = _record_git(tmp_path, monkeypatch)

    result = await git_tool(_ctx(tmp_path)).execute({"command": command, "args": args})

    assert result.is_error is False, result.content[0]["text"]
    assert calls == [expected], json.dumps(calls)


def _record_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def _record(argv: list[str], **_: Any) -> str:
        calls.append(list(argv))
        return ""

    def _record_grep(argv: list[str], **_: Any) -> tuple[str, bool]:
        calls.append(list(argv))
        return "", False

    monkeypatch.setattr("mergecraft.mcp.git._run_git", _record)
    monkeypatch.setattr("mergecraft.mcp.git._run_grep", _record_grep)
    (tmp_path / "patterns.txt").write_text("README\n", encoding="utf-8")
    return calls
