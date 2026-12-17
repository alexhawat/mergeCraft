"""The run plan: which reviewers my-ci would dispatch, in which order.

The plan is a pure reading of the effective config my-ci handed over: the
dispatch levels come from the roster's own ``after:`` graph, the first model is
the chain's first entry and the credential state is the one ``view`` reports.
It starts no review, probes no key and decides no skip: my-ci's own skip rule is
my-ci's, and ``preview`` carries its reason.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from mergecraft.config.agent_roster import effective_roster_role
from mergecraft.config.roster_graph import AfterEdge, RosterGraphError, ordered_level_groups
from mergecraft.friend.hosted.effective import BadEffective, check_effective_origins

if TYPE_CHECKING:
    from mergecraft.friend.hosted.models import Blocker, Effective, Pull

#: The word a row carries when the row runs if my-ci decides so at run time.
DECIDED_AT_RUN_TIME = "decided-at-run-time"
#: The word a row carries when the row always runs.
RUNS = "yes"
#: The code my-ci gives the blocker of a slot whose key is not stored.
MISSING_CREDENTIAL = "missing-credential"


def plan(effective: Effective, pull: Pull) -> dict[str, Any]:
    """Return the dispatch levels, first model per agent and the verifier row."""
    del pull  # validated by the request model; the opening pull request decides no row
    config_agents = check_effective_origins(effective)
    roles = {
        str(name): (effective_roster_role(str(name), entry) or "").lower()
        for name, entry in config_agents.items()
        if isinstance(entry, Mapping)
    }
    reviewers = [
        (str(name), entry) for name, entry in config_agents.items() if _is(roles, name, "reviewer")
    ]
    verifier = next(
        (
            (str(name), entry)
            for name, entry in config_agents.items()
            if _is(roles, name, "verifier")
        ),
        None,
    )
    nodes = [AfterEdge(name=str(name), after=_after(entry)) for name, entry in reviewers]
    try:
        groups = ordered_level_groups(nodes, names_in_order=[name for name, _entry in reviewers])
    except RosterGraphError as exc:
        raise BadEffective(str(exc)) from None
    by_name = {str(name): entry for name, entry in reviewers}
    levels = [[_row(name, by_name[name], effective) for name in group] for group in groups]
    return {
        "levels": levels,
        "verifier": None if verifier is None else _row(str(verifier[0]), verifier[1], effective),
    }


def _is(roles: Mapping[str, str], name: str, role: str) -> bool:
    return roles.get(str(name)) == role


def _after(entry: Mapping[str, Any]) -> str | None:
    after = entry.get("after")
    return None if after is None else str(after)


def _row(name: str, entry: Mapping[str, Any], effective: Effective) -> dict[str, Any]:
    chain = entry.get("modelChain")
    slugs = [str(slug) for slug in chain] if isinstance(chain, list) else []
    lens = entry.get("lens")
    triggers = entry.get("triggers")
    origin = effective.origins.agents.get(name, "base")
    return {
        "agent": name,
        "origin": origin,
        "lens": None if lens is None else str(lens),
        "required": bool(entry.get("required", False)),
        "firstModel": slugs[0] if slugs else None,
        "credential": _credential(name, origin, effective.blockers),
        "runs": DECIDED_AT_RUN_TIME if lens is not None and triggers else RUNS,
    }


def _credential(name: str, origin: str, blockers: Sequence[Blocker]) -> str:
    """Return the first slot's key state, as ``view`` reports it.

    The binding cannot say: my-ci writes a private variable name into
    ``credentialEnv``, never the stored name ``secretNames`` lists. my-ci reports
    each slot whose key is not stored as a blocker, so no blocker means stored.
    """
    if origin != "my-ci":
        return "not-applicable"
    missing = any(
        blocker.code == MISSING_CREDENTIAL and blocker.agent == name and blocker.slot == 0
        for blocker in blockers
    )
    return "missing" if missing else "stored"


__all__ = ["DECIDED_AT_RUN_TIME", "MISSING_CREDENTIAL", "RUNS", "plan"]
