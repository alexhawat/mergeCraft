"""The GitHub client: ``gh api`` with a fixed argv and no credential of its own.

Everything the editor reads from or writes to GitHub goes through this module
(spec §8). ``gh`` authenticates; the editor never reads a token. ``api`` returns
``(status, payload)`` and reports a missing ``gh``, a timeout or an answer
without an HTTP status line as status ``0``.
"""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any, Protocol, runtime_checkable

#: Owner and repository names are the only caller text that reaches an API path.
_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_STATUS_PATTERN = re.compile(r"^HTTP/\S+\s+(\d{3})")
_TIMEOUT_SECONDS = 30


def check_owner_name(owner: str, name: str) -> None:
    """Refuse an owner or repository name that is not a plain path segment."""
    for part in (owner, name):
        if not isinstance(part, str) or not _NAME_PATTERN.fullmatch(part):
            msg = f"invalid GitHub owner or repository name: {part!r}"
            raise ValueError(msg)
        if part in {".", ".."}:
            msg = f"invalid GitHub owner or repository name: {part!r}"
            raise ValueError(msg)


def repo_path(owner: str, name: str, suffix: str = "") -> str:
    """Return a ``repos/{owner}/{name}`` path built from validated parts."""
    check_owner_name(owner, name)
    base = f"repos/{owner}/{name}"
    return f"{base}/{suffix}" if suffix else base


@runtime_checkable
class GitHubClient(Protocol):
    """What a route needs from GitHub, and what the tests replace."""

    def available(self) -> bool:
        """Return whether ``gh`` is installed and signed in."""

        ...

    def login(self) -> str | None:
        """Return the signed-in account name, or ``None``."""

        ...

    def api(
        self,
        method: str,
        path: str,
        *,
        fields: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        """Make one REST call and return ``(status, payload)``."""

        ...


class GhCliClient:
    """``GitHubClient`` backed by ``gh api``."""

    def available(self) -> bool:
        """Return whether ``gh`` answers an authenticated call."""
        status, _payload = self.api("GET", "user")
        return status == 200

    def login(self) -> str | None:
        """Return the account ``gh`` is signed in as, or ``None``."""
        status, payload = self.api("GET", "user")
        if status != 200 or not isinstance(payload, dict):
            return None
        login = payload.get("login")
        return str(login) if login else None

    def api(
        self,
        method: str,
        path: str,
        *,
        fields: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        """Run ``gh api`` with a list argv; JSON body, when any, on stdin."""
        del fields  # every write in this plan sends a JSON body
        argv = ["gh", "api", "--method", method.upper(), path, "--include"]
        stdin: str | None = None
        if body is not None:
            argv.extend(["--input", "-"])
            stdin = json.dumps(body)
        try:
            # A list argv, never a shell string (K-LOCAL 7).
            result = subprocess.run(
                argv,
                input=stdin,
                capture_output=True,
                text=True,
                timeout=_TIMEOUT_SECONDS,
                check=False,
            )
        except (FileNotFoundError, OSError):
            return 0, None
        except subprocess.TimeoutExpired:
            return 0, None
        return _parse_answer(result.stdout)


def _parse_answer(stdout: str) -> tuple[int, Any]:
    head, separator, body = stdout.partition("\r\n\r\n")
    if not separator:
        head, separator, body = stdout.partition("\n\n")
    match = _STATUS_PATTERN.match(head)
    if match is None:
        return 0, None
    payload: Any = None
    if separator and body.strip():
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            payload = None
    return int(match.group(1)), payload


def branch_head(client: GitHubClient, owner: str, name: str, branch: str) -> tuple[int, str | None]:
    """Return ``(status, commit_sha)`` for *branch*; ``sha`` is ``None`` on failure."""
    status, reference = client.api("GET", repo_path(owner, name, f"git/ref/heads/{branch}"))
    if status != 200 or not isinstance(reference, dict):
        return status, None
    obj = reference.get("object")
    sha = obj.get("sha") if isinstance(obj, dict) else None
    return status, str(sha) if sha else None


def contents_entry(
    client: GitHubClient,
    owner: str,
    name: str,
    path: str,
    ref: str | None = None,
) -> tuple[int, dict[str, Any] | None]:
    """Return ``(status, entry)`` for one file of the contents API."""
    suffix = f"contents/{path}"
    if ref is not None:
        suffix = f"{suffix}?ref={ref}"
    status, payload = client.api("GET", repo_path(owner, name, suffix))
    return status, payload if isinstance(payload, dict) else None


__all__ = [
    "GhCliClient",
    "GitHubClient",
    "branch_head",
    "check_owner_name",
    "contents_entry",
    "repo_path",
]
