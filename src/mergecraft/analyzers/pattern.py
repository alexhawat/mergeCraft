"""Pattern scanner backends — Semgrep, OpenGrep, and ast-grep (C3)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from loguru import logger

if TYPE_CHECKING:
    from mergecraft.analyzers.finding import Finding
    from mergecraft.analyzers.manifest import AnalyzerManifest, TrustTier
    from mergecraft.analyzers.resolve import AnalyzerPlan

_CATALOG_DIR = Path(__file__).resolve().parent / "catalog"
_DEFAULT_RULESET_NAME = "mergecraft-conservative-security"
_DEFAULT_SEMGREP_RULES = _CATALOG_DIR / "semgrep-default-rules.yml"
_DEFAULT_AST_GREP_RULE = _CATALOG_DIR / "ast-grep-default-rule.yml"

RulesetSource = Literal["repo", "default"]

PATTERN_SCANNER_IDS: frozenset[str] = frozenset({"semgrep", "opengrep"})
PATTERN_TOOL_IDS: frozenset[str] = frozenset({"semgrep", "opengrep", "ast-grep"})
PATTERN_EXCLUSIVE_GROUP = "pattern-scanner"
# Bound on a ``uv pip install``: it runs while holding the shared cache lock, so a
# hung resolver must not block every other worker on the machine indefinitely.
_PIP_INSTALL_TIMEOUT_S = 600

# The only process-environment variables a managed install may inherit. Everything
# else can name an index, a config file or an interpreter for the reviewed checkout
# (a PR can write ``uv.toml``, a workflow can set ``UV_*``/``PIP_*``), so it is dropped.
_ISOLATED_INSTALL_ENV_ALLOWLIST: tuple[str, ...] = (
    "PATH",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "path",
    "lang",
    "lc_all",
    "tmpdir",
    "ssl_cert_file",
    "ssl_cert_dir",
    "http_proxy",
    "https_proxy",
    "no_proxy",
)


def _isolated_install_env(cache_dir: Path) -> dict[str, str]:
    """Return the environment a managed package install runs with.

    Built from an explicit allowlist rather than a copy of the process
    environment: the process env is shaped by the reviewed checkout and its
    workflow, and ``UV_*`` / ``PIP_*`` / ``PYTHON*`` / ``VIRTUAL_ENV`` can redirect
    the install. ``HOME``, ``XDG_CONFIG_HOME`` and ``UV_CACHE_DIR`` are pointed at
    mergeCraft's own cache so no user- or system-level uv/pip configuration is
    read, and interpreter downloads are disabled.

    ``PATH``, the proxy variables and the CA bundle stay because an install behind
    an operator's proxy needs them. They select the transport, not the index or
    the package: ``--no-config`` plus the dropped index variables pin both.
    """
    env = {name: os.environ[name] for name in _ISOLATED_INSTALL_ENV_ALLOWLIST if name in os.environ}
    home = cache_dir / "pip" / ".home"
    env["HOME"] = str(home)
    env["XDG_CONFIG_HOME"] = str(home)
    env["UV_CACHE_DIR"] = str(cache_dir / "pip" / ".uv-cache")
    env["UV_PYTHON_DOWNLOADS"] = "never"
    return env


@dataclass(frozen=True, slots=True)
class PatternRulesetSelection:
    """Resolved rules/config for one pattern scan."""

    source: RulesetSource
    name: str
    config_argv: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PatternBackendSelection:
    """Review-facing pattern backend metadata (C3.2)."""

    backend: str
    ruleset_source: RulesetSource
    ruleset_name: str


class PatternScanner(Protocol):
    """Swappable Semgrep-family backend (C3.1)."""

    tool_id: str

    def build_scan_argv(
        self,
        *,
        binary: str,
        config_argv: tuple[str, ...],
        files: tuple[str, ...],
    ) -> tuple[str, ...]: ...


class SemgrepAdapter:
    """Managed Semgrep CLI adapter."""

    tool_id = "semgrep"

    def build_scan_argv(
        self,
        *,
        binary: str,
        config_argv: tuple[str, ...],
        files: tuple[str, ...],
    ) -> tuple[str, ...]:
        return (binary, "scan", "--quiet", "--sarif", *config_argv, *files)


class OpenGrepAdapter:
    """OpenGrep CLI adapter — Semgrep-compatible argv (C1)."""

    tool_id = "opengrep"

    def build_scan_argv(
        self,
        *,
        binary: str,
        config_argv: tuple[str, ...],
        files: tuple[str, ...],
    ) -> tuple[str, ...]:
        return (binary, "scan", "--quiet", "--sarif", *config_argv, *files)


def _pattern_adapter(tool_id: str) -> PatternScanner:
    if tool_id == "opengrep":
        return OpenGrepAdapter()
    return SemgrepAdapter()


def _raw_analyzers(repo_root: Path) -> dict[str, object]:
    from mergecraft.analyzers.config import raw_analyzers_block

    return raw_analyzers_block(repo_root)


def pattern_backend_from_settings(
    repo_root: Path,
    settings: dict[str, object] | None = None,
    *,
    tier: TrustTier = "trusted",
) -> str:
    """Return configured pattern backend id (default ``semgrep``, C1/C3.1).

    An ``analyzers`` block in ``settings`` is the run's resolved configuration and
    the only source: a block that names no backend means the default. The
    checkout's config is read only when the caller resolved no settings at all
    (local tooling), and never on the untrusted tier.
    """
    analyzers = settings.get("analyzers") if settings is not None else None
    if isinstance(analyzers, dict):
        return _backend_in(analyzers) or "semgrep"
    if tier == "untrusted":
        return "semgrep"
    return _backend_in(_raw_analyzers(repo_root)) or "semgrep"


def _backend_in(analyzers: dict[str, object]) -> str | None:
    """The pattern backend an ``analyzers`` mapping names, when it is a known one."""
    pattern = analyzers.get("pattern")
    if isinstance(pattern, dict):
        backend = pattern.get("backend")
        if isinstance(backend, str) and backend in PATTERN_SCANNER_IDS:
            return backend
    return None


def detect_semgrep_repo_config(repo_root: Path) -> PatternRulesetSelection | None:
    """Detect repo-native Semgrep rules (C3.2)."""
    repo_root = repo_root.resolve()
    semgrep_dir = repo_root / ".semgrep"
    if semgrep_dir.is_dir():
        return PatternRulesetSelection(
            source="repo",
            name=".semgrep/",
            config_argv=("--config", str(semgrep_dir)),
        )
    for name in (".semgrep.yml", "semgrep.yml"):
        path = repo_root / name
        if path.is_file():
            return PatternRulesetSelection(
                source="repo",
                name=name,
                config_argv=("--config", str(path)),
            )
    return None


def detect_astgrep_repo_config(repo_root: Path) -> PatternRulesetSelection | None:
    """Detect repo ``sgconfig.yml`` and rule directories (C3.5)."""
    repo_root = repo_root.resolve()
    if (repo_root / "sgconfig.yml").is_file():
        return PatternRulesetSelection(
            source="repo",
            name="sgconfig.yml",
            config_argv=(),
        )
    return None


def resolve_semgrep_ruleset(
    repo_root: Path, *, tier: TrustTier = "trusted"
) -> PatternRulesetSelection:
    """Pick the Semgrep-family ruleset; the untrusted tier always gets the shipped one."""
    repo_rules = detect_semgrep_repo_config(repo_root) if tier == "trusted" else None
    if repo_rules is not None:
        return repo_rules
    return PatternRulesetSelection(
        source="default",
        name=_DEFAULT_RULESET_NAME,
        config_argv=("--config", str(_DEFAULT_SEMGREP_RULES)),
    )


def resolve_astgrep_ruleset(
    repo_root: Path, *, tier: TrustTier = "trusted"
) -> PatternRulesetSelection:
    """Pick the ast-grep ruleset; the untrusted tier always gets the shipped one."""
    repo_rules = detect_astgrep_repo_config(repo_root) if tier == "trusted" else None
    if repo_rules is not None:
        return repo_rules
    return PatternRulesetSelection(
        source="default",
        name=_DEFAULT_RULESET_NAME,
        config_argv=("-r", str(_DEFAULT_AST_GREP_RULE)),
    )


def resolve_pattern_backend(
    *,
    repo_root: Path,
    settings: dict[str, object] | None = None,
) -> PatternBackendSelection:
    """Return review metadata for the active Semgrep-family backend (C3.2)."""
    backend = pattern_backend_from_settings(repo_root, settings)
    ruleset = resolve_semgrep_ruleset(repo_root)
    return PatternBackendSelection(
        backend=backend,
        ruleset_source=ruleset.source,
        ruleset_name=ruleset.name,
    )


def has_astgrep_config(repo_root: Path) -> bool:
    return detect_astgrep_repo_config(repo_root) is not None


def astgrep_opted_in(
    repo_root: Path,
    *,
    tier: TrustTier = "trusted",
    event: dict[str, object] | None = None,
) -> bool:
    """Whether the ``sgconfig.yml`` that enables ast-grep is present for this run.

    The trusted tier reads the checkout. The untrusted tier reads the base revision
    named by ``event``, so the file being added to or removed from the reviewed
    tree does not change which pattern scanner is selected.
    """
    if tier == "untrusted":
        return astgrep_config_in_base(repo_root, event)
    return has_astgrep_config(repo_root)


def pattern_tool_enabled(
    manifest_id: str,
    *,
    repo_root: Path,
    settings: dict[str, object] | None = None,
    tier: TrustTier = "trusted",
    event: dict[str, object] | None = None,
) -> bool:
    """Return whether a pattern manifest should enter detection (D13/C1)."""
    backend = pattern_backend_from_settings(repo_root, settings, tier=tier)
    if manifest_id in PATTERN_SCANNER_IDS:
        return manifest_id == backend
    if manifest_id == "ast-grep":
        return astgrep_opted_in(repo_root, tier=tier, event=event)
    return True


def resolve_pattern_ruleset(
    tool_id: str, repo_root: Path, *, tier: TrustTier = "trusted"
) -> PatternRulesetSelection:
    """Resolve the ruleset for one pattern scan.

    On the untrusted tier the rules come from the shipped default ruleset, never
    from the reviewed tree: rules the PR head carries cannot decide what the scan
    of that same PR looks for.
    """
    if tool_id == "ast-grep":
        return resolve_astgrep_ruleset(repo_root, tier=tier)
    return resolve_semgrep_ruleset(repo_root, tier=tier)


def _repo_ruleset_present(tool_id: str, repo_root: Path) -> bool:
    if tool_id == "ast-grep":
        return detect_astgrep_repo_config(repo_root) is not None
    return detect_semgrep_repo_config(repo_root) is not None


#: Untrusted-tier Semgrep-family flags: no ``.semgrepignore`` and no VCS ignore
#: files from the reviewed tree decide which targets are scanned. Both flags are
#: in Semgrep 1.170.0 and OpenGrep 1.26.0 (the catalog pins).
_UNTRUSTED_SEMGREP_FLAGS: tuple[str, ...] = ("--x-ignore-semgrepignore-files", "--no-git-ignore")


def _untrusted_astgrep_config_argv() -> tuple[str, ...]:
    """``-c`` to mergeCraft's empty root config, replacing ``sgconfig.yml`` discovery."""
    from mergecraft.analyzers.execution import neutral_config_dir

    return ("-c", str(neutral_config_dir() / "sgconfig.yml"))


def build_pattern_scan_argv(
    *,
    tool_id: str,
    binary: str,
    repo_root: Path,
    file_paths: list[str],
    tier: TrustTier = "trusted",
) -> tuple[tuple[str, ...], PatternRulesetSelection]:
    """Build argv for one pattern scan and return ruleset metadata.

    On the untrusted tier the argv also pins the tool's own config discovery:
    ast-grep reads mergeCraft's empty root config instead of an ``sgconfig.yml``
    in its working directory, and Semgrep-family scans apply no ignore files.
    """
    repo_root = repo_root.resolve()
    ruleset = resolve_pattern_ruleset(tool_id, repo_root, tier=tier)
    if tool_id == "ast-grep":
        pinned = _untrusted_astgrep_config_argv() if tier == "untrusted" else ()
        argv = (
            binary,
            "scan",
            "--format",
            "sarif",
            *pinned,
            *ruleset.config_argv,
            *file_paths,
        )
        return argv, ruleset

    adapter = _pattern_adapter(tool_id)
    config_argv = ruleset.config_argv
    if tier == "untrusted":
        config_argv = (*config_argv, *_UNTRUSTED_SEMGREP_FLAGS)
    argv = adapter.build_scan_argv(
        binary=binary,
        config_argv=config_argv,
        files=tuple(file_paths),
    )
    return argv, ruleset


def _event_base_revision(repo_root: Path, event: dict[str, object] | None) -> str | None:
    """The PR base commit named by ``event`` when it resolves in ``repo_root``."""
    from mergecraft.analyzers.settings_pin import _event_base, _resolvable_base

    sha, ref = _event_base(event)
    if not (sha or ref):
        return None
    try:
        return _resolvable_base(repo_root, sha, ref)
    except (OSError, subprocess.TimeoutExpired):
        return None


def astgrep_config_in_base(repo_root: Path, event: dict[str, object] | None) -> bool:
    """Whether the PR's base revision carries ``sgconfig.yml`` (ast-grep opt-in)."""
    from mergecraft.utils.git_hardening import git_argv

    base = _event_base_revision(repo_root, event)
    if base is None:
        return False
    try:
        probe = subprocess.run(
            git_argv(["-C", str(repo_root), "cat-file", "-e", f"{base}:sgconfig.yml"]),
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0


def _untrusted_astgrep_skip_reason(repo_root: Path, event: dict[str, object] | None) -> str | None:
    """Why ast-grep does not run on this untrusted scan, or ``None`` when it does.

    ast-grep is enabled by an ``sgconfig.yml``. On the untrusted tier that opt-in
    is read from the base revision, so a config file added in the reviewed tree
    alone does not turn the scanner on.
    """
    if astgrep_config_in_base(repo_root, event):
        return None
    return (
        "skipped ast-grep: enabled only by an sgconfig.yml the base revision does not "
        "carry; on the untrusted tier the opt-in is read from the base revision"
    )


def pattern_home_dir(scratch_dir: Path) -> Path:
    home = scratch_dir / "home"
    home.mkdir(parents=True, exist_ok=True)
    return home


def augment_pattern_env(env: dict[str, str], *, scratch_dir: Path) -> dict[str, str]:
    """Ensure Semgrep-family tools can write state under scratch, not ``~/.semgrep``."""
    updated = dict(env)
    home = pattern_home_dir(scratch_dir)
    updated["HOME"] = str(home)
    updated.setdefault("SEMGREP_USER_LOG_FILE", str(scratch_dir / "semgrep.log"))
    return updated


def scope_pattern_findings(
    findings: list[Finding],
    *,
    changed_files: list[str],
) -> list[Finding]:
    """Keep only findings on changed paths (C3.3 baseline scoping)."""
    allowed = set(changed_files)
    if not allowed:
        return []
    return [finding for finding in findings if finding.path in allowed]


def prepare_pattern_plan(
    plan: AnalyzerPlan,
    *,
    manifest: AnalyzerManifest,
    repo_root: Path,
    file_paths: list[str],
    tier: TrustTier,
    event: dict[str, object] | None = None,
) -> tuple[AnalyzerPlan, PatternRulesetSelection]:
    """Replace manifest argv with a resolved pattern scan command.

    ``tier`` is required so no caller can forget it: on the untrusted tier the
    shipped default ruleset is used whatever rules the reviewed tree carries,
    and ast-grep runs only when the base revision (``event``'s PR base; the
    run's GitHub event when omitted) carries the ``sgconfig.yml`` that enables it.
    A plan that may not run comes back as ``mode="skip"`` with the reason.
    """
    from dataclasses import replace

    from mergecraft.analyzers.resolve import AnalyzerPlan as Plan

    if not plan.argv:
        msg = f"pattern plan for {manifest.id} missing binary"
        raise ValueError(msg)
    binary = plan.argv[0]
    argv, ruleset = build_pattern_scan_argv(
        tool_id=manifest.id,
        binary=binary,
        repo_root=repo_root,
        file_paths=file_paths,
        tier=tier,
    )
    config_note = f"ruleset: {ruleset.name} ({ruleset.source})"
    if tier == "untrusted" and manifest.id == "ast-grep":
        if event is None:
            from mergecraft.utils.payload import read_github_event

            event = read_github_event()
        skip_reason = _untrusted_astgrep_skip_reason(repo_root.resolve(), event)
        if skip_reason is not None:
            return (
                replace(plan, mode="skip", argv=(), reason=skip_reason, config_note=config_note),
                ruleset,
            )
    if tier == "untrusted" and _repo_ruleset_present(manifest.id, repo_root):
        config_note = f"{config_note}; repository rules not applied on the untrusted tier"
    version_note = f"{plan.version_note}; {config_note}" if plan.version_note else config_note
    return (
        Plan(
            manifest_id=plan.manifest_id,
            mode=plan.mode,
            argv=argv,
            cwd=plan.cwd,
            env=plan.env,
            timeout_s=plan.timeout_s,
            version_note=version_note,
            config_note=config_note,
            reason=plan.reason,
        ),
        ruleset,
    )


def _resolve_pip_python(*, package: str) -> str:
    """Pick a Python interpreter that can install ``package`` via ``uv pip --target``."""
    host = sys.executable
    if package != "semgrep" or sys.version_info < (3, 14):
        return host
    # semgrep has no 3.14 wheels yet; deps install but the package itself is omitted.
    for candidate in ("python3.12", "python3.13"):
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    return host


def _pip_target_valid(install_root: Path, *, package: str, script: str) -> bool:
    script_path = install_root / "bin" / script
    if not script_path.is_file():
        return False
    return (install_root / package.replace("-", "_")).is_dir() or (install_root / package).is_dir()


def _pip_cache_entry_valid(install_root: Path, *, package: str, script: str) -> bool:
    """True when ``install_root`` already holds a complete, usable install."""
    script_path = install_root / "bin" / script
    return script_path.is_file() and _pip_target_valid(
        install_root,
        package=package,
        script=script,
    )


def provision_pip_script(
    *,
    package: str,
    version: str,
    script: str,
    cache_dir: Path,
) -> Path:
    """Install a pinned PyPI package into cache and return its console script (semgrep).

    The cache is shared by every process on the machine, so the install runs
    under the same provisioning lock as the managed-binary path and publishes
    into the live tree only by an atomic rename. Installing straight into
    ``install_root`` while another worker walked it produced
    ``[Errno 39] Directory not empty: 'bin'``, which surfaced as a silent
    ``skipped semgrep`` — no pattern scanning for that run.
    """
    from mergecraft.analyzers.provision import cache_provision_lock

    install_root = cache_dir / "pip" / package / version
    if _pip_cache_entry_valid(install_root, package=package, script=script):
        return install_root / "bin" / script

    with cache_provision_lock(cache_dir):
        # Another process may have finished while this one waited for the lock.
        if _pip_cache_entry_valid(install_root, package=package, script=script):
            return install_root / "bin" / script
        _install_pip_script(
            install_root=install_root,
            cache_dir=cache_dir,
            package=package,
            version=version,
            script=script,
        )
    return install_root / "bin" / script


def _install_pip_script(
    *,
    install_root: Path,
    cache_dir: Path,
    package: str,
    version: str,
    script: str,
) -> None:
    """Install into a staging tree, validate it, then publish it atomically.

    Caller holds the cache lock. A stale entry is moved aside, never deleted
    under a concurrent reader; a failed install leaves the existing entry intact.

    ``uv`` runs from a directory mergeCraft owns and with ``--no-config``, so a
    ``uv.toml`` or ``pyproject.toml [tool.uv]`` in the reviewed checkout cannot
    name the index the package comes from, and with an allowlisted environment so
    a workflow's ``UV_*`` / ``PIP_*`` cannot either.
    """
    # Provisioning once per interpreter: install into a staging tree, validate it, then publish it atomically.
    staging = install_root.with_name(f".{install_root.name}.staging-{os.getpid()}")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)
    install_cwd = install_root.parent
    install_cwd.mkdir(parents=True, exist_ok=True)
    isolated_env = _isolated_install_env(cache_dir)
    (cache_dir / "pip" / ".home").mkdir(parents=True, exist_ok=True)
    (cache_dir / "pip" / ".uv-cache").mkdir(parents=True, exist_ok=True)
    pip_python = _resolve_pip_python(package=package)
    logger.info(
        "provisioning {} {} via pip into {} (python={})",
        package,
        version,
        staging,
        pip_python,
    )
    try:
        completed = subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--no-config",
                "--python",
                pip_python,
                "--target",
                str(staging),
                f"{package}=={version}",
            ],
            cwd=install_cwd,
            env=isolated_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=_PIP_INSTALL_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired as exc:
        shutil.rmtree(staging, ignore_errors=True)
        msg = f"pip install timed out after {_PIP_INSTALL_TIMEOUT_S}s for {package}=={version}"
        raise OSError(msg) from exc
    if completed.returncode != 0:
        shutil.rmtree(staging, ignore_errors=True)
        detail = (completed.stderr or completed.stdout or "").strip().splitlines()
        tail = detail[-1] if detail else f"exit {completed.returncode}"
        msg = f"pip install failed for {package}=={version}: {tail}"
        raise OSError(msg)
    if not _pip_cache_entry_valid(staging, package=package, script=script):
        shutil.rmtree(staging, ignore_errors=True)
        msg = f"{package} package missing after pip install of {package}=={version}"
        raise OSError(msg)

    stale = install_root.with_name(f".{install_root.name}.stale-{os.getpid()}")
    if stale.exists():
        shutil.rmtree(stale)
    if install_root.exists():
        os.replace(install_root, stale)
    try:
        os.replace(staging, install_root)
    except OSError:
        if stale.exists() and not install_root.exists():
            os.replace(stale, install_root)
        shutil.rmtree(staging, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(stale, ignore_errors=True)

    script_path = install_root / "bin" / script
    script_path.chmod(script_path.stat().st_mode | os.X_OK)


__all__ = [
    "PATTERN_EXCLUSIVE_GROUP",
    "PATTERN_SCANNER_IDS",
    "PATTERN_TOOL_IDS",
    "OpenGrepAdapter",
    "PatternBackendSelection",
    "PatternRulesetSelection",
    "PatternScanner",
    "SemgrepAdapter",
    "astgrep_config_in_base",
    "augment_pattern_env",
    "build_pattern_scan_argv",
    "detect_astgrep_repo_config",
    "detect_semgrep_repo_config",
    "has_astgrep_config",
    "pattern_backend_from_settings",
    "pattern_tool_enabled",
    "prepare_pattern_plan",
    "provision_pip_script",
    "resolve_astgrep_ruleset",
    "resolve_pattern_backend",
    "resolve_pattern_ruleset",
    "resolve_semgrep_ruleset",
    "scope_pattern_findings",
]
