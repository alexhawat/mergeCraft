"""Call the packet approval gate from tests across the accepted-verdict change.

``decide_approval``'s packet overload gained a required ``accepted_verdict``
keyword. Tests that drive it directly need the keyword after that change and
must still run (and stay green) before it. :func:`packet_approval` passes the
keyword only when the shipped signature declares it, and builds the verdict
lazily so a revision without ``AcceptedVerdict`` still imports.
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mergecraft.evidence.packet import MergeEvidencePacket


def accepted_verdict(
    commit_sha: str | None,
    verdict: str = "approve",
) -> Any:
    """Build an ``AcceptedVerdict`` bound to ``commit_sha``."""
    from mergecraft.agents.gates import AcceptedVerdict

    return AcceptedVerdict(verdict=verdict, commit_sha=commit_sha)


def packet_approval(
    packet: MergeEvidencePacket,
    *,
    run_succeeded: bool,
    tier: Any,
    verdict: str | None = "approve",
    commit_sha: str | None = None,
) -> Any:
    """Return the packet overload's decision, supplying the accepted verdict when supported.

    Args:
        packet: The evidence packet to judge.
        run_succeeded: The run's completion input.
        tier: The trust tier input.
        verdict: ``"approve"``, ``"request_changes"`` or ``None`` (no accepted verdict).
        commit_sha: The commit the verdict is bound to; defaults to the packet's
            reviewed head, which is what a real accepted verdict on this run carries.

    Returns:
        The packet ``Decision`` row.
    """
    from mergecraft.agents import gates

    kwargs: dict[str, Any] = {"run_succeeded": run_succeeded, "tier": tier}
    if "accepted_verdict" in inspect.signature(gates.decide_approval).parameters:
        bound = packet.reviewed_head_sha if commit_sha is None else commit_sha
        kwargs["accepted_verdict"] = None if verdict is None else accepted_verdict(bound, verdict)
    return gates.decide_approval(packet, **kwargs)
