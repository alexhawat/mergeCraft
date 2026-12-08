"""The local visual editor: a loopback FastAPI app and its browser page.

The server decides; the browser draws. Nothing in this package reaches a
network interface other than ``127.0.0.1`` and every ``/api/`` request carries
the session token (see ``guard.py``).
"""

from __future__ import annotations

__all__: list[str] = []
