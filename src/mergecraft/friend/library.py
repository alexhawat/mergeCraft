"""Saved pipelines on this machine: naming, storage and apply (spec §10).

A library entry holds only the roster keys ``pipeline_keys`` returns. Every
write goes through that function, so a credential, a trust setting or a path can
never reach the library file. Reads are strict: a file that carries any other
key is refused instead of being silently reduced.
"""

from __future__ import annotations

import copy
import hashlib
import os
import re
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from mergecraft.config.yaml_unique import (
    DuplicateKeyError,
    YamlLimitError,
    safe_load_unique,
)
from mergecraft.friend.agent_limits import entry_problems

#: The name pattern spec §2 fixes for a library entry.
NAME_PATTERN = r"^[a-z0-9][a-z0-9-]{0,62}$"
_NAME_RE = re.compile(NAME_PATTERN)
#: A library file larger than this is refused when read.
MAX_LIBRARY_FILE_BYTES = 256 * 1024
#: The top-level keys a pipeline keeps verbatim.
_VERBATIM_KEYS = ("agents", "models", "modelFallbacks", "allowFallback", "modelPin")
#: The per-row provider fields a pipeline keeps.
_PROVIDER_FIELDS = ("label", "harness")


class LibraryError(Exception):
    """A library operation refused; ``status`` and ``code`` decide the answer."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class UnknownTemplate(KeyError):
    """Raised when a template id is not one of the four shipped templates."""


def default_library_dir() -> Path:
    """Return the directory saved pipelines live in when ``--library-dir`` is not given."""
    return Path.home() / ".config" / "mergecraft" / "pipelines"


def valid_name(name: str) -> bool:
    """Return whether *name* is a legal library entry name."""
    return isinstance(name, str) and _NAME_RE.match(name) is not None


def pipeline_keys(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return a deep copy of the roster keys of *document* (spec §10.2)."""
    result: dict[str, Any] = {}
    for key in _VERBATIM_KEYS:
        if key in document:
            result[key] = copy.deepcopy(document[key])

    review = document.get("review")
    if isinstance(review, Mapping) and "rosterRequired" in review:
        result["review"] = {"rosterRequired": copy.deepcopy(review["rosterRequired"])}

    providers = document.get("providers")
    if isinstance(providers, list):
        rows: list[dict[str, Any]] = []
        for row in providers:
            if not isinstance(row, Mapping):
                continue
            rows.append(
                {field: copy.deepcopy(row[field]) for field in _PROVIDER_FIELDS if field in row}
            )
        result["providers"] = rows
    return result


def _entry_path(directory: Path, name: str, *, must_exist: bool) -> Path:
    if not valid_name(name):
        raise LibraryError(400, "invalid-name", f"invalid pipeline name {name!r}")
    base = Path(directory).resolve()
    candidate = os.path.normpath(os.path.join(str(base), f"{name}.yaml"))
    prefix = str(base) if base == Path(base.anchor) else str(base) + os.sep
    if not candidate.startswith(prefix):
        raise LibraryError(400, "invalid-name", "the name escapes the library directory")
    path = Path(candidate)
    if path.is_symlink():
        raise LibraryError(400, "symlink", "a symlink is not a library entry")
    if must_exist and not path.is_file():
        raise LibraryError(404, "not-found", f"no saved pipeline named {name!r}")
    return path


def load(name: str, *, directory: Path) -> dict[str, Any]:
    """Read one pipeline and refuse anything that is not exactly a pipeline."""
    path = _entry_path(directory, name, must_exist=True)
    try:
        size = path.stat().st_size
    except OSError:
        raise LibraryError(422, "unreadable", "the pipeline could not be read") from None
    if size > MAX_LIBRARY_FILE_BYTES:
        raise LibraryError(422, "too-large", "the pipeline file is larger than 256 KiB")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise LibraryError(422, "unreadable", "the pipeline could not be read") from None
    try:
        parsed = safe_load_unique(text)
    except DuplicateKeyError:
        raise LibraryError(422, "not-a-pipeline", "the pipeline contains a duplicate key") from None
    except YamlLimitError:
        raise
    except yaml.YAMLError:
        raise LibraryError(422, "not-a-pipeline", "the pipeline could not be parsed") from None
    if not isinstance(parsed, Mapping):
        raise LibraryError(422, "not-a-pipeline", "a pipeline must be a mapping")
    _agent_entries(parsed)
    canonical = pipeline_keys(parsed)
    if dict(parsed) != canonical:
        extras = _extra_keys(parsed, canonical)
        named = ", ".join(extras) if extras else "non-roster content"
        raise LibraryError(
            422,
            "not-a-pipeline",
            f"a saved pipeline carries roster keys only; refused extra keys: {named}",
        )
    return copy.deepcopy(canonical)


def _extra_keys(parsed: Mapping[str, Any], canonical: Mapping[str, Any]) -> list[str]:
    extras: list[str] = [str(key) for key in parsed if key not in canonical]
    review = parsed.get("review")
    if isinstance(review, Mapping):
        extras.extend(f"review.{key}" for key in review if key != "rosterRequired")
    providers = parsed.get("providers")
    if isinstance(providers, list):
        for index, row in enumerate(providers):
            if not isinstance(row, Mapping):
                continue
            extras.extend(f"providers[{index}].{key}" for key in row if key not in _PROVIDER_FIELDS)
    return extras


def _agent_entries(document: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    agents = document.get("agents", {})
    if not isinstance(agents, Mapping):
        raise LibraryError(422, "invalid-document", "agents must be a mapping")
    if any(not isinstance(entry, Mapping) for entry in agents.values()):
        raise LibraryError(422, "invalid-document", "agent entries must be mappings")
    return list(agents.values())


def entry_version(name: str, *, directory: Path) -> str:
    """Return the digest for a bounded, confined entry, or the missing-file version."""
    path = _entry_path(directory, name, must_exist=False)
    if path.exists() and not path.is_file():
        raise LibraryError(422, "unreadable", "the pipeline is not a regular file")
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_LIBRARY_FILE_BYTES + 1)
    except FileNotFoundError:
        return ""
    except OSError:
        raise LibraryError(422, "unreadable", "the pipeline could not be read") from None
    if len(data) > MAX_LIBRARY_FILE_BYTES:
        raise LibraryError(422, "too-large", "the pipeline file is larger than 256 KiB")
    return hashlib.sha256(data).hexdigest()


def save(
    name: str,
    document: Mapping[str, Any],
    *,
    directory: Path,
    expected_version: str | None = None,
    conditional: bool = False,
) -> Path:
    """Write ``pipeline_keys(document)`` as ``<name>.yaml`` atomically, mode 0600."""
    path, _ = save_with_version(
        name,
        document,
        directory=directory,
        expected_version=expected_version,
        conditional=conditional,
    )
    return path


def save_with_version(
    name: str,
    document: Mapping[str, Any],
    *,
    directory: Path,
    expected_version: str | None,
    conditional: bool,
) -> tuple[Path, str]:
    """Return the version actually written, even if another editor writes immediately."""
    path = _entry_path(directory, name, must_exist=False)
    for entry in _agent_entries(document):
        problems = entry_problems(entry)
        if problems:
            raise LibraryError(422, "invalid-document", problems[0][1])
    library_directory = path.parent
    created = not library_directory.exists()
    library_directory.mkdir(parents=True, exist_ok=True)
    if created:
        library_directory.chmod(0o700)
    payload = yaml.safe_dump(pipeline_keys(document), sort_keys=False, default_flow_style=False)
    if conditional and expected_version != entry_version(name, directory=directory):
        raise LibraryError(409, "stale-library", "The saved pipeline changed. Review it again.")
    _write_atomically(path, payload)
    return path, hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _write_atomically(path: Path, text: str) -> None:
    """Replace *path* through a sibling temp file so a reader never sees a truncation."""
    tmp_fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        tmp_path.chmod(0o600)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def delete(name: str, *, directory: Path) -> None:
    """Remove one library entry; a missing entry is a 404."""
    path = _entry_path(directory, name, must_exist=True)
    try:
        path.unlink()
    except OSError:
        raise LibraryError(422, "unwritable", "the pipeline could not be removed") from None


def list_entries(*, directory: Path) -> list[dict[str, Any]]:
    """Return the library's entries as ``{name, modified, pipeline, error}``, sorted by name.

    An entry that cannot be read has an empty pipeline and says why in ``error``;
    it never hides the others.
    """
    library_directory = Path(directory)
    if not library_directory.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in library_directory.iterdir():
        if path.suffix != ".yaml" or path.is_symlink() or not path.is_file():
            continue
        if not valid_name(path.stem):
            continue
        error: str | None = None
        try:
            pipeline = load(path.stem, directory=library_directory)
        except (LibraryError, YamlLimitError) as exc:
            pipeline, error = {}, exc.message
        modified = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat()
        rows.append({"name": path.stem, "modified": modified, "pipeline": pipeline, "error": error})
    rows.sort(key=lambda row: str(row["name"]))
    return rows


def apply(target_document: Mapping[str, Any], pipeline: Mapping[str, Any]) -> dict[str, Any]:
    """Replace the roster keys of *target_document* with *pipeline*'s."""
    result: dict[str, Any] = copy.deepcopy(dict(target_document))
    for key in _VERBATIM_KEYS:
        if key in pipeline:
            result[key] = copy.deepcopy(pipeline[key])
        else:
            result.pop(key, None)

    pipeline_review = pipeline.get("review")
    target_review = result.get("review")
    review: dict[str, Any] = (
        copy.deepcopy(dict(target_review)) if isinstance(target_review, Mapping) else {}
    )
    if isinstance(pipeline_review, Mapping) and "rosterRequired" in pipeline_review:
        review["rosterRequired"] = copy.deepcopy(pipeline_review["rosterRequired"])
    else:
        review.pop("rosterRequired", None)
    if review:
        result["review"] = review
    else:
        result.pop("review", None)

    # Providers merge rather than replace: an existing row keeps its envIndex and
    # every other field (spec §10.2). A row the target lacks is reported by
    # ``missing_providers`` and never added here.
    return result


def missing_providers(target_document: Mapping[str, Any], pipeline: Mapping[str, Any]) -> list[str]:
    """Return the pipeline's provider labels the target does not register."""

    def labels(document: Mapping[str, Any]) -> dict[str, str]:
        rows = document.get("providers")
        if not isinstance(rows, list):
            return {}
        return {
            str(row.get("label", "")).lower(): str(row.get("label", ""))
            for row in rows
            if isinstance(row, Mapping) and row.get("label")
        }

    target = labels(target_document)
    wanted = labels(pipeline)
    return [label for key, label in wanted.items() if key not in target]


__all__ = [
    "MAX_LIBRARY_FILE_BYTES",
    "NAME_PATTERN",
    "LibraryError",
    "UnknownTemplate",
    "apply",
    "default_library_dir",
    "delete",
    "list_entries",
    "load",
    "missing_providers",
    "pipeline_keys",
    "save",
    "save_with_version",
    "valid_name",
]
