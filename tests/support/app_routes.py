"""Read an app's route table, including the prefixes of its included routers."""

from __future__ import annotations

from typing import Any

__all__ = ["route_table"]


def route_table(application: Any) -> list[tuple[list[str], str]]:
    """Return ``(methods, path)`` rows for *application*, include prefixes added."""
    rows: list[tuple[list[str], str]] = []

    def walk(routes: Any, prefix: str) -> None:
        for route in routes:
            context = getattr(route, "include_context", None)
            inner = getattr(route, "original_router", None)
            if inner is not None:
                walk(inner.routes, prefix + str(getattr(context, "prefix", "") or ""))
                continue
            methods = getattr(route, "methods", None)
            path = prefix + str(getattr(route, "path", "") or "")
            rows.append((["<mount>"], path) if methods is None else (sorted(methods), path))

    walk(application.routes, "")
    return sorted(rows, key=lambda item: (item[1], item[0]))
