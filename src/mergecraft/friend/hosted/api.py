"""The stateless compute routes (spec §3.3).

Every handler is a pure function of its request body and the installed code:
it works in a per-request temporary directory, writes configuration through the
same functions the CLI uses, starts no subprocess and keeps nothing between
requests. Handlers run in a worker thread under :data:`COMPUTE_DEADLINE_SECONDS`.
"""

from __future__ import annotations

import difflib
import json
import tempfile
from collections.abc import Mapping
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

import anyio
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import ValidationError

import mergecraft
from mergecraft.config.io import save_config_dict
from mergecraft.friend.api.stages import ParseRequest, RenderRequest, parse_yaml, render_yaml
from mergecraft.friend.document import check as document_check
from mergecraft.friend.document import view as document_view
from mergecraft.friend.hosted import CONTRACT_VERSION
from mergecraft.friend.hosted.effective import (
    BadEffective,
    BadOperation,
    apply_operation,
    check_effective,
    label_view,
    route_operations,
    split_skip_paths,
)
from mergecraft.friend.hosted.models import (
    CheckRequest,
    EditRequest,
    MyCiSettings,
    RouteRequest,
    StageParseRequest,
    StageRenderRequest,
    StageSchemaRequest,
    ViewRequest,
)
from mergecraft.friend.operations import OperationRefused
from mergecraft.friend.stages import get_stage, inline_schema, stage_schema
from mergecraft.friend.workspaces import Workspace

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

router = APIRouter()

#: The CPU-bound work one POST may spend; a miss is ``504 compute-timeout``.
COMPUTE_DEADLINE_SECONDS = 5.0

#: The compute features this contract answers, in the host's order.
FEATURES: tuple[str, ...] = ("check", "edit", "view", "route", "stages")

#: A config text over this size is refused before it is parsed.
MAX_CONFIG_BYTES = 512 * 1024

_CONFIG_LABEL = ".mergecraft/config.yaml"

#: The stage id the host's own review settings are edited under.
MY_CI_STAGE = "my-ci"

_T = TypeVar("_T")


class ComputeError(Exception):
    """A refusal a route answers as ``{"error": {"code", "message"}}``."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@router.get("/meta")
def meta() -> dict[str, Any]:
    """Return the contract number, the mergecraft version and the features."""
    return {
        "contract": CONTRACT_VERSION,
        "version": mergecraft.__version__,
        "features": list(FEATURES),
    }


@router.post("/check")
async def check(body: CheckRequest) -> Any:
    """Return the issues and the document of one base config text."""
    return await _in_worker(partial(_check, body.configText))


@router.post("/edit")
async def edit(body: EditRequest) -> Any:
    """Apply one list of operations to the base text through the config writer."""
    return await _in_worker(partial(_edit, body.configText, body.operations))


@router.post("/view")
async def view(body: ViewRequest) -> Any:
    """Draw the effective config with origins, locks, key status and issues."""
    return await _in_worker(partial(_view, body))


@router.post("/route")
async def route(body: RouteRequest) -> Any:
    """Split operations by the owner of the thing each one edits."""
    return await _in_worker(partial(route_operations, body.operations, body.origins))


@router.post("/stages/schema")
async def stages_schema(body: StageSchemaRequest) -> Any:
    """Return one stage's settings schema; ``my-ci`` is the host's own stage."""
    return await _in_worker(partial(_stage_schema, body.id))


@router.post("/stages/render")
async def stages_render(body: StageRenderRequest) -> Any:
    """Render a stage value as block YAML, validating the ``my-ci`` stage."""
    return await _in_worker(partial(_stage_render, body.value, body.stage))


@router.post("/stages/parse")
async def stages_parse(body: StageParseRequest) -> Any:
    """Parse a stage's YAML, validating the value for the ``my-ci`` stage."""
    return await _in_worker(partial(_stage_parse, body.text, body.stage))


async def _in_worker(work: Callable[[], _T]) -> Any:
    """Run *work* in a worker thread under the compute deadline."""
    try:
        with anyio.fail_after(COMPUTE_DEADLINE_SECONDS):
            return await anyio.to_thread.run_sync(work, abandon_on_cancel=True)
    except TimeoutError:
        return _error(504, "compute-timeout", "the computation took too long")
    except ComputeError as exc:
        return _error(exc.status, exc.code, exc.message)


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


@contextmanager
def hosted_workspace(config_text: str | None) -> Iterator[Workspace]:
    """Yield a per-request workspace holding *config_text* and nothing else."""
    with tempfile.TemporaryDirectory() as directory:
        workspace = Workspace(
            id="hosted",
            kind="hosted",
            root=Path(directory),
            repo=None,
            label="hosted",
            writable=False,
        )
        if config_text is not None:
            workspace.config_path.parent.mkdir(parents=True, exist_ok=True)
            workspace.config_path.write_text(config_text, encoding="utf-8")
        yield workspace


def _check(config_text: str | None) -> Any:
    if config_text is None:
        return {"issues": [], "document": {}}
    _refuse_a_large_text(config_text)
    document, parse_issue = _parse_document(config_text)
    if parse_issue is not None:
        return {"issues": [parse_issue], "document": None}
    cleaned, _skip, skip_error = split_skip_paths(document)
    issues: list[dict[str, Any]] = []
    if skip_error is not None:
        issues.append(_skip_paths_issue(skip_error))
    with hosted_workspace(config_text) as workspace:
        checked = document_check(workspace, cleaned)
    issues.extend(_without_skip_only_warning(checked, document=document, current=document))
    return {"issues": issues, "document": document}


def _edit(config_text: str | None, operations_list: Sequence[Mapping[str, Any]]) -> Any:
    if config_text is not None:
        _refuse_a_large_text(config_text)
        document, parse_issue = _parse_document(config_text)
        if parse_issue is not None:
            raise ComputeError(422, "document", str(parse_issue["message"]))
    else:
        document = {}
    with hosted_workspace(config_text) as workspace:
        current: dict[str, Any] = dict(document)
        try:
            for operation in operations_list:
                current = apply_operation(workspace, current, operation)
        except BadOperation as exc:
            raise ComputeError(400, "bad-op", str(exc)) from None
        except OperationRefused as exc:
            raise ComputeError(409, "op-refused", str(exc)) from None
        issues: list[dict[str, Any]] = []
        cleaned, _skip, skip_error = split_skip_paths(current)
        if skip_error is not None:
            issues.append(_skip_paths_issue(skip_error))
        checked = document_check(workspace, cleaned)
        writer_errors = [item for item in checked if item["code"] == "writer"]
        if writer_errors:
            # The writer names the temporary path it refused; the host is told the
            # document's own label, so the answer carries no path of this process.
            message = _without_temporary_paths(str(writer_errors[0]["message"]))
            raise ComputeError(409, "writer-refused", message)
        warnings = _without_skip_only_warning(
            [item for item in checked if item["code"] == "comments-removed"],
            document=document,
            current=current,
        )
        issues.extend(item for item in checked if item["code"] not in _EDIT_ONLY_CODES)
        save_config_dict(workspace.config_path, dict(current))
        after = workspace.config_path.read_text(encoding="utf-8")
    return {
        "configText": after,
        "diff": _unified_diff(config_text or "", after),
        "issues": issues,
        "commentWarnings": warnings,
    }


#: Issue codes ``edit`` reports outside ``issues``: the writer refusal is a 409
#: and comment warnings have their own field.
_EDIT_ONLY_CODES = frozenset({"writer", "comments-removed"})


def _view(body: ViewRequest) -> Any:
    pipeline = body.pipeline.root
    try:
        check_effective(body.effective, pipeline)
    except BadEffective as exc:
        raise ComputeError(400, "bad-effective", str(exc)) from None
    with hosted_workspace(None) as workspace:
        payload = document_view(workspace, body.effective.config)
    base_issues = [item.model_dump(mode="json") for item in body.baseIssues]
    return label_view(payload, body.effective, pipeline, body.settings, base_issues)


def _stage_schema(stage_id: str) -> Any:
    if stage_id == MY_CI_STAGE:
        return {"stage": MY_CI_STAGE, "keys": [], "schema": _my_ci_schema()}
    stage = get_stage(stage_id)
    if stage is None or not stage.editable:
        raise ComputeError(404, "unknown-stage", "unknown or non-editable stage")
    return stage_schema(stage_id)


_MY_CI_SCHEMA: dict[str, Any] | None = None


def _my_ci_schema() -> dict[str, Any]:
    """Return the ``my-ci`` stage schema, inlined the way every stage schema is."""
    global _MY_CI_SCHEMA
    if _MY_CI_SCHEMA is None:
        _MY_CI_SCHEMA = inline_schema(MyCiSettings.model_json_schema())
    return _MY_CI_SCHEMA


def _stage_render(value: Any, stage: str | None) -> Any:
    if stage == MY_CI_STAGE:
        _validate_my_ci(value)
    return render_yaml(RenderRequest(value=value))


def _stage_parse(text: str, stage: str | None) -> Any:
    result = parse_yaml(ParseRequest(text=text))
    if stage != MY_CI_STAGE or isinstance(result, JSONResponse):
        return result
    settings = _validate_my_ci(result["value"])
    return {"value": settings.model_dump(mode="json")}


def _validate_my_ci(value: Any) -> MyCiSettings:
    try:
        return MyCiSettings.model_validate(value)
    except ValidationError as exc:
        error = exc.errors()[0]
        location = ".".join(str(part) for part in error.get("loc", ()))
        message = f"{location}: {error.get('msg', 'invalid settings')}"
        raise ComputeError(422, "settings", message) from None


def _parse_document(text: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Return the mapping *text* holds, or the one issue that says why it cannot.

    The laptop route's ``parse_yaml`` owns every rule: the nesting bound, the
    unique-key loader, the JSON-encodable check and the expanded-size bound.
    """
    result = parse_yaml(ParseRequest(text=text))
    if isinstance(result, JSONResponse):
        return {}, _document_issue(_error_message(result))
    loaded = result["value"]
    if loaded is None:
        return {}, None
    if not isinstance(loaded, dict):
        return {}, _document_issue("the configuration must be a mapping")
    return loaded, None


def _error_message(response: JSONResponse) -> str:
    """Return only the message of a ``{"error": ...}`` response."""
    try:
        payload = json.loads(bytes(response.body))
    except (TypeError, ValueError):
        return "the configuration could not be read"
    error = payload.get("error") if isinstance(payload, Mapping) else None
    message = error.get("message") if isinstance(error, Mapping) else None
    return str(message) if message else "the configuration could not be read"


def _without_skip_only_warning(
    issues: list[dict[str, Any]],
    *,
    document: Mapping[str, Any],
    current: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Drop the ``review`` comment warning the split key alone would cause.

    my-ci's ``review.skipWhenOnly`` is set aside for the settings check and is
    written back unchanged, so when the ``review`` block itself did not change
    the writer keeps its comments. Reporting ``comments-removed`` for ``review``
    then would tell the person a pull request removes a comment it does not.
    """
    if not _has_skip_key(document) or not _has_skip_key(current):
        return issues
    if document.get("review") != current.get("review"):
        return issues
    return [
        item
        for item in issues
        if not (item["code"] == "comments-removed" and item["path"] == "review")
    ]


def _has_skip_key(document: Mapping[str, Any]) -> bool:
    review = document.get("review")
    return isinstance(review, Mapping) and "skipWhenOnly" in review


def _document_issue(message: str) -> dict[str, Any]:
    return {
        "severity": "error",
        "code": "document",
        "path": "",
        "message": message,
        "fix": None,
    }


def _skip_paths_issue(message: str) -> dict[str, Any]:
    return {
        "severity": "error",
        "code": "skip-paths",
        "path": "review.skipWhenOnly",
        "message": message,
        "fix": None,
    }


def _refuse_a_large_text(text: str) -> None:
    if len(text.encode("utf-8")) > MAX_CONFIG_BYTES:
        raise ComputeError(413, "config-too-large", "the config text is over 512 KiB")


def _without_temporary_paths(message: str) -> str:
    """Replace the path the writer refused with the document's own label."""
    marker = "refusing to rewrite "
    if not message.startswith(marker):
        return message
    _prefix, separator, rest = message.partition(": ")
    if not separator:
        return message
    return f"{marker}{_CONFIG_LABEL}: {rest}"


def _unified_diff(before: str, after: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"{_CONFIG_LABEL} (before)",
            tofile=f"{_CONFIG_LABEL} (after)",
        )
    )


__all__ = [
    "COMPUTE_DEADLINE_SECONDS",
    "FEATURES",
    "MAX_CONFIG_BYTES",
    "ComputeError",
    "check",
    "edit",
    "hosted_workspace",
    "meta",
    "route",
    "router",
    "stages_parse",
    "stages_render",
    "stages_schema",
    "view",
]
