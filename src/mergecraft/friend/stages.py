"""The run's fixed stages, their document keys and their one-line summaries (spec §6.3).

A stage panel is drawn from the settings schema, never from a field list in the
browser. This module owns the table the page and the schema route read: the
stage ids and order plan 0001 fixed, the dotted document keys spec §6.3 gives
each stage, and a summary function per stage that never raises on a bad
document.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from mergecraft.analyzers.registry import load_catalog
from mergecraft.config.settings import RepoSettings
from mergecraft.friend.help_text import ANALYZER_HELP

if TYPE_CHECKING:
    from mergecraft.analyzers.manifest import AnalyzerManifest


@dataclass(frozen=True, slots=True)
class Stage:
    """One fixed stage of the run and the document keys its panel edits."""

    id: str
    title: str
    editable: bool
    keys: tuple[str, ...]
    doc: str


#: The stages in run order (plan 0001's ids and order). A panel edits the dotted
#: keys of an editable stage; ``event`` and ``context`` are described, not edited.
STAGES: tuple[Stage, ...] = (
    Stage(
        id="event",
        title="Pull request event",
        editable=False,
        keys=(),
        doc="docs/friend.md",
    ),
    Stage(
        id="trust",
        title="Trust tier",
        editable=True,
        keys=("trust",),
        doc="docs/trust-policy.md",
    ),
    Stage(
        id="gates",
        title="Review gates",
        editable=True,
        keys=(
            "review.fastPath",
            "review.maxReviewRounds",
            "review.triggers",
            "jev",
        ),
        doc="docs/workflows.md",
    ),
    Stage(
        id="analyzers",
        title="Analyzers",
        editable=True,
        keys=("analyzers", "staticChecks", "ciEvidence"),
        doc="docs/ANALYZERS.md",
    ),
    Stage(
        id="context",
        title="Context",
        editable=False,
        keys=(),
        doc="docs/friend.md",
    ),
    Stage(
        id="verdict",
        title="Verdict",
        editable=True,
        keys=("gates", "review.rosterRequired", "runBounds"),
        doc="docs/REVIEW-DOCTRINE.md",
    ),
    Stage(
        id="publish",
        title="Publish",
        editable=True,
        keys=("prApproveEnabled", "reviewerBotLogin"),
        doc="docs/workflows.md",
    ),
)

_FIXED_SUMMARIES: Mapping[str, str] = {
    "event": "pull request events",
    "context": "context per scope",
}


def get_stage(stage_id: str) -> Stage | None:
    """Return the stage with *stage_id*, or ``None`` when it is not one of the seven."""
    for stage in STAGES:
        if stage.id == stage_id:
            return stage
    return None


def _mapping(document: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = document.get(key)
    return value if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return value if isinstance(value, str) else str(value)


def _nested(document: Mapping[str, Any], dotted: str, default: Any) -> Any:
    node: Any = document
    for part in dotted.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return default
        node = node[part]
    return node


def trust_summary(document: Mapping[str, Any]) -> str:
    """Return the trust tier as ``<agentSandbox>: <selfReview>``."""
    trust = _mapping(document, "trust")
    return (
        f"{_text(trust.get('agentSandbox', 'dispatch'))}: {_text(trust.get('selfReview', 'off'))}"
    )


def gates_summary(document: Mapping[str, Any]) -> str:
    """Return whether deterministic fast-path triage is on."""
    return (
        "fast path on"
        if _nested(document, "review.fastPath.enabled", False) is True
        else "fast path off"
    )


def analyzers_summary(document: Mapping[str, Any]) -> str:
    """Return ``<n> of <m> on`` for the settings alone.

    The count follows ``AnalyzerSettings`` precedence: an explicit override wins,
    then the global switch, then the catalog default. ``auto`` is not counted:
    whether it runs depends on the diff being reviewed, which a summary of the
    settings cannot see.
    """
    catalog = _catalog()
    analyzers = _mapping(document, "analyzers")
    raw_overrides = analyzers.get("overrides")
    overrides = raw_overrides if isinstance(raw_overrides, Mapping) else {}
    enabled_count = 0
    for manifest in catalog:
        override = overrides.get(manifest.id)
        if isinstance(override, Mapping) and "enabled" in override:
            if override.get("enabled") is True:
                enabled_count += 1
            continue
        if analyzers.get("enabled", True) is False:
            continue
        if manifest.default_enabled is True:
            enabled_count += 1
    return f"{enabled_count} of {len(catalog)} on"


@functools.cache
def _catalog() -> tuple[AnalyzerManifest, ...]:
    """Return the analyzer catalog once per process; the summaries run on every check."""
    return load_catalog()


def verdict_summary(document: Mapping[str, Any]) -> str:
    """Return whether the terminal verdict gate blocks or only records."""
    mode = _nested(document, "gates.terminal_verdict", "enforce")
    if mode == "shadow":
        return "diagnostics only"
    if mode == "enforce":
        return "blocks on findings"
    return f"verdict: {_text(mode)}"


def publish_summary(document: Mapping[str, Any]) -> str:
    """Return what a run publishes, plus the approval check when it is on."""
    if document.get("prApproveEnabled") is True:
        return "comments + check + approve"
    return "comments + check"


_SUMMARIES: Mapping[str, Callable[[Mapping[str, Any]], str]] = {
    "trust": trust_summary,
    "gates": gates_summary,
    "analyzers": analyzers_summary,
    "verdict": verdict_summary,
    "publish": publish_summary,
}


def summaries(document: Mapping[str, Any]) -> dict[str, str]:
    """Return one at-most-28-character summary per stage; never raise on a bad document."""
    result: dict[str, str] = {}
    for stage in STAGES:
        fixed = _FIXED_SUMMARIES.get(stage.id)
        if fixed is not None:
            result[stage.id] = fixed
            continue
        result[stage.id] = _SUMMARIES[stage.id](document)
    return result


class RecursiveStageSchemaError(RuntimeError):
    """A settings schema references itself; a form cannot inline it."""


def _inline(node: Any, defs: Mapping[str, Any], stack: tuple[str, ...] = ()) -> Any:
    if isinstance(node, Mapping):
        ref = node.get("$ref")
        if isinstance(ref, str):
            name = ref.rsplit("/", 1)[-1]
            if name in stack:
                raise RecursiveStageSchemaError(name)
            resolved = _inline(defs[name], defs, (*stack, name))
            extra = {
                key: _inline(value, defs, stack) for key, value in node.items() if key != "$ref"
            }
            return {**resolved, **extra} if extra else resolved
        return {key: _inline(value, defs, stack) for key, value in node.items() if key != "$defs"}
    if isinstance(node, list):
        return [_inline(value, defs, stack) for value in node]
    return node


def inline_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Return *schema* with every ``$defs`` reference inlined and ``$defs`` removed."""
    definitions = schema.pop("$defs", None)
    if not definitions:
        return schema
    inlined = _inline(schema, definitions)
    if not isinstance(inlined, dict):
        msg = "the inlined schema is not an object"
        raise TypeError(msg)
    return inlined


@functools.lru_cache(maxsize=1)
def _inlined_settings_schema() -> dict[str, Any]:
    """Return the whole ``RepoSettings`` schema with every ``$ref`` inlined."""
    schema = RepoSettings.model_json_schema(by_alias=True)
    defs = schema.pop("$defs", {})
    inlined = _inline(schema, defs)
    if not isinstance(inlined, dict):
        msg = "the settings schema is not an object"
        raise TypeError(msg)
    return inlined


def _lookup(schema: Mapping[str, Any], dotted: str) -> dict[str, Any]:
    node: Any = schema
    for part in dotted.split("."):
        properties = node.get("properties") if isinstance(node, Mapping) else None
        if not isinstance(properties, Mapping) or part not in properties:
            msg = f"the settings schema has no key {dotted!r}"
            raise KeyError(msg)
        node = properties[part]
    if not isinstance(node, dict):
        msg = f"the settings schema key {dotted!r} is not an object"
        raise TypeError(msg)
    return node


def _analyzer_guidance(tool_id: str) -> dict[str, str]:
    if tool_id not in ANALYZER_HELP:
        return {}
    purpose, example, remedy = ANALYZER_HELP[tool_id]
    return {"purpose": purpose, "example": example, "remedy": remedy}


@functools.cache
def stage_schema(stage_id: str) -> dict[str, Any]:
    """Return the inlined JSON Schema of the keys one editable stage owns."""
    stage = get_stage(stage_id)
    if stage is None or not stage.editable:
        msg = f"unknown or non-editable stage: {stage_id}"
        raise KeyError(msg)
    schema = _inlined_settings_schema()
    properties = {key: _lookup(schema, key) for key in stage.keys}
    if stage.id == "analyzers":
        # Annotate the schema only. Keep the shared settings schema immutable.
        properties["analyzers"] = {
            **properties["analyzers"],
            "x-analyzers": [
                {
                    "id": tool.id,
                    "category": tool.category,
                    "languages": tool.languages,
                    "scope": tool.scope,
                    "files": tool.detect.files,
                    "default": tool.default_enabled,
                    "unavailable": tool.declared_unavailable,
                    "trust": tool.trust,
                    **_analyzer_guidance(tool.id),
                    "severity": next(
                        (f"{key} → {value}" for key, value in tool.severity_map.items()), None
                    ),
                }
                for tool in _catalog()
            ],
        }
    return {
        "stage": stage.id,
        "keys": list(stage.keys),
        "schema": {"type": "object", "properties": properties},
    }


__all__ = [
    "STAGES",
    "RecursiveStageSchemaError",
    "Stage",
    "analyzers_summary",
    "gates_summary",
    "get_stage",
    "inline_schema",
    "publish_summary",
    "stage_schema",
    "summaries",
    "trust_summary",
    "verdict_summary",
]
