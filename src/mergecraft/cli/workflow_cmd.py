"""``mergecraft workflow`` — consumer workflow authoring for providers/models (#484)."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import typer

from mergecraft.cli.agents_cmd import validate_registered_model_slug
from mergecraft.cli.consoles import err_console as console
from mergecraft.cli.errors import cli_bail
from mergecraft.cli.exits import CLI_SUCCESS_EXIT_CODE
from mergecraft.cli.provider_cmd import (
    AUTH_KIND_API_KEY,
    _config_path,
    _entry_auth_kind,
    _env_path,
    _load_config_dict,
    _provider_entries,
    allocate_registry_env_index,
    indexed_credential_keys,
    load_provider_registry,
    register_provider_entry,
    registry_env_index,
    resolve_provider_harness,
)
from mergecraft.cli.typer_group import mergecraft_typer
from mergecraft.cli.workflow_wf_yaml import (
    DEFAULT_WORKFLOW_RELATIVE_PATH,
    WorkflowChange,
    WorkflowYamlError,
    apply_harness_provider_env_wiring,
    apply_model_prioritize,
    apply_model_wiring,
    apply_provider_env_wiring,
    render_workflow_diff,
)
from mergecraft.config.agent_roster import load_roster
from mergecraft.config.io import write_config_dict
from mergecraft.config.provider_registry import (
    list_supported_harnesses,
    validate_http_url,
)
from mergecraft.config.roster_unwired import collect_unwired_roster_models, reviewer_p0_slug
from mergecraft.workflow.auth_manifest import (
    WorkflowAuthManifestError,
    flat_credential_env_keys,
    iter_mergecraft_action_steps,
    read_workflow_text,
    secret_name_to_provider_label,
)
from mergecraft.workflow.auth_manifest import (
    parse_auth_manifest as _parse_auth_manifest_core,
)

app = mergecraft_typer(
    help="Author provider and model wiring in the consumer GitHub Actions workflow.",
    no_args_is_help=True,
)

provider_app = mergecraft_typer(
    help="Provider env wiring for mergeCraft workflow steps.", no_args_is_help=True
)
model_app = mergecraft_typer(
    help="Model wiring for mergeCraft workflow steps.", no_args_is_help=True
)
agents_app = mergecraft_typer(
    help="Agent model wiring for mergeCraft workflow steps.", no_args_is_help=True
)

app.add_typer(provider_app, name="provider")
app.add_typer(model_app, name="model")
app.add_typer(agents_app, name="agents")


class WorkflowSyncError(ValueError):
    """Raised when workflow sync cannot proceed; ``provider`` names the missing row."""

    def __init__(self, provider: str) -> None:
        message = (
            f"provider {provider!r} is not registered — run "
            f"mergecraft provider add --label {provider} first"
        )
        super().__init__(message)
        self.provider = provider


def _workflow_option() -> Path:
    return Path(DEFAULT_WORKFLOW_RELATIVE_PATH)


def _resolve_workflow_path(workflow: Path, repo_root: Path) -> Path:
    """Anchor a relative ``--workflow`` to ``--cwd``.

    ``--cwd`` scopes the registry config, so a relative workflow path left
    against the process cwd would let one invocation read config from one
    repository and rewrite the workflow of another.
    """
    if workflow.is_absolute():
        return workflow
    return repo_root / workflow


def _emit_workflow_change(
    workflow: Path,
    change: WorkflowChange,
    *,
    apply: bool,
) -> None:
    if change.was_modified:
        console.print(render_workflow_diff(workflow, change))
    else:
        console.print(
            f"[dim]{workflow} already matches the requested wiring; no changes needed.[/dim]"
        )

    if not apply:
        console.print("[dim]dry-run (re-run with --apply to write)[/dim]")
        raise typer.Exit(CLI_SUCCESS_EXIT_CODE)

    try:
        _atomic_write_text(workflow, change.new_text)
    except OSError as exc:
        cli_bail(f"could not write {workflow}: {exc}")
    console.print(f"[green]wrote[/green] {workflow}")


def _atomic_write_text(path: Path, text: str) -> None:
    """Replace *path* via a sibling temp file and rename.

    An in-place write truncates first, so a crash mid-write would leave the
    consumer workflow corrupt. The rename is atomic: the file is either the old
    content or the new one.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.is_file() else None
    tmp_fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            tmp_path.chmod(mode)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _restore_workflow(workflow: Path, previous: str | None) -> None:
    """Put *workflow* back to *previous* after a failed config write."""
    try:
        if previous is None:
            workflow.unlink(missing_ok=True)
        else:
            # Same reason as the forward write: a truncating restore that then
            # fails would corrupt the very file it is trying to put back.
            _atomic_write_text(workflow, previous)
    except OSError as exc:
        console.print(f"[red]could not restore {workflow} after a failed config write: {exc}[/red]")


def _registry_entry_base_url(entry: Mapping[str, Any]) -> str:
    """Return a custom OpenAI-compatible base URL, or ``""`` for harness-native providers."""
    return str(entry.get("url") or "").strip()


def wire_registry_provider_to_workflow(
    repo_root: Path,
    entry: Mapping[str, Any],
    *,
    force: bool = True,
) -> None:
    """Write harness or custom-provider env wiring for *entry* when the workflow exists."""
    workflow = _resolve_workflow_path(_workflow_option(), repo_root)
    if not workflow.is_file():
        return
    env_index = registry_env_index(entry)
    base_url = _registry_entry_base_url(entry)
    label = str(entry.get("label", ""))
    try:
        if base_url:
            change = apply_provider_env_wiring(
                workflow_path=workflow,
                env_index=env_index,
                label=label,
                base_url=base_url,
                secret_name=primary_secret_name(dict(entry)),
                step_selector="primary",
                force=force,
            )
        else:
            change = apply_harness_provider_env_wiring(
                workflow_path=workflow,
                env_canonical=build_harness_provider_env_canonical(dict(entry)),
                step_selector="primary",
                force=force,
                strip_env_keys=(
                    f"LLM_PROVIDER_{env_index}_API_KEY",
                    f"MERGECRAFT_CUSTOM_PROVIDER_BASE_URL_{env_index}",
                ),
            )
    except WorkflowYamlError as exc:
        cli_bail(str(exc))
    if change.was_modified:
        _atomic_write_text(workflow, change.new_text)


def wire_primary_workflow_model(
    repo_root: Path,
    model_slug: str,
    *,
    force: bool = True,
) -> None:
    """Set ``with.model`` on the primary mergeCraft workflow step to *model_slug*."""
    workflow = _resolve_workflow_path(_workflow_option(), repo_root)
    if not workflow.is_file():
        return
    try:
        change = apply_model_wiring(
            workflow_path=workflow,
            model_slug=model_slug,
            step_selector="primary",
            force=force,
        )
    except WorkflowYamlError as exc:
        cli_bail(str(exc))
    if change.was_modified:
        _atomic_write_text(workflow, change.new_text)


def wire_authenticated_provider(repo_root: Path, entry: Mapping[str, Any]) -> None:
    """Point the consumer workflow at the secrets ``provider auth`` just stored.

    ``provider auth --scope github`` stores indexed ``LLM_PROVIDER_<N>_*``
    secrets, while the ``init`` scaffold passes flat names such as
    ``CLAUDE_CODE_OAUTH_TOKEN`` to the Action. Without this step the stored
    secret never reaches the container and the first CI review has no
    credential. This is the same projection as ``workflow sync --apply``, but
    forced for the provider just authenticated (a flat binding already makes
    the provider look wired to ``sync``), followed by the reviewer p0 model.

    Args:
        repo_root (Path): Repository root holding the workflow and config.
        entry (Mapping[str, Any]): Registry row of the authenticated provider.
    """
    workflow = _resolve_workflow_path(_workflow_option(), repo_root)
    label = str(entry.get("label", ""))
    if not workflow.is_file():
        console.print(
            f"[yellow]no workflow at {workflow}[/yellow] — run [cyan]mergecraft init[/cyan], "
            "then [cyan]mergecraft workflow sync --apply[/cyan] so CI reads the stored secret"
        )
        return
    before = read_workflow_text(workflow)
    wire_registry_provider_to_workflow(repo_root, entry, force=True)
    p0_slug = reviewer_p0_slug(_load_config_dict(_config_path(repo_root)))
    if p0_slug is not None:
        wire_primary_workflow_model(repo_root, p0_slug, force=True)
    after = read_workflow_text(workflow)
    shown = workflow.relative_to(repo_root) if workflow.is_relative_to(repo_root) else workflow
    if after == before:
        console.print(f"[dim]{shown} already passes the {label} secret to mergeCraft[/dim]")
        return
    secrets = ", ".join(indexed_credential_keys(entry))
    console.print(
        f"[green]wired[/green] {secrets} into {shown} — commit the workflow change with the config"
    )


def build_harness_provider_env_canonical(entry: dict[str, Any]) -> list[tuple[str, str]]:
    """Return workflow ``env:`` pairs for a harness provider with no custom base URL."""
    env_index = registry_env_index(entry)
    label = str(entry.get("label", "")).strip().lower()
    auth_kind = _entry_auth_kind(entry)
    canonical: list[tuple[str, str]] = [(f"LLM_PROVIDER_{env_index}", label)]
    indexed = indexed_credential_keys(entry)
    if auth_kind == AUTH_KIND_API_KEY:
        flat = flat_credential_env_keys(label)
        secret = primary_secret_name(entry)
        secret_ref = f"${{{{ secrets.{secret} }}}}"
        if flat:
            canonical.append((flat[0], secret_ref))
        elif indexed:
            canonical.append((indexed[0], secret_ref))
    else:
        for key in indexed:
            canonical.append((key, f"${{{{ secrets.{key} }}}}"))
    return canonical


def _plan_provider_for_workflow(
    repo_root: Path,
    *,
    label: str,
    url: str | None,
    harness: str | None,
    persist: bool,
) -> tuple[dict[str, Any], int, Callable[[], None] | None]:
    """Resolve or register a provider, returning a deferred config write.

    The third element writes the config (and any ``.env`` label) when *persist*
    is set. It is deliberately not run here: the caller must invoke it only
    after the workflow file has been written, so a failure partway through
    cannot leave config pointing at one endpoint and the workflow at another.
    """
    config_path = _config_path(repo_root)
    data = _load_config_dict(config_path)
    entries = _provider_entries(data)
    normalised_label = label.strip()
    if not normalised_label:
        cli_bail("label must not be empty")

    for entry in entries:
        if str(entry.get("label", "")).lower() == normalised_label.lower():
            env_index = registry_env_index(entry)
            resolved_url = entry.get("url")
            if url is not None:
                try:
                    resolved_url = validate_http_url(url)
                except ValueError as exc:
                    cli_bail(str(exc))
            if resolved_url is None:
                return entry, env_index, None
            if url is None:
                # A stored row is written into workflow YAML verbatim, so it has
                # to clear the same bar as a freshly supplied --url.
                try:
                    resolved_url = validate_http_url(str(resolved_url))
                except ValueError as exc:
                    cli_bail(f"provider {normalised_label!r} has an invalid stored url: {exc}")
            # Carry the validated override onto the row that gets wired and
            # persisted; returning the untouched entry would silently keep the
            # old endpoint after accepting --url.
            if resolved_url == entry.get("url"):
                return entry, env_index, None
            entry["url"] = resolved_url
            if not persist:
                return entry, env_index, None

            def _commit_url_change() -> None:
                data["providers"] = entries
                write_config_dict(config_path, data)

            return entry, env_index, _commit_url_change

    try:
        resolved_harness = resolve_provider_harness(normalised_label, harness=harness)
    except ValueError as exc:
        cli_bail(str(exc))

    new_provider_url: str | None = None
    if url is not None:
        try:
            new_provider_url = validate_http_url(url)
        except ValueError as exc:
            cli_bail(str(exc))
    else:
        cli_bail(f"provider {normalised_label!r} requires --url (absolute http(s) URL)")

    env_index = allocate_registry_env_index(data, entries, env_path=_env_path(repo_root))
    entry = {
        "label": normalised_label,
        "harness": resolved_harness,
        "envIndex": env_index,
        "url": new_provider_url,
    }
    if not persist:
        return entry, env_index, None

    def _commit_new_provider() -> None:
        # Writes both or neither; a failed label write raises an ``OSError`` so
        # the caller rolls the workflow back too (#1593).
        register_provider_entry(
            config_path,
            data,
            entries,
            entry,
            cwd=repo_root,
            write_config=write_config_dict,
        )

    return entry, env_index, _commit_new_provider


def primary_secret_name(entry: dict[str, Any]) -> str:
    keys = indexed_credential_keys(entry)
    for key in keys:
        if key.endswith("_API_KEY"):
            return key
    return keys[0] if keys else f"LLM_PROVIDER_{registry_env_index(entry)}_API_KEY"


def _print_missing_secret_guidance(entry: dict[str, Any]) -> None:
    for secret_name in indexed_credential_keys(entry):
        console.print(
            f"[yellow]GitHub Actions secret still required:[/yellow] {secret_name} "
            f"(run [cyan]mergecraft provider auth {entry.get('label')}[/cyan] or "
            f"[cyan]gh secret set {secret_name}[/cyan])"
        )


def _resolve_registered_model(
    repo_root: Path,
    *,
    provider: str,
    model: str,
) -> str:
    config_path = _config_path(repo_root)
    data = _load_config_dict(config_path)
    return validate_registered_model_slug(data, provider, model)


def parse_auth_manifest(workflow_path: Path) -> frozenset[str]:
    """Return provider labels CI can authenticate from mergeCraft review steps."""
    try:
        return _parse_auth_manifest_core(workflow_path)
    except WorkflowAuthManifestError as exc:
        cli_bail(str(exc))
    return frozenset()


def _collect_unwired_roster_models(
    repo_root: Path,
    workflow_path: Path,
) -> list[tuple[str, str, str, str]]:
    wired = parse_auth_manifest(workflow_path)
    roster = load_roster(_load_config_dict(_config_path(repo_root)))
    return collect_unwired_roster_models(roster=roster, wired_providers=wired)


def apply_workflow_sync(repo_root: Path, workflow_path: Path) -> WorkflowChange | None:
    unwired = _collect_unwired_roster_models(repo_root, workflow_path)
    if not unwired:
        return None

    original = read_workflow_text(workflow_path)
    scratch = workflow_path.parent / f".{workflow_path.name}.sync.tmp"
    scratch.write_text(original, encoding="utf-8")
    try:
        registry = load_provider_registry(_config_path(repo_root))
        wired_labels: set[str] = set(parse_auth_manifest(workflow_path))
        unique_providers: list[str] = []
        for _agent, _slot, _slug, provider_label in unwired:
            if provider_label in wired_labels or provider_label in unique_providers:
                continue
            unique_providers.append(provider_label)

        affected: list[str] = []
        current_text = original
        for provider_label in unique_providers:
            entry = registry.lookup(provider_label)
            if entry is None:
                raise WorkflowSyncError(provider_label)
            base_url = _registry_entry_base_url(entry)
            if base_url:
                provider_change = apply_provider_env_wiring(
                    workflow_path=scratch,
                    env_index=registry_env_index(entry),
                    label=str(entry.get("label", provider_label)),
                    base_url=base_url,
                    secret_name=primary_secret_name(entry),
                    step_selector="primary",
                    force=False,
                )
            else:
                env_index = registry_env_index(entry)
                provider_change = apply_harness_provider_env_wiring(
                    workflow_path=scratch,
                    env_canonical=build_harness_provider_env_canonical(entry),
                    step_selector="primary",
                    force=False,
                    strip_env_keys=(
                        f"LLM_PROVIDER_{env_index}_API_KEY",
                        f"MERGECRAFT_CUSTOM_PROVIDER_BASE_URL_{env_index}",
                    ),
                )
            if provider_change.was_modified:
                scratch.write_text(provider_change.new_text, encoding="utf-8")
                current_text = provider_change.new_text
                affected.extend(provider_change.affected_steps)
            wired_labels.add(provider_label)

        p0_slug = reviewer_p0_slug(_load_config_dict(_config_path(repo_root)))
        if p0_slug is not None:
            model_change = apply_model_wiring(
                workflow_path=scratch,
                model_slug=p0_slug,
                step_selector="primary",
                force=True,
            )
            if model_change.was_modified:
                current_text = model_change.new_text
                affected.extend(model_change.affected_steps)

        if current_text == original:
            return None
        return WorkflowChange(old_text=original, new_text=current_text, affected_steps=affected)
    finally:
        scratch.unlink(missing_ok=True)


@app.command("sync")
def sync_cmd(
    check: bool = typer.Option(
        False, "--check", help="Exit non-zero when roster models are unwired."
    ),
    apply: bool = typer.Option(False, "--apply", help="Wire missing providers into the workflow."),
    workflow: Path = typer.Option(
        _workflow_option(),
        "--workflow",
        "-w",
        help=f"Path to the consumer workflow YAML (default: {DEFAULT_WORKFLOW_RELATIVE_PATH}).",
        exists=False,
    ),
    cwd: Path = typer.Option(Path("."), "--cwd", help="Repository root."),
) -> None:
    """Keep mergecraft.yml auth wiring in sync with the committed agent roster."""
    if check == apply:
        cli_bail("pass exactly one of --check or --apply")
    repo_root = cwd.resolve()
    workflow = _resolve_workflow_path(workflow, repo_root)
    if not workflow.is_file():
        cli_bail(f"workflow file not found: {workflow}")

    unwired = _collect_unwired_roster_models(repo_root, workflow)
    if check:
        if unwired:
            agent, slot, slug, provider = unwired[0]
            cli_bail(
                f"roster model {slug!r} on agents.{agent} {slot} references unwired provider "
                f"{provider!r} — run [cyan]mergecraft workflow sync --apply[/cyan] or "
                f"[cyan]mergecraft workflow provider add --label {provider}[/cyan]"
            )
        console.print("[green]workflow auth manifest matches the committed roster[/green]")
        return

    try:
        change = apply_workflow_sync(repo_root, workflow)
    except WorkflowSyncError as exc:
        cli_bail(str(exc))
    if change is None or not change.was_modified:
        console.print(
            f"[dim]{workflow} already matches the committed roster; no changes needed.[/dim]"
        )
        return

    if change.was_modified:
        console.print(render_workflow_diff(workflow, change))
    try:
        _atomic_write_text(workflow, change.new_text)
    except OSError as exc:
        cli_bail(f"could not write {workflow}: {exc}")
    console.print(f"[green]wrote[/green] {workflow}")


def _iter_mergecraft_steps(workflow_path: Path) -> list[dict[str, Any]]:
    try:
        return list(iter_mergecraft_action_steps(workflow_path))
    except WorkflowAuthManifestError as exc:
        cli_bail(str(exc))


@app.command("list")
def list_cmd(
    workflow: Path = typer.Option(
        _workflow_option(),
        "--workflow",
        "-w",
        help=f"Path to the consumer workflow YAML (default: {DEFAULT_WORKFLOW_RELATIVE_PATH}).",
        exists=False,
    ),
    cwd: Path = typer.Option(Path("."), "--cwd", help="Repository root."),
) -> None:
    """List provider/model wiring present in mergeCraft workflow steps."""
    repo_root = cwd.resolve()
    workflow = _resolve_workflow_path(workflow, repo_root)
    steps = _iter_mergecraft_steps(workflow)
    if not steps:
        console.print(f"[yellow]no uses: alexhawat/mergeCraft steps found in {workflow}[/yellow]")
        return

    registry = load_provider_registry(_config_path(repo_root))
    for row in steps:
        model = row.get("model")
        console.print(f"[bold]{row['id']}[/bold]  model={model!r}")
        env_map = row.get("env") or {}
        if not isinstance(env_map, dict):
            continue
        for key, value in env_map.items():
            if not isinstance(key, str):
                continue
            if key.startswith("MERGECRAFT_CUSTOM_PROVIDER_") or "API_KEY" in key:
                console.print(f"  env.{key}={value}")
        if model and isinstance(model, str) and "/" in model:
            provider_label, model_tail = model.split("/", 1)
            entry = registry.lookup(provider_label)
            if entry is not None:
                for secret_name in indexed_credential_keys(entry):
                    console.print(f"  secret: {secret_name}")
                console.print(f"  provider: {provider_label}  model: {model_tail}")


@provider_app.command("harnesses")
def provider_harnesses_cmd() -> None:
    """List supported agent harnesses (generated from code)."""
    for row in list_supported_harnesses():
        console.print(f"{row.name}  {row.description}")


@provider_app.command("add")
def provider_add_cmd(
    label: str = typer.Option(..., "--label", help="Stable provider handle."),
    url: str | None = typer.Option(None, "--url", help="OpenAI-compatible base URL."),
    harness: str | None = typer.Option(None, "--harness", help="Agent harness for this provider."),
    workflow: Path = typer.Option(
        _workflow_option(),
        "--workflow",
        "-w",
        help=f"Path to the consumer workflow YAML (default: {DEFAULT_WORKFLOW_RELATIVE_PATH}).",
        exists=False,
    ),
    step: str = typer.Option(
        "primary",
        "--step",
        help="Which mergeCraft step to wire (primary, all, or step id/name).",
    ),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Write changes to disk. Default is dry-run.",
    ),
    force: bool = typer.Option(False, "--force", help="Overwrite differing owned env values."),
    cwd: Path = typer.Option(Path("."), "--cwd", help="Repository root."),
) -> None:
    """Register a provider and wire indexed custom-provider env keys into the workflow."""
    repo_root = cwd.resolve()
    workflow = _resolve_workflow_path(workflow, repo_root)
    entry, env_index, commit_config = _plan_provider_for_workflow(
        repo_root,
        label=label,
        url=url,
        harness=harness,
        persist=apply,
    )
    secret_name = primary_secret_name(entry)
    base_url = _registry_entry_base_url(entry)

    try:
        if base_url:
            change = apply_provider_env_wiring(
                workflow_path=workflow,
                env_index=env_index,
                label=str(entry.get("label", label)),
                base_url=base_url,
                secret_name=secret_name,
                step_selector=step,
                force=force,
            )
        else:
            env_index = registry_env_index(entry)
            change = apply_harness_provider_env_wiring(
                workflow_path=workflow,
                env_canonical=build_harness_provider_env_canonical(entry),
                step_selector=step,
                force=force,
                strip_env_keys=(
                    f"LLM_PROVIDER_{env_index}_API_KEY",
                    f"MERGECRAFT_CUSTOM_PROVIDER_BASE_URL_{env_index}",
                ),
            )
    except WorkflowYamlError as exc:
        cli_bail(str(exc))

    _print_missing_secret_guidance(entry)
    workflow_before = read_workflow_text(workflow) if workflow.is_file() else None
    _emit_workflow_change(workflow, change, apply=apply)
    # Only now is the workflow on disk. Persisting earlier would strand config
    # on the new endpoint while Actions still ran the old one. Neither file can
    # be written atomically with the other, so roll the workflow back if the
    # config write then fails, leaving both sides on their previous state.
    if commit_config is not None:
        try:
            commit_config()
        except OSError as exc:
            _restore_workflow(workflow, workflow_before)
            cli_bail(f"could not write provider config: {exc}")


@model_app.command("add")
def model_add_cmd(
    provider: str = typer.Option(..., "--provider", help="Registered provider label."),
    model: str = typer.Argument(..., help="Model id to wire into the workflow."),
    workflow: Path = typer.Option(
        _workflow_option(),
        "--workflow",
        "-w",
        help=f"Path to the consumer workflow YAML (default: {DEFAULT_WORKFLOW_RELATIVE_PATH}).",
        exists=False,
    ),
    step: str = typer.Option("primary", "--step", help="Which mergeCraft step to update."),
    apply: bool = typer.Option(False, "--apply", help="Write changes to disk."),
    force: bool = typer.Option(False, "--force", help="Overwrite differing with.model values."),
    cwd: Path = typer.Option(Path("."), "--cwd", help="Repository root."),
) -> None:
    """Wire a registered model into ``with.model`` on a mergeCraft workflow step."""
    repo_root = cwd.resolve()
    workflow = _resolve_workflow_path(workflow, repo_root)
    slug = _resolve_registered_model(repo_root, provider=provider, model=model)
    try:
        change = apply_model_wiring(
            workflow_path=workflow,
            model_slug=slug,
            step_selector=step,
            force=force,
        )
    except WorkflowYamlError as exc:
        cli_bail(str(exc))
    _emit_workflow_change(workflow, change, apply=apply)


@model_app.command("prioritize")
def model_prioritize_cmd(
    provider: str = typer.Option(..., "--provider", help="Registered provider label."),
    model: str = typer.Option(..., "--model", help="Model id to promote."),
    before: str = typer.Option(..., "--before", help="Existing model slug to deprioritize."),
    workflow: Path = typer.Option(
        _workflow_option(),
        "--workflow",
        "-w",
        help=f"Path to the consumer workflow YAML (default: {DEFAULT_WORKFLOW_RELATIVE_PATH}).",
        exists=False,
    ),
    apply: bool = typer.Option(False, "--apply", help="Write changes to disk."),
    force: bool = typer.Option(False, "--force", help="Overwrite differing with.model values."),
    cwd: Path = typer.Option(Path("."), "--cwd", help="Repository root."),
) -> None:
    """Promote one model ahead of another in the workflow fallback chain."""
    repo_root = cwd.resolve()
    workflow = _resolve_workflow_path(workflow, repo_root)
    slug = _resolve_registered_model(repo_root, provider=provider, model=model)
    before_slug = before.strip()
    try:
        change = apply_model_prioritize(
            workflow_path=workflow,
            model_slug=slug,
            before_slug=before_slug,
            force=force,
        )
    except WorkflowYamlError as exc:
        cli_bail(str(exc))
    _emit_workflow_change(workflow, change, apply=apply)


@agents_app.command("setmodel")
def agents_setmodel_cmd(
    agent: str = typer.Option(..., "--agent", help="Agent role (e.g. reviewer)."),
    provider: str | None = typer.Option(None, "--provider", help="Registered provider label."),
    model: str | None = typer.Option(None, "--model", help="Model id on the provider."),
    workflow: Path = typer.Option(
        _workflow_option(),
        "--workflow",
        "-w",
        help=f"Path to the consumer workflow YAML (default: {DEFAULT_WORKFLOW_RELATIVE_PATH}).",
        exists=False,
    ),
    step: str = typer.Option(
        "primary",
        "--step",
        help="Which mergeCraft step to update (primary, all, or step id/name).",
    ),
    apply: bool = typer.Option(False, "--apply", help="Write changes to disk."),
    force: bool = typer.Option(False, "--force", help="Overwrite differing with.model values."),
    cwd: Path = typer.Option(Path("."), "--cwd", help="Repository root."),
) -> None:
    """Wire an agent's primary model into a mergeCraft workflow step."""
    _ = agent  # config validation deferred to registry slug resolution
    repo_root = cwd.resolve()
    workflow = _resolve_workflow_path(workflow, repo_root)
    config_path = _config_path(repo_root)
    data = _load_config_dict(config_path)
    entries = _provider_entries(data)
    labels = [str(entry["label"]) for entry in entries if entry.get("label")]
    if not labels:
        cli_bail("no providers registered — run mergecraft provider add first")

    provider_label = provider or typer.prompt(f"provider ({', '.join(labels)})")
    model_id = model or typer.prompt("model id")
    slug = validate_registered_model_slug(data, provider_label, model_id)

    try:
        change = apply_model_wiring(
            workflow_path=workflow,
            model_slug=slug,
            step_selector=step,
            force=force,
        )
    except WorkflowYamlError as exc:
        cli_bail(str(exc))
    _emit_workflow_change(workflow, change, apply=apply)


__all__ = [
    "agents_app",
    "agents_setmodel_cmd",
    "app",
    "list_cmd",
    "model_add_cmd",
    "model_app",
    "model_prioritize_cmd",
    "parse_auth_manifest",
    "provider_add_cmd",
    "provider_app",
    "provider_harnesses_cmd",
    "secret_name_to_provider_label",
    "sync_cmd",
]
