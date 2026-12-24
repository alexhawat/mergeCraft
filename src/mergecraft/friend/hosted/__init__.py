"""The hosted editor: a Unix-socket server and a stateless compute API.

A host such as my-ci embeds the editor page in a sandboxed frame and reaches
this package over the socket. Nothing here is imported by the loopback app.
"""

from __future__ import annotations

#: The number both this package and the host's editor API speak. Contract 2 adds
#: the reviewer shape, the catalog and the run plan.
CONTRACT_VERSION = 2

#: The my-ci agent-API contracts the **laptop** editor accepts. Hosted mode is
#: not widened: it still requires exactly :data:`CONTRACT_VERSION`. A laptop
#: connected to a my-ci that speaks contract 1 sends it contract 1's shapes
#: only, and refuses a draft contract 1 cannot store rather than losing it.
MY_CI_CONTRACTS = frozenset({1, 2})

__all__ = ["CONTRACT_VERSION", "MY_CI_CONTRACTS"]
