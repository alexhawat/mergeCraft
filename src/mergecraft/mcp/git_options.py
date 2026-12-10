"""Per-subcommand option table and a git-compatible argument normaliser.

The reviewer ``git`` tool must know, before any guard reads a value, which token
is an option, which token is that option's value, and what kind of value it is.
git parses an option value in several forms — a separate token, glued to a short
letter (``-f<file>``), bundled behind other short flags (``-Pf<file>``), written
``--name=<value>``, or spelled as an unambiguous abbreviation of a long option —
and the reviewer surface has to resolve every one of them to the same option.
This module is that table and that parser; it is the single place the tool learns
an invocation's shape.

Parse rules (git's, for the verbs on the read-only allowlist):

* A short bundle is read left to right. A flag letter continues the bundle; a
  ``required`` value letter takes the rest of the token when it is non-empty and
  the next token otherwise (whatever that token starts with); an ``optional``
  value letter takes the rest of the token only.
* A long option is ``--name=value``, or ``--name value`` for a ``required``
  value. An ``optional`` long value is only ever attached.
* ``-<digits>`` is a value-less count option where the verb accepts it (grep
  context, the diff family and blame's line count).
* A ``--`` that is not consumed as an option value ends option parsing; every
  later token is a path. ``-`` alone is an operand.
* An option the table does not know is refused, and so is an abbreviation with
  more than one candidate; a missing required value is refused too. Refusing is
  the whole point: the alternative is forwarding a token whose value class the
  guards could not determine.

``abbreviates`` records which verbs resolve unique long-option prefixes at all.
git's parse-options verbs do (grep, blame, cat-file, ls-files, ls-remote,
for-each-ref, show-ref, describe, ls-tree, merge-base, status, branch, config);
``diff``, ``log``, ``show``, ``rev-list`` and ``rev-parse`` do not, so for them
only an exact name in the table is accepted.

The long-option lists were checked against ``git <verb> --git-completion-helper-all``
on git 2.39.5 and git 2.53 (the review image's Debian bookworm git is 2.39.5),
then extended with the options git documents for each verb that the completion
helper omits (it is a completion list, not a parser table: ``log``/``show`` list
their decoration options only and the diff family a common subset). A verb's
list is the whole surface the tool will run; a read-only option missing from it is
refused until a row and a test are added.

The returned :attr:`NormalizedArgs.argv` keeps every token in its original order
and spelling, except that a value-taking long option is renamed to the option the
parser resolved, keeping its ``=`` or separate binding. Short bundles are
forwarded as written: the letters git reads are exactly the letters the parser
checked, and the existing characterisation suite pins that form.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from mergecraft.mcp.git_guards import (
    _GREP_LONG_OPTIONS,
    _OUTPUT_FLAG_SPELLINGS,
    _REFUSED_LONG_OPTIONS,
)
from mergecraft.mcp.shared import ToolRefusedError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ValueClass = Literal["none", "opaque", "count", "pattern", "rev", "path", "range_path", "refused"]
Arity = Literal["flag", "required", "optional"]


@dataclass(frozen=True)
class OptionSpec:
    """One option a verb accepts: how it binds a value, and what that value is."""

    name: str
    arity: Arity
    value_class: ValueClass = "none"
    reason: str = ""


@dataclass(frozen=True)
class VerbSpec:
    """Everything the parser needs to know about one read-only subcommand."""

    longs: Mapping[str, OptionSpec]
    shorts: Mapping[str, OptionSpec]
    abbreviates: bool = False
    numeric_short: bool = False


@dataclass(frozen=True)
class ParsedOption:
    """An option the invocation named, with the value the guards must inspect."""

    name: str
    spelling: str
    value: str | None
    spec: OptionSpec


@dataclass(frozen=True)
class NormalizedArgs:
    """One parse of an invocation: its options, operands, paths and canonical argv."""

    options: tuple[ParsedOption, ...]
    operands: tuple[str, ...]
    paths: tuple[str, ...]
    argv: tuple[str, ...]


def _flag_specs(names: Sequence[str]) -> dict[str, OptionSpec]:
    return {name: OptionSpec(name, "flag") for name in names}


def _value_specs(
    required: Mapping[str, ValueClass] | None = None,
    optional: Mapping[str, ValueClass] | None = None,
) -> dict[str, OptionSpec]:
    table: dict[str, OptionSpec] = {}
    for name, value_class in (required or {}).items():
        table[name] = OptionSpec(name, "required", value_class)
    for name, value_class in (optional or {}).items():
        table[name] = OptionSpec(name, "optional", value_class)
    return table


def _refused_specs(verb: str) -> dict[str, OptionSpec]:
    """Long options the raw-token guards refuse, mirrored with their own reason."""
    return {
        name: OptionSpec(name, _REFUSED_ARITY.get(name, "flag"), "refused", reason)
        for name, reason in _REFUSED_LONG_OPTIONS.get(verb, {}).items()
    }


# Refused options whose value binds to the option rather than to the next operand.
# The parse still has to consume it, so the operand after it is never mistaken for
# the value of the option that follows.
_REFUSED_ARITY: dict[str, Arity] = {
    "--contents": "required",
    "--ignore-revs-file": "required",
    "--upload-pack": "required",
    "--exec": "required",
}


def _short(letter: str, arity: Arity = "flag", value_class: ValueClass = "none") -> OptionSpec:
    return OptionSpec(f"-{letter}", arity, value_class)


def _short_flags(letters: str) -> dict[str, OptionSpec]:
    return {letter: _short(letter) for letter in letters}


def _short_values(
    required: Mapping[str, ValueClass] | None = None,
    optional: Mapping[str, ValueClass] | None = None,
) -> dict[str, OptionSpec]:
    """Short options keyed by their letter, which is how a bundle is read."""
    table: dict[str, OptionSpec] = {}
    for letter, value_class in (required or {}).items():
        table[letter] = _short(letter, "required", value_class)
    for letter, value_class in (optional or {}).items():
        table[letter] = _short(letter, "optional", value_class)
    return table


# ---------------------------------------------------------------------------
# diff, log, show, rev-list — the patch family
# ---------------------------------------------------------------------------

_DIFF_REQUIRED: dict[str, ValueClass] = {
    "--line-prefix": "opaque",
    "--src-prefix": "opaque",
    "--dst-prefix": "opaque",
    "--output-indicator-new": "opaque",
    "--output-indicator-old": "opaque",
    "--output-indicator-context": "opaque",
    "--diff-filter": "opaque",
    "--find-object": "rev",
    "--inter-hunk-context": "count",
    "--stat-width": "count",
    "--stat-name-width": "count",
    "--stat-graph-width": "count",
    "--stat-count": "count",
    "--word-diff-regex": "opaque",
    "--color-moved-ws": "opaque",
    "--ws-error-highlight": "opaque",
    "--diff-algorithm": "opaque",
    "--ignore-matching-lines": "pattern",
    "--anchored": "pattern",
    "--skip-to": "path",
    "--rotate-to": "path",
}

_DIFF_OPTIONAL: dict[str, ValueClass] = {
    "--relative": "path",
    "--stat": "opaque",
    "--dirstat": "opaque",
    "--submodule": "opaque",
    "--color": "opaque",
    "--color-moved": "opaque",
    "--color-words": "opaque",
    "--word-diff": "opaque",
    "--ignore-submodules": "opaque",
    "--abbrev": "count",
    "--find-renames": "count",
    "--find-copies": "count",
    "--unified": "count",
    "--break-rewrites": "opaque",
    "--dirstat-by-file": "opaque",
}

_DIFF_FLAGS: tuple[str, ...] = (
    "--patch",
    "--no-patch",
    "--stat",
    "--numstat",
    "--shortstat",
    "--summary",
    "--compact-summary",
    "--cumulative",
    "--dirstat-by-file",
    "--name-only",
    "--name-status",
    "--raw",
    "--patch-with-raw",
    "--patch-with-stat",
    "--full-index",
    "--binary",
    "--no-abbrev",
    "--irreversible-delete",
    "--find-copies-harder",
    "--no-renames",
    "--renames",
    "--rename-empty",
    "--no-rename-empty",
    "--break-rewrites",
    "--no-break-rewrites",
    "--histogram",
    "--patience",
    "--minimal",
    "--function-context",
    "--exit-code",
    "--quiet",
    "--check",
    "--no-color",
    "--no-color-moved",
    "--no-color-moved-ws",
    "--no-word-diff",
    "--no-ext-diff",
    "--no-textconv",
    "--text",
    "--no-prefix",
    "--default-prefix",
    "--ita-invisible-in-index",
    "--no-ita-invisible-in-index",
    "--cached",
    "--staged",
    "--ignore-all-space",
    "--ignore-space-change",
    "--ignore-blank-lines",
    "--ignore-space-at-eol",
    "--ignore-cr-at-eol",
    "--pickaxe-all",
    "--pickaxe-regex",
    "--full-diff",
    "--follow",
    "--no-relative",
    "--no-follow",
)

_DIFF_SHORTS: dict[str, OptionSpec] = {
    **_short_flags("mDprsuabwWzR"),
    **_short_values(
        required={
            "S": "pattern",
            "G": "pattern",
            "I": "pattern",
            "O": "path",
            "L": "range_path",
        },
        optional={
            "U": "count",
            "M": "count",
            "C": "count",
            "B": "count",
            "l": "count",
        },
    ),
}

_LOG_REQUIRED: dict[str, ValueClass] = {
    "--date": "opaque",
    "--author": "pattern",
    "--committer": "pattern",
    "--grep": "pattern",
    "--grep-reflog": "pattern",
    "--max-count": "count",
    "--skip": "count",
    "--since": "opaque",
    "--after": "opaque",
    "--until": "opaque",
    "--before": "opaque",
    "--decorate-refs": "opaque",
    "--decorate-refs-exclude": "opaque",
    "--encoding": "opaque",
    "--glob": "pattern",
    "--exclude": "pattern",
    "--exclude-hidden": "opaque",
}

_LOG_OPTIONAL: dict[str, ValueClass] = {
    "--format": "opaque",
    "--pretty": "opaque",
    "--decorate": "opaque",
    "--notes": "opaque",
    "--show-notes": "opaque",
    "--expand-tabs": "count",
    "--branches": "pattern",
    "--tags": "pattern",
    "--remotes": "pattern",
    "--min-parents": "count",
    "--max-parents": "count",
}

_LOG_FLAGS: tuple[str, ...] = (
    "--oneline",
    "--graph",
    "--no-decorate",
    "--clear-decorations",
    "--source",
    "--no-source",
    "--use-mailmap",
    "--mailmap",
    "--no-mailmap",
    "--log-size",
    "--show-signature",
    "--relative-date",
    "--parents",
    "--children",
    "--left-right",
    "--cherry-pick",
    "--cherry-mark",
    "--cherry",
    "--boundary",
    "--dense",
    "--sparse",
    "--reflog",
    "--walk-reflogs",
    "--first-parent",
    "--not",
    "--all",
    "--all-match",
    "--invert-grep",
    "--regexp-ignore-case",
    "--basic-regexp",
    "--extended-regexp",
    "--fixed-strings",
    "--perl-regexp",
    "--remove-empty",
    "--merges",
    "--no-merges",
    "--no-min-parents",
    "--no-max-parents",
    "--simplify-merges",
    "--simplify-by-decoration",
    "--full-history",
    "--abbrev-commit",
    "--no-abbrev-commit",
    "--no-expand-tabs",
    "--no-notes",
    "--standard-notes",
    "--no-standard-notes",
    "--reverse",
    "--date-order",
    "--author-date-order",
    "--topo-order",
    "--count",
    "--no-walk",
    "--do-walk",
    "--column",
    "--cc",
    "--namespaces",
)

_LOG_SHORTS: dict[str, OptionSpec] = {
    **_short_flags("psuRcmziEFPWabw"),
    **_short_values(
        required={
            "S": "pattern",
            "G": "pattern",
            "I": "pattern",
            "O": "path",
            "L": "range_path",
            "n": "count",
        },
        optional={
            "U": "count",
            "M": "count",
            "C": "count",
            "B": "count",
            "l": "count",
        },
    ),
}


def _patch_table(*, family: str) -> dict[str, OptionSpec]:
    """The diff/log/show/rev-list long table, with the verb-specific rows."""
    table: dict[str, OptionSpec] = {}
    table.update(_flag_specs(_DIFF_FLAGS))
    table.update(_value_specs(_DIFF_REQUIRED, _DIFF_OPTIONAL))
    if family != "diff":
        table.update(_flag_specs(_LOG_FLAGS))
        table.update(_value_specs(_LOG_REQUIRED, _LOG_OPTIONAL))
    if family == "diff":
        table.update(_value_specs(optional={"--merge-base": "rev"}))
    if family == "rev-list":
        table.update(
            _flag_specs(
                (
                    "--objects",
                    "--objects-edge",
                    "--objects-edge-aggressive",
                    "--unpacked",
                    "--header",
                    "--timestamp",
                    "--bisect",
                    "--bisect-vars",
                    "--bisect-all",
                )
            )
        )
    output_reason = "writes a file; the reviewer surface is read-only"
    table["--output"] = OptionSpec("--output", "required", "refused", output_reason)
    # The other spellings ``_reject_file_writing_flags`` names: shorter prefixes are
    # ambiguous with ``--output-indicator-*``, and git refuses them itself.
    for spelling in _OUTPUT_FLAG_SPELLINGS - {"--output"}:
        table[spelling] = OptionSpec(spelling, "flag", "refused", output_reason)
    table["--textconv"] = OptionSpec(
        "--textconv", "flag", "refused", "runs a config content filter"
    )
    table["--ext-diff"] = OptionSpec(
        "--ext-diff", "flag", "refused", "runs a config content filter"
    )
    table["--no-index"] = OptionSpec(
        "--no-index", "flag", "refused", "diffs paths outside any repository"
    )
    return table


# ---------------------------------------------------------------------------
# Per-verb tables
# ---------------------------------------------------------------------------

_GREP_REQUIRED: dict[str, ValueClass] = {
    "--after-context": "count",
    "--before-context": "count",
    "--context": "count",
    "--max-count": "count",
    "--max-depth": "count",
    "--threads": "count",
}

_GREP_OPTIONAL: dict[str, ValueClass] = {"--color": "opaque"}

_GREP_SHORTS: dict[str, OptionSpec] = {
    **_short_values(
        required={
            "e": "pattern",
            "f": "path",
            "A": "count",
            "B": "count",
            "C": "count",
            "m": "count",
        },
        optional={"O": "opaque"},
    ),
    **_short_flags("EFGPWphilLnvwcqsz"),
}

_GREP_LONGS: dict[str, OptionSpec] = {
    **_flag_specs(sorted(_GREP_LONG_OPTIONS)),
    **_value_specs(_GREP_REQUIRED, _GREP_OPTIONAL),
    **_refused_specs("grep"),
    "--no-index": OptionSpec(
        "--no-index", "flag", "refused", "searches files outside any repository"
    ),
    "--open-files-in-pager": OptionSpec(
        "--open-files-in-pager",
        "optional",
        "refused",
        "opens a pager — arbitrary command execution",
    ),
}

_BLAME_SHORTS: dict[str, OptionSpec] = {
    **_short_values(required={"S": "path", "L": "opaque"}, optional={"C": "count", "M": "count"}),
    **_short_flags("bcflnpstw"),
}

_BLAME_LONGS: dict[str, OptionSpec] = {
    **_flag_specs(
        (
            "--porcelain",
            "--line-porcelain",
            "--incremental",
            "--no-contents",
            "--no-ignore-revs-file",
            "--root",
            "--show-root",
            "--show-name",
            "--show-number",
            "--show-stats",
            "--score-debug",
            "--minimal",
            "--reverse",
            "--blank-boundary",
            "--line-porcelain",
            "--color-lines",
            "--color-by-age",
            "--no-color-lines",
            "--no-color-by-age",
            "--no-progress",
            "--progress",
            "--first-parent",
        )
    ),
    **_value_specs(
        required={"--date": "opaque", "--ignore-rev": "rev"},
        optional={"--abbrev": "count"},
    ),
    **_refused_specs("blame"),
}

_LS_FILES_SHORTS: dict[str, OptionSpec] = {
    **_short_values(required={"X": "path", "x": "pattern"}),
    **_short_flags("cdikmostuvz"),
}

_LS_FILES_LONGS: dict[str, OptionSpec] = {
    **_flag_specs(
        (
            "--cached",
            "--deleted",
            "--modified",
            "--others",
            "--ignored",
            "--stage",
            "--unmerged",
            "--killed",
            "--directory",
            "--no-empty-directory",
            "--eol",
            "--deduplicate",
            "--debug",
            "--full-name",
            "--recurse-submodules",
            "--error-unmatch",
            "--exclude-standard",
            "--no-exclude-standard",
        )
    ),
    **_value_specs(
        required={
            "--exclude-from": "path",
            "--exclude": "pattern",
            "--exclude-per-directory": "opaque",
            "--with-tree": "rev",
            "--format": "opaque",
        },
        optional={"--abbrev": "count"},
    ),
}

_CAT_FILE_LONGS: dict[str, OptionSpec] = {
    **_flag_specs(
        (
            "--batch-all-objects",
            "--buffer",
            "--follow-symlinks",
            "--unordered",
            "--allow-unknown-type",
            "--use-mailmap",
            "--mailmap",
        )
    ),
    **_value_specs(
        required={"--path": "path"},
        optional={"--batch": "opaque", "--batch-check": "opaque", "--batch-command": "opaque"},
    ),
    **_refused_specs("cat-file"),
}

_REV_PARSE_LONGS: dict[str, OptionSpec] = {
    **_flag_specs(
        (
            "--verify",
            "--quiet",
            "--revs-only",
            "--no-revs",
            "--flags",
            "--no-flags",
            "--not",
            "--symbolic",
            "--symbolic-full-name",
            "--all",
            "--local-env-vars",
            "--git-common-dir",
            "--git-dir",
            "--is-inside-git-dir",
            "--is-inside-work-tree",
            "--is-bare-repository",
            "--is-shallow-repository",
            "--show-cdup",
            "--show-prefix",
            "--show-toplevel",
            "--absolute-git-dir",
            "--shared-index-path",
            "--parseopt",
            "--stuck-long",
            "--end-of-options",
            "--sq",
        )
    ),
    **_value_specs(
        required={
            "--git-path": "path",
            "--resolve-git-dir": "path",
            "--prefix": "path",
            "--default": "rev",
            "--sq-quote": "opaque",
        },
        optional={
            "--short": "count",
            "--abbrev-ref": "opaque",
            "--branches": "pattern",
            "--tags": "pattern",
            "--remotes": "pattern",
            "--since": "opaque",
            "--until": "opaque",
            "--glob": "pattern",
            "--exclude": "pattern",
            "--disambiguate": "pattern",
        },
    ),
}

_LS_REMOTE_LONGS: dict[str, OptionSpec] = {
    **_flag_specs(
        (
            "--heads",
            "--tags",
            "--refs",
            "--exists",
            "--symref",
            "--get-url",
            "--exit-code",
            "--quiet",
            "--no-upload-pack",
        )
    ),
    **_value_specs(required={"--sort": "opaque"}),
    **_refused_specs("ls-remote"),
    "--server-option": OptionSpec(
        "--server-option",
        "required",
        "refused",
        "sends option text to the remote — option not available through this tool",
    ),
}

_FOR_EACH_REF_LONGS: dict[str, OptionSpec] = {
    **_flag_specs(
        (
            "--include-root-refs",
            "--omit-empty",
            "--ignore-case",
            "--shell",
            "--python",
            "--perl",
            "--tcl",
            "--stdin",
        )
    ),
    **_value_specs(
        required={
            "--format": "opaque",
            "--sort": "opaque",
            "--count": "count",
            "--points-at": "rev",
            "--exclude": "pattern",
        },
        optional={
            "--merged": "rev",
            "--no-merged": "rev",
            "--contains": "rev",
            "--no-contains": "rev",
            "--quote": "opaque",
        },
    ),
}

_SHOW_REF_LONGS: dict[str, OptionSpec] = {
    **_flag_specs(("--heads", "--tags", "--dereference", "--exists", "--quiet", "--verify")),
    **_value_specs(
        optional={"--hash": "count", "--abbrev": "count", "--exclude-existing": "pattern"}
    ),
}
_SHOW_REF_SHORTS: dict[str, OptionSpec] = _short_flags("dhnsqt")

_DESCRIBE_LONGS: dict[str, OptionSpec] = {
    **_flag_specs(
        (
            "--contains",
            "--debug",
            "--all",
            "--tags",
            "--long",
            "--always",
            "--first-parent",
            "--exact-match",
        )
    ),
    **_value_specs(
        required={
            "--match": "pattern",
            "--exclude": "pattern",
            "--candidates": "count",
        },
        optional={
            "--dirty": "opaque",
            "--broken": "opaque",
            "--abbrev": "count",
        },
    ),
}

_LS_TREE_LONGS: dict[str, OptionSpec] = {
    **_flag_specs(
        (
            "--full-name",
            "--full-tree",
            "--name-only",
            "--name-status",
            "--object-only",
            "--no-object-name",
            "--long",
        )
    ),
    **_value_specs(required={"--format": "opaque"}, optional={"--abbrev": "count"}),
}

_MERGE_BASE_LONGS: dict[str, OptionSpec] = _flag_specs(
    ("--all", "--octopus", "--independent", "--is-ancestor", "--fork-point")
)

_STATUS_LONGS: dict[str, OptionSpec] = {
    **_flag_specs(
        (
            "--short",
            "--branch",
            "--long",
            "--verbose",
            "--no-column",
            "--show-stash",
            "--null",
            "--no-renames",
            "--renames",
            "--ahead-behind",
            "--no-ahead-behind",
        )
    ),
    **_value_specs(
        required={},
        optional={
            "--porcelain": "opaque",
            "--untracked-files": "opaque",
            "--ignored": "opaque",
            "--ignore-submodules": "opaque",
            "--column": "opaque",
            "--find-renames": "count",
        },
    ),
}
_STATUS_SHORTS: dict[str, OptionSpec] = {
    **_short_flags("sbvz"),
    **_short_values(optional={"u": "opaque", "M": "count"}),
}

_BRANCH_LONGS: dict[str, OptionSpec] = {
    **_flag_specs(
        (
            "--all",
            "--remotes",
            "--list",
            "--verbose",
            "--show-current",
            "--no-color",
            "--no-column",
            "--omit-empty",
            "--no-abbrev",
            "--ignore-case",
        )
    ),
    **_value_specs(
        required={
            "--sort": "opaque",
            "--format": "opaque",
        },
        optional={
            "--merged": "rev",
            "--no-merged": "rev",
            "--contains": "rev",
            "--no-contains": "rev",
            "--points-at": "rev",
            "--column": "opaque",
            "--abbrev": "count",
            "--color": "opaque",
        },
    ),
}
_BRANCH_SHORTS: dict[str, OptionSpec] = _short_flags("arvi")

_CONFIG_LONGS: dict[str, OptionSpec] = {
    **_value_specs(required={"--get": "opaque", "--get-all": "opaque"}),
    "--list": OptionSpec(
        "--list", "flag", "refused", "enumerates credential material; only --get is permitted"
    ),
}

VERB_SPECS: Mapping[str, VerbSpec] = {
    "diff": VerbSpec(
        longs=_patch_table(family="diff"),
        shorts={**_DIFF_SHORTS},
        abbreviates=False,
        numeric_short=True,
    ),
    "log": VerbSpec(
        longs=_patch_table(family="log"),
        shorts={**_LOG_SHORTS},
        abbreviates=False,
        numeric_short=True,
    ),
    "show": VerbSpec(
        longs=_patch_table(family="show"),
        shorts={**_LOG_SHORTS},
        abbreviates=False,
        numeric_short=True,
    ),
    "rev-list": VerbSpec(
        longs=_patch_table(family="rev-list"),
        shorts={**_LOG_SHORTS},
        abbreviates=False,
        numeric_short=False,
    ),
    "rev-parse": VerbSpec(longs=_REV_PARSE_LONGS, shorts=_short_flags("q"), abbreviates=False),
    "grep": VerbSpec(
        longs=_GREP_LONGS,
        shorts=_GREP_SHORTS,
        abbreviates=True,
        numeric_short=True,
    ),
    "blame": VerbSpec(
        longs=_BLAME_LONGS,
        shorts=_BLAME_SHORTS,
        abbreviates=True,
        numeric_short=True,
    ),
    "ls-files": VerbSpec(
        longs=_LS_FILES_LONGS,
        shorts=_LS_FILES_SHORTS,
        abbreviates=True,
    ),
    "cat-file": VerbSpec(
        longs=_CAT_FILE_LONGS,
        shorts=_short_flags("etsp"),
        abbreviates=True,
    ),
    "ls-remote": VerbSpec(
        longs=_LS_REMOTE_LONGS,
        shorts={
            **_short_flags("htq"),
            "o": OptionSpec(
                "-o",
                "required",
                "refused",
                "sends option text to the remote — option not available through this tool",
            ),
        },
        abbreviates=True,
    ),
    "for-each-ref": VerbSpec(
        longs=_FOR_EACH_REF_LONGS,
        shorts=_short_flags("cq"),
        abbreviates=True,
    ),
    "show-ref": VerbSpec(longs=_SHOW_REF_LONGS, shorts=_SHOW_REF_SHORTS, abbreviates=True),
    "describe": VerbSpec(longs=_DESCRIBE_LONGS, shorts={}, abbreviates=True),
    "ls-tree": VerbSpec(
        longs=_LS_TREE_LONGS,
        shorts=_short_flags("dlrtz"),
        abbreviates=True,
    ),
    "merge-base": VerbSpec(
        longs=_MERGE_BASE_LONGS,
        shorts=_short_flags("a"),
        abbreviates=True,
    ),
    "status": VerbSpec(longs=_STATUS_LONGS, shorts=_STATUS_SHORTS, abbreviates=True),
    "branch": VerbSpec(longs=_BRANCH_LONGS, shorts=_BRANCH_SHORTS, abbreviates=True),
    "config": VerbSpec(longs=_CONFIG_LONGS, shorts={}, abbreviates=True),
}


def _refusal(verb: str, spelling: str, detail: str) -> ToolRefusedError:
    return ToolRefusedError(f"Blocked: 'git {verb} {spelling}' — {detail}")


def _resolve_long(verb: str, spec: VerbSpec, name: str, spelling: str) -> OptionSpec:
    """Return the option *name* names, resolving a unique prefix where the verb does."""
    exact = spec.longs.get(name)
    if exact is not None:
        return exact
    if not spec.abbreviates:
        raise _refusal(verb, spelling, "option not available through this tool")
    matches = sorted(option for option in spec.longs if option.startswith(name))
    if len(matches) == 1:
        return spec.longs[matches[0]]
    if matches:
        raise _refusal(verb, spelling, "ambiguous option — not available through this tool")
    raise _refusal(verb, spelling, "option not available through this tool")


def _parse_long(
    verb: str, spec: VerbSpec, args: Sequence[str], idx: int
) -> tuple[ParsedOption, list[str], int]:
    token = args[idx]
    name, separator, attached = token[2:].partition("=")
    written = f"--{name}"
    option = _resolve_long(verb, spec, written, token)
    if option.arity == "flag":
        if separator:
            raise _refusal(verb, token, "option does not take a value")
        return ParsedOption(option.name, token, None, option), [token], idx + 1
    if separator:
        canonical = token if option.name == written else f"{option.name}={attached}"
        return (
            ParsedOption(option.name, token, attached, option),
            [canonical],
            idx + 1,
        )
    if option.arity == "required":
        if idx + 1 >= len(args):
            raise _refusal(verb, token, "option requires a value")
        value = args[idx + 1]
        argv = [token, value] if option.name == written else [option.name, value]
        return ParsedOption(option.name, token, value, option), argv, idx + 2
    return ParsedOption(option.name, token, None, option), [token], idx + 1


def _parse_short(
    verb: str, spec: VerbSpec, args: Sequence[str], idx: int
) -> tuple[list[ParsedOption], list[str], int]:
    token = args[idx]
    body = token[1:]
    if spec.numeric_short and body.isdigit():
        numeric_option = OptionSpec(token, "flag", "count")
        return [ParsedOption(token, token, None, numeric_option)], [token], idx + 1
    parsed: list[ParsedOption] = []
    consumed = 1
    for position, letter in enumerate(body):
        option = spec.shorts.get(letter)
        if option is None:
            raise _refusal(verb, token, "option not available through this tool")
        if option.arity == "flag":
            parsed.append(ParsedOption(option.name, token, None, option))
            continue
        rest = body[position + 1 :]
        if rest:
            value: str | None = rest
        elif option.arity == "required":
            if idx + 1 >= len(args):
                raise _refusal(verb, token, "option requires a value")
            value = args[idx + 1]
            consumed = 2
        else:
            value = None
        parsed.append(ParsedOption(option.name, token, value, option))
        break
    argv = [token] if consumed == 1 else [token, args[idx + 1]]
    return parsed, argv, idx + consumed


def normalize_git_args(verb: str, args: Sequence[str]) -> NormalizedArgs:
    """Parse *args* the way git does for *verb*, or raise ``ToolRefusedError``.

    Raises:
        ToolRefusedError: for an option the table does not know, an ambiguous
            abbreviation, a flag given a value, and a missing required value.
    """
    spec = VERB_SPECS[verb]
    options: list[ParsedOption] = []
    operands: list[str] = []
    paths: list[str] = []
    argv: list[str] = []
    idx = 0
    while idx < len(args):
        token = args[idx]
        if token == "--":
            paths.extend(args[idx + 1 :])
            argv.extend(args[idx:])
            break
        if token.startswith("--"):
            option, canonical, idx = _parse_long(verb, spec, args, idx)
            options.append(option)
            argv.extend(canonical)
            continue
        if token.startswith("-") and token != "-":
            parsed, canonical, idx = _parse_short(verb, spec, args, idx)
            options.extend(parsed)
            argv.extend(canonical)
            continue
        operands.append(token)
        argv.append(token)
        idx += 1
    return NormalizedArgs(
        options=tuple(options),
        operands=tuple(operands),
        paths=tuple(paths),
        argv=tuple(argv),
    )


__all__ = [
    "VERB_SPECS",
    "NormalizedArgs",
    "OptionSpec",
    "ParsedOption",
    "VerbSpec",
    "normalize_git_args",
]
