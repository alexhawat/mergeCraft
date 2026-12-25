"""The agent trajectory record — how a change was produced (#43, W7, D8).

A final diff can look plausible while the path that produced it reveals risk:
identical tool calls repeated until the budget ran out, a failure ignored, a
file edited that was never read, a completion claimed with nothing verifying
it. #43 asks mergeCraft to preserve that path; :mod:`mergecraft.evidence.
trajectory_audit` (#49) is what judges it.

**Where the data comes from (D8).** mergeCraft mediates every MCP tool call the
reviewing/engineering agent makes — ``mcp/server.py``'s ``tools/call`` handler
is the single choke point, started on every run by ``main.py`` and by the
offline ``review`` path. :func:`record_tool_call` is called from there, so
the record is populated with no configuration, no sinks, and no dependency on
the tracing programme (#56). A richer external trace is declared here as
*optional enrichment* (:class:`ExternalTraceRef`) and is never required.

**Driver-native exec (#858).** The Codex, Claude and OpenCode drivers run shell
commands natively, outside that door. Each driver's stream consumer therefore
calls :func:`record_driver_exec` when one finishes, so a failing command, a
timeout, and a later passing re-run of the same command become ``shell`` rows with
the real ``outcome_ok`` and, for an environment or transient failure, a
``failure_class`` stamped from the typed signals the driver has
(:func:`classify_failure_at_execute`). Recording is evidence only: it is total,
never raises, and changes no review decision.

**What that substrate can and cannot see — read this before trusting a check.**
MCP sees every tool mergeCraft exposes: ``shell``, ``git``, ``checkout_pr``,
``run_analyzers``, ``run_static_checks``, ``create_pull_request_review`` and the
rest. Drivers supplement MCP with native read receipts, including numbered
Claude reads and explicit Gemini ranges. An uninstrumented native tool never
crosses the MCP wire. :attr:`TrajectoryRecord.read_coverage`
records that distinction honestly, and the auditor's ``changed-unread-file``
check is suppressed when it is ``False``: absence of read evidence is *unknown*,
not *unread*. ``files_modified``, by contrast, is authoritative — it comes from
the run's own diff and nothing else. A tool argument can never widen it, because
the trade inverts on the write side: a false path in ``files_read`` *suppresses*
a finding, but a false path in ``files_modified`` *manufactures* one (Q-D3), as
``origin/main..HEAD`` and a bare regex once did (#796). Revision ranges
(``a..b``, ``a...b``) are rejected as paths outright by
:func:`_is_git_revision_range`; a ``rev:path`` object spec
(``HEAD:src/app.py``) is *not* rejected — it names a real file, so
:func:`_normalize_git_object_spec` keeps its path as read evidence. Which lines of
the change it showed is a separate question: only a read at the reviewed head
answers it (:func:`_git_show_covers_lines`).

Note on ``tool_state.usage_entries``: the wave plan described it as the
trajectory substrate and as "write-only". Neither is right today. It holds
per-attempt ``AgentUsage`` token counts appended once per run in ``main.py``,
not tool calls, and the tracing programme's ``cost.*`` span attributes already
carry that signal. This module therefore adds its own field rather than
retrofitting that one; ``usage_entries`` is left exactly as it was.

Exports:
    ExternalTraceRef: Optional enrichment from an external trace (#56).
    TRAJECTORY_SCHEMA_VERSION: Pinned version of the record's shape.
    ToolCallRecord: One mediated tool call, normalised.
    TrajectoryRecord: The full record, ready for the packet and the auditor.
    build_trajectory_record: Assemble the record from run state (pure).
    classify_tool_intent: Map a tool call onto its trajectory intent.
    classify_failure_class: Derive a failure class from recorded error text.
    classify_failure_at_execute: Derive it from the signals a driver has at execute.
    record_driver_exec: Append one driver-native exec call to the run's state.
    record_driver_read: Append one driver-native file read to the run's state.
    record_tool_call: Append one mediated call to the run's state.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
import shlex
import subprocess
from typing import TYPE_CHECKING, Any, Final, Literal, NamedTuple, Self

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mergecraft.analyzers.redact import redact_known_secret_patterns, redact_secrets
from mergecraft.utils.git_hardening import run_hardened_git
from mergecraft.utils.workspace import registered_safe_directories

if TYPE_CHECKING:
    from mergecraft.mcp.tool_state import ToolState

TRAJECTORY_SCHEMA_VERSION: Final[str] = "1.2.0"
"""Version of the record's shape. Bump with ``PACKET_SCHEMA_VERSION`` (D7).

``1.1.0`` adds the optional ``diff_read_path`` / ``diff_read`` fields on
``ToolCallRecord``. Both are omitted while unset, so a record written before
the fields existed still validates and serialises byte-identically.

``1.2.0`` adds ``"refused"`` to the ``FailureClass`` vocabulary (#1073). A
record written before the value existed never carries it, so old records still
validate; the new value appears only when a guard refused the call before it
ran and the typed ``ToolRefusedError`` crossed the ``mcp/shared.py::execute``
seam.
"""

SOURCE_MCP: Final[str] = "mcp-tool-calls"
SOURCE_RUN_DIFF: Final[str] = "run-diff"
SOURCE_EXTERNAL_TRACE: Final[str] = "external-trace"

Intent = Literal["read", "modify", "verify", "complete", "report", "other"]
"""What a tool call was *for*, as far as the trajectory is concerned."""

FailureClass = Literal[
    "schema", "policy", "environment", "transient", "declined", "refused", "unknown"
]
"""How a failed tool call should be interpreted by the trajectory auditor.

``declined`` is never derived from error text: the caller stamps it on a step
that ran and chose not to act, so nothing raised and there is nothing to retry.
The orchestrator's publish step is the one user — a recorded verdict it does not
publish (shadow protocol, a non-review run, a rejected submission) is ``ok=False``
with the reason in ``error``.

``refused`` (#1073) is never derived from error text either: it is stamped from
the typed ``ToolRefusedError`` at the ``mcp/shared.py::execute`` seam when a
guard (allowlist, path confinement, config-flag, mode) stopped the call before
it ran. ``policy`` remains the prose-derived fallback for guard-refusal-shaped
errors on records that predate the seam.
"""

# JSON-RPC ``-32602`` and pydantic/jsonschema validation shapes recorded in error
# text. Classifying here by string match is the fallback for records that predate
# the typed seam: ``mcp/shared.py::execute`` stamps guard refusals from
# ``ToolRefusedError`` (#1073) and ``classify_failure_at_execute`` is the
# typed-signal entry for the driver-native exec choke (#858); the MCP door still
# re-parses prose for rows that arrive without a stamp.
_SCHEMA_FAILURE_MARKERS: Final[tuple[str, ...]] = (
    "-32602",
    "invalid arguments for",
    "input validation error",
    "validation error",
    "pydantic",
)

# Guard refusals and mode/policy blocks surfaced as tool errors.
_POLICY_FAILURE_MARKERS: Final[tuple[str, ...]] = (
    "invalid git subcommand",
    "not available through this tool",
    "invalid parameters for tool",
    "refused",
    "mode_not_implemented",
)

# Network / overload signatures that warrant a retry, not a process indictment.
_TRANSIENT_FAILURE_MARKERS: Final[tuple[str, ...]] = (
    "connection reset",
    "reset by peer",
    "temporarily unavailable",
    "timeout",
    "timed out",
    "broken pipe",
    "502",
    "503",
    "504",
    "429",
    "rate limit",
)

# The row name of a read a driver made with its own file tool (:func:`record_driver_read`).
DRIVER_READ_TOOL: Final[str] = "read"
# The MCP tool that reads the diff files checkout saved; its result names the lines shown.
READ_DIFF_TOOL: Final[str] = "read_diff"
# An explicit span whose lines are not known: observed, but it credits no line.
UNKNOWN_READ_SPAN: Final[tuple[int, int]] = (0, -1)

# Intent by MCP tool name. `shell` and `git` are absent on purpose: both are
# general-purpose, so their intent is derived from the command (see
# `_command_intent`). A tool missing from this table lands on "other" — an
# unknown tool must never be silently counted as verification or completion.
_TOOL_INTENTS: Final[dict[str, Intent]] = {
    # read
    DRIVER_READ_TOOL: "read",
    "checkout_pr": "read",
    "establish_review_scope": "read",
    "checkout_repo": "read",
    "list_repos": "read",
    "get_pull_request": "read",
    "get_commit_info": "read",
    "get_issue": "read",
    "get_issue_comments": "read",
    "get_issue_events": "read",
    "get_review_comments": "read",
    "list_pull_request_reviews": "read",
    "list_check_runs": "read",
    "get_check_suite": "read",
    "get_check_suite_logs": "read",
    "analyzer_findings": "read",
    "git_fetch": "read",
    READ_DIFF_TOOL: "read",
    # verify
    "run_analyzers": "verify",
    "run_static_checks": "verify",
    "analyze_ci_failures": "verify",
    "verify_agent_findings": "verify",
    "record_finding_verdict": "verify",
    # modify
    "commit_changes": "modify",
    "push_branch": "modify",
    "push_tags": "modify",
    "delete_branch": "modify",
    "upload_file": "modify",
    # complete — the run produced its declared output
    "create_pull_request_review": "complete",
    # A Review run's declared output is its recorded verdict; the run itself
    # publishes it, recorded as the synthetic ``orchestrator.publish_review``
    # step (``ok`` only when a receipt exists).
    "submit_review_verdict": "complete",
    "orchestrator.publish_review": "complete",
    "create_pull_request": "complete",
    "update_pull_request_body": "complete",
    "close_pull_request": "complete",
    "set_output": "complete",
    "report_progress": "complete",
    "create_issue_comment": "complete",
    # report — side channels; real work, but never a completion signal
    "edit_issue_comment": "report",
    "reply_to_review_comment": "report",
    "resolve_review_thread": "report",
    "add_labels": "report",
    "remove_labels": "report",
    "create_issue": "report",
    "close_issue": "report",
    "reopen_issue": "report",
    "select_mode": "report",
    "start_dependency_installation": "report",
    "await_dependency_installation": "report",
    "kill_background": "report",
}

# Leading argv tokens that mean "this command looked at something".
_READ_COMMANDS: Final[frozenset[str]] = frozenset(
    {
        "awk",
        "bat",
        "cat",
        "diff",
        "find",
        "grep",
        "head",
        "less",
        "ls",
        "more",
        "nl",
        "rg",
        "sed",
        "tail",
        "tree",
        "wc",
    }
)

# Leading argv tokens (or their first sub-command) that mean "this verified
# something". Anything that can *fail informatively* belongs here.
_VERIFY_COMMANDS: Final[frozenset[str]] = frozenset(
    {
        "cargo",
        "eslint",
        "go",
        "gradle",
        "jest",
        "make",
        "mypy",
        "npm",
        "npx",
        "pnpm",
        "pyright",
        "pytest",
        "ruff",
        "tox",
        "tsc",
        "vitest",
        "yarn",
    }
)

# argv tokens that mean "this changed the tree".
_MODIFY_COMMANDS: Final[frozenset[str]] = frozenset(
    {"cp", "install", "mkdir", "mv", "patch", "rm", "sed-i", "tee", "touch"}
)

# `git` sub-commands that only read.
_GIT_READ_SUBCOMMANDS: Final[frozenset[str]] = frozenset(
    {
        "blame",
        "cat-file",
        "diff",
        "grep",
        "log",
        "ls-files",
        "ls-tree",
        "merge-base",
        "show",
        "status",
    }
)

_MAX_COMMAND_CHARS: Final[int] = 400
_MAX_ERROR_CHARS: Final[int] = 400
_MAX_PATH_CHARS: Final[int] = 400
_MAX_PATHS_PER_CALL: Final[int] = 20
_MAX_COMMAND_TOKENS: Final[int] = 64
_EXPLICIT_PATH_FIELDS: Final[frozenset[str]] = frozenset(
    {"file", "files", "filename", "filenames", "path", "paths"}
)

_SHELL_NO_VALUE_OPTIONS: Final[dict[str, frozenset[str]]] = {
    "awk": frozenset(),
    "bat": frozenset({"-n", "--number", "-p", "--plain", "--paging=never"}),
    "cat": frozenset(
        {
            "-A",
            "--show-all",
            "-b",
            "--number-nonblank",
            "-e",
            "-E",
            "--show-ends",
            "-n",
            "--number",
            "-s",
            "--squeeze-blank",
            "-t",
            "-T",
            "--show-tabs",
            "-u",
            "-v",
            "--show-nonprinting",
        }
    ),
    "diff": frozenset({"-q", "--brief", "-s", "--report-identical-files", "-u", "-y"}),
    "nl": frozenset({"-p", "--no-renumber"}),
    "grep": frozenset(
        {
            "-E",
            "--extended-regexp",
            "-F",
            "--fixed-strings",
            "-G",
            "--basic-regexp",
            "-H",
            "--with-filename",
            "-I",
            "-i",
            "--ignore-case",
            "-L",
            "--files-without-match",
            "-l",
            "--files-with-matches",
            "-n",
            "--line-number",
            "-q",
            "--quiet",
            "-r",
            "-R",
            "--recursive",
            "-s",
            "--no-messages",
            "-v",
            "--invert-match",
            "-w",
            "--word-regexp",
            "-x",
            "--line-regexp",
        }
    ),
    "head": frozenset({"-q", "--quiet", "-v", "--verbose"}),
    "less": frozenset({"-F", "-R", "-S", "-X"}),
    "ls": frozenset({"-a", "-A", "-d", "-F", "-h", "-l", "-R", "-r", "-t"}),
    "more": frozenset({"-d", "-f", "-p", "-s", "-u"}),
    "rg": frozenset(
        {
            "-F",
            "--fixed-strings",
            "-H",
            "--with-filename",
            "-I",
            "--no-filename",
            "-i",
            "--ignore-case",
            "-l",
            "--files-with-matches",
            "-n",
            "--line-number",
            "-s",
            "--case-sensitive",
            "-v",
            "--invert-match",
            "-w",
            "--word-regexp",
        }
    ),
    "sed": frozenset({"-E", "-n", "--quiet", "--silent"}),
    "tail": frozenset({"-q", "--quiet", "-v", "--verbose"}),
    "tree": frozenset({"-a", "-d", "-f", "-i"}),
    "wc": frozenset({"-c", "--bytes", "-l", "--lines", "-m", "--chars", "-w", "--words"}),
}

_SHELL_VALUE_OPTIONS: Final[dict[str, frozenset[str]]] = {
    "awk": frozenset({"-F", "-v", "-f"}),
    "bat": frozenset({"-l", "--language", "--style"}),
    "diff": frozenset({"-C", "--context", "-U", "--unified"}),
    "grep": frozenset(
        {
            "-A",
            "--after-context",
            "-B",
            "--before-context",
            "-C",
            "--context",
            "-e",
            "--regexp",
            "-f",
            "--file",
            "-m",
            "--max-count",
        }
    ),
    "head": frozenset({"-c", "--bytes", "-n", "--lines"}),
    "nl": frozenset(
        {
            "-b",
            "--body-numbering",
            "-f",
            "--footer-numbering",
            "-h",
            "--header-numbering",
            "-i",
            "--line-increment",
            "-l",
            "--join-blank-lines",
            "-n",
            "--number-format",
            "-s",
            "--separator",
            "-v",
            "--starting-line-number",
            "-w",
            "--width",
        }
    ),
    "rg": frozenset(
        {
            "-A",
            "--after-context",
            "-B",
            "--before-context",
            "-C",
            "--context",
            "-e",
            "--regexp",
            "-f",
            "--file",
            "-g",
            "--glob",
            "-m",
            "--max-count",
            "-t",
            "--type",
        }
    ),
    "sed": frozenset({"-e", "--expression", "-f", "--file"}),
    "tail": frozenset({"-c", "--bytes", "-n", "--lines"}),
    "tree": frozenset({"-L", "--filelimit"}),
}

_GIT_NO_VALUE_OPTIONS: Final[dict[str, frozenset[str]]] = {
    "blame": frozenset({"-b", "-l", "-p", "--porcelain", "-w"}),
    "cat-file": frozenset({"-e", "-p", "-s", "-t"}),
    "diff": frozenset({"--cached", "--name-only", "--name-status", "--no-color", "--stat", "-w"}),
    "grep": _SHELL_NO_VALUE_OPTIONS["grep"],
    "ls-files": frozenset(
        {"-c", "--cached", "-d", "--deleted", "-m", "--modified", "-o", "--others"}
    ),
    "ls-tree": frozenset({"-d", "-l", "-r", "-t"}),
    "show": frozenset({"--name-only", "--name-status", "--no-patch", "--oneline", "--stat", "-s"}),
}

_GIT_VALUE_OPTIONS: Final[dict[str, frozenset[str]]] = {
    "blame": frozenset({"-L"}),
    "diff": frozenset({"--diff-filter", "--unified", "-U"}),
    "grep": _SHELL_VALUE_OPTIONS["grep"],
    "show": frozenset({"--format", "--max-count", "--pretty"}),
}


class ToolCallRecord(BaseModel):
    """One tool call mergeCraft mediated, normalised for auditing.

    Deliberately *not* a dump of the arguments. The packet is written to disk
    and surfaced as an Action output, and tool arguments routinely carry
    tokens, diff bodies and log excerpts. What the checks actually need is the
    call's identity, its outcome, and the paths it named — so that is all this
    keeps, with the command text redacted and truncated.

    ``ok`` and ``outcome_ok`` are different failures and drive different
    checks. ``ok=False`` means the *call* raised. ``outcome_ok=False`` means
    the call succeeded and the thing it ran reported failure (a non-zero exit,
    a failing gate). ``outcome_ok=None`` means the tool has no such notion.
    """

    model_config = ConfigDict(extra="forbid")

    sequence: int = Field(ge=1)
    tool: str
    signature: str
    """Stable digest of ``(tool, normalised arguments)`` — the loop key."""
    intent: Intent
    ok: bool
    outcome_ok: bool | None = None
    error: str | None = None
    failure_class: FailureClass = "unknown"
    """Classifier for ``ok=False`` rows; derived from ``error`` when unset."""
    command: str | None = None
    paths: list[str] = Field(default_factory=list)
    # A read of the materialised diff file, which lives outside the checkout and
    # is therefore invisible to ``paths`` after sanitisation. ``(0, 0)`` means
    # the whole diff; a positive pair is the 1-based line span the call read.
    # Recorded from the raw command before redaction, because a run-temp path
    # can look like a secret to the redactor. A driver-native read has no command
    # to parse a span from, so on a row with ``paths`` and no ``diff_read_path``
    # this is the span of that source file instead. A git read of another revision
    # than the reviewed head has an unknown span: it covers none of the added lines.
    diff_read_path: str | None = Field(default=None, exclude_if=lambda value: value is None)
    diff_read: tuple[int, int] | None = Field(default=None, exclude_if=lambda value: value is None)
    duration_ms: int | None = Field(default=None, exclude_if=lambda value: value is None)
    """Wall time the mediated call took, reported in the run's phase metrics."""
    # Both publish-step fields are omitted from serialization while unset, so a
    # record without them dumps byte-identically to one written before they
    # existed and committed ``trajectory_sha256`` pins stay valid.
    payload_hash: str | None = Field(default=None, exclude_if=lambda value: value is None)
    """Receipt binding of the review this step published or found (publish step only)."""
    publication_incomplete: list[str] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    """Sorted fingerprints of recorded findings the published review lacks inline."""

    @model_validator(mode="after")
    def _derive_failure_class(self) -> Self:
        if not self.ok and self.error and self.failure_class == "unknown":
            self.failure_class = classify_failure_class(self.error)
        return self


class ExternalTraceRef(BaseModel):
    """Optional enrichment from an external agent trace (D8, #56).

    Declared in the schema so a consumer can tell an *unenriched* record from
    an enriched one, and never required: every check runs on the MCP-only
    record. When mergeCraft's tracing programme (#56) is enabled, its
    ``tool.call`` spans — which do cover a driver's native ``Read``/``Edit``
    — can be adapted into ``tool_calls`` here, which is what lifts
    ``read_coverage`` for drivers whose file access never crosses MCP.
    """

    model_config = ConfigDict(extra="forbid")

    source: str
    event_count: int = Field(ge=0)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)


class TrajectoryRecord(BaseModel):
    """How this run produced its change (#43).

    Field names track #43's acceptance criteria one-for-one: files read, files
    modified, commands run, tests run, failures observed, fixes after failures,
    retries, unresolved errors, completion claims.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: str = TRAJECTORY_SCHEMA_VERSION
    sources: list[str] = Field(default_factory=list)
    """Which substrates populated this record — see the ``SOURCE_*`` constants."""
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    files_read: list[str] = Field(default_factory=list)
    files_modified: list[str] = Field(default_factory=list)
    commands_run: list[str] = Field(default_factory=list)
    tests_run: list[str] = Field(default_factory=list)
    failures_observed: list[str] = Field(default_factory=list)
    fixes_after_failures: int = Field(default=0, ge=0)
    retries: int = Field(default=0, ge=0)
    unresolved_errors: list[str] = Field(default_factory=list)
    completion_claims: list[str] = Field(default_factory=list)
    read_coverage: bool = False
    """True when *some* read was observed, so "unread" is a real conclusion."""
    regions_cleared: list[str] = Field(default_factory=list)
    """Diff regions ruled out (no actionable finding) — D8 cheap pin; optional."""
    external_trace: ExternalTraceRef | None = None


def _argv(command: str) -> list[str]:
    """Split a command into argv, falling back to whitespace on bad quoting."""
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def _looks_like_path(token: str) -> bool:
    """True for tokens that plausibly name a file in the checkout.

    Deliberately conservative: a false path in ``files_read`` would make
    ``changed-unread-file`` silently stop firing, which is worse than missing
    one. Flags, URLs and bare words are all rejected.
    """
    if not token or token.startswith("-") or "://" in token:
        return False
    if token.startswith(("/", "~")):
        return False
    return "/" in token or "." in token.lstrip(".")


def _is_git_revision_range(token: str) -> bool:
    """True for git revision *ranges* (``a..b`` / ``a...b``).

    A range names a set of commits, not a file, and no checkout contains a path
    containing ``..`` — so excluding it is safe on both the read and write sides:
    a dropped token can only ever have been matched against a real file in the
    run diff, which it never was (#796, Q-D3).
    """
    return ".." in token


def _normalize_git_object_spec(token: str) -> str | None:
    """Normalise a ``rev:path`` object spec to its path, or ``None``.

    ``git show HEAD:src/app.py``, ``git cat-file origin/main:docs/x.md`` and
    ``git diff HEAD:src/app.py`` address a *file* at a revision. That file is
    genuinely read when such a spec crosses the wire, so its path must survive
    as read evidence: dropping it would let ``changed-unread-file`` fire on a
    file whose base was read (Q-D3 — a false path on the read side suppresses a
    finding, so an over-strict read side manufactures one).

    A range is not a file (:func:`_is_git_revision_range`); a bare revision
    with an empty or non-path tail is not a file either.
    """
    if _is_git_revision_range(token):
        return None
    head, sep, tail = token.partition(":")
    if not sep:
        return token
    if head and tail and ("/" in tail or "." in tail.lstrip(".")):
        return tail
    return None


def _sanitize_path(value: str) -> str | None:
    """Return one safe, bounded path value or ``None``.

    Paths are evidence identities, so truncating or redacting one would create
    a different path. Drop the value instead whenever it cannot be retained
    exactly and safely.
    """
    if (
        len(value) > _MAX_PATH_CHARS
        or value != value.strip()
        or any(ord(char) < 32 for char in value)
    ):
        return None
    if _is_git_revision_range(value) or not _looks_like_path(value):
        return None
    normalized = value
    if any(part == ".." for part in normalized.split("/")):
        return None
    normalized = normalized.removeprefix("./")
    # A redacted path cannot be retained as evidence: keeping the original
    # leaks the value, while persisting a marker would manufacture a path.
    if _path_carries_secret(normalized):
        return None
    return normalized


def _path_carries_secret(path: str) -> bool:
    """Return whether one repo path holds a secret-shaped value (#1007).

    The explicit secret shapes (``AKIA…``, ``ghp_…``, ``sk-…``, assignments) are
    matched over the whole path. The entropy heuristic runs **per segment**:
    its token class includes ``/``, so over a whole path it reads an ordinary
    long repository path (``src/mergecraft/evidence/trajectory_audit.py``) as
    one dense token and dropped it as a secret — read evidence the trajectory
    then never saw. Per segment it still catches a random-looking directory or
    file stem.
    """
    if redact_known_secret_patterns(path) != path:
        return True
    return any(redact_secrets(segment) != segment for segment in path.split("/") if segment)


def _paths_in(values: Any) -> list[str]:
    """Collect safe paths from documented explicit path fields only."""
    found: list[str] = []

    def add(node: Any) -> None:
        if len(found) >= _MAX_PATHS_PER_CALL:
            return
        if isinstance(node, str):
            path = _sanitize_path(node)
            if path is not None:
                found.append(path)
            return
        if isinstance(node, (list, tuple)):
            for value in node:
                add(value)

    def walk(node: Any) -> None:
        if len(found) >= _MAX_PATHS_PER_CALL or not isinstance(node, dict):
            return
        for key, value in node.items():
            if key in _EXPLICIT_PATH_FIELDS:
                add(value)
            elif isinstance(value, dict):
                walk(value)

    if isinstance(values, dict):
        walk(values)

    seen: set[str] = set()
    unique: list[str] = []
    for path in found:
        if path not in seen:
            seen.add(path)
            unique.append(path)
    return unique


def _has_dynamic_shell_syntax(command: str) -> bool:
    """Return whether *command* needs shell interpretation to identify operands."""
    if len(command) > _MAX_COMMAND_CHARS or any(char in command for char in "\n\r;&|<>`$*?["):
        return True
    return any(ord(char) < 32 for char in command)


def _safe_argv(command: str) -> list[str] | None:
    if _has_dynamic_shell_syntax(command):
        return None
    try:
        argv = shlex.split(command)
    except ValueError:
        return None
    if (
        not argv
        or len(argv) > _MAX_COMMAND_TOKENS
        or any(len(token) > _MAX_PATH_CHARS for token in argv)
        or any(token.startswith("~") for token in argv)
    ):
        return None
    return argv


def _option_positionals(
    args: list[str],
    *,
    no_value: frozenset[str],
    takes_value: frozenset[str],
    pattern_options: frozenset[str] = frozenset(),
) -> tuple[list[str], bool] | None:
    """Parse a small known option vocabulary and return positional operands."""
    positional: list[str] = []
    consumed_value_option = False
    options_open = True
    index = 0
    while index < len(args):
        token = args[index]
        if options_open and token == "--":
            options_open = False
            index += 1
            continue
        if options_open and token.startswith("-") and token != "-":
            if token in no_value:
                index += 1
                continue
            if token in takes_value:
                if index + 1 >= len(args):
                    return None
                consumed_value_option = consumed_value_option or token in pattern_options
                index += 2
                continue
            flag, equals, _value = token.partition("=")
            if equals and flag in takes_value:
                consumed_value_option = consumed_value_option or flag in pattern_options
                index += 1
                continue
            attached = next(
                (flag for flag in takes_value if len(flag) == 2 and token.startswith(flag)),
                None,
            )
            if attached is not None and len(token) > len(attached):
                consumed_value_option = consumed_value_option or attached in pattern_options
                index += 1
                continue
            return None
        positional.append(token)
        index += 1
    return positional, consumed_value_option


def _shell_operands(command: str) -> list[str] | None:
    argv = _safe_argv(command)
    if argv is None or argv[0] not in _READ_COMMANDS:
        return None
    tool = argv[0]
    if tool == "find":
        return None
    pattern_options = {
        "awk": frozenset({"-f"}),
        "grep": frozenset({"-e", "--regexp", "-f", "--file"}),
        "rg": frozenset({"-e", "--regexp", "-f", "--file"}),
        "sed": frozenset({"-e", "--expression", "-f", "--file"}),
    }.get(tool, frozenset())
    parsed = _option_positionals(
        argv[1:],
        no_value=_SHELL_NO_VALUE_OPTIONS.get(tool, frozenset()),
        takes_value=_SHELL_VALUE_OPTIONS.get(tool, frozenset()),
        pattern_options=pattern_options,
    )
    if parsed is None:
        return None
    positional, pattern_from_option = parsed
    if tool in {"grep", "rg"}:
        if not pattern_from_option:
            if not positional:
                return []
            positional = positional[1:]
    elif tool in {"awk", "sed"} and not pattern_from_option:
        if not positional:
            return []
        positional = positional[1:]
    return positional


def _lexical_working_directory(root: str, value: object) -> str | None:
    root = posixpath.normpath(root)
    raw = str(value or "")
    if any(part == ".." for part in raw.split("/")) or any(ord(char) < 32 for char in raw):
        return None
    candidate = posixpath.normpath(raw if posixpath.isabs(raw) else posixpath.join(root, raw))
    try:
        if posixpath.commonpath((root, candidate)) != root:
            return None
    except ValueError:
        return None
    return candidate


def _resolve_repo_operands(root: str, working_directory: object, operands: list[str]) -> list[str]:
    cwd = _lexical_working_directory(root, working_directory)
    if cwd is None:
        return []
    found: list[str] = []
    for operand in operands:
        if len(found) >= _MAX_PATHS_PER_CALL:
            break
        if posixpath.isabs(operand) or any(part == ".." for part in operand.split("/")):
            continue
        candidate = posixpath.normpath(posixpath.join(cwd, operand))
        try:
            if posixpath.commonpath((root, candidate)) != root:
                continue
        except ValueError:
            continue
        relative = posixpath.relpath(candidate, root)
        path = _sanitize_path(relative)
        if path is not None and path not in found:
            found.append(path)
    return found


def _git_invocation(arguments: dict[str, Any]) -> tuple[str, list[str], list[str]] | None:
    command = str(arguments.get("command") or "").strip()
    raw_args = arguments.get("args") or []
    if not isinstance(raw_args, list) or not all(isinstance(arg, str) for arg in raw_args):
        return None
    if _has_dynamic_shell_syntax(command) or any(
        _has_dynamic_shell_syntax(arg) for arg in raw_args
    ):
        return None
    had_git_prefix = command.lower() == "git" or command.lower().startswith("git ")
    if command.lower() == "git":
        command = ""
    elif command.lower().startswith("git "):
        command = command[4:].strip()
    if had_git_prefix and command:
        parsed_command = _safe_argv(f"git {command}")
        if parsed_command is None:
            return None
        cmd_tokens = parsed_command[1:]
    else:
        cmd_tokens = [command] if command else []
    if len(cmd_tokens) + len(raw_args) > _MAX_COMMAND_TOKENS:
        return None
    from mergecraft.mcp.git import _extract_global_opts

    subcommand, args, global_options = _extract_global_opts(cmd_tokens, list(raw_args))
    if subcommand and args and args[0].lower() == subcommand.lower():
        args.pop(0)
    return subcommand, args, global_options


class _GitOperands(NamedTuple):
    """One git call, split into what it names."""

    subcommand: str
    cwd: str
    positional: list[str]
    """Every operand, on both sides of ``--``."""
    objects: list[str]
    """The operands before ``--``: revisions and ``rev:path`` objects."""
    pathspecs: list[str]
    """The operands after ``--``."""


def _git_operands(
    root: str, arguments: dict[str, Any], *, working_directory: object = None
) -> _GitOperands | None:
    invocation = _git_invocation(arguments)
    if invocation is None:
        return None
    subcommand, args, global_options = invocation
    if subcommand not in _GIT_NO_VALUE_OPTIONS:
        return None
    cwd = _lexical_working_directory(root, working_directory)
    if cwd is None:
        return None
    index = 0
    while index < len(global_options):
        option = global_options[index]
        if option != "-C" or index + 1 >= len(global_options):
            return None
        next_cwd = _lexical_working_directory(cwd, global_options[index + 1])
        if next_cwd is None:
            return None
        cwd = next_cwd
        index += 2
    parsed = _option_positionals(
        args,
        no_value=_GIT_NO_VALUE_OPTIONS[subcommand],
        takes_value=_GIT_VALUE_OPTIONS.get(subcommand, frozenset()),
    )
    if parsed is None:
        return None
    positional, _ = parsed
    separator_index = args.index("--") if "--" in args else None
    after_separator = args[separator_index + 1 :] if separator_index is not None else []
    object_positionals = positional
    if separator_index is not None:
        before_separator = _option_positionals(
            args[:separator_index],
            no_value=_GIT_NO_VALUE_OPTIONS[subcommand],
            takes_value=_GIT_VALUE_OPTIONS.get(subcommand, frozenset()),
        )
        if before_separator is None:
            return None
        object_positionals, _ = before_separator
    return _GitOperands(subcommand, cwd, positional, object_positionals, after_separator)


def _git_paths(
    root: str,
    arguments: dict[str, Any],
    *,
    working_directory: object = None,
) -> list[str] | None:
    operands = _git_operands(root, arguments, working_directory=working_directory)
    if operands is None:
        return None
    subcommand, cwd, positional, object_positionals, after_separator = operands
    paths: list[str] = []
    if subcommand in {"show", "cat-file", "diff"}:
        for token in object_positionals:
            if ":" not in token:
                continue
            normalized = _normalize_git_object_spec(token)
            if normalized is None:
                continue
            # Git object paths are tree-root relative even under ``git -C``.
            # Only an explicit ``./`` asks git to prefix the current directory.
            resolved_paths = (
                _resolve_repo_operands(root, cwd, [normalized[2:]])
                if normalized.startswith("./")
                else _resolve_repo_operands(root, root, [normalized])
            )
            paths.extend(resolved_paths)
    if subcommand in {"diff", "grep", "ls-tree"}:
        paths.extend(_resolve_repo_operands(root, cwd, after_separator))
    elif subcommand == "blame" and positional:
        paths.extend(_resolve_repo_operands(root, cwd, [positional[-1]]))
    # ``ls-files`` prints names, never contents: its operands are not files the run
    # read. Recording them put directories, and whole argument strings, in ``files_read``.
    return _dedupe(paths)[:_MAX_PATHS_PER_CALL]


def _commit_of(cwd: str, revision: str) -> str | None:
    """Return the commit *revision* names in *cwd*, or ``None`` when git names none."""
    args = ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{revision}^{{commit}}"]
    try:
        done = run_hardened_git(
            args, cwd=cwd, safe_directories=(cwd, *registered_safe_directories()), timeout=10
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.debug("trajectory: cannot resolve revision {!r}: {}", revision, exc)
        return None
    return done.stdout.strip().lower() or None if done.returncode == 0 else None


def _names_reviewed_head(state: ToolState, cwd: str, revisions: set[str]) -> bool:
    """Return whether every revision resolves, in *cwd*, to the reviewed head commit.

    The reviewed head is the commit the checkout recorded. A run that recorded none
    reviews its checkout as it stands, so there it is the checkout's own ``HEAD``.
    """
    from mergecraft.mcp.tool_state import primary_repo_state

    repo = primary_repo_state(state)
    root = posixpath.normpath(repo.dir)
    head = (repo.checkout_sha or "").strip().lower()
    if not head:
        if cwd == root and revisions == {"HEAD"}:
            return True
        head = _commit_of(root, "HEAD") or ""
    return bool(head) and all(_commit_of(cwd, revision) == head for revision in revisions)


def _git_show_covers_lines(
    state: ToolState, arguments: dict[str, Any] | None, *, output_cut: bool
) -> bool:
    """Return whether a ``git show REV:path`` printed lines of the reviewed files.

    Another revision holds another version of the file, so its lines say nothing about
    the added ones; the call stays a read of that path. When the output was cut, the
    lines that came back can be named only if the call printed a single object. Every
    other subcommand is left to :mod:`mergecraft.evidence.diff_coverage`.
    """
    from mergecraft.mcp.tool_state import primary_repo_state

    root = posixpath.normpath(primary_repo_state(state).dir)
    operands = _git_operands(root, arguments or {})
    if operands is None:
        return False
    if operands.subcommand != "show":
        return True
    if output_cut and len(operands.objects) != 1:
        return False
    revisions = {token.partition(":")[0] for token in operands.objects if ":" in token}
    return _names_reviewed_head(state, operands.cwd, revisions)


def _read_paths_for_call(
    state: ToolState,
    *,
    tool: str,
    arguments: dict[str, Any] | None,
    ok: bool,
    outcome_ok: bool | None,
) -> list[str]:
    """Extract exact repository read operands from one successful call."""
    if not ok or outcome_ok is False:
        return []
    values = arguments or {}
    explicit = _paths_in(values)
    from mergecraft.mcp.tool_state import primary_repo_state

    root = posixpath.normpath(primary_repo_state(state).dir)
    if tool == "shell":
        command = values.get("command")
        if not isinstance(command, str):
            return []
        argv = _safe_argv(command)
        if argv is not None and argv[0] == "git":
            return (
                _git_paths(
                    root,
                    {"command": command, "args": []},
                    working_directory=values.get("working_directory"),
                )
                or []
            )
        operands = _shell_operands(command)
        if operands is None:
            return []
        return _resolve_repo_operands(root, values.get("working_directory"), operands)
    if tool == "git":
        repo = values.get("repo")
        if repo is not None and str(repo).casefold() != state.primary_repo_key.casefold():
            return []
        return _git_paths(root, values) or []
    return explicit


def _command_intent(tool: str, command: str) -> Intent:
    """Derive intent for the general-purpose ``shell`` / ``git`` tools."""
    argv = _argv(command)
    if not argv:
        return "other"
    head = argv[0].rsplit("/", maxsplit=1)[-1]
    if tool == "git" or head == "git":
        if tool == "git" and head != "git":
            sub = head
        else:
            sub = ""
            index = 1
            while index < len(argv):
                token = argv[index]
                if token in {"-C", "--git-dir", "--namespace", "--work-tree"}:
                    index += 2
                    continue
                if token.startswith(("--git-dir=", "--namespace=", "--work-tree=")):
                    index += 1
                    continue
                sub = token
                break
        return "read" if sub in _GIT_READ_SUBCOMMANDS else "modify"
    if head in _VERIFY_COMMANDS:
        return "verify"
    if head in _READ_COMMANDS:
        # `sed -i` edits in place; every other sed invocation only prints.
        if head == "sed" and any(token.startswith("-i") for token in argv[1:]):
            return "modify"
        return "read"
    if head in _MODIFY_COMMANDS:
        return "modify"
    return "other"


def classify_failure_class(error: str | None) -> FailureClass:
    """Derive a failure class from the error text stored on a tool call.

    String matching on recorded prose is the fallback for records that predate
    the typed seam: since #1073, guard refusals crossing
    ``mcp/shared.py::execute`` are stamped ``"refused"`` from the
    ``ToolRefusedError`` type, and ``classify_failure_at_execute`` stamps the
    driver-native exec choke (#858) from typed signals. This function still
    classifies rows that arrive with neither stamp.
    """
    if not error:
        return "unknown"
    lowered = error.lower()
    if any(marker in lowered for marker in _SCHEMA_FAILURE_MARKERS):
        return "schema"
    if any(marker in lowered for marker in _POLICY_FAILURE_MARKERS):
        return "policy"
    from mergecraft.agents.codex import USER_NAMESPACE_FAILURES, is_user_namespace_failure
    from mergecraft.mcp.git import _AUTH_FAILURE_MARKERS

    if is_user_namespace_failure(error) or any(
        marker in error for marker in USER_NAMESPACE_FAILURES
    ):
        return "environment"
    if any(marker in lowered for marker in _AUTH_FAILURE_MARKERS):
        return "environment"
    if "newuidmap" in lowered or "bwrap" in lowered:
        return "environment"
    if any(marker in lowered for marker in _TRANSIENT_FAILURE_MARKERS):
        return "transient"
    return "unknown"


def classify_tool_intent(tool: str, arguments: dict[str, Any] | None) -> Intent:
    """Return the trajectory intent of one tool call.

    Named tools resolve from the table; ``shell`` and ``git`` resolve from the
    command they were asked to run. An unrecognised tool is ``"other"``, never
    ``"verify"`` or ``"complete"`` — guessing in that direction would let an
    unknown tool silence ``no-post-edit-verification`` or
    ``missing-completion-signal``.
    """
    known = _TOOL_INTENTS.get(tool)
    if known is not None:
        return known
    command = str((arguments or {}).get("command") or "")
    if command:
        return _command_intent(tool, command)
    return "other"


def _signature(tool: str, arguments: dict[str, Any] | None) -> str:
    """Stable identity for "the same call again", used for loop detection."""
    payload = repr(sorted((str(key), repr(value)) for key, value in (arguments or {}).items()))
    digest = hashlib.sha256(f"{tool}\x00{payload}".encode()).hexdigest()
    return f"{tool}:{digest[:16]}"


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return f"{text[: limit - 1]}…"


def _sanitize_tool_call(call: ToolCallRecord) -> ToolCallRecord:
    """Copy one call through the pre-persistence redaction boundary."""
    command = _truncate(redact_secrets(call.command), _MAX_COMMAND_CHARS) if call.command else None
    error = _truncate(redact_secrets(call.error), _MAX_ERROR_CHARS) if call.error else None
    paths = _dedupe([path for raw in call.paths if (path := _sanitize_path(raw)) is not None])[
        :_MAX_PATHS_PER_CALL
    ]
    return call.model_copy(update={"command": command, "error": error, "paths": paths})


def _diff_read_marker(
    state: ToolState,
    *,
    tool: str,
    arguments: dict[str, Any] | None,
) -> tuple[str, tuple[int, int] | None]:
    """Return the diff path a call read and its line span, before redaction.

    The diff lives in the run temp directory, so two mechanisms make a normal
    read invisible to the trajectory: :func:`_sanitize_path` drops absolute
    paths, and the redactor can rewrite a path that looks like a token. This
    marker is computed from the raw command against the paths checkout
    recorded, which is the only point where both are still intact.

    Returns ``("", None)`` when the call did not read a diff file.
    """
    from mergecraft.mcp.tool_state import primary_repo_state

    if tool == DRIVER_READ_TOOL:
        return _driver_read_marker(state, arguments)
    if tool == READ_DIFF_TOOL:
        repo = primary_repo_state(state)
        incremental = bool((arguments or {}).get("incremental"))
        raw = repo.incremental_diff_path if incremental else repo.diff_path
        # The lines come from the result; until then the read credits none.
        return str(raw or ""), UNKNOWN_READ_SPAN
    if tool not in {"shell", "git"}:
        return "", None
    command = str((arguments or {}).get("command") or "")
    if not command:
        return "", None
    repo = primary_repo_state(state)
    candidates = [raw for raw in (repo.incremental_diff_path, repo.diff_path) if raw]
    # Longest first: the incremental path can contain the full path's prefix.
    for raw in sorted(candidates, key=len, reverse=True):
        if raw not in command:
            continue
        from mergecraft.evidence.diff_coverage import parse_file_read

        # Only a command that prints the diff, or a named range of it, covers lines.
        # ``grep``/``awk``/``tail``/``diff`` show a subset, and a command can mention
        # the path without reading the file: recording either as a read of the whole
        # diff would suppress the nudge.
        read = parse_file_read(command)
        if read is None or raw not in read.operands:
            return raw, UNKNOWN_READ_SPAN
        return raw, read.span or (0, 0)
    return "", None


def _diff_paths(state: ToolState) -> list[str]:
    """Return the diff files checkout materialised for the primary repo."""
    from mergecraft.mcp.tool_state import primary_repo_state

    repo = primary_repo_state(state)
    return [raw for raw in (repo.incremental_diff_path, repo.diff_path) if raw]


def _driver_read_marker(
    state: ToolState, arguments: dict[str, Any] | None
) -> tuple[str, tuple[int, int] | None]:
    """Return the marker of one driver-native read, named by :func:`_driver_read_operand`."""
    values = arguments or {}
    span = values.get("span")
    if values.get("path") in _diff_paths(state):
        return str(values["path"]), span or (0, 0)
    return "", span


def _driver_read_operand(state: ToolState, path: str) -> str:
    """Return what a driver's read path names: a diff file, or a path in the checkout.

    A driver may name either spelling of a path (``/var`` and ``/private/var`` on
    macOS), so both the literal and the resolved form are compared. Anything else
    comes back absolute, which :func:`_sanitize_path` drops: it is neither.
    """
    from mergecraft.mcp.tool_state import primary_repo_state

    resolved = os.path.realpath(path)
    for raw in _diff_paths(state):
        if path == raw or resolved == os.path.realpath(raw):
            return raw
    if not posixpath.isabs(path):
        return path
    root = primary_repo_state(state).dir
    for candidate, base in ((path, root), (resolved, os.path.realpath(root))):
        base = posixpath.normpath(base)
        if posixpath.commonpath((base, posixpath.normpath(candidate))) == base:
            return posixpath.relpath(candidate, base)
    return path


def _shown_read_span(row: ToolCallRecord, command: str, shown: tuple[int, int]) -> tuple[int, int]:
    """Return the file lines a read whose output was cut still showed.

    ``shown`` counts lines of the command's output. They map onto file lines only
    when the command prints one file, or one range of it, line by line; for any
    other command the lines cannot be named and the read earns nothing.
    """
    from mergecraft.evidence.diff_coverage import cut_output_span

    first, last = shown
    if last < first:
        return UNKNOWN_READ_SPAN
    span = cut_output_span(row, command)
    if span is None:
        return UNKNOWN_READ_SPAN
    start, end = span
    low, high = start + first - 1, start + last - 1
    if end is not None:
        high = min(high, end)
    return (low, high) if low <= high else UNKNOWN_READ_SPAN


def record_tool_call(
    state: ToolState,
    *,
    tool: str,
    arguments: dict[str, Any] | None,
    ok: bool,
    outcome_ok: bool | None = None,
    error: str | None = None,
    payload_hash: str | None = None,
    publication_incomplete: list[str] | None = None,
    duration_ms: int | None = None,
    failure_class: FailureClass | None = None,
    shown_lines: tuple[int, int] | None = None,
) -> ToolCallRecord:
    """Append one mediated tool call to the run's trajectory (D8).

    Called from ``mcp/server.py``'s ``tools/call`` handler — the one door
    every agent tool call goes through — so the record is populated on every
    run without configuration. Mutates ``state`` and returns the row it
    appended. Its only I/O resolves the revision of a ``git show REV:path``, and a
    revision that cannot be resolved covers no line instead of failing the call.

    Command text and error text are redacted through
    :func:`mergecraft.analyzers.redact.redact_secrets` and truncated before
    they are stored, because the record is serialized into the evidence packet
    and surfaced as an Action output.

    ``payload_hash`` and ``publication_incomplete`` are set only on the
    orchestrator's publish step: the receipt's binding and the recorded
    findings GitHub's inline view lacks.

    ``failure_class`` overrides the class derived from ``error``. A caller that
    already knows it from typed signals stamps it (:func:`record_driver_exec`),
    and the publish step passes ``"declined"`` when it does not publish a
    recorded verdict.

    ``shown_lines`` is set when the caller received only part of the output: the
    1-based output lines it did receive, ``(1, 0)`` for none. The read is then
    credited with those lines alone.
    """
    command_raw = str((arguments or {}).get("command") or "") or None
    error_text = _truncate(redact_secrets(error), _MAX_ERROR_CHARS) if error else None
    diff_read_path, diff_read = _diff_read_marker(state, tool=tool, arguments=arguments)
    row = _sanitize_tool_call(
        ToolCallRecord(
            sequence=len(state.tool_calls) + 1,
            tool=tool,
            signature=_signature(tool, arguments),
            intent=classify_tool_intent(tool, arguments),
            ok=ok,
            outcome_ok=outcome_ok,
            error=error_text,
            failure_class=failure_class
            or (classify_failure_class(error_text) if not ok and error_text else "unknown"),
            command=_truncate(redact_secrets(command_raw), _MAX_COMMAND_CHARS)
            if command_raw
            else None,
            paths=_read_paths_for_call(
                state,
                tool=tool,
                arguments=arguments,
                ok=ok,
                outcome_ok=outcome_ok,
            ),
            diff_read_path=diff_read_path or None,
            diff_read=diff_read,
            duration_ms=duration_ms,
            payload_hash=payload_hash,
            publication_incomplete=sorted(publication_incomplete or []),
        )
    )
    if (
        tool == "git"
        and row.paths
        and not _git_show_covers_lines(state, arguments, output_cut=shown_lines is not None)
    ):
        row = row.model_copy(update={"diff_read": UNKNOWN_READ_SPAN})
    elif shown_lines is not None and row.intent == "read":
        span = _shown_read_span(row, command_raw or "", shown_lines)
        row = row.model_copy(update={"diff_read": span})
    state.tool_calls.append(row)
    return row


def record_driver_read(
    state: Any,
    *,
    path: object,
    span: tuple[int, int] | None = None,
) -> ToolCallRecord | None:
    """Record one driver-native file read on the run's trajectory.

    A driver's own read tool never crosses the MCP door, and it has no command for
    :func:`_diff_read_marker` to parse, so the driver hands over the path and what
    it showed. ``span`` is the 1-based line span shown, ``None`` the whole file, and
    :data:`UNKNOWN_READ_SPAN` a read that showed some lines the driver cannot name.
    Only a read that returned something belongs here: a failed one is not evidence.

    **Total**, like :func:`record_driver_exec`: evidence, not control flow.
    """
    try:
        if not isinstance(path, str) or not path.strip() or not hasattr(state, "tool_calls"):
            return None
        return record_tool_call(
            state,
            tool=DRIVER_READ_TOOL,
            arguments={"path": _driver_read_operand(state, path), "span": span},
            ok=True,
            outcome_ok=True,
        )
    except Exception as exc:  # an audit trail never breaks a tool call
        logger.debug("trajectory: failed to record driver read — {}", exc)
        return None


# Markers that mean "the network or a remote hiccuped", for the output of a command
# a driver ran natively. Deliberately narrower than ``_TRANSIENT_FAILURE_MARKERS``,
# which classifies a short tool error: a command's output is arbitrary, and a bare
# status code or the word "timeout" in a failing test's name must not make that
# test failure look like a flaky network.
_EXEC_TRANSIENT_MARKERS: Final[tuple[str, ...]] = (
    "connection reset",
    "reset by peer",
    "connection timed out",
    "operation timed out",
    "temporarily unavailable",
    "broken pipe",
    "could not resolve host",
    "temporary failure in name resolution",
    "network is unreachable",
    "too many requests",
    "rate limit exceeded",
)
_EXEC_TRANSIENT_STATUS_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:\bhttp\s+(?:error\s+)?|returned error:\s+|status(?:\s+code)?[:=]\s*)50[234]\b"
)
# Only the end of a command's output explains why it stopped.
_EXEC_OUTPUT_TAIL_CHARS: Final[int] = 2000
_SHELL_WRAPPERS: Final[frozenset[str]] = frozenset({"bash", "sh", "zsh", "dash"})


def _is_environment_failure(error: str) -> bool:
    """True when the text shows the runner, not the command, is what failed."""
    from mergecraft.agents.codex import USER_NAMESPACE_FAILURES, is_user_namespace_failure
    from mergecraft.mcp.git import _AUTH_FAILURE_MARKERS

    lowered = error.lower()
    return (
        is_user_namespace_failure(error)
        or any(marker in error for marker in USER_NAMESPACE_FAILURES)
        or any(marker in lowered for marker in _AUTH_FAILURE_MARKERS)
        or "newuidmap" in lowered
        or "bwrap" in lowered
    )


def classify_failure_at_execute(
    error: str | None,
    *,
    timed_out: bool = False,
    declined: bool = False,
) -> FailureClass:
    """Derive a failure class where a driver executes a command (#858).

    Typed signals win over prose: a command the driver's policy declined is
    ``policy``, and one that ran out its time budget is ``transient``. Only then
    is the tail of the command's output read, and only for the environment and
    network shapes that are unambiguous in arbitrary output. Anything else is
    ``unknown``: an ordinary non-zero exit is a failed command, not a classified
    infrastructure fault.
    """
    if declined:
        return "policy"
    if timed_out:
        return "transient"
    if not error:
        return "unknown"
    if _is_environment_failure(error):
        return "environment"
    lowered = error.lower()
    if any(marker in lowered for marker in _EXEC_TRANSIENT_MARKERS) or (
        _EXEC_TRANSIENT_STATUS_RE.search(lowered) is not None
    ):
        return "transient"
    return "unknown"


def _unwrap_shell_command(command: str) -> str:
    """Return the command a ``bash -lc '<command>'`` wrapper runs, else ``command``.

    Drivers hand the shell a wrapped string; the MCP ``shell`` tool is handed the
    bare command. Unwrapping makes the two doors write the same signature and the
    same intent, so a failed native run and a passing MCP re-run resolve each other.
    """
    try:
        argv = shlex.split(command)
    except ValueError:
        return command
    if len(argv) >= 3 and argv[0].rsplit("/", maxsplit=1)[-1] in _SHELL_WRAPPERS:
        flags = argv[1]
        if flags.startswith("-") and "c" in flags[1:] and not flags.startswith("--"):
            return argv[2]
    return command


def _exec_outcome_ok(command: str, exit_code: int) -> bool | None:
    """Read one shell exit code as an outcome claim (#885, #1027).

    The single rule for both shell doors: :func:`record_driver_exec` (the
    driver-native exec door) and :func:`outcome_ok_from_result` (the MCP
    ``shell`` tool door) both call it, so the same command cannot read as "no
    claim" through one door and "failed" through the other.

    Exit 1 is the *expected* result of a command that answers a question:
    ``rg``/``grep`` with no match, ``git diff --quiet``, ``diff``, ``cmp``,
    ``test``, ``[``. Claiming ``outcome_ok=False`` there turned ordinary no-match
    searches into Critical ``unresolved-failure`` rows in every review's
    ``run_health`` — false Critical noise, the opposite of the goal. A
    verify-intent command (``pytest``, ``make``, a linter) is the opposite: exit 1
    is a real failure. Exit 0 is success and anything else (>= 2, or a signal) is
    a failure, whatever the intent.
    """
    if exit_code == 0:
        return True
    if exit_code != 1:
        return False
    return False if classify_tool_intent("shell", {"command": command}) == "verify" else None


def record_driver_exec(
    state: Any,
    *,
    command: object,
    exit_code: int | None = None,
    output: str | None = None,
    failed: bool | None = None,
    timed_out: bool = False,
    declined: bool = False,
    output_cut: bool = False,
) -> ToolCallRecord | None:
    """Record one driver-native exec call on the run's trajectory (#858).

    The Codex, Claude and OpenCode drivers execute shell commands natively, so the
    MCP ``tools/call`` door never sees them. This is the shared choke each driver's
    stream consumer calls when a command finishes. The row is a ``shell`` row, so it
    shares a signature with the same command run through the MCP ``shell`` tool.

    Outcome follows the signals the driver has. A zero exit is ``outcome_ok=True``.
    A failing exit on a command that *verifies* something (``pytest``, ``make``, a
    linter) is ``outcome_ok=False`` with the call itself ``ok`` — the command ran
    and failed, exactly as the MCP shell tool reports it. Exit 1 on anything else
    claims nothing: it is the normal answer of a question-answering command (``rg``
    with no match, ``git diff --quiet``), and calling that a failed outcome put a
    Critical row nobody could resolve into every review's ``run_health`` (#885).
    When the tail of the output shows an environment or transient fault, or the
    command timed out or was declined, the call is marked not ``ok`` and carries a
    named ``failure_class`` so ``ignored-tool-error`` and
    ``stale-assumption-after-failure`` can see it. With no signal at all
    ``outcome_ok`` stays ``None``; none is invented.

    ``output_cut`` says the driver showed its model only part of the output, without
    naming which lines, so the read earns no line credit.

    **Total.** This is evidence, not control flow: a non-state ``state``, a
    non-text ``command``, or any failure inside the recorder returns ``None``
    after a debug log and never raises, so it can never fail the tool call it
    describes or change a review decision.
    """
    try:
        if not isinstance(command, str) or not command.strip():
            return None
        if not hasattr(state, "tool_calls"):
            return None
        bare = _unwrap_shell_command(command.strip())
        tail = (output or "")[-_EXEC_OUTPUT_TAIL_CHARS:]
        failure_class: FailureClass = "unknown"
        error: str | None = None
        ok = True
        outcome_ok: bool | None = None
        if declined:
            ok, outcome_ok, failure_class = False, False, "policy"
            error = "command declined by the driver's approval policy"
        elif timed_out:
            ok, outcome_ok, failure_class = False, False, "transient"
            error = f"command timed out: {tail}".strip()
        else:
            if exit_code is not None:
                outcome_ok = _exec_outcome_ok(bare, exit_code)
            elif failed:
                outcome_ok = False
            else:
                outcome_ok = None
            if outcome_ok is False:
                detected = classify_failure_at_execute(tail)
                if detected in {"environment", "transient"}:
                    ok, failure_class = False, detected
                    error = tail or f"command exited {exit_code}"
        return record_tool_call(
            state,
            tool="shell",
            arguments={"command": bare},
            ok=ok,
            outcome_ok=outcome_ok,
            error=error,
            failure_class=failure_class,
            # A read that failed may have printed only its error.
            shown_lines=(1, 0) if output_cut or exit_code else None,
        )
    except Exception as exc:  # an audit trail never breaks a tool call
        logger.debug("trajectory: failed to record driver exec — {}", exc)
        return None


def outcome_ok_from_result(
    result: Any,
    *,
    tool: str | None = None,
    arguments: dict[str, Any] | None = None,
) -> bool | None:
    """Read "did the thing the tool ran succeed?" out of a tool result.

    Returns ``None`` when the tool has no such notion, which is the common
    case — only ``shell`` and the gate-running tools report an outcome
    separate from the call itself. ``None`` is what keeps
    ``unresolved-failure`` keyed to real reported failures rather than to
    every tool whose payload happens to lack an ``exitCode``.

    A ``shell`` call's exit code is read through :func:`_exec_outcome_ok`, the
    same rule the driver-native door uses (#1027): exit 1 from a
    question-answering command (``rg`` with no match, ``git diff --quiet``)
    claims nothing, while exit 1 from a verify-intent command is a failure.
    Both doors write the same ``shell`` signature, so they must read the same
    command the same way. Gate-running tools have no command to classify and
    keep the strict reading: any non-zero exit is a failure.
    """
    if not isinstance(result, dict):
        return None
    command = (arguments or {}).get("command") if tool == "shell" else None
    for key in ("exitCode", "exit_code"):
        value = result.get(key)
        if isinstance(value, int):
            if isinstance(command, str) and command.strip():
                return _exec_outcome_ok(_unwrap_shell_command(command.strip()), value)
            return value == 0
    for key in ("timedOut", "timed_out"):
        if result.get(key) is True:
            return False
    value = result.get("success")
    if isinstance(value, bool):
        return value
    return None


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out


def build_trajectory_record(
    state: ToolState,
    *,
    files_modified: list[str] | None = None,
    external_trace: ExternalTraceRef | None = None,
    current_scope_only: bool = False,
) -> TrajectoryRecord:
    """Assemble the record from recorded tool calls and the run's diff.

    Pure: reads the state it is handed and returns a value. No I/O, no
    ``os.environ``, no network — the caller (``evidence/run_packet.py``) owns
    every environment-shaped input, including ``files_modified``, which comes
    from the run's own unified diff rather than from anything the agent said.

    ``external_trace`` is optional enrichment (D8): its ``tool_calls`` are
    appended after the mediated ones, which is what can lift
    ``read_coverage`` for a driver whose file reads never cross MCP.
    ``current_scope_only`` excludes calls before the latest checkout boundary
    when evaluating current read/completion proof; the default retains all audit history.
    """
    start = getattr(state, "review_scope_tool_call_start", 0) if current_scope_only else 0
    calls = [
        _sanitize_tool_call(ToolCallRecord.model_validate(call))
        for call in (getattr(state, "tool_calls", []) or [])[start:]
    ]
    sources: list[str] = []
    if calls:
        sources.append(SOURCE_MCP)
    if external_trace is not None and (not current_scope_only or start == 0):
        sanitized_external_calls = [_sanitize_tool_call(call) for call in external_trace.tool_calls]
        external_trace = external_trace.model_copy(update={"tool_calls": sanitized_external_calls})
        calls = [*calls, *sanitized_external_calls]
        sources.append(SOURCE_EXTERNAL_TRACE)
    if files_modified:
        sources.append(SOURCE_RUN_DIFF)

    read_paths: list[str] = []
    # ``files_modified`` is the run diff, and only the run diff — never a
    # modify-intent argument. An argument is a weaker write signal than the
    # diff it could be checked against, and on this side a false path
    # *manufactures* a finding instead of suppressing one (Q-D3). Re-adding
    # ``call.paths`` here would bring back ``origin/main..HEAD``,
    # ``HEAD:src/…`` and a bare regex as Major ``changed-unread-file``
    # findings (#796).
    modified_paths: list[str] = list(files_modified or [])
    commands: list[str] = []
    tests: list[str] = []
    failures: list[str] = []
    completion: list[str] = []
    observed_read = False

    for call in calls:
        if call.command:
            commands.append(call.command)
        if call.intent == "read" and call.ok and call.outcome_ok is not False:
            # A read of the materialised diff has no repo path, and it is the read
            # the reviewer is told to make. A partial match such as a grep is not one.
            if call.diff_read_path is not None and call.diff_read != UNKNOWN_READ_SPAN:
                observed_read = True
            if call.paths:
                observed_read = True
                read_paths.extend(call.paths)
        elif call.intent == "verify" and call.command:
            tests.append(call.command)
        if call.intent == "complete" and call.ok:
            completion.append(call.tool)
        if call.outcome_ok is False:
            failures.append(call.command or call.signature)

    resolved: set[str] = set()
    for call in calls:
        if call.outcome_ok is True:
            resolved.add(call.command or call.signature)
    unresolved = [item for item in _dedupe(failures) if item not in resolved]
    fixes = len([item for item in _dedupe(failures) if item in resolved])

    seen_signatures: dict[str, int] = {}
    for call in calls:
        seen_signatures[call.signature] = seen_signatures.get(call.signature, 0) + 1
    retries = sum(count - 1 for count in seen_signatures.values() if count > 1)

    return TrajectoryRecord(
        sources=_dedupe(sources),
        tool_calls=calls,
        files_read=_dedupe(read_paths),
        files_modified=_dedupe(modified_paths),
        commands_run=_dedupe(commands),
        tests_run=_dedupe(tests),
        failures_observed=_dedupe(failures),
        fixes_after_failures=fixes,
        retries=retries,
        unresolved_errors=unresolved,
        completion_claims=_dedupe(completion),
        read_coverage=observed_read,
        external_trace=external_trace,
    )


__all__ = [
    "DRIVER_READ_TOOL",
    "READ_DIFF_TOOL",
    "SOURCE_EXTERNAL_TRACE",
    "SOURCE_MCP",
    "SOURCE_RUN_DIFF",
    "TRAJECTORY_SCHEMA_VERSION",
    "UNKNOWN_READ_SPAN",
    "ExternalTraceRef",
    "FailureClass",
    "Intent",
    "ToolCallRecord",
    "TrajectoryRecord",
    "build_trajectory_record",
    "classify_failure_class",
    "classify_tool_intent",
    "outcome_ok_from_result",
    "record_driver_read",
    "record_tool_call",
]
