"""Per-provider credential status for the local editor (spec §4.3, §9).

A status row answers one question for one provider: can CI authenticate it from
this workspace? The workflow file says which providers are wired, the repository
Actions secrets say whether the key is present, and the workspace's ``.env``
says whether a local run has it. No secret value is read through this module;
the local reader loads the file only, never the process environment.
"""

from __future__ import annotations

import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from mergecraft.agents.registry import AgentBinding, AgentRole, load_registry
from mergecraft.cli.local_env import local_env_path_for_cwd
from mergecraft.cli.provider_cmd import indexed_credential_keys
from mergecraft.cli.provider_status import list_repo_secrets
from mergecraft.config.agent_roster import AgentRosterError, load_roster
from mergecraft.config.env import LocalDotEnv
from mergecraft.config.io import load_config_dict
from mergecraft.config.provider_registry import default_auth_kind_for_label
from mergecraft.config.roster_unwired import iter_roster_model_slots
from mergecraft.config.runtime_provider_registry import lookup_registry_entry
from mergecraft.config.settings import RepoSettings
from mergecraft.friend.safe_files import read_confined_text, spool_confined_file
from mergecraft.models import is_auto_tier, parse_model
from mergecraft.utils.git_hardening import read_remote_origin_url
from mergecraft.workflow.auth_manifest import (
    WorkflowAuthManifestError,
    flat_credential_env_keys,
    parse_auth_manifest,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import Workspace

#: How long one repository's Actions-secret answer is reused.
GITHUB_TTL_SECONDS = 30.0

_GITHUB_CACHE: dict[str, tuple[float, list[str] | None]] = {}

#: A GitHub origin URL in its https, ssh or scp form; the host must be GitHub.
_GITHUB_ORIGIN = re.compile(
    r"^(?:https?://(?:[^@/]+@)?|ssh://git@|git://(?:[^@/]+@)?|git@)?github\.com[:/]+"
    r"([^/]+)/(.+?)(?:\.git)?/*$"
)

_API_KEY = "api_key"


@dataclass(frozen=True, slots=True)
class ProviderStatus:
    """One provider's credential state, as the page draws it."""

    provider: str
    auth_kind: str
    secret_names: tuple[str, ...]
    workflow: str
    github: str
    local: str
    terminal_command: str | None

    def payload(self) -> dict[str, Any]:
        """Return the JSON shape the route serves."""
        return {
            "provider": self.provider,
            "authKind": self.auth_kind,
            "secretNames": list(self.secret_names),
            "workflow": self.workflow,
            "github": self.github,
            "local": self.local,
            "terminalCommand": self.terminal_command,
        }


def clear_github_cache(repo: str | None = None) -> None:
    """Drop one repository's cached answer, or every answer when *repo* is ``None``."""
    if repo is None:
        _GITHUB_CACHE.clear()
        return
    _GITHUB_CACHE.pop(repo.lower(), None)


def status(workspace: Workspace, state: FriendState | None = None) -> list[ProviderStatus]:
    """Return one row per provider named by the workspace's committed roster."""
    try:
        with spool_confined_file(workspace.root, workspace.config_relative_path.as_posix()) as path:
            document = load_config_dict(path)
    except (OSError, ValueError, yaml.YAMLError):
        return []
    return status_for_document(workspace, document, state)


def status_for_document(
    workspace: Workspace,
    document: Mapping[str, Any],
    state: FriendState | None = None,
) -> list[ProviderStatus]:
    """Return one row per provider named by *document*'s roster."""
    settings = _settings(document)
    providers = _providers(document)
    wired = _wired_providers(workspace)
    secrets = _local_secrets(workspace)
    return [_row(provider, workspace, settings, wired, secrets, state) for provider in providers]


def _row(
    provider: str,
    workspace: Workspace,
    settings: RepoSettings | None,
    wired: frozenset[str],
    local_secrets: Mapping[str, str],
    state: FriendState | None,
) -> ProviderStatus:
    entry = lookup_registry_entry(settings, provider)
    auth_kind = _auth_kind(provider, entry)
    names = _secret_names(provider, entry)
    return ProviderStatus(
        provider=provider,
        auth_kind=auth_kind,
        secret_names=names,
        workflow="wired" if provider in wired else "missing",
        github=_github_state(workspace, names, state),
        local=_local_state(workspace, names, local_secrets),
        terminal_command=_terminal_command(provider, auth_kind, workspace),
    )


def _settings(document: Mapping[str, Any]) -> RepoSettings | None:
    try:
        return RepoSettings.model_validate(dict(document))
    except ValueError:
        return None


def effective_model_slots(document: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """Return ``(agent, slot, slug)`` for every model the pipeline would use.

    The roster in ``agents:`` only lists what the file spells out. A reviewer or
    verifier the file leaves implicit still runs with the registry's default
    chain, and CI must authenticate those models too, so they are included.
    When the registry cannot load the document, the explicit roster is used.
    """
    explicit = document.get("agents")
    names = [str(name) for name in explicit] if isinstance(explicit, dict) else []
    settings = _settings(document)
    if settings is not None:
        try:
            registry = load_registry(settings=settings)
        except ValueError:
            registry = None
        if registry is not None:
            by_key: dict[str, AgentBinding] = {}
            for role in AgentRole:
                by_key.update(registry.ordered_role_entries(role))
            for role_name in (AgentRole.reviewer.value, AgentRole.verifier.value):
                if role_name not in names:
                    names.append(role_name)
            # An auto tier ("auto/efficient") is not a provider: it picks a model
            # at run time, so it names no credential to check or wire.
            return [
                (name, f"p{index}", str(slug))
                for name in names
                if name in by_key
                for index, slug in enumerate(by_key[name].model_chain)
                if not is_auto_tier(str(slug))
            ]
    try:
        roster = load_roster(document)
    except (AgentRosterError, ValueError):
        return []
    return list(iter_roster_model_slots(roster))


def _providers(document: Mapping[str, Any]) -> list[str]:
    providers: list[str] = []
    for _agent, _slot, slug in effective_model_slots(document):
        try:
            provider, _model = parse_model(slug)
        except ValueError:
            continue
        key = provider.lower()
        if key not in providers:
            providers.append(key)
    return providers


def _auth_kind(provider: str, entry: Any) -> str:
    if entry is not None:
        stored = (entry.auth_kind or "").strip().lower()
        if stored:
            return stored
    return default_auth_kind_for_label(provider) or _API_KEY


def _secret_names(provider: str, entry: Any) -> tuple[str, ...]:
    if entry is not None:
        keys = indexed_credential_keys(
            {
                "label": entry.label,
                "envIndex": entry.env_index,
                "authKind": entry.auth_kind or _API_KEY,
            }
        )
        return tuple(keys)
    keys = flat_credential_env_keys(provider)
    return tuple(keys) if keys else (f"{provider.upper()}_API_KEY",)


def _wired_providers(workspace: Workspace) -> frozenset[str]:
    text = workspace.overlay.get("workflow_text")
    if text is None:
        try:
            text = read_confined_text(workspace.root, workspace.workflow_relative_path.as_posix())
        except ValueError:
            # A workflow that is not valid UTF-8 cannot name a provider; the manifest
            # reader reports the same empty set, and the routes keep answering.
            return frozenset()
    if not text:
        return frozenset()
    with tempfile.TemporaryDirectory() as tmp:
        manifest = Path(tmp) / "mergecraft.yml"
        manifest.write_text(text, encoding="utf-8")
        return _manifest(manifest)


def _manifest(path: Path) -> frozenset[str]:
    try:
        return parse_auth_manifest(path)
    except (WorkflowAuthManifestError, ValueError):
        return frozenset()


def _local_secrets(workspace: Workspace) -> dict[str, str]:
    if workspace.kind != "local":
        return {}
    return LocalDotEnv.from_file(local_env_path_for_cwd(workspace.root)).raw_values()


def _local_state(
    workspace: Workspace,
    names: tuple[str, ...],
    local_secrets: Mapping[str, str],
) -> str:
    if workspace.kind != "local":
        return "missing"
    return "set" if any(str(local_secrets.get(name, "")).strip() for name in names) else "missing"


def repo_slug(workspace: Workspace) -> str | None:
    """Return the workspace's ``owner/repo``, reading a local checkout's origin when needed."""
    if workspace.repo is not None:
        return workspace.repo
    if workspace.kind != "local":
        return None
    try:
        url = read_remote_origin_url(str(workspace.root.resolve()))
    except (RuntimeError, OSError):
        return None
    match = _GITHUB_ORIGIN.match(url.strip())
    return f"{match.group(1)}/{match.group(2)}" if match else None


def _github_state(workspace: Workspace, names: tuple[str, ...], state: FriendState | None) -> str:
    if state is not None and not state.github.available():
        return "unknown"
    slug = repo_slug(workspace)
    if slug is None or not names:
        return "unknown"
    secrets = _repo_secret_names(slug)
    if secrets is None:
        return "unknown"
    present = set(secrets)
    return "set" if any(name in present for name in names) else "missing"


def _repo_secret_names(repo: str) -> list[str] | None:
    key = repo.lower()
    now = time.monotonic()
    cached = _GITHUB_CACHE.get(key)
    if cached is not None and now - cached[0] < GITHUB_TTL_SECONDS:
        return cached[1]
    names = list_repo_secrets(repo)
    _GITHUB_CACHE[key] = (now, names)
    return names


def _terminal_command(provider: str, auth_kind: str, workspace: Workspace) -> str | None:
    if auth_kind == _API_KEY:
        return None
    scope = "both" if workspace.kind == "local" else "github"
    return f"mergecraft provider auth {provider} --scope {scope}"


__all__ = [
    "GITHUB_TTL_SECONDS",
    "ProviderStatus",
    "clear_github_cache",
    "effective_model_slots",
    "repo_slug",
    "status",
    "status_for_document",
]
