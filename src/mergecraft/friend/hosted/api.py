"""The stateless compute routes (spec §3.3).

Every handler is a pure function of its request body and the installed code:
it works in a per-request temporary directory, writes configuration through the
same functions the CLI uses, starts no subprocess and keeps nothing between
requests. Handlers run in a worker thread under :data:`COMPUTE_DEADLINE_SECONDS`.
"""

from __future__ import annotations

import difflib
import tempfile
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

import anyio
import yaml
from fastapi import APIRouter
from fastapi.responses import JSONResponse

import mergecraft
from mergecraft.config.io import save_config_dict
from mergecraft.config.yaml_unique import DuplicateKeyError, safe_load_unique
from mergecraft.friend.document import check as document_check
from mergecraft.friend.hosted import CONTRACT_VERSION
from mergecraft.friend.hosted.effective import (
    BadOperation,
    apply_operation,
    route_operations,
    split_skip_paths,
)
from mergecraft.friend.hosted.models import (  # noqa: TC001 -- FastAPI resolves route bodies at runtime
    CheckRequest,
    EditRequest,
    RouteRequest,
)
from mergecraft.friend.operations import OperationRefused
from mergecraft.friend.workspaces import Workspace

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

router = APIRouter()

#: The CPU-bound work one POST may spend; a miss is ``504 compute-timeout``.
COMPUTE_DEADLINE_SECONDS = 5.0

#: The compute features this contract answers, in the host's order.
FEATURES: tuple[str, ...] = ("check", "edit", "view", "route", "stages")

#: A config text over this size is refused before it is parsed.
MAX_CONFIG_BYTES = 512 * 1024

_CONFIG_LABEL = ".mergecraft/config.yaml"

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


@router.post("/route")
async def route(body: RouteRequest) -> Any:
    """Split operations by the owner of the thing each one edits."""
    return await _in_worker(
        partial(route_operations, body.operations, body.origins.model_dump(mode="json"))
    )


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
            raise ComputeError(409, "writer-refused", str(writer_errors[0]["message"]))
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
]
