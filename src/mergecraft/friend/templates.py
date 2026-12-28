"""The four starter templates: package data, resolved against one workspace (spec §10.3).

A template file is ``{"id", "title", "summary", "shape", "pipeline"}``. Its
pipeline carries only roster keys and the model placeholders ``{primary}`` and
``{secondary}``; :func:`resolve` fills them from the workspace's registered
providers and the model catalog.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from importlib.resources import files
from typing import TYPE_CHECKING, Any

import yaml

from mergecraft.config.agent_roster import AgentRosterError, preferred_model_slug
from mergecraft.config.yaml_unique import YamlLimitError, safe_load_unique
from mergecraft.friend.library import UnknownTemplate

if TYPE_CHECKING:
    from mergecraft.friend.workspaces import Workspace

_TEMPLATE_IDS = (
    "single-reviewer",
    "primary-backup",
    "two-reviewers",
    "reviewer-security-lens",
)
_RESOURCE = "friend/templates"
_PRIMARY = "{primary}"
_SECONDARY = "{secondary}"


def template_ids() -> tuple[str, ...]:
    """Return the four template ids in the order the page lists them."""
    return _TEMPLATE_IDS


def _resource_directory() -> Any:
    return files("mergecraft.data").joinpath(_RESOURCE)


def _load(template_id: str) -> dict[str, Any]:
    if template_id not in _TEMPLATE_IDS:
        raise UnknownTemplate(template_id)
    path = _resource_directory().joinpath(f"{template_id}.yaml")
    try:
        data = safe_load_unique(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        msg = f"template {template_id!r} could not be parsed: {exc}"
        raise ValueError(msg) from None
    if not isinstance(data, Mapping):
        msg = f"template {template_id!r} is not a mapping"
        raise ValueError(msg)
    return dict(data)


def list_templates() -> list[dict[str, Any]]:
    """Return the card shape of every template, without its pipeline."""
    return [
        {
            "id": data["id"],
            "title": data["title"],
            "summary": data["summary"],
            "shape": list(data["shape"]),
        }
        for data in (_load(template_id) for template_id in _TEMPLATE_IDS)
    ]


def resolve(template_id: str, workspace: Workspace) -> dict[str, Any]:
    """Return one template with its model placeholders filled for *workspace*."""
    return resolve_for_document(template_id, _workspace_document(workspace))


def resolve_for_document(template_id: str, document: Mapping[str, Any]) -> dict[str, Any]:
    """Return one template with its model placeholders filled for *document*.

    Hosted mode has no workspace: my-ci hands it the base config's text, so the
    same answer is computed from the document alone. :func:`resolve` is this
    function over the workspace's own document.
    """
    data = _load(template_id)
    primary, secondary = _slugs(document)
    pipeline = copy.deepcopy(dict(data["pipeline"]))
    notes: list[str] = []
    if secondary is None:
        pipeline, notes = _drop_secondary(pipeline)
    pipeline = _replace_tokens(pipeline, {_PRIMARY: primary, _SECONDARY: secondary})
    return {
        "id": data["id"],
        "title": data["title"],
        "summary": data["summary"],
        "shape": list(data["shape"]),
        "pipeline": pipeline,
        "notes": notes,
    }


def _workspace_document(workspace: Workspace) -> dict[str, Any]:
    path = workspace.config_path
    if not path.is_file():
        return {}
    try:
        data = safe_load_unique(path.read_text(encoding="utf-8"))
    except YamlLimitError:
        raise
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return {}
    return dict(data) if isinstance(data, Mapping) else {}


def _provider_rows(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = document.get("providers")
    if not isinstance(rows, list):
        return []
    return [dict(row) for row in rows if isinstance(row, Mapping) and row.get("label")]


def _init_slug() -> str:
    from mergecraft.cli.init_cmd import DEFAULT_CONFIG

    models = DEFAULT_CONFIG["models"]
    assert isinstance(models, list)
    return str(models[0])


def _next_catalog_model(label: str, *, after: str | None = None) -> str | None:
    from mergecraft.models import PROVIDERS

    provider = PROVIDERS.get(label.strip().lower())
    if provider is None:
        return None
    model_ids = list(provider.models)
    anchor: int | None = None
    if after is not None and after in model_ids:
        anchor = model_ids.index(after)
    else:
        anchor = next(
            (
                index
                for index, model_id in enumerate(model_ids)
                if provider.models[model_id].preferred
            ),
            None,
        )
    order = model_ids[anchor + 1 :] + model_ids[:anchor] if anchor is not None else model_ids
    for model_id in order:
        if provider.models[model_id].hidden:
            continue
        return f"{label.strip().lower()}/{model_id}"
    return None


def _catalog_preferred(label: str | None) -> str | None:
    if label is None:
        return None
    try:
        return preferred_model_slug(label)
    except AgentRosterError:
        return None


def _registered_models(document: Mapping[str, Any], label: str) -> list[str]:
    """Return this document's registered slugs for *label*, in declaration order."""
    lowered = label.strip().lower()
    slugs: list[str] = []

    models = document.get("models")
    if isinstance(models, list):
        slugs.extend(str(item) for item in models if str(item).lower().startswith(f"{lowered}/"))

    rows = document.get("providers")
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            if str(row.get("label", "")).strip().lower() != lowered:
                continue
            entries = row.get("models")
            if isinstance(entries, list):
                slugs.extend(
                    f"{lowered}/{entry['id']}"
                    for entry in entries
                    if isinstance(entry, Mapping) and entry.get("id")
                )

    seen: set[str] = set()
    ordered: list[str] = []
    for slug in slugs:
        if slug in seen:
            continue
        seen.add(slug)
        ordered.append(slug)
    return ordered


def _slugs(document: Mapping[str, Any]) -> tuple[str, str | None]:
    rows = _provider_rows(document)
    if not rows:
        primary = _init_slug()
        provider_label, _slash, model_id = primary.partition("/")
        return primary, _next_catalog_model(provider_label, after=model_id)

    first = str(rows[0]["label"])
    catalog_primary = _catalog_preferred(first)
    if catalog_primary is not None:
        primary = catalog_primary
    else:
        registered = _registered_models(document, first)
        primary = _init_slug() if not registered else registered[0]

    secondary: str | None = None
    if len(rows) > 1:
        second = str(rows[1]["label"])
        secondary = _catalog_preferred(second)
        if secondary is None:
            registered = _registered_models(document, second)
            secondary = registered[0] if registered else None
    if secondary is None:
        for slug in _registered_models(document, first):
            if slug != primary:
                secondary = slug
                break
    if secondary is None:
        secondary = _next_catalog_model(first)
    return primary, secondary


def _replace_tokens(value: Any, replacements: Mapping[str, str | None]) -> Any:
    if isinstance(value, str):
        for token, replacement in replacements.items():
            if replacement is not None:
                value = value.replace(token, replacement)
        return value
    if isinstance(value, list):
        return [_replace_tokens(item, replacements) for item in value]
    if isinstance(value, Mapping):
        return {key: _replace_tokens(item, replacements) for key, item in value.items()}
    return value


def _drop_secondary(pipeline: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Drop the ``{secondary}`` chain entries and note what was dropped."""
    notes: list[str] = []
    agents = pipeline.get("agents")
    if isinstance(agents, Mapping):
        for name, entry in list(agents.items()):
            if not isinstance(entry, dict):
                continue
            chain = entry.get("modelChain")
            if isinstance(chain, list) and any(
                isinstance(item, str) and _SECONDARY in item for item in chain
            ):
                entry["modelChain"] = [
                    item for item in chain if not (isinstance(item, str) and _SECONDARY in item)
                ]
                notes.append(f"no secondary model is available; dropped the backup model of {name}")
    models = pipeline.get("models")
    if isinstance(models, list) and any(
        isinstance(item, str) and _SECONDARY in item for item in models
    ):
        pipeline["models"] = [
            item for item in models if not (isinstance(item, str) and _SECONDARY in item)
        ]
    if not notes:
        notes.append("no secondary model is available")
    return pipeline, notes


__all__ = [
    "UnknownTemplate",
    "list_templates",
    "resolve",
    "resolve_for_document",
    "template_ids",
]
