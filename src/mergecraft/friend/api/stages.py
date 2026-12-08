"""The stage schema and YAML routes (spec §5.4).

The browser never parses or serialises YAML and never holds a settings field
list: it asks for the schema of a stage and hands YAML-shaped values to these
two routes.
"""

from __future__ import annotations

import json
from typing import Any

import yaml
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from mergecraft.config.yaml_unique import DuplicateKeyError, safe_load_unique
from mergecraft.friend.guard import MAX_BODY_BYTES
from mergecraft.friend.stages import get_stage, stage_schema

router = APIRouter()


class RenderRequest(BaseModel):
    """A document value the browser cannot render field by field."""

    model_config = ConfigDict(extra="ignore")

    value: Any


class ParseRequest(BaseModel):
    """YAML text a person typed into a YAML text area."""

    model_config = ConfigDict(extra="ignore")

    text: str


#: A decoded document may expand to at most this many units once aliases are
#: expanded, where a scalar costs one plus its length. The limit keeps an
#: anchored document from turning a small text into a huge answer:
#: ``safe_load_unique`` shares anchored nodes, so the expanded size -- not the
#: text's -- decides the cost of every later serialisation.
MAX_EXPANDED_UNITS = 4 * MAX_BODY_BYTES

#: Collections may nest this deep in YAML typed into a text area. Settings
#: values are a few levels deep; the bound keeps the recursive loader and the
#: JSON encoder far from the interpreter's recursion limit.
MAX_YAML_DEPTH = 64


def nests_too_deep(text: str) -> bool:
    """Return True when *text* nests more than ``MAX_YAML_DEPTH`` collections.

    Depth is read from parser events, which the parser produces iteratively, so
    this never recurses. Events mark every collection, including a block
    sequence written at its parent key's indentation, which the scanner gives no
    start token. An alias counts as deep as the collection it names, so nesting
    cannot be hidden behind anchors. A document the parser rejects is not too
    deep; the loader reports it as invalid YAML.
    """
    open_children: list[int] = []
    open_anchors: list[str | None] = []
    anchored: dict[str, int] = {}
    try:
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(event, yaml.CollectionStartEvent):
                open_children.append(0)
                open_anchors.append(event.anchor)
                if len(open_children) > MAX_YAML_DEPTH:
                    return True
            elif isinstance(event, yaml.CollectionEndEvent):
                depth = 1 + open_children.pop()
                anchor = open_anchors.pop()
                if anchor is not None:
                    anchored[anchor] = depth
                if open_children:
                    open_children[-1] = max(open_children[-1], depth)
            elif isinstance(event, yaml.AliasEvent):
                depth = anchored.get(event.anchor or "", 0)
                if len(open_children) + depth > MAX_YAML_DEPTH:
                    return True
                if open_children:
                    open_children[-1] = max(open_children[-1], depth)
    except yaml.YAMLError:
        return False
    return False


def _expanded_units(value: Any, limit: int = MAX_EXPANDED_UNITS) -> int | None:
    """Return the expanded size of *value*, or ``None`` when it contains a cycle."""
    memo: dict[int, int] = {}
    visiting: set[int] = set()

    def count(node: Any) -> int:
        if isinstance(node, str):
            return 1 + len(node)
        if not isinstance(node, (dict, list)):
            return 1
        identity = id(node)
        if identity in visiting:
            return -1
        if identity in memo:
            return memo[identity]
        visiting.add(identity)
        total = 1
        if isinstance(node, dict):
            children = [item for pair in node.items() for item in pair]
        else:
            children = list(node)
        for child in children:
            child_total = count(child)
            if child_total < 0:
                return -1
            total += child_total
            if total > limit:
                break
        visiting.discard(identity)
        memo[identity] = total
        return total

    total = count(value)
    return None if total < 0 else total


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


@router.get("/stages/{stage_id}/schema")
def get_stage_schema(stage_id: str) -> Any:
    """Return the inlined settings schema for one editable stage."""
    stage = get_stage(stage_id)
    if stage is None or not stage.editable:
        return _error(404, "unknown-stage", "unknown or non-editable stage")
    return stage_schema(stage_id)


@router.post("/stages/render")
def render_yaml(body: RenderRequest) -> Any:
    """Render a value as block-style YAML text, keeping its key order."""
    try:
        text = yaml.safe_dump(body.value, sort_keys=False, default_flow_style=False)
    except yaml.YAMLError:
        return _error(422, "yaml-render", "the value could not be rendered as YAML")
    return {"text": text}


@router.post("/stages/parse")
def parse_yaml(body: ParseRequest) -> Any:
    """Parse YAML text with the unique-key safe loader; a bad document is ``422``.

    The value must also be encodable as JSON: a cyclic alias, a non-JSON scalar
    such as ``!!binary``, or an anchored document that expands past the request
    size is refused instead of escaping as a 500 or a huge response. Nesting
    deeper than ``MAX_YAML_DEPTH`` is refused before the loader runs, so the
    answer does not depend on how much stack the caller has left.
    """
    if nests_too_deep(body.text):
        return _error(422, "yaml-parse", "the document nests too deeply")
    try:
        value = safe_load_unique(body.text)
    except DuplicateKeyError:
        return _error(422, "yaml-parse", "a mapping repeats a key")
    except (yaml.YAMLError, RecursionError):
        return _error(422, "yaml-parse", "the document is not valid YAML")
    expanded = _expanded_units(value)
    if expanded is None:
        return _error(422, "yaml-parse", "the value is not a JSON document")
    if expanded > MAX_EXPANDED_UNITS:
        return _error(422, "yaml-parse", "the value is too large")
    try:
        encoded = json.dumps(value, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return _error(422, "yaml-parse", "the value is not a JSON document")
    if len(encoded.encode("utf-8")) > MAX_BODY_BYTES:
        return _error(422, "yaml-parse", "the value is too large")
    return {"value": value}


__all__ = [
    "MAX_EXPANDED_UNITS",
    "get_stage_schema",
    "nests_too_deep",
    "parse_yaml",
    "render_yaml",
    "router",
]
