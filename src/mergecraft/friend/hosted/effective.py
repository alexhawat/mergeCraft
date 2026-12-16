"""The hosted editor's rules that are not the laptop editor's (spec §3.2, §3.3).

Three things live here: the ``review.skipWhenOnly`` split (my-ci's key, not
mergeCraft's), the two hosted stage operations, and the owner table ``route``
answers. Every answer is a pure function of its arguments.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from mergecraft.friend import operations
from mergecraft.friend.layout import TOP_STAGES, layout
from mergecraft.friend.operations import BadOperation as LaptopBadOperation
from mergecraft.friend.stages import STAGES

if TYPE_CHECKING:
    from collections.abc import Sequence

    from mergecraft.friend.hosted.models import (
        Effective,
        MyCiReviewer,
        MyCiSettings,
        Origins,
    )

#: my-ci's own key in the base file; mergeCraft refuses it, so it is set aside.
SKIP_KEY = "skipWhenOnly"
#: The most globs my-ci stores in ``review.skipWhenOnly``.
MAX_SKIP_PATHS = 64
#: The longest glob my-ci stores.
MAX_SKIP_PATH_CHARS = 200

#: The three owners an item can have in the effective config.
OWNER_BASE = "base"
OWNER_MY_CI = "my-ci"
OWNER_FIXED = "fixed"

#: The answer buckets ``route`` fills, in the spec's spelling.
BUCKET_BASE = "base"
BUCKET_MY_CI = "myCi"

#: The words spec V3 gives each failure threshold.
THRESHOLD_WORDS: dict[str, str] = {
    "major": "Major or Critical",
    "minor": "Minor and above",
    "trivial": "Any finding",
}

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
        "pipeline.set",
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


def my_ci_summary(settings: MyCiSettings) -> str:
    """Return the one-line summary of the ``my-ci`` stage."""
    if not settings.review:
        return "review off"
    waits = "CI waits" if settings.ciRequiresReview else "CI does not wait"
    return f"{THRESHOLD_WORDS[settings.failureThreshold]} · {waits} · {settings.timeoutSeconds} s"


def pipeline_agent_names(reviewers: Sequence[MyCiReviewer]) -> list[str]:
    """Return the reviewer names of *reviewers*, in pipeline order."""
    return [str(reviewer.name) for reviewer in reviewers]


def check_effective_origins(effective: Effective) -> Mapping[str, Any]:
    """Raise :class:`BadEffective` unless the origins name the config's agents.

    Return the ``agents`` mapping of ``effective.config``.
    """
    raw_agents = effective.config.get("agents")
    config_agents: Mapping[str, Any] = raw_agents if isinstance(raw_agents, Mapping) else {}
    origins_agents = effective.origins.agents
    if {str(name) for name in config_agents} != {str(name) for name in origins_agents}:
        msg = "origins.agents and config.agents must name the same agents"
        raise BadEffective(msg)
    return config_agents


def check_effective(effective: Effective, reviewers: Sequence[MyCiReviewer]) -> None:
    """Raise :class:`BadEffective` when the origins do not describe the config."""
    config_agents = check_effective_origins(effective)
    names = pipeline_agent_names(reviewers)
    my_ci = sorted(name for name, origin in effective.origins.agents.items() if origin == "my-ci")
    if set(my_ci) != set(names):
        msg = "the my-ci agents are not the reviewers the pipeline creates"
        raise BadEffective(msg)
    by_name = {str(reviewer.name): reviewer for reviewer in reviewers}
    for name in names:
        entry = config_agents.get(name)
        chain = entry.get("modelChain") if isinstance(entry, Mapping) else None
        length = len(chain) if isinstance(chain, list) else 0
        if len(by_name[name].chain) != length:
            msg = f"the chain for {name!r} does not match its modelChain"
            raise BadEffective(msg)


def label_view(
    payload: dict[str, Any],
    effective: Effective,
    reviewers: Sequence[MyCiReviewer],
    settings: MyCiSettings,
    base_issues: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Return *payload* with origins, locks, key status, issues and the my-ci stage."""
    origins_agents = effective.origins.agents
    secret_names = set(effective.secretNames)
    by_name = {str(reviewer.name): reviewer for reviewer in reviewers}
    for agent in payload["agents"]:
        name = str(agent["name"])
        origin = origins_agents.get(name, "base")
        agent["origin"] = origin
        agent["locked"] = origin == "fixed"
        if origin == "my-ci":
            chain = by_name[name].chain
            for index, entry in enumerate(agent["modelChain"]):
                stored = chain[index].credential in secret_names
                entry["credential"] = "stored" if stored else "missing"
        else:
            for entry in agent["modelChain"]:
                entry["credential"] = "not-applicable"

    payload["stages"].insert(
        0,
        {
            "id": "my-ci",
            "title": "my-ci",
            "editable": True,
            "keys": [],
            "doc": "docs/friend.md",
            "summary": my_ci_summary(settings),
        },
    )
    issues = [dict(item) for item in base_issues]
    issues.extend(_blocker_issues([blocker.model_dump() for blocker in effective.blockers]))
    payload["issues"] = issues
    # A card grows with what it says, and an issue can add a line to it.
    payload["layout"] = layout(payload, top_stages=("my-ci", *TOP_STAGES))
    return payload


def _blocker_issues(blockers: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for blocker in blockers:
        agent = blocker.get("agent")
        slot = blocker.get("slot")
        if agent is not None and slot is not None:
            path = f"agents.{agent}.modelChain.{slot}"
        elif agent is not None:
            path = f"agents.{agent}"
        else:
            path = ""
        issues.append(
            {
                "severity": "error",
                "code": str(blocker.get("code", "")),
                "path": path,
                "message": str(blocker.get("message", "")),
                "source": "my-ci",
                "fix": None,
            }
        )
    return issues


def key_origin(keys: Mapping[str, str], path: str) -> str:
    """Return the origin of *path* by its longest dotted prefix in *keys*."""
    matches = [key for key in keys if path == key or path.startswith(f"{key}.")]
    if not matches:
        return OWNER_BASE
    longest = max(matches, key=len)
    return keys[longest]


def route_operations(
    operations_list: Sequence[Mapping[str, Any]], origins: Origins
) -> dict[str, list[Any]]:
    """Split *operations_list* by owner; the answer is the spec §6.2 table."""
    agents = origins.agents
    keys = origins.keys
    base: list[Any] = []
    my_ci: list[Any] = []
    refused: list[dict[str, Any]] = []
    for operation in operations_list:
        kind = operation.get("kind") if isinstance(operation, Mapping) else None
        if not isinstance(kind, str):
            refused.append({"operation": operation, "reason": f"unknown operation {kind!r}"})
            continue
        if kind in MY_CI_OPERATION_KINDS:
            owner = _my_ci_operation_owner(operation, kind, agents)
        elif kind in BASE_OPERATION_KINDS:
            owner = _base_operation_owner(operation, kind, agents, keys)
        else:
            refused.append({"operation": operation, "reason": f"unknown operation {kind!r}"})
            continue
        if owner == OWNER_FIXED:
            refused.append(
                {"operation": operation, "reason": f"{kind} edits an item fixed by my-ci"}
            )
        elif owner == OWNER_MY_CI:
            refused.append({"operation": operation, "reason": f"{kind} edits an item my-ci owns"})
        elif owner == BUCKET_MY_CI:
            my_ci.append(operation)
        else:
            base.append(operation)
    return {BUCKET_BASE: base, BUCKET_MY_CI: my_ci, "refused": refused}


def _my_ci_operation_owner(
    operation: Mapping[str, Any], kind: str, agents: Mapping[str, str]
) -> str:
    """Return the bucket a my-ci operation belongs to, or the owner that refuses it."""
    if kind.startswith("slot.") or kind == "pipeline.set":
        reviewer = str(operation.get("reviewer", ""))
        if reviewer and agents.get(reviewer) == OWNER_FIXED:
            return OWNER_FIXED
        return BUCKET_MY_CI
    if kind == "agent.convert":
        name = str(operation.get("name", ""))
        origin = agents.get(name, OWNER_BASE)
        if origin in {OWNER_FIXED, OWNER_MY_CI}:
            return origin
        return BUCKET_MY_CI
    return BUCKET_MY_CI


def _base_operation_owner(
    operation: Mapping[str, Any],
    kind: str,
    agents: Mapping[str, str],
    keys: Mapping[str, str],
) -> str:
    """Return the owner of the item a base operation edits."""
    if kind == "stage.set":
        return key_origin(keys, str(operation.get("path", "")))
    if kind == "skipPaths.set":
        return keys.get("review.skipWhenOnly", OWNER_BASE)
    return agents.get(str(operation.get("name", "")), OWNER_BASE)


__all__ = [
    "BASE_OPERATION_KINDS",
    "BUCKET_BASE",
    "BUCKET_MY_CI",
    "LAPTOP_OPERATION_KINDS",
    "MAX_SKIP_PATHS",
    "MAX_SKIP_PATH_CHARS",
    "MY_CI_OPERATION_KINDS",
    "OWNER_BASE",
    "OWNER_FIXED",
    "OWNER_MY_CI",
    "SKIP_KEY",
    "THRESHOLD_WORDS",
    "BadEffective",
    "BadOperation",
    "apply_operation",
    "apply_skip_paths",
    "apply_stage_set",
    "check_effective_origins",
    "key_origin",
    "path_is_in_a_stage",
    "route_operations",
    "skip_paths_error",
    "split_skip_paths",
    "stage_keys",
]
