"""Strict YAML loading for config files: duplicate mapping keys are an error (#1250)."""

from __future__ import annotations

from typing import Any

import yaml
from yaml.constructor import ConstructorError

#: A decoded editor document may expand to at most this many units once aliases
#: are expanded, where a scalar costs one plus its length. The limit keeps an
#: anchored document from turning a small text into a huge answer or serialised
#: response: ``safe_load_unique`` shares anchored nodes, so the expanded size --
#: not the text's -- decides what every later traversal costs.
MAX_EXPANDED_UNITS = 4 * 1024 * 1024

#: The fixed refusal message for an over-limit or self-referencing document (D2).
YAML_LIMIT_MESSAGE = "the document is too large or references itself"


class YamlLimitError(ValueError):
    """Raised when a YAML document passes the expansion limit or references itself."""

    def __init__(self, message: str = YAML_LIMIT_MESSAGE) -> None:
        super().__init__(message)
        self.message = message


class ConfigParseError(ValueError):
    """A config file exists but cannot be parsed; runs map this to ``configuration_error``."""


class DuplicateKeyError(yaml.YAMLError):
    """A mapping repeats a key; ``str()`` carries the key and line, never values."""

    def __init__(self, key: object, line: int) -> None:
        super().__init__(f"duplicate key {key!r} at line {line}")


def _expanded_units(value: Any, limit: int = MAX_EXPANDED_UNITS) -> int | None:
    """Return the expanded size of *value*, or ``None`` when it contains a cycle."""
    memo: dict[int, int] = {}
    visiting: set[int] = set()

    def count(node: Any) -> int:
        if isinstance(node, str):
            return 1 + len(node)
        if not isinstance(node, (dict, list)):
            return 1
        identity = id(node)
        if identity in visiting:
            return -1
        if identity in memo:
            return memo[identity]
        visiting.add(identity)
        total = 1
        if isinstance(node, dict):
            children = [item for pair in node.items() for item in pair]
        else:
            children = list(node)
        for child in children:
            child_total = count(child)
            if child_total < 0:
                return -1
            total += child_total
            if total > limit:
                break
        visiting.discard(identity)
        memo[identity] = total
        return total

    try:
        total = count(value)
    except RecursionError:
        return None
    return None if total < 0 else total


def check_yaml_limits(value: Any) -> None:
    """Refuse a decoded YAML value that expands past the limit or references itself."""
    expanded = _expanded_units(value)
    if expanded is None or expanded > MAX_EXPANDED_UNITS:
        raise YamlLimitError


class UniqueKeySafeLoader(yaml.SafeLoader):
    """``SafeLoader`` that rejects duplicate keys in any mapping, at any depth.

    PyYAML keeps the last value for a repeated key, so a second ``shell:`` line
    could silently override the first. The error names the key and line but
    never the values, which may carry credentials.
    """

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[Any] = set()
        for key_node, _value_node in node.value:
            try:
                key = self.construct_object(key_node, deep=True)
                hash(key)
            except (TypeError, ConstructorError):
                continue  # let the base class report unhashable / bad keys
            if key in seen:
                raise DuplicateKeyError(key, key_node.start_mark.line + 1)
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def safe_load_unique(text: str) -> Any:
    """Parse *text* with :class:`UniqueKeySafeLoader` (YAML 1.1 safe subset).

    The decoded value is refused when its aliases would expand past
    :data:`MAX_EXPANDED_UNITS` or when it references itself.
    """
    loader = UniqueKeySafeLoader(text)
    try:
        value = loader.get_single_data()
    finally:
        loader.dispose()
    check_yaml_limits(value)
    return value


__all__ = [
    "MAX_EXPANDED_UNITS",
    "YAML_LIMIT_MESSAGE",
    "ConfigParseError",
    "DuplicateKeyError",
    "UniqueKeySafeLoader",
    "YamlLimitError",
    "check_yaml_limits",
    "safe_load_unique",
]
