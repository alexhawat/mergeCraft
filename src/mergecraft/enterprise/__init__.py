"""Enterprise runtime controls for self-hosted and air-gapped deployments (#381).

Exports:
    certificates: Custom CA and certificate handling.
    controls: Nested ``enterprise:`` settings block.
    proxy: Enterprise HTTP(S) proxy configuration.
    residency: Data-residency enforcement.
    runtime: Bind settings into process enforcement (proxy, CA, telemetry).
    telemetry: Configurable telemetry with opt-out and off modes.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from types import ModuleType

    from mergecraft.enterprise import certificates, controls, proxy, residency, runtime, telemetry

__all__ = [
    "certificates",
    "controls",
    "proxy",
    "residency",
    "runtime",
    "telemetry",
]

_SUBMODULE_EXPORTS = frozenset(__all__)


def __getattr__(name: str) -> ModuleType:
    """Load an enterprise submodule on first access."""
    if name in _SUBMODULE_EXPORTS:
        return import_module(f"{__name__}.{name}")
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)


def __dir__() -> list[str]:
    """List public submodules without loading them."""
    return sorted(_SUBMODULE_EXPORTS.union(globals()))
