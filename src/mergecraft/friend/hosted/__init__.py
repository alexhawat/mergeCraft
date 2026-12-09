"""The hosted editor: a Unix-socket server and a stateless compute API.

A host such as my-ci embeds the editor page in a sandboxed frame and reaches
this package over the socket. Nothing here is imported by the loopback app.
"""

from __future__ import annotations

#: The number both this package and the host's editor API speak. Contract 2 adds
#: the reviewer shape, the catalog and the run plan.
CONTRACT_VERSION = 2

__all__ = ["CONTRACT_VERSION"]
