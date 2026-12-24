"""The my-ci agent client.

Every call is one request to ``<origin>/api/agent/v1/editor`` with the agent
token in the ``Authorization`` header and nowhere else. The token is a
``SecretStr``; :meth:`MyCiClient._headers` is the one place it is read. A
success answer is validated against the contract models, so an unknown key is a
refusal rather than a surprise. A failure is a :class:`MyCiError` carrying
my-ci's own ``code`` when it sent one, or a code derived from the status.
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Any

import httpx
from loguru import logger
from pydantic import ValidationError

from mergecraft.friend.hosted.models import Effective, MyCiPipeline, MyCiSettings

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pydantic import SecretStr

#: The one agent route prefix both halves share (my-ci spec §8).
PREFIX = "/api/agent/v1/editor"
#: The longest answer this client reads; an oversize one is a refusal.
MAX_ANSWER_BYTES = 2 * 1024 * 1024
#: The longest my-ci ``detail`` kept in a message.
MAX_DETAIL = 300
#: How long one call may take.
TIMEOUT_SECONDS = 10.0


class MyCiError(Exception):
    """One refused my-ci call: its code, its sentence and the status."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int | None = None,
        revision: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.revision = revision


def _object(value: Any, keys: set[str], route: str) -> dict[str, Any]:
    """Return *value* when it is an object with exactly *keys*."""
    if not isinstance(value, dict) or set(value) != keys:
        raise MyCiError("bad-answer", f"my-ci's {route} answer does not have the contract's shape")
    return value


def _text(value: Any, route: str, field: str, *, allow_none: bool = False) -> str | None:
    if allow_none and value is None:
        return None
    if not isinstance(value, str):
        raise MyCiError("bad-answer", f"my-ci's {route} answer has no text {field}")
    return value


def _row(value: Any) -> dict[str, Any]:
    keys = {"repo", "mode", "review", "reviewers", "threshold", "blockers"}
    row = _object(value, keys, "repos")
    if not isinstance(row["review"], bool) or not isinstance(row["blockers"], list):
        raise MyCiError("bad-answer", "my-ci's repos answer does not have the contract's shape")
    for field in ("repo", "mode", "reviewers", "threshold"):
        _text(row[field], "repos", field)
    if not all(isinstance(item, str) for item in row["blockers"]):
        raise MyCiError("bad-answer", "my-ci's repos answer has a non-text blocker")
    return row


def _settings(value: Any) -> dict[str, Any]:
    try:
        return MyCiSettings.model_validate(value).model_dump(mode="json")
    except ValidationError:
        raise MyCiError("bad-answer", "my-ci's load answer has invalid settings") from None


def _pipeline(value: Any) -> list[Any]:
    try:
        pipeline: list[Any] = MyCiPipeline.model_validate(value).model_dump(mode="json")
        return pipeline
    except ValidationError:
        raise MyCiError("bad-answer", "my-ci's load answer has an invalid pipeline") from None


class MyCiClient:
    """The five agent-route calls, over one ``httpx`` client with no ambient settings."""

    def __init__(
        self,
        origin: str,
        token: SecretStr | str,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        from pydantic import SecretStr as _SecretStr

        self.origin = origin.rstrip("/")
        self._token = token if isinstance(token, _SecretStr) else _SecretStr(token)
        self._http = httpx.Client(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=TIMEOUT_SECONDS,
        )
        self._base = f"{self.origin}{PREFIX}"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token.get_secret_value()}"}

    def _request(
        self,
        route: str,
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
    ) -> tuple[int, Any]:
        started = time.monotonic()
        try:
            response = self._http.request(
                method,
                f"{self._base}{path}",
                json=None if body is None else dict(body),
                headers=self._headers(),
            )
        except httpx.HTTPError as exc:
            logger.warning("my-ci {} did not answer ({})", route, type(exc).__name__)
            raise MyCiError(
                "unreachable",
                f"my-ci did not answer {route} ({type(exc).__name__})",
            ) from None
        elapsed = time.monotonic() - started
        logger.debug("my-ci {} answered {} in {:.3f}s", route, response.status_code, elapsed)
        if len(response.content) > MAX_ANSWER_BYTES:
            raise MyCiError("bad-answer", f"my-ci's {route} answer is too large")
        if response.status_code >= 400:
            raise _map_error(route, response)
        if response.status_code >= 300:
            raise MyCiError(
                "bad-answer",
                f"my-ci answered {response.status_code} for {route} instead of following it",
                status=response.status_code,
            )
        try:
            return response.status_code, json.loads(response.content)
        except (TypeError, ValueError):
            raise MyCiError("bad-answer", f"my-ci's {route} answer is not JSON") from None

    def meta(self) -> dict[str, Any]:
        """Return the editor state and the contract number my-ci speaks."""
        _status, body = self._request("editor", "GET", "")
        answer = _object(body, {"contract", "editor"}, "editor")
        if not isinstance(answer["contract"], int):
            raise MyCiError("bad-answer", "my-ci's editor answer has no contract number")
        editor = _object(answer["editor"], {"state", "detail", "contract"}, "editor")
        _text(editor["state"], "editor", "state")
        _text(editor["detail"], "editor", "detail", allow_none=True)
        if editor["contract"] is not None and not isinstance(editor["contract"], int):
            raise MyCiError("bad-answer", "my-ci's editor answer has an invalid contract")
        return {"contract": answer["contract"], "editor": editor}

    def repos(self) -> list[dict[str, Any]]:
        """Return the repositories my-ci knows, with their review state."""
        _status, body = self._request("repos", "GET", "/repos")
        if not isinstance(body, list):
            raise MyCiError("bad-answer", "my-ci's repos answer is not a list")
        return [_row(row) for row in body]

    def decisions(self) -> list[dict[str, Any]]:
        """Return pull requests waiting on a human decision, as my-ci ranks them."""
        from mergecraft.friend.decisions import DecisionsRefused, parse_decisions_payload

        _status, body = self._request("decisions", "GET", "/decisions")
        try:
            return parse_decisions_payload(body)
        except DecisionsRefused as exc:
            raise MyCiError(exc.code, exc.message) from None

    def load(self, owner: str, name: str) -> dict[str, Any]:
        """Return the stored review settings, pipeline and base text of one repository."""
        _status, body = self._request("load", "GET", f"/repos/{owner}/{name}")
        answer = _object(
            body,
            {"repo", "revision", "settings", "pipeline", "secretNames", "baseText", "base"},
            "load",
        )
        _text(answer["repo"], "load", "repo")
        _text(answer["revision"], "load", "revision")
        _text(answer["baseText"], "load", "baseText", allow_none=True)
        secret_names = answer["secretNames"]
        if not isinstance(secret_names, list) or not all(
            isinstance(name, str) for name in secret_names
        ):
            raise MyCiError("bad-answer", "my-ci's load answer has invalid secret names")
        base = _object(answer["base"], {"branch", "commit", "present", "error"}, "load")
        _text(base["branch"], "load", "branch")
        _text(base["commit"], "load", "commit")
        _text(base["error"], "load", "error", allow_none=True)
        if not isinstance(base["present"], bool):
            raise MyCiError("bad-answer", "my-ci's load answer has no base presence")
        return {
            "repo": answer["repo"],
            "revision": answer["revision"],
            "settings": _settings(answer["settings"]),
            "pipeline": _pipeline(answer["pipeline"]),
            "secretNames": secret_names,
            "baseText": answer["baseText"],
            "base": base,
        }

    def effective(self, owner: str, name: str, draft: Mapping[str, Any]) -> dict[str, Any]:
        """Return the effective config of *draft*, loading once if my-ci has not."""
        try:
            return self._effective_once(owner, name, draft)
        except MyCiError as exc:
            if exc.code != "not-loaded":
                raise
        self.load(owner, name)
        return self._effective_once(owner, name, draft)

    def _effective_once(self, owner: str, name: str, draft: Mapping[str, Any]) -> dict[str, Any]:
        _status, body = self._request(
            "effective", "POST", f"/repos/{owner}/{name}/effective", body=draft
        )
        try:
            return Effective.model_validate(body).model_dump(mode="json")
        except ValidationError:
            raise MyCiError(
                "bad-answer", "my-ci's effective answer does not have the contract's shape"
            ) from None

    def save_review(
        self,
        owner: str,
        name: str,
        revision: str,
        settings: Mapping[str, Any],
        pipeline: Sequence[Any],
    ) -> dict[str, Any]:
        """Save one repository's review settings and pipeline through my-ci."""
        _status, body = self._request(
            "review",
            "PUT",
            f"/repos/{owner}/{name}/review",
            body={"revision": revision, "settings": dict(settings), "pipeline": list(pipeline)},
        )
        answer = _object(body, {"revision"}, "review")
        _text(answer["revision"], "review", "revision")
        return {"revision": answer["revision"]}


def _map_error(route: str, response: httpx.Response) -> MyCiError:
    """Turn one refused answer into my-ci's code, or a code from its status."""
    try:
        payload = json.loads(response.content)
    except (TypeError, ValueError):
        payload = None
    detail = payload.get("detail") if isinstance(payload, dict) else None
    code = payload.get("code") if isinstance(payload, dict) else None
    message = (
        str(detail)[:MAX_DETAIL]
        if isinstance(detail, str)
        else f"my-ci answered {response.status_code} for {route}"
    )
    if isinstance(code, str):
        revision = payload.get("revision") if isinstance(payload, dict) else None
        return MyCiError(
            code,
            message,
            status=response.status_code,
            revision=revision if isinstance(revision, str) else None,
        )
    derived = {401: "unauthorised", 403: "forbidden", 404: "not-found"}.get(
        response.status_code, "bad-answer"
    )
    return MyCiError(derived, message, status=response.status_code)


__all__ = ["MAX_ANSWER_BYTES", "PREFIX", "MyCiClient", "MyCiError"]
