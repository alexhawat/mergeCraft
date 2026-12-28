"""Say what is wrong in an invalid config without repeating a value from it.

A mistyped key can hold a credential, so a report names the file, the key and
the reason only. pydantic's own text prints the rejected value.

Exports:
    config_error_lines: One line per problem, for a terminal or a log.
    config_error_text: The same lines as one message.
    note_config_files: Remember which files a rejected config was read from.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

import yaml

from mergecraft.config.yaml_unique import safe_load_unique

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic import ValidationError

_FILES_ATTRIBUTE: Final = "mergecraft_config_files"

# pydantic writes these messages from the schema alone. A message of any other
# type can hold the rejected value (a validator's own text, a bad union tag).
_SCHEMA_ONLY_TYPES: Final[frozenset[str]] = frozenset(
    {
        "bool_parsing",
        "bool_type",
        "dict_type",
        "enum",
        "extra_forbidden",
        "float_parsing",
        "float_type",
        "greater_than",
        "greater_than_equal",
        "int_from_float",
        "int_parsing",
        "int_type",
        "less_than",
        "less_than_equal",
        "list_type",
        "literal_error",
        "missing",
        "model_type",
        "string_pattern_mismatch",
        "string_type",
        "tuple_type",
    }
)


def note_config_files(exc: ValidationError, files: Sequence[Path]) -> None:
    """Record on *exc* the files the rejected config was read from, lowest first."""
    setattr(exc, _FILES_ATTRIBUTE, tuple(files))


def _printable(text: str) -> str:
    """Escape line breaks and control characters: a problem stays on one line."""
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in text)


def _reason(kind: str, message: str) -> str:
    if kind in _SCHEMA_ONLY_TYPES:
        return f"{message} ({kind})"
    return f"value not accepted ({kind}); see docs/config-reference.md"


def _read(path: Path) -> Any:
    try:
        return safe_load_unique(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return None


def _depth(document: Any, location: tuple[int | str, ...]) -> int:
    """Return how many leading parts of *location* exist in *document*."""
    for index, part in enumerate(location):
        try:
            document = document[part]
        except (IndexError, KeyError, TypeError):
            return index
    return len(location)


def _source_of(location: tuple[int | str, ...], documents: list[tuple[Path, Any]]) -> str:
    """Return the file that sets *location*; the last one that does wins, as in the merge."""
    if not documents:
        return ""
    path, _ = max(reversed(documents), key=lambda item: _depth(item[1], location))
    return f"{path}: "


def config_error_lines(exc: ValidationError, files: Sequence[Path] | None = None) -> list[str]:
    """Return one ``<file>: <key path>: <reason>`` line per problem, never a value.

    Args:
        exc (ValidationError): The rejected settings.
        files (Sequence[Path] | None): The files they came from, lowest precedence
            first. Default: what :func:`note_config_files` recorded.

    Returns:
        list[str]: The lines. A problem outside a config file names the settings
            group instead of a file.
    """
    sources = getattr(exc, _FILES_ATTRIBUTE, ()) if files is None else files
    documents = [(path, _read(path) if len(sources) > 1 else None) for path in sources]
    group = "" if documents or exc.title == "RepoSettings" else f"{exc.title}: "
    lines = [
        f"{group}{_source_of(error['loc'], documents)}"
        f"{'.'.join(map(str, error['loc'])) or '<root>'}: {_reason(error['type'], error['msg'])}"
        for error in exc.errors(include_input=False, include_context=False, include_url=False)
    ]
    return [_printable(line) for line in dict.fromkeys(lines)]


def config_error_text(exc: ValidationError, files: Sequence[Path] | None = None) -> str:
    """Return :func:`config_error_lines` as one message, a line per problem."""
    return "\n".join(f"config validation failed: {line}" for line in config_error_lines(exc, files))


__all__ = ["config_error_lines", "config_error_text", "note_config_files"]
