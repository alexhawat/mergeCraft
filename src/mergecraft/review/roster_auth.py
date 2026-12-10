"""Roster ↔ workflow auth manifest validation (wave plan 11 / W7, D1a)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from mergecraft.config.agent_roster import load_roster
from mergecraft.config.io import config_path_for_root, load_config_dict
from mergecraft.config.roster_unwired import collect_unwired_roster_models, iter_roster_model_slots
from mergecraft.config.runtime_provider_registry import (
    credential_env_keys_for_entry,
    lookup_registry_entry,
)
from mergecraft.models import parse_model
from mergecraft.workflow.auth_manifest import (
    DEFAULT_WORKFLOW_RELATIVE_PATH,
    WorkflowAuthManifestError,
    parse_auth_manifest,
    secret_name_to_provider_label,
    workflow_secret_bindings,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.config.settings import RepoSettings
    from mergecraft.config.settings_snapshot import RepoSettingsSnapshot


class RosterAuthError(RuntimeError):
    """Raised when roster models reference providers CI cannot authenticate."""


class RosterSecretEmptyError(RuntimeError):
    """Raised when a wired provider's secret is unset at run time."""


def _roster_slugs_from_config(raw: dict[str, object]) -> tuple[str, ...]:
    roster = load_roster(raw)
    slugs: list[str] = []
    for entry in roster.entries:
        slugs.extend(entry.model_chain)
    return tuple(slugs)


def _roster_slugs_from_settings(settings: RepoSettings) -> tuple[str, ...]:
    slugs: list[str] = []
    for binding in settings.agents.values():
        chain = binding.model_chain
        if not chain:
            continue
        slugs.extend(chain)
    return tuple(slugs)


def _format_unwired_message(*, agent: str, slot: str, provider: str) -> str:
    return (
        f"provider {provider!r} has no credential step in mergecraft.yml "
        f"(agent {agent!r} slot {slot} is unwired) — wire it with "
        f"`mergecraft workflow provider add --label {provider}` or choose a different model"
    )


def _format_empty_secrets_message(*, entries: tuple[tuple[str, str], ...]) -> str:
    lines = [
        "one or more GitHub Actions secrets required by the roster are empty — "
        "set each secret (for example `mergecraft provider auth <label>` or "
        "`gh secret set <name>`):"
    ]
    for secret_name, provider in entries:
        lines.append(f"- {secret_name!r} (provider {provider!r})")
    return "\n".join(lines)


def _parse_auth_manifest_or_raise(workflow_path: Path) -> frozenset[str]:
    try:
        return parse_auth_manifest(workflow_path)
    except WorkflowAuthManifestError as exc:
        raise RosterAuthError(str(exc)) from exc


def _provider_for_secret(secret_name: str) -> str:
    label = secret_name_to_provider_label(secret_name)
    return label or secret_name.lower().removesuffix("_api_key")


def _acceptable_env_keys_for_slug(
    *,
    settings: RepoSettings,
    slug: str,
    wired: frozenset[str],
) -> tuple[str, ...]:
    """Return the env keys that can satisfy *slug*, as alternatives (OR).

    Every key here is one way to authenticate the provider, not a separate
    requirement. Demanding ``LLM_PROVIDER_<N>_API_KEY`` specifically failed the
    seeded providers outright: ``default_auth_kind_for_label`` gives Anthropic
    ``oauth`` and OpenAI/Codex ``device_code``, whose credentials arrive as
    ``..._CLAUDE_CODE_OAUTH_TOKEN`` and ``..._CODEX_AUTH_JSON``. A repo that
    followed the documented ``mergecraft provider auth claude`` quick-start was
    correctly configured and still failed closed at run start.
    """
    try:
        provider, _model_id = parse_model(slug)
    except ValueError as exc:
        raise RosterAuthError(str(exc)) from exc
    provider_key = provider.lower()
    if provider_key not in wired:
        return ()

    entry = lookup_registry_entry(settings, provider_key)
    if entry is not None:
        return credential_env_keys_for_entry(entry)

    from mergecraft.workflow.auth_manifest import flat_credential_env_keys

    return flat_credential_env_keys(provider_key)


def _bound_slot_sources(settings: RepoSettings) -> dict[str, list[str]]:
    """Return the bound variable names per slug, in roster position order.

    A bound position is keyed by its own variable, so the provider's fixed
    secrets are not what a run must find for it. The lists are consumed one
    entry per occurrence so a chain that names one slug twice keeps two slots.
    """
    sources: dict[str, list[str]] = {}
    for binding in settings.agents.values():
        if not binding.credential_env or not binding.model_chain:
            continue
        for slug, source in zip(binding.model_chain, binding.credential_env, strict=False):
            sources.setdefault(slug, []).append(source)
    return sources


def _empty_secrets_for_roster(
    *,
    settings: RepoSettings,
    workflow_path: Path,
    roster_slugs: tuple[str, ...],
    wired: frozenset[str],
    env_to_secret: dict[str, str] | None = None,
) -> tuple[str, ...]:
    if env_to_secret is None:
        env_to_secret = {
            env_key: secret_name for env_key, secret_name in workflow_secret_bindings(workflow_path)
        }
    bound = _bound_slot_sources(settings)
    empty: list[str] = []
    seen: set[str] = set()
    for slug in roster_slugs:
        bound_here = bound.get(slug)
        if bound_here:
            # Its own variable is the availability check; a missing one is the
            # roster's existing missing-credential degradation, not a secret
            # the workflow must define under the provider's fixed name.
            bound_here.pop(0)
            continue
        env_keys = _acceptable_env_keys_for_slug(settings=settings, slug=slug, wired=wired)
        if not env_keys:
            continue
        # The keys are alternatives: any one of them authenticates this
        # provider, so only an empty set of *all* of them is a missing secret.
        if any(os.environ.get(env_key, "").strip() for env_key in env_keys):
            continue
        secret_name = _secret_name_to_report(env_keys, env_to_secret)
        if secret_name in seen:
            continue
        seen.add(secret_name)
        empty.append(secret_name)
    return tuple(empty)


def _secret_name_to_report(
    env_keys: tuple[str, ...],
    env_to_secret: dict[str, str],
) -> str:
    """Name the secret an operator should set when no alternative is present.

    Prefer a key the workflow actually binds, so the message names the secret
    that repo is wired for rather than a generic API-key spelling it never uses.
    """
    for env_key in env_keys:
        if env_key in env_to_secret:
            return env_to_secret[env_key]
    return env_keys[0]


def _require_workflow_wiring_for_roster() -> bool:
    """CI runs must match the workflow auth manifest; local CLI runs may use config.local only."""
    return os.environ.get("GITHUB_ACTIONS", "").strip().lower() == "true"


def validate_roster_against_auth_manifest(
    *,
    repo_root: Path,
    workflow_path: Path,
    roster_slugs: tuple[str, ...] | None = None,
    empty_secrets: tuple[str, ...] | None = None,
    settings: RepoSettings | None = None,
    require_workflow_wiring: bool | None = None,
) -> None:
    """Fail closed when the roster names providers absent from the workflow manifest."""
    resolved_root = repo_root.resolve()
    raw = load_config_dict(config_path_for_root(resolved_root))
    slugs = roster_slugs if roster_slugs is not None else _roster_slugs_from_config(raw)
    if not slugs and empty_secrets is None:
        return

    roster = load_roster(raw)
    wiring_required = (
        require_workflow_wiring
        if require_workflow_wiring is not None
        else _require_workflow_wiring_for_roster()
    )
    wired: frozenset[str] = frozenset()
    if wiring_required:
        wired = _parse_auth_manifest_or_raise(workflow_path)
    if wiring_required:
        if roster_slugs is None:
            try:
                unwired = collect_unwired_roster_models(roster=roster, wired_providers=wired)
            except ValueError as exc:
                raise RosterAuthError(str(exc)) from exc
            for agent_name, slot, _slug, provider_key in unwired:
                raise RosterAuthError(
                    _format_unwired_message(agent=agent_name, slot=slot, provider=provider_key)
                )
        else:
            slug_to_slots: dict[str, list[tuple[str, str]]] = {}
            for agent_name, slot, slug in iter_roster_model_slots(roster):
                slug_to_slots.setdefault(slug, []).append((agent_name, slot))
            for slug in slugs:
                try:
                    provider, _model_id = parse_model(slug)
                except ValueError as exc:
                    raise RosterAuthError(str(exc)) from exc
                provider_key = provider.lower()
                if provider_key in wired:
                    continue
                slots = slug_to_slots.get(slug, [("roster", "p0")])
                agent_name, slot = slots[0]
                raise RosterAuthError(
                    _format_unwired_message(agent=agent_name, slot=slot, provider=provider_key)
                )

    wired_for_secrets = wired
    if not wiring_required and slugs:
        providers_in_roster: set[str] = set()
        for slug in slugs:
            try:
                provider, _model_id = parse_model(slug)
            except ValueError as exc:
                raise RosterAuthError(str(exc)) from exc
            providers_in_roster.add(provider.lower())
        wired_for_secrets = frozenset(providers_in_roster)

    resolved_empty = empty_secrets
    if resolved_empty is None and settings is not None and roster_slugs is not None:
        if wiring_required:
            env_to_secret = {
                env_key: secret_name
                for env_key, secret_name in workflow_secret_bindings(workflow_path)
            }
        else:
            try:
                env_to_secret = {
                    env_key: secret_name
                    for env_key, secret_name in workflow_secret_bindings(workflow_path)
                }
            except WorkflowAuthManifestError:
                env_to_secret = {}
        resolved_empty = _empty_secrets_for_roster(
            settings=settings,
            workflow_path=workflow_path,
            roster_slugs=roster_slugs,
            wired=wired_for_secrets,
            env_to_secret=env_to_secret,
        )

    if resolved_empty:
        entries: list[tuple[str, str]] = []
        for secret_name in resolved_empty:
            provider = _provider_for_secret(secret_name)
            entries.append((secret_name, provider))
        raise RosterSecretEmptyError(_format_empty_secrets_message(entries=tuple(entries)))


def validate_roster_at_run_start(
    *,
    snapshot: RepoSettingsSnapshot,
    workflow_path: Path | None = None,
    require_workflow_wiring: bool | None = None,
) -> None:
    """Validate snapshot roster slugs against the workflow auth manifest (D9)."""
    resolved_workflow = (
        workflow_path
        if workflow_path is not None
        else snapshot.repo_root / DEFAULT_WORKFLOW_RELATIVE_PATH
    )
    slugs = _roster_slugs_from_settings(snapshot.settings)
    validate_roster_against_auth_manifest(
        repo_root=snapshot.repo_root,
        workflow_path=resolved_workflow,
        roster_slugs=slugs,
        settings=snapshot.settings,
        require_workflow_wiring=require_workflow_wiring,
    )


__all__ = [
    "RosterAuthError",
    "RosterSecretEmptyError",
    "validate_roster_against_auth_manifest",
    "validate_roster_at_run_start",
]
