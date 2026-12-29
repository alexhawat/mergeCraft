"""The pipeline document: check, view, preview and save (spec §4).

The browser edits a mapping that ``load_config_dict`` returns; every rule here
is applied by the function the CLI uses, never re-implemented from scratch.
"""

from __future__ import annotations

import difflib
import hashlib
import tempfile
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer
import yaml
from pydantic import AfterValidator, ValidationError

from mergecraft.agents.registry import (
    AgentBinding,
    AgentRole,
    RegistryValidationError,
    load_registry,
)
from mergecraft.cli.workflow_cmd import WorkflowSyncError, apply_workflow_sync
from mergecraft.config.agent_roster import (
    REQUIRED_ROSTER_ROLES,
    AgentRosterError,
    effective_roster_role,
    load_roster,
    validate_agent_name,
    validate_single_orchestrator,
)
from mergecraft.config.io import load_config_dict, save_config_dict
from mergecraft.config.roster_graph import (
    AfterEdge,
    RosterGraphError,
    dispatch_levels,
    validate_after_graph,
)
from mergecraft.config.settings import RepoSettings
from mergecraft.config.yaml_unique import YamlLimitError, YamlLoadError, safe_load_unique
from mergecraft.friend.agent_limits import entry_problems
from mergecraft.friend.credentials import effective_model_slots, status_for_document
from mergecraft.friend.layout import layout as build_layout
from mergecraft.friend.safe_files import (
    PipelineWriteFailed,
    read_confined_bytes,
    read_confined_text,
    spool_confined_file,
    write_pipeline_files,
)
from mergecraft.friend.stages import STAGES, summaries
from mergecraft.models import parse_model
from mergecraft.workflow.auth_manifest import (
    WorkflowAuthManifestError,
    parse_auth_manifest,
)
from mergecraft.workflow.yaml_edit import LogfireWorkflowError

if TYPE_CHECKING:
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import Workspace

_REQUIRED_ROLES = ("reviewer", "verifier")


def _validate_shape(document: dict[str, Any]) -> dict[str, Any]:
    """Refuse malformed stage and roster containers before any route uses them."""
    for key in (
        "agents",
        "trust",
        "review",
        "jev",
        "analyzers",
        "ciEvidence",
        "gates",
        "runBounds",
    ):
        if key in document and not isinstance(document[key], Mapping):
            msg = f"{key} must be a mapping"
            raise ValueError(msg)
    review = document.get("review", {})
    for key in ("fastPath", "triggers"):
        if key in review and not isinstance(review[key], Mapping):
            msg = f"review.{key} must be a mapping"
            raise ValueError(msg)
    if any(not isinstance(entry, Mapping) for entry in document.get("agents", {}).values()):
        msg = "agent entries must be mappings"
        raise ValueError(msg)
    return document


EditorDocument = Annotated[dict[str, Any], AfterValidator(_validate_shape)]


class WorkspaceNotWritable(Exception):
    """Raised when a save targets a workspace the server did not open for writing."""


class StaleDocument(Exception):
    """Raised when a file changed since the browser was given its hash."""


class DocumentHasErrors(Exception):
    """Raised when a save is refused because the document has an error issue."""

    def __init__(self, issues: list[dict[str, Any]]) -> None:
        super().__init__("the document has errors and cannot be saved")
        self.issues = issues


class NoWorkflowFile(Exception):
    """Raised when workflow wiring is asked for on a workspace with no workflow."""


class DocumentWriteFailed(OSError):
    """Raised when the configuration and the workflow could not both be written."""


class WiringFailure(ValueError):
    """Raised when the workflow cannot be wired; ``message`` is safe to return."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def issue(
    severity: str,
    code: str,
    path: str,
    message: str,
    fix: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return one issue in the shape spec §4.2 documents."""
    return {
        "severity": severity,
        "code": code,
        "path": path,
        "message": message,
        "fix": fix,
    }


def file_hashes(workspace: Workspace) -> dict[str, str]:
    """Return the SHA-256 hex of both workspace files; a missing file is ``""``."""
    return {
        "config": _digest(workspace, workspace.config_relative_path.as_posix()),
        "workflow": _digest(workspace, workspace.workflow_relative_path.as_posix()),
    }


def check(workspace: Workspace, document: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Run every check spec §4.2 lists, collecting issues instead of stopping."""
    if not isinstance(document, Mapping):
        return [issue("error", "document", "", "the document must be a mapping")]

    issues: list[dict[str, Any]] = []
    issues.extend(_representable_issues(document))
    issues.extend(_settings_issues(document))
    issues.extend(_roster_issues(document))

    roster = None
    try:
        roster = load_roster(document)
    except AgentRosterError:
        if not any(item["code"] in {"roster", "graph"} for item in issues):
            issues.append(issue("error", "roster", "agents", "check agent roles and model chains"))

    if workspace.kind == "library":
        # A library workspace has no workflow, no .env and no repository. Steps 4
        # (wiring) and 5 (writer limits) are skipped by the kind, never by the
        # absence of a file: a file that happens to sit in the library directory
        # must not drag either step in.
        return issues
    if roster is not None:
        issues.extend(_wiring_issues(workspace, document))
    issues.extend(_writer_issues(workspace, document))
    return issues


def load_document(workspace: Workspace) -> dict[str, Any]:
    """Read a workspace's document, applying the library's strict reader for its kind."""
    if workspace.kind == "library":
        from mergecraft.friend.library import load as load_library

        return load_library(str(workspace.library_name), directory=workspace.root)
    with spool_confined_file(workspace.root, workspace.config_relative_path.as_posix()) as path:
        return _validate_shape(load_config_dict(path))


def view(
    workspace: Workspace,
    document: Mapping[str, Any],
    *,
    state: FriendState | None = None,
) -> dict[str, Any]:
    """Return the stages, agents and edges the page draws (spec §4.3)."""
    library = workspace.kind == "library"
    raw_agents = document.get("agents")
    explicit = raw_agents if isinstance(raw_agents, Mapping) else {}
    agents = _effective_agents(document, explicit)
    _apply_levels(agents)
    _apply_deletable(agents)
    _apply_credentials(workspace, document, agents, state)
    stage_summaries = summaries(document)
    stages = [
        {
            "id": stage.id,
            "title": stage.title,
            "summary": stage_summaries[stage.id],
            "editable": stage.editable and not library,
            "keys": list(stage.keys),
            "doc": stage.doc,
        }
        for stage in STAGES
    ]
    edges = [
        {"from": agent["after"], "to": agent["name"], "kind": "after"}
        for agent in agents
        if agent["after"] is not None
    ]
    payload: dict[str, Any] = {"stages": stages, "agents": agents, "edges": edges}
    payload["layout"] = build_layout(payload)
    return payload


def preview(
    workspace: Workspace,
    document: Mapping[str, Any],
    *,
    wire_workflow: bool = False,
) -> dict[str, Any]:
    """Return the two files' before/after text and a unified diff; write nothing."""
    issues = check(workspace, document)
    relative = workspace.config_relative_path.as_posix()
    before_config = read_confined_text(workspace.root, relative)
    try:
        after_config = _render_config(before_config, document)
    except YamlLimitError:
        raise
    except (ValueError, yaml.YAMLError):
        after_config = before_config
    before_workflow = read_confined_text(
        workspace.root, workspace.workflow_relative_path.as_posix()
    )
    after_workflow = workspace.overlay.get("workflow_text", before_workflow)
    if wire_workflow:
        errors = [item for item in issues if item["severity"] == "error"]
        if errors:
            raise DocumentHasErrors(errors)
        try:
            after_workflow = _wired_workflow_text(workspace, document)
        except WiringFailure as exc:
            issues.append(issue("error", "workflow-wiring", "", exc.message))
            after_workflow = workspace.overlay.get("workflow_text", before_workflow)
    return {
        "files": [
            _file_entry(".mergecraft/config.yaml", before_config, after_config),
            _file_entry(".github/workflows/mergecraft.yml", before_workflow, after_workflow),
        ],
        "issues": issues,
    }


def save(
    workspace: Workspace,
    document: Mapping[str, Any],
    hashes: Mapping[str, str],
    *,
    wire_workflow: bool = False,
    workflow_text: str | None = None,
) -> dict[str, str]:
    """Write both pipeline files when the hashes still match, else refuse.

    *workflow_text* is the workflow the caller already rendered (a save target
    hands one over); otherwise *wire_workflow* renders it. The two files go
    through one :func:`write_pipeline_files` call, so either both land or neither
    does.
    """
    if not workspace.writable:
        msg = "this workspace is not writable"
        raise WorkspaceNotWritable(msg)
    current = file_hashes(workspace)
    if hashes.get("config") != current["config"] or hashes.get("workflow") != current["workflow"]:
        msg = "a file changed since the page was opened"
        raise StaleDocument(msg)
    errors = [item for item in check(workspace, document) if item["severity"] == "error"]
    if errors:
        raise DocumentHasErrors(errors)
    after_workflow = workflow_text
    if after_workflow is None and wire_workflow:
        try:
            after_workflow = _wired_workflow_text(workspace, document)
        except WiringFailure as exc:
            raise DocumentHasErrors([issue("error", "workflow-wiring", "", exc.message)]) from None
    workflow_relative = workspace.workflow_relative_path.as_posix()
    config_relative = workspace.config_relative_path.as_posix()
    files = {
        config_relative: _render_config(
            read_confined_text(workspace.root, config_relative), document
        )
    }
    if after_workflow is not None:
        current_workflow = read_confined_text(workspace.root, workflow_relative)
        if after_workflow != current_workflow:
            files[workflow_relative] = after_workflow
    try:
        if current != file_hashes(workspace):
            raise StaleDocument("a file changed while preparing the save")
        write_pipeline_files(workspace.root, files)
    except PipelineWriteFailed as exc:
        raise DocumentWriteFailed(str(exc)) from exc
    # Return the versions written, even if an external editor already changed them.
    versions = dict(current)
    for key, relative in (("config", config_relative), ("workflow", workflow_relative)):
        if relative in files:
            versions[key] = hashlib.sha256(files[relative].encode("utf-8")).hexdigest()
    return versions


def _render_config(before: str, document: Mapping[str, Any]) -> str:
    """Render *document* over *before* and return the new text.

    The render happens on a temporary copy so the comment-preserving writer applies
    exactly what ``preview`` shows, and the caller decides what a refusal means.
    """
    with tempfile.TemporaryDirectory() as tmp:
        temporary = Path(tmp) / "config.yaml"
        temporary.write_bytes(before.encode("utf-8"))
        save_config_dict(temporary, dict(document))
        return temporary.read_text(encoding="utf-8")


def _wired_workflow_text(workspace: Workspace, document: Mapping[str, Any]) -> str:
    """Return the workflow text after ``apply_workflow_sync`` runs on a temporary copy."""
    overlay = workspace.overlay.get("workflow_text")
    if overlay is None and not workspace.workflow_path.is_file():
        msg = "this workspace has no workflow file"
        raise NoWorkflowFile(msg)
    start = (
        overlay
        if overlay is not None
        else read_confined_text(workspace.root, workspace.workflow_relative_path.as_posix())
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        config_target = root / ".mergecraft" / "config.yaml"
        config_target.parent.mkdir(parents=True, exist_ok=True)
        config_target.write_bytes(
            read_confined_bytes(workspace.root, workspace.config_relative_path.as_posix()) or b""
        )
        try:
            save_config_dict(config_target, dict(document))
        except (ValueError, yaml.YAMLError):
            raise DocumentHasErrors(
                [issue("error", "writer", "", "the config could not be written")]
            ) from None
        workflow_target = root / ".github" / "workflows" / "mergecraft.yml"
        workflow_target.parent.mkdir(parents=True, exist_ok=True)
        workflow_target.write_text(start, encoding="utf-8")
        try:
            change = apply_workflow_sync(root, workflow_target)
        except WorkflowSyncError:
            raise WiringFailure(
                "a provider is not registered — run mergecraft provider add first"
            ) from None
        except (WorkflowAuthManifestError, LogfireWorkflowError, typer.Exit):
            raise DocumentHasErrors(
                [issue("error", "workflow-wiring", "", "the workflow could not be wired")]
            ) from None
        if change is None:
            return start
        return change.new_text


def _apply_credentials(
    workspace: Workspace,
    document: Mapping[str, Any],
    agents: list[dict[str, Any]],
    state: FriendState | None,
) -> None:
    """Fill each chain entry's ``credential`` from its provider's status (spec §4.3)."""
    if not workspace.workflow_path.is_file() and "workflow_text" not in workspace.overlay:
        return
    rows = {row.provider: row for row in status_for_document(workspace, document, state)}
    for agent in agents:
        for entry in agent["modelChain"]:
            row = rows.get(str(entry["provider"]))
            if row is None:
                continue
            if row.workflow == "missing" or row.github == "missing":
                entry["credential"] = "missing"
            else:
                entry["credential"] = "wired"


def _digest(workspace: Workspace, relative: str) -> str:
    data = read_confined_bytes(workspace.root, relative)
    return "" if data is None else hashlib.sha256(data).hexdigest()


def _file_entry(path: str, before: str, after: str) -> dict[str, str]:
    diff = "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"{path} (before)",
            tofile=f"{path} (after)",
        )
    )
    return {"path": path, "before": before, "after": after, "diff": diff}


def _representable_issues(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    try:
        yaml.safe_dump(dict(document))
    except yaml.YAMLError as exc:
        return [issue("error", "document", "", str(exc))]
    return []


def _settings_issues(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    try:
        RepoSettings.model_validate(dict(document))
    except ValidationError as exc:
        return [
            issue(
                "error",
                "settings",
                ".".join(str(part) for part in error["loc"]),
                str(error["msg"]),
            )
            for error in exc.errors()
        ]
    return []


def _roster_issues(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    raw_agents = document.get("agents")
    if not isinstance(raw_agents, Mapping):
        return issues

    for name in raw_agents:
        try:
            validate_agent_name(str(name))
        except AgentRosterError as exc:
            issues.append(issue("error", "roster", f"agents.{name}", str(exc)))
        entry = raw_agents[name]
        if isinstance(entry, Mapping):
            issues.extend(
                issue("error", "roster", f"agents.{name}.{field}", problem)
                for field, problem in entry_problems(entry)
            )

    try:
        validate_single_orchestrator(raw_agents)
    except AgentRosterError as exc:
        issues.append(issue("error", "roster", "agents", str(exc)))

    nodes = tuple(
        AfterEdge(
            name=str(name),
            after=None if entry.get("after") is None else str(entry.get("after")),
        )
        for name, entry in raw_agents.items()
        if isinstance(entry, Mapping)
    )
    try:
        validate_after_graph(nodes)
    except RosterGraphError as exc:
        message = str(exc)
        if message.startswith("after: unknown agent"):
            message = "after: unknown agent, choose an existing agent"
        issues.append(issue("error", "graph", "agents", message))
    return issues


def _wiring_issues(workspace: Workspace, document: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not workspace.workflow_path.is_file():
        return []
    try:
        with spool_confined_file(
            workspace.root, workspace.workflow_relative_path.as_posix()
        ) as manifest:
            wired = parse_auth_manifest(manifest)
    except (WorkflowAuthManifestError, ValueError) as exc:
        return [issue("warning", "workflow", "", str(exc))]
    # Implicit agents run too, so their default chains need a wired provider as
    # much as the chains ``agents:`` spells out. A slug with no provider prefix
    # resolves through the registry at run time and names no provider to wire.
    unwired: list[tuple[str, str, str, str]] = []
    for agent, slot, slug in effective_model_slots(document):
        try:
            provider, _model = parse_model(slug)
        except ValueError:
            continue
        if provider.lower() not in wired:
            unwired.append((agent, slot, slug, provider.lower()))
    return [
        issue(
            "warning",
            "unwired-model",
            f"agents.{agent}.modelChain.{slot}",
            f"model {slug!r} is not wired into the workflow for provider {provider!r}",
            fix={"kind": "wire-workflow"},
        )
        for agent, slot, slug, provider in unwired
    ]


def _writer_issues(workspace: Workspace, document: Mapping[str, Any]) -> list[dict[str, Any]]:
    relative = workspace.config_relative_path.as_posix()
    data = read_confined_bytes(workspace.root, relative)
    if data is None:
        return []
    before = data.decode("utf-8")
    try:
        existing = safe_load_unique(before)
        if existing is not None and not isinstance(existing, Mapping):
            return [issue("error", "document", "", "the config must be a mapping")]
        after = _render_config(before, document)
        return _comment_warnings(before, after, document, existing or {})
    except YamlLimitError:
        raise
    except YamlLoadError as exc:
        # The error's own source is the writer's temporary copy, so name the file.
        message = f"{relative} could not be parsed ({exc.reason}){exc.position}"
        return [issue("error", "document", "", message)]
    except yaml.YAMLError as exc:
        return [issue("error", "document", "", str(exc))]
    except ValueError as exc:
        return [issue("error", "writer", "", str(exc))]


def _comment_warnings(
    before: str, after: str, document: Mapping[str, Any], before_data: Mapping[str, Any]
) -> list[dict[str, Any]]:
    after_data = dict(document)
    changed = [
        str(key)
        for key in after_data
        if key not in before_data or before_data.get(key) != after_data.get(key)
    ]
    changed.extend(str(key) for key in before_data if key not in after_data)
    if not changed:
        return []

    before_comments = _block_comments(before.splitlines())
    after_comments = Counter(
        line.strip() for line in after.splitlines() if line.strip().startswith("#")
    )
    total = 0
    blocks: list[str] = []
    for key in changed:
        removed_here = 0
        for comment in before_comments.get(key, []):
            if after_comments[comment] > 0:
                after_comments[comment] -= 1
            else:
                removed_here += 1
        if removed_here:
            total += removed_here
            blocks.append(key)
    if not total:
        return []
    named = ", ".join(blocks)
    return [
        issue(
            "warning",
            "comments-removed",
            blocks[0],
            f"saving removes {total} comment line(s) from {named}",
        )
    ]


def _block_comments(lines: list[str]) -> dict[str, list[str]]:
    blocks: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines:
        stripped = line.strip()
        if line and not line[0].isspace() and not stripped.startswith(("#", "-")):
            current = line.split(":", 1)[0]
            blocks.setdefault(current, [])
        elif current is not None and stripped.startswith("#"):
            blocks[current].append(stripped)
    return blocks


def _effective_agents(
    document: Mapping[str, Any], explicit: Mapping[str, Any]
) -> list[dict[str, Any]]:
    try:
        settings = RepoSettings.model_validate(dict(document))
        registry = load_registry(settings=settings)
    except (ValidationError, ValueError):
        return [
            _agent_from_entry(str(name), entry)
            for name, entry in explicit.items()
            if isinstance(entry, Mapping)
        ]

    names = [str(name) for name in explicit]
    for role in _REQUIRED_ROLES:
        if role not in names:
            names.append(role)
    # Look bindings up by their configuration key. ``resolve_agent_ref`` treats a
    # role name as "the primary binding of that role", which is another agent as
    # soon as a custom reviewer is declared without an explicit ``reviewer``: the
    # implicit one would then be drawn with that agent's chain and ``after``.
    by_key: dict[str, AgentBinding] = {}
    for role in AgentRole:
        by_key.update(registry.ordered_role_entries(role))
    agents: list[dict[str, Any]] = []
    for name in names:
        try:
            binding = by_key[name] if name in by_key else registry.resolve_agent_ref(name)
        except (KeyError, RegistryValidationError):
            entry = explicit.get(name)
            if isinstance(entry, Mapping):
                agents.append(_agent_from_entry(name, entry))
            continue
        raw_entry = explicit.get(name)
        required = (
            bool(raw_entry.get("required", False)) if isinstance(raw_entry, Mapping) else False
        )
        agents.append(
            {
                "name": name,
                "role": binding.role.value,
                "lens": binding.lens,
                "after": binding.after,
                "required": required,
                "timeoutS": binding.timeout_s,
                "level": 0,
                "explicit": name in explicit,
                "deletable": False,
                "modelChain": _chain_payload(binding.model_chain),
            }
        )
    return agents


def _agent_from_entry(name: str, entry: Mapping[str, Any]) -> dict[str, Any]:
    chain = entry.get("modelChain")
    slugs = [str(slug) for slug in chain] if isinstance(chain, list) else []
    try:
        timeout_s = int(entry.get("timeoutS", 600))
    except (TypeError, ValueError):
        timeout_s = 600
    return {
        "name": name,
        "role": effective_roster_role(name, entry) or "reviewer",
        "lens": entry.get("lens") if isinstance(entry.get("lens"), str) else None,
        "after": str(entry["after"]) if entry.get("after") is not None else None,
        "required": bool(entry.get("required", False)),
        "timeoutS": timeout_s,
        "level": 0,
        "explicit": True,
        "deletable": False,
        "modelChain": _chain_payload(slugs),
    }


def _chain_payload(slugs: Any) -> list[dict[str, str]]:
    return [
        {
            "slot": f"p{index}",
            "slug": str(slug),
            "provider": _provider(str(slug)),
            "credential": "unknown",
        }
        for index, slug in enumerate(slugs)
    ]


def _provider(slug: str) -> str:
    try:
        provider, _model = parse_model(slug)
    except ValueError:
        return slug.split("/", 1)[0].lower()
    return provider.lower()


def _apply_levels(agents: list[dict[str, Any]]) -> None:
    nodes = tuple(AfterEdge(name=agent["name"], after=agent["after"]) for agent in agents)
    try:
        levels = dispatch_levels(nodes)
    except RosterGraphError:
        levels = dict.fromkeys((agent["name"] for agent in agents), 0)
    for agent in agents:
        agent["level"] = levels.get(agent["name"], 0)


def _apply_deletable(agents: list[dict[str, Any]]) -> None:
    counts = Counter(agent["role"] for agent in agents)
    for agent in agents:
        last_required = agent["role"] in REQUIRED_ROSTER_ROLES and counts[agent["role"]] <= 1
        agent["deletable"] = bool(agent["explicit"]) and not last_required


__all__ = [
    "DocumentHasErrors",
    "DocumentWriteFailed",
    "NoWorkflowFile",
    "StaleDocument",
    "WiringFailure",
    "WorkspaceNotWritable",
    "check",
    "file_hashes",
    "issue",
    "load_document",
    "preview",
    "save",
    "view",
]
