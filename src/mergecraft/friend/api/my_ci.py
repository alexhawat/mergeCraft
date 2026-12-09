"""The laptop routes that talk to my-ci (D4, D8).

The router is mounted only when ``state.my_ci`` is set, so an unconnected app
serves the base's routes and feature list. Every route is under the session
token like the rest of ``/api``. The my-ci address is the one the process was
started with; nothing in a request names a host, and no answer carries a secret
value. ``compute/{name}`` runs the hosted compute function in-process with the
same deadline and body limit; my-ci's own ``compute`` route is never called.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from mergecraft.friend.github import check_owner_name

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pydantic import BaseModel

    from mergecraft.friend.state import FriendState, MyCiConnection

router = APIRouter()

#: The in-process compute routes, by the name the hosted page sends.
_COMPUTE_NAMES = frozenset(
    {"check", "edit", "view", "route", "stage-schema", "stage-render", "stage-parse"}
)

#: The write refusal's sentence, when my-ci says the token lacks `write-config`.
_READ_ONLY_REASON = "this token cannot change my-ci settings (it lacks `write-config`)"


def key_link(origin: str) -> str:
    """Return the my-ci tab's base address, built from the start origin."""
    return f"{origin.rstrip('/')}/?view=mergecraft"


def _connection(request: Request) -> MyCiConnection:
    # reason: FastAPI stores the state object on app.state untyped
    state = cast("FriendState", request.app.state.friend)
    connection = state.my_ci
    if connection is None:
        raise HTTPException(404)
    return connection


def _refusal(exc: Any) -> JSONResponse:
    body: dict[str, Any] = {"detail": exc.message, "code": exc.code}
    if exc.revision is not None:
        body["revision"] = exc.revision
    status = exc.status if isinstance(exc.status, int) and exc.status >= 400 else 502
    return JSONResponse(body, status_code=status)


def _call(work: Callable[[], Any]) -> Any:
    from mergecraft.friend.hosted.client import MyCiError

    try:
        return work()
    except MyCiError as exc:
        return _refusal(exc)


def _require_listed(connection: MyCiConnection, owner: str, name: str) -> None:
    """Refuse a repository my-ci does not list, before my-ci is asked about it."""
    try:
        check_owner_name(owner, name)
    except ValueError:
        raise HTTPException(404, "unknown repository") from None
    key = f"{owner}/{name}".lower()
    listed = [str(row.get("repo", "")).lower() for row in connection.rows()]
    if key not in listed:
        raise HTTPException(404, "unknown repository")


def _draft(body: Any) -> dict[str, Any]:
    keys = {"baseText", "settings", "pipeline"}
    if not isinstance(body, dict) or set(body) - keys:
        raise HTTPException(422, "the draft must carry baseText, settings and pipeline")
    return {key: body.get(key) for key in keys}


@router.get("/my-ci")
def meta(request: Request) -> dict[str, Any]:
    """Return the connection's origin, contract, state, writable and reason."""
    connection = _connection(request)
    return {
        "origin": connection.origin,
        "contract": connection.contract,
        "state": connection.state,
        "writable": connection.writable,
        "reason": connection.reason if connection.reason is not None else connection.detail,
        "tab": key_link(connection.origin),
    }


@router.get("/my-ci/repos")
def repos(request: Request) -> Any:
    """Return my-ci's repository list."""
    connection = _connection(request)
    return _call(connection.client.repos)


@router.get("/my-ci/repos/{owner}/{name}")
def load(request: Request, owner: str, name: str) -> Any:
    """Return one repository's stored review settings, pipeline and base text."""
    connection = _connection(request)
    _require_listed(connection, owner, name)
    return _call(lambda: connection.client.load(owner, name))


@router.post("/my-ci/repos/{owner}/{name}/effective")
def effective(request: Request, owner: str, name: str, body: Any = Body(default=None)) -> Any:
    """Return the effective config of the draft, as my-ci computes it."""
    connection = _connection(request)
    _require_listed(connection, owner, name)
    draft = _draft(body)
    return _call(lambda: connection.client.effective(owner, name, draft))


@router.put("/my-ci/repos/{owner}/{name}/review")
def save(request: Request, owner: str, name: str, body: Any = Body(default=None)) -> Any:
    """Save one repository's review settings and pipeline through my-ci."""
    from mergecraft.friend.hosted.client import MyCiError

    connection = _connection(request)
    _require_listed(connection, owner, name)
    if not isinstance(body, dict) or "revision" not in body:
        raise HTTPException(422, "the save must carry a revision")
    try:
        return connection.client.save_review(
            owner,
            name,
            str(body["revision"]),
            body.get("settings") or {},
            body.get("pipeline") or [],
        )
    except MyCiError as exc:
        if exc.code == "forbidden":
            connection.writable = False
            connection.reason = _READ_ONLY_REASON
        return _refusal(exc)


@router.post("/my-ci/compute/{name}")
async def compute(name: str, body: Any = Body(default=None)) -> Any:
    """Run one hosted compute function in-process, never through my-ci."""
    if name not in _COMPUTE_NAMES:
        raise HTTPException(404, "unknown compute name")
    from mergecraft.friend.hosted import api as hosted_api
    from mergecraft.friend.hosted.models import (
        CheckRequest,
        EditRequest,
        RouteRequest,
        StageParseRequest,
        StageRenderRequest,
        StageSchemaRequest,
        ViewRequest,
    )

    mapping: dict[str, tuple[type[BaseModel], Callable[[Any], Awaitable[Any]]]] = {
        "check": (CheckRequest, hosted_api.check),
        "edit": (EditRequest, hosted_api.edit),
        "view": (ViewRequest, hosted_api.view),
        "route": (RouteRequest, hosted_api.route),
        "stage-schema": (StageSchemaRequest, hosted_api.stages_schema),
        "stage-render": (StageRenderRequest, hosted_api.stages_render),
        "stage-parse": (StageParseRequest, hosted_api.stages_parse),
    }
    model, handler = mapping[name]
    try:
        request_model = model.model_validate(body)
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first.get("loc", ()))
        return JSONResponse(
            {
                "error": {
                    "code": "bad-request",
                    "message": f"{location}: {first.get('msg', 'invalid')}",
                }
            },
            status_code=422,
        )
    return await handler(request_model)


__all__ = ["key_link", "router"]
