"""The stateless compute routes (spec §3.3).

Every handler is a pure function of its request body and the installed code:
it works in a per-request temporary directory, writes configuration through the
same functions the CLI uses, starts no subprocess and keeps nothing between
requests. Handlers run in a worker thread under :data:`COMPUTE_DEADLINE_SECONDS`.
"""

from __future__ import annotations

import difflib
import tempfile
from collections.abc import Mapping
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

import anyio
import yaml
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import ValidationError

import mergecraft
from mergecraft.config.io import save_config_dict
from mergecraft.config.yaml_unique import DuplicateKeyError, safe_load_unique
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
from mergecraft.friend.stages import get_stage, stage_schema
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
    return await _in_worker(
        partial(route_operations, body.operations, body.origins.model_dump(mode="json"))
    )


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
        issues.extend(document_check(workspace, cleaned))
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
        warnings = [item for item in checked if item["code"] == "comments-removed"]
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
    effective = body.effective.model_dump(mode="json")
    pipeline = body.pipeline.root
    try:
        check_effective(effective, pipeline)
    except BadEffective as exc:
        raise ComputeError(400, "bad-effective", str(exc)) from None
    effective["baseIssues"] = [item.model_dump(mode="json") for item in body.baseIssues]
    with hosted_workspace(None) as workspace:
        payload = document_view(workspace, effective["config"])
    return label_view(payload, effective, pipeline, body.settings)


def _stage_schema(stage_id: str) -> Any:
    if stage_id == MY_CI_STAGE:
        return {"stage": MY_CI_STAGE, "keys": [], "schema": _my_ci_schema()}
    stage = get_stage(stage_id)
    if stage is None or not stage.editable:
        raise ComputeError(404, "unknown-stage", "unknown or non-editable stage")
    return stage_schema(stage_id)


def _my_ci_schema() -> dict[str, Any]:
    schema = MyCiSettings.model_json_schema()
    definitions = schema.pop("$defs", None)
    if definitions:
        schema = _inline_refs(schema, definitions)
    return schema


def _inline_refs(node: Any, definitions: Mapping[str, Any]) -> Any:
    if isinstance(node, Mapping):
        reference = node.get("$ref")
        if isinstance(reference, str):
            name = reference.rsplit("/", 1)[-1]
            resolved = _inline_refs(definitions[name], definitions)
            extra = {key: value for key, value in node.items() if key != "$ref"}
            return {**resolved, **_inline_refs(extra, definitions)} if extra else resolved
        return {key: _inline_refs(value, definitions) for key, value in node.items()}
    if isinstance(node, list):
        return [_inline_refs(item, definitions) for item in node]
    return node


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
    """Return the mapping *text* holds, or the one issue that says why it cannot."""
    from mergecraft.friend.api.stages import nests_too_deep

    if nests_too_deep(text):
        return {}, _document_issue("the document nests too deeply")
    try:
        loaded = safe_load_unique(text)
    except DuplicateKeyError:
        return {}, _document_issue("a mapping repeats a key")
    except (yaml.YAMLError, RecursionError):
        return {}, _document_issue("the document is not valid YAML")
    if loaded is None:
        return {}, None
    if not isinstance(loaded, dict):
        return {}, _document_issue("the configuration must be a mapping")
    return loaded, None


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
