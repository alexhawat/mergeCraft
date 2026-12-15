"""The laptop routes that talk to my-ci.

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


def _error(status: int, code: str, message: str, *, revision: str | None = None) -> JSONResponse:
    """Return the standard ``{"error": {"code", "message"}}`` envelope."""
    body: dict[str, Any] = {"error": {"code": code, "message": message}}
    if revision is not None:
        body["revision"] = revision
    return JSONResponse(body, status_code=status)


def _refusal(exc: Any) -> JSONResponse:
    status = exc.status if isinstance(exc.status, int) and exc.status >= 400 else 502
    return _error(status, exc.code, exc.message, revision=exc.revision)


def _call(work: Callable[[], Any]) -> Any:
    from mergecraft.friend.hosted.client import MyCiError

    try:
        return work()
    except MyCiError as exc:
        return _refusal(exc)


def _require_listed(connection: MyCiConnection, owner: str, name: str) -> JSONResponse | None:
    """Refuse a repository my-ci does not list, before my-ci is asked about it."""
    try:
        check_owner_name(owner, name)
    except ValueError:
        return _error(404, "unknown-repository", "my-ci does not list this repository")
    if not connection.rows_ok():
        return _error(502, "unreachable", "my-ci did not answer the repository list")
    key = f"{owner}/{name}".lower()
    listed = [str(row.get("repo", "")).lower() for row in connection.rows()]
    if key not in listed:
        return _error(404, "unknown-repository", "my-ci does not list this repository")
    return None


def _contract_pipeline(
    connection: MyCiConnection, pipeline: Any
) -> tuple[Any, JSONResponse | None]:
    """Return the pipeline to send my-ci, in the shape its contract carries.

    A contract 1 my-ci stores chains and nothing else, so a draft that carries a
    reviewer option it cannot hold is refused here rather than silently losing
    it. A contract 2 my-ci receives the reviewers as the editor holds them.
    """
    if not connection.contract_one:
        return pipeline, None
    from pydantic import ValidationError

    from mergecraft.friend.hosted.models import ContractOneError, MyCiPipeline, to_v1

    try:
        parsed = MyCiPipeline.model_validate([] if pipeline is None else pipeline)
        return to_v1(parsed), None
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first.get("loc", ()))
        return None, _error(
            422,
            "invalid",
            f"pipeline: {location}: {first.get('msg', 'invalid')}",
        )
    except ContractOneError as exc:
        return None, _error(
            409,
            "contract",
            "my-ci speaks contract 1 and this pipeline cannot be written there: "
            f"{exc.reviewer_name} {exc.reason}",
        )


def _draft(body: Any) -> dict[str, Any] | JSONResponse:
    keys = {"baseText", "settings", "pipeline"}
    if not isinstance(body, dict) or set(body) - keys:
        return _error(422, "invalid", "the draft must carry baseText, settings and pipeline")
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


@router.get("/my-ci/decisions")
def decisions(request: Request) -> Any:
    """Return ranked pull requests and findings waiting on a human (read-only)."""
    from mergecraft.friend.hosted.client import MyCiError

    connection = _connection(request)
    if connection.state != "ok":
        return _error(
            503, "my-ci-unavailable", connection.reason or connection.detail or "my-ci is not ready"
        )
    try:
        items = connection.client.decisions()
    except MyCiError as exc:
        # Parallel my-ci work adds GET …/editor/decisions; older installs answer 404/405.
        if exc.status in {404, 405}:
            return {"status": "unsupported", "items": []}
        return _refusal(exc)
    return {"status": "ok", "items": items}


@router.get("/my-ci/repos/{owner}/{name}")
def load(request: Request, owner: str, name: str) -> Any:
    """Return one repository's stored review settings, pipeline and base text."""
    connection = _connection(request)
    refusal = _require_listed(connection, owner, name)
    if refusal is not None:
        return refusal
    return _call(lambda: connection.client.load(owner, name))


@router.post("/my-ci/repos/{owner}/{name}/effective")
def effective(request: Request, owner: str, name: str, body: Any = Body(default=None)) -> Any:
    """Return the effective config of the draft, as my-ci computes it."""
    connection = _connection(request)
    refusal = _require_listed(connection, owner, name)
    if refusal is not None:
        return refusal
    draft = _draft(body)
    if isinstance(draft, JSONResponse):
        return draft
    pipeline, refusal = _contract_pipeline(connection, draft.get("pipeline"))
    if refusal is not None:
        return refusal
    draft["pipeline"] = pipeline
    return _call(lambda: connection.client.effective(owner, name, draft))


@router.put("/my-ci/repos/{owner}/{name}/review")
def save(request: Request, owner: str, name: str, body: Any = Body(default=None)) -> Any:
    """Save one repository's review settings and pipeline through my-ci."""
    from mergecraft.friend.hosted.client import MyCiError

    connection = _connection(request)
    refusal = _require_listed(connection, owner, name)
    if refusal is not None:
        return refusal
    if not isinstance(body, dict) or "revision" not in body:
        return _error(422, "invalid", "the save must carry a revision")
    pipeline, refusal = _contract_pipeline(connection, body.get("pipeline") or [])
    if refusal is not None:
        return refusal
    try:
        return connection.client.save_review(
            owner,
            name,
            str(body["revision"]),
            body.get("settings") or {},
            pipeline,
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
        return _error(404, "unknown-compute", "unknown compute name")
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
