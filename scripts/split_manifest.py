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
            trees[path] = ast.parse(text, filename=path)
        except (SyntaxError, ValueError):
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


def _import_targets(tree: ast.Module, path: str) -> set[str]:
    """Return dotted module targets named by import statements in one AST."""
    package = path.endswith("/__init__.py") or path == "__init__.py"
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name:
                    targets.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = _resolve_relative(path, node.module, node.level, package)
            else:
                base = node.module or ""
            if base:
                targets.add(base)
            for alias in node.names:
                if alias.name and alias.name != "*":
                    targets.add(f"{base}.{alias.name}" if base else alias.name)
    return {target for target in targets if target}


def _import_lines(tree: ast.Module, path: str, targets: set[str]) -> dict[str, int]:
    """Return the first line where each imported target module is named."""
    package = path.endswith("/__init__.py") or path == "__init__.py"
    found: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in targets:
                    found.setdefault(alias.name, node.lineno)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = _resolve_relative(path, node.module, node.level, package)
            else:
                base = node.module or ""
            if base in targets:
                found.setdefault(base, node.lineno)
            if node.module is None:
                for alias in node.names:
                    target = f"{base}.{alias.name}" if base else alias.name
                    if target in targets:
                        found.setdefault(target, node.lineno)
    return found


def _parse_yaml(text: str) -> Any:
    """Parse YAML as data with a lightweight safe loader."""
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError:
        return None


def _workflow_path(path: str) -> bool:
    """Return True for the repository's action manifest or workflow YAML."""
    if path == "action.yml":
        return True
    return path.startswith(_WORKFLOW_PREFIX) and path.endswith((".yml", ".yaml"))


def _workflow_inputs(path: str, text: str) -> dict[str, str] | None:
    """Return normalized workflow/action input definitions, or None if invalid."""
    data = _parse_yaml(text)
    if not isinstance(data, Mapping):
        return None
    definitions: dict[str, str] = {}
    if path == "action.yml":
        inputs = data.get("inputs")
        if isinstance(inputs, Mapping):
            for name, spec in inputs.items():
                definitions[str(name)] = json.dumps(spec, sort_keys=True, default=str)
        return definitions
    on_block = data.get("on", data.get(True))
    if isinstance(on_block, Mapping):
        for trigger in ("workflow_dispatch", "workflow_call"):
            block = on_block.get(trigger)
            if isinstance(block, Mapping) and isinstance(block.get("inputs"), Mapping):
                for name, spec in block["inputs"].items():
                    definitions[str(name)] = json.dumps(spec, sort_keys=True, default=str)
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
            "dump": ast.dump(node, include_attributes=False),
        }
    return found


def _symbol_references(tree: ast.Module, path: str, target_path: str, symbol: str) -> list[int]:
    """Return lines where a Python file references ``symbol`` from ``target_path``."""
    target_aliases = _module_aliases(target_path)
    package = path.endswith("/__init__.py") or path == "__init__.py"
    lines: list[int] = []
    bound_modules: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                base = _resolve_relative(path, node.module, node.level, package)
            else:
                base = node.module or ""
            if base in target_aliases and any(
                alias.name == symbol for alias in node.names if alias.name != "*"
            ):
                lines.append(node.lineno)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in target_aliases:
                    bound_modules[alias.asname or alias.name.split(".")[0]] = alias.name
        elif (
            isinstance(node, ast.Attribute)
            and node.attr == symbol
            and isinstance(node.value, ast.Name)
            and node.value.id in bound_modules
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
        try:
            from mergecraft.evidence.diff_coverage import parse_diff_toc

            entries = parse_diff_toc(diff_text)
        except Exception:
            entries = []
        for entry in entries:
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


def _owners_for(
    mapping: Mapping[str, set[int]], parts: Sequence[Mapping[str, Any]], path: str, line: int | None
) -> list[int]:
    if line is not None:
        found: set[int] = set()
        for part in parts:
            number = int(part.get("part", 0))
            for row in part.get("rows") or []:
                if (
                    isinstance(row, list)
                    and len(row) == 3
                    and str(row[0]) == path
                    and int(row[1]) <= line <= int(row[2])
                ):
                    found.add(number)
        if found:
            return sorted(found)
    return sorted(mapping.get(path, set()))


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
    question_template: str,
    evidence: str | None = None,
) -> None:
    from_owners = _owners_for(mapping, parts, from_path, from_line)
    to_owners = _owners_for(mapping, parts, to_path, to_line)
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
                question=question_template.format(
                    from_path=from_path, to_path=to_path, line=to_line
                ),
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
                question_template=(
                    "Does the changed test {from_path} still match the changed source "
                    "{to_path} it names?"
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
) -> None:
    changed_python = [path for path in changed if path.endswith(".py")]
    alias_map: dict[str, set[str]] = {}
    for path in changed_python:
        for alias in _module_aliases(path):
            alias_map.setdefault(alias, set()).add(path)
    for importer in changed_python:
        base_tree = base_trees.get(importer)
        head_tree = head_trees.get(importer)
        base_targets = _import_targets(base_tree, importer) if base_tree is not None else set()
        head_targets = _import_targets(head_tree, importer) if head_tree is not None else set()
        base_lines = (
            _import_lines(base_tree, importer, base_targets) if base_tree is not None else {}
        )
        head_lines = (
            _import_lines(head_tree, importer, head_targets) if head_tree is not None else {}
        )
        for target in sorted(base_targets | head_targets):
            for target_path in sorted(alias_map.get(target, set())):
                if target_path == importer or target_path not in changed_python:
                    continue
                in_base = target in base_targets
                in_head = target in head_targets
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
                    question_template=(
                        "Does {from_path} still match the changed module {to_path} it imports?"
                    ),
                    evidence=evidence,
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
) -> None:
    changed_set = set(changed)
    for settings_path in changed:
        if not settings_path.startswith("src/mergecraft/config/") or not settings_path.endswith(
            ".py"
        ):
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
                matched = next(
                    (
                        term
                        for term in terms
                        if _contains_word(base_text, term) or _contains_word(head_text, term)
                    ),
                    None,
                )
                if matched is None:
                    continue
                in_base = _contains_word(base_text, matched)
                in_head = _contains_word(head_text, matched)
                evidence = "both" if in_base and in_head else "base" if in_base else "head"
                line = _line_of(head_text, matched) if in_head else _line_of(base_text, matched)
                _add_pair_edges(
                    edges,
                    kind="config_field",
                    parts=parts,
                    mapping=mapping,
                    from_path=settings_path,
                    from_line=new.get("line") if new else old.get("line"),
                    to_path=reader,
                    to_line=line,
                    question_template=(
                        f"Does {{from_path}} ({model}) still match the renamed or removed "
                        f"field {field_name} of {{to_path}}?"
                    ),
                    evidence=evidence,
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
                if not (
                    _contains_word(base_consumer, input_name)
                    or _contains_word(head_consumer, input_name)
                ):
                    continue
                in_base = _contains_word(base_consumer, input_name)
                in_head = _contains_word(head_consumer, input_name)
                evidence = "both" if in_base and in_head else "base" if in_base else "head"
                consumer_line = (
                    _line_of(head_consumer, input_name)
                    if in_head
                    else _line_of(base_consumer, input_name)
                )
                workflow_line = (
                    _workflow_input_line(head_text, input_name)
                    if input_name in head_inputs and head_text
                    else _workflow_input_line(base_text, input_name)
                )
                _add_pair_edges(
                    edges,
                    kind="workflow_input",
                    parts=parts,
                    mapping=mapping,
                    from_path=workflow_path,
                    from_line=workflow_line,
                    to_path=consumer,
                    to_line=consumer_line,
                    question_template=(
                        f"Does {{to_path}} still match the changed input {input_name} of "
                        "{from_path}?"
                    ),
                    evidence=evidence,
                )


def _unchanged_consumers(
    *,
    changed: Sequence[str],
    parts: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, set[int]],
    base_trees: Mapping[str, ast.Module | None],
    head_trees: Mapping[str, ast.Module | None],
) -> list[dict[str, Any]]:
    changed_set = set(changed)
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
            owners = _owners_for(mapping, parts, path, line) or sorted(mapping.get(path, set()))
            if not owners:
                continue
            part = owners[0]
            consumers: list[dict[str, Any]] = []
            for consumer_path in sorted(head_trees):
                if consumer_path in changed_set or not consumer_path.endswith(".py"):
                    continue
                tree = head_trees.get(consumer_path)
                if tree is None:
                    continue
                lines = _symbol_references(tree, consumer_path, path, symbol)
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
) -> dict[str, Any]:
    """Build the deterministic crossing manifest for one part partition."""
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
    mapping = _path_parts(parts, diff_text, changed)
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
        ),
        "additional_questions": _clean_questions(additional_questions),
        "import_edges": sum(1 for edge in edges_result if edge["kind"] == "python_import"),
        "cost": {"files_parsed": cost.files, "bytes_parsed": cost.bytes},
    }
