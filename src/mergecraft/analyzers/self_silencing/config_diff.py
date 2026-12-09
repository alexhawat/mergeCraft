"""Loosening edits to analyzer, linter and mergeCraft config — the config half (#942).

A PR can reduce the scrutiny applied to itself by editing config the analyzers read:
``analyzers.overrides.<id>.enabled: false`` in ``.mergecraft/config.yaml``, a ruff
``ignore``, an ESLint rule turned ``off``, a ``.gitleaksignore`` entry. This module
recognises those files by path, rebuilds the file's *old* text by reverse-applying the
diff's hunks to the head file (read through repo confinement, never through an
out-of-repo symlink), and reports **what loosened**. Pure tightening is not reported.

Module: mergecraft.analyzers.self_silencing.config_diff
Depends: mergecraft.analyzers.scope, mergecraft.utils.path_confinement, yaml, tomllib

Exports:
    Classes:
        ConfigChange — One loosening change in one config file.
    Functions:
        is_review_config_path — Whether a path is analyzer, linter or mergeCraft config.
        scan_config_changes — Report loosening edits to config files in a unified diff.
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from loguru import logger

from mergecraft.analyzers.scope import DiffHunk, iter_diff_hunks
from mergecraft.classify.review_config import is_review_config_path as _is_review_config_path
from mergecraft.config.settings import AnalyzersSettings, ReviewSettings
from mergecraft.review_policy.base_inputs import OPERATOR_INPUT_FILES
from mergecraft.utils.path_confinement import resolved_within_root

_MAX_CONFIG_BYTES = 512 * 1024
_MERGECRAFT_CONFIG = ".mergecraft/config.yaml"
#: The five base-pinned operator inputs, from the one resolver that owns the list: an
#: edit to any of them changes what later reviews are told, so each reports once.
_REVIEW_MEMORY_NAMES = frozenset(OPERATOR_INPUT_FILES)
_RUFF_NAMES = frozenset({"ruff.toml", ".ruff.toml"})
_ESLINT_STRUCTURED = frozenset({".eslintrc", ".eslintrc.json", ".eslintrc.yml", ".eslintrc.yaml"})
_IGNORE_FILES = frozenset({".gitleaksignore", ".semgrepignore", ".trivyignore"})
_SECURITY_CONFIG_NAMES = frozenset(
    {".gitleaks.toml", ".gitleaksignore", ".semgrepignore", ".trivyignore", ".bandit"}
)
_LOOSENING_LINE = re.compile(
    r"\b(ignore|ignores|exclude|skip|skips|disable|disabled|allowlist|off|nolint)\b|:\s*(0|false)\b",
    re.I,
)
_ESLINT_SECURITY_RULES = frozenset({"no-eval", "no-implied-eval", "no-new-func", "no-script-url"})
#: An absent ``inlineBudget`` means the settings default, on either side of the diff.
_DEFAULT_INLINE_BUDGET: int = AnalyzersSettings.model_fields["inline_budget"].default


@dataclass(frozen=True, slots=True)
class ConfigChange:
    """One loosening change in one config file.

    ``line`` is a new-side line inside the file's hunks, so out-of-hunk scoping keeps
    the finding; ``None`` (a deleted file, which has no new side) is file-level.
    """

    path: str
    description: str
    security: bool
    mergecraft: bool
    line: int | None = 1


def is_review_config_path(path: str) -> bool:
    """True when ``path`` is analyzer, linter or mergeCraft configuration."""
    return PurePosixPath(path).name == "pyproject.toml" or _is_review_config_path(path)


# --------------------------------------------------------------------------- text rebuild


def _reverse_apply(head_text: str, hunks: list[DiffHunk]) -> str | None:
    """Rebuild the pre-image of ``head_text`` by undoing ``hunks``; ``None`` if they disagree."""
    head = head_text.splitlines()
    for hunk in sorted(hunks, key=lambda item: item.new_start, reverse=True):
        new_side = [line[1:] for line in hunk.lines if line[:1] in {" ", "+"}]
        old_side = [line[1:] for line in hunk.lines if line[:1] in {" ", "-"}]
        start = max(hunk.new_start - 1, 0) if hunk.new_count else hunk.new_start
        if head[start : start + len(new_side)] != new_side:
            return None
        head[start : start + len(new_side)] = old_side
    return "\n".join(head) + "\n"


def _load(text: str, kind: str) -> Any:
    if kind == "yaml":
        return yaml.safe_load(text) if text.strip() else {}
    if kind == "toml":
        return tomllib.loads(text) if text.strip() else {}
    return json.loads(text) if text.strip() else {}


def _kind(path: str) -> str | None:
    name = PurePosixPath(path).name
    if path.startswith(".mergecraft/") and name in _REVIEW_MEMORY_NAMES:
        return "review_memory"
    if path == _MERGECRAFT_CONFIG or (
        name.endswith((".yml", ".yaml")) and name.startswith(".eslintrc")
    ):
        return "yaml"
    if name in _RUFF_NAMES or name == "pyproject.toml":
        return "toml"
    if name in {".eslintrc", ".eslintrc.json"}:
        return "json"
    return None


# --------------------------------------------------------------------------- detectors


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, dict):
        return [str(key) for key in value]
    if isinstance(value, str):
        return [value]
    return []


def _added(old: Any, new: Any) -> list[str]:
    before = set(_as_list(old))
    return [item for item in _as_list(new) if item not in before]


def _removed(old: Any, new: Any) -> list[str]:
    after = set(_as_list(new))
    return [item for item in _as_list(old) if item not in after]


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _disabled(value: Any) -> bool:
    """Whether a config value reads as "off" — including YAML's other spellings.

    The settings model coerces ``analyzers.enabled: 0`` and ``"false"`` to
    ``False``, so an edit that loosens a gate using either spelling has to be
    reported too; only ``False`` was (#942). An absent key is ``None`` and reads
    as "not disabled", which is what makes it a *change*.
    """
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value == 0
    if isinstance(value, str):
        return value.strip().casefold() in {"false", "no", "off", "0"}
    return False


def _mergecraft_changes(old: Any, new: Any) -> list[tuple[str, bool]]:
    old_a = _dict(_dict(old).get("analyzers"))
    new_a = _dict(_dict(new).get("analyzers"))
    changes: list[tuple[str, bool]] = []
    # Use the runtime model for defaults, aliases and numeric-string coercion.
    old_cap = ReviewSettings.model_validate(_dict(_dict(old).get("review"))).max_review_rounds
    new_cap = ReviewSettings.model_validate(_dict(_dict(new).get("review"))).max_review_rounds
    if old_cap > 0 and (new_cap == 0 or new_cap > old_cap):
        changes.append((f"loosened `review.maxReviewRounds` {old_cap} -> {new_cap}", True))
    if _disabled(new_a.get("enabled")) and not _disabled(old_a.get("enabled")):
        changes.append(("disabled every catalog analyzer (`analyzers.enabled: false`)", True))
    old_over = _dict(old_a.get("overrides"))
    for tool, override in _dict(new_a.get("overrides")).items():
        if not isinstance(override, dict):
            continue
        before = _dict(old_over.get(tool))
        if _disabled(override.get("enabled")) and not _disabled(before.get("enabled")):
            changes.append(
                (f"disabled analyzer `{tool}` (`analyzers.overrides.{tool}.enabled: false`)", True)
            )
        gained = _added(before.get("ignore"), override.get("ignore"))
        if gained:
            changes.append((f"widened `{tool}` ignore: added {', '.join(gained)}", False))
        old_rules = _dict(before.get("rules"))
        for rule, state in _dict(override.get("rules")).items():
            off = str(state).strip().casefold() in {"off", "false", "0"}
            was_off = str(old_rules.get(rule, "")).strip().casefold() in {"off", "false", "0"}
            if off and not was_off:
                changes.append((f"turned `{tool}` rule `{rule}` off", False))
    old_budget = old_a.get("inlineBudget", _DEFAULT_INLINE_BUDGET)
    new_budget = new_a.get("inlineBudget", _DEFAULT_INLINE_BUDGET)
    if isinstance(old_budget, int) and isinstance(new_budget, int) and new_budget < old_budget:
        changes.append((f"lowered inlineBudget {old_budget} -> {new_budget}", False))
    if new_a.get("baseComparison") == "full" and old_a.get("baseComparison") != "full":
        changes.append(("enabled baseComparison: full (suppresses pre-existing hits)", False))
    return changes


def _ruff_tables(doc: Any, *, pyproject: bool) -> list[dict[str, Any]]:
    if not isinstance(doc, dict):
        return []
    root: Any = doc
    if pyproject:
        tool = doc.get("tool")
        root = tool.get("ruff") if isinstance(tool, dict) else None
    if not isinstance(root, dict):
        return []
    tables = [root]
    lint = root.get("lint")
    if isinstance(lint, dict):
        tables.append(lint)
    return tables


def _is_ruff_security_code(code: str) -> bool:
    return code == "S" or (code.startswith("S") and code[1:].isdigit())


def _per_file_ignore_changes(key: str, old: Any, new: Any) -> list[tuple[str, bool]]:
    """Codes a ``per-file-ignores`` table gained, per glob — new globs and existing ones.

    Comparing the table's keys alone misses the common loosening: an existing glob
    such as ``"src/*"`` gaining ``S101`` keeps its key and changes only its value.
    """
    if not isinstance(new, dict):
        return []
    before = old if isinstance(old, dict) else {}
    return [
        (f"ruff `{key}` for `{pattern}` gained `{code}`", _is_ruff_security_code(code))
        for pattern, codes in new.items()
        for code in _added(before.get(pattern), codes)
    ]


def _ruff_changes(old: Any, new: Any, *, pyproject: bool) -> list[tuple[str, bool]]:
    loosen_added = ("ignore", "extend-ignore", "exclude", "extend-exclude")
    loosen_per_file = ("per-file-ignores", "extend-per-file-ignores")
    loosen_removed = ("select", "extend-select")
    old_tables = _ruff_tables(old, pyproject=pyproject)
    new_tables = _ruff_tables(new, pyproject=pyproject)
    changes: list[tuple[str, bool]] = []
    for index, table in enumerate(new_tables):
        before = old_tables[index] if index < len(old_tables) else {}
        # A table at the same position in the old doc is its counterpart (root, lint).
        for key in loosen_added:
            for item in _added(before.get(key), table.get(key)):
                changes.append((f"ruff `{key}` gained `{item}`", _is_ruff_security_code(item)))
        for key in loosen_per_file:
            changes.extend(_per_file_ignore_changes(key, before.get(key), table.get(key)))
        for key in loosen_removed:
            for item in _removed(before.get(key), table.get(key)):
                changes.append((f"ruff `{key}` dropped `{item}`", _is_ruff_security_code(item)))
    return changes


def _bandit_changes(old: Any, new: Any) -> list[tuple[str, bool]]:
    def skips(doc: Any) -> Any:
        tool = doc.get("tool") if isinstance(doc, dict) else None
        bandit = tool.get("bandit") if isinstance(tool, dict) else None
        return bandit.get("skips") if isinstance(bandit, dict) else None

    return [(f"bandit `skips` gained `{item}`", True) for item in _added(skips(old), skips(new))]


def _eslint_off(value: Any) -> bool:
    if isinstance(value, list) and value:
        value = value[0]
    return str(value).strip().casefold() in {"off", "0"}


def _eslint_security(rule: object) -> bool:
    return rule in _ESLINT_SECURITY_RULES or "security" in str(rule)


def _eslint_changes(old: Any, new: Any) -> list[tuple[str, bool]]:
    old = old if isinstance(old, dict) else {}
    new = new if isinstance(new, dict) else {}
    changes: list[tuple[str, bool]] = []
    old_rules = old.get("rules") if isinstance(old.get("rules"), dict) else {}
    new_rules = new.get("rules") if isinstance(new.get("rules"), dict) else {}
    for rule, state in new_rules.items():
        if _eslint_off(state) and not _eslint_off(old_rules.get(rule, "error")):
            changes.append((f"ESLint rule `{rule}` turned off", _eslint_security(rule)))
    # Deleting a rule that was on loosens too: it falls back to whatever the shared
    # config says, which may be nothing at all.
    for rule, state in old_rules.items():
        if rule not in new_rules and not _eslint_off(state):
            changes.append(
                (f"ESLint rule `{rule}` removed (was `{state}`)", _eslint_security(rule))
            )
    for item in _added(old.get("ignorePatterns"), new.get("ignorePatterns")):
        changes.append((f"ESLint `ignorePatterns` gained `{item}`", False))
    return changes


def _structured_changes(path: str, old: Any, new: Any) -> list[tuple[str, bool]] | None:
    name = PurePosixPath(path).name
    if path == _MERGECRAFT_CONFIG:
        return _mergecraft_changes(old, new)
    if name in _RUFF_NAMES:
        return _ruff_changes(old, new, pyproject=False)
    if name == "pyproject.toml":
        return [*_ruff_changes(old, new, pyproject=True), *_bandit_changes(old, new)]
    if name.startswith(".eslintrc"):
        return _eslint_changes(old, new)
    return None


# --------------------------------------------------------------------------- driver


def _read_head(repo_root: Path, rel: str) -> str | None:
    path = repo_root / rel
    if not path.is_file() or not resolved_within_root(path, repo_root.resolve()):
        logger.debug("self-silencing: {} is not a readable in-repo file", rel)
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) > _MAX_CONFIG_BYTES:
        return None
    return data.decode("utf-8", errors="replace")


def _first_changed_line(hunks: list[DiffHunk]) -> int:
    """The first new-side line the diff changes in this file.

    Structured changes are not tied to one line, but they must still sit inside a hunk:
    the default line 1 is usually outside every hunk, and out-of-hunk scoping would drop
    the finding (#942). A hunk that only removes lines anchors at its new-side start,
    which is the zero-width range the scope parser records for it.
    """
    first = min(hunks, key=lambda hunk: hunk.new_start)
    new_line = first.new_start
    for line in first.lines:
        if line.startswith("+"):
            return new_line
        if line[:1] != "-":
            new_line += 1
    return max(first.new_start, 1)


def _heuristic_changes(path: str, hunks: list[DiffHunk]) -> list[ConfigChange]:
    """Added-line fallback for config we cannot (or do not) parse structurally."""
    name = PurePosixPath(path).name
    security = name in _SECURITY_CONFIG_NAMES
    changes: list[ConfigChange] = []
    for hunk in hunks:
        new_line = hunk.new_start
        for line in hunk.lines:
            if line.startswith("+"):
                body = line[1:].strip()
                is_entry = bool(body) and not body.startswith("#")
                if is_entry and (name in _IGNORE_FILES or _LOOSENING_LINE.search(body)):
                    changes.append(
                        ConfigChange(
                            path=path,
                            description=f"added `{body[:80]}`",
                            security=security,
                            mergecraft=False,
                            line=new_line,
                        )
                    )
            if line[:1] != "-":
                new_line += 1
    return changes


_LEARNINGS_PATH = ".mergecraft/learnings.md"
_HEADING_LINE = re.compile(r"^\s{0,3}#{1,6}(?:\s|$)")


def _added_file_text(path: str, hunks: list[DiffHunk], diff_text: str) -> str | None:
    """Return the whole text of ``path`` when the diff creates it, else ``None``.

    Creation needs git's ``new file mode`` header for the path and hunks that
    start from nothing; a file that existed, even empty, is an edit.
    """
    header = re.compile(
        rf"^diff --git a/{re.escape(path)} b/{re.escape(path)}\n(?:[^\n]*\n)*?new file mode ",
        re.MULTILINE,
    )
    match = header.search(diff_text)
    if match is None or "\ndiff --git " in diff_text[match.start() : match.end()]:
        return None
    if not all(hunk.old_start == 0 and hunk.old_count == 0 for hunk in hunks):
        return None
    return "".join(f"{line[1:]}\n" for hunk in hunks for line in hunk.lines if line[:1] == "+")


def _learnings_without_entries(text: str) -> bool:
    """Whether a learnings file holds nothing a review would read as an entry.

    Uses the parsers the review loads learnings with: no active or staging
    entry, no heading but the title and the two section headings, and no text
    outside those headings that the flat-layout parser reads as an entry (only
    the title, the placeholder ``init`` writes and provenance comments remain).
    """
    from mergecraft.config.settings import parse_learnings_headings
    from mergecraft.utils.learnings import (
        ACTIVE_SECTION_HEADING,
        STAGING_SECTION_HEADING,
        list_active_entries,
        list_staging_entries,
    )

    if list_active_entries(text) or list_staging_entries(text):
        return False
    structural = {"learnings", ACTIVE_SECTION_HEADING.lower(), STAGING_SECTION_HEADING.lower()}
    if any(heading.title.lower() not in structural for heading in parse_learnings_headings(text)):
        return False
    remainder = "\n".join(line for line in text.splitlines() if not _HEADING_LINE.match(line))
    return not list_active_entries(remainder)


def scan_config_changes(*, repo_root: Path, diff_text: str) -> list[ConfigChange]:
    """Report loosening edits to analyzer, linter and mergeCraft config in ``diff_text``."""
    by_path: dict[str, list[DiffHunk]] = {}
    for hunk in iter_diff_hunks(diff_text):
        if is_review_config_path(hunk.path):
            by_path.setdefault(hunk.path, []).append(hunk)
    changes: list[ConfigChange] = []
    for path, hunks in by_path.items():
        mergecraft = path == _MERGECRAFT_CONFIG or path.startswith(".mergecraft/")
        if all(hunk.new_count == 0 for hunk in hunks) and all(h.new_start == 0 for h in hunks):
            changes.append(
                ConfigChange(
                    path=path,
                    description="deleted the config file",
                    security=PurePosixPath(path).name in _SECURITY_CONFIG_NAMES,
                    mergecraft=mergecraft,
                    line=None,
                )
            )
            continue
        kind = _kind(path)
        if path == _LEARNINGS_PATH:
            added = _added_file_text(path, hunks, diff_text)
            if added is not None and _learnings_without_entries(added):
                # ``mergecraft init`` scaffolds this file with no entry; adding
                # it changes nothing a later review reads.
                continue
        if kind == "review_memory":
            # Review memory changes what later reviews suppress; one change per
            # file is the honest report, not one row per edited line.
            changes.append(
                ConfigChange(
                    path,
                    description="edited review memory",
                    security=False,
                    mergecraft=True,
                    line=_first_changed_line(hunks),
                )
            )
            continue
        structured: list[tuple[str, bool]] | None = None
        if kind is not None:
            head = _read_head(repo_root, path)
            old_text = _reverse_apply(head, hunks) if head is not None else None
            if head is not None and old_text is not None:
                try:
                    structured = _structured_changes(path, _load(old_text, kind), _load(head, kind))
                except (ValueError, yaml.YAMLError, tomllib.TOMLDecodeError) as err:
                    logger.debug("self-silencing: {} not machine-readable ({})", path, err)
        if structured is not None:
            anchor = _first_changed_line(hunks)
            changes.extend(
                ConfigChange(path, description, security, mergecraft, line=anchor)
                for description, security in structured
            )
            continue
        if kind is not None and path == _MERGECRAFT_CONFIG:
            # Could not read it structurally: say so rather than report nothing.
            changes.extend(_heuristic_changes(path, hunks))
            continue
        if PurePosixPath(path).name == "pyproject.toml":
            continue  # unrelated pyproject edits are not config of an analyzer
        changes.extend(_heuristic_changes(path, hunks))
    return changes


__all__ = ["ConfigChange", "is_review_config_path", "scan_config_changes"]
