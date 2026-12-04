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
    size is refused instead of escaping as a 500 or a huge response.
    """
    try:
        value = safe_load_unique(body.text)
    except DuplicateKeyError:
        return _error(422, "yaml-parse", "a mapping repeats a key")
    except (yaml.YAMLError, RecursionError):
        return _error(422, "yaml-parse", "the document is not valid YAML")
    try:
        encoded = json.dumps(value, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return _error(422, "yaml-parse", "the value is not a JSON document")
    if len(encoded.encode("utf-8")) > MAX_BODY_BYTES:
        return _error(422, "yaml-parse", "the value is too large")
    return {"value": value}


__all__ = ["get_stage_schema", "parse_yaml", "render_yaml", "router"]
