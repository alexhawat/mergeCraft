"""The hosted editor's rules that are not the laptop editor's (spec §3.2, §3.3).

Three things live here: the ``review.skipWhenOnly`` split (my-ci's key, not
mergeCraft's), the two hosted stage operations, and the owner table ``route``
answers. Every answer is a pure function of its arguments.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Any

from mergecraft.friend import operations
from mergecraft.friend.operations import BadOperation as LaptopBadOperation
from mergecraft.friend.stages import STAGES

#: my-ci's own key in the base file; mergeCraft refuses it, so it is set aside.
SKIP_KEY = "skipWhenOnly"
#: The most globs my-ci stores in ``review.skipWhenOnly``.
MAX_SKIP_PATHS = 64
#: The longest glob my-ci stores.
MAX_SKIP_PATH_CHARS = 200

#: The operations the laptop editor already has.
LAPTOP_OPERATION_KINDS: frozenset[str] = frozenset(
    {
        "agent.create",
        "agent.delete",
        "agent.rename",
        "agent.set",
        "chain.assign",
        "chain.add",
        "chain.remove",
        "chain.move",
    }
)
#: The operations only the my-ci editor sends.
MY_CI_OPERATION_KINDS: frozenset[str] = frozenset(
    {
        "pipeline.add",
        "pipeline.remove",
        "pipeline.move",
        "slot.set",
        "slot.remove",
        "slot.move",
        "settings.set",
        "agent.convert",
    }
)
#: The operations that edit the base text.
BASE_OPERATION_KINDS: frozenset[str] = LAPTOP_OPERATION_KINDS | {"stage.set", "skipPaths.set"}


class BadOperation(Exception):
    """Raised when a hosted operation's shape or target is not accepted."""


class BadEffective(Exception):
    """Raised when an ``Effective`` document cannot be drawn."""


def stage_keys() -> tuple[str, ...]:
    """Return every dotted document key an editable stage owns."""
    return tuple(key for stage in STAGES if stage.editable for key in stage.keys)


def path_is_in_a_stage(path: str) -> bool:
    """Return True when *path* is, or lies under, a key an editable stage owns."""
    return any(path == key or path.startswith(f"{key}.") for key in stage_keys())


def skip_paths_error(value: Any) -> str | None:
    """Return why *value* is not a my-ci skip list, or ``None`` when it is one."""
    if not isinstance(value, list):
        return "review.skipWhenOnly must be a list of glob strings"
    if len(value) > MAX_SKIP_PATHS:
        return f"review.skipWhenOnly carries at most {MAX_SKIP_PATHS} globs"
    for item in value:
        if not isinstance(item, str):
            return "review.skipWhenOnly must be a list of glob strings"
        if len(item) > MAX_SKIP_PATH_CHARS:
            return f"a review.skipWhenOnly glob is at most {MAX_SKIP_PATH_CHARS} characters"
    return None


def split_skip_paths(
    document: Mapping[str, Any],
) -> tuple[dict[str, Any], Any, str | None]:
    """Set ``review.skipWhenOnly`` aside for mergeCraft, returning it and a reason.

    The returned mapping is a copy without the key; the value is what the caller
    puts back when it writes, and the last item is a message when the value my-ci
    stored is not a valid list.
    """
    cleaned = copy.deepcopy(dict(document))
    review = document.get("review")
    if not isinstance(review, Mapping) or SKIP_KEY not in review:
        return cleaned, None, None
    value = copy.deepcopy(review[SKIP_KEY])
    error = skip_paths_error(value)
    without = {key: copy.deepcopy(item) for key, item in review.items() if key != SKIP_KEY}
    if without:
        cleaned["review"] = without
    else:
        cleaned.pop("review", None)
    return cleaned, value, error


def apply_stage_set(document: Mapping[str, Any], operation: Mapping[str, Any]) -> dict[str, Any]:
    """Apply one ``stage.set`` operation to a copy of *document*."""
    path = operation.get("path")
    if not isinstance(path, str) or not path:
        msg = "stage.set needs a dotted path"
        raise BadOperation(msg)
    if not path_is_in_a_stage(path):
        msg = f"{path!r} is not a key of an editable stage"
        raise BadOperation(msg)
    updated = copy.deepcopy(dict(document))
    if operation.get("unset") is True:
        _unset_path(updated, path)
        return updated
    if "value" not in operation:
        msg = "stage.set needs a value unless unset is true"
        raise BadOperation(msg)
    _set_path(updated, path, copy.deepcopy(operation["value"]))
    return updated


def apply_skip_paths(document: Mapping[str, Any], operation: Mapping[str, Any]) -> dict[str, Any]:
    """Apply one ``skipPaths.set`` operation to a copy of *document*."""
    value = operation.get("value")
    error = skip_paths_error(value)
    if error is not None:
        raise BadOperation(error)
    updated = copy.deepcopy(dict(document))
    review = updated.get("review")
    if review is not None and not isinstance(review, dict):
        msg = "the review block is not a mapping"
        raise BadOperation(msg)
    if value:
        if not isinstance(review, dict):
            review = {}
            updated["review"] = review
        review[SKIP_KEY] = list(value)
        return updated
    if isinstance(review, dict):
        review.pop(SKIP_KEY, None)
        if not review:
            updated.pop("review", None)
    return updated


def apply_operation(
    workspace: Any, document: Mapping[str, Any], operation: Mapping[str, Any]
) -> dict[str, Any]:
    """Apply one hosted edit operation, folding the two new kinds over the laptop ones."""
    kind = operation.get("kind") if isinstance(operation, Mapping) else None
    if kind == "stage.set":
        return apply_stage_set(document, operation)
    if kind == "skipPaths.set":
        return apply_skip_paths(document, operation)
    try:
        return operations.apply(workspace, document, operation)
    except LaptopBadOperation as exc:
        raise BadOperation(str(exc)) from None


def _set_path(document: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    node = document
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


def _unset_path(document: dict[str, Any], path: str) -> None:
    parts = path.split(".")
    parents: list[tuple[dict[str, Any], str]] = []
    node = document
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            return
        parents.append((node, part))
        node = child
    if parts[-1] not in node:
        return
    del node[parts[-1]]
    for parent, key in reversed(parents):
        child = parent.get(key)
        if isinstance(child, dict) and not child:
            del parent[key]
        else:
            break


def key_origin(keys: Mapping[str, str], path: str) -> str:
    """Return the origin of *path* by its longest dotted prefix in *keys*."""
    matches = [key for key in keys if path == key or path.startswith(f"{key}.")]
    if not matches:
        return "base"
    longest = max(matches, key=len)
    return keys[longest]


def route_operations(
    operations_list: Sequence[Mapping[str, Any]], origins: Mapping[str, Any]
) -> dict[str, list[Any]]:
    """Split *operations_list* by owner; the answer is the spec §6.2 table."""
    agents = origins["agents"]
    keys = origins["keys"]
    base: list[Any] = []
    my_ci: list[Any] = []
    refused: list[dict[str, Any]] = []
    for operation in operations_list:
        kind = operation.get("kind") if isinstance(operation, Mapping) else None
        if kind in MY_CI_OPERATION_KINDS:
            owner = _my_ci_operation_owner(operation, str(kind), agents)
        elif kind in BASE_OPERATION_KINDS:
            owner = _base_operation_owner(operation, str(kind), agents, keys)
        else:
            refused.append({"operation": operation, "reason": f"unknown operation {kind!r}"})
            continue
        if owner == "fixed":
            refused.append(
                {
                    "operation": operation,
                    "reason": f"{kind} edits an item fixed by my-ci",
                }
            )
        elif owner == "my-ci":
            refused.append(
                {
                    "operation": operation,
                    "reason": f"{kind} edits an item my-ci owns",
                }
            )
        elif owner == "myCi":
            my_ci.append(operation)
        else:
            base.append(operation)
    return {"base": base, "myCi": my_ci, "refused": refused}


def _my_ci_operation_owner(
    operation: Mapping[str, Any], kind: str, agents: Mapping[str, str]
) -> str:
    if kind.startswith("slot."):
        reviewer = str(operation.get("reviewer", ""))
        return "fixed" if agents.get(reviewer) == "fixed" else "myCi"
    if kind == "agent.convert":
        name = str(operation.get("name", ""))
        origin = agents.get(name, "base")
        return origin if origin in {"fixed", "my-ci"} else "myCi"
    return "myCi"


def _base_operation_owner(
    operation: Mapping[str, Any],
    kind: str,
    agents: Mapping[str, str],
    keys: Mapping[str, str],
) -> str:
    if kind == "stage.set":
        return key_origin(keys, str(operation.get("path", "")))
    if kind == "skipPaths.set":
        return keys.get("review.skipWhenOnly", "base")
    return agents.get(str(operation.get("name", "")), "base")


__all__ = [
    "BASE_OPERATION_KINDS",
    "LAPTOP_OPERATION_KINDS",
    "MAX_SKIP_PATHS",
    "MAX_SKIP_PATH_CHARS",
    "MY_CI_OPERATION_KINDS",
    "SKIP_KEY",
    "BadEffective",
    "BadOperation",
    "apply_operation",
    "apply_skip_paths",
    "apply_stage_set",
    "key_origin",
    "path_is_in_a_stage",
    "route_operations",
    "skip_paths_error",
    "split_skip_paths",
    "stage_keys",
]
