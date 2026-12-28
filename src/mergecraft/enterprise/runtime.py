"""Bind and enforce enterprise controls against a live review process (#381).

Call :func:`bind_enterprise_after_trust` after trust-tier resolution — never
during YAML parse. Bound state is process-local (a :class:`ContextVar`) so
tests can isolate it.

Exports:
    bind_enterprise_from_settings: Apply proxy, CA, telemetry, residency, retention.
    bind_enterprise_after_trust: Bind after trust; skip network mutations when untrusted.
    scoped_enterprise_binding: Bind ``settings.enterprise`` for a block only when unbound.
    current_enterprise_settings: Return the bound block (or inert defaults).
    remote_export_allowed: Whether Logfire/OTLP export may run.
    trace_export_residency_refusal: Why a remote trace sink is outside the allow-list.
    effective_retention_days: Optional enterprise override for JSONL retention.
    enforce_routed_model_residency: Fail closed when a routed model is out of region.
    agent_network_env: Proxy/CA vars to copy into provider subprocess env.
    reset_enterprise_runtime: Clear bound state (tests).
"""

from __future__ import annotations

import contextlib
import os
import secrets
import stat
import tempfile
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mergecraft.enterprise.certificates import CustomCAError, default_ca_pem, load_custom_ca
from mergecraft.enterprise.controls import EnterpriseSettings
from mergecraft.enterprise.proxy import ProxyConfig, apply_enterprise_proxy
from mergecraft.enterprise.residency import (
    DataResidencyPolicy,
    enforce_data_residency,
    trace_export_refusal,
)
from mergecraft.enterprise.telemetry import (
    is_telemetry_export_enabled,
    resolve_telemetry_mode,
)
from mergecraft.utils.git_hardening import managed_git_ssl_cainfo, set_git_ssl_cainfo

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mergecraft.config.settings import RepoSettings

__all__ = [
    "agent_network_env",
    "bind_enterprise_after_trust",
    "bind_enterprise_from_settings",
    "current_enterprise_settings",
    "effective_retention_days",
    "enforce_routed_model_residency",
    "remote_export_allowed",
    "reset_enterprise_runtime",
    "scoped_enterprise_binding",
    "trace_export_residency_refusal",
]

_AGENT_NETWORK_ENV: tuple[str, ...] = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "GIT_SSL_CAINFO",
    "NODE_EXTRA_CA_CERTS",
)

# Child processes pick Bedrock/Vertex endpoints from these vars, not catalog labels.
_BYOK_RUNTIME_REGION_ENV: dict[str, tuple[str, ...]] = {
    "bedrock": ("AWS_REGION", "AWS_DEFAULT_REGION"),
    "vertex": ("VERTEX_LOCATION",),
}

_BOUND: ContextVar[EnterpriseSettings | None] = ContextVar(
    "mergecraft_enterprise_settings",
    default=None,
)

#: The CA bundle generated for the currently bound enterprise CA, if any.
_CA_BUNDLE: Path | None = None
#: The root-owned directory holding the generated bundle, protected from agents.
_CA_BUNDLE_DIR: Path | None = None
#: Each variable a CA binding set: its value before the first binding, and now.
_CA_ENV: dict[str, tuple[str | None, str]] = {}


def current_enterprise_settings() -> EnterpriseSettings:
    """Return the bound enterprise block, or inert defaults when unbound."""
    bound = _BOUND.get()
    return bound if bound is not None else EnterpriseSettings()


def _cleanup_bundle(bundle: Path | None, bundle_dir: Path | None) -> None:
    """Remove a generated bundle file and its protected directory."""
    if bundle is not None:
        with contextlib.suppress(OSError):
            bundle.unlink(missing_ok=True)
    if bundle_dir is not None:
        with contextlib.suppress(OSError):
            bundle_dir.rmdir()


def _set_ca_env(name: str, value: str) -> None:
    """Point *name* at the bound CA, remembering what it was before any binding."""
    previous = _CA_ENV[name][0] if name in _CA_ENV else os.environ.get(name)
    _CA_ENV[name] = (previous, value)
    os.environ[name] = value


def _restore_ca_env() -> None:
    """Undo :func:`_set_ca_env`, except for a variable something else changed since."""
    for name, (previous, bound) in _CA_ENV.items():
        if os.environ.get(name) != bound:
            continue
        if previous is None:
            del os.environ[name]
        else:
            os.environ[name] = previous
    _CA_ENV.clear()


def _remove_ca_bundle() -> None:
    """Restore the trust variables, then remove the generated CA bundle, if one exists.

    A client created afterwards uses the trust store it would have used before
    the binding instead of failing on a missing file.
    """
    global _CA_BUNDLE, _CA_BUNDLE_DIR
    bundle = _CA_BUNDLE
    bundle_dir = _CA_BUNDLE_DIR
    _CA_BUNDLE = None
    _CA_BUNDLE_DIR = None
    _restore_ca_env()
    set_git_ssl_cainfo(None)
    _cleanup_bundle(bundle, bundle_dir)


_PROTECTED_PARENT = Path("/tmp")


def _is_privileged() -> bool:
    """True when this process is root, so the agent runs under a dropped UID."""
    return os.name == "posix" and os.geteuid() == 0


def _protected_bundle_parent() -> Path:
    """Return a parent the dropped-UID agent cannot rename in, or refuse.

    A privileged run hands its temp directory to the agent, so the bundle may
    only go into a root-owned sticky directory; without one the CA is not bound
    at all. An unprivileged run drops no UID and keeps the temp fallback.
    """
    privileged = _is_privileged()
    if os.name == "posix":
        try:
            info = _PROTECTED_PARENT.stat()
        except OSError:
            info = None
        sticky = (
            info is not None and stat.S_ISDIR(info.st_mode) and bool(info.st_mode & stat.S_ISVTX)
        )
        if sticky and (not privileged or (info is not None and info.st_uid == 0)):
            return _PROTECTED_PARENT
    if privileged:
        msg = (
            f"no protected directory for the CA bundle: {_PROTECTED_PARENT} "
            "must be a root-owned sticky directory"
        )
        raise CustomCAError(msg)
    return Path(tempfile.gettempdir())


def _create_bundle_dir(parent: Path) -> Path:
    """Create a uniquely named ``0755`` directory in *parent*.

    The agent runs as another user and must read the public CA bundle, while only
    the owner may write. ``mkdir`` applies ``0755 & ~umask``, so the umask is
    ``022`` while the directory is created and restored right after. ``mkdir``
    refuses an existing path, so a pre-created name is never adopted.
    """
    bundle_dir = parent / f"mergecraft-ca-{secrets.token_hex(16)}"
    previous = os.umask(0o022)
    try:
        bundle_dir.mkdir(mode=0o755)
    finally:
        os.umask(previous)
    return bundle_dir


def _write_ca_bundle(ca_path: Path) -> tuple[Path, Path]:
    """Write default CAs plus *ca_path* in a root-owned directory outside the agent temp."""
    try:
        custom = ca_path.read_bytes()
    except OSError as exc:
        msg = f"CA certificate file could not be read: {ca_path}"
        raise CustomCAError(msg) from exc
    parts = [part.rstrip(b"\n") for part in (default_ca_pem(), custom) if part.strip()]
    payload = b"\n".join(parts) + b"\n"
    try:
        return _store_ca_bundle(payload, _protected_bundle_parent())
    except OSError as exc:
        msg = "the CA bundle could not be written"
        raise CustomCAError(msg) from exc


def _store_ca_bundle(payload: bytes, parent: Path) -> tuple[Path, Path]:
    """Write *payload* into a new directory below *parent*; leave nothing on failure."""
    bundle_dir = _create_bundle_dir(parent)
    try:
        descriptor, name = tempfile.mkstemp(
            prefix="ca-",
            suffix=".pem",
            dir=str(bundle_dir),
        )
        bundle = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(bundle, 0o644)
        except BaseException:
            with contextlib.suppress(OSError):
                bundle.unlink(missing_ok=True)
            raise
    except BaseException:
        with contextlib.suppress(OSError):
            bundle_dir.rmdir()
        raise
    return bundle, bundle_dir


def reset_enterprise_runtime() -> None:
    """Clear bound enterprise controls (test isolation)."""
    from mergecraft.enterprise.trusted_base import reset_trusted_base_cache

    _BOUND.set(None)
    _remove_ca_bundle()
    reset_trusted_base_cache()


def bind_enterprise_from_settings(
    settings: RepoSettings | EnterpriseSettings,
    *,
    apply_network: bool = True,
) -> None:
    """Bind *settings* and optionally apply proxy / CA side effects.

    Args:
        settings: A :class:`RepoSettings` (uses its ``enterprise`` field) or an
            :class:`EnterpriseSettings` block directly.
        apply_network: When ``False``, bind telemetry/residency/retention only.
            Proxy and CA must not be applied from untrusted repo config.
    """
    block = (
        settings
        if isinstance(settings, EnterpriseSettings)
        else getattr(settings, "enterprise", EnterpriseSettings())
    )
    _BOUND.set(block)
    if not apply_network:
        return
    if block.https_proxy:
        apply_enterprise_proxy(ProxyConfig(https_proxy=block.https_proxy, no_proxy=block.no_proxy))
    if block.ca_file:
        global _CA_BUNDLE, _CA_BUNDLE_DIR
        ca_path = Path(block.ca_file)
        load_custom_ca(ca_path)
        bundle, bundle_dir = _write_ca_bundle(ca_path)
        previous = _CA_BUNDLE
        previous_dir = _CA_BUNDLE_DIR
        _CA_BUNDLE = bundle
        _CA_BUNDLE_DIR = bundle_dir
        from mergecraft.utils.git_setup import register_temp_cleanup

        register_temp_cleanup(_remove_ca_bundle)
        set_git_ssl_cainfo(str(bundle))
        for name in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "GIT_SSL_CAINFO"):
            _set_ca_env(name, str(bundle))
        _set_ca_env("NODE_EXTRA_CA_CERTS", str(ca_path))
        _cleanup_bundle(previous, previous_dir)


@contextlib.contextmanager
def scoped_enterprise_binding(
    settings: RepoSettings | EnterpriseSettings,
) -> Iterator[None]:
    """Bind ``settings.enterprise`` for the ``with`` body, only when unbound.

    A caller that reads enterprise controls (sink construction consults
    retention and :func:`remote_export_allowed`) must not *replace* a block a
    prior trust-resolution step bound. So:

    * **Bound** — the existing block wins; this is a no-op and is never
      overwritten.
    * **Unbound** — ``settings.enterprise`` (or *settings* itself when it is an
      :class:`EnterpriseSettings` block) is bound for the body via a
      :class:`ContextVar` token and reset by that token on exit, so the block
      never leaks past the call. When the bound review context reports a
      non-trusted tier, the operator-side block is bound instead (see
      :func:`bind_enterprise_after_trust`).

    No proxy / CA side effects run — a default-constructed caller must not
    mutate process network state.

    Args:
        settings: A :class:`RepoSettings` (uses its ``enterprise`` field) or an
            :class:`EnterpriseSettings` block directly.
    """
    if _BOUND.get() is not None:
        yield
        return

    from mergecraft.enterprise.trusted_base import context_trust_tier

    tier = context_trust_tier()
    if tier is not None and tier != "trusted":
        # A review context says this run is not trusted: the checkout's own
        # ``enterprise:`` block must not choose the controls that constrain it.
        block = _untrusted_block(settings, tier)
    else:
        block = (
            settings
            if isinstance(settings, EnterpriseSettings)
            else getattr(settings, "enterprise", EnterpriseSettings())
        )
    token = _BOUND.set(block)
    try:
        yield
    finally:
        _BOUND.reset(token)


def _untrusted_block(
    settings: RepoSettings | EnterpriseSettings,
    tier: str | None,
    *,
    event: dict[str, Any] | None = None,
    event_name: str | None = None,
    repo_root: Path | None = None,
    workflow_sha: str | None = None,
) -> EnterpriseSettings:
    """The enterprise block an untrusted run binds: operator-side config, never the checkout."""
    from mergecraft.config.settings import RepoSettings
    from mergecraft.enterprise.trusted_base import read_trusted_base, trusted_enterprise_block

    if isinstance(settings, EnterpriseSettings):
        run_start = RepoSettings(enterprise=settings)
    else:
        run_start = settings
    base = read_trusted_base(
        run_start,
        trust_tier=tier,
        event=event,
        event_name=event_name,
        repo_root=repo_root,
        workflow_sha=workflow_sha,
    )
    return trusted_enterprise_block(base)


def bind_enterprise_after_trust(
    settings: RepoSettings,
    tier: str,
    *,
    event: dict[str, Any] | None = None,
    event_name: str | None = None,
    repo_root: Path | None = None,
    workflow_sha: str | None = None,
) -> None:
    """Bind enterprise controls after trust resolution.

    A trusted run binds ``settings.enterprise`` and applies proxy / CA. Any other
    tier binds telemetry, residency allow-list and retention from the operator-side
    config (:func:`mergecraft.enterprise.trusted_base.read_trusted_base`: the PR
    base of the bound event or, for Action events without one, the commit the
    workflow ran from) and never mutates ``HTTPS_PROXY`` / CA env vars. When no
    operator-side config can be established, remote telemetry is off.

    Args:
        settings: The run-start settings (already trust-scrubbed).
        tier: The run's execution trust tier.
        event: The bound event payload; ``None`` reads it from the review context.
        event_name: The event name; ``None`` reads it from the review context.
        repo_root: Checkout holding the operator-side commit (default: the cwd).
        workflow_sha: The full id of the commit the workflow ran from; ``None``
            reads it from the Action environment under an Action review context.
    """
    if tier == "trusted":
        bind_enterprise_from_settings(settings, apply_network=True)
        return
    block = _untrusted_block(
        settings,
        tier,
        event=event,
        event_name=event_name,
        repo_root=repo_root,
        workflow_sha=workflow_sha,
    )
    bind_enterprise_from_settings(block, apply_network=False)


def agent_network_env() -> dict[str, str]:
    """Return bound proxy/CA variables present on the parent process.

    :func:`mergecraft.utils.secrets.build_agent_env` default-denies these
    names; callers must copy the mapping into each provider child env.
    """
    exported: dict[str, str] = {}
    for key in _AGENT_NETWORK_ENV:
        if key == "GIT_SSL_CAINFO":
            managed = managed_git_ssl_cainfo()
            if managed:
                exported[key] = managed
            continue
        value = os.environ.get(key, "").strip()
        if value:
            exported[key] = value
    return exported


def remote_export_allowed() -> bool:
    """Return whether remote tracing export (Logfire / OTLP) is permitted."""
    mode = resolve_telemetry_mode(explicit=current_enterprise_settings().telemetry)
    return is_telemetry_export_enabled(mode)


def trace_export_residency_refusal(entry: Any) -> str | None:
    """Return why the bound residency allow-list refuses a remote trace sink, or ``None``.

    Args:
        entry: A ``TraceSinkEntry`` of type ``logfire`` or ``otel``.

    Returns:
        str | None: The refusal reason, or ``None`` when export is permitted.
    """
    return trace_export_refusal(entry, current_enterprise_settings().allowed_regions)


def effective_retention_days() -> int | None:
    """Return the enterprise retention override, or ``None`` to keep tracing defaults."""
    return current_enterprise_settings().retention_days


def _byok_runtime_region(model_id: str) -> str | None:
    """Return the live Bedrock/Vertex region from process env, if set."""
    needle = model_id.strip()
    if not needle:
        return None
    provider = needle.split("/", 1)[0]
    keys = _BYOK_RUNTIME_REGION_ENV.get(provider)
    if keys is None:
        return None
    for key in keys:
        value = os.environ.get(key, "").strip()
        if value:
            return value
    return None


def enforce_routed_model_residency(
    model_id: str,
    *,
    catalog: list[dict[str, Any]] | None = None,
) -> None:
    """Refuse *model_id* when a non-empty residency allow-list is bound.

    Regions are resolved from :func:`mergecraft.models.lookup_model_data_residency`
    (the support-matrix ``PROVIDERS`` catalog). BYOK slugs prefer
    ``AWS_REGION`` / ``AWS_DEFAULT_REGION`` (Bedrock) or ``VERTEX_LOCATION``
    (Vertex) when those are set, because the child process uses those
    endpoints. The routing capability catalog is a fallback for ids the
    catalog still lists. Unknown ids are ``unknown`` and fail closed.

    Args:
        model_id: Catalog model id chosen by routing.
        catalog: Optional capability-catalog rows when PROVIDERS has no match.

    Raises:
        PermissionError: The model's ``data_residency`` is not allowed.
    """
    allowed = current_enterprise_settings().allowed_regions
    if not allowed:
        return
    from mergecraft.models import lookup_model_data_residency

    region = _byok_runtime_region(model_id) or lookup_model_data_residency(model_id) or "unknown"
    if region == "unknown":
        rows = catalog
        if rows is None:
            from mergecraft.agents.provider_health import capability_catalog

            rows = capability_catalog()
        for row in rows:
            if str(row.get("id")) == model_id:
                region = str(row.get("data_residency") or "unknown")
                break
    enforce_data_residency(region=region, policy=DataResidencyPolicy(allowed=allowed))
