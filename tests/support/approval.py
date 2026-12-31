"""Call the packet approval gate with the accepted verdict it now requires.

``decide_approval``'s packet overload requires an ``accepted_verdict`` keyword.
:func:`packet_approval` supplies an ``approve`` bound to the packet's reviewed
head by default, so a test whose point is elsewhere keeps its historical
assertion; pass ``verdict=None`` to exercise the no-accepted-verdict branch.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from mergecraft.evidence.packet import MergeEvidencePacket


def accepted_verdict(
    commit_sha: str | None,
    verdict: Literal["approve", "request_changes"] = "approve",
) -> Any:
    """Build an ``AcceptedVerdict`` bound to ``commit_sha``."""
    from mergecraft.agents.gates import AcceptedVerdict

    return AcceptedVerdict(verdict=verdict, commit_sha=commit_sha)


def packet_approval(
    packet: MergeEvidencePacket,
    *,
    run_succeeded: bool,
    tier: Any,
    verdict: Literal["approve", "request_changes"] | None = "approve",
    commit_sha: str | None = None,
) -> Any:
    """Return the packet overload's decision with an accepted verdict supplied.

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

    # These synthetic packet tests isolate the other approval conditions.
    # Supply an empty scope with an observed read only when the fixture omitted it.
    from mergecraft.evidence.coverage import account_coverage

    if packet.coverage is None:
        packet = packet.model_copy(
            update={"coverage": account_coverage(authoritative_diff="", added_lines=(0, 0))}
        )
    bound = packet.reviewed_head_sha if commit_sha is None else commit_sha
    return gates.decide_approval(
        packet,
        run_succeeded=run_succeeded,
        tier=tier,
        accepted_verdict=None if verdict is None else accepted_verdict(bound, verdict),
    )


def record_read_evidence(ctx: Any) -> None:
    """Give a synthetic run the read evidence a formal approval needs.

    A fixture that has no diff gets a one-hunk diff, and the diff is recorded as
    read in full, so a test about another approval condition is not held back by
    the changed-line coverage rule.
    """
    from pathlib import Path

    from mergecraft.evidence.trajectory import record_driver_read
    from mergecraft.mcp.tool_state import primary_repo_state
    from tests.support.publication import unified_diff

    repo = primary_repo_state(ctx.tool_state)
    if not repo.diff_path:
        path = Path(ctx.tmpdir) / "read-evidence.diff"
        path.write_text(unified_diff("src/read_evidence.py", start=1, count=1), encoding="utf-8")
        repo.diff_path = str(path)
    text = Path(repo.diff_path).read_text(encoding="utf-8")
    ctx.tool_state.coverage.delivered_diffs.setdefault(repo.diff_path, text)
    record_driver_read(ctx.tool_state, path=repo.diff_path, returned=text.splitlines())
