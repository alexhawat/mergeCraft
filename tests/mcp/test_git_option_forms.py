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
GREEN_AFTER_W2 = pytest.mark.xfail(reason="green after W2", strict=True)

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


# --- W1.1 a path-valued option is checked in every spelling -----------------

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
    ("rev-parse", "--git-p=", True, "rev-parse-git-path-abbreviated-equals"),
    ("rev-parse", "--resolve-git-dir=", True, "rev-parse-resolve-git-dir-equals"),
    ("rev-parse", "--resolve-git-dir", False, "rev-parse-resolve-git-dir-separate"),
    ("rev-parse", "--resolve-g=", True, "rev-parse-resolve-git-dir-abbreviated-equals"),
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
        pytest.param(verb, prefix, glued, marks=GREEN_AFTER_W2, id=case_id)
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
        pytest.param(verb, prefix, marks=GREEN_AFTER_W2, id=case_id)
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


# --- W1.1 ls-remote reaches only origin ------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["--sor", "origin", "X"], marks=GREEN_AFTER_W2, id="abbreviated-sort"),
        pytest.param(["--so", "origin", "X"], marks=GREEN_AFTER_W2, id="abbreviated-sort-short"),
        pytest.param(["-to", "origin", "X"], marks=GREEN_AFTER_W2, id="bundled-server-option"),
        pytest.param(
            ["--server-o", "origin", "X"], marks=GREEN_AFTER_W2, id="abbreviated-server-option"
        ),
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


# --- W1.1 unknown, ambiguous and value-less options are refused -------------


@pytest.mark.parametrize(
    ("verb", "args"),
    [
        pytest.param("grep", ["--frobnicate", "x"], marks=GREEN_AFTER_W2, id="grep-unknown"),
        pytest.param(
            "grep", ["-e", "x", "--frobnicate"], marks=GREEN_AFTER_W2, id="grep-unknown-after-e"
        ),
        pytest.param("log", ["--frobnicate"], marks=GREEN_AFTER_W2, id="log-unknown"),
        pytest.param("status", ["-Q"], marks=GREEN_AFTER_W2, id="status-unknown-short"),
        pytest.param("ls-files", ["--frob"], marks=GREEN_AFTER_W2, id="ls-files-unknown"),
        pytest.param("diff", ["--sor=x"], marks=GREEN_AFTER_W2, id="diff-does-not-abbreviate"),
    ],
)
def test_unknown_option_is_refused(verb: str, args: list[str], tmp_path: Path) -> None:
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError, match="not available through this tool"):
        _validate(verb, args, tmp_path)


@pytest.mark.parametrize(
    ("verb", "args"),
    [
        pytest.param("grep", ["--co", "x"], marks=GREEN_AFTER_W2, id="grep-co"),
        pytest.param("ls-remote", ["--s", "origin"], marks=GREEN_AFTER_W2, id="ls-remote-s"),
    ],
)
def test_ambiguous_abbreviation_is_refused(verb: str, args: list[str], tmp_path: Path) -> None:
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError, match="not available through this tool"):
        _validate(verb, args, tmp_path)


@pytest.mark.parametrize(
    ("verb", "args"),
    [
        pytest.param("grep", ["-f"], marks=GREEN_AFTER_W2, id="grep-f"),
        pytest.param("ls-files", ["-X"], marks=GREEN_AFTER_W2, id="ls-files-X"),
        pytest.param("blame", ["-S"], marks=GREEN_AFTER_W2, id="blame-S"),
    ],
)
def test_missing_required_value_is_refused(verb: str, args: list[str], tmp_path: Path) -> None:
    _checkout(tmp_path)

    with pytest.raises(ToolRefusedError, match="requires a value"):
        _validate(verb, args, tmp_path)


# --- W1.2 leak tests through the tool ---------------------------------------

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
    [
        pytest.param(command, args, marks=GREEN_AFTER_W2, id=args[0])
        for command, args in _LEAK_CASES
    ],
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
