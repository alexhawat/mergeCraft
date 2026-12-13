"""Merge-attention grade — human heuristic, not a merge gate (#1609).

Package-level type exports are deprecated. Import the same names from
`mergecraft.merge_attention.types` before the next major release.
"""

from mergecraft.merge_attention.types import (
    AXIS_ORDER,
    AttentionAxis,
    AttentionLevel,
    AxisVerdict,
    MergeAttentionSection,
    VerdictSource,
)

__all__ = [
    "AXIS_ORDER",
    "AttentionAxis",
    "AttentionLevel",
    "AxisVerdict",
    "MergeAttentionSection",
    "VerdictSource",
]
