"""Deterministic crossing manifest for split review planning.

The manifest lists required edges between part owners using data parsed from the
base and head trees. It never imports or executes reviewed code. Edge kinds cover
test path conventions, changed Python imports, renamed or removed configuration
fields, and changed workflow or action inputs. Unsupported files are marked with
``edges: unknown`` for the integration run; they never block planning.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import yaml

MANIFEST_SCHEMA_VERSION: Final = 1
MANIFEST_KIND: Final = "mergecraft-split-manifest"
_WORKFLOW_PREFIX: Final = ".github/workflows/"
_FIELD_CALLS: Final = frozenset({"Field", "field"})
_SOURCE_SUFFIXES: Final = frozenset({".py"})


class _ParseCost:
    """Count parsed files and bytes deterministically."""

    def __init__(self) -> None:
        self.files = 0
        self.bytes = 0

    def record(self, text: str) -> None:
        """Record one parsed document."""
        self.files += 1
        self.bytes += len(text.encode("utf-8"))


def _one_line(text: object) -> str:
    """Return text folded to one line without surrounding whitespace."""
    return " ".join(str(text).split())


def _python_asts(
    files: Mapping[str, str], cost: _ParseCost
) -> tuple[dict[str, ast.Module | None], set[str]]:
    """Parse Python sources as data, never importing them."""
    trees: dict[str, ast.Module | None] = {}
    failures: set[str] = set()
    for path in sorted(files):
        if not path.endswith(".py"):
            continue
        text = str(files[path])
        cost.record(text)
        try:
            tree = ast.parse(text, filename=path)
            ast.dump(tree, include_attributes=False)
            trees[path] = tree
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            trees[path] = None
            failures.add(path)
    return trees, failures


def _module_name(path: str) -> str:
    """Return the dotted Python module name for a repository path."""
    stem = path[:-3] if path.endswith(".py") else path
    parts = stem.split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _module_aliases(path: str) -> set[str]:
    """Return accepted dotted module names for one path (``src/`` stripped too)."""
    full = _module_name(path)
    names = {full} if full else set()
    if path.startswith("src/"):
        stripped = _module_name(path[4:])
        if stripped:
            names.add(stripped)
    return names


def _resolve_relative(path: str, module: str | None, level: int, package: bool) -> str:
    """Resolve one relative import against the importing file's dotted package."""
    full = _module_name(path)
    if package:
        package_parts = full.split(".") if full else []
    else:
        package_parts = full.split(".")[:-1] if "." in full else []
    drop = max(level - 1, 0)
    if drop > len(package_parts):
        return ""
    base_parts = package_parts[: len(package_parts) - drop] if drop else package_parts
    if module:
        base_parts = [*base_parts, *module.split(".")]
    return ".".join(base_parts)


def _import_target_lines(tree: ast.Module, path: str) -> dict[str, int]:
    """Return each imported target module mapped to its first statement line."""
    package = path.endswith("/__init__.py") or path == "__init__.py"
    found: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name:
                    found.setdefault(alias.name, node.lineno)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = _resolve_relative(path, node.module, node.level, package)
            else:
                base = node.module or ""
            if base:
                found.setdefault(base, node.lineno)
            for alias in node.names:
                if alias.name and alias.name != "*":
                    target = f"{base}.{alias.name}" if base else alias.name
                    found.setdefault(target, node.lineno)
    return found


def _parse_yaml(text: str) -> Any:
    """Parse YAML as data with a lightweight safe loader.

    Untrusted YAML constructors can raise more than ``YAMLError`` for malformed
    explicit tags, so every parser failure maps to ``None`` and the changed file
    is marked ``edges: unknown`` instead of crashing planning.
    """
    try:
        return yaml.safe_load(text)
    except Exception:
        return None


def _workflow_path(path: str) -> bool:
    """Return True for the repository's action manifest or workflow YAML."""
    if path == "action.yml":
        return True
    return path.startswith(_WORKFLOW_PREFIX) and path.endswith((".yml", ".yaml"))


_MAX_SPEC_NODES: Final = 1000


def _canonical_spec(value: object) -> str:
    """Serialize one input spec with bounded node visits and alias rejection."""
    budget = [0]
    seen: set[int] = set()

    def encode(item: object) -> str:
        budget[0] += 1
        if budget[0] > _MAX_SPEC_NODES:
            msg = "workflow input specification is too large"
            raise ValueError(msg)
        if isinstance(item, Mapping):
            ident = id(item)
            if ident in seen:
                msg = "workflow input specification repeats an alias"
                raise ValueError(msg)
            seen.add(ident)
            entries: list[tuple[str, str]] = []
            for key, sub in item.items():
                key_text = (
                    str(key)
                    if isinstance(key, (str, int, float, bool)) or key is None
                    else json.dumps(str(key), ensure_ascii=True)
                )
                entries.append((key_text, encode(sub)))
            entries.sort(key=lambda pair: pair[0])
            body = ",".join(
                json.dumps(key, ensure_ascii=True) + ":" + encoded for key, encoded in entries
            )
            return "{" + body + "}"
        if isinstance(item, (list, tuple)):
            ident = id(item)
            if ident in seen:
                msg = "workflow input specification repeats an alias"
                raise ValueError(msg)
            seen.add(ident)
            return "[" + ",".join(encode(sub) for sub in item) + "]"
        if item is None or isinstance(item, (bool, int, float, str)):
            return json.dumps(item, sort_keys=True, ensure_ascii=True)
        return json.dumps(str(item), ensure_ascii=True)

    return encode(value)


def _workflow_inputs(path: str, text: str) -> dict[str, str] | None:
    """Return normalized workflow/action input definitions, or None if invalid."""
    data = _parse_yaml(text)
    if not isinstance(data, Mapping):
        return None
    definitions: dict[str, str] = {}
    try:
        if path == "action.yml":
            inputs = data.get("inputs")
            if isinstance(inputs, Mapping):
                for name, spec in inputs.items():
                    definitions[str(name)] = _canonical_spec(spec)
            return definitions
        on_block = data.get("on", data.get(True))
        if isinstance(on_block, Mapping):
            for trigger in ("workflow_dispatch", "workflow_call"):
                block = on_block.get(trigger)
                if isinstance(block, Mapping) and isinstance(block.get("inputs"), Mapping):
                    for name, spec in block["inputs"].items():
                        definitions[str(name)] = _canonical_spec(spec)
    except (TypeError, ValueError, RecursionError, MemoryError):
        return None
    return definitions


def _line_of(text: str, needle: str) -> int | None:
    """Return the 1-based line holding ``needle``, or None."""
    for number, line in enumerate(text.splitlines(), start=1):
        if needle in line:
            return number
    return None


def _workflow_input_line(text: str, name: str) -> int | None:
    """Return the first YAML line defining input ``name``."""
    pattern = re.compile(rf"^\s*{re.escape(name)}\s*:", re.MULTILINE)
    match = pattern.search(text)
    return text.count("\n", 0, match.start()) + 1 if match else None


def _test_candidates(path: str) -> set[str]:
    """Return source basenames a changed test path names by convention."""
    name = Path(path).name
    suffix = Path(path).suffix
    candidates: set[str] = set()
    if name.startswith("test_") and suffix == ".py":
        candidates.add(f"{name[5:-3]}.py")
    if name.endswith("_test.py"):
        candidates.add(f"{name[:-8]}.py")
    if name.endswith("_test.go"):
        candidates.add(f"{name[:-8]}.go")
    for marker in (".test.", ".spec."):
        if marker in name:
            candidates.add(name.replace(marker, "."))
    if name.endswith("_spec.rb"):
        candidates.add(f"{name[:-8]}.rb")
    return candidates


def _is_test_path(path: str) -> bool:
    """Return True when a path looks like a test by location or filename."""
    return path.startswith("tests/") or bool(_test_candidates(path))


def _python_text(path: str, files: Mapping[str, str]) -> str:
    return str(files.get(path, ""))


def _config_fields(tree: ast.Module | None) -> dict[tuple[str, str], dict[str, Any]]:
    """Return class field names, aliases and lines parsed from one config AST."""
    fields: dict[tuple[str, str], dict[str, Any]] = {}
    if tree is None:
        return fields
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for statement in node.body:
            name: str | None = None
            value: ast.AST | None = None
            if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
                name, value = statement.target.id, statement.value
            elif isinstance(statement, ast.Assign):
                targets = [target for target in statement.targets if isinstance(target, ast.Name)]
                if len(targets) == 1:
                    name, value = targets[0].id, statement.value
            if name is None:
                continue
            alias: str | None = None
            if isinstance(value, ast.Call):
                function = value.func
                call_name = (
                    function.id
                    if isinstance(function, ast.Name)
                    else function.attr
                    if isinstance(function, ast.Attribute)
                    else ""
                )
                if call_name in _FIELD_CALLS:
                    for keyword in value.keywords:
                        if keyword.arg in {"alias", "validation_alias"} and isinstance(
                            keyword.value, ast.Constant
                        ):
                            candidate = keyword.value.value
                            if isinstance(candidate, str):
                                alias = candidate
                                break
            fields[(node.name, name)] = {"alias": alias, "line": statement.lineno}
    return fields


def _contains_word(text: str, word: str) -> bool:
    """Return True when ``word`` appears as an identifier in ``text``."""
    return bool(re.search(rf"(?<![A-Za-z0-9_]){re.escape(word)}(?![A-Za-z0-9_])", text))


def _public_defs(tree: ast.Module | None) -> dict[str, dict[str, Any]]:
    """Return public top-level defs/classes and their AST-normalized signatures."""
    found: dict[str, dict[str, Any]] = {}
    if tree is None:
        return found
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if node.name.startswith("_"):
            continue
        kind = "class" if isinstance(node, ast.ClassDef) else "function"
        found[node.name] = {
            "kind": kind,
            "line": node.lineno,
            "end_line": node.end_lineno or node.lineno,
            "dump": ast.dump(node, include_attributes=False),
        }
    return found


def _dotted_name(node: ast.AST) -> str | None:
    """Return a dotted name for a chain of ``Name``/``Attribute`` nodes."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted_name(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _symbol_references(
    tree: ast.Module,
    path: str,
    target_path: str,
    symbol: str,
    old_target_path: str | None = None,
) -> list[int]:
    """Return lines where a Python file references ``symbol`` from ``target_path``."""
    target_aliases = set(_module_aliases(target_path))
    if old_target_path:
        target_aliases.update(_module_aliases(old_target_path))
    package = path.endswith("/__init__.py") or path == "__init__.py"
    lines: list[int] = []
    bound_modules: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                base = _resolve_relative(path, node.module, node.level, package)
            else:
                base = node.module or ""
            for alias in node.names:
                if alias.name == "*":
                    if base in target_aliases:
                        lines.append(node.lineno)
                    continue
                if alias.name == symbol and base in target_aliases:
                    lines.append(node.lineno)
                submodule = f"{base}.{alias.name}" if base else alias.name
                if submodule in target_aliases:
                    bound_modules[alias.asname or alias.name] = submodule
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in target_aliases:
                    bound_modules[alias.asname or alias.name.split(".")[0]] = alias.name
        elif isinstance(node, ast.Attribute) and node.attr == symbol:
            dotted = _dotted_name(node)
            if dotted is None:
                continue
            if any(dotted == f"{bound}.{symbol}" for bound in bound_modules) or any(
                dotted == f"{alias}.{symbol}" for alias in target_aliases
            ):
                lines.append(node.lineno)
    return sorted(set(lines))


def _endpoint(path: str, part: int, line: int | None) -> dict[str, Any]:
    return {"part": part, "path": path, "line": line}


def _edge_id(edge: dict[str, Any]) -> str:
    payload = {key: value for key, value in edge.items() if key != "id"}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def _edge_sort_key(edge: dict[str, Any]) -> tuple[Any, ...]:
    return (
        edge["owners"],
        edge["kind"],
        edge["from"]["path"],
        edge["from"]["part"],
        edge["from"].get("line") or 0,
        edge["to"]["path"],
        edge["to"]["part"],
        edge["to"].get("line") or 0,
        edge["question"],
        str(edge.get("evidence", "")),
    )


class _EdgeSet:
    """Collect, deduplicate and deterministically identify required edges."""

    def __init__(self) -> None:
        self._edges: dict[str, dict[str, Any]] = {}

    def add(
        self,
        *,
        kind: str,
        from_path: str,
        from_part: int,
        from_line: int | None,
        to_path: str,
        to_part: int,
        to_line: int | None,
        question: str,
        evidence: str | None = None,
    ) -> None:
        """Add one crossing edge when both endpoints have distinct owners."""
        if from_part == to_part:
            return
        edge: dict[str, Any] = {
            "kind": kind,
            "owners": sorted({from_part, to_part}),
            "from": _endpoint(from_path, from_part, from_line),
            "to": _endpoint(to_path, to_part, to_line),
            "question": _one_line(question),
        }
        if evidence is not None:
            edge["evidence"] = evidence
        canonical = json.dumps(
            {key: value for key, value in edge.items() if key != "id"},
            sort_keys=True,
            separators=(",", ":"),
        )
        self._edges.setdefault(canonical, edge)

    def result(self) -> list[dict[str, Any]]:
        """Return edges sorted stably with deterministic content ids."""
        ordered = sorted(self._edges.values(), key=_edge_sort_key)
        return [{**edge, "id": _edge_id(edge)} for edge in ordered]


def _path_parts(
    parts: Sequence[Mapping[str, Any]], diff_text: str, changed_paths: Sequence[str]
) -> dict[str, set[int]]:
    """Return which part numbers own each changed path."""
    mapping: dict[str, set[int]] = {path: set() for path in changed_paths}
    for part in parts:
        number = int(part.get("part", 0))
        for row in part.get("rows") or []:
            if isinstance(row, list) and row:
                mapping.setdefault(str(row[0]), set()).add(number)
    if diff_text:
        from mergecraft.evidence.diff_coverage import parse_diff_toc

        for entry in parse_diff_toc(diff_text):
            for part in parts:
                number = int(part.get("part", 0))
                ranges = part.get("ranges") or [
                    [part.get("first_line", 1), part.get("last_line", 1)]
                ]
                if any(
                    int(first) <= entry.diff_end and int(last) >= entry.diff_start
                    for first, last in ranges
                ):
                    mapping.setdefault(entry.path, set()).add(number)
    return mapping


def _diff_line_owners(
    parts: Sequence[Mapping[str, Any]], diff_text: str
) -> dict[tuple[str, str, int], set[int]]:
    """Map (path, base|new side, source line) to owning parts through the diff."""
    from mergecraft.diff import diff_lines
    from mergecraft.evidence.diff_coverage import parse_diff_toc

    if not diff_text:
        return {}
    lines = diff_lines(diff_text, strip_cr=True)
    owners_by_diff: dict[int, set[int]] = {}
    for part in parts:
        number = int(part.get("part", 0))
        ranges = part.get("ranges") or [[part.get("first_line", 1), part.get("last_line", 1)]]
        for first, last in ranges:
            for diff_line in range(int(first), int(last) + 1):
                owners_by_diff.setdefault(diff_line, set()).add(number)
    mapping: dict[tuple[str, str, int], set[int]] = {}
    hunk_header = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

    def record(path: str, side: str, line: int, diff_line: int) -> None:
        owners = owners_by_diff.get(diff_line)
        if owners and line >= 0:
            mapping.setdefault((path, side, line), set()).update(owners)

    for entry in parse_diff_toc(diff_text):
        old_line = new_line = 0
        old_remaining = new_remaining = 0
        for diff_line in range(entry.diff_start, entry.diff_end + 1):
            raw = lines[diff_line - 1]
            if old_remaining > 0 or new_remaining > 0:
                if raw.startswith("+"):
                    record(entry.path, "new", new_line, diff_line)
                    new_line += 1
                    new_remaining -= 1
                elif raw.startswith("-"):
                    record(entry.path, "old", old_line, diff_line)
                    old_line += 1
                    old_remaining -= 1
                elif raw.startswith("\\"):
                    continue
                else:
                    record(entry.path, "old", old_line, diff_line)
                    record(entry.path, "new", new_line, diff_line)
                    old_line += 1
                    new_line += 1
                    old_remaining -= 1
                    new_remaining -= 1
                continue
            match = hunk_header.match(raw)
            if match is not None:
                old_line = int(match.group(1))
                new_line = int(match.group(3))
                old_remaining = int(match.group(2)) if match.group(2) is not None else 1
                new_remaining = int(match.group(4)) if match.group(4) is not None else 1
    return mapping


LineOwners = Mapping[tuple[str, str, int], set[int]]


def _owners_for(
    mapping: Mapping[str, set[int]],
    parts: Sequence[Mapping[str, Any]],
    path: str,
    line: int | None,
    *,
    side: str = "new",
    line_owners: LineOwners | None = None,
) -> list[int]:
    if line is not None and line_owners is not None:
        diff_key = "old" if side == "base" else "new"
        found = line_owners.get((path, diff_key, line))
        if found:
            return sorted(found)
    if line is not None and side == "new":
        row_found: set[int] = set()
        for part in parts:
            number = int(part.get("part", 0))
            for row in part.get("rows") or []:
                if (
                    isinstance(row, list)
                    and len(row) == 3
                    and str(row[0]) == path
                    and int(row[1]) <= line <= int(row[2])
                ):
                    row_found.add(number)
        if row_found:
            return sorted(row_found)
    return sorted(mapping.get(path, set()))


def _reader_hit(
    terms: Sequence[str],
    base_text: str,
    head_text: str,
) -> tuple[str, str, int | None] | None:
    """Return the matched term, side evidence and line for one changed reader."""
    for term in terms:
        in_base = _contains_word(base_text, term)
        in_head = _contains_word(head_text, term)
        if not in_base and not in_head:
            continue
        evidence = "both" if in_base and in_head else "base" if in_base else "head"
        line = _line_of(head_text, term) if in_head else _line_of(base_text, term)
        return term, evidence, line
    return None


def _add_pair_edges(
    edges: _EdgeSet,
    *,
    kind: str,
    parts: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, set[int]],
    from_path: str,
    from_line: int | None,
    to_path: str,
    to_line: int | None,
    question: str,
    evidence: str | None = None,
    from_side: str = "new",
    to_side: str = "new",
    line_owners: LineOwners | None = None,
) -> None:
    from_owners = _owners_for(
        mapping,
        parts,
        from_path,
        from_line,
        side=from_side,
        line_owners=line_owners,
    )
    to_owners = _owners_for(
        mapping,
        parts,
        to_path,
        to_line,
        side=to_side,
        line_owners=line_owners,
    )
    for from_part in from_owners:
        for to_part in to_owners:
            if from_part == to_part:
                continue
            edges.add(
                kind=kind,
                from_path=from_path,
                from_part=from_part,
                from_line=from_line,
                to_path=to_path,
                to_part=to_part,
                to_line=to_line,
                question=question,
                evidence=evidence,
            )


def _add_test_edges(
    edges: _EdgeSet,
    *,
    changed: Sequence[str],
    parts: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, set[int]],
) -> None:
    for test_path in changed:
        candidates = _test_candidates(test_path)
        if not candidates:
            continue
        for source_path in changed:
            if source_path == test_path or Path(source_path).name not in candidates:
                continue
            if _is_test_path(source_path):
                continue
            _add_pair_edges(
                edges,
                kind="test_convention",
                parts=parts,
                mapping=mapping,
                from_path=test_path,
                from_line=None,
                to_path=source_path,
                to_line=None,
                question=(
                    f"Does the changed test {test_path} still match the changed source "
                    f"{source_path} it names?"
                ),
            )


def _add_import_edges(
    edges: _EdgeSet,
    *,
    changed: Sequence[str],
    parts: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, set[int]],
    base_trees: Mapping[str, ast.Module | None],
    head_trees: Mapping[str, ast.Module | None],
    rename_sources: Mapping[str, str],
    line_owners: LineOwners | None,
) -> None:
    changed_python = [path for path in changed if path.endswith(".py")]
    alias_map: dict[str, set[str]] = {}
    for path in changed_python:
        for alias in _module_aliases(path):
            alias_map.setdefault(alias, set()).add(path)
        base_path = rename_sources.get(path)
        if base_path and base_path.endswith(".py"):
            for alias in _module_aliases(base_path):
                alias_map.setdefault(alias, set()).add(path)
    for importer in changed_python:
        base_tree = base_trees.get(importer)
        head_tree = head_trees.get(importer)
        base_importer = rename_sources.get(importer, importer)
        base_lines = _import_target_lines(base_tree, base_importer) if base_tree is not None else {}
        head_lines = _import_target_lines(head_tree, importer) if head_tree is not None else {}
        for target in sorted(set(base_lines) | set(head_lines)):
            for target_path in sorted(alias_map.get(target, set())):
                if target_path == importer or target_path not in changed_python:
                    continue
                in_base = target in base_lines
                in_head = target in head_lines
                evidence = "both" if in_base and in_head else "base" if in_base else "head"
                line = head_lines.get(target) if in_head else base_lines.get(target)
                _add_pair_edges(
                    edges,
                    kind="python_import",
                    parts=parts,
                    mapping=mapping,
                    from_path=importer,
                    from_line=line,
                    to_path=target_path,
                    to_line=None,
                    question=(
                        f"Does {importer} still match the changed module {target_path} it imports?"
                    ),
                    evidence=evidence,
                    from_side="base" if evidence == "base" else "new",
                    line_owners=line_owners,
                )


def _add_config_edges(
    edges: _EdgeSet,
    *,
    changed: Sequence[str],
    parts: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, set[int]],
    base_files: Mapping[str, str],
    head_files: Mapping[str, str],
    base_tree: Mapping[str, ast.Module | None],
    head_tree: Mapping[str, ast.Module | None],
    rename_sources: Mapping[str, str],
    line_owners: LineOwners | None,
) -> None:
    changed_set = set(changed)
    for settings_path in changed:
        base_settings_path = rename_sources.get(settings_path, settings_path)
        if not (
            settings_path.startswith("src/mergecraft/config/")
            or base_settings_path.startswith("src/mergecraft/config/")
        ) or not settings_path.endswith(".py"):
            continue
        base_fields = _config_fields(base_tree.get(settings_path))
        head_fields = _config_fields(head_tree.get(settings_path))
        for key in sorted(base_fields):
            old = base_fields[key]
            new = head_fields.get(key)
            if new is not None and new.get("alias") == old.get("alias"):
                continue
            model, field_name = key
            terms = [field_name]
            old_alias = old.get("alias")
            if isinstance(old_alias, str) and old_alias != field_name:
                terms.append(old_alias)
            for reader in changed:
                if reader == settings_path or reader not in changed_set:
                    continue
                base_text = _python_text(reader, base_files)
                head_text = _python_text(reader, head_files)
                hit = _reader_hit(terms, base_text, head_text)
                if hit is None:
                    continue
                _matched, evidence, reader_line = hit
                _add_pair_edges(
                    edges,
                    kind="config_field",
                    parts=parts,
                    mapping=mapping,
                    from_path=settings_path,
                    from_line=new.get("line") if new else old.get("line"),
                    to_path=reader,
                    to_line=reader_line,
                    question=(
                        f"Does {reader} ({model}) still match the renamed or removed "
                        f"field {field_name} of {settings_path}?"
                    ),
                    evidence=evidence,
                    from_side="new" if new else "base",
                    to_side="base" if evidence == "base" else "new",
                    line_owners=line_owners,
                )


def _add_workflow_edges(
    edges: _EdgeSet,
    *,
    changed: Sequence[str],
    parts: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, set[int]],
    base_files: Mapping[str, str],
    head_files: Mapping[str, str],
    cost: _ParseCost,
    failed: set[str],
    line_owners: LineOwners | None,
) -> None:
    for workflow_path in changed:
        if not _workflow_path(workflow_path):
            continue
        base_text = _python_text(workflow_path, base_files)
        head_text = _python_text(workflow_path, head_files)
        base_inputs: dict[str, str] = {}
        head_inputs: dict[str, str] = {}
        if base_text:
            cost.record(base_text)
            parsed = _workflow_inputs(workflow_path, base_text)
            if parsed is None:
                failed.add(workflow_path)
            else:
                base_inputs = parsed
        if head_text:
            cost.record(head_text)
            parsed = _workflow_inputs(workflow_path, head_text)
            if parsed is None:
                failed.add(workflow_path)
            else:
                head_inputs = parsed
        changed_inputs = sorted(
            name
            for name in set(base_inputs) | set(head_inputs)
            if base_inputs.get(name) != head_inputs.get(name)
        )
        for input_name in changed_inputs:
            for consumer in changed:
                if consumer == workflow_path:
                    continue
                base_consumer = _python_text(consumer, base_files)
                head_consumer = _python_text(consumer, head_files)
                hit = _reader_hit([input_name], base_consumer, head_consumer)
                if hit is None:
                    continue
                _matched, evidence, consumer_line = hit
                workflow_line = (
                    _workflow_input_line(head_text, input_name)
                    if input_name in head_inputs and head_text
                    else _workflow_input_line(base_text, input_name)
                )
                workflow_side = "new" if input_name in head_inputs else "base"
                _add_pair_edges(
                    edges,
                    kind="workflow_input",
                    parts=parts,
                    mapping=mapping,
                    from_path=workflow_path,
                    from_line=workflow_line,
                    to_path=consumer,
                    to_line=consumer_line,
                    question=(
                        f"Does {consumer} still match the changed input {input_name} of "
                        f"{workflow_path}?"
                    ),
                    evidence=evidence,
                    from_side=workflow_side,
                    to_side="base" if evidence == "base" else "new",
                    line_owners=line_owners,
                )


def _owners_for_span(
    mapping: Mapping[str, set[int]],
    parts: Sequence[Mapping[str, Any]],
    path: str,
    line: int,
    end_line: int,
    *,
    side: str,
    line_owners: LineOwners | None,
) -> list[int]:
    """Resolve a symbol definition to its owning part, using its changed span."""
    if side == "new":
        row_owners = sorted(
            {
                int(part.get("part", 0))
                for part in parts
                for row in part.get("rows") or []
                if isinstance(row, list)
                and len(row) == 3
                and str(row[0]) == path
                and int(row[1]) <= end_line
                and int(row[2]) >= line
            }
        )
        if row_owners:
            return row_owners
    if line_owners is not None:
        diff_key = "old" if side == "base" else "new"
        found = line_owners.get((path, diff_key, line))
        if found:
            return sorted(found)
    return sorted(mapping.get(path, set()))


def _consumer_candidates(
    trees: Mapping[str, ast.Module | None], changed: set[str]
) -> dict[str, set[str]]:
    """Index possible references once. The full resolver still checks module identity."""
    candidates: dict[str, set[str]] = {}
    for path, tree in trees.items():
        if tree is None or path in changed or not path.endswith(".py"):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    candidates.setdefault(alias.name, set()).add(path)
            elif isinstance(node, ast.Attribute):
                candidates.setdefault(node.attr, set()).add(path)
    return candidates


def _unchanged_consumers(
    *,
    changed: Sequence[str],
    parts: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, set[int]],
    base_trees: Mapping[str, ast.Module | None],
    head_trees: Mapping[str, ast.Module | None],
    rename_sources: Mapping[str, str],
    line_owners: LineOwners | None,
) -> list[dict[str, Any]]:
    candidates = _consumer_candidates(head_trees, set(changed))
    wildcard = candidates.get("*", set())
    entries: list[dict[str, Any]] = []
    for path in sorted(changed):
        if not path.endswith(".py"):
            continue
        base_defs = _public_defs(base_trees.get(path))
        head_defs = _public_defs(head_trees.get(path))
        changed_symbols = sorted(
            name
            for name in set(base_defs) | set(head_defs)
            if base_defs.get(name, {}).get("dump") != head_defs.get(name, {}).get("dump")
        )
        for symbol in changed_symbols:
            definition = head_defs.get(symbol) or base_defs[symbol]
            line = int(definition["line"])
            end_line = int(definition.get("end_line", line))
            side = "new" if symbol in head_defs else "base"
            owners = _owners_for_span(
                mapping,
                parts,
                path,
                line,
                end_line,
                side=side,
                line_owners=line_owners,
            )
            if not owners:
                continue
            part = owners[0]
            consumers: list[dict[str, Any]] = []
            for consumer_path in sorted(candidates.get(symbol, set()) | wildcard):
                tree = head_trees.get(consumer_path)
                if tree is None:
                    continue
                lines = _symbol_references(
                    tree,
                    consumer_path,
                    path,
                    symbol,
                    old_target_path=rename_sources.get(path),
                )
                if lines:
                    consumers.append({"path": consumer_path, "line": lines[0]})
            if not consumers:
                continue
            entries.append(
                {
                    "path": path,
                    "part": part,
                    "line": line,
                    "symbol": symbol,
                    "kind": definition["kind"],
                    "consumers": consumers,
                }
            )
    entries.sort(key=lambda row: (row["path"], row["symbol"], row["part"]))
    return entries


def _is_supported(path: str, failed: set[str]) -> bool:
    if path in failed:
        return False
    if path == "action.yml" or _workflow_path(path):
        return True
    if Path(path).suffix in _SOURCE_SUFFIXES:
        return True
    return bool(_test_candidates(path))


def _clean_questions(additional_questions: Sequence[object]) -> list[str]:
    cleaned: list[str] = []
    for item in additional_questions:
        text = _one_line(item)
        if text:
            cleaned.append(text)
    return cleaned


def build_manifest(
    *,
    parts: Sequence[Mapping[str, Any]],
    diff_text: str,
    changed_paths: Sequence[str] | None,
    base_files: Mapping[str, str],
    head_files: Mapping[str, str],
    additional_questions: Sequence[object] = (),
    unreadable_paths: Sequence[str] = (),
    rename_sources: Mapping[str, str] | None = None,
    carried_paths: Sequence[str] = (),
) -> dict[str, Any]:
    """Build the deterministic crossing manifest for one part partition.

    ``carried_paths`` is used only by the planner's carry probe: carried files are
    given pseudo-owner 0 so a deterministic edge to a reviewed part can invalidate
    their reuse. The published manifest is built without it.
    """
    changed = sorted(
        set(
            str(path)
            for path in (
                changed_paths
                if changed_paths is not None
                else [*base_files.keys(), *head_files.keys()]
            )
        )
    )
    renames = {str(key): str(value) for key, value in (rename_sources or {}).items()}
    mapping = _path_parts(parts, diff_text, changed)
    carried = {str(path) for path in carried_paths}
    for path in changed:
        if path in carried:
            mapping[path] = {0}
    line_owners = _diff_line_owners(parts, diff_text)
    cost = _ParseCost()
    base_trees, base_failures = _python_asts(base_files, cost)
    head_trees, head_failures = _python_asts(head_files, cost)
    failed = base_failures | head_failures | {str(path) for path in unreadable_paths}
    edges = _EdgeSet()
    _add_test_edges(edges, changed=changed, parts=parts, mapping=mapping)
    _add_import_edges(
        edges,
        changed=changed,
        parts=parts,
        mapping=mapping,
        base_trees=base_trees,
        head_trees=head_trees,
        rename_sources=renames,
        line_owners=line_owners,
    )
    _add_config_edges(
        edges,
        changed=changed,
        parts=parts,
        mapping=mapping,
        base_files=base_files,
        head_files=head_files,
        base_tree=base_trees,
        head_tree=head_trees,
        rename_sources=renames,
        line_owners=line_owners,
    )
    _add_workflow_edges(
        edges,
        changed=changed,
        parts=parts,
        mapping=mapping,
        base_files=base_files,
        head_files=head_files,
        cost=cost,
        failed=failed,
        line_owners=line_owners,
    )
    edges_result = edges.result()
    files = [
        {
            "path": path,
            "parts": sorted(mapping.get(path, set())),
            "edges": "known" if _is_supported(path, failed) else "unknown",
        }
        for path in changed
    ]
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "kind": MANIFEST_KIND,
        "files": files,
        "edges": edges_result,
        "unchanged_consumers": _unchanged_consumers(
            changed=changed,
            parts=parts,
            mapping=mapping,
            base_trees=base_trees,
            head_trees=head_trees,
            rename_sources=renames,
            line_owners=line_owners,
        ),
        "additional_questions": _clean_questions(additional_questions),
        "import_edges": sum(1 for edge in edges_result if edge["kind"] == "python_import"),
        "cost": {"files_parsed": cost.files, "bytes_parsed": cost.bytes},
    }
