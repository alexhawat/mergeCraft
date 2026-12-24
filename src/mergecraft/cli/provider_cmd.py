"""``mergecraft provider`` — operator provider registry (#477 / BA)."""

from __future__ import annotations

import getpass
import os
import re
import shutil
import subprocess
import sys
import tempfile
import warnings
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
import yaml
from pydantic import NonNegativeInt, TypeAdapter, ValidationError

from mergecraft.cli.consoles import err_console as console
from mergecraft.cli.errors import cli_bail, credential_option
from mergecraft.cli.exits import CLI_SUCCESS_EXIT_CODE, CLI_USAGE_EXIT_CODE
from mergecraft.cli.local_env import (
    local_env_path_for_cwd,
    local_env_path_for_process_cwd,
)
from mergecraft.cli.typer_group import mergecraft_typer
from mergecraft.config.env import LocalDotEnv
from mergecraft.config.io import load_config_dict as _load_config_dict_raw
from mergecraft.config.io import patch_config_dict
from mergecraft.config.io import save_config_dict as _write_config_dict
from mergecraft.config.layered import config_parse_error
from mergecraft.config.provider_registry import (
    BUILTIN_HARNESS_DEFAULTS,
    InvalidEnvIndexError,
    allocate_env_index,
    default_auth_kind_for_label,
    default_harness_for_label,
    entry_env_index,
    harness_supports_provider,
    list_supported_harnesses,
    supported_harness_names,
    validate_http_url,
)
from mergecraft.config.runtime_provider_registry import SEED_PROVIDER_URLS
from mergecraft.config.settings import _DEFAULT_CONFIG_REL
from mergecraft.config.yaml_unique import YamlLimitError
from mergecraft.models import PROVIDERS

if TYPE_CHECKING:
    from mergecraft.cli.auth_cmd import AuthTarget

AUTH_KIND_API_KEY = "api_key"
AUTH_KIND_OAUTH = "oauth"
AUTH_KIND_DEVICE_CODE = "device_code"
AUTH_KIND_CLOUD_CHAIN = "cloud_chain"
AUTH_KIND_OPENCODE_ZEN = "opencode_zen"

AUTH_KIND_PRIMARY_SUFFIX: dict[str, str] = {
    AUTH_KIND_API_KEY: "API_KEY",
    AUTH_KIND_OAUTH: "CLAUDE_CODE_OAUTH_TOKEN",
    AUTH_KIND_DEVICE_CODE: "CODEX_AUTH_JSON",
    AUTH_KIND_OPENCODE_ZEN: "OPENCODE_AUTH_JSON",
}

BEDROCK_CLOUD_SUFFIXES: tuple[str, ...] = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
)

VERTEX_CLOUD_SUFFIXES: tuple[str, ...] = ("GOOGLE_APPLICATION_CREDENTIALS",)

LEGACY_API_KEY_MIGRATIONS: dict[str, tuple[str, str]] = {
    "OPENAI_API_KEY": ("openai", "API_KEY"),
    "ANTHROPIC_API_KEY": ("anthropic", "API_KEY"),
    "GEMINI_API_KEY": ("google", "API_KEY"),
    "CURSOR_API_KEY": ("cursor", "API_KEY"),
    "DEEPSEEK_API_KEY": ("deepseek", "API_KEY"),
    "TOKENHUB_API_KEY": ("tokenhub", "API_KEY"),
    "MERGECRAFT_CUSTOM_PROVIDER_API_KEY": ("minimax", "API_KEY"),
    "OPENCODE_API_KEY": ("opencode", "API_KEY"),
}

LEGACY_LABEL_TO_API_KEY_ENV: dict[str, str] = {
    label: legacy_key for legacy_key, (label, _suffix) in LEGACY_API_KEY_MIGRATIONS.items()
}

CUSTOM_PROVIDER_BASE_URL_ENV = "MERGECRAFT_CUSTOM_PROVIDER_BASE_URL"

BEDROCK_LEGACY_CONFIG_KEYS: tuple[str, ...] = ("AWS_REGION", "AWS_DEFAULT_REGION")
VERTEX_LEGACY_CONFIG_KEYS: tuple[str, ...] = ("GOOGLE_CLOUD_PROJECT", "VERTEX_LOCATION")

ENV_STRUCTURE_KEYS_TO_REMOVE_ON_APPLY: frozenset[str] = frozenset()

# Highest env index ``provider delete`` has freed; see ``allocate_env_index`` (D3).
ENV_INDEX_HIGH_WATER_KEY = "providersEnvIndexHighWater"
# A ``.env`` or process-env key that belongs to env index ``N``: the indexed
# ``LLM_PROVIDER_<N>*`` keys and the workflow's ``MERGECRAFT_CUSTOM_PROVIDER_*_<N>``.
_INDEXED_ENV_KEY_RE = re.compile(
    r"^(?:LLM_PROVIDER_(\d+)(?:_.*)?|MERGECRAFT_CUSTOM_PROVIDER_(?:API_KEY|BASE_URL)_(\d+))$"
)
# Reads an env index exactly as ``RepoSettings`` validates one.
_ENV_INDEX: TypeAdapter[int] = TypeAdapter(NonNegativeInt)

_LEGACY_CREDENTIAL_WARNED_KEYS: set[str] = set()

_PROVIDER_AUTH_SCOPE_OPTION: str | None = typer.Option(
    None,
    "--scope",
    "-s",
    help=(
        "Where to persist credentials: 'local' (.env only), 'github' "
        "(gh secret set, the default), or 'both'."
    ),
)

app = mergecraft_typer(
    help="Add, list, edit, and delete LLM providers in the operator registry.",
    no_args_is_help=True,
)


@dataclass(frozen=True, slots=True)
class ProviderRegistry:
    """In-memory view of ``providers:`` from config (no ``PROVIDERS`` consult)."""

    entries: tuple[dict[str, Any], ...]

    def get(self, label: str) -> dict[str, Any] | None:
        return self.lookup(label)

    def lookup(self, label: str) -> dict[str, Any] | None:
        lowered = label.strip().lower()
        for entry in self.entries:
            if str(entry.get("label", "")).lower() == lowered:
                return entry
        return None

    def labels(self) -> list[str]:
        return [str(entry["label"]) for entry in self.entries if entry.get("label")]


def _config_path(cwd: Path) -> Path:
    return (cwd / _DEFAULT_CONFIG_REL).resolve()


def _env_path(cwd: Path | None = None) -> Path:
    """Return the ``.env`` paired with :func:`_config_path` for *cwd*.

    A ``--cwd`` is taken literally, exactly as ``_config_path`` takes it, so
    the registry a command reads and the ``.env`` it writes always name the
    same directory. Walking to the git root for the ``.env`` alone would both
    split that pair and make ``provider add`` require a repository it never
    needed before (#654: 35 tests exercise a plain non-repo tmp dir).

    Typer defaults ``--cwd`` to ``Path(".")``, so the ``cwd=None`` branch is
    reached only by the internal helpers that have nothing but the process
    working directory; those keep the git-root walk-up the no-``--cwd`` writers
    use.
    """
    if cwd is not None:
        return local_env_path_for_cwd(cwd)
    return local_env_path_for_process_cwd()


def _auth_repo_root(cwd: Path | None) -> Path:
    """Return the directory that holds the provider registry for an auth write.

    An explicit ``--cwd`` wins, exactly as it does for every other ``provider``
    command; an omitted one means the checkout root, which is also where the
    legacy commands' ``.env`` lands. The registry deliberately does *not* follow
    ``MERGECRAFT_ENV``: that override names the ``.env`` only (see
    :mod:`mergecraft.cli.local_env`), while ``--cwd`` owns the repository config
    — pairing the registry to the override would make a pinned env file silently
    disable the indexed path (#1557).
    """
    if cwd is not None:
        return cwd
    from mergecraft.cli.target_dir import implicit_repo_root

    return implicit_repo_root()


def _load_config_dict(path: Path) -> dict[str, Any]:
    """Load the repo config mapping for a CLI read or write.

    An unparseable file raises :class:`ConfigParseError`, which the CLI group
    maps to the configuration exit code; other value errors bail the same way.
    """
    try:
        return _load_config_dict_raw(path)
    except (OSError, UnicodeDecodeError, yaml.YAMLError, YamlLimitError) as exc:
        raise config_parse_error(path, exc) from exc
    except ValueError as exc:
        cli_bail(str(exc))


def _provider_entries(data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = data.get("providers")
    if raw is None:
        return []
    if not isinstance(raw, list):
        cli_bail("providers must be a list in config")
    return [entry for entry in raw if isinstance(entry, dict)]


def _parse_env_index(raw: object) -> int | None:
    """Return *raw* as an env index, parsed as ``RepoSettings`` parses one, or ``None``."""
    try:
        return _ENV_INDEX.validate_python(raw)
    except ValidationError:
        return None


def _env_index_high_water(data: Mapping[str, Any]) -> int:
    raw = data.get(ENV_INDEX_HIGH_WATER_KEY)
    if raw is None:
        return 0
    parsed = _parse_env_index(raw)
    if parsed is None:
        cli_bail(f"{ENV_INDEX_HIGH_WATER_KEY} must be a non-negative integer, got {raw!r}")
    return parsed


def _occupied_env_indices(env_path: Path | None) -> set[int]:
    """Return every ``N`` that still has a key in *env_path* or the process environment."""
    keys = set(os.environ)
    if env_path is not None:
        keys.update(_read_env_map(env_path))
    occupied: set[int] = set()
    for key in keys:
        match = _INDEXED_ENV_KEY_RE.match(key)
        if match is not None:
            occupied.add(int(match.group(1) or match.group(2)))
    return occupied


def allocate_registry_env_index(
    data: Mapping[str, Any],
    entries: Sequence[Mapping[str, Any]],
    *,
    env_path: Path | None = None,
) -> int:
    """Allocate the next env index for the registry in *data*; never a freed one (D3).

    A row whose ``envIndex`` is not an integer exits with the configuration code
    and names the provider, instead of a traceback (#1592).
    """
    try:
        return allocate_env_index(
            entries,
            high_water=_env_index_high_water(data),
            occupied=_occupied_env_indices(env_path),
        )
    except InvalidEnvIndexError as exc:
        cli_bail(str(exc))


def registry_env_index(entry: Mapping[str, Any]) -> int:
    """Return a registry row's ``envIndex``, or exit with the configuration code.

    The message names the provider and the ``envIndex`` field (#1592).
    """
    try:
        return entry_env_index(entry)
    except InvalidEnvIndexError as exc:
        cli_bail(str(exc))


class ProviderLabelWriteError(OSError):
    """The local ``LLM_PROVIDER_<N>`` label of a new registration did not land."""


def _write_env_label(env_index: int, label: str, cwd: Path | None = None) -> None:
    """Write ``LLM_PROVIDER_<N>=<label>`` into the ``.env`` paired with *cwd*.

    Raises:
        ProviderLabelWriteError: When the ``.env`` write failed.
    """
    from mergecraft.cli.auth_cmd import write_env_value

    key = _indexed_label_key(env_index)
    env_path = _env_path(cwd)
    if not write_env_value(env_path, key, label):
        msg = f"could not write {key} to {env_path}"
        raise ProviderLabelWriteError(msg)


def _restore_env_file(env_path: Path, before: bytes | None) -> None:
    """Put *env_path* back exactly as it was: *before* bytes, or absent when ``None``."""
    try:
        if before is None:
            env_path.unlink(missing_ok=True)
        else:
            env_path.write_bytes(before)
    except OSError as exc:
        console.print(f"[yellow]could not restore {env_path}: {exc}[/yellow]")


def register_provider_entry(
    config_path: Path,
    data: dict[str, Any],
    entries: list[dict[str, Any]],
    entry: dict[str, Any],
    *,
    cwd: Path | None,
    write_config: Callable[[Path, dict[str, Any]], None],
) -> None:
    """Persist a new registry row and its local ``.env`` label, or neither (#1593).

    The label is written first, after snapshotting the ``.env`` it goes into.
    When the config write then fails, the snapshot is restored byte for byte,
    and a ``.env`` the label write created is removed again. A label write that
    fails leaves both files as they were, so repeating the command allocates the
    same index; writing the row first would strand it and make the retry fail
    the duplicate-label check.

    Raises:
        ProviderLabelWriteError: When the label write failed; nothing was written.
    """
    env_index = int(entry["envIndex"])
    env_path = _env_path(cwd)
    env_before = env_path.read_bytes() if env_path.is_file() else None
    try:
        _write_env_label(env_index, str(entry["label"]), cwd)
        write_config(config_path, {**data, "providers": [*entries, entry]})
    except BaseException:
        _restore_env_file(env_path, env_before)
        raise
    entries.append(entry)
    data["providers"] = entries


def _harness_help_suffix() -> str:
    names = ", ".join(sorted(supported_harness_names()))
    return f"supported harness values: {names}"


def resolve_provider_harness(label: str, *, harness: str | None = None) -> str:
    """Resolve harness for *label*; unknown labels never default to ``opencode`` (D4)."""
    normalised = label.strip().lower()
    if harness is not None:
        harness_value = harness.strip().lower()
        if harness_value not in supported_harness_names():
            msg = f"unknown harness {harness!r}; {_harness_help_suffix()}"
            raise ValueError(msg)
        if default_harness_for_label(normalised) is not None and not harness_supports_provider(
            harness_value, normalised
        ):
            msg = (
                f"incompatible harness {harness_value!r} for provider {label!r}; "
                f"{_harness_help_suffix()}"
            )
            raise ValueError(msg)
        return harness_value

    default = default_harness_for_label(normalised)
    if default is not None:
        return default

    msg = f"provider {label!r} requires --harness; {_harness_help_suffix()}"
    raise ValueError(msg)


def load_provider_registry(config_path: Path) -> ProviderRegistry:
    """Load registry entries from *config_path* only (``PROVIDERS`` is seed-only)."""
    data = _load_config_dict(config_path)
    return ProviderRegistry(entries=tuple(_provider_entries(data)))


def _seed_url_for_label(label: str) -> str | None:
    return SEED_PROVIDER_URLS.get(label)


def seed_builtin_providers(config_path: Path, *, env_path: Path | None = None) -> None:
    """Import built-in ``PROVIDERS`` catalog rows once (not a reconcile loop).

    *env_path* is the ``.env`` paired with the config; indices it still uses are
    skipped so a seeded row never takes over an existing ``LLM_PROVIDER_<N>`` slot.
    """
    data = _load_config_dict(config_path)
    if data.get("providersSeeded"):
        return

    entries = _provider_entries(data)
    existing = {str(entry.get("label", "")).lower() for entry in entries}
    next_index = allocate_registry_env_index(data, entries, env_path=env_path)

    for label in sorted(PROVIDERS.keys()):
        if label.lower() in existing:
            continue
        harness = default_harness_for_label(label) or "opencode"
        entry: dict[str, Any] = {
            "label": label,
            "harness": harness,
            "envIndex": next_index,
        }
        auth_kind = default_auth_kind_for_label(label)
        if auth_kind is not None:
            entry["authKind"] = auth_kind
        url = _seed_url_for_label(label)
        if url is not None:
            entry["url"] = url
        entries.append(entry)
        next_index += 1

    data["providers"] = entries
    data["providersSeeded"] = True
    patch_config_dict(
        config_path,
        {"providers": entries, "providersSeeded": True},
    )


@app.command("harnesses")
def harnesses_cmd() -> None:
    """List supported agent harnesses (generated from code)."""
    for row in list_supported_harnesses():
        console.print(f"{row.name}  {row.description}")


@app.command("list")
def list_cmd(
    cwd: Path = typer.Option(Path("."), "--cwd", help="Repository root."),
) -> None:
    """List registered provider labels."""
    config_path = _config_path(cwd.resolve())
    registry = load_provider_registry(config_path)
    if not registry.labels():
        typer.echo("no providers registered")
        return
    for label in registry.labels():
        typer.echo(label)


@app.command("add")
def add_cmd(
    label: str = typer.Option(..., "--label", help="Stable provider handle."),
    url: str | None = typer.Option(None, "--url", help="OpenAI-compatible base URL."),
    harness: str | None = typer.Option(None, "--harness", help="Agent harness for this provider."),
    cwd: Path = typer.Option(Path("."), "--cwd", help="Repository root."),
) -> None:
    """Register a provider in config and allocate an indexed ``.env`` slot."""
    repo_root = cwd.resolve()
    config_path = _config_path(repo_root)
    data = _load_config_dict(config_path)
    entries = _provider_entries(data)

    normalised_label = label.strip()
    if not normalised_label:
        cli_bail("label must not be empty")

    if any(str(entry.get("label", "")).lower() == normalised_label.lower() for entry in entries):
        cli_bail(f"duplicate provider label {normalised_label!r} already registered")

    try:
        resolved_harness = resolve_provider_harness(normalised_label, harness=harness)
    except ValueError as exc:
        cli_bail(str(exc))

    is_builtin_default = normalised_label.lower() in BUILTIN_HARNESS_DEFAULTS
    resolved_url: str | None = None
    if url is not None:
        try:
            resolved_url = validate_http_url(url)
        except ValueError as exc:
            cli_bail(str(exc))
    elif not is_builtin_default:
        cli_bail(f"provider {normalised_label!r} requires --url (absolute http(s) URL)")

    env_index = allocate_registry_env_index(data, entries, env_path=_env_path(repo_root))
    entry: dict[str, Any] = {
        "label": normalised_label,
        "harness": resolved_harness,
        "envIndex": env_index,
    }
    if resolved_url is not None:
        entry["url"] = resolved_url

    try:
        register_provider_entry(
            config_path,
            data,
            entries,
            entry,
            cwd=repo_root,
            write_config=_write_config_dict,
        )
    except ProviderLabelWriteError as exc:
        cli_bail(f"{exc}; provider {normalised_label!r} was not registered")
    except OSError as exc:
        cli_bail(
            f"could not write {config_path}: {exc}; provider {normalised_label!r} "
            "was not registered"
        )
    console.print(
        f"registered provider [green]{normalised_label}[/green] "
        f"(envIndex={env_index}, harness={resolved_harness})"
    )


@app.command("edit")
def edit_cmd(
    label: str = typer.Argument(..., help="Provider label to update."),
    url: str | None = typer.Option(None, "--url", help="New OpenAI-compatible base URL."),
    harness: str | None = typer.Option(None, "--harness", help="New agent harness."),
    cwd: Path = typer.Option(Path("."), "--cwd", help="Repository root."),
) -> None:
    """Update an existing provider entry in config."""
    repo_root = cwd.resolve()
    config_path = _config_path(repo_root)
    data = _load_config_dict(config_path)
    entries = _provider_entries(data)

    match_index: int | None = None
    for idx, entry in enumerate(entries):
        if str(entry.get("label", "")).lower() == label.strip().lower():
            match_index = idx
            break
    if match_index is None:
        cli_bail(f"unknown provider label {label!r}", code=CLI_USAGE_EXIT_CODE)

    updated = dict(entries[match_index])
    if url is not None:
        try:
            updated["url"] = validate_http_url(url)
        except ValueError as exc:
            cli_bail(str(exc))
    if harness is not None:
        try:
            updated["harness"] = resolve_provider_harness(
                str(updated.get("label", label)),
                harness=harness,
            )
        except ValueError as exc:
            cli_bail(str(exc))

    entries[match_index] = updated
    data["providers"] = entries
    _write_config_dict(config_path, data)
    console.print(f"updated provider [green]{updated.get('label', label)}[/green]")


@app.command("delete")
def delete_cmd(
    label: str = typer.Argument(..., help="Provider label to remove."),
    cwd: Path = typer.Option(Path("."), "--cwd", help="Repository root."),
) -> None:
    """Remove a provider label from config (env index gap is preserved)."""
    repo_root = cwd.resolve()
    config_path = _config_path(repo_root)
    data = _load_config_dict(config_path)
    entries = _provider_entries(data)

    remaining: list[dict[str, Any]] = []
    removed = False
    freed: list[int] = []
    for entry in entries:
        if str(entry.get("label", "")).lower() == label.strip().lower():
            removed = True
            freed_index = _parse_env_index(entry.get("envIndex"))
            if freed_index is not None:
                freed.append(freed_index)
            continue
        remaining.append(entry)

    if not removed:
        cli_bail(f"unknown provider label {label!r}", code=CLI_USAGE_EXIT_CODE)

    data["providers"] = remaining
    if freed:
        # The row is gone, so record its index: allocation must never hand it out again.
        data[ENV_INDEX_HIGH_WATER_KEY] = max(_env_index_high_water(data), *freed)
    _write_config_dict(config_path, data)
    console.print(f"deleted provider [green]{label}[/green]")


def _indexed_key(env_index: int, suffix: str) -> str:
    """Return one ``LLM_PROVIDER_<N>_<SUFFIX>`` key."""
    return f"LLM_PROVIDER_{env_index}_{suffix}"


def indexed_credential_keys(entry: Mapping[str, Any]) -> Sequence[str]:
    """Return indexed ``LLM_PROVIDER_<N>_<SUFFIX>`` keys for *entry* (#478)."""
    env_index = int(entry["envIndex"])
    auth_kind = str(entry.get("authKind") or AUTH_KIND_API_KEY)
    label = str(entry.get("label", "")).lower()

    if auth_kind == AUTH_KIND_CLOUD_CHAIN:
        if label == "bedrock":
            suffixes = BEDROCK_CLOUD_SUFFIXES
        elif label == "vertex":
            suffixes = VERTEX_CLOUD_SUFFIXES
        else:
            raise ValueError(
                f"cloud_chain auth is not configured for provider {label!r}; "
                "supported providers: bedrock, vertex"
            )
    else:
        suffix = AUTH_KIND_PRIMARY_SUFFIX.get(auth_kind, "API_KEY")
        suffixes = (suffix,)

    return [_indexed_key(env_index, suffix) for suffix in suffixes]


@dataclass(frozen=True, slots=True)
class AuthStrategy:
    """Dispatch target for one provider ``authKind`` (#478)."""

    run: Callable[..., None]


def _entry_auth_kind(entry: Mapping[str, Any]) -> str:
    if entry.get("harness") == "agents-sdk":
        return AUTH_KIND_API_KEY
    explicit = entry.get("authKind")
    if explicit is not None:
        return str(explicit)
    label = str(entry.get("label", ""))
    default = default_auth_kind_for_label(label)
    return default or AUTH_KIND_API_KEY


def resolve_auth_strategy(auth_kind: str) -> AuthStrategy:
    """Return the credential collector for *auth_kind*."""
    normalised = auth_kind.strip().lower()
    handlers: dict[str, Callable[..., None]] = {
        AUTH_KIND_API_KEY: _run_api_key_strategy,
        AUTH_KIND_OAUTH: _run_oauth_strategy,
        AUTH_KIND_DEVICE_CODE: _run_device_code_strategy,
        AUTH_KIND_CLOUD_CHAIN: _run_cloud_chain_strategy,
        AUTH_KIND_OPENCODE_ZEN: _run_opencode_zen_strategy,
    }
    handler = handlers.get(normalised)
    if handler is None:
        cli_bail(f"unknown auth kind {auth_kind!r}")
    return AuthStrategy(run=handler)


def _indexed_label_key(env_index: int) -> str:
    return f"LLM_PROVIDER_{env_index}"


def _persist_indexed_credentials(
    entry: Mapping[str, Any],
    scope: str,
    credential_map: Mapping[str, str],
    *,
    cwd: Path | None = None,
    target: AuthTarget | None = None,
) -> None:
    """Write ``LLM_PROVIDER_<N>`` label plus indexed credential suffixes."""
    from mergecraft.cli.auth_cmd import (
        _resolve_auth_target,
        _single_line_credential,
        set_gh_secret,
        write_env_value,
    )
    from mergecraft.cli.roster_seed import seed_reviewer_p0_after_auth

    env_index = int(entry["envIndex"])
    label = str(entry["label"])
    target = target or _resolve_auth_target(scope, cwd=cwd)
    seed_root = _auth_repo_root(cwd)

    env_path = target.env_path or _env_path(cwd)
    label_key = _indexed_label_key(env_index)
    any_local_written = False

    if target.local:
        if not write_env_value(env_path, label_key, label):
            cli_bail(f"could not write {label_key} to {env_path}")
        for suffix, raw_value in credential_map.items():
            key = _indexed_key(env_index, suffix)
            value = _single_line_credential(name=key, value=raw_value)
            if not write_env_value(env_path, key, value):
                cli_bail(f"could not write {key} to {env_path}")
        # Name the indexed keys actually written, not the bare suffixes: the
        # legacy flat path prints the same suffix names otherwise (#1557).
        landed = ", ".join([label_key, *(_indexed_key(env_index, s) for s in credential_map)])
        console.print(f"[green]wrote {landed}[/green] to {env_path}")
        any_local_written = True
        seed_reviewer_p0_after_auth(cwd=seed_root, provider_label=label)

    if target.github is not None:
        wrote_any_github = False
        for suffix, raw_value in credential_map.items():
            key = _indexed_key(env_index, suffix)
            value = _single_line_credential(name=key, value=raw_value)
            console.print(f"saving [cyan]{key}[/cyan] via gh secret set...")
            if set_gh_secret(name=key, value=value, repo_slug=target.github.repo_slug):
                console.print(f"[green]saved {key}[/green] to GitHub Actions secrets")
                wrote_any_github = True
            elif not target.local:
                secrets_url = (
                    f"https://github.com/{target.github.repo_slug}/settings/secrets/actions"
                )
                cli_bail(f"could not set secret {key!r} — set it manually at:\n  {secrets_url}")
            else:
                secrets_url = (
                    f"https://github.com/{target.github.repo_slug}/settings/secrets/actions"
                )
                console.print(
                    f"[yellow]warning:[/yellow] gh secret set failed for {key!r} — "
                    f"set it manually at:\n  {secrets_url}"
                )
        if not wrote_any_github and not any_local_written:
            cli_bail(
                "nothing was written — both local and github scopes failed. "
                "retry with --scope local or --scope github to isolate the failure."
            )
        if wrote_any_github:
            from mergecraft.cli.workflow_cmd import wire_authenticated_provider

            seed_reviewer_p0_after_auth(cwd=seed_root, provider_label=label)
            # The stored secret only reaches CI once the workflow passes it on.
            wire_authenticated_provider(seed_root.resolve(), entry)
        return

    if not any_local_written:
        cli_bail("nothing was written — could not save indexed credentials locally.")


def _cancelable_getpass(prompt: str) -> str:
    """Prompt for a secret; a cancel raises instead of returning ``None``.

    Both cancel paths (EOF/KeyboardInterrupt and an empty entry) print
    ``canceled.`` and raise ``typer.Exit(0)``, so every caller receives a
    non-empty string and needs no ``None`` guard.
    """
    try:
        value = getpass.getpass(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE) from None
    if not value:
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE)
    return value


def _validate_api_key_for_label(label: str, api_key: str, url: str | None) -> bool:
    from mergecraft.cli.auth_cmd import (
        DEFAULT_TOKENHUB,
        _validate_cursor_api_key,
        _validate_gemini_api_key,
        _validate_minimax_api_key,
        _validate_openai_compatible_key,
    )

    lowered = label.lower()
    if lowered in {"google", "gemini"}:
        return _validate_gemini_api_key(api_key)
    if lowered == "cursor":
        return _validate_cursor_api_key(api_key)
    if lowered == "minimax":
        return _validate_minimax_api_key(api_key)
    if lowered == "tokenhub":
        return _validate_openai_compatible_key(
            api_key=api_key,
            base_url=DEFAULT_TOKENHUB,
            label="tokenhub",
        )
    if url:
        return _validate_openai_compatible_key(api_key=api_key, base_url=url, label=label)
    return True


def _run_api_key_strategy(
    entry: Mapping[str, Any],
    scope: str,
    *,
    cwd: Path | None = None,
    target: AuthTarget | None = None,
) -> None:
    label = str(entry["label"])
    url = entry.get("url")
    url_str = str(url) if url is not None else None
    console.print(f"paste the API key for provider [cyan]{label}[/cyan] below.")
    api_key = _cancelable_getpass(f"{label} API key (Enter to cancel): ")
    if not _validate_api_key_for_label(label, api_key, url_str):
        cli_bail(f"{label} API key validation failed (401/403). Check the key and retry.")
    _persist_indexed_credentials(
        entry,
        scope,
        {AUTH_KIND_PRIMARY_SUFFIX[AUTH_KIND_API_KEY]: api_key},
        cwd=cwd,
        target=target,
    )


def _run_oauth_strategy(
    entry: Mapping[str, Any],
    scope: str,
    *,
    cwd: Path | None = None,
    target: AuthTarget | None = None,
) -> None:
    from mergecraft.cli.auth_cmd import CLAUDE_OAUTH_TOKEN_PREFIX

    console.print(
        "mint a token with [cyan]claude setup-token[/cyan], then paste it below "
        f"(expected prefix [cyan]{CLAUDE_OAUTH_TOKEN_PREFIX}…[/cyan])."
    )
    oauth_token = _cancelable_getpass("Claude Code OAuth token (Enter to cancel): ")
    if not oauth_token.startswith(CLAUDE_OAUTH_TOKEN_PREFIX):
        console.print(
            f"[yellow]warning:[/yellow] that doesn't look like a claude setup-token "
            f"(expected {CLAUDE_OAUTH_TOKEN_PREFIX}…). saving it anyway."
        )
    suffix = AUTH_KIND_PRIMARY_SUFFIX[AUTH_KIND_OAUTH]
    _persist_indexed_credentials(entry, scope, {suffix: oauth_token}, cwd=cwd, target=target)


def _run_device_code_strategy(
    entry: Mapping[str, Any],
    scope: str,
    *,
    cwd: Path | None = None,
    target: AuthTarget | None = None,
) -> None:
    if not shutil.which("codex"):
        cli_bail(
            "codex CLI not found on PATH.\n"
            "  install: npm i -g @openai/codex\n"
            "  then:    mergecraft provider auth openai"
        )

    with tempfile.TemporaryDirectory(prefix="mergecraft-codex-") as tmp:
        env = {**os.environ, "CODEX_HOME": tmp}
        console.print("running [cyan]codex login --device-auth[/cyan] (isolated CODEX_HOME)...")
        try:
            subprocess.run(
                ["codex", "login", "--device-auth"],
                env=env,
                check=True,
            )
        except subprocess.CalledProcessError as exc:
            cli_bail(f"codex login failed (exit {exc.returncode})")

        auth_path = Path(tmp) / "auth.json"
        if not auth_path.is_file():
            cli_bail("no auth.json was written — enable device-code auth and retry")
        value = auth_path.read_text(encoding="utf-8")

    suffix = AUTH_KIND_PRIMARY_SUFFIX[AUTH_KIND_DEVICE_CODE]
    _persist_indexed_credentials(entry, scope, {suffix: value}, cwd=cwd, target=target)


def _run_opencode_zen_strategy(
    entry: Mapping[str, Any],
    scope: str,
    *,
    cwd: Path | None = None,
    target: AuthTarget | None = None,
) -> None:
    from mergecraft.security.opencode_auth import build_opencode_zen_auth_json

    console.print(
        "create an API key at [cyan]https://opencode.ai/auth[/cyan] "
        "(OpenCode Zen billing — same console for OpenCode Go), then paste it below."
    )
    api_key = _cancelable_getpass("OpenCode Zen API key (Enter to cancel): ")
    auth_json = build_opencode_zen_auth_json(api_key)
    suffix = AUTH_KIND_PRIMARY_SUFFIX[AUTH_KIND_OPENCODE_ZEN]
    _persist_indexed_credentials(entry, scope, {suffix: auth_json}, cwd=cwd, target=target)


def _run_cloud_chain_strategy(
    entry: Mapping[str, Any],
    scope: str,
    *,
    cwd: Path | None = None,
    target: AuthTarget | None = None,
) -> None:
    label = str(entry.get("label", "")).lower()
    if label == "bedrock":
        credentials: dict[str, str] = {}
        for suffix in BEDROCK_CLOUD_SUFFIXES:
            prompt_label = suffix.replace("_", " ")
            value = _cancelable_getpass(f"{prompt_label} (Enter to cancel): ")
            credentials[suffix] = value
        _persist_indexed_credentials(entry, scope, credentials, cwd=cwd, target=target)
        return

    if label == "vertex":
        path_or_empty = typer.prompt(
            "Path to service account JSON (Enter to paste inline)",
            default="",
            show_default=False,
        ).strip()
        if path_or_empty:
            _persist_indexed_credentials(
                entry,
                scope,
                {VERTEX_CLOUD_SUFFIXES[0]: path_or_empty},
                cwd=cwd,
                target=target,
            )
            return

        pasted = _cancelable_getpass("Paste service account JSON (Enter to cancel): ")
        if "\n" in pasted:
            cli_bail(
                "VERTEX_SERVICE_ACCOUNT_JSON spans multiple lines — refusing to write a "
                "broken .env entry. Provide a path via GOOGLE_APPLICATION_CREDENTIALS, "
                "use --scope github, or store base64 in a GitHub secret."
            )
        suffix = VERTEX_CLOUD_SUFFIXES[0]
        _persist_indexed_credentials(entry, scope, {suffix: pasted}, cwd=cwd, target=target)
        return

    cli_bail(f"cloud_chain auth is not configured for provider {label!r}")


def _interactive_provider_picker(registry: ProviderRegistry) -> dict[str, Any]:
    entries = [dict(entry) for entry in registry.entries if entry.get("label")]
    if not entries:
        cli_bail("no providers registered — run mergecraft provider add first")

    console.print("select a provider to authenticate:")
    for idx, entry in enumerate(entries, start=1):
        label = str(entry.get("label", ""))
        url = entry.get("url")
        if url:
            console.print(f"  {idx}. {label}  ({url})")
        else:
            console.print(f"  {idx}. {label}")

    choice = typer.prompt("Selection (Enter to cancel)", default="", show_default=False).strip()
    if not choice:
        console.print("canceled.")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE)
    try:
        selected = int(choice)
    except ValueError:
        cli_bail(f"invalid selection {choice!r}")
    if selected < 1 or selected > len(entries):
        cli_bail(f"selection {selected} out of range (1-{len(entries)})")
    return entries[selected - 1]


def run_provider_auth(
    entry: Mapping[str, Any],
    scope: str,
    *,
    credential_map: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    api_key: str | None = None,
) -> None:
    """Execute unified provider auth for one registry row (#478)."""
    from mergecraft.cli.auth_cmd import _resolve_auth_target

    target = _resolve_auth_target(scope, cwd=cwd)
    if credential_map is not None:
        _persist_indexed_credentials(entry, scope, credential_map, cwd=cwd, target=target)
        return
    if api_key is not None:
        auth_kind = _entry_auth_kind(entry)
        if auth_kind != AUTH_KIND_API_KEY:
            label = str(entry.get("label", "?"))
            cli_bail(
                f"provider {label!r} does not accept --api-key "
                f"(auth kind {auth_kind!r}); use the interactive auth flow instead."
            )
        label = str(entry["label"])
        url = entry.get("url")
        url_str = str(url) if url is not None else None
        if not _validate_api_key_for_label(label, api_key, url_str):
            cli_bail(f"{label} API key validation failed (401/403). Check the key and retry.")
        suffix = AUTH_KIND_PRIMARY_SUFFIX[AUTH_KIND_API_KEY]
        _persist_indexed_credentials(entry, scope, {suffix: api_key}, cwd=cwd, target=target)
        return
    auth_kind = _entry_auth_kind(entry)
    strategy = resolve_auth_strategy(auth_kind)
    strategy.run(entry, scope, cwd=cwd, target=target)


@dataclass(frozen=True, slots=True)
class MigrationPlan:
    """Planned provider migration from legacy env vars (#483 / BF)."""

    providers: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    env_writes: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    notes: tuple[str, ...] = field(default_factory=tuple)


def _read_env_map(env_path: Path) -> dict[str, str]:
    """Read ``KEY=value`` pairs from *env_path* through the shared ``.env`` reader.

    Provider commands and the CLI startup load must give one file one meaning,
    so the file is parsed by :class:`mergecraft.config.env.LocalDotEnv` over the
    same ``python-dotenv`` ladder the startup load uses: ``export `` prefixes,
    single- and double-quoted values, inline comments and ``${VAR}``
    interpolation all resolve identically. Values stay file-local strings.
    """
    if not env_path.is_file():
        return {}
    return LocalDotEnv.from_file(env_path).raw_values()


def migration_secret_fingerprint(value: str) -> str:
    """Return a redacted fingerprint suitable for dry-run output (never the full secret)."""
    stripped = value.strip()
    if len(stripped) <= 4:
        return "…"
    return f"…{stripped[-4:]}"


def _indexed_value(env_map: Mapping[str, str], env_index: int, suffix: str) -> str | None:
    raw = env_map.get(f"LLM_PROVIDER_{env_index}_{suffix}", "").strip()
    return raw or None


def _warn_legacy_credential_once(legacy_key: str, indexed_key: str) -> None:
    if legacy_key in _LEGACY_CREDENTIAL_WARNED_KEYS:
        return
    _LEGACY_CREDENTIAL_WARNED_KEYS.add(legacy_key)
    message = (
        f"{indexed_key} wins over legacy {legacy_key}; "
        f"legacy {legacy_key} is ignored — prefer indexed registry keys."
    )
    warnings.warn(message, DeprecationWarning, stacklevel=2)


def resolve_indexed_credential(
    entry: Mapping[str, Any],
    *,
    cwd: Path | None = None,
) -> str | None:
    """Resolve the primary API credential for *entry*; registry key wins over legacy (D7)."""
    env_index = int(entry["envIndex"])
    label = str(entry.get("label", "")).lower()
    auth_kind = str(entry.get("authKind") or AUTH_KIND_API_KEY)

    env_map = _read_env_map(_env_path(cwd))
    legacy_key = LEGACY_LABEL_TO_API_KEY_ENV.get(label)
    legacy_value = env_map.get(legacy_key, "").strip() if legacy_key else ""

    if auth_kind == AUTH_KIND_CLOUD_CHAIN:
        if label == "bedrock":
            for suffix in BEDROCK_CLOUD_SUFFIXES:
                value = _indexed_value(env_map, env_index, suffix)
                if value:
                    return value
            return None
        if label == "vertex":
            return _indexed_value(env_map, env_index, VERTEX_CLOUD_SUFFIXES[0])
        return None

    api_key_value = _indexed_value(env_map, env_index, "API_KEY")
    if api_key_value:
        if legacy_value and legacy_value != api_key_value and legacy_key:
            _warn_legacy_credential_once(legacy_key, f"LLM_PROVIDER_{env_index}_API_KEY")
        return api_key_value

    suffix = AUTH_KIND_PRIMARY_SUFFIX.get(auth_kind, "API_KEY")
    if suffix != "API_KEY":
        registry_value = _indexed_value(env_map, env_index, suffix)
        if registry_value:
            if legacy_value and legacy_value != registry_value and legacy_key:
                _warn_legacy_credential_once(legacy_key, f"LLM_PROVIDER_{env_index}_{suffix}")
            return registry_value

    if legacy_value:
        if legacy_key:
            _warn_legacy_credential_once(legacy_key, f"LLM_PROVIDER_{env_index}_API_KEY")
        return legacy_value

    return None


def _migration_provider_template(label: str, env_index: int) -> dict[str, Any]:
    harness = default_harness_for_label(label) or "opencode"
    entry: dict[str, Any] = {
        "label": label,
        "harness": harness,
        "envIndex": env_index,
    }
    auth_kind = default_auth_kind_for_label(label)
    if auth_kind is not None:
        entry["authKind"] = auth_kind
    url = _seed_url_for_label(label)
    if url is not None:
        entry["url"] = url
    return entry


def _next_migration_index(entries: Sequence[Mapping[str, Any]], planned: int) -> int:
    indices = [
        int(entry["envIndex"])
        for entry in entries
        if isinstance(entry, Mapping) and entry.get("envIndex") is not None
    ]
    if not indices:
        return planned
    return max(indices) + 1


def plan_provider_migration(
    env_path: Path,
    config_path: Path,
) -> MigrationPlan:
    """Plan migration from legacy ``*_API_KEY`` env vars to indexed registry layout (#483)."""
    env_map = _read_env_map(env_path)
    config_data = _load_config_dict(config_path)
    existing_entries = _provider_entries(config_data)
    label_to_entry: dict[str, dict[str, Any]] = {}
    for entry in existing_entries:
        label = str(entry.get("label", "")).lower()
        if label:
            label_to_entry[label] = entry

    providers_out: list[dict[str, Any]] = []
    env_writes_out: list[dict[str, Any]] = []
    notes_out: list[str] = []

    if env_map.get(CUSTOM_PROVIDER_BASE_URL_ENV, "").strip():
        notes_out.append(
            f"ambiguous legacy {CUSTOM_PROVIDER_BASE_URL_ENV} — add a provider label with "
            "mergecraft provider add before migrating custom endpoints"
        )

    next_index = allocate_registry_env_index(config_data, existing_entries, env_path=env_path)
    labels_to_add: list[str] = []

    for legacy_key, (label, suffix) in LEGACY_API_KEY_MIGRATIONS.items():
        legacy_value = env_map.get(legacy_key, "").strip()
        if not legacy_value:
            continue
        if label in label_to_entry:
            entry = label_to_entry[label]
            env_index = int(entry["envIndex"])
            if _indexed_value(env_map, env_index, suffix):
                continue
            target = f"LLM_PROVIDER_{env_index}_{suffix}"
            env_writes_out.append(
                {
                    "source": legacy_key,
                    "target": target,
                    "provider": label,
                }
            )
            continue
        if label not in labels_to_add:
            labels_to_add.append(label)

    bedrock_present = any(env_map.get(key, "").strip() for key in BEDROCK_CLOUD_SUFFIXES)
    if bedrock_present and "bedrock" not in label_to_entry and "bedrock" not in labels_to_add:
        labels_to_add.append("bedrock")
        notes_out.append("will copy AWS credentials to indexed keys and leave originals in place")

    vertex_cred = env_map.get(VERTEX_CLOUD_SUFFIXES[0], "").strip()
    if vertex_cred and "vertex" not in label_to_entry and "vertex" not in labels_to_add:
        labels_to_add.append("vertex")

    for label in labels_to_add:
        entry = _migration_provider_template(label, next_index)
        if label == "bedrock":
            for region_key in BEDROCK_LEGACY_CONFIG_KEYS:
                region_value = env_map.get(region_key, "").strip()
                if region_value:
                    entry["region"] = region_value
                    break
        if label == "vertex":
            for config_key in VERTEX_LEGACY_CONFIG_KEYS:
                config_value = env_map.get(config_key, "").strip()
                if config_value and config_key == "VERTEX_LOCATION":
                    entry["region"] = config_value
                    break
        providers_out.append(entry)
        label_to_entry[label] = entry
        next_index = _next_migration_index(tuple(label_to_entry.values()), next_index + 1)

    for legacy_key, (label, suffix) in LEGACY_API_KEY_MIGRATIONS.items():
        legacy_value = env_map.get(legacy_key, "").strip()
        if not legacy_value:
            continue
        matched = label_to_entry.get(label)
        if matched is None:
            continue
        env_index = int(matched["envIndex"])
        if _indexed_value(env_map, env_index, suffix):
            continue
        target = f"LLM_PROVIDER_{env_index}_{suffix}"
        if any(step.get("target") == target for step in env_writes_out):
            continue
        env_writes_out.append(
            {
                "source": legacy_key,
                "target": target,
                "provider": label,
            }
        )

    if "bedrock" in label_to_entry:
        bedrock_entry = label_to_entry["bedrock"]
        env_index = int(bedrock_entry["envIndex"])
        for suffix in BEDROCK_CLOUD_SUFFIXES:
            source_value = env_map.get(suffix, "").strip()
            if not source_value:
                continue
            target = f"LLM_PROVIDER_{env_index}_{suffix}"
            if _indexed_value(env_map, env_index, suffix):
                continue
            if any(step.get("target") == target for step in env_writes_out):
                continue
            env_writes_out.append(
                {
                    "source": suffix,
                    "target": target,
                    "provider": "bedrock",
                }
            )

    if "vertex" in label_to_entry:
        vertex_entry = label_to_entry["vertex"]
        env_index = int(vertex_entry["envIndex"])
        for suffix in VERTEX_CLOUD_SUFFIXES:
            source_value = env_map.get(suffix, "").strip()
            if not source_value:
                continue
            target = f"LLM_PROVIDER_{env_index}_{suffix}"
            if _indexed_value(env_map, env_index, suffix):
                continue
            if any(step.get("target") == target for step in env_writes_out):
                continue
            env_writes_out.append(
                {
                    "source": suffix,
                    "target": target,
                    "provider": "vertex",
                }
            )

    return MigrationPlan(
        providers=tuple(providers_out),
        env_writes=tuple(env_writes_out),
        notes=tuple(notes_out),
    )


def apply_provider_migration(
    plan: MigrationPlan,
    *,
    env_path: Path,
    config_path: Path,
) -> None:
    """Apply a migration plan to config and ``.env`` (#483)."""
    from mergecraft.cli.auth_cmd import write_env_value

    if not plan.providers and not plan.env_writes:
        return

    config_data = _load_config_dict(config_path)
    entries = _provider_entries(config_data)
    if plan.providers:
        entries.extend(plan.providers)
        config_data["providers"] = entries
        _write_config_dict(config_path, config_data)

    env_map = _read_env_map(env_path)
    for provider_entry in plan.providers:
        env_index = int(provider_entry["envIndex"])
        label = str(provider_entry["label"])
        label_key = f"LLM_PROVIDER_{env_index}"
        if not env_map.get(label_key, "").strip() and write_env_value(env_path, label_key, label):
            env_map[label_key] = label

    for step in plan.env_writes:
        source = str(step.get("source", ""))
        target = str(step.get("target", ""))
        if not source or not target:
            continue
        value = env_map.get(source, "").strip()
        if not value:
            continue
        if not write_env_value(env_path, target, value):
            cli_bail(f"could not write {target} to {env_path}")
        env_map[target] = value

    if plan.providers:
        keys_to_remove = set(ENV_STRUCTURE_KEYS_TO_REMOVE_ON_APPLY)
        for provider_entry in plan.providers:
            label = str(provider_entry.get("label", "")).lower()
            if label == "vertex" and provider_entry.get("region"):
                keys_to_remove.add("VERTEX_LOCATION")
        if keys_to_remove and env_path.is_file():
            lines = env_path.read_text(encoding="utf-8").splitlines()
            kept = [
                line
                for line in lines
                if not line.strip()
                or line.strip().startswith("#")
                or line.split("=", 1)[0].strip() not in keys_to_remove
            ]
            env_path.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")


def _print_migration_plan(plan: MigrationPlan, env_path: Path) -> None:
    env_map = _read_env_map(env_path)
    for note in plan.notes:
        console.print(note)
    for provider_row in plan.providers:
        label = str(provider_row.get("label", ""))
        env_index = provider_row.get("envIndex")
        harness = provider_row.get("harness")
        console.print(
            f"provider [cyan]{label}[/cyan] -> config (envIndex={env_index}, harness={harness})"
        )
    for step in plan.env_writes:
        source = str(step.get("source", ""))
        target = str(step.get("target", ""))
        provider_label = str(step.get("provider", ""))
        raw_value = env_map.get(source, "")
        fingerprint = migration_secret_fingerprint(raw_value) if raw_value else "…"
        console.print(f"{source} -> {target} ({provider_label}) fingerprint {fingerprint}")


@app.command("migrate")
def migrate_cmd(
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Write indexed keys and config (default is dry-run; never prints secret values).",
    ),
    cwd: Path = typer.Option(Path("."), "--cwd", help="Repository root."),
) -> None:
    """Migrate legacy ``*_API_KEY`` env vars into indexed provider registry layout."""
    repo_root = cwd.resolve()
    config_path = _config_path(repo_root)
    env_path = _env_path(cwd)
    plan = plan_provider_migration(env_path=env_path, config_path=config_path)

    if not plan.providers and not plan.env_writes:
        for note in plan.notes:
            console.print(note)
        if apply:
            console.print("no changes — already migrated")
        elif not plan.notes:
            console.print("no migration planned")
        return

    if apply:
        apply_provider_migration(plan, env_path=env_path, config_path=config_path)
        console.print("[green]migration applied[/green]")
        return

    console.print("dry-run — no files written (pass --apply to migrate)")
    _print_migration_plan(plan, env_path)


def persist_legacy_indexed_auth(
    label: str,
    scope: str,
    credential_map: Mapping[str, str],
    *,
    target: AuthTarget | None = None,
) -> bool:
    """Write *credential_map* via the indexed provider path when *label* is registered."""
    config_path = _config_path(_auth_repo_root(None))
    registry = load_provider_registry(config_path)
    entry = registry.lookup(label)
    if entry is None:
        return False
    mapped = dict(credential_map)
    if "API_KEY" in mapped and len(mapped) == 1:
        auth_kind = _entry_auth_kind(entry)
        suffix = AUTH_KIND_PRIMARY_SUFFIX.get(auth_kind, "API_KEY")
        if suffix != "API_KEY":
            mapped = {suffix: mapped["API_KEY"]}
    _persist_indexed_credentials(entry, scope, mapped, target=target)
    return True


@app.command("auth")
def provider_auth_cmd(
    label: str | None = typer.Argument(
        None,
        help="Provider label (interactive picker when omitted).",
    ),
    scope: str | None = _PROVIDER_AUTH_SCOPE_OPTION,
    api_key: str | None = typer.Option(
        None,
        "--api-key",
        help="Pass - to read the local API key from stdin, or use --api-key-stdin.",
    ),
    api_key_stdin: bool = typer.Option(
        False, "--api-key-stdin", help="Read a local provider API key from standard input."
    ),
    cwd: Path = typer.Option(Path("."), "--cwd", help="Repository root."),
) -> None:
    """Authenticate one registered provider into indexed ``LLM_PROVIDER_*`` secrets."""
    if api_key_stdin:
        if api_key is not None or label is None:
            cli_bail(
                "--api-key-stdin requires a label and excludes --api-key", code=CLI_USAGE_EXIT_CODE
            )
        api_key = sys.stdin.readline().rstrip("\r\n")
        if not api_key or not api_key.strip():
            cli_bail("standard input contained no API key", code=CLI_USAGE_EXIT_CODE)
    else:
        api_key = credential_option(api_key, option="--api-key", alternative="--api-key-stdin")
    repo_root = cwd.resolve()
    config_path = _config_path(repo_root)
    registry = load_provider_registry(config_path)

    if label is not None:
        normalised = label.strip()
        if not normalised:
            cli_bail("provider label must not be empty", code=CLI_USAGE_EXIT_CODE)
        if normalised.lower() == "logfire":
            cli_bail(
                "logfire is telemetry, not an LLM provider — use "
                "[cyan]mergecraft auth logfire[/cyan] instead."
            )
        entry = registry.lookup(normalised)
        if entry is None:
            cli_bail(f"unknown provider label {normalised!r}", code=CLI_USAGE_EXIT_CODE)
        console.print(f"authenticating provider [cyan]{entry.get('label', normalised)}[/cyan]")
        resolved_scope = (scope or "github").strip().lower()
        if api_key is not None and scope is not None and resolved_scope == "github":
            cli_bail(
                "--api-key writes credentials to the local .env only — "
                "use --scope local (or omit --scope) with --api-key, "
                "or omit --api-key to store GitHub Actions secrets interactively"
            )
        auth_scope = "local" if api_key is not None else resolved_scope
        run_provider_auth(entry, auth_scope, cwd=repo_root, api_key=api_key)
        return

    if api_key is not None:
        cli_bail("--api-key requires an explicit provider label", code=CLI_USAGE_EXIT_CODE)

    picked = _interactive_provider_picker(registry)
    console.print(f"authenticating provider [cyan]{picked.get('label')}[/cyan]")
    run_provider_auth(picked, (scope or "github"), cwd=repo_root)


# ``provider enable|disable`` (#520) live in their own module to keep this one
# from growing further; they are attached here so they appear under the same
# ``mergecraft provider`` app as ``auth``/``add``/``delete``.
from mergecraft.cli.provider_status import register as _register_status  # noqa: E402
from mergecraft.cli.provider_toggle import register as _register_toggle  # noqa: E402

_register_toggle(app)
_register_status(app)


__all__ = [
    "AUTH_KIND_API_KEY",
    "AUTH_KIND_CLOUD_CHAIN",
    "AUTH_KIND_DEVICE_CODE",
    "AUTH_KIND_OAUTH",
    "AUTH_KIND_PRIMARY_SUFFIX",
    "LEGACY_API_KEY_MIGRATIONS",
    "AuthStrategy",
    "MigrationPlan",
    "ProviderRegistry",
    "allocate_registry_env_index",
    "app",
    "apply_provider_migration",
    "indexed_credential_keys",
    "list_supported_harnesses",
    "load_provider_registry",
    "migrate_cmd",
    "migration_secret_fingerprint",
    "persist_legacy_indexed_auth",
    "plan_provider_migration",
    "provider_auth_cmd",
    "resolve_auth_strategy",
    "resolve_indexed_credential",
    "resolve_provider_harness",
    "run_provider_auth",
    "seed_builtin_providers",
]
