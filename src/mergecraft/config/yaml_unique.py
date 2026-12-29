"""Bounded YAML loading for documents mergeCraft does not ship itself.

Nesting depth and expanded size are checked on the composed node graph, before
any value is built, so a short document can neither exhaust the stack nor grow
through aliases and merge keys. Everything that keeps a document from loading is
a :class:`YamlLoadError`, which is a :class:`ConfigParseError`.

Exports:
    safe_load_unique: Load a config document; a repeated mapping key is an error (#1250).
    safe_load_bounded: The same bounds; a repeated key keeps its last value.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import yaml
from yaml.constructor import ConstructorError

if TYPE_CHECKING:
    from pathlib import Path

#: A document may expand to at most this many units once aliases and merge keys
#: are expanded, where a scalar costs one plus its length. Anchored nodes are
#: shared, so the expanded size -- not the text's -- decides what building the
#: value and every later traversal cost.
MAX_EXPANDED_UNITS = 4 * 1024 * 1024

#: Collections may nest this deep, counting the collections behind an alias.
#: Settings are a few levels deep; the bound keeps every recursive step far from
#: the interpreter's recursion limit.
MAX_YAML_DEPTH = 64

# Count the entire literal before PyYAML strips separators or converts bases.
# Even a hexadecimal integer of this length renders in fewer than 640 decimal
# digits (the smallest nonzero Python decimal conversion limit).
MAX_INTEGER_LENGTH = 512

#: The fixed refusal message for an over-limit or self-referencing document (D2).
YAML_LIMIT_MESSAGE = "the document is too large or references itself"
#: The fixed refusal message for a document nested past :data:`MAX_YAML_DEPTH`.
YAML_DEPTH_MESSAGE = "the document nests too deeply"
#: The fixed message an editor shows for any other document that cannot be loaded.
YAML_INVALID_MESSAGE = "the document is not valid YAML"


class ConfigParseError(ValueError):
    """A config file exists but cannot be parsed; runs map this to ``configuration_error``."""


class YamlLoadError(ConfigParseError, yaml.YAMLError):
    """A YAML document that cannot be loaded; the text names no value.

    Attributes:
        reason: The parser error's type, or the fixed message of a limit.
        position: ``" at line L, column C"``, or empty when it is not known.
        source: The file the document came from, when the caller named one.
    """

    source: Path | str | None = None

    def __init__(self, reason: str, position: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.position = position

    def __str__(self) -> str:
        if self.source is None:
            return f"{self.reason}{self.position}"
        return f"config parse error: {self.source} ({self.reason}){self.position}"


class YamlLimitError(YamlLoadError):
    """Raised when a YAML document passes a depth or size limit or references itself."""

    def __init__(self, message: str = YAML_LIMIT_MESSAGE) -> None:
        super().__init__(message)
        self.message = message


class DuplicateKeyError(YamlLoadError):
    """A mapping repeats a key; ``str()`` carries the key and line, never values."""

    def __init__(self, key: object, line: int) -> None:
        super().__init__(f"duplicate key {key!r} at line {line}")


def _load_error(exc: Exception, mark: yaml.Mark | None) -> YamlLoadError:
    """Describe *exc* by its type and *mark* only; its own text may quote the document."""
    position = f" at line {mark.line + 1}, column {mark.column + 1}" if mark is not None else ""
    return YamlLoadError(type(exc).__name__, position)


def _integer_error(node: yaml.Node) -> YamlLoadError:
    mark = node.start_mark
    position = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
    return YamlLoadError("integer literal is too long", position)


def _check_limits(root: yaml.Node) -> None:
    """Refuse a node graph that expands past a limit, nests too deep or contains itself.

    An alias can only name an earlier node, so the memo is filled in document
    order and the recursion is never deeper than the composed nesting.
    """
    measured: dict[int, tuple[int, int]] = {}
    visiting: set[int] = set()

    def measure(node: yaml.Node) -> tuple[int, int]:
        """Return the expanded units of *node* and how many collections it nests."""
        if isinstance(node, yaml.ScalarNode):
            if node.tag == "tag:yaml.org,2002:int" and len(node.value) > MAX_INTEGER_LENGTH:
                raise _integer_error(node)
            try:
                node.value.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise _load_error(exc, node.start_mark) from None
            return 1 + len(node.value), 0
        identity = id(node)
        if identity in visiting:
            raise YamlLimitError
        if identity in measured:
            return measured[identity]
        visiting.add(identity)
        children = (
            [item for pair in node.value for item in pair]
            if isinstance(node, yaml.MappingNode)
            else node.value
        )
        units, depth = 1, 0
        for child in children:
            child_units, child_depth = measure(child)
            units += child_units
            depth = max(depth, child_depth)
            if units > MAX_EXPANDED_UNITS:
                raise YamlLimitError
        if depth >= MAX_YAML_DEPTH:
            raise YamlLimitError(YAML_DEPTH_MESSAGE)
        visiting.discard(identity)
        measured[identity] = (units, depth + 1)
        return measured[identity]

    measure(root)


class BoundedSafeLoader(yaml.SafeLoader):
    """``SafeLoader`` with the document limits; every failure is a :class:`YamlLoadError`."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._open_collections = 0

    def _enter_collection(self) -> None:
        self._open_collections += 1
        if self._open_collections > MAX_YAML_DEPTH:
            raise YamlLimitError(YAML_DEPTH_MESSAGE)

    def compose_sequence_node(self, anchor: Any) -> yaml.SequenceNode:
        self._enter_collection()
        node = super().compose_sequence_node(anchor)
        self._open_collections -= 1
        return node

    def compose_mapping_node(self, anchor: Any) -> yaml.MappingNode:
        self._enter_collection()
        node = super().compose_mapping_node(anchor)
        self._open_collections -= 1
        return node

    def construct_document(self, node: yaml.Node) -> Any:
        _check_limits(node)
        return super().construct_document(node)

    def construct_object(self, node: yaml.Node, deep: bool = False) -> Any:
        try:
            value = super().construct_object(node, deep=deep)
            # Other bases can expand beyond the limit when a writer emits decimal.
            if isinstance(value, int) and len(str(value)) > MAX_INTEGER_LENGTH:
                raise _integer_error(node)
            return value
        except (yaml.YAMLError, RecursionError):
            raise
        except Exception as exc:
            # A scalar its tag cannot represent fails inside PyYAML's own
            # converters, each with a different exception and without a position.
            raise _load_error(exc, node.start_mark) from None


class UniqueKeySafeLoader(BoundedSafeLoader):
    """:class:`BoundedSafeLoader` that rejects duplicate keys in any mapping, at any depth.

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


def _load(loader_class: type[BoundedSafeLoader], text: str, source: Path | str | None) -> Any:
    try:
        loader = loader_class(text)
        try:
            return loader.get_single_data()
        finally:
            loader.dispose()
    except YamlLoadError as exc:
        error = exc
    except RecursionError:
        error = YamlLimitError(YAML_DEPTH_MESSAGE)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
        error = _load_error(exc, mark)
    error.source = source
    raise error from None


def safe_load_unique(text: str, *, source: Path | str | None = None) -> Any:
    """Parse *text* with :class:`UniqueKeySafeLoader` (YAML 1.1 safe subset).

    A document that cannot be loaded, nests past :data:`MAX_YAML_DEPTH`, expands
    past :data:`MAX_EXPANDED_UNITS` or references itself is a
    :class:`YamlLoadError`. *source* is the file the error names.
    """
    return _load(UniqueKeySafeLoader, text, source)


def safe_load_bounded(text: str) -> Any:
    """Parse *text* like :func:`safe_load_unique`, but a repeated key keeps its last value.

    For formats mergeCraft does not define, or whose duplicates were always accepted.
    """
    return _load(BoundedSafeLoader, text, None)


__all__ = [
    "MAX_EXPANDED_UNITS",
    "MAX_INTEGER_LENGTH",
    "MAX_YAML_DEPTH",
    "YAML_DEPTH_MESSAGE",
    "YAML_INVALID_MESSAGE",
    "YAML_LIMIT_MESSAGE",
    "BoundedSafeLoader",
    "ConfigParseError",
    "DuplicateKeyError",
    "UniqueKeySafeLoader",
    "YamlLimitError",
    "YamlLoadError",
    "safe_load_bounded",
    "safe_load_unique",
]
