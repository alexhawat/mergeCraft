"""Git invocation guard constants and validators (#299 / D11).

Extracted from ``mcp/git.py`` (was inline at lines 20-315 before this PR).
``mcp/git.py`` re-exports every name from this module so existing
``monkeypatch`` targets keep resolving without modification.

The D11 extract splits the former monolithic ``_SUBCOMMAND_SHORT_FLAGS``
block into the three guard-question tables the issue names:

1. **Which short flags does each subcommand declare?** → ``_SUBCOMMAND_SHORT_FLAGS``
2. **Which subcommands own ``-C`` (so it is not git's chdir)?** → ``_SUBCOMMAND_OWNS_DASH_C``
3. **Which ``--output``-family spellings write a file?** → ``_OUTPUT_FLAG_SPELLINGS``

``_validate_git_invocation`` and the public MCP tool wrappers stay in ``git.py``.

Exports:
    _READONLY_SUBCOMMANDS -- frozenset of allowlisted read-only git subcommands.
    _REDIRECT_TO_TOOL -- dict mapping write verbs to their dedicated tool message.
    _CONFIG_FLAGS -- tuple of the git config-flag spellings (-c, --config-env).
    _BRANCH_READONLY_FLAGS -- frozenset of listing-only branch flags.
    _BRANCH_FLAGS_TAKING_VALUE -- frozenset of branch flags that consume a value arg.
    _SUBCOMMAND_SHORT_FLAGS -- per-subcommand declared short-flag letter sets.
    _SUBCOMMAND_OWNS_DASH_C -- subcommands where -C is their own flag, not git chdir.
    _OUTPUT_FLAG_SPELLINGS -- --output-family spellings that write a file.
    _GREP_PAGER_EXEC_LONG_SPELLINGS -- --open-files-in-pager spellings git resolves.
    _GREP_LONG_OPTIONS -- every long option git grep accepts, for abbreviation lookup.
    resolve_grep_long_option -- resolve a git grep long-option abbreviation to its name.
    reject_if_leading_dash -- raise if value starts with a dash.
    reject_special_ref -- raise if value is a special/symbolic ref.
    validate_tag_name -- raise if tag contains refspec/flag characters.
    validate_fetch_refspec -- refuse git_fetch refspecs that write outside origin's tracking refs.
    _is_config_flag -- true when token is a git config-flag spelling.
    _subcommand_declares_shorts -- true when subcommand owns every letter in token.
    _reject_config_flags -- raise on config flags or unrecognised short bundles.
    _reject_namespace_flag -- raise on --namespace spellings.
    _reject_no_index -- raise on --no-index spellings.
    _reject_credential_path_operands -- raise on credential-bearing path operands.
    _reject_branch_writes -- raise on branch write flags/positionals.
    _reject_file_writing_flags -- raise on --output-family flags for a subcommand.
    _reject_grep_pager_exec -- raise on ``git grep -O`` / --open-files-in-pager (#619).
    _reject_content_filter_exec -- raise on --textconv / --ext-diff (#623).
    _REFUSED_LONG_OPTIONS -- per-verb long options refused under any abbreviation.
    _EXACT_NAME_EXCEPTIONS -- exact option names forwarded although they prefix a refused one.
    _reject_refused_long_options -- raise on any spelling of a refused long option.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from mergecraft.mcp.shared import ToolRefusedError
from mergecraft.utils.git_setup import (
    reviewer_askpass_credentials_dir,
    reviewer_denied_relative_paths,
)
from mergecraft.utils.path_confinement import (
    expand_operand,
    is_denied_credential_path,
    names_git_directory,
    resolve_tool_path,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

# ---------------------------------------------------------------------------
# Q1 — Which subcommands are read-only? (#257 / D7)
# ---------------------------------------------------------------------------

# Read-only subcommand allowlist — everything else is rejected (#257 / D7).
_READONLY_SUBCOMMANDS: frozenset[str] = frozenset(
    {
        "status",
        "log",
        "diff",
        "show",
        "rev-parse",
        "describe",
        "ls-files",
        "blame",
        "cat-file",
        "rev-list",
        "branch",
        "show-ref",
        "for-each-ref",
        "ls-remote",
        "config",
        # #619 Task 6 — both strictly read-only. ``grep`` needs the two
        # dedicated guards below (``_reject_grep_pager_exec``, the
        # ``_SUBCOMMAND_OWNS_DASH_C`` entry); ``ls-tree`` needs neither — it
        # has no pager-exec flag and no output-file flag, so the existing
        # path-confinement checks (``_validate_positional_path_confinement``)
        # are the whole story for it.
        "grep",
        "ls-tree",
        # #1077 — strictly read-only; every form (``A B``, ``--all``,
        # ``--octopus``, ``--independent``, ``--is-ancestor``, ``--fork-point``)
        # only reads the commit graph, and ``config/trust_policy.py`` itself
        # runs ``merge-base --is-ancestor`` internally. No write-ish flag
        # exists, so the shared ref/path confinement the rest of the allowlist
        # gets (``rev-parse`` included) is the whole guard story here too —
        # the prompts teach ``git diff --merge-base``, so refusing the bare
        # verb only burned agent turns.
        "merge-base",
    }
)
# Rejected verbs that have a dedicated tool. Not an auth gate — a redirect
# table, consulted before the allowlist so the agent is told where to go rather
# than only that it cannot go here.
_REDIRECT_TO_TOOL: dict[str, str] = {
    "push": "repository mutation is not available in review-only runs",
    "fetch": "use git_fetch instead",
    "pull": "use git_fetch to read remote refs; merging is not available",
    "clone": "use checkout_repo / checkout_pr",
}
# Flags that enable arbitrary code execution via git alias expansion.
# Rejected unconditionally regardless of payload.shell (#257 / D7).
_CONFIG_FLAGS: tuple[str, ...] = ("-c", "--config-env")
# ``branch`` is allowlisted for listing only. Every other flag either writes
# (delete / move / copy / upstream / description edit) or is unknown, so the
# guard is an allowlist rather than a blocklist: a new git release cannot add a
# write flag this tool then forwards.
_BRANCH_READONLY_FLAGS: frozenset[str] = frozenset(
    {
        "-a",
        "-r",
        "-v",
        "-vv",
        "--all",
        "--remotes",
        "--list",
        "--merged",
        "--no-merged",
        "--contains",
        "--no-contains",
        "--points-at",
        "--show-current",
        "--verbose",
        "--sort",
        "--format",
        "--color",
        "--no-color",
        "--column",
        "--no-column",
        "-i",
        "--ignore-case",
    }
)
_BRANCH_FLAGS_TAKING_VALUE: frozenset[str] = frozenset(
    {"--contains", "--no-contains", "--points-at", "--merged", "--no-merged", "--sort", "--format"}
)
# ``config`` is read-only only for lookups. Writes and credential-bearing keys
# stay off the reviewer surface (plan 13 / D12).
_CONFIG_READONLY_FLAGS: frozenset[str] = frozenset({"--get", "--get-all"})
_CONFIG_FLAGS_TAKING_VALUE: frozenset[str] = frozenset({"--get", "--get-all"})

# ---------------------------------------------------------------------------
# Q2 — Which short flags does each allowlisted subcommand declare?
# ---------------------------------------------------------------------------
# Short letters each allowlisted subcommand defines for itself, and the single
# home of that policy. Short flags are subcommand-scoped: ``-c`` is ``--cached``
# to ``ls-files`` and the combined-diff selector to ``log``/``show``, while to
# ``status`` it can only be git's alias-executing config flag. A flat blocklist
# cannot express that, and reading it as one refused real read-only usage
# (``ls-files -co``).
_SUBCOMMAND_SHORT_FLAGS: dict[str, frozenset[str]] = {
    "ls-files": frozenset("cdikmostuvz"),
    "log": frozenset("cmpuz"),
    "show": frozenset("cmpuz"),
    "diff": frozenset("mpuz"),
    # ``branch`` is listing-only here. Bundling is real (``branch -av``) and
    # repetition is meaningful (``-vvv``), so the check is per letter; every
    # write letter — ``d``/``D``/``m``/``M``/``c``/``C`` — is absent, which is
    # what keeps the bundled write forms refused.
    "branch": frozenset("arvi"),
    "show-ref": frozenset("dhns"),
    "for-each-ref": frozenset("cq"),
    "ls-remote": frozenset("ht"),
    "config": frozenset(),
    # #619 Task 6 — context/pattern/list flags: -n line numbers, -i ignore-case,
    # -l/-L files-with/without-matches, -w word-regexp, -v invert-match,
    # -e pattern, -f pattern-file, -h no-filename, -c count, -A/-B/-C context
    # lines, -E/-F/-P regexp-engine selectors. Deliberately excludes ``O``
    # (``--open-files-in-pager``, rejected outright by
    # ``_reject_grep_pager_exec`` — declaring it here would only make it
    # eligible for the ``-c``-bundling carve-out, which is not the guard that
    # flag needs) and every other letter not in this set, so an undeclared
    # bundle is still refused wherever ``_subcommand_declares_shorts`` is
    # consulted (the ``-c`` ambiguity check).
    "grep": frozenset("nilLwvefhcABCEFP"),
    # #619 Task 6 — -d directories-only, -l long format, -r recursive,
    # -t show trees, -z NUL-terminate. No write, no pager-exec, no
    # output-file letter among git's real ls-tree flags.
    "ls-tree": frozenset("dlrtz"),
    # #1077 — ``-a`` (``--all``) is merge-base's only short flag; the read
    # forms are otherwise long-only. Declaring it keeps a bare ``-c`` after
    # the verb refused (merge-base defines no ``-c``), exactly like rev-parse.
    "merge-base": frozenset("a"),
}

# ---------------------------------------------------------------------------
# Q3 — Which subcommands own ``-C`` (not git's chdir)?
# ---------------------------------------------------------------------------
# Subcommands that define ``-C`` themselves, where it is not git's chdir option
# and must not be pulled into the global slot. It means find-copies to ``diff``,
# ``log`` and ``show``, whitespace-insensitive blame to ``blame``, and
# copy-force to ``branch`` — a write, which ``_reject_branch_writes`` refuses on
# its own; what matters here is only that none of them is the chdir option.
# #619 Task 6 — ``grep -C<n>`` is context lines (paired with -A/-B), not the
# global chdir option; without this entry ``_extract_global_opts`` would hoist
# it into the global slot and produce a nonsense invocation (``git -C <n>
# grep ...`` with ``<n>`` — a context-line count — parsed as a directory).
_SUBCOMMAND_OWNS_DASH_C: frozenset[str] = frozenset(
    {"diff", "log", "show", "blame", "branch", "grep"}
)

# ---------------------------------------------------------------------------
# Q4 — Which ``--output``-family flags write a file?
# ---------------------------------------------------------------------------
# Flags of an allowlisted read-only subcommand that write a file. The subcommand
# allowlist constrains the verb, not the flags the verb accepts. Every abbreviation
# of ``--output`` git actually resolves is named: ``--out``/``--outp``/``--outpu``
# are ambiguous with the ``--output-indicator-*`` family and git refuses them
# itself, and so are the shorter ``--o``/``--ou``, which is why matching these
# four exactly suffices. ``-o`` is scoped, because it is ``--others`` to
# ``ls-files`` and writes nothing.
_OUTPUT_FLAG_SPELLINGS: frozenset[str] = frozenset({"--out", "--outp", "--outpu", "--output"})

# Verbs for which ``-o`` is a read-only option of its own, not the output-file
# family: ``ls-files -o`` is ``--others`` and ``ls-remote -o`` is
# ``--server-option``. ``_reject_file_writing_flags`` must not call either a
# write; ``ls-remote``'s ``-o`` is refused for its own reason by the option table.
_DASH_O_IS_NOT_OUTPUT: frozenset[str] = frozenset({"ls-files", "ls-remote"})

# ---------------------------------------------------------------------------
# Q5 — Which ``git grep`` spellings execute an arbitrary pager command?
# ---------------------------------------------------------------------------
# ``git grep -O[<pager>]`` / ``--open-files-in-pager[=<pager>]`` shells out to
# the named pager (or ``$PAGER``) with the matched files as arguments — a real
# RCE vector, not just a write. Every unambiguous abbreviation git itself
# resolves is named: ``--o`` and ``--on`` are ambiguous with ``--only-
# matching`` (git refuses those itself), so the shortest safe prefix is
# ``--op``; every longer prefix up to the full spelling resolves the same way.
_GREP_PAGER_EXEC_LONG_SPELLINGS: frozenset[str] = frozenset(
    {
        "--op",
        "--ope",
        "--open",
        "--open-",
        "--open-f",
        "--open-fi",
        "--open-fil",
        "--open-file",
        "--open-files",
        "--open-files-",
        "--open-files-i",
        "--open-files-in",
        "--open-files-in-",
        "--open-files-in-p",
        "--open-files-in-pa",
        "--open-files-in-pag",
        "--open-files-in-page",
        "--open-files-in-pager",
    }
)

# Every long option ``git grep`` accepts (``git grep --git-completion-helper-all``,
# git 2.53), negations included. git resolves any unique prefix of one of these,
# so a guard keyed on full names (``--after-context``) misses ``--after=60``;
# resolving against the whole list keeps ambiguous prefixes (``--a``, ``--co``)
# unresolved, as git itself refuses them.
_GREP_LONG_OPTIONS: frozenset[str] = frozenset(
    [
        "--after-context",
        "--all-match",
        "--and",
        "--basic-regexp",
        "--before-context",
        "--break",
        "--cached",
        "--color",
        "--column",
        "--context",
        "--count",
        "--exclude-standard",
        "--ext-grep",
        "--extended-regexp",
        "--files-with-matches",
        "--files-without-match",
        "--fixed-strings",
        "--full-name",
        "--function-context",
        "--heading",
        "--ignore-case",
        "--index",
        "--invert-match",
        "--line-number",
        "--max-count",
        "--max-depth",
        "--name-only",
        "--no-all-match",
        "--no-basic-regexp",
        "--no-break",
        "--no-cached",
        "--no-color",
        "--no-column",
        "--no-context",
        "--no-count",
        "--no-exclude-standard",
        "--no-ext-grep",
        "--no-extended-regexp",
        "--no-files-with-matches",
        "--no-files-without-match",
        "--no-fixed-strings",
        "--no-full-name",
        "--no-function-context",
        "--no-heading",
        "--no-ignore-case",
        "--no-index",
        "--no-invert-match",
        "--no-line-number",
        "--no-max-count",
        "--no-name-only",
        "--no-null",
        "--no-only-matching",
        "--no-open-files-in-pager",
        "--no-perl-regexp",
        "--no-quiet",
        "--no-recurse-submodules",
        "--no-recursive",
        "--no-show-function",
        "--no-text",
        "--no-textconv",
        "--no-threads",
        "--no-untracked",
        "--no-word-regexp",
        "--not",
        "--null",
        "--only-matching",
        "--open-files-in-pager",
        "--or",
        "--perl-regexp",
        "--quiet",
        "--recurse-submodules",
        "--recursive",
        "--show-function",
        "--text",
        "--textconv",
        "--threads",
        "--untracked",
        "--word-regexp",
    ]
)


def resolve_grep_long_option(token: str) -> str:
    """Return the ``git grep`` long option *token* names, abbreviation resolved.

    *token* may carry ``=value``; only the name is returned. A name that is
    exact, unknown, or an ambiguous prefix comes back unchanged.
    """
    name = token.split("=", 1)[0]
    if name in _GREP_LONG_OPTIONS:
        return name
    matches = [option for option in _GREP_LONG_OPTIONS if option.startswith(name)]
    return matches[0] if len(matches) == 1 else name


# ---------------------------------------------------------------------------
# Q6 — Which flags run a configured content filter? (#623)
# ---------------------------------------------------------------------------
# ``--textconv`` and ``--ext-diff`` make git shell out to the command named by
# ``diff.<driver>.textconv`` / ``diff.external``. That is the same class as
# ``grep -O``: command execution reached through a read-only verb. It is not
# exploitable on its own — defining a driver needs ``-c``/``--config-env``
# (refused unconditionally by ``_reject_config_flags``) or a writable
# ``.git/config`` — but the guard is the thing that keeps it that way, so the
# flags are refused rather than left resting on a second control.
#
# Applied to every allowlisted verb, not only ``grep``: ``show``, ``log``,
# ``diff`` and ``blame`` all accept both flags and all predate #619's grep
# entry, so scoping this to ``grep`` would leave the older half of the gap open.
#
# ``--no-textconv`` / ``--no-ext-diff`` are the *disabling* spellings and stay
# allowed. ``--text`` (``-a``) is a different flag and is unaffected: git
# resolves an exact match first, so only ``--textc`` and longer reach
# ``--textconv``.
_CONTENT_FILTER_EXEC_SPELLINGS: frozenset[str] = frozenset(
    {
        "--textc",
        "--textco",
        "--textcon",
        "--textconv",
        "--ext",
        "--ext-",
        "--ext-d",
        "--ext-di",
        "--ext-dif",
        "--ext-diff",
        "--external-diff",
    }
)

# ---------------------------------------------------------------------------
# Q7 — Which long-option abbreviations reach a refused option?
# ---------------------------------------------------------------------------
# Verbs built on git's parse-options resolve any unique prefix of a long option,
# so an exact-spelling guard misses ``grep --no-inde`` (``--no-index``) or
# ``cat-file --tex`` (``--textconv``). Which prefixes are unique depends on the
# git release: ``cat-file --filter`` is its own object-filter option in git 2.53
# but an abbreviation of ``--filters`` (smudge-filter execution) in the 2.39.5
# Debian bookworm ships in the review image. So every prefix of a refused option
# is refused, whatever this git's option list says, and an exact option name
# that is also such a prefix is forwarded only when listed in
# ``_EXACT_NAME_EXCEPTIONS``. The diff family (``diff``, ``log``, ``show``) and
# git's own global options do not abbreviate in 2.39.5 or 2.53, so the exact
# spellings in Q4-Q6 already cover them.
#
# ``grep --untracked`` / ``--no-exclude-standard`` widen the search to untracked
# and ignored files — mergeCraft's own scratch (askpass helper, OpenCode
# ``auth.json``) whenever the run temp dir sits inside the checkout — which no
# path operand names, so ``_reject_credential_path_operands`` never sees them.
# ``blame --contents`` / ``--ignore-revs-file`` read a file named by a flag
# value that positional confinement does not inspect. ``ls-remote
# --upload-pack`` / ``--exec`` name a command git runs.
_REFUSED_LONG_OPTIONS: dict[str, dict[str, str]] = {
    "grep": {
        "--untracked": "searches untracked files, including mergeCraft's own scratch",
        "--no-exclude-standard": "searches ignored files, including mergeCraft's own scratch",
    },
    "cat-file": {
        "--textconv": "runs a git-config content filter — arbitrary command execution",
        "--filters": "runs a git-config smudge filter — arbitrary command execution",
    },
    "blame": {
        "--contents": "reads a file the reviewer surface cannot confine",
        "--ignore-revs-file": "reads a file the reviewer surface cannot confine",
    },
    "ls-remote": {
        "--upload-pack": "names a command git runs — arbitrary command execution",
        "--exec": "names a command git runs — arbitrary command execution",
    },
}
# Exact option names that are prefixes of a refused option but name a different
# option in every git release checked (``git <verb> --git-completion-helper-all``
# on 2.39.5 and 2.53.0). Add one only after checking the oldest git shipped.
_EXACT_NAME_EXCEPTIONS: dict[str, frozenset[str]] = {
    # ``--ignore-rev <rev>`` (since 2.23), not ``--ignore-revs-file``.
    "blame": frozenset({"--ignore-rev"}),
}


def _names_prefix_of(token: str, options: frozenset[str] | dict[str, str]) -> str | None:
    """Return the option in *options* that *token* is a prefix of, if any.

    *token* may carry ``=value``; only the name is compared. A non-option token,
    or a bare ``--``, names nothing.
    """
    if not token.startswith("--") or token == "--":
        return None
    name = token.split("=", 1)[0]
    return next((option for option in sorted(options) if option.startswith(name)), None)


def _refused_long_option(token: str, subcommand: str) -> str | None:
    """Return the refused option *token* could name for *subcommand*, if any.

    A prefix that is ambiguous in this git is refused too: it errors here
    anyway, and an older or newer git without the other candidate resolves it
    to the refused option.
    """
    refused = _REFUSED_LONG_OPTIONS.get(subcommand)
    if not refused:
        return None
    if token.split("=", 1)[0] in _EXACT_NAME_EXCEPTIONS.get(subcommand, frozenset()):
        return None
    return _names_prefix_of(token, refused)


# ---------------------------------------------------------------------------
# Ref-validation helpers
# ---------------------------------------------------------------------------

_SYMBOLIC_REFS: frozenset[str] = frozenset({"HEAD", "FETCH_HEAD", "ORIG_HEAD", "MERGE_HEAD"})
_BAD_REF_CHARS: re.Pattern[str] = re.compile(r"[:+^~?*[\\\s]")


def reject_if_leading_dash(value: str, kind: str) -> None:
    """Raise ``ToolRefusedError`` when *value* starts with a dash.

    Args:
        value: The ref or path string to check.
        kind: Human-readable label used in the error message.
    """
    if value.startswith("-"):
        msg = f"Blocked: {kind} '{value}' starts with '-' — git could parse it as a flag."
        raise ToolRefusedError(msg)


def reject_special_ref(value: str, kind: str) -> None:
    """Raise ``ToolRefusedError`` when *value* is a special or symbolic git ref.

    Args:
        value: The ref string to check.
        kind: Human-readable label used in the error message.
    """
    reject_if_leading_dash(value, kind)
    if value.startswith("refs/"):
        msg = f"Blocked: {kind} '{value}' is a fully-qualified ref path. Use a bare branch name."
        raise ToolRefusedError(msg)
    if value in _SYMBOLIC_REFS:
        msg = f"Blocked: {kind} '{value}' is a git symbolic ref, not a branch name."
        raise ToolRefusedError(msg)
    match = _BAD_REF_CHARS.search(value)
    if match:
        msg = (
            f"Blocked: {kind} '{value}' contains '{match.group(0)}', which git "
            "interprets as refspec/revision syntax."
        )
        raise ToolRefusedError(msg)


def validate_tag_name(tag: str) -> None:
    """Raise ``ToolRefusedError`` when *tag* contains refspec or flag characters.

    Args:
        tag: Tag name string to validate.
    """
    reject_if_leading_dash(tag, "tag")
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", tag):
        msg = f"Blocked: tag '{tag}' contains characters that could be parsed as a refspec or flag."
        raise ToolRefusedError(msg)


_REMOTE_TRACKING_PREFIX = "refs/remotes/origin/"


def validate_fetch_refspec(refspec: str) -> str:
    """Return *refspec* when ``git_fetch`` may run it, else raise ``ToolRefusedError``.

    ``git_fetch`` is a repository-read tool, so a refspec may only name a
    branch on ``origin`` and, optionally, store it in that branch's own
    remote-tracking ref. Validating the source alone let ``main:main``,
    ``x:refs/tags/v1`` or ``feature:refs/remotes/origin/main`` rewrite local
    branches, tags or the base the reviewer diffs against (#1236). A forced
    (``+``) update, an empty side, a negative (``^``) refspec and any second
    refspec are refused rather than parsed.

    Args:
        refspec (str): The ``refspec`` argument the agent passed.

    Returns:
        str: The refspec, unchanged, ready to append to the ``git fetch`` argv.

    Raises:
        ToolRefusedError: When the refspec is forced, empty on either side, or
            writes anywhere but ``refs/remotes/origin/<source>``.

    Examples:
        >>> validate_fetch_refspec("main:refs/remotes/origin/main")
        'main:refs/remotes/origin/main'

        >>> validate_fetch_refspec("main")
        'main'
    """
    if refspec.startswith("+"):
        msg = f"Blocked: refspec '{refspec}' requests a forced update; drop the leading '+'."
        raise ToolRefusedError(msg)
    source, sep, destination = refspec.partition(":")
    if not source:
        msg = f"Blocked: refspec '{refspec}' has an empty source; name a branch on origin."
        raise ToolRefusedError(msg)
    reject_special_ref(source, "refspec")
    if not sep:
        return refspec
    expected = f"{_REMOTE_TRACKING_PREFIX}{source}"
    if destination != expected:
        msg = (
            f"Blocked: refspec destination '{destination}' is not '{expected}'. "
            "git_fetch only stores a branch in its own remote-tracking ref; "
            f"use '{source}:{expected}' or omit the destination."
        )
        raise ToolRefusedError(msg)
    return refspec


# ---------------------------------------------------------------------------
# Config-flag guards
# ---------------------------------------------------------------------------


def _is_config_flag(token: str) -> bool:
    """Whether *token* is a spelling of git's ``-c`` / ``--config-env`` itself.

    Covers the spaced forms (``-c key=value``), the inline long form
    (``--config-env=key=VAR``) and the glued short form (``-ckey=value``) — the
    last identified by the ``=`` a config assignment always carries, since
    ``git -cfoo`` with no value is an error git refuses on its own. ``-C`` is a
    different flag and stays allowed: the comparison is case-sensitive.

    This says nothing about whether the token is *acceptable*: a bare ``-c`` is
    also ``log``'s combined-diff selector, which is what
    ``_subcommand_declares_shorts`` is for.
    """
    if token in _CONFIG_FLAGS or token.startswith("--config-env="):
        return True
    return token.startswith("-c") and len(token) > 2 and "=" in token


def _subcommand_declares_shorts(token: str, subcommand: str) -> bool:
    """Whether *subcommand* defines every short letter bundled in *token*.

    Short flags are subcommand-scoped, so this — not the config-flag test — is
    what tells ``ls-files -co`` and ``log -c`` (read-only invocations) apart from
    ``status -c`` (which can only be git's config flag, misplaced). With no
    subcommand in hand — the pre-subcommand global slot — nothing is declared and
    the strict reading applies.
    """
    known = _SUBCOMMAND_SHORT_FLAGS.get(subcommand, frozenset())
    return all(char in known for char in token[1:])


def _config_flag_message(token: str) -> str:
    return f"Blocked: '{token}' can execute arbitrary code via git alias expansion."


def _bare_dash_c_message(subcommand: str) -> str:
    """Explain a refused bare ``-c`` without claiming the token is the config flag.

    A bare ``-c`` carries no key=value, so nothing in it says whether it is
    git's config flag misplaced after the verb or the subcommand's own short
    flag. The guard refuses it on that ambiguity, not on evidence of an alias
    payload, and the message has to say so: ``git blame -c`` is a real
    read-only invocation and ``git diff -c`` is one git accepts silently.
    """
    forwarded = ", ".join(
        sorted(name for name, shorts in _SUBCOMMAND_SHORT_FLAGS.items() if "c" in shorts)
    )
    return (
        f"Blocked: '{subcommand} -c' — a bare '-c' cannot be told apart from git's own "
        f"config flag at this position, and '{subcommand}' is not recorded as defining "
        f"'-c', so it is refused rather than forwarded. Subcommands whose '-c' is "
        f"forwarded: {forwarded}."
    )


def _reject_config_flags(tokens: list[str], *, subcommand: str = "") -> None:
    """Reject git's config flag, and any ``-c`` token *subcommand* cannot own.

    ``-c`` / ``--config-env`` let an agent inject an alias-expansion shell
    command regardless of ``payload.shell``, and rejection is unconditional —
    there is no safe-key allowlist for ``-c``. Two other ``-c``-shaped tokens
    are refused for their own reasons and with their own messages: a bare
    ``-c`` after a subcommand that does not declare it, which is ambiguous
    rather than proven hostile, and an unrecognised short bundle.

    Raises:
        ToolRefusedError: on any of the three refusals.
    """
    for tok in tokens:
        if tok.startswith("--"):
            if _is_config_flag(tok):
                raise ToolRefusedError(_config_flag_message(tok))
            continue
        if not tok.startswith("-c") or _subcommand_declares_shorts(tok, subcommand):
            continue
        if tok == "-c" and subcommand:
            raise ToolRefusedError(_bare_dash_c_message(subcommand))
        if _is_config_flag(tok):
            raise ToolRefusedError(_config_flag_message(tok))
        msg = f"Blocked: '{tok}' bundles short flags {subcommand or 'git'} does not define."
        raise ToolRefusedError(msg)


def _reject_namespace_flag(tokens: list[str]) -> None:
    """Raise ToolRefusedError if any token is a ``--namespace`` spelling.

    ``--namespace`` sets ``GIT_NAMESPACE``, a ref-namespace prefix rather than a
    filesystem path, so ``confine_to_workspace`` cannot bound it the way it
    bounds ``-C`` / ``--git-dir`` / ``--work-tree``. Only ``upload-pack``,
    ``receive-pack`` and ``upload-archive`` consume it, and none of those is on
    the read-only allowlist, so refusal costs the reviewer no capability while
    keeping the pre-subcommand slot to options this tool can validate.
    """
    for tok in tokens:
        if tok == "--namespace" or tok.startswith("--namespace="):
            msg = (
                f"Blocked: '{tok}' sets a ref namespace the reviewer surface "
                "cannot confine, and no read-only subcommand honours it."
            )
            raise ToolRefusedError(msg)


def _no_index_message(token: str) -> str:
    return (
        f"Blocked: '{token}' makes git compare files outside any repository — "
        "the reviewer surface cannot confine paths when --no-index is set, "
        "and no read-only workflow needs it."
    )


def _reject_no_index(tokens: list[str], *, subcommand: str = "") -> None:
    """Raise ToolRefusedError if any token is a ``--no-index`` spelling (plan 13 / D9).

    ``--no-index`` tells git to diff paths without a repository, which bypasses
    every workspace confinement rule on the operands that follow. ``diff``
    matches it exactly (2.39.5 reads ``--no-inde`` as ``--no-indent-heuristic``,
    2.53 refuses it as ambiguous), but ``grep`` resolves abbreviations, so every
    prefix of ``--no-index`` is refused there, as in ``_refused_long_option``.
    """
    for tok in tokens:
        if tok == "--no-index" or tok.startswith("--no-index="):
            raise ToolRefusedError(_no_index_message(tok))
        if subcommand == "grep" and _names_prefix_of(tok, frozenset({"--no-index"})):
            raise ToolRefusedError(_no_index_message(tok))


def _reject_refused_long_options(args: list[str], *, subcommand: str) -> None:
    """Refuse *subcommand*'s long options in ``_REFUSED_LONG_OPTIONS``, abbreviated or not.

    Every argument is checked, including those after a ``--``. Git does not end
    option parsing at a ``--`` that is the value of a value-taking option: in
    ``grep -e -- --untracked -e x`` the ``--`` is the first pattern and
    ``--untracked`` still applies. Finding the real end of options would mean a
    per-verb table of value-taking options that drifts with git releases, so
    this fails closed instead, like the ``--no-index``, pager and content-filter
    guards. The cost is refusing a pattern or pathspec spelled like a refused
    option.

    Raises:
        ToolRefusedError: when an argument names a refused option.
    """
    for arg in args:
        name = _refused_long_option(arg, subcommand)
        if name is not None:
            reason = _REFUSED_LONG_OPTIONS[subcommand][name]
            msg = f"Blocked: '{subcommand} {arg}' ({name}) {reason}."
            raise ToolRefusedError(msg)


def _split_end_of_options(args: list[str]) -> tuple[list[str], list[str]]:
    """Split *args* at the first ``--``.

    The first ``--`` may be an option value (``grep -e --``) rather than git's
    end of options, so this can split earlier than git does. Callers must only
    get stricter from that: path confinement and the credential scan treat
    every token after it as a path, a superset of git's own paths. An option
    guard must not skip the tail; see ``_reject_refused_long_options``.
    """
    if "--" in args:
        idx = args.index("--")
        return args[:idx], args[idx + 1 :]
    return args, []


def _operands_for_credential_scan(args: list[str]) -> list[str]:
    """Collect subcommand operands that may name a filesystem path."""
    before, after = _split_end_of_options(args)
    operands = list(after)
    for tok in before:
        if tok.startswith("-"):
            continue
        operands.append(tok)
    return operands


def _path_from_git_operand(operand: str) -> str:
    """Extract the file path from a ``rev:path`` operand, or return *operand*."""
    if ":" in operand:
        return operand.split(":", 1)[1]
    return operand


def _is_denied_credential_path(
    path: str, *, cwd: str, tmpdir: str, checkout_roots: Sequence[str] = ()
) -> bool:
    """Delegate to the shared resolve-then-match denylist (one rule for every tool)."""
    return is_denied_credential_path(path, cwd=cwd, tmpdir=tmpdir, checkout_roots=checkout_roots)


def _credential_path_message(path: str) -> str:
    name = Path(path).name or path
    return (
        f"Blocked: reading '{name}' is not permitted — credential material "
        "must not reach tool output."
    )


def _reject_credential_path_operands(
    args: list[str], *, cwd: str, tmpdir: str, checkout_roots: Sequence[str] = ()
) -> None:
    """Refuse operands that name git credential stores or the askpass tree (D10)."""
    for operand in _operands_for_credential_scan(args):
        path = _path_from_git_operand(operand)
        if _is_denied_credential_path(path, cwd=cwd, tmpdir=tmpdir, checkout_roots=checkout_roots):
            raise ToolRefusedError(_credential_path_message(path))


_SHELL_CHDIR_WORDS: frozenset[str] = frozenset({"cd", "pushd"})
# Characters that end a word. A token made only of these is an operator: a
# command separator, a newline, or a redirection.
_SHELL_PUNCTUATION = ";&|()<>\n"
_SHELL_REDIRECTIONS: frozenset[str] = frozenset(
    {"<", ">", ">>", "<<", "<<<", ">&", "<&", "&>", "&>>", "<>", ">|"}
)
# Words that may precede a command word without being one.
_SHELL_KEYWORDS: frozenset[str] = frozenset(
    {"if", "then", "elif", "else", "fi", "do", "done", "while", "until", "for", "in"}
    | {"{", "}", "!", "time", "case", "esac", "select", "function"}
)
# Builtins whose operands are ``NAME=value`` assignments.
_SHELL_ASSIGNMENT_BUILTINS: frozenset[str] = frozenset({"export", "local", "declare", "readonly"})
_SHELL_ASSIGNMENT_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", re.DOTALL)
_SHELL_VARIABLE_RE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
# Commands that only list, test or name a directory. A git directory may be
# their operand; every other command is treated as one that may read contents.
_GIT_DIR_METADATA_COMMANDS: frozenset[str] = frozenset(
    {"ls", "test", "[", "[[", "stat", "du", "cd", "pushd", "echo", "printf", "file"}
    | {"realpath", "tree"}
)
# Options whose value excludes or matches a name rather than naming a path to
# read. The long spellings mean that to every command that has them; the
# single-dash ones are scoped to the command that defines them, because the
# same letters are a plain flag elsewhere.
_SHELL_EXCLUSION_OPTIONS: frozenset[str] = frozenset(
    {"--exclude-dir", "--exclude", "--glob", "--iglob", "--ignore", "--ignore-dir"}
)
_SHELL_COMMAND_EXCLUSION_OPTIONS: dict[str, frozenset[str]] = {
    "find": frozenset(
        {"-path", "-ipath", "-wholename", "-iwholename", "-name", "-iname", "-regex", "-iregex"}
    ),
    "rg": frozenset({"-g"}),
    "tree": frozenset({"-I"}),
}
# Upper bound on the alternatives one word's brace expressions are expanded to.
_SHELL_BRACE_LIMIT = 256


class _BraceLimitError(ValueError):
    """A word has more brace alternatives than the check evaluates."""


@dataclass(frozen=True)
class _ShellWord:
    """One candidate path in a command, with the command it is handed to."""

    text: str
    # The command word of the simple command this word is an operand of; empty
    # for the command word itself, an assignment value or a redirection target.
    operand_of: str = ""
    # The value of an exclusion or pattern option.
    exclusion: bool = False


def _logical_shell_text(command: str) -> str:
    """Join continued lines of *command* and drop its ``#`` comments, as the shell does.

    A backslash-newline is removed, so the text on both sides forms one word.
    It is kept inside single quotes, and it does not continue a comment. A
    ``#`` starts a comment only at the start of a word and outside quotes; an
    escaped space belongs to its word. The newline that ends a comment is kept
    because it separates commands.
    """
    kept: list[str] = []
    quote = ""
    escaped = False
    in_comment = False
    word_start = True
    for char in command:
        if in_comment:
            if char != "\n":
                continue
            in_comment = False
        if escaped:
            escaped = False
            if char == "\n":
                # ``word_start`` still describes the text before the backslash.
                kept.pop()
                continue
            kept.append(char)
            word_start = False
            continue
        if char == "\\" and quote != "'":
            escaped = True
            kept.append(char)
            continue
        if quote:
            if char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char == "#" and word_start:
            in_comment = True
            continue
        kept.append(char)
        word_start = not quote and (char.isspace() or char in _SHELL_PUNCTUATION)
    return "".join(kept)


def _shell_tokens(command: str) -> list[str]:
    """Split *command* into words and operator tokens (newlines included)."""
    text = _logical_shell_text(command)
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=_SHELL_PUNCTUATION)
        lexer.whitespace_split = True
        lexer.whitespace = " \t\r"
        lexer.commenters = ""
        return list(lexer)
    except ValueError:
        # Unbalanced quoting: fall back to whitespace words, one command a line.
        tokens: list[str] = []
        for line in text.splitlines():
            tokens.extend(word.strip("\"'") for word in line.split())
            tokens.append("\n")
        return [token for token in tokens if token]


def _is_exclusion_option(command_word: str, option: str) -> bool:
    return option in _SHELL_EXCLUSION_OPTIONS or option in _SHELL_COMMAND_EXCLUSION_OPTIONS.get(
        command_word, frozenset()
    )


def _is_operator(token: str) -> bool:
    return bool(token) and all(char in _SHELL_PUNCTUATION for char in token)


def _matching_brace(word: str, start: int) -> int | None:
    depth = 0
    for index in range(start, len(word)):
        if word[index] == "{":
            depth += 1
        elif word[index] == "}":
            depth -= 1
            if depth == 0:
                return index
    return None


def _split_top_level_commas(body: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for char in body:
        if char == "," and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        current.append(char)
    parts.append("".join(current))
    return parts


def _brace_alternatives(word: str) -> list[str]:
    """Expand ``a{b,c}d`` the way the shell does, innermost alternatives included.

    A ``${NAME}`` reference and a brace pair without a top-level comma are left
    as written.

    Raises:
        _BraceLimitError: past :data:`_SHELL_BRACE_LIMIT` alternatives.
    """
    pending = [word]
    done: list[str] = []
    while pending:
        if len(pending) + len(done) > _SHELL_BRACE_LIMIT:
            raise _BraceLimitError(word)
        current = pending.pop()
        expanded = False
        search_from = 0
        while not expanded:
            start = current.find("{", search_from)
            if start < 0:
                break
            end = _matching_brace(current, start)
            if end is None:
                break
            alternatives = _split_top_level_commas(current[start + 1 : end])
            if (start > 0 and current[start - 1] == "$") or len(alternatives) < 2:
                search_from = start + 1
                continue
            pending.extend(current[:start] + option + current[end + 1 :] for option in alternatives)
            expanded = True
        if not expanded:
            done.append(current)
    return done


def _expand_variables(word: str, variables: dict[str, str]) -> str:
    """Substitute ``$NAME`` / ``${NAME}`` for names in *variables*; leave the rest."""

    def _substitute(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        return variables.get(name, match.group(0))

    return _SHELL_VARIABLE_RE.sub(_substitute, word)


def _word_alternatives(token: str, variables: dict[str, str]) -> list[str]:
    return [_expand_variables(option, variables) for option in _brace_alternatives(token)]


def _shell_words(command: str, *, variables: dict[str, str]) -> list[_ShellWord]:
    """Return every candidate path in *command* with the command it is handed to.

    Best-effort reading of the command text: words are split at operators
    (separators, newlines, redirections with or without spaces), brace
    alternatives are expanded, and ``$NAME`` / ``${NAME}`` are substituted from
    *variables* and from assignments earlier in the command. *variables* is
    updated with those assignments.

    Raises:
        _BraceLimitError: when a word has too many brace alternatives.
    """
    words: list[_ShellWord] = []
    tokens = _shell_tokens(command)
    command_word: str | None = None
    redirect_target = False
    exclusion_value = False
    for index, token in enumerate(tokens):
        if _is_operator(token):
            if token in _SHELL_REDIRECTIONS:
                redirect_target = True
            else:
                command_word, redirect_target, exclusion_value = None, False, False
            continue
        following = tokens[index + 1] if index + 1 < len(tokens) else ""
        if token.isdigit() and following in _SHELL_REDIRECTIONS:
            continue
        alternatives = _word_alternatives(token, variables)
        if redirect_target:
            redirect_target = False
            words.extend(_ShellWord(text) for text in alternatives)
            continue
        assignment = _SHELL_ASSIGNMENT_RE.fullmatch(token)
        if assignment is not None and (
            command_word is None or command_word in _SHELL_ASSIGNMENT_BUILTINS
        ):
            values = _word_alternatives(assignment.group(2), variables)
            variables[assignment.group(1)] = values[0]
            words.extend(_ShellWord(value) for value in values)
            continue
        if command_word is None:
            if token in _SHELL_KEYWORDS:
                continue
            command_word = Path(alternatives[0]).name or alternatives[0]
            words.extend(_ShellWord(text) for text in alternatives)
            continue
        if exclusion_value:
            exclusion_value = False
            words.extend(_ShellWord(text, command_word, exclusion=True) for text in alternatives)
            continue
        for text in alternatives:
            option, glued, value = text.partition("=")
            if text.startswith("-"):
                if glued and value:
                    exclusion = _is_exclusion_option(command_word, option)
                    words.append(_ShellWord(value, command_word, exclusion=exclusion))
                elif _is_exclusion_option(command_word, text):
                    exclusion_value = True
                continue
            if glued and value:
                # ``if=<path>``-style operands.
                words.append(_ShellWord(value, command_word))
            words.append(_ShellWord(text, command_word))
    return words


def _chdir_bases(words: Sequence[_ShellWord], *, cwd: str) -> list[str]:
    """Return *cwd* plus every directory a ``cd``/``pushd`` among *words* names."""
    bases = [cwd]
    current = cwd
    for word in words:
        if word.operand_of not in _SHELL_CHDIR_WORDS:
            continue
        resolved = resolve_tool_path(word.text, base=current)
        if resolved is not None:
            current = str(resolved)
            bases.append(current)
    return bases


def _git_directory_message(operand: str) -> str:
    name = Path(operand).name or operand
    return (
        f"Blocked: handing the git directory '{name}' to a command that may read file "
        "contents is not permitted — credential material must not reach tool output. "
        "Listing or testing it (ls, test, stat, du) and excluding it from a search "
        "(--exclude-dir, find -path … -prune) are available."
    )


def _shell_word_refusal(
    word: _ShellWord, *, base: str, tmpdir: str, checkout_roots: Sequence[str]
) -> str | None:
    for candidate in expand_operand(word.text, base=base):
        if _is_denied_credential_path(
            candidate, cwd=base, tmpdir=tmpdir, checkout_roots=checkout_roots
        ):
            return _credential_path_message(word.text)
    if not word.operand_of or word.exclusion or word.operand_of in _GIT_DIR_METADATA_COMMANDS:
        return None
    # A wildcard reaches a dot-named directory only when the pattern says so,
    # as in the shell; ``grep -r x *`` does not name ``.git``.
    for candidate in expand_operand(word.text, base=base, include_hidden=False):
        if names_git_directory(candidate, cwd=base, checkout_roots=checkout_roots):
            return _git_directory_message(word.text)
    return None


def shell_command_denies_credential_paths(
    command: str, *, tmpdir: str, cwd: str | None = None, checkout_roots: Sequence[str] = ()
) -> str | None:
    """Return a refusal reason when *command* names a denied credential path.

    Best-effort: this inspects the command text. What it evaluates before
    resolving a word: brace alternatives, ``$NAME`` / ``${NAME}`` for the
    working directory (``PWD``), the process environment and assignments
    earlier in the command, redirection operators written without a space, and
    shell globs. Each resulting path is resolved against the working directory
    and every directory a ``cd``/``pushd`` in the command names, then matched
    through the same
    :func:`~mergecraft.utils.path_confinement.is_denied_credential_path` rule
    the git and ``upload_file`` tools use, so ``.git//config``, ``.git/conf*``
    and ``cd .git; cat config`` get the same answer as the literal spelling.

    A word that names a git directory (or its ``modules`` / ``worktrees``
    subtree) is refused as well, unless it is the operand of a command that
    only lists, tests or names it (:data:`_GIT_DIR_METADATA_COMMANDS`) or the
    value of an exclusion or pattern option.

    What a text check cannot see stays outside it: a path that only exists at
    run time (command substitution, one command feeding another's arguments, a
    program that builds the path itself) and a recursive command rooted above
    a git directory (``grep -r … .`` from the checkout root).
    """
    lowered = command.casefold()
    for rel in reviewer_denied_relative_paths():
        if rel.casefold() in lowered:
            return _credential_path_message(rel)
    if tmpdir:
        askpass_root = reviewer_askpass_credentials_dir(tmpdir)
        askpass_text = str(askpass_root)
        if askpass_text in command or "git-askpass" in command:
            return _credential_path_message("askpass")
    if not cwd:
        return None
    roots = (cwd, *checkout_roots)
    try:
        bases = _chdir_bases(_shell_words(command, variables={**os.environ, "PWD": cwd}), cwd=cwd)
        for base in dict.fromkeys(bases):
            for word in _shell_words(command, variables={**os.environ, "PWD": base}):
                refusal = _shell_word_refusal(word, base=base, tmpdir=tmpdir, checkout_roots=roots)
                if refusal is not None:
                    return refusal
    except _BraceLimitError:
        return (
            "Blocked: this command has more brace alternatives than the credential-path "
            "check evaluates — write the paths out."
        )
    return None


def _is_denied_config_key(key: str) -> bool:
    """Whether a ``git config --get`` key may expose credential material.

    Git treats config section and variable names as case-insensitive, so the key
    is lowercased once before every check. Matching the raw key let
    ``Credential.helper`` and ``URL.insteadOf`` name exactly the settings this
    deny-list exists to withhold while spelling past it.
    """
    lowered = key.lower()
    if lowered.startswith(("credential.", "url.")):
        return True
    return ".extraheader" in lowered


def _config_key_from_get_arg(arg: str, args: list[str], idx: int) -> tuple[str, int]:
    if "=" in arg:
        return arg.split("=", 1)[1], idx + 1
    if idx + 1 < len(args):
        return args[idx + 1], idx + 2
    msg = "Blocked: 'config --get' requires a key."
    raise ToolRefusedError(msg)


def _reject_config_invocation(args: list[str]) -> None:
    """Keep ``git config`` to read-only lookups with a credential-key deny-list."""
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg.startswith("--"):
            name = arg.split("=", 1)[0]
            if name not in _CONFIG_READONLY_FLAGS:
                if name == "--list":
                    msg = (
                        "Blocked: 'config --list' enumerates all configuration including "
                        "credential material — not permitted on the reviewer surface."
                    )
                    raise ToolRefusedError(msg)
                msg = (
                    f"Blocked: 'config {arg}' — only --get and --get-all "
                    "are permitted on the reviewer surface."
                )
                raise ToolRefusedError(msg)
            if name == "--get":
                key, idx = _config_key_from_get_arg(arg, args, idx)
                if _is_denied_config_key(key):
                    msg = (
                        f"Blocked: 'config --get {key}' reads credential material — "
                        "not permitted on the reviewer surface."
                    )
                    raise ToolRefusedError(msg)
                continue
            if name == "--get-all":
                key, idx = _config_key_from_get_arg(arg, args, idx)
                if _is_denied_config_key(key):
                    msg = (
                        f"Blocked: 'config --get-all {key}' reads credential material — "
                        "not permitted on the reviewer surface."
                    )
                    raise ToolRefusedError(msg)
                continue
            idx += 1
            continue
        if arg.startswith("-") and len(arg) > 1:
            msg = (
                f"Blocked: 'config {arg}' — only --get and --get-all "
                "are permitted on the reviewer surface."
            )
            raise ToolRefusedError(msg)
        msg = (
            f"Blocked: 'config {arg}' would write configuration — "
            "config writes are not available on the reviewer surface."
        )
        raise ToolRefusedError(msg)


def _reject_branch_writes(args: list[str]) -> None:
    """Keep ``git branch`` to listing only (H2, #257 / D7).

    Deletion, rename and copy all write refs. Bare ``git branch <name>`` creates a
    branch, so a positional argument is a write too unless a listing flag that
    takes a value consumed it.
    """
    listing = False
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg.startswith("--"):
            name = arg.split("=", 1)[0]
            if name not in _BRANCH_READONLY_FLAGS:
                msg = (
                    f"Blocked: 'branch {arg}' — only listing flags "
                    "are permitted on the reviewer surface."
                )
                raise ToolRefusedError(msg)
            listing = listing or name == "--list"
            # A listing flag spelled ``--contains <rev>`` consumes its value, so
            # the value must not be read as a branch name to create.
            if "=" not in arg and name in _BRANCH_FLAGS_TAKING_VALUE:
                idx += 2
                continue
            idx += 1
            continue
        if arg.startswith("-") and len(arg) > 1:
            # Short flags bundle (``-av``) and repeat (``-vvv``), so each letter
            # is checked: one write letter in the bundle refuses the whole token.
            if not _subcommand_declares_shorts(arg, "branch"):
                msg = (
                    f"Blocked: 'branch {arg}' — only listing flags "
                    "are permitted on the reviewer surface."
                )
                raise ToolRefusedError(msg)
            idx += 1
            continue
        if listing:
            # In list mode a positional is a glob to match, not a branch to make.
            idx += 1
            continue
        msg = (
            f"Blocked: 'branch {arg}' would create a branch — "
            "branch creation is not available on the reviewer surface."
        )
        raise ToolRefusedError(msg)


def _reject_file_writing_flags(command: str, args: list[str]) -> None:
    """Reject flags that make a read-only subcommand write a file (H2).

    ``git diff --output=<path>`` writes wherever it is pointed, so the read-only
    allowlist alone does not make the verb read-only. The four spellings named in
    ``_OUTPUT_FLAG_SPELLINGS`` are compared exactly, which is enough: git resolves
    an option abbreviation only when it is unambiguous, and every shorter form
    (``--o``, ``--ou``) collides with the ``--output-indicator-*`` family, so git
    refuses those before they can write anything. ``-o`` is judged against the
    subcommand: it is ``--others`` to ``ls-files`` and writes nothing there.
    """
    writes_dash_o = (
        "o" not in _SUBCOMMAND_SHORT_FLAGS.get(command, frozenset())
        and command not in _DASH_O_IS_NOT_OUTPUT
    )
    for arg in args:
        name = arg.split("=", 1)[0]
        if name in _OUTPUT_FLAG_SPELLINGS or (writes_dash_o and name == "-o"):
            msg = f"Blocked: '{command} {arg}' writes a file — the reviewer surface is read-only."
            raise ToolRefusedError(msg)


def _reject_grep_pager_exec(args: list[str]) -> None:
    """Reject ``git grep -O`` / ``--open-files-in-pager`` unconditionally (#619 Task 6).

    ``-O[<pager>]`` opens every matched file in a pager (``$PAGER`` by
    default, or the named one) — command execution, not a write, so it is
    refused regardless of ``payload.shell`` the same way ``-c`` is. Covers the
    spaced form (``-O``), the attached form (``-Oless``), the inline long form
    (``--open-files-in-pager=less``), and every unambiguous abbreviation git
    itself resolves (``_GREP_PAGER_EXEC_LONG_SPELLINGS``). Checked anywhere in
    a short-flag token (not only the leading letter) so a bundle like ``-vO``
    cannot smuggle it past a check that only looked at position zero.

    Raises:
        ToolRefusedError: when any argument enables the pager.
    """
    for arg in args:
        if arg.startswith("-") and not arg.startswith("--") and "O" in arg[1:]:
            msg = f"Blocked: 'grep {arg}' opens a pager — arbitrary command execution."
            raise ToolRefusedError(msg)
        name = arg.split("=", 1)[0]
        if name in _GREP_PAGER_EXEC_LONG_SPELLINGS:
            msg = f"Blocked: 'grep {arg}' opens a pager — arbitrary command execution."
            raise ToolRefusedError(msg)


def _reject_content_filter_exec(args: list[str]) -> None:
    """Reject ``--textconv`` / ``--ext-diff`` on any read-only verb (#623).

    Both make git execute a command named in git config — ``diff.<driver>.textconv``
    and ``diff.external`` — so a read-only verb becomes an execution primitive.
    Refused regardless of ``payload.shell``, the same way ``-c`` and ``grep -O``
    are, and refused for every verb rather than just ``grep``: ``show``, ``log``,
    ``diff`` and ``blame`` accept them too and were allowlisted long before.

    The disabling spellings (``--no-textconv``, ``--no-ext-diff``) are not
    matched and stay allowed.

    Raises:
        ToolRefusedError: when any argument enables a configured content filter.
    """
    for arg in args:
        name = arg.split("=", 1)[0]
        if name in _CONTENT_FILTER_EXEC_SPELLINGS:
            msg = (
                f"Blocked: {arg!r} runs a git-config content filter "
                "(diff.<driver>.textconv / diff.external) — arbitrary command execution."
            )
            raise ToolRefusedError(msg)


__all__ = [
    "_BAD_REF_CHARS",
    "_BRANCH_FLAGS_TAKING_VALUE",
    "_BRANCH_READONLY_FLAGS",
    "_CONFIG_FLAGS",
    "_CONFIG_FLAGS_TAKING_VALUE",
    "_CONFIG_READONLY_FLAGS",
    "_CONTENT_FILTER_EXEC_SPELLINGS",
    "_GREP_LONG_OPTIONS",
    "_GREP_PAGER_EXEC_LONG_SPELLINGS",
    "_OUTPUT_FLAG_SPELLINGS",
    "_READONLY_SUBCOMMANDS",
    "_REDIRECT_TO_TOOL",
    "_REFUSED_LONG_OPTIONS",
    "_SUBCOMMAND_OWNS_DASH_C",
    "_SUBCOMMAND_SHORT_FLAGS",
    "_SYMBOLIC_REFS",
    "_bare_dash_c_message",
    "_config_flag_message",
    "_is_config_flag",
    "_is_denied_config_key",
    "_reject_branch_writes",
    "_reject_config_flags",
    "_reject_config_invocation",
    "_reject_credential_path_operands",
    "_reject_file_writing_flags",
    "_reject_grep_pager_exec",
    "_reject_namespace_flag",
    "_reject_no_index",
    "_reject_refused_long_options",
    "_subcommand_declares_shorts",
    "reject_if_leading_dash",
    "reject_special_ref",
    "resolve_grep_long_option",
    "shell_command_denies_credential_paths",
    "validate_fetch_refspec",
    "validate_tag_name",
]
