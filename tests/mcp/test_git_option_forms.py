"""Every form git accepts for an option value must reach the same guard.

The reviewer ``git`` tool used to inspect only the tokens that *start* with
``-`` for a small hard-coded set of options, so a path glued to a short option
(``-f<file>``), written ``--opt=<file>`` or spelled as an unambiguous long-option
abbreviation skipped path confinement and the credential deny-list while git
still read the file. These tests pin the contract that the tool parses the
invocation the way git does — once — before any guard reads a value, and refuses
an option the per-subcommand table does not know.

``MC_T8_MARKER`` is a placeholder, never a credential. Files outside the
workspace hold it, and the leak tests assert it never reaches tool output.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Literal

import pytest

from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
from mergecraft.mcp.git import _validate_git_invocation, git_tool
from mergecraft.mcp.shared import ToolRefusedError
from mergecraft.mcp.tool_state import init_tool_state
from mergecraft.modes import compute_modes
from mergecraft.utils.github import GitHubClient

MARKER = "MC_T8_MARKER"
OUTSIDE = "../outside.txt"
CREDENTIAL = ".git/config"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _checkout(root: Path) -> Path:
    """A committed scratch repo with a tracked README and patterns file."""
    repo = root / "r"
    repo.mkdir()
    _git(repo, "init", "-q", ".")
    _git(repo, "config", "user.email", "placeholder@example.com")
    _git(repo, "config", "user.name", "placeholder")
    (repo / "README.md").write_text("tracked line\n", encoding="utf-8")
    (repo / "patterns.txt").write_text("README\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    (root / "outside.txt").write_text(f"{MARKER} (\n", encoding="utf-8")
    return repo


def _validate(verb: str, args: list[str], root: Path) -> None:
    repo = root / "r"
    _validate_git_invocation(
        verb, args, [], str(repo), tmpdir=str(root), checkout_roots=[str(repo)]
    )


def _ctx(root: Path, shell: Literal["restricted", "enabled"]) -> ToolContext:
    return ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="pull_request"), shell=shell),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=init_tool_state(owner="acme", name="demo", dir=str(root / "r")),
        mcp_server_url="",
        tmpdir=str(root),
        trust_tier="trusted",
    )


# --- a path-valued option is checked in every spelling ---------------------

# (verb, option spelling before the value, value glued?, id)
_PATH_REQUIRED_SPELLINGS: list[tuple[str, str, bool, str]] = [
    # grep -f <file> / -f<file> / -Pf<file>
    ("grep", "-f", False, "grep-f-separate"),
    ("grep", "-f", True, "grep-f-glued"),
    ("grep", "-Pf", True, "grep-f-bundled"),
    # blame -S <file> / -S<file> / -wS<file>
    ("blame", "-S", False, "blame-S-separate"),
    ("blame", "-S", True, "blame-S-glued"),
    ("blame", "-wS", True, "blame-S-bundled"),
    # diff/log/show -O <file> / -O<file> / -pO<file>
    ("diff", "-O", False, "diff-O-separate"),
    ("diff", "-O", True, "diff-O-glued"),
    ("diff", "-pO", True, "diff-O-bundled"),
    ("log", "-O", False, "log-O-separate"),
    ("log", "-O", True, "log-O-glued"),
    ("show", "-O", False, "show-O-separate"),
    ("show", "-O", True, "show-O-glued"),
    # ls-files -X <file> / -X<file> / -oX<file> and the long spellings
    ("ls-files", "-X", False, "ls-files-X-separate"),
    ("ls-files", "-X", True, "ls-files-X-glued"),
    ("ls-files", "-oX", True, "ls-files-X-bundled"),
    ("ls-files", "--exclude-from=", True, "ls-files-exclude-from-equals"),
    ("ls-files", "--exclude-from", False, "ls-files-exclude-from-separate"),
    ("ls-files", "--exclude-fr=", True, "ls-files-exclude-from-abbreviated-equals"),
    ("ls-files", "--exclude-fr", False, "ls-files-exclude-from-abbreviated-separate"),
    # cat-file --path
    ("cat-file", "--path=", True, "cat-file-path-equals"),
    ("cat-file", "--path", False, "cat-file-path-separate"),
    ("cat-file", "--pa=", True, "cat-file-path-abbreviated-equals"),
    # rev-parse path-valued options
    ("rev-parse", "--git-path=", True, "rev-parse-git-path-equals"),
    ("rev-parse", "--git-path", False, "rev-parse-git-path-separate"),
    ("rev-parse", "--resolve-git-dir=", True, "rev-parse-resolve-git-dir-equals"),
    ("rev-parse", "--resolve-git-dir", False, "rev-parse-resolve-git-dir-separate"),
    ("rev-parse", "--prefix=", True, "rev-parse-prefix-equals"),
    ("rev-parse", "--prefix", False, "rev-parse-prefix-separate"),
]

_VERB_TAIL: dict[str, list[str]] = {
    "grep": ["-n", "x"],
    "blame": ["README.md"],
    "diff": [],
    "log": [],
    "show": ["HEAD:README.md"],
    "ls-files": ["-o"],
    "cat-file": ["HEAD:README.md"],
    "rev-parse": [],
}


def _path_case(verb: str, prefix: str, glued: bool, value: str) -> list[str]:
    args = [f"{prefix}{value}"] if glued else [prefix, value]
    return [*args, *_VERB_TAIL[verb]]


@pytest.mark.parametrize(
    ("verb", "prefix", "glued"),
    [
        pytest.param(verb, prefix, glued, id=case_id)
        for verb, prefix, glued, case_id in _PATH_REQUIRED_SPELLINGS
    ],
)
def test_path_valued_option_outside_the_workspace_is_refused_in_every_spelling(
    verb: str, prefix: str, glued: bool, tmp_path: Path
) -> None:
    """A file outside the checkout is refused whatever the option spelling."""
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError, match="must be within"):
        _validate(verb, _path_case(verb, prefix, glued, OUTSIDE), tmp_path)


@pytest.mark.parametrize(
    ("verb", "prefix"),
    [
        pytest.param(verb, prefix, id=case_id)
        for verb, prefix, glued, case_id in _PATH_REQUIRED_SPELLINGS
        if glued
    ],
)
def test_credential_path_value_is_refused_in_glued_spellings(
    verb: str, prefix: str, tmp_path: Path
) -> None:
    """A value naming ``.git/config`` is refused even when it is glued to the option."""
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError, match="credential material"):
        _validate(verb, _path_case(verb, prefix, True, CREDENTIAL), tmp_path)


@pytest.mark.parametrize(
    ("verb", "args"),
    [
        pytest.param("rev-parse", ["--git-path", CREDENTIAL], id="git-path-separate"),
        pytest.param("rev-parse", ["--prefix", CREDENTIAL], id="prefix-separate"),
    ],
)
def test_separate_credential_path_value_stays_refused(
    verb: str, args: list[str], tmp_path: Path
) -> None:
    """The separate spelling was already caught as an operand; it stays caught."""
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError, match="credential material"):
        _validate(verb, args, tmp_path)


def test_in_workspace_pattern_file_value_stays_allowed(tmp_path: Path) -> None:
    """The fix is a check, not a removal: a file inside the checkout still works."""
    _checkout(tmp_path)

    _validate("grep", ["-fpatterns.txt", "-n", "x"], tmp_path)
    _validate("diff", ["-Opatterns.txt", "HEAD"], tmp_path)


# --- ls-remote reaches only origin -----------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["--sor", "origin", "X"], id="abbreviated-sort"),
        pytest.param(["--so", "origin", "X"], id="abbreviated-sort-short"),
        pytest.param(["-to", "origin", "X"], id="bundled-server-option"),
        pytest.param(["--server-o", "origin", "X"], id="abbreviated-server-option"),
    ],
)
@pytest.mark.parametrize(
    "target", ["https://example.invalid/x", "../other", "git@example.invalid:x"]
)
def test_ls_remote_reaches_only_origin_whatever_precedes_the_operand(
    args: list[str], target: str, tmp_path: Path
) -> None:
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError):
        _validate("ls-remote", [piece.replace("X", target) for piece in args], tmp_path)


# The spellings below already put the URL in the operand slot at the base (the
# old skipper consumes the option token and the next one), so they are
# characterisation: they must keep being refused after the parse-once change.
@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["--sort", "origin", "X"], id="sort"),
        pytest.param(["--sort=origin", "X"], id="sort-equals"),
        pytest.param(["--server-option=origin", "X"], id="server-option-equals"),
        pytest.param(["-o", "origin", "X"], id="server-option-short"),
        pytest.param(["-oorigin", "X"], id="server-option-glued"),
    ],
)
@pytest.mark.parametrize(
    "target", ["https://example.invalid/x", "../other", "git@example.invalid:x"]
)
def test_ls_remote_operand_slot_bypasses_stay_refused(
    args: list[str], target: str, tmp_path: Path
) -> None:
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError):
        _validate("ls-remote", [piece.replace("X", target) for piece in args], tmp_path)


def test_ls_remote_ht_before_origin_keeps_origin_as_the_repository(tmp_path: Path) -> None:
    """``-ht`` are heads/tags flags: the first operand is still ``origin``, so it is allowed."""
    _checkout(tmp_path)

    _validate("ls-remote", ["-ht", "origin", "refs/heads/*"], tmp_path)


# --- unknown, ambiguous and value-less options are refused -----------------


@pytest.mark.parametrize(
    ("verb", "args"),
    [
        pytest.param("grep", ["--frobnicate", "x"], id="grep-unknown"),
        pytest.param("grep", ["-e", "x", "--frobnicate"], id="grep-unknown-after-e"),
        pytest.param("log", ["--frobnicate"], id="log-unknown"),
        pytest.param("status", ["-Q"], id="status-unknown-short"),
        pytest.param("ls-files", ["--frob"], id="ls-files-unknown"),
        pytest.param("diff", ["--sor=x"], id="diff-does-not-abbreviate"),
    ],
)
def test_unknown_option_is_refused(verb: str, args: list[str], tmp_path: Path) -> None:
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError, match="not available through this tool"):
        _validate(verb, args, tmp_path)


def test_rev_parse_does_not_resolve_long_option_prefixes(tmp_path: Path) -> None:
    """git rev-parse echoes an unknown option instead of abbreviating it, so it is refused."""
    _checkout(tmp_path)

    for args in (["--git-p=/tmp/x"], ["--resolve-g=/tmp/x"]):
        with pytest.raises(ToolRefusedError, match="not available through this tool"):
            _validate("rev-parse", args, tmp_path)


@pytest.mark.parametrize(
    ("verb", "args"),
    [
        pytest.param("grep", ["--co", "x"], id="grep-co"),
        pytest.param("ls-remote", ["--s", "origin"], id="ls-remote-s"),
    ],
)
def test_ambiguous_abbreviation_is_refused(verb: str, args: list[str], tmp_path: Path) -> None:
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError, match="not available through this tool"):
        _validate(verb, args, tmp_path)


@pytest.mark.parametrize(
    ("verb", "args"),
    [
        pytest.param("grep", ["-f"], id="grep-f"),
        pytest.param("ls-files", ["-X"], id="ls-files-X"),
        pytest.param("blame", ["-S"], id="blame-S"),
    ],
)
def test_missing_required_value_is_refused(verb: str, args: list[str], tmp_path: Path) -> None:
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError, match="requires a value"):
        _validate(verb, args, tmp_path)


# --- an optional value never swallows the next option -----------------------


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["--unified", "-O../outside.txt"], id="unified-before-order-file"),
        pytest.param(["--unified", "-L1,2:../outside.txt"], id="unified-before-range"),
    ],
)
@pytest.mark.parametrize("verb", ["diff", "log", "show"])
def test_optional_value_does_not_hide_a_path_option(
    verb: str, args: list[str], tmp_path: Path
) -> None:
    """``--unified``/``-U`` take an attached value only; the next token is still an option."""
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError, match="must be within"):
        _validate(verb, args, tmp_path)


# --- an attached-only count option never swallows the next option -----------


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(
            ["-U", "-O../outside.txt"],
            id="count-switch-before-order-file",
        ),
    ],
)
@pytest.mark.parametrize("verb", ["diff", "log", "show"])
def test_attached_only_count_option_does_not_hide_an_order_file(
    verb: str, args: list[str], tmp_path: Path
) -> None:
    """``-U`` takes an attached value only, so ``-O<file>`` after it is still an option."""
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError, match="must be within"):
        _validate(verb, args, tmp_path)


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(
            ["-U", "-O.git/config"],
            id="count-switch-before-credential-file",
        ),
    ],
)
@pytest.mark.parametrize("verb", ["diff", "log", "show"])
def test_attached_only_count_option_does_not_hide_a_credential_path(
    verb: str, args: list[str], tmp_path: Path
) -> None:
    """The same attached-only rule keeps the credential deny-list in front of ``-O``."""
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError, match="credential material"):
        _validate(verb, args, tmp_path)


@pytest.mark.parametrize(
    ("verb", "args"),
    [
        pytest.param("diff", ["-U5", "HEAD"], id="diff-attached-value"),
        pytest.param("diff", ["-U", "HEAD"], id="diff-followed-by-a-revision"),
        pytest.param("diff", ["-U"], id="diff-alone-as-the-last-token"),
        pytest.param("log", ["-U", "-1"], id="log-followed-by-a-count"),
        pytest.param("log", ["-U5"], id="log-attached-value"),
        pytest.param("show", ["-U"], id="show-alone-as-the-last-token"),
        pytest.param("show", ["-U3", "HEAD"], id="show-attached-value"),
    ],
)
def test_attached_only_count_option_still_accepts_its_own_forms(
    verb: str, args: list[str], tmp_path: Path
) -> None:
    """The fix is arity, not a removal: an attached value and a bare ``-U`` stay usable."""
    _checkout(tmp_path)

    _validate(verb, args, tmp_path)


# --- an attached-only long option never swallows the next option ------------

GREEN_AFTER_W4_FOLLOWUP = pytest.mark.xfail(reason="green after W4 review follow-up", strict=True)

# git's rev-parse parser accepts these only as ``--name=value``; a separate token
# stays a revision operand, so a following path option must be parsed on its own.
_REV_PARSE_ATTACHED_ONLY = ["--since", "--until", "--glob", "--exclude", "--disambiguate", "--sq"]


@pytest.mark.parametrize(
    ("suffix", "match"),
    [
        pytest.param(["--git-path=../outside.txt"], "must be within", id="attached-path"),
        pytest.param(["--git-path", "../outside.txt"], "must be within", id="separate-path"),
        pytest.param(["--git-path=.git/config"], "credential material", id="credential-path"),
    ],
)
@pytest.mark.parametrize(
    "option",
    [
        pytest.param(option, marks=GREEN_AFTER_W4_FOLLOWUP, id=option.strip("-"))
        for option in _REV_PARSE_ATTACHED_ONLY
    ],
)
def test_rev_parse_attached_only_option_does_not_hide_a_path_option(
    option: str, suffix: list[str], match: str, tmp_path: Path
) -> None:
    """``--glob <token>`` leaves the token an operand; ``--git-path`` after it is still an option."""
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError, match=match):
        _validate("rev-parse", [option, *suffix], tmp_path)


@pytest.mark.parametrize(
    "option",
    [
        pytest.param(option, marks=GREEN_AFTER_W4_FOLLOWUP, id=option.strip("-"))
        for option in ("--format", "--min-parents", "--max-parents")
    ],
)
@pytest.mark.parametrize("verb", ["log", "show", "rev-list"])
@pytest.mark.parametrize(
    ("suffix", "match"),
    [
        pytest.param(["-O../outside.txt"], "must be within", id="outside-order-file"),
        pytest.param(["-O.git/config"], "credential material", id="credential-order-file"),
    ],
)
def test_log_family_attached_only_option_does_not_hide_an_order_file(
    verb: str, option: str, suffix: list[str], match: str, tmp_path: Path
) -> None:
    """The same attached-only rule keeps the order file in front of the checks."""
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError, match=match):
        _validate(verb, [option, *suffix], tmp_path)


@pytest.mark.parametrize(
    ("verb", "args"),
    [
        pytest.param("rev-parse", ["--since=2020-01-01"], id="since"),
        pytest.param("rev-parse", ["--until=2030-01-01"], id="until"),
        pytest.param("rev-parse", ["--glob=refs/heads/*"], id="glob"),
        pytest.param("rev-parse", ["--exclude=v1"], id="exclude"),
        pytest.param("rev-parse", ["--disambiguate=abc"], id="disambiguate"),
        pytest.param("rev-parse", ["--sq"], marks=GREEN_AFTER_W4_FOLLOWUP, id="sq-is-a-flag"),
        pytest.param("log", ["--format=%H"], id="log-format"),
        pytest.param("show", ["--format=oneline"], id="show-format"),
        pytest.param("rev-list", ["--min-parents=1"], id="min-parents"),
        pytest.param("rev-list", ["--max-parents=2"], id="max-parents"),
        pytest.param("describe", ["--abbrev=7"], id="describe-abbrev-attached"),
        pytest.param(
            "describe",
            ["--abbrev"],
            marks=GREEN_AFTER_W4_FOLLOWUP,
            id="describe-abbrev-alone",
        ),
    ],
)
def test_attached_only_long_option_still_accepts_its_own_form(
    verb: str, args: list[str], tmp_path: Path
) -> None:
    """The fix is arity, not a removal: the attached form (and a bare flag) still parses."""
    _checkout(tmp_path)

    _validate(verb, args, tmp_path)


# --- leak tests through the tool -------------------------------------------

_LEAK_CASES: list[tuple[str, list[str]]] = [
    ("grep", ["-Pf{out}", "-n", "--", "README.md"]),
    ("grep", ["-Ef{out}", "--", "."]),
    ("blame", ["-S{out}", "README.md"]),
    ("ls-files", ["-X{out}", "-o"]),
    ("diff", ["-O{out}"]),
]


@pytest.mark.parametrize("shell", ["restricted", "enabled"])
@pytest.mark.parametrize(
    ("command", "args"),
    [pytest.param(command, args, id=args[0]) for command, args in _LEAK_CASES],
)
async def test_git_tool_never_prints_outside_file_contents(
    tmp_path: Path, command: str, args: list[str], shell: Literal["restricted", "enabled"]
) -> None:
    _checkout(tmp_path)
    outside = tmp_path / "outside.txt"

    result = await git_tool(_ctx(tmp_path, shell)).execute(
        {"command": command, "args": [piece.replace("{out}", str(outside)) for piece in args]}
    )

    text = result.content[0]["text"]
    assert result.is_error is True, text
    assert MARKER not in text
