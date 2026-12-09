"""The hosted editor: a Unix-socket server and a stateless compute API.

A host such as my-ci embeds the editor page in a sandboxed frame and reaches
this package over the socket. Nothing here is imported by the loopback app.
"""

from __future__ import annotations

#: The number both this package and the host's editor API speak.
CONTRACT_VERSION = 1

__all__ = ["CONTRACT_VERSION"]
