"""Roster operations applied on the server with the CLI's own rules (spec §5.3).

One :func:`apply` call takes the document the page holds and one operation, and
returns a new document. Every rule comes from :mod:`mergecraft.config.agent_roster`
or the settings model the CLI persists through; the browser never edits the roster
itself. A refused edit raises :class:`OperationRefused` and leaves both the input
document and the files on disk untouched.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from mergecraft.agents.lenses import load_lens_catalog
from mergecraft.config.agent_roster import (
    AgentRosterError,
    Roster,
    RosterEntry,
    add_model,
    assign_slot,
    load_roster,
    model_chain_from_entry,
    parse_slot,
    remove_slot,
    validate_after_reference,
    validate_agent_name,
    validate_deletable,
    validate_document_model_slug,
    validate_orchestrator_binding,
    validate_role,
    write_roster,
)
from mergecraft.config.roster_graph import RosterGraphError
from mergecraft.config.settings import AgentBindingOverride
from mergecraft.friend.document import view

if TYPE_CHECKING:
    from mergecraft.friend.workspaces import Workspace

#: ``timeoutS`` upper bound, as :mod:`docs.agent-roster` documents it.
MAX_TIMEOUT_S = 900
#: The names a role owns; renaming one would move the primary binding.
PRIMARY_ROLE_NAMES = frozenset({"reviewer", "verifier", "orchestrator"})
#: The reviewer name the "+ Reviewer" toolbar button counts from.
_REVIEWER_BASE = "reviewer"

_Handler = Callable[["Workspace", dict[str, Any], Mapping[str, Any]], bool]


class OperationRefused(Exception):
    """Raised when a roster operation is valid JSON but the roster rule refuses it."""


class BadOperation(Exception):
    """Raised when the operation's ``kind`` is not one the editor knows."""


def apply(
    workspace: Workspace,
    document: Mapping[str, Any],
    op: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply *op* to *document* and return a new mapping; the input is untouched."""
    if not isinstance(document, Mapping):
        msg = "the document must be a mapping"
        raise OperationRefused(msg)
    kind = op.get("kind") if isinstance(op, Mapping) else None
    handler = _HANDLERS.get(kind) if isinstance(kind, str) else None
    if handler is None:
        msg = f"unknown operation {kind!r}"
        raise BadOperation(msg)

    result = copy.deepcopy(dict(document))
    try:
        changed = handler(workspace, result, op)
        if changed:
            roster = load_roster(result)
            write_roster(result, roster)
    except (AgentRosterError, RosterGraphError) as exc:
        raise OperationRefused(str(exc)) from None
    return result


def _agents(document: dict[str, Any]) -> dict[str, Any]:
    agents = document.get("agents")
    if not isinstance(agents, dict):
        agents = {}
        document["agents"] = agents
    return agents


def _effective(workspace: Workspace, document: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    payload = view(workspace, document)
    return {str(agent["name"]): agent for agent in payload["agents"]}


def _materialise(workspace: Workspace, document: dict[str, Any], name: str) -> bool:
    """Write the registry binding for implicit agent *name* into ``agents:``."""
    agents = document.get("agents")
    if isinstance(agents, Mapping) and name in agents:
        return False
    bound = _effective(workspace, document).get(name)
    if bound is None:
        msg = f"unknown agent {name!r}"
        raise OperationRefused(msg)
    target = _agents(document)
    target[name] = {}
    roster = Roster(
        entries=(
            RosterEntry(
                name=name,
                model_chain=tuple(str(item["slug"]) for item in bound["modelChain"]),
                role=str(bound["role"]),
                after=None if bound["after"] is None else str(bound["after"]),
            ),
        )
    )
    write_roster(document, roster)
    return True


def _validate_override(entry: Mapping[str, Any]) -> None:
    try:
        AgentBindingOverride.model_validate(dict(entry))
    except ValidationError as exc:
        raise OperationRefused(str(exc)) from None


def _validate_lens(lens: Any) -> str | None:
    if lens is None:
        return None
    lens_id = str(lens)
    if lens_id not in load_lens_catalog().all_lens_ids:
        msg = f"unknown lens {lens_id!r}"
        raise OperationRefused(msg)
    return lens_id


def _free_name(role: str, lens: str | None, existing: Mapping[str, Any]) -> str:
    if lens is not None:
        if lens not in existing:
            return lens
        base = lens
    else:
        base = role
    index = 2
    while f"{base}{index}" in existing:
        index += 1
    return f"{base}{index}"


def _create(workspace: Workspace, document: dict[str, Any], op: Mapping[str, Any]) -> bool:
    role = validate_role(str(op.get("role") or "reviewer"))
    lens = _validate_lens(op.get("lens"))
    named = op.get("name")
    existing = _effective(workspace, document)
    name = _free_name(role, lens, existing) if named is None else validate_agent_name(str(named))
    if name in existing:
        msg = f"agent {name!r} already exists"
        raise OperationRefused(msg)
    validate_orchestrator_binding(name, role, _agents(document))

    after = op.get("after")
    if after is not None:
        after_name = str(after)
        if after_name not in existing:
            msg = f"unknown after agent {after_name!r}"
            raise OperationRefused(msg)
        _materialise(workspace, document, after_name)
        validate_after_reference(after_name, _agents(document))

    entry: dict[str, Any] = {"role": role}
    if lens is not None:
        entry["lens"] = lens
    if after is not None:
        entry["after"] = str(after)
    _validate_override(entry)
    _agents(document)[name] = entry
    return True


def _delete(workspace: Workspace, document: dict[str, Any], op: Mapping[str, Any]) -> bool:
    name = str(op.get("name"))
    effective = _effective(workspace, document)
    agents = _agents(document)
    entry = agents.get(name)
    if not isinstance(entry, Mapping):
        if name in effective:
            msg = f"cannot delete implicit agent {name!r}: only an explicit binding can be deleted"
        else:
            msg = f"unknown agent {name!r}"
        raise OperationRefused(msg)

    effective_bindings = {key: {"role": value["role"]} for key, value in effective.items()}
    validate_deletable(name, entry, effective_bindings)
    inherited = entry.get("after")
    del agents[name]
    for other in agents.values():
        if isinstance(other, dict) and other.get("after") == name:
            if inherited is None:
                other.pop("after", None)
            else:
                other["after"] = str(inherited)
    return True


def _rename(workspace: Workspace, document: dict[str, Any], op: Mapping[str, Any]) -> bool:
    name = str(op.get("name"))
    to = str(op.get("to"))
    effective = _effective(workspace, document)
    agents = _agents(document)
    entry = agents.get(name)
    if not isinstance(entry, Mapping):
        if name in effective:
            msg = f"cannot rename implicit agent {name!r}: only an explicit binding can be renamed"
        else:
            msg = f"unknown agent {name!r}"
        raise OperationRefused(msg)
    if name in PRIMARY_ROLE_NAMES:
        msg = f"cannot rename the role-named primary agent {name!r}"
        raise OperationRefused(msg)
    validate_agent_name(to)
    if to in agents or to in effective:
        msg = f"agent {to!r} already exists"
        raise OperationRefused(msg)

    rebuilt: dict[str, Any] = {}
    for key, value in agents.items():
        rebuilt[to if key == name else key] = value
    document["agents"] = rebuilt
    for other in rebuilt.values():
        if isinstance(other, dict) and other.get("after") == name:
            other["after"] = to
    return True


def _set(workspace: Workspace, document: dict[str, Any], op: Mapping[str, Any]) -> bool:
    name = str(op.get("name"))
    field = str(op.get("field"))
    value = op.get("value")
    if name not in _effective(workspace, document):
        msg = f"unknown agent {name!r}"
        raise OperationRefused(msg)
    _materialise(workspace, document, name)
    entry = _agents(document)[name]
    if not isinstance(entry, dict):
        msg = f"agents.{name} must be a mapping"
        raise OperationRefused(msg)

    if field == "after":
        if value is None:
            entry.pop("after", None)
        else:
            after_name = str(value)
            if after_name not in _effective(workspace, document):
                msg = f"unknown after agent {after_name!r}"
                raise OperationRefused(msg)
            _materialise(workspace, document, after_name)
            validate_after_reference(after_name, _agents(document))
            entry["after"] = after_name
    elif field == "required":
        if not isinstance(value, bool):
            msg = "required must be a boolean"
            raise OperationRefused(msg)
        entry["required"] = value
    elif field == "timeoutS":
        if value is None:
            entry.pop("timeoutS", None)
        else:
            if isinstance(value, bool) or not isinstance(value, int):
                msg = "timeoutS must be an integer between 1 and 900"
                raise OperationRefused(msg)
            if not 1 <= value <= MAX_TIMEOUT_S:
                msg = f"timeoutS must be an integer between 1 and {MAX_TIMEOUT_S}"
                raise OperationRefused(msg)
            entry["timeoutS"] = value
    elif field == "lens":
        lens = _validate_lens(value)
        if lens is None:
            entry.pop("lens", None)
        else:
            entry["lens"] = lens
    else:
        msg = f"unknown agent field {field!r}"
        raise OperationRefused(msg)

    _validate_override(entry)
    return True


def _chain_assign(workspace: Workspace, document: dict[str, Any], op: Mapping[str, Any]) -> bool:
    name = str(op.get("name"))
    slug = validate_document_model_slug(document, str(op.get("slug")))
    _materialise(workspace, document, name)
    entry = _agents(document)[name]
    index = parse_slot(str(op.get("slot")))
    chain, _message = assign_slot(model_chain_from_entry(entry), index, slug)
    entry["modelChain"] = chain
    _validate_override(entry)
    return True


def _chain_add(workspace: Workspace, document: dict[str, Any], op: Mapping[str, Any]) -> bool:
    name = str(op.get("name"))
    slug = validate_document_model_slug(document, str(op.get("slug")))
    changed = _materialise(workspace, document, name)
    entry = _agents(document)[name]
    chain, duplicate = add_model(model_chain_from_entry(entry), slug)
    if duplicate:
        return changed
    entry["modelChain"] = chain
    _validate_override(entry)
    return True


def _remove_index(chain: list[str], token: str) -> int:
    try:
        return parse_slot(token)
    except AgentRosterError:
        pass
    if token in chain:
        return chain.index(token)
    msg = f"model {token!r} is not in the chain (expected pN or a chain slug)"
    raise OperationRefused(msg)


def _chain_remove(workspace: Workspace, document: dict[str, Any], op: Mapping[str, Any]) -> bool:
    name = str(op.get("name"))
    _materialise(workspace, document, name)
    entry = _agents(document)[name]
    chain = model_chain_from_entry(entry)
    index = _remove_index(chain, str(op.get("slot")))
    entry["modelChain"] = remove_slot(chain, index)
    return True


def _chain_move(workspace: Workspace, document: dict[str, Any], op: Mapping[str, Any]) -> bool:
    name = str(op.get("name"))
    _materialise(workspace, document, name)
    entry = _agents(document)[name]
    chain = model_chain_from_entry(entry)
    source = parse_slot(str(op.get("from")))
    target = parse_slot(str(op.get("to")))
    for token, index in (("from", source), ("to", target)):
        if index >= len(chain):
            msg = f"invalid {token} slot p{index} for chain of length {len(chain)}"
            raise OperationRefused(msg)
    moved = chain.pop(source)
    chain.insert(target, moved)
    entry["modelChain"] = chain
    _validate_override(entry)
    return True


_HANDLERS: dict[str, _Handler] = {
    "agent.create": _create,
    "agent.delete": _delete,
    "agent.rename": _rename,
    "agent.set": _set,
    "chain.assign": _chain_assign,
    "chain.add": _chain_add,
    "chain.remove": _chain_remove,
    "chain.move": _chain_move,
}


__all__ = ["MAX_TIMEOUT_S", "BadOperation", "OperationRefused", "apply"]
