"""The stateless compute router (spec §3.3).

Every route is a pure function of its request body and the installed code. The
package reads no repository, starts no subprocess and keeps nothing between
requests.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

import mergecraft
from mergecraft.friend.hosted import CONTRACT_VERSION

router = APIRouter()

#: The CPU-bound work one POST may spend; a miss is ``504 compute-timeout``.
COMPUTE_DEADLINE_SECONDS = 5.0

#: The compute features this contract answers, in the host's order.
FEATURES: tuple[str, ...] = ("check", "edit", "view", "route", "stages")


@router.get("/meta")
def meta() -> dict[str, Any]:
    """Return the contract number, the mergecraft version and the features."""
    return {
        "contract": CONTRACT_VERSION,
        "version": mergecraft.__version__,
        "features": list(FEATURES),
    }


__all__ = ["COMPUTE_DEADLINE_SECONDS", "FEATURES", "meta", "router"]
