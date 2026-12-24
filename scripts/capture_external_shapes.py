"""Record provider CLI streams and GitHub error bodies into the fixture corpus.

The operator runs this by hand with real credentials; an agent never runs it
with a credential and never edits a file under ``tests/fixtures/recorded``
(K-LIVE 2). Every artefact passes through ``scripts.capture_sanitiser`` before
it is written, and a forbidden literal refuses the whole run.

Usage
-----
Build or pull the Action image (it carries the pinned CLIs), then::

    uv run python scripts/capture_external_shapes.py --dry-run --providers all \\
        --github-repo <owner>/<scratch-repo>
    uv run python scripts/capture_external_shapes.py --providers all \\
        --github-repo <owner>/<scratch-repo>
    uv run python scripts/capture_external_shapes.py --github-repo <owner>/<scratch-repo> \\
        --scenarios review_422_unanchorable,review_422_approve_own_pr
    uv run python scripts/capture_external_shapes.py --providers none \\
        --github-repo <owner>/<scratch-repo>

Environment
-----------
``ANTHROPIC_API_KEY``, ``OPENAI_API_KEY``, ``GEMINI_API_KEY`` and
``OPENCODE_API_KEY`` authenticate the provider CLIs. ``CAPTURE_MODEL_OPENCODE``
is optional: the model OpenCode runs with (``provider/model``), passed with
``--model`` as the product passes its own; ``error_exit0`` keeps its unknown model.
``CAPTURE_RATE_LIMITED_KEY_<PROVIDER>`` is optional and supplies a key that is
already rate-limited. ``GH_TOKEN`` authenticates the GitHub calls against the
operator's scratch repository.

Each scenario hands its CLI one key: the valid key for ``ok`` and
``error_exit0``, ``invalid-capture-key`` for ``auth_error``, the rate-limited
key for ``rate_limit``. Claude Code, Gemini and OpenCode read it from their key
variable. Codex 0.174 does not read ``OPENAI_API_KEY`` as its sign-in; it
accepts ``CODEX_API_KEY`` in the environment or an API key in ``auth.json``, so
it gets an isolated ``CODEX_HOME`` holding only an owner-only ``auth.json`` with
the key. ``CODEX_AUTH_JSON``, the ChatGPT sign-in the product accepts, replaces
the valid key when it is set; its tokens are registered as private values. Use a
sign-in made for the capture: Codex may refresh it, which spends the original.
Gemini gets an isolated ``HOME`` and, like the product, ``--skip-trust``,
without which it refuses to run headless. OpenCode gets the product's isolation
environment (``opencode_isolation_env``) with an empty config and data directory,
so the operator's config, plugins and stored sign-ins take no part. These homes
are temporary directories removed when the scenario ends; a Codex home that
cannot be removed (it holds the key) is reported on stderr and fails the run.

``error_exit0`` passes a model id that does not exist, with the same model flag
the product passes (``--model``; ``-m`` for Gemini). Whatever the CLI does is
recorded. A non-zero exit is recorded as ``not_captured`` with the observed
exit code and provocation — the documented limit for that CLI — never by
provoking an API limit or fabricating failure.

Order and guards
----------------
``ok`` runs first. When it is selected and not captured, ``auth_error``,
``rate_limit``, ``error_exit0`` and ``truncated`` are skipped for that source:
a CLI that fails for a setup reason would otherwise be recorded as one of
them. When ``ok`` is not selected the others still run, and each manifest's
``notes`` says the setup was not verified in that run. ``truncated`` is cut
from the captured ``ok`` stream (before its last line, at most
``TRUNCATE_LINES`` lines), so it needs ``ok`` in the same run.

What it writes
--------------
``<out>/<source>/<scenario>/`` with ``manifest.json`` and either
``stream.ndjson`` + ``stderr.txt`` (provider) or ``response.json`` (GitHub),
plus ``<out>/index.json`` naming every (source, scenario) of ``PROVIDER_SOURCES x
PROVIDER_SCENARIOS`` and ``GITHUB_SCENARIOS`` as ``captured`` or
``not_captured`` with a reason, including sources the run did not select
(``not selected for this run``). A run that selects only some sources or
scenarios (``--providers none`` runs the GitHub scenarios alone) replaces the
rows it attempted and keeps, unchanged, every earlier row it did not attempt
whose capture directory exists in ``--out`` (or that is ``not_captured``); an
``index.json`` it cannot read refuses the run. A capture's files replace the
earlier directory only once all are written; when an attempt fails and an
intact earlier capture is in ``--out``, its row stays ``captured`` and stderr
says the earlier capture was kept. When ``ok`` fails, the cause the
CLI reported is printed on stderr, sanitised, and the index records only the
exit code and that the cause was not recorded. Version pins come from
``docker/agent-clis/package.json``; a different CLI version is refused unless
``--allow-version-drift`` is passed and recorded in ``notes``.

Private values
--------------
Before any request the run registers its private values as forbidden
literals, each under a label: ``github-token``, every provider key
(``<source>-key``, ``<source>-rate-limited-key``), ``repository-owner`` and
``repository-name`` of ``--github-repo``, ``api-host`` when ``GITHUB_API_URL``
is not api.github.com, ``user-name``, ``home-directory``, ``host-name`` and
each ``--forbid-literal`` value. A value shorter than four characters, or one
that equals (casefolded) a key or enum word of the captured formats
(``FORMAT_WORDS``, for example a login named ``user``), is skipped with a notice
naming its label. Every file the run writes (captures, manifests and their
``notes``, ``index.json`` and its reasons) is checked, in any letter case. A capture whose sanitised text still
holds a registered value is refused, and the refusal names the label only.
Pick a scratch owner and repository name that do not occur in the placeholder
vocabulary (``acme``, ``demo``, ``example``, ``invalid``, ``placeholder``).

What it never does
------------------
It never reads a credential from a file, never prints one, never targets
``alexhawat/mergeCraft``, and never writes outside ``--out`` except the
temporary CLI homes above and Claude Code's temporary working directory
below, which it removes (the Codex ``auth.json`` is the only file a key is
written to).

Claude Code runs in a fresh working directory inside the scenario's temporary
directory. Its ``ok`` prompt asks for one ``Read`` of ``CLAUDE_OK_READ_FILE``,
a short note the capture writes there, so the recording holds a tool call (a
``tool_use`` block in an ``assistant`` message, its ``tool_result`` in a
``user`` message) as well as the answer. The argv stays the product's: the
``--disallowedTools`` deny list keeps writes, commands and web tools out, and
no permission-skipping flag is passed. Every CLI's working directory (that
temporary one, or the current directory) is registered with the sanitiser,
which rewrites it to ``<WORKDIR>`` and keeps the rest of each path; a form of
Claude Code's working directory left over refuses the capture. It is an
operator tool run by hand outside CI, so ``CAPTURE_INVOCATIONS`` carries the
non-CI argv: the CI-only ``-y`` and ``--dangerously-skip-permissions`` flags are
not part of a capture.

Module: scripts.capture_external_shapes
Depends: argparse, getpass, json, os, re, shutil, socket, subprocess, urllib.parse,
    httpx, mergecraft.agents, mergecraft.security.private_files

Exports:
    CAPTURE_INVOCATIONS — the argv each CLI is captured with (D5).
    CAPTURE_ONLY_FLAGS — flags the capture adds to the product's argv.
    ISOLATED_HOME_ENV — the home variable the product isolates for each CLI.
    main — CLI entry; returns a process exit code.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final, cast

import httpx

from mergecraft.agents import codex, gemini, opencode
from mergecraft.agents.claude import CLAUDE_DISALLOWED_TOOLS, build_agents_json
from mergecraft.security.broker import subscription_auth_usable
from mergecraft.security.private_files import write_private_file

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
# E402: ``capture_sanitiser`` is a sibling script, not an installed module, so it
# is importable only after the ``sys.path`` insert above.
from capture_sanitiser import (  # noqa: E402
    SanitisationError,
    check_literals,
    sanitise_capture,
    sanitise_files,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from mergecraft.agents.shared import AgentRunContext

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
PINS_FILE: Final[Path] = REPO_ROOT / "docker" / "agent-clis" / "package.json"
DEFAULT_OUT: Final[Path] = REPO_ROOT / "tests" / "fixtures" / "recorded"

PROMPT_PLACEHOLDER: Final[str] = "<PROMPT>"
MCP_CONFIG_PLACEHOLDER: Final[str] = "<MCP_CONFIG>"
DISALLOWED_PLACEHOLDER: Final[str] = "<DISALLOWED_TOOLS>"
AGENTS_PLACEHOLDER: Final[str] = "<AGENTS_JSON>"

SYSTEM_PROMPT: Final[str] = (
    "You are mergeCraft's reviewer. The diff is attached as the user message. "
    "Reply with the single word OK."
)
CAPTURE_PROMPT: Final[str] = "Reply with the single word OK."

#: D5 — the deterministic ``error_exit0`` provocation: a model id no provider
#: has, passed with the same flag the product passes for that CLI.
ERROR_EXIT0_MODEL: Final[str] = "mergecraft-capture-nonexistent-model"
MODEL_FLAG_BY_SOURCE: Final[dict[str, tuple[str, ...]]] = {
    "claude-code": ("--model", ERROR_EXIT0_MODEL),
    "codex": ("--model", ERROR_EXIT0_MODEL),
    "gemini-cli": ("-m", ERROR_EXIT0_MODEL),
    "opencode": ("--model", ERROR_EXIT0_MODEL),
}

#: The Claude Code ``ok`` run reads this file, which the capture writes into the
#: scenario's temporary working directory, so the recording also holds one tool
#: call: a ``tool_use`` block in an ``assistant`` message and its ``tool_result``
#: block in a ``user`` message. ``Read`` inside the working directory needs no
#: permission prompt; the product's ``--disallowedTools`` deny list keeps every
#: write, command and web tool out of the run, and no permission-skipping flag is
#: passed, so the run stays non-interactive and read-only.
CLAUDE_OK_READ_FILE: Final[str] = "capture-note.txt"
CLAUDE_OK_READ_CONTENT: Final[str] = "mergeCraft capture note. There is nothing to review here.\n"
CLAUDE_OK_PROMPT: Final[str] = (
    f"Use the Read tool once to read the file {CLAUDE_OK_READ_FILE} in the current working "
    "directory. Use no other tool. Then reply with the single word OK."
)

#: What Claude Code turns a working-directory path into to name its project.
_PROJECT_NAME_UNSAFE: Final[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9]")

#: Sources that run in a fresh directory inside the scenario's temporary
#: directory instead of the operator's current directory.
WORKDIR_SOURCES: Final[frozenset[str]] = frozenset({"claude-code"})

#: The argv each CLI is captured with (D5). Values are placeholders the script
#: fills in; ``tests/scripts/test_capture_invocations.py`` keeps this table and
#: the product's own argv in step.
CAPTURE_INVOCATIONS: Final[dict[str, tuple[str, ...]]] = {
    "claude-code": (
        "claude",
        "--print",
        "--verbose",
        "--output-format",
        "stream-json",
        "--setting-sources",
        "user",
        "--strict-mcp-config",
        "--mcp-config",
        MCP_CONFIG_PLACEHOLDER,
        "--disallowedTools",
        DISALLOWED_PLACEHOLDER,
        "--agents",
        AGENTS_PLACEHOLDER,
        "--effort",
        "high",
    ),
    "codex": ("codex", "exec", "--json", "-"),
    "gemini-cli": (
        "gemini",
        "-p",
        gemini.GEMINI_STDIN_PROMPT_TRAILER,
        "--output-format",
        "stream-json",
        gemini.GEMINI_TRUST_FLAG,
    ),
    "opencode": (
        "opencode",
        "run",
        "--standalone",
        "--format",
        "json",
        "--title",
        "mergecraft",
        PROMPT_PLACEHOLDER,
    ),
}

#: Flags a capture adds to the product's argv; none today. Gemini's
#: ``--skip-trust`` started here and moved into ``CAPTURE_INVOCATIONS`` once the
#: product passed it too. ``tests/scripts/test_capture_invocations.py`` fails
#: when the product passes a flag listed here.
CAPTURE_ONLY_FLAGS: Final[dict[str, tuple[str, ...]]] = {}

#: The variable the product points at an isolated per-run home for each CLI
#: (``codex._build_env`` sets ``CODEX_HOME``, ``gemini._build_env`` sets
#: ``HOME``). The capture isolates the same one in a temporary directory that is
#: removed after the run, so the operator's own CLI state takes no part in it;
#: ``tests/scripts/test_capture_invocations.py`` keeps the two in step.
ISOLATED_HOME_ENV: Final[dict[str, str]] = {"codex": "CODEX_HOME", "gemini-cli": "HOME"}

PROVIDER_SOURCES: Final[tuple[str, ...]] = tuple(CAPTURE_INVOCATIONS)

#: Sources whose prompt goes on stdin rather than in argv.
STDIN_SOURCES: Final[frozenset[str]] = frozenset({"claude-code", "codex", "gemini-cli"})

PACKAGE_BY_SOURCE: Final[dict[str, str]] = {
    "claude-code": "@anthropic-ai/claude-code",
    "codex": "@openai/codex",
    "gemini-cli": "@google/gemini-cli",
    "opencode": "@opencode/cli",
}

#: The GitHub API the captures call; a host other than api.github.com is private
#: to the operator and is registered as a forbidden literal.
GITHUB_API_URL = "https://api.github.com"

#: A registered private value shorter than this is skipped with a notice: a
#: short value matches too much unrelated text to be a useful check.
MIN_PRIVATE_LITERAL_LENGTH: Final[int] = 4

#: Words that are JSON keys or enum values of the GitHub and provider payloads
#: the captures hold. A private value equal to one of them (casefolded), such as
#: a login named ``user``, would refuse every capture, so it is not registered:
#: a notice names its label, and the operator checks the written files by eye.
FORMAT_WORDS: Final[frozenset[str]] = frozenset(
    {
        "admin",
        "assistant",
        "body",
        "bot",
        "content",
        "error",
        "event",
        "id",
        "login",
        "message",
        "model",
        "name",
        "node",
        "owner",
        "result",
        "role",
        "root",
        "runner",
        "state",
        "status",
        "system",
        "text",
        "type",
        "user",
        "users",
    }
)

KEY_ENV_BY_SOURCE: Final[dict[str, str]] = {
    "claude-code": "ANTHROPIC_API_KEY",
    "codex": "OPENAI_API_KEY",
    "gemini-cli": "GEMINI_API_KEY",
    "opencode": opencode.OPENCODE_API_KEY_ENV,
}

#: The model OpenCode runs with, when the operator's key does not cover the default.
OPENCODE_MODEL_ENV: Final[str] = "CAPTURE_MODEL_OPENCODE"

#: Run in this order: ``ok`` first, because it shows the CLI's setup works.
PROVIDER_SCENARIOS: Final[tuple[str, ...]] = (
    "ok",
    "auth_error",
    "rate_limit",
    "error_exit0",
    "truncated",
)

#: Scenarios whose capture only means what its name says when the setup works.
#: When ``ok`` is selected and not captured they are skipped: a CLI that fails
#: for a setup reason (no credential reaching it, an untrusted directory) would
#: otherwise be recorded as an auth error or a truncated stream.
SETUP_DEPENDENT_SCENARIOS: Final[frozenset[str]] = frozenset(
    {"auth_error", "rate_limit", "error_exit0", "truncated"}
)

#: The key the ``auth_error`` scenario hands the CLI.
INVALID_CAPTURE_KEY: Final[str] = "invalid-capture-key"

GITHUB_SOURCE: Final[str] = "github-rest"
GITHUB_SCENARIOS: Final[tuple[str, ...]] = (
    "review_created",
    "review_422_unanchorable",
    "review_422_mixed",
    "review_422_approve_own_pr",
    "review_stale_commit",
    "review_422_commit_not_in_pr",
    "review_422_object_form",
    "secondary_rate_limit_403",
    "server_error_5xx",
)

#: The review each GitHub scenario posts, and the status it expects back.
_GITHUB_REVIEWS: Final[dict[str, tuple[str, str]]] = {
    "review_created": ("COMMENT", "anchorable"),
    "review_422_unanchorable": ("COMMENT", "unanchorable"),
    "review_422_mixed": ("COMMENT", "mixed"),
    "review_422_approve_own_pr": ("APPROVE", "anchorable"),
    "review_stale_commit": ("COMMENT", "anchorable"),
    "review_422_commit_not_in_pr": ("COMMENT", "anchorable"),
    # The mixed review shape of p2 case S6; whatever status GitHub sends is
    # recorded (D7).
    "review_422_object_form": ("COMMENT", "mixed"),
    "secondary_rate_limit_403": ("COMMENT", "anchorable"),
    "server_error_5xx": ("COMMENT", "anchorable"),
}

ALLOWED_HEADERS: Final[tuple[str, ...]] = (
    "retry-after",
    "x-ratelimit-remaining",
    "x-ratelimit-reset",
    "content-type",
)

MAX_CAPTURE_BYTES: Final[int] = 256 * 1024
TRUNCATE_LINES: Final[int] = 5
CLI_TIMEOUT_SECONDS: Final[int] = 180

#: How long the removal of a Codex home is retried: a background plugin download
#: can outlive the CLI and still write into the home while it is removed.
CODEX_HOME_REMOVAL_SECONDS: Final[float] = 15.0
CODEX_HOME_RETRY_SECONDS: Final[float] = 0.25

#: The longest cause of a failed ok run the operator is shown.
MAX_CAUSE_CHARACTERS: Final[int] = 300
_ANSI_ESCAPE: Final[re.Pattern[str]] = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_SEMVER = re.compile(r"\d+\.\d+\.\d+")


#: The index reason of a scenario a run did not attempt and no earlier row covers.
NOT_SELECTED: Final[str] = "not selected for this run"

#: ``--providers none`` runs the GitHub scenarios alone.
NO_PROVIDERS: Final[str] = "none"


class CaptureError(RuntimeError):
    """The capture cannot proceed; the operator must fix the environment."""


class CaptureWriteError(RuntimeError):
    """A capture's files could not be written; the earlier capture, if any, is kept."""


@dataclass(slots=True)
class _Index:
    """One row per (source, scenario); a later outcome replaces an earlier one."""

    entries: list[dict[str, Any]] = field(default_factory=list)
    #: Set when a capture was refused; the run then exits 2.
    refused: bool = False
    #: The rows of this run that only say "not selected": the run did not
    #: attempt them, so an earlier run's row for them is kept (``_merged_rows``).
    unselected: set[tuple[str, str]] = field(default_factory=set)

    def not_selected(self, source: str, scenario: str) -> None:
        self.skipped(source, scenario, NOT_SELECTED)
        self.unselected.add((source, scenario))

    def refuse(self, source: str, scenario: str, message: str) -> None:
        """Record a refused capture; its message names a rule or a label, never a value."""
        print(f"capture refused: {source}/{scenario}: {message}", file=sys.stderr)
        self.refused = True
        self.skipped(source, scenario, f"refused: {message}")

    def captured(self, source: str, scenario: str) -> None:
        self._put({"source": source, "scenario": scenario, "status": "captured"})

    def skipped(self, source: str, scenario: str, reason: str) -> None:
        self._put(
            {
                "source": source,
                "scenario": scenario,
                "status": "not_captured",
                "reason": reason,
            }
        )

    def row(self, source: str, scenario: str) -> dict[str, Any] | None:
        for entry in self.entries:
            if entry["source"] == source and entry["scenario"] == scenario:
                return entry
        return None

    def _put(self, entry: dict[str, Any]) -> None:
        self.unselected.discard((entry["source"], entry["scenario"]))
        for position, existing in enumerate(self.entries):
            if (existing["source"], existing["scenario"]) == (entry["source"], entry["scenario"]):
                self.entries[position] = entry
                return
        self.entries.append(entry)


def _pins() -> dict[str, str]:
    data = json.loads(PINS_FILE.read_text(encoding="utf-8"))
    dependencies = data.get("dependencies") or {}
    return {name: str(version) for name, version in dependencies.items()}


def _binary_version(binary: str, *, forbid_literals: Mapping[str, str]) -> str:
    """The CLI's version; raise ``CaptureError`` with a fixed reason when there is none.

    Unparsable ``--version`` output is shown to the operator on stderr,
    sanitised, and never quoted in the index (the same rule as a failed ``ok``).
    """
    path = shutil.which(binary)
    if path is None:
        raise CaptureError(f"{binary} is not on PATH; run inside the Action image")
    completed = subprocess.run(
        [path, "--version"], capture_output=True, text=True, check=False, timeout=60
    )
    match = _SEMVER.search(completed.stdout or completed.stderr)
    if match is None:
        shown = _operator_text(
            " ".join(_ANSI_ESCAPE.sub("", completed.stdout or completed.stderr).split()),
            forbid_literals=forbid_literals,
        )
        print(f"{binary} --version printed: {shown or '(nothing)'}", file=sys.stderr)
        raise CaptureError(
            f"{binary} --version printed no version; its output was shown to the operator "
            "on stderr and is not recorded"
        )
    return match.group()


def _with_scenario_args(source: str, argv: Sequence[str], scenario: str) -> list[str]:
    """Add the model arguments of ``scenario`` where the product passes its model."""
    tokens = list(argv)
    model_args: list[str] = []
    if scenario == "error_exit0":
        model_args = list(MODEL_FLAG_BY_SOURCE[source])
    elif source == "opencode" and (model := os.environ.get(OPENCODE_MODEL_ENV, "").strip()):
        model_args = [MODEL_FLAG_BY_SOURCE[source][0], model]
    if model_args:
        if source in {"codex", "opencode"} and tokens and tokens[-1] in {PROMPT_PLACEHOLDER, "-"}:
            tokens = [*tokens[:-1], *model_args, tokens[-1]]
        else:
            tokens.extend(model_args)
    tokens.extend(CAPTURE_ONLY_FLAGS.get(source, ()))
    return tokens


def _resolve_argv(source: str, *, mcp_config_path: Path, scenario: str = "ok") -> list[str]:
    argv: list[str] = []
    for token in _with_scenario_args(source, CAPTURE_INVOCATIONS[source], scenario):
        if token == MCP_CONFIG_PLACEHOLDER:
            argv.append(str(mcp_config_path))
        elif token == DISALLOWED_PLACEHOLDER:
            argv.append(CLAUDE_DISALLOWED_TOOLS)
        elif token == AGENTS_PLACEHOLDER:
            argv.append(build_agents_json())
        elif token == PROMPT_PLACEHOLDER:
            argv.append(CAPTURE_PROMPT)
        else:
            argv.append(token)
    return argv


def _capture_argv(source: str, scenario: str = "ok") -> list[str]:
    """Return the argv as it is recorded in a manifest (placeholders kept)."""
    return _with_scenario_args(source, CAPTURE_INVOCATIONS[source], scenario)


def _size_capped(lines: Sequence[str]) -> tuple[list[str], bool]:
    kept: list[str] = []
    used = 0
    for line in lines:
        encoded = len(line.encode("utf-8")) + 1
        if used + encoded > MAX_CAPTURE_BYTES:
            return kept, True
        kept.append(line)
        used += encoded
    return kept, False


def _write(path: Path, content: str, *, forbid_literals: Mapping[str, str]) -> None:
    """Write one file, refusing it when it holds a registered private value."""
    check_literals(content, forbid_literals=forbid_literals)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


def _write_capture(
    directory: Path, files: Mapping[str, str], *, forbid_literals: Mapping[str, str]
) -> None:
    """Write one capture's files as a whole, or leave ``directory`` as it was.

    Every file is checked first, then written into a hidden staging directory
    beside ``directory``, which replaces it only once every file is written. A
    refusal or a failed write therefore never leaves a half-written capture in
    place of an earlier one; a failed write raises ``CaptureWriteError``.
    """
    for content in files.values():
        check_literals(content, forbid_literals=forbid_literals)
    directory.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{directory.name}.new-", dir=directory.parent))
    previous: Path | None = None
    try:
        staging.chmod(0o755)
        for name, content in files.items():
            _write(staging / name, content, forbid_literals=forbid_literals)
        if directory.exists():
            previous = directory.parent / f".{directory.name}.old-{secrets.token_hex(4)}"
            directory.rename(previous)
        staging.rename(directory)
    except OSError as exc:
        if previous is not None and not directory.exists():
            previous.rename(directory)
        shutil.rmtree(staging, ignore_errors=True)
        raise CaptureWriteError(f"writing the capture failed ({type(exc).__name__})") from exc
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    if previous is not None:
        try:
            shutil.rmtree(previous)
        except OSError as exc:
            print(
                f"the replaced capture {previous} could not be removed "
                f"({type(exc).__name__}); remove it before committing",
                file=sys.stderr,
            )


def _capture_intact(out: Path, source: str, scenario: str) -> bool:
    """True when ``out`` holds a loadable capture (``tests/support/recorded.capture_exists``)."""
    return (out / source / scenario / "manifest.json").is_file()


def _read_earlier_index(out: Path) -> list[dict[str, Any]]:
    """The rows of the ``index.json`` already in ``out``; raise when it cannot be read.

    A partial run keeps the rows it does not attempt, so an index it cannot
    read refuses the run before any request instead of being overwritten.
    """
    path = out / "index.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CaptureError(f"{path} cannot be read ({type(exc).__name__}); fix or move it") from exc
    rows = data.get("captures") if isinstance(data, dict) and data.get("schema") == 1 else None
    if not isinstance(rows, list) or not all(
        isinstance(row, dict)
        and isinstance(row.get("source"), str)
        and isinstance(row.get("scenario"), str)
        and row.get("status") in {"captured", "not_captured"}
        for row in rows
    ):
        raise CaptureError(f"{path} is not a schema 1 capture index; fix or move it")
    return rows


def _merged_rows(
    out: Path, index: _Index, earlier: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """This run's rows merged into the earlier index.

    A (source, scenario) this run attempted gets this run's row, except when
    the attempt failed and ``out`` still holds an intact earlier capture: the
    row then stays ``captured`` (index and disk agree) and stderr says the
    earlier capture was kept. One it did not attempt keeps its earlier row
    unchanged when its capture directory exists in ``out``, or when the earlier
    row is ``not_captured`` (still true); an earlier ``captured`` row whose
    directory is gone becomes "not selected".
    """
    attempted = {
        (entry["source"], entry["scenario"])
        for entry in index.entries
        if (entry["source"], entry["scenario"]) not in index.unselected
    }
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in earlier:
        key = (row["source"], row["scenario"])
        if key in seen:
            continue
        seen.add(key)
        if key in attempted:
            merged.append(_attempted_row(out, cast("dict[str, Any]", index.row(*key))))
        elif (out / key[0] / key[1]).is_dir() or row["status"] == "not_captured":
            merged.append(row)
        else:
            merged.append(
                {
                    "source": key[0],
                    "scenario": key[1],
                    "status": "not_captured",
                    "reason": NOT_SELECTED,
                }
            )
    merged.extend(
        _attempted_row(out, entry) if (entry["source"], entry["scenario"]) in attempted else entry
        for entry in index.entries
        if (entry["source"], entry["scenario"]) not in seen
    )
    return merged


def _attempted_row(out: Path, row: dict[str, Any]) -> dict[str, Any]:
    """This run's row, or ``captured`` when a failed attempt left an earlier capture intact."""
    source, scenario = row["source"], row["scenario"]
    if row["status"] == "captured" or not _capture_intact(out, source, scenario):
        return row
    print(
        f"{source}/{scenario}: this run's attempt failed ({row.get('reason', 'no reason')}); "
        "the earlier capture was kept",
        file=sys.stderr,
    )
    return {"source": source, "scenario": scenario, "status": "captured"}


def _write_index(
    out: Path,
    index: _Index,
    forbid_literals: Mapping[str, str],
    earlier: Sequence[dict[str, Any]] = (),
) -> bool:
    """Write ``index.json``; return ``False`` when a reason had to be withheld.

    The rows of ``earlier`` this run did not attempt are kept (``_merged_rows``).
    Each reason (exception text, ``--version`` output) is checked for the
    registered values. A reason that holds one is replaced by a notice naming
    the value's label, and the run fails.
    """
    clean = True
    entries: list[dict[str, Any]] = []
    for entry in _merged_rows(out, index, earlier):
        reason = entry.get("reason")
        if reason is not None:
            try:
                check_literals(str(reason), forbid_literals=forbid_literals)
            except SanitisationError as exc:
                clean = False
                print(
                    f"capture refused: the reason for {entry['source']}/{entry['scenario']} "
                    f"was withheld: {exc}",
                    file=sys.stderr,
                )
                reason = f"withheld: {exc}"
        entries.append({**entry, **({"reason": reason} if reason is not None else {})})
    out.mkdir(parents=True, exist_ok=True)
    _write(
        out / "index.json",
        json.dumps({"schema": 1, "captures": entries}, indent=2) + "\n",
        forbid_literals=forbid_literals,
    )
    return clean


def _write_provider_capture(
    out: Path,
    source: str,
    scenario: str,
    *,
    tool_version: str,
    argv: Sequence[str],
    exit_code: int | None,
    stdout: str,
    stderr: str,
    truncated: bool,
    kept_lines: int | None,
    notes: str,
    forbid_literals: Mapping[str, str],
    workdirs: Sequence[str] = (),
) -> None:
    # Both files together: a run identifier in the stream and in stderr gets
    # the same placeholder, no numeric placeholder equals a number either file
    # holds, and the counts cover the whole capture.
    files = sanitise_files(
        {"stream.ndjson": stdout, "stderr.txt": stderr},
        forbid_literals=forbid_literals,
        workdirs=workdirs,
    )
    stream, errors = files["stream.ndjson"], files["stderr.txt"]
    rules = {entry["rule"]: int(entry["count"]) for entry in errors.rules}
    manifest = {
        "schema": 1,
        "source": source,
        "scenario": scenario,
        "tool": argv[0],
        "tool_version": tool_version,
        "captured_on": _today(),
        "command": list(argv),
        "exit_code": exit_code,
        "http_status": None,
        "headers": {},
        "sanitisation": [{"rule": rule, "count": count} for rule, count in sorted(rules.items())],
        "truncated_by_capture": truncated,
        "notes": notes,
    }
    if truncated:
        manifest["kept_lines"] = kept_lines
    directory = out / source / scenario
    manifest_text = json.dumps(manifest, indent=2) + "\n"
    _write_capture(
        directory,
        {
            "stream.ndjson": stream.content,
            "stderr.txt": errors.content,
            "manifest.json": manifest_text,
        },
        forbid_literals=forbid_literals,
    )


def _today() -> str:
    return datetime.now(tz=UTC).date().isoformat()


def _run_cli(
    argv: Sequence[str],
    *,
    env: dict[str, str],
    stdin_text: str | None,
    cwd: Path | None = None,
) -> tuple[int, str, str]:
    completed = subprocess.run(
        list(argv),
        input=stdin_text,
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        timeout=CLI_TIMEOUT_SECONDS,
        check=False,
    )
    return completed.returncode, completed.stdout, completed.stderr


def _has_error_event(stdout: str) -> bool:
    """True when the stream carries a provider-level error event at exit 0.

    A failed tool call (``tool_result`` with ``status: "error"``) is not a
    provider error; only a turn-level error event or failed ``result`` counts.
    """
    for line in stdout.split("\n"):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type == "result":
            if event.get("is_error") is True:
                return True
            subtype = event.get("subtype")
            if isinstance(subtype, str) and subtype.strip().lower().startswith("error"):
                return True
            if event.get("status") == "error":
                return True
            continue
        if event_type in {"error", "turn.failed"}:
            severity = event.get("severity")
            if event_type != "error" or severity is None or severity == "error":
                return True
    return False


def _event_error_message(event: Any) -> str:
    """The message of an ``error``-type stream event, else an empty string."""
    if not isinstance(event, dict) or event.get("type") != "error":
        return ""
    message = event.get("message")
    if not isinstance(message, str):
        nested = event.get("error")
        message = nested.get("message") if isinstance(nested, dict) else None
    return message if isinstance(message, str) else ""


def _failure_cause(stdout: str, stderr: str, *, forbid_literals: Mapping[str, str]) -> str:
    """The last error the CLI reported, sanitised and cut, for the operator's terminal.

    The last ``error``-type event's message on stdout, else the last non-blank
    stderr line. It goes through the sanitiser like a capture and through the
    registered-value check; a cause that fails either is withheld, naming the
    rule or label only. It is never written to a file: a provider's message can
    carry account-specific text (a billing arrangement, a project number) that
    no registered value covers.
    """
    message = ""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = _event_error_message(event).strip() or message
    if not message:
        lines = [line for line in _ANSI_ESCAPE.sub("", stderr).splitlines() if line.strip()]
        message = lines[-1] if lines else ""
    message = " ".join(_ANSI_ESCAPE.sub("", message).split())
    return _operator_text(message, forbid_literals=forbid_literals)


def _operator_text(message: str, *, forbid_literals: Mapping[str, str]) -> str:
    """``message`` sanitised, checked and cut for the operator's terminal; never for a file."""
    if not message:
        return ""
    try:
        clean = sanitise_capture(message).content
        check_literals(clean, forbid_literals=forbid_literals)
    except SanitisationError as exc:
        return f"(withheld: {exc})"
    if len(clean) > MAX_CAUSE_CHARACTERS:
        clean = clean[: MAX_CAUSE_CHARACTERS - 1].rstrip() + "…"
    return clean


def _failed_ok_reason(
    source: str, exit_code: int, stdout: str, stderr: str, *, forbid_literals: Mapping[str, str]
) -> str:
    """Show the operator why ``ok`` failed; return the fixed reason the index records."""
    cause = _failure_cause(stdout, stderr, forbid_literals=forbid_literals)
    if cause:
        print(f"{source}/ok: the CLI reported: {cause}", file=sys.stderr)
        return (
            f"the ok run exited {exit_code}; the cause the CLI reported was shown to the "
            "operator on stderr and is not recorded"
        )
    return f"the ok run exited {exit_code}; the CLI reported no cause"


def _rate_limited_key_env(source: str) -> str:
    return f"CAPTURE_RATE_LIMITED_KEY_{source.upper().replace('-', '_')}"


def _scenario_key(source: str, scenario: str) -> str:
    """The key ``scenario`` hands the CLI: the valid key, the placeholder, or the limited key."""
    if scenario == "auth_error":
        return INVALID_CAPTURE_KEY
    if scenario == "rate_limit":
        return os.environ.get(_rate_limited_key_env(source), "")
    return os.environ.get(KEY_ENV_BY_SOURCE[source], "")


def _codex_sign_in() -> str:
    """The operator's ChatGPT sign-in, or an empty string when none is set."""
    raw = os.environ.get(codex.CODEX_AUTH_ENV, "").strip()
    if raw and not subscription_auth_usable(raw):
        raise CaptureError(f"{codex.CODEX_AUTH_ENV} is set but holds no usable ChatGPT sign-in")
    return raw


def _codex_scenario_auth(scenario: str) -> str:
    """The ``auth.json`` of ``scenario``: the sign-in where the valid key would go, else a key."""
    if scenario not in {"auth_error", "rate_limit"} and (sign_in := _codex_sign_in()):
        return sign_in
    return _codex_auth_json(_scenario_key("codex", scenario))


def _codex_sign_in_literals() -> list[tuple[str, str]]:
    """Every token and account value of the sign-in, by label."""
    raw = _codex_sign_in()
    if not raw:
        return []
    data = json.loads(raw)
    tokens = data.get("tokens")
    values = {**data, **(tokens if isinstance(tokens, dict) else {})}
    return [
        (f"codex-sign-in-{name}", value)
        for name, value in values.items()
        if isinstance(value, str) and name not in {"auth_mode", "last_refresh"}
    ]


def _codex_auth_json(api_key: str) -> str:
    """The ``auth.json`` ``codex login --with-api-key`` writes for an API key."""
    return json.dumps(
        {"auth_mode": "apikey", "OPENAI_API_KEY": api_key, "tokens": None, "last_refresh": None}
    )


@contextlib.contextmanager
def _isolated_codex_home(scratch: Path, auth_json: str) -> Iterator[Path]:
    """Yield a ``CODEX_HOME`` holding only ``auth.json``; remove it on exit.

    Codex 0.174 does not read ``OPENAI_API_KEY`` as its sign-in (the first live
    run got 401 "Missing bearer" on every scenario); the key goes into an
    owner-only ``auth.json``. Its parent is chosen by the product's own
    ``codex._safe_codex_home_parent``: Codex refuses a home under ``/tmp``.
    """
    context = cast("AgentRunContext", SimpleNamespace(tmpdir=str(scratch)))
    parent = codex._safe_codex_home_parent(context)
    # Outside ``scratch`` the parent is ``<runner temp or cache>/<scratch name>``,
    # unique to this run and removed with everything under it.
    root = parent if not parent.is_relative_to(scratch) else parent / ".codex"
    home = parent / ".codex" / "capture"
    if root.exists():
        raise CaptureError("the isolated Codex home already exists; refusing to reuse it")
    try:
        home.mkdir(mode=0o700, parents=True)
        write_private_file(home / "auth.json", auth_json)
        yield home
    finally:
        with contextlib.suppress(OSError):
            (home / "auth.json").unlink()
        _remove_codex_home(root)


def _remove_tree(root: Path) -> None:
    """Remove ``root``, retrying while a process the CLI left behind still writes into it."""
    deadline = time.monotonic() + CODEX_HOME_REMOVAL_SECONDS
    while root.exists():
        try:
            shutil.rmtree(root)
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(CODEX_HOME_RETRY_SECONDS)


def _remove_codex_home(root: Path) -> None:
    """Remove the isolated Codex home; raise ``CaptureError`` when any of it stays.

    The home held the key in ``auth.json``, so a failed removal is reported on
    stderr, with whether the key file is still there, and fails the run.
    """
    try:
        _remove_tree(root)
    except OSError as exc:
        key_note = (
            "it holds the key in auth.json"
            if any(root.rglob("auth.json"))
            else "its auth.json with the key is already gone"
        )
        print(
            f"capture refused: the temporary Codex home {root} could not be removed "
            f"({type(exc).__name__}); {key_note}: remove it by hand",
            file=sys.stderr,
        )
        raise CaptureError("the temporary Codex home could not be removed") from exc


def _isolated_opencode_env(scratch: Path) -> dict[str, str]:
    """The product's OpenCode isolation variables, over empty directories in ``scratch``."""
    config_dir = scratch / "opencode-config"
    data_home = scratch / "opencode-data"
    for directory in (config_dir, data_home):
        directory.mkdir(mode=0o700)
    config_path = scratch / "opencode.json"
    config_path.write_text("{}", encoding="utf-8")
    return opencode.opencode_isolation_env(
        config_path=config_path, config_dir=config_dir, data_home=data_home, config_json="{}"
    )


@contextlib.contextmanager
def _prepared_environment(source: str, scenario: str, scratch: Path) -> Iterator[dict[str, str]]:
    """Yield the CLI's environment for ``scenario``, set up as the product sets it up.

    Each scenario gets its own key (``_scenario_key``). Codex reads it from an
    isolated ``CODEX_HOME``; the other CLIs read it from their key variable.
    Gemini gets an isolated ``HOME`` and OpenCode the product's isolation
    environment, as the product gives them. Every directory
    is removed when the block exits, so no key outlives the run.
    """
    env = dict(os.environ)
    key_env = KEY_ENV_BY_SOURCE[source]
    key = _scenario_key(source, scenario)
    if source == "codex":
        for name in (key_env, codex.CODEX_API_KEY_ENV, codex.CODEX_AUTH_ENV):
            env.pop(name, None)
        with _isolated_codex_home(scratch, _codex_scenario_auth(scenario)) as home:
            env[ISOLATED_HOME_ENV[source]] = str(home)
            yield env
        return
    if scenario in {"auth_error", "rate_limit"}:
        env[key_env] = key
    if source == "opencode":
        env.pop(opencode.OPENCODE_AUTH_ENV, None)
        env.update(_isolated_opencode_env(scratch))
    if source in ISOLATED_HOME_ENV:
        home = scratch / "home"
        home.mkdir(mode=0o700)
        env[ISOLATED_HOME_ENV[source]] = str(home)
    yield env


@dataclass(frozen=True, slots=True)
class _OkRun:
    """What a captured ``ok`` run leaves for ``truncated`` to be cut from."""

    stdout: str
    version: str
    argv: tuple[str, ...]
    notes: str
    workdirs: tuple[str, ...] = ()


def _capture_prompt(source: str, scenario: str) -> str:
    """The user prompt a scenario hands its CLI."""
    if source == "claude-code" and scenario == "ok":
        return CLAUDE_OK_PROMPT
    return CAPTURE_PROMPT


def _prepared_workdir(scratch: Path) -> Path:
    """A working directory holding only the note the Claude Code ``ok`` run reads."""
    workdir = scratch / "workdir"
    workdir.mkdir(mode=0o700)
    (workdir / CLAUDE_OK_READ_FILE).write_text(CLAUDE_OK_READ_CONTENT, encoding="utf-8")
    return workdir


def _join_notes(*parts: str) -> str:
    return "; ".join(part for part in parts if part)


def _capture_provider(
    source: str,
    scenario: str,
    *,
    out: Path,
    pin: str,
    notes: str,
    allow_version_drift: bool,
    forbid_literals: Mapping[str, str],
    index: _Index,
) -> _OkRun | None:
    """Run one scenario; return the ``ok`` run when it was captured."""
    binary = CAPTURE_INVOCATIONS[source][0]
    try:
        version = _binary_version(binary, forbid_literals=forbid_literals)
    except CaptureError as exc:
        index.skipped(source, scenario, str(exc))
        return None
    if version != pin:
        message = f"{binary} {version} differs from the pin {pin}"
        if not allow_version_drift:
            index.skipped(source, scenario, message + "; re-run with --allow-version-drift")
            raise CaptureError(message)
        notes = _join_notes(notes, f"version drift: {message}")

    if scenario == "rate_limit" and not os.environ.get(_rate_limited_key_env(source)):
        index.skipped(source, scenario, "documented limit: no rate-limited key; never provoked")
        return None

    recorded_argv = _capture_argv(source, scenario)
    stdin_text: str | None = None
    if source in STDIN_SOURCES:
        stdin_text = f"{SYSTEM_PROMPT}\n\n{_capture_prompt(source, scenario)}"
    # A Codex home that stays is reported by ``_remove_codex_home``; a second error
    # from this directory's own cleanup would only hide that report.
    with tempfile.TemporaryDirectory(
        prefix="mergecraft-capture-", ignore_cleanup_errors=True
    ) as scratch:
        mcp_config = Path(scratch) / "mcp.json"
        mcp_config.write_text('{"mcpServers": {}}', encoding="utf-8")
        argv = _resolve_argv(source, mcp_config_path=mcp_config, scenario=scenario)
        workdir: Path | None = None
        if source in WORKDIR_SOURCES:
            workdir = _prepared_workdir(Path(scratch))
            # The sanitiser rewrites the registered working directory to
            # ``<WORKDIR>``; any form of it left over (the CLI's project-name
            # form of the path, say) refuses the capture instead of being
            # recorded.
            forbid_literals = {
                **forbid_literals,
                "capture-workdir": str(workdir),
                "capture-workdir-resolved": str(workdir.resolve()),
                "capture-workdir-project-name": _PROJECT_NAME_UNSAFE.sub(
                    "-", str(workdir.resolve())
                ),
            }
        run_dir = workdir if workdir is not None else Path.cwd()
        workdirs = tuple(dict.fromkeys((str(run_dir), str(run_dir.resolve()))))
        with _prepared_environment(source, scenario, Path(scratch)) as env:
            return _capture_provider_with_argv(
                source,
                scenario,
                argv=argv,
                env=env,
                cwd=workdir,
                workdirs=workdirs,
                recorded_argv=recorded_argv,
                stdin_text=stdin_text,
                version=version,
                out=out,
                notes=notes,
                forbid_literals=forbid_literals,
                index=index,
            )


def _capture_provider_with_argv(
    source: str,
    scenario: str,
    *,
    argv: Sequence[str],
    env: dict[str, str],
    cwd: Path | None = None,
    workdirs: Sequence[str] = (),
    recorded_argv: Sequence[str],
    stdin_text: str | None,
    version: str,
    out: Path,
    notes: str,
    forbid_literals: Mapping[str, str],
    index: _Index,
) -> _OkRun | None:
    try:
        exit_code, stdout, stderr = _run_cli(argv, env=env, stdin_text=stdin_text, cwd=cwd)
    except (OSError, subprocess.SubprocessError) as exc:
        index.skipped(source, scenario, f"the CLI could not run: {exc}")
        return None

    if scenario == "ok":
        if exit_code != 0:
            reason = _failed_ok_reason(
                source, exit_code, stdout, stderr, forbid_literals=forbid_literals
            )
            index.skipped(source, "ok", reason)
            return None
        lines = stdout.splitlines()
        kept, truncated = _size_capped(lines)
        _write_provider_capture(
            out,
            source,
            "ok",
            tool_version=version,
            argv=recorded_argv,
            exit_code=exit_code,
            stdout="\n".join(kept) + ("\n" if kept else ""),
            stderr=stderr,
            truncated=truncated,
            kept_lines=len(kept) if truncated else None,
            notes=notes,
            forbid_literals=forbid_literals,
            workdirs=workdirs,
        )
        index.captured(source, "ok")
        return _OkRun(
            stdout="\n".join(kept),
            version=version,
            argv=tuple(recorded_argv),
            notes=notes,
            workdirs=tuple(workdirs),
        )
    if scenario == "error_exit0":
        provocation = " ".join(MODEL_FLAG_BY_SOURCE[source])
        binary = CAPTURE_INVOCATIONS[source][0]
        if exit_code == 0 and _has_error_event(stdout):
            _write_provider_capture(
                out,
                source,
                scenario,
                tool_version=version,
                argv=recorded_argv,
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                truncated=False,
                kept_lines=None,
                notes=_join_notes(notes, f"error_exit0 provocation: {provocation}"),
                forbid_literals=forbid_literals,
                workdirs=workdirs,
            )
            index.captured(source, scenario)
        elif exit_code == 0:
            index.skipped(
                source,
                scenario,
                f"{binary} exits 0 on {provocation}; no error event at exit 0 recorded",
            )
        else:
            index.skipped(
                source,
                scenario,
                f"{binary} exits {exit_code} on {provocation}; no exit-0 failure observed",
            )
        return None

    lines = stdout.splitlines()
    kept, truncated = _size_capped(lines)
    _write_provider_capture(
        out,
        source,
        scenario,
        tool_version=version,
        argv=recorded_argv,
        exit_code=exit_code,
        stdout="\n".join(kept) + ("\n" if kept else ""),
        stderr=stderr,
        truncated=truncated,
        kept_lines=len(kept) if truncated else None,
        notes=notes,
        forbid_literals=forbid_literals,
        workdirs=workdirs,
    )
    index.captured(source, scenario)
    return None


def _capture_truncated(
    source: str,
    ok_run: _OkRun,
    *,
    out: Path,
    forbid_literals: Mapping[str, str],
    index: _Index,
) -> None:
    """Write ``truncated``: the ok run's stream cut before its last line.

    A stream cut from a run that was working is what a parser meets when a CLI
    dies mid-run. Cutting the captured ok stream guarantees that, where a second
    live run could fail for its own reasons or finish before the cut (the first
    live run's Claude Code stream had three lines and ended on its own).
    """
    lines = [line for line in ok_run.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        index.skipped(source, "truncated", "the ok stream has fewer than two lines; nothing to cut")
        return
    kept = lines[: min(TRUNCATE_LINES, len(lines) - 1)]
    _write_provider_capture(
        out,
        source,
        "truncated",
        tool_version=ok_run.version,
        argv=ok_run.argv,
        exit_code=None,
        stdout="\n".join(kept) + "\n",
        stderr="",
        truncated=True,
        kept_lines=len(kept),
        notes=_join_notes(
            ok_run.notes,
            f"cut by the capture from the ok run's stream: the first {len(kept)} "
            f"of {len(lines)} lines",
        ),
        forbid_literals=forbid_literals,
        workdirs=ok_run.workdirs,
    )
    index.captured(source, "truncated")


def _capture_source(
    source: str,
    selected: Sequence[str],
    *,
    out: Path,
    pin: str,
    allow_version_drift: bool,
    forbid_literals: Mapping[str, str],
    index: _Index,
) -> None:
    """Run the selected scenarios of one provider, ``ok`` first.

    When ``ok`` is selected and not captured, every setup-dependent scenario is
    skipped without starting the CLI. When ``ok`` is not selected, the other
    scenarios still run (an operator may re-run one), and each capture's
    ``notes`` says its setup was not verified in this run; ``truncated`` is
    skipped, because it is cut from the ok stream.
    """
    scenarios = [scenario for scenario in PROVIDER_SCENARIOS if scenario in selected]
    ok_selected = "ok" in scenarios
    notes = "" if ok_selected else "setup unverified: the ok scenario was not part of this run"
    ok_run: _OkRun | None = None
    for scenario in scenarios:
        if scenario in SETUP_DEPENDENT_SCENARIOS and ok_selected and ok_run is None:
            ok_row = index.row(source, "ok") or {}
            index.skipped(
                source,
                scenario,
                f"skipped: the ok run was not captured ({ok_row.get('reason', 'no reason')}), "
                "so the CLI's setup is not shown to work and this capture would record "
                "the setup failure; fix the setup and re-run with ok",
            )
            continue
        if scenario == "truncated":
            if ok_run is None:
                index.skipped(
                    source,
                    scenario,
                    "truncated is cut from the ok run's stream; select ok as well",
                )
            else:
                try:
                    _capture_truncated(
                        source, ok_run, out=out, forbid_literals=forbid_literals, index=index
                    )
                except (SanitisationError, CaptureWriteError) as exc:
                    index.refuse(source, scenario, str(exc))
            continue
        try:
            result = _capture_provider(
                source,
                scenario,
                out=out,
                pin=pin,
                notes=notes,
                allow_version_drift=allow_version_drift,
                forbid_literals=forbid_literals,
                index=index,
            )
        except (SanitisationError, CaptureWriteError) as exc:
            # Nothing of this capture was written; the scenarios after it still run.
            index.refuse(source, scenario, str(exc))
            result = None
        if scenario == "ok":
            ok_run = result


def _make_client(token: str) -> httpx.Client:
    return httpx.Client(
        base_url=GITHUB_API_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        timeout=30.0,
    )


def _review_body(scenario: str, *, commit_id: str) -> dict[str, Any]:
    event, shape = _GITHUB_REVIEWS[scenario]
    comments: list[dict[str, Any]] = []
    anchorable = {"path": "capture.txt", "line": 1, "body": "capture comment"}
    unanchorable = {"path": "capture.txt", "line": 500, "body": "outside the diff"}
    if shape == "anchorable":
        comments = [anchorable]
    elif shape == "unanchorable":
        comments = [unanchorable]
    else:
        comments = [anchorable, unanchorable]
    return {"commit_id": commit_id, "event": event, "body": "capture review", "comments": comments}


def _cleanup(client: httpx.Client, repo: str, *, pull: int | None, branch: str | None) -> None:
    """Close this run's pull request and delete its branch; ``branch`` is None when none was made."""
    if pull is not None:
        with contextlib.suppress(httpx.HTTPError):
            client.patch(f"/repos/{repo}/pulls/{pull}", json={"state": "closed"})
    if branch is not None:
        with contextlib.suppress(httpx.HTTPError):
            client.delete(f"/repos/{repo}/git/refs/heads/{branch}")


def _capture_branch_name() -> str:
    """Return a branch name unique to this run, so runs never share (or delete) a branch."""
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    return f"mergecraft-capture-{stamp}-{secrets.token_hex(4)}"


def _write_github_capture(
    out: Path,
    scenario: str,
    *,
    version: str,
    response: httpx.Response,
    notes: str,
    forbid_literals: Mapping[str, str],
) -> None:
    raw_headers = {
        name.lower(): value
        for name, value in response.headers.items()
        if name.lower() in ALLOWED_HEADERS
    }
    body = sanitise_capture(response.json(), forbid_literals=forbid_literals)
    manifest = {
        "schema": 1,
        "source": GITHUB_SOURCE,
        "scenario": scenario,
        "tool": GITHUB_SOURCE,
        "tool_version": version,
        "captured_on": _today(),
        "command": ["POST", "/repos/acme/demo/pulls/<n>/reviews"],
        "exit_code": None,
        "http_status": response.status_code,
        "headers": raw_headers,
        "sanitisation": list(body.rules),
        "truncated_by_capture": False,
        "notes": notes,
    }
    directory = out / GITHUB_SOURCE / scenario
    manifest_text = json.dumps(manifest, indent=2) + "\n"
    _write_capture(
        directory,
        {"response.json": body.content, "manifest.json": manifest_text},
        forbid_literals=forbid_literals,
    )


def _record_github_capture(
    out: Path,
    scenario: str,
    *,
    response: httpx.Response,
    notes: str,
    forbid_literals: Mapping[str, str],
    index: _Index,
) -> None:
    """Write one GitHub capture; a refusal is recorded and the next scenario still runs.

    A refusal happens before any file of the capture is written (the sanitiser
    and the literal check run first), so the scenarios after it are unaffected.
    The run still fails: ``_Index.refused`` turns its exit code to 2.
    """
    try:
        _write_github_capture(
            out,
            scenario,
            version="2022-11-28",
            response=response,
            notes=notes,
            forbid_literals=forbid_literals,
        )
    except (SanitisationError, CaptureWriteError) as exc:
        index.refuse(GITHUB_SOURCE, scenario, str(exc))
        return
    except ValueError:
        index.skipped(GITHUB_SOURCE, scenario, "the response body is not JSON")
        return
    index.captured(GITHUB_SOURCE, scenario)


def _capture_github(
    repo: str,
    scenarios: Sequence[str],
    *,
    out: Path,
    allow_secondary_limit_probe: bool,
    forbid_literals: Mapping[str, str],
    index: _Index,
    notes: str,
) -> None:
    token = os.environ.get("GH_TOKEN")
    if not token:
        raise CaptureError("GH_TOKEN is not set; the GitHub captures need it")
    branch = _capture_branch_name()
    created_branch: str | None = None
    pull: int | None = None
    with _make_client(token) as client:
        try:
            info = client.get(f"/repos/{repo}").json()
            default_branch = (
                info.get("default_branch", "main") if isinstance(info, dict) else "main"
            )
            ref = client.get(f"/repos/{repo}/git/ref/heads/{default_branch}").json()
            base_sha = (ref.get("object") or {}).get("sha") if isinstance(ref, dict) else None
            ref_response = client.post(
                f"/repos/{repo}/git/refs",
                json={"ref": f"refs/heads/{branch}", "sha": base_sha or "0" * 40},
            )
            if ref_response.status_code != 201:
                raise CaptureError(
                    f"creating the capture branch {branch} failed "
                    f"with HTTP {ref_response.status_code}"
                )
            created_branch = branch
            first_commit, blob_sha = _commit_capture_file(
                client, repo, branch=branch, content="capture one\n", sha=None
            )
            created = client.post(
                f"/repos/{repo}/pulls",
                json={
                    "title": "mergecraft capture",
                    "head": branch,
                    "base": default_branch,
                    "body": "temporary capture pull request",
                },
            ).json()
            pull = _pull_number(created)
            head = (created.get("head") or {}) if isinstance(created, dict) else {}
            pr_head = head.get("sha") or first_commit or base_sha or "0" * 40
            for scenario in scenarios:
                if pull is None:
                    index.skipped(
                        GITHUB_SOURCE, scenario, "the scratch pull request was not created"
                    )
                    continue
                if scenario == "secondary_rate_limit_403":
                    if not allow_secondary_limit_probe:
                        index.skipped(
                            GITHUB_SOURCE,
                            scenario,
                            "needs --allow-secondary-limit-probe (sequential comment posts)",
                        )
                        continue
                    response = _probe_secondary_limit(client, repo, pull)
                    if response is None or response.status_code != 403:
                        index.skipped(
                            GITHUB_SOURCE, scenario, "no 403 after at most 100 comment posts"
                        )
                        continue
                    _record_github_capture(
                        out,
                        scenario,
                        response=response,
                        notes=notes,
                        forbid_literals=forbid_literals,
                        index=index,
                    )
                    continue
                stale_head: str | None = None
                if scenario == "review_stale_commit":
                    # The PR moves on; the review below still names the first commit.
                    # The second write updates capture.txt, so it carries the blob sha.
                    try:
                        stale_head, blob_sha = _commit_capture_file(
                            client, repo, branch=branch, content="capture two\n", sha=blob_sha
                        )
                    except CaptureError as exc:
                        index.skipped(GITHUB_SOURCE, scenario, str(exc))
                        continue
                    commit_id = pr_head
                elif scenario == "review_422_commit_not_in_pr":
                    commit_id = "0" * 40
                else:
                    commit_id = pr_head
                response = client.post(
                    f"/repos/{repo}/pulls/{pull}/reviews",
                    json=_review_body(scenario, commit_id=commit_id),
                )
                if stale_head is not None:
                    # Later scenarios review the head the pull request now has.
                    pr_head = stale_head
                if not _matches_expected_status(scenario, response.status_code):
                    index.skipped(
                        GITHUB_SOURCE,
                        scenario,
                        f"expected {_expected_status_text(scenario)}, got {response.status_code}",
                    )
                    continue
                _record_github_capture(
                    out,
                    scenario,
                    response=response,
                    notes=notes,
                    forbid_literals=forbid_literals,
                    index=index,
                )
        finally:
            _cleanup(client, repo, pull=pull, branch=created_branch)


def _pull_number(created: Any) -> int | None:
    if not isinstance(created, dict):
        return None
    number = created.get("number")
    return int(number) if isinstance(number, int) else None


def _commit_capture_file(
    client: httpx.Client, repo: str, *, branch: str, content: str, sha: str | None
) -> tuple[str | None, str | None]:
    """Write ``capture.txt`` on ``branch``; return the new (commit sha, blob sha).

    ``sha`` is the current blob sha: GitHub refuses to update an existing file
    without it, and refuses a create that carries one. A refusal raises.
    """
    body: dict[str, Any] = {
        "message": "mergecraft capture",
        "content": _b64(content),
        "branch": branch,
    }
    if sha is not None:
        body["sha"] = sha
    response = client.put(f"/repos/{repo}/contents/capture.txt", json=body)
    if response.status_code not in {200, 201}:
        raise CaptureError(f"writing capture.txt failed with HTTP {response.status_code}")
    payload = response.json()
    if not isinstance(payload, dict):
        return None, None
    commit = payload.get("commit") or {}
    blob = payload.get("content") or {}
    commit_sha = commit.get("sha") if isinstance(commit, dict) else None
    blob_sha = blob.get("sha") if isinstance(blob, dict) else None
    return (str(commit_sha) if commit_sha else None, str(blob_sha) if blob_sha else None)


def _probe_secondary_limit(client: httpx.Client, repo: str, pull: int) -> httpx.Response | None:
    response: httpx.Response | None = None
    for index in range(100):
        response = client.post(
            f"/repos/{repo}/issues/{pull}/comments",
            json={"body": f"capture probe {index}"},
        )
        if response.status_code == 403:
            return response
    return response


#: The statuses each review scenario records. A created review is answered with
#: 200 (the first live run) or 201; a review that names an earlier commit of the
#: pull request is accepted like any other (the first live run got 200, not 422).
#: The manifest records the status GitHub actually sent.
_ACCEPTED: Final[frozenset[int]] = frozenset({200, 201})
_EXPECTED_REVIEW_STATUS: Final[dict[str, frozenset[int]]] = {
    "review_created": _ACCEPTED,
    "review_422_unanchorable": frozenset({422}),
    "review_422_mixed": frozenset({422}),
    "review_422_approve_own_pr": frozenset({422}),
    "review_stale_commit": _ACCEPTED,
    "review_422_commit_not_in_pr": frozenset({422}),
}


def _matches_expected_status(scenario: str, status: int) -> bool:
    """Return True when ``status`` is one ``scenario`` records."""
    if scenario == "review_422_object_form":
        return True  # D7: whatever status GitHub sends for this probe is recorded.
    if scenario == "server_error_5xx":
        return status >= 500
    expected = _EXPECTED_REVIEW_STATUS.get(scenario)
    return expected is not None and status in expected


def _expected_status_text(scenario: str) -> str:
    if scenario == "review_422_object_form":
        return "any status (recorded as sent)"
    if scenario == "server_error_5xx":
        return "a 5xx status"
    expected = sorted(_EXPECTED_REVIEW_STATUS.get(scenario, frozenset()))
    return " or ".join(str(status) for status in expected) or "no status"


def _b64(text: str) -> str:
    import base64

    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _complete_index(index: _Index) -> None:
    """Give every (source, scenario) a row; unselected ones say not selected (D6)."""
    for source in PROVIDER_SOURCES:
        for scenario in PROVIDER_SCENARIOS:
            if index.row(source, scenario) is None:
                index.not_selected(source, scenario)
    for scenario in GITHUB_SCENARIOS:
        if index.row(GITHUB_SOURCE, scenario) is None:
            index.not_selected(GITHUB_SOURCE, scenario)


def _parse_list(value: str | None, *, everything: Sequence[str]) -> list[str]:
    if not value or value == "all":
        return list(everything)
    if value == NO_PROVIDERS:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def _private_literals(github_repo: str | None, extra: Sequence[str]) -> dict[str, str]:
    """Collect the run's private values by label; print a skip notice by label only.

    Registered before any request: the GitHub token, every provider key, the
    scratch repository's owner and name, a non-default API host, the local user
    name, home directory and host name, and each ``--forbid-literal`` value.
    """
    candidates: list[tuple[str, str]] = [("github-token", os.environ.get("GH_TOKEN", ""))]
    for source, env_name in KEY_ENV_BY_SOURCE.items():
        candidates.append((f"{source}-key", os.environ.get(env_name, "")))
        rate_env = f"CAPTURE_RATE_LIMITED_KEY_{source.upper().replace('-', '_')}"
        candidates.append((f"{source}-rate-limited-key", os.environ.get(rate_env, "")))
    candidates += _codex_sign_in_literals()
    if github_repo:
        owner, _, name = github_repo.partition("/")
        candidates += [("repository-owner", owner), ("repository-name", name)]
    api_host = urllib.parse.urlsplit(GITHUB_API_URL).hostname or ""
    if api_host != "api.github.com":
        candidates.append(("api-host", api_host))
    with contextlib.suppress(Exception):
        candidates.append(("user-name", getpass.getuser()))
    candidates.append(("home-directory", str(Path.home())))
    candidates.append(("host-name", socket.gethostname()))
    candidates += [
        (f"forbidden-literal-{index}", value) for index, value in enumerate(extra, start=1)
    ]
    literals: dict[str, str] = {}
    for label, value in candidates:
        if not value:
            continue
        if value.casefold() in FORMAT_WORDS:
            print(
                f"not registering {label}: it is a word of the captured formats; "
                "check the written files for it by eye",
                file=sys.stderr,
            )
            continue
        if len(value) < MIN_PRIVATE_LITERAL_LENGTH:
            print(
                f"not registering {label}: shorter than {MIN_PRIVATE_LITERAL_LENGTH} characters",
                file=sys.stderr,
            )
            continue
        literals[label] = value
    return literals


def _print_dry_run(providers: Sequence[str], github_repo: str | None) -> None:
    for source in providers:
        stdin_note = f" stdin={PROMPT_PLACEHOLDER}" if source in STDIN_SOURCES else ""
        home = ISOLATED_HOME_ENV.get(source)
        isolated_note = f"{home}=<temporary> " if home else ""
        for scenario in PROVIDER_SCENARIOS:
            if scenario == "truncated":
                print(f"{source}/{scenario}: cut from the {source}/ok stream")
                continue
            command = " ".join(_capture_argv(source, scenario))
            print(f"{source}/{scenario}: {isolated_note}{command}{stdin_note}")
    if github_repo:
        for scenario in GITHUB_SCENARIOS:
            print(f"{GITHUB_SOURCE}/{scenario}: POST /repos/{github_repo}/pulls/<n>/reviews")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the captures selected on the command line; return a process exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--providers",
        default="all",
        help="comma-separated provider sources, 'all', or 'none' to run the GitHub scenarios alone",
    )
    parser.add_argument("--scenarios", default="all")
    parser.add_argument("--github-repo")
    parser.add_argument("--allow-secondary-limit-probe", action="store_true")
    parser.add_argument("--allow-version-drift", action="store_true")
    parser.add_argument("--forbid-literal", action="append", default=[])
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    providers = _parse_list(args.providers, everything=PROVIDER_SOURCES)
    unknown = [source for source in providers if source not in CAPTURE_INVOCATIONS]
    if unknown:
        print(f"unknown provider: {', '.join(unknown)}", file=sys.stderr)
        return 2
    if args.github_repo and args.github_repo.lower() == "alexhawat/mergecraft":
        print("refusing to capture against the mergeCraft repository", file=sys.stderr)
        return 2
    if args.dry_run:
        _print_dry_run(providers, args.github_repo)
        return 0

    out = Path(args.out)
    try:
        earlier = _read_earlier_index(out)
    except CaptureError as exc:
        print(f"capture refused: {exc}", file=sys.stderr)
        return 2
    try:
        forbid_literals = _private_literals(args.github_repo, args.forbid_literal)
    except CaptureError as exc:
        print(f"capture refused: {exc}", file=sys.stderr)
        return 2
    index = _Index()
    code = 2
    try:
        code = _run_captures(args, providers, out=out, forbid_literals=forbid_literals, index=index)
    finally:
        # A run that refuses part-way still explains itself: the index names every
        # (source, scenario) of the corpus, captured, attempted or not (D2, D6,
        # W5.1), and keeps the earlier rows it did not attempt. Its reasons are
        # checked like every other file the run writes.
        _complete_index(index)
        if not _write_index(out, index, forbid_literals, earlier):
            code = 2
    return code


def _run_captures(
    args: argparse.Namespace,
    providers: Sequence[str],
    *,
    out: Path,
    forbid_literals: Mapping[str, str],
    index: _Index,
) -> int:
    """Run the selected captures; return 2 when the run is refused."""
    try:
        pins = _pins()
        for source in providers:
            pin = pins.get(PACKAGE_BY_SOURCE[source], "")
            selected = _parse_list(args.scenarios, everything=PROVIDER_SCENARIOS)
            scenarios = [scenario for scenario in selected if scenario in PROVIDER_SCENARIOS]
            if not pin:
                for scenario in PROVIDER_SCENARIOS:
                    index.skipped(
                        source, scenario, "no version pin in docker/agent-clis/package.json"
                    )
                continue
            _capture_source(
                source,
                scenarios,
                out=out,
                pin=pin,
                allow_version_drift=args.allow_version_drift,
                forbid_literals=forbid_literals,
                index=index,
            )
            for scenario in PROVIDER_SCENARIOS:
                if index.row(source, scenario) is None:
                    index.not_selected(source, scenario)
        if args.github_repo:
            selected = _parse_list(args.scenarios, everything=GITHUB_SCENARIOS)
            scenarios = [scenario for scenario in selected if scenario in GITHUB_SCENARIOS]
            _capture_github(
                args.github_repo,
                scenarios,
                out=out,
                allow_secondary_limit_probe=args.allow_secondary_limit_probe,
                forbid_literals=forbid_literals,
                index=index,
                notes="",
            )
            for scenario in GITHUB_SCENARIOS:
                if index.row(GITHUB_SOURCE, scenario) is None:
                    index.not_selected(GITHUB_SOURCE, scenario)
    except (CaptureError, SanitisationError, httpx.HTTPError) as exc:
        print(f"capture refused: {exc}", file=sys.stderr)
        return 2
    return 2 if index.refused else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
