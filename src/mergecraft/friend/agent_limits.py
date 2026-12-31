"""The value limits of one roster entry, shared by the edit operation and the save check."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mergecraft.agents.lenses import load_lens_catalog

if TYPE_CHECKING:
    from collections.abc import Mapping

#: ``timeoutS`` upper bound, as :mod:`docs.agent-roster` documents it.
MAX_TIMEOUT_S = 900
_LIMITED_FIELDS = ("timeoutS", "required", "lens")


def field_problem(field: str, value: Any) -> str | None:
    """Return why *value* is refused for *field*, or ``None`` when it is accepted.

    An absent ``timeoutS`` or ``lens`` is ``None``, which is always accepted.
    """
    if field == "required":
        return None if isinstance(value, bool) else "required must be a boolean"
    if value is None:
        return None
    if field == "timeoutS":
        whole = isinstance(value, int) and not isinstance(value, bool)
        if not whole or not 1 <= value <= MAX_TIMEOUT_S:
            return f"timeoutS must be an integer between 1 and {MAX_TIMEOUT_S}"
    elif field == "lens" and str(value) not in load_lens_catalog().all_lens_ids:
        return "unknown lens, choose a lens from the catalog"
    return None


def entry_problems(entry: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Return ``(field, message)`` for each limited field of *entry* that is refused."""
    problems = [
        (name, field_problem(name, entry[name])) for name in _LIMITED_FIELDS if name in entry
    ]
    return [(name, message) for name, message in problems if message is not None]


__all__ = ["MAX_TIMEOUT_S", "entry_problems", "field_problem"]
