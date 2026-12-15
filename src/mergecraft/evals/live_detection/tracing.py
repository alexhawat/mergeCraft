"""Optional Logfire EU tracing (skipped without ``LOGFIRE_TOKEN``)."""

from __future__ import annotations

import os


def maybe_configure_logfire() -> None:
    token = os.environ.get("LOGFIRE_TOKEN", "").strip()
    if not token:
        return
    try:
        import logfire
    except ImportError:
        return
    logfire.configure(
        token=token,
        send_to_logfire="if-token-present",
        advanced=logfire.AdvancedOptions(base_url="https://logfire-eu.pydantic.dev"),
    )


__all__ = ["maybe_configure_logfire"]
