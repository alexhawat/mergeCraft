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

Environment
-----------
``ANTHROPIC_API_KEY``, ``OPENAI_API_KEY``, ``GEMINI_API_KEY`` and
``OPENCODE_ZEN_API_KEY`` authenticate the provider CLIs (unchanged: the CLIs
read them). ``CAPTURE_RATE_LIMITED_KEY_<PROVIDER>`` is optional and supplies a
key that is already rate-limited. ``GH_TOKEN`` authenticates the GitHub calls
against the operator's scratch repository.

What it writes
--------------
``<out>/<source>/<scenario>/`` with ``manifest.json`` and either
``stream.ndjson`` + ``stderr.txt`` (provider) or ``response.json`` (GitHub),
plus ``<out>/index.json`` naming every (source, scenario) as ``captured`` or
``not_captured`` with a reason. Version pins come from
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
``alexhawat/mergeCraft``, and never writes outside ``--out``. It is an
operator tool run by hand outside CI, so ``CAPTURE_INVOCATIONS`` carries the
non-CI argv: the CI-only ``-y`` and ``--dangerously-skip-permissions`` flags are
not part of a capture.

Module: scripts.capture_external_shapes
Depends: argparse, getpass, json, os, re, shutil, signal, socket, subprocess, urllib.parse,
    httpx, mergecraft.agents

Exports:
    CAPTURE_INVOCATIONS — the argv each CLI is captured with (D5).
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
import signal
import socket
import subprocess
import sys
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import httpx

from mergecraft.agents import gemini
from mergecraft.agents.claude import CLAUDE_DISALLOWED_TOOLS, build_agents_json

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
# E402: ``capture_sanitiser`` is a sibling script, not an installed module, so it
# is importable only after the ``sys.path`` insert above.
from capture_sanitiser import (  # noqa: E402
    CaptureState,
    SanitisationError,
    check_literals,
    sanitise_capture,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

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
    "opencode": "OPENCODE_ZEN_API_KEY",
}

PROVIDER_SCENARIOS: Final[tuple[str, ...]] = (
    "ok",
    "auth_error",
    "rate_limit",
    "error_exit0",
    "truncated",
)

GITHUB_SOURCE: Final[str] = "github-rest"
GITHUB_SCENARIOS: Final[tuple[str, ...]] = (
    "review_created",
    "review_422_unanchorable",
    "review_422_mixed",
    "review_422_approve_own_pr",
    "review_stale_commit",
    "review_422_commit_not_in_pr",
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

_SEMVER = re.compile(r"\d+\.\d+\.\d+")
_ERROR_MARKERS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r'"type"\s*:\s*"error"'),
    re.compile(r'"is_error"\s*:\s*true'),
    re.compile(r'"status"\s*:\s*"error"'),
)


class CaptureError(RuntimeError):
    """The capture cannot proceed; the operator must fix the environment."""


@dataclass(slots=True)
class _Index:
    entries: list[dict[str, Any]] = field(default_factory=list)

    def captured(self, source: str, scenario: str) -> None:
        self.entries.append({"source": source, "scenario": scenario, "status": "captured"})

    def skipped(self, source: str, scenario: str, reason: str) -> None:
        self.entries.append(
            {
                "source": source,
                "scenario": scenario,
                "status": "not_captured",
                "reason": reason,
            }
        )


def _pins() -> dict[str, str]:
    data = json.loads(PINS_FILE.read_text(encoding="utf-8"))
    dependencies = data.get("dependencies") or {}
    return {name: str(version) for name, version in dependencies.items()}


def _binary_version(binary: str) -> str:
    path = shutil.which(binary)
    if path is None:
        raise CaptureError(f"{binary} is not on PATH; run inside the Action image")
    completed = subprocess.run(
        [path, "--version"], capture_output=True, text=True, check=False, timeout=60
    )
    match = _SEMVER.search(completed.stdout or completed.stderr)
    if match is None:
        raise CaptureError(f"{binary} --version printed no version: {completed.stdout!r}")
    return match.group()


def _resolve_argv(source: str, *, mcp_config_path: Path) -> list[str]:
    argv: list[str] = []
    for token in CAPTURE_INVOCATIONS[source]:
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


def _capture_argv(source: str) -> list[str]:
    """Return the argv as it is recorded in a manifest (placeholders kept)."""
    return list(CAPTURE_INVOCATIONS[source])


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


def _write_index(out: Path, index: _Index, forbid_literals: Mapping[str, str]) -> bool:
    """Write ``index.json``; return ``False`` when a reason had to be withheld.

    Each reason (exception text, ``--version`` output) is checked for the
    registered values. A reason that holds one is replaced by a notice naming
    the value's label, and the run fails.
    """
    clean = True
    entries: list[dict[str, Any]] = []
    for entry in index.entries:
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
) -> None:
    # One state for both files: a run identifier in the stream and in stderr
    # gets the same placeholder, and the counts cover the whole capture.
    state = CaptureState()
    stream = sanitise_capture(stdout, forbid_literals=forbid_literals, state=state)
    errors = sanitise_capture(stderr, forbid_literals=forbid_literals, state=state)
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
    check_literals(manifest_text, forbid_literals=forbid_literals)
    _write(directory / "stream.ndjson", stream.content, forbid_literals=forbid_literals)
    _write(directory / "stderr.txt", errors.content, forbid_literals=forbid_literals)
    _write(directory / "manifest.json", manifest_text, forbid_literals=forbid_literals)


def _today() -> str:
    return datetime.now(tz=UTC).date().isoformat()


def _run_cli(
    argv: Sequence[str],
    *,
    env: dict[str, str],
    stdin_text: str | None,
) -> tuple[int, str, str]:
    completed = subprocess.run(
        list(argv),
        input=stdin_text,
        capture_output=True,
        text=True,
        env=env,
        timeout=CLI_TIMEOUT_SECONDS,
        check=False,
    )
    return completed.returncode, completed.stdout, completed.stderr


def _run_truncated(
    argv: Sequence[str],
    *,
    env: dict[str, str],
    stdin_text: str | None,
) -> tuple[list[str], str, int]:
    process = subprocess.Popen(
        list(argv),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        start_new_session=True,
    )
    lines: list[str] = []
    try:
        if stdin_text is not None and process.stdin is not None:
            process.stdin.write(stdin_text)
            process.stdin.close()
        stdout = process.stdout
        if stdout is None:
            return [], "", -1
        for _ in range(TRUNCATE_LINES):
            line = stdout.readline()
            if not line:
                break
            lines.append(line.rstrip("\n"))
    finally:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=30)
    stderr = process.stderr.read() if process.stderr is not None else ""
    return lines, stderr, int(process.returncode or 0)


def _has_error_event(stdout: str) -> bool:
    return any(pattern.search(stdout) for pattern in _ERROR_MARKERS)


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
) -> None:
    binary = CAPTURE_INVOCATIONS[source][0]
    try:
        version = _binary_version(binary)
    except CaptureError as exc:
        index.skipped(source, scenario, str(exc))
        return
    if version != pin:
        message = f"{binary} {version} differs from the pin {pin}"
        if not allow_version_drift:
            index.skipped(source, scenario, message + "; re-run with --allow-version-drift")
            raise CaptureError(message)
        notes = (notes + "; " if notes else "") + f"version drift: {message}"

    if scenario == "rate_limit":
        rate_key = f"CAPTURE_RATE_LIMITED_KEY_{source.upper().replace('-', '_')}"
        if not os.environ.get(rate_key):
            index.skipped(source, scenario, f"no {rate_key}; never burst requests to provoke it")
            return

    env = dict(os.environ)
    if scenario == "auth_error":
        env[KEY_ENV_BY_SOURCE[source]] = "invalid-capture-key"
    elif scenario == "rate_limit":
        rate_key = f"CAPTURE_RATE_LIMITED_KEY_{source.upper().replace('-', '_')}"
        env[KEY_ENV_BY_SOURCE[source]] = os.environ[rate_key]

    recorded_argv = _capture_argv(source)
    stdin_text: str | None = None
    if source in STDIN_SOURCES:
        stdin_text = f"{SYSTEM_PROMPT}\n\n{CAPTURE_PROMPT}"
    with tempfile.TemporaryDirectory(prefix="mergecraft-capture-") as scratch:
        mcp_config = Path(scratch) / "mcp.json"
        mcp_config.write_text('{"mcpServers": {}}', encoding="utf-8")
        argv = _resolve_argv(source, mcp_config_path=mcp_config)
        _capture_provider_with_argv(
            source,
            scenario,
            argv=argv,
            env=env,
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
    recorded_argv: Sequence[str],
    stdin_text: str | None,
    version: str,
    out: Path,
    notes: str,
    forbid_literals: Mapping[str, str],
    index: _Index,
) -> None:
    try:
        if scenario == "truncated":
            lines, stderr, exit_code = _run_truncated(argv, env=env, stdin_text=stdin_text)
            _write_provider_capture(
                out,
                source,
                scenario,
                tool_version=version,
                argv=recorded_argv,
                exit_code=exit_code,
                stdout="\n".join(lines) + ("\n" if lines else ""),
                stderr=stderr,
                truncated=True,
                kept_lines=len(lines),
                notes=notes,
                forbid_literals=forbid_literals,
            )
            index.captured(source, scenario)
            return
        exit_code, stdout, stderr = _run_cli(argv, env=env, stdin_text=stdin_text)
    except (OSError, subprocess.SubprocessError) as exc:
        index.skipped(source, scenario, f"the CLI could not run: {exc}")
        return

    if scenario == "ok":
        if exit_code != 0:
            index.skipped(source, "ok", f"the ok run exited {exit_code}")
            return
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
        )
        index.captured(source, "ok")
        if exit_code == 0 and _has_error_event(stdout):
            _write_provider_capture(
                out,
                source,
                "error_exit0",
                tool_version=version,
                argv=recorded_argv,
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                truncated=False,
                kept_lines=None,
                notes=(notes + "; " if notes else "") + "derived from the ok run",
                forbid_literals=forbid_literals,
            )
            index.captured(source, "error_exit0")
        elif not any(
            entry["source"] == source and entry["scenario"] == "error_exit0"
            for entry in index.entries
        ):
            index.skipped(
                source,
                "error_exit0",
                "the ok run carried no error event with exit 0",
            )
        return
    if scenario == "error_exit0":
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
                notes=notes,
                forbid_literals=forbid_literals,
            )
            index.captured(source, scenario)
        else:
            index.skipped(source, scenario, "no error event with exit 0 in this run")
        return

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
    )
    index.captured(source, scenario)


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
    check_literals(manifest_text, forbid_literals=forbid_literals)
    _write(directory / "response.json", body.content, forbid_literals=forbid_literals)
    _write(directory / "manifest.json", manifest_text, forbid_literals=forbid_literals)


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
                    _write_github_capture(
                        out,
                        scenario,
                        version="2022-11-28",
                        response=response,
                        notes=notes,
                        forbid_literals=forbid_literals,
                    )
                    index.captured(GITHUB_SOURCE, scenario)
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
                        f"expected {_expected_status_text(scenario)}, "
                        f"got {response.status_code}",
                    )
                    continue
                _write_github_capture(
                    out,
                    scenario,
                    version="2022-11-28",
                    response=response,
                    notes=notes,
                    forbid_literals=forbid_literals,
                )
                index.captured(GITHUB_SOURCE, scenario)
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
    if scenario == "server_error_5xx":
        return status >= 500
    expected = _EXPECTED_REVIEW_STATUS.get(scenario)
    return expected is not None and status in expected


def _expected_status_text(scenario: str) -> str:
    if scenario == "server_error_5xx":
        return "a 5xx status"
    expected = sorted(_EXPECTED_REVIEW_STATUS.get(scenario, frozenset()))
    return " or ".join(str(status) for status in expected) or "no status"


def _b64(text: str) -> str:
    import base64

    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _parse_list(value: str | None, *, everything: Sequence[str]) -> list[str]:
    if not value or value == "all":
        return list(everything)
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
        command = " ".join(CAPTURE_INVOCATIONS[source])
        for scenario in PROVIDER_SCENARIOS:
            print(f"{source}/{scenario}: {command}{stdin_note}")
    if github_repo:
        for scenario in GITHUB_SCENARIOS:
            print(f"{GITHUB_SOURCE}/{scenario}: POST /repos/{github_repo}/pulls/<n>/reviews")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the captures selected on the command line; return a process exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--providers", default="all")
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
    forbid_literals = _private_literals(args.github_repo, args.forbid_literal)
    index = _Index()
    code = 2
    try:
        code = _run_captures(args, providers, out=out, forbid_literals=forbid_literals, index=index)
    finally:
        # A run that refuses part-way still explains itself: the index names every
        # (source, scenario) it attempted, captured or not (D2, W5.1). Its reasons
        # are checked like every other file the run writes.
        if not _write_index(out, index, forbid_literals):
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
            notes = ""
            for scenario in scenarios:
                _capture_provider(
                    source,
                    scenario,
                    out=out,
                    pin=pin,
                    notes=notes,
                    allow_version_drift=args.allow_version_drift,
                    forbid_literals=forbid_literals,
                    index=index,
                )
            captured = {entry["scenario"] for entry in index.entries if entry["source"] == source}
            for scenario in PROVIDER_SCENARIOS:
                if scenario not in scenarios and scenario not in captured:
                    index.skipped(source, scenario, "not selected for this run")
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
                if scenario not in {entry["scenario"] for entry in index.entries}:
                    index.skipped(GITHUB_SOURCE, scenario, "not selected for this run")
    except (CaptureError, SanitisationError, httpx.HTTPError) as exc:
        print(f"capture refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
